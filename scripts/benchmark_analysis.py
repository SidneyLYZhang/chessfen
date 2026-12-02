from __future__ import annotations

import argparse
import json
import os
import platform
import random
import re
import socket
import tempfile
import threading
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import chess
import chess.pgn
import uvicorn
from playwright.sync_api import Page, sync_playwright

from chessfen.app import create_app
from chessfen.settings import Settings

TARGET_SECONDS = 150
DEFAULT_DEPTH = 16
DEFAULT_TIME_BUDGET_MS = 2000
COMPARISON_DEPTH = 18
DEFAULT_SCENARIO = (
    f"depth{DEFAULT_DEPTH}-budget{DEFAULT_TIME_BUDGET_MS}"
)


@dataclass(frozen=True)
class Scenario:
    name: str
    depth: int
    time_budget_ms: int | None
    target: bool


MATRIX_SCENARIOS = (
    Scenario(
        DEFAULT_SCENARIO,
        DEFAULT_DEPTH,
        DEFAULT_TIME_BUDGET_MS,
        True,
    ),
    Scenario(
        f"depth{DEFAULT_DEPTH}-unlimited",
        DEFAULT_DEPTH,
        None,
        False,
    ),
    Scenario(
        f"depth{COMPARISON_DEPTH}-budget{DEFAULT_TIME_BUDGET_MS}",
        COMPARISON_DEPTH,
        DEFAULT_TIME_BUDGET_MS,
        False,
    ),
)


@dataclass(frozen=True)
class BenchmarkResult:
    scenario: str
    browser: str
    browser_version: str
    platform: str
    cpu_count: int
    hardware_concurrency: int
    engine_threads: int
    plies: int
    depth: int
    time_budget_ms: int | None
    cross_origin_isolated: bool
    engine_runtime: str
    analysis_seconds: float
    reached_depth_min: int | None
    reached_depth_max: int | None
    time_capped_count: int
    total_positions: int
    target_seconds: int
    target_applicable: bool
    within_target: bool
    cancel_feedback_ms: float
    cancel_completed_ms: float


def _generate_pgn(plies: int) -> str:
    for seed in range(100):
        rng = random.Random(seed)
        board = chess.Board()
        game = chess.pgn.Game()
        node: chess.pgn.GameNode = game
        for _index in range(plies):
            legal = sorted(board.legal_moves, key=lambda move: move.uci())
            viable = []
            for move in legal:
                board.push(move)
                finished = board.is_game_over()
                board.pop()
                if not finished:
                    viable.append(move)
            if not viable:
                break
            move = viable[rng.randrange(len(viable))]
            node = node.add_variation(move)
            board.push(move)
        if len(list(game.mainline_moves())) == plies:
            game.headers.update(
                {
                    "Event": f"ChessFEN {plies}-Ply Benchmark",
                    "White": "Benchmark",
                    "Black": "Engine",
                }
            )
            return str(game)
    raise RuntimeError(f"Could not generate a {plies}-Ply benchmark Game")


def _start_server(database: Path) -> tuple[str, uvicorn.Server, threading.Thread]:
    app = create_app(
        Settings(
            database_url=f"sqlite:///{database.as_posix()}",
            secret_key="benchmark-secret",
            admin_password="benchmark-admin",
        )
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                f"{base_url}/health", timeout=0.5
            ) as response:
                if response.status == 200:
                    return base_url, server, thread
        except OSError:
            time.sleep(0.05)
    raise RuntimeError("Benchmark server did not become ready")


def _wait_for_text(page: Page, selector: str, text: str, timeout: int) -> None:
    page.wait_for_function(
        """([selector, text]) =>
          document.querySelector(selector)?.textContent.includes(text)""",
        arg=[selector, text],
        timeout=timeout * 1000,
    )


def _install_worker_probe(page: Page) -> None:
    page.add_init_script(
        """(() => {
          const NativeWorker = window.Worker;
          window.__benchmarkWorkerMessages = [];
          window.Worker = class extends NativeWorker {
            constructor(url, options) {
              super(url, options);
              const nativePost = this.postMessage.bind(this);
              this.postMessage = (message, ...args) => {
                if (typeof message === "string") {
                  window.__benchmarkWorkerMessages.push(message);
                }
                return nativePost(message, ...args);
              };
            }
          };
        })()"""
    )


def _override_depth(page: Page, depth: int) -> None:
    if depth == DEFAULT_DEPTH:
        return
    config_path = (
        Path(__file__).resolve().parents[1]
        / "src/chessfen/static/js/analysis-config.js"
    )
    source = config_path.read_text(encoding="utf-8")
    patched, replacements = re.subn(
        r"export const ANALYSIS_DEPTH = \d+;",
        f"export const ANALYSIS_DEPTH = {depth};",
        source,
    )
    if replacements != 1:
        raise RuntimeError("Could not override the benchmark depth")
    page.route(
        "**/static/js/analysis-config.js",
        lambda route: route.fulfill(
            status=200,
            content_type="application/javascript",
            body=patched,
        ),
    )


def _configure_lite_multipv(
    page: Page, base_url: str, time_budget_ms: int | None
) -> None:
    page.goto(f"{base_url}/tools/analysis")
    page.evaluate(
        """({ timeBudget }) => localStorage.setItem(
          "chessfen.analysis.settings.v1",
          JSON.stringify({ multipv: 3, resource: "lite", timeBudget })
        )""",
        {"timeBudget": time_budget_ms},
    )
    page.reload()


def _assert_search_command(
    messages: list[str], depth: int, time_budget_ms: int | None
) -> None:
    expected = f"go depth {depth}"
    if time_budget_ms is not None:
        expected += f" movetime {time_budget_ms}"
    if expected not in messages:
        raise RuntimeError(f"Expected engine command not found: {expected}")
    if time_budget_ms is None and any(
        "movetime" in message for message in messages
    ):
        raise RuntimeError("Unlimited benchmark unexpectedly used movetime")


def _wait_for_game_completion(
    page: Page, started: float, timeout_seconds: int
) -> None:
    deadline = time.monotonic() + timeout_seconds
    last_report = started
    export = page.locator("[data-game-export-pgn]")
    while True:
        if export.is_visible():
            return
        now = time.monotonic()
        if now - last_report >= 5:
            status = page.locator("[data-game-status]").inner_text().strip()
            print(
                f"{now - started:.1f}s: {status or '(no status)'}",
                flush=True,
            )
            last_report = now
        if now >= deadline:
            status = page.locator("[data-game-status]").inner_text().strip()
            raise RuntimeError(
                f"Game analysis timed out at status: {status or '(none)'}"
            )
        time.sleep(0.5)


def _read_game_current(page: Page) -> dict[str, Any]:
    return page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          const record = await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readonly");
            const req = tx.objectStore("workspaces").get("unified-current");
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
          });
          db.close();
          return record.current;
        }"""
    )


def run_benchmark(
    plies: int,
    timeout_seconds: int,
    depth: int = DEFAULT_DEPTH,
    time_budget_ms: int | None = DEFAULT_TIME_BUDGET_MS,
    *,
    scenario_name: str | None = None,
    target_applicable: bool | None = None,
) -> BenchmarkResult:
    if scenario_name is None:
        scenario_name = f"depth{depth}-" + (
            "unlimited"
            if time_budget_ms is None
            else f"budget{time_budget_ms}"
        )
    if target_applicable is None:
        target_applicable = (
            depth == DEFAULT_DEPTH
            and time_budget_ms == DEFAULT_TIME_BUDGET_MS
        )
    pgn = _generate_pgn(plies)
    with tempfile.TemporaryDirectory() as directory:
        base_url, server, thread = _start_server(Path(directory) / "benchmark.db")
        try:
            with sync_playwright() as playwright:
                browser = playwright.chromium.launch()
                context = browser.new_context(locale="en-US")
                page = context.new_page()
                page.set_default_timeout(timeout_seconds * 1000)
                page.on("dialog", lambda dialog: dialog.accept())
                _install_worker_probe(page)
                _override_depth(page, depth)
                _configure_lite_multipv(page, base_url, time_budget_ms)
                isolated = page.evaluate(
                    """() => ({
                      crossOriginIsolated: window.crossOriginIsolated,
                      sharedArrayBuffer: typeof SharedArrayBuffer !== "undefined",
                      hardwareConcurrency: navigator.hardwareConcurrency,
                    })"""
                )
                page.goto(f"{base_url}/tools/analysis/pgn")
                page.locator("#pgn").fill(pgn)
                page.get_by_role("button", name="Parse PGN").click()
                page.get_by_role("button", name="Open Game").click()
                page.wait_for_load_state("load")
                page.wait_for_selector(
                    "[data-game-root][data-game-ready='true']"
                )
                started = time.monotonic()
                page.get_by_role("button", name="Start Game Analysis").click()
                _wait_for_game_completion(page, started, timeout_seconds)
                page.locator("[data-game-export-pgn]").wait_for(
                    state="visible", timeout=30_000
                )
                analysis_seconds = time.monotonic() - started
                engine_runtime = page.locator(
                    "[data-engine-runtime]"
                ).inner_text()
                messages = page.evaluate(
                    "() => window.__benchmarkWorkerMessages"
                )
                _assert_search_command(messages, depth, time_budget_ms)
                current = _read_game_current(page)
                result = current.get("result") or {}
                if result.get("time_budget_ms") != time_budget_ms:
                    raise RuntimeError(
                        "Benchmark result did not record the requested budget"
                    )
                plies_data = result.get("plies") or []
                completed = (current.get("engine") or {}).get("completed") or []
                # Raw completed entries preserve the engine's true depth for
                # the benchmark-only depth-18 comparison; server metadata is
                # clamped to the production depth ceiling.
                reached_depths: list[int] = []
                capped_count = 0
                for entry in completed:
                    if not isinstance(entry, dict):
                        continue
                    reached = entry.get("reachedDepth")
                    if isinstance(reached, int):
                        reached_depths.append(reached)
                    if entry.get("timeCapped"):
                        capped_count += 1

                page.goto(f"{base_url}/tools/analysis")
                page.locator("#analysis-fen").fill(
                    "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
                )
                page.get_by_role("button", name="Start analysis").click()
                _wait_for_text(
                    page, "[data-analysis-status]", "Analyzing", timeout_seconds
                )
                page.evaluate(
                    """() => {
                      window.__cancelTimes = {};
                      const status = document.querySelector(
                        "[data-analysis-status]"
                      );
                      const record = () => {
                        const start = window.__cancelTimes.start;
                        if (start === undefined) return;
                        const now = performance.now();
                        const text = status?.textContent || "";
                        if (
                          text.includes("Stopping") &&
                          window.__cancelTimes.feedback === undefined
                        ) {
                          window.__cancelTimes.feedback = now - start;
                        }
                        if (
                          text.includes("Analysis cancelled") &&
                          window.__cancelTimes.done === undefined
                        ) {
                          window.__cancelTimes.done = now - start;
                        }
                      };
                      window.__cancelObserver = new MutationObserver(record);
                      window.__cancelObserver.observe(status, {
                        childList: true,
                        characterData: true,
                        subtree: true,
                      });
                    }"""
                )
                page.evaluate(
                    """() => {
                      window.__cancelTimes.start = performance.now();
                      document.querySelector("[data-analysis-cancel]").click();
                    }"""
                )
                page.wait_for_function(
                    """() => document.querySelector("[data-analysis-status]")
                      ?.textContent.includes("Analysis cancelled")""",
                    timeout=timeout_seconds * 1000,
                )
                cancel_times = page.evaluate(
                    "() => window.__cancelTimes"
                )
                cancel_feedback_ms = cancel_times.get(
                    "feedback", cancel_times.get("done", 0)
                )
                cancel_completed_ms = cancel_times.get("done", 0)
                hardware_concurrency = int(
                    isolated["hardwareConcurrency"] or 1
                )
                version = browser.version
                context.close()
                browser.close()
                return BenchmarkResult(
                    scenario=scenario_name,
                    browser="chromium",
                    browser_version=version,
                    platform=f"{platform.system()} {platform.machine()}",
                    cpu_count=os.cpu_count() or 0,
                    hardware_concurrency=hardware_concurrency,
                    engine_threads=min(4, hardware_concurrency),
                    plies=plies,
                    depth=depth,
                    time_budget_ms=time_budget_ms,
                    cross_origin_isolated=bool(
                        isolated["crossOriginIsolated"]
                    )
                    and bool(isolated["sharedArrayBuffer"]),
                    engine_runtime=engine_runtime,
                    analysis_seconds=analysis_seconds,
                    reached_depth_min=(
                        min(reached_depths) if reached_depths else None
                    ),
                    reached_depth_max=(
                        max(reached_depths) if reached_depths else None
                    ),
                    time_capped_count=capped_count,
                    total_positions=len(completed) or len(plies_data),
                    target_seconds=TARGET_SECONDS,
                    target_applicable=target_applicable,
                    within_target=analysis_seconds <= TARGET_SECONDS,
                    cancel_feedback_ms=cancel_feedback_ms,
                    cancel_completed_ms=cancel_completed_ms,
                )
        finally:
            server.should_exit = True
            thread.join(timeout=10)


def run_matrix(
    plies: int, timeout_seconds: int
) -> list[dict[str, object]]:
    results: list[dict[str, object]] = []
    for scenario in MATRIX_SCENARIOS:
        print(f"\n=== {scenario.name} ===", flush=True)
        result = run_benchmark(
            plies,
            timeout_seconds,
            depth=scenario.depth,
            time_budget_ms=scenario.time_budget_ms,
            scenario_name=scenario.name,
            target_applicable=scenario.target,
        )
        payload = result.__dict__
        results.append(payload)
        print(json.dumps(payload, indent=2), flush=True)
    return results


def _time_budget_argument(value: str) -> int | None:
    if value.strip().lower() == "unlimited":
        return None
    try:
        budget = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "expected milliseconds or 'unlimited'"
        ) from exc
    if budget <= 0:
        raise argparse.ArgumentTypeError("budget must be positive")
    return budget


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--plies", type=int, default=60)
    parser.add_argument("--timeout", type=int, default=900)
    parser.add_argument("--depth", type=int, default=DEFAULT_DEPTH)
    parser.add_argument(
        "--time-budget",
        type=_time_budget_argument,
        default=DEFAULT_TIME_BUDGET_MS,
        help="milliseconds or 'unlimited'",
    )
    parser.add_argument("--matrix", action="store_true")
    args = parser.parse_args()
    if args.matrix:
        results = run_matrix(args.plies, args.timeout)
        print(json.dumps({"results": results}, indent=2))
        target_results = [
            result for result in results if result["target_applicable"]
        ]
        if any(not result["within_target"] for result in target_results):
            raise SystemExit(2)
        return
    result = run_benchmark(
        args.plies,
        args.timeout,
        depth=args.depth,
        time_budget_ms=args.time_budget,
    )
    print(json.dumps(result.__dict__, indent=2))
    if result.target_applicable and not result.within_target:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
