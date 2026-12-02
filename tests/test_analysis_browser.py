from __future__ import annotations

import http.server
import io
import json
import copy
import re
import socket
import ssl
import subprocess
import threading
import time
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import chess
import chess.pgn
import pytest
import uvicorn
from playwright.sync_api import Browser, Page, expect, sync_playwright

from chessfen.app import create_app
from chessfen.settings import Settings

_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
_NONCANONICAL_START_FEN = (
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq e3 0 1"
)
_CANONICAL_START_FEN = (
    "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
)
_AFTER_E4_FEN = "rnbqkbnr/pppppppp/8/8/4P3/8/PPPP1PPP/RNBQKBNR b KQkq - 0 1"
_CHECKMATE_FEN = "rnb1kbnr/pppp1ppp/8/4p3/6Pq/5P2/PPPPP2P/RNBQKBNR w KQkq - 1 3"
_FOOLS_MATE_SETUP_FEN = (
    "rnbqkbnr/pppp1ppp/8/4p3/6P1/5P2/PPPPP2P/RNBQKBNR b KQkq g3 0 2"
)
_FORCED_CAPTURE_FEN = "7k/8/8/8/8/8/1q6/K7 w - - 0 1"
_COMPLEX_FEN = (
    "Bn1k1bnr/p5pp/2p1pp2/3p4/P3P1b1/4PPP1/"
    "1PP1K2P/RNBQ2NR w - - 1 11"
)
_PGN_TWO_GAMES = '''[Event "One"]
[White "Alice"]
[Black "Bob"]
[Result "1-0"]

1. e4 e5 2. Nf3 Nc6 1-0

[Event "Two"]
[White "Carol"]
[Black "Dave"]
[Result "0-1"]

1. d4 d5 0-1
'''


def _track_worker_messages(page: Page, key: str) -> str:
    page.add_init_script(
        f"""(() => {{
          const key = {json.dumps(key)};
          const NativeWorker = window.Worker;
          window[key] = [];
          window.Worker = class extends NativeWorker {{
            constructor(url, options) {{
              super(url, options);
              const nativePost = this.postMessage.bind(this);
              this.postMessage = (message, ...args) => {{
                if (typeof message === "string") {{
                  window[key].push(message);
                }}
                return nativePost(message, ...args);
              }};
            }}
          }};
        }})()"""
    )
    return f"window[{json.dumps(key)}]"


@pytest.fixture(scope="module")
def live_analysis_url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    database = tmp_path_factory.mktemp("browser") / "chessfen.db"
    app = create_app(
        Settings(
            database_url=f"sqlite:///{database.as_posix()}",
            secret_key="browser-test-secret",
            admin_password="browser-test-admin",
        )
    )
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = int(probe.getsockname()[1])
    server = uvicorn.Server(
        uvicorn.Config(
            app,
            host="127.0.0.1",
            port=port,
            log_level="error",
        )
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
                    break
        except OSError:
            time.sleep(0.05)
    else:
        raise RuntimeError("Browser test server did not become ready")
    yield base_url
    server.should_exit = True
    thread.join(timeout=10)


@pytest.fixture(scope="module")
def local_cross_origin_llm(
    tmp_path_factory: pytest.TempPathFactory,
) -> Iterator[dict[str, Any]]:
    certificate_dir = tmp_path_factory.mktemp("custom-llm")
    certificate = certificate_dir / "cert.pem"
    private_key = certificate_dir / "key.pem"
    subprocess.run(
        [
            "openssl",
            "req",
            "-x509",
            "-newkey",
            "rsa:2048",
            "-nodes",
            "-keyout",
            str(private_key),
            "-out",
            str(certificate),
            "-days",
            "1",
            "-subj",
            "/CN=127.0.0.1",
            "-addext",
            "subjectAltName=IP:127.0.0.1",
        ],
        check=True,
        capture_output=True,
    )
    state: dict[str, Any] = {"mode": "success", "requests": []}

    class Handler(http.server.BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: object) -> None:
            return

        def _cors(self, allow: bool) -> dict[str, str]:
            if not allow:
                return {}
            origin = self.headers.get("Origin", "*")
            return {
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Headers": "authorization,content-type",
                "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
                "Access-Control-Max-Age": "0",
                "Vary": "Origin",
            }

        def _record(self) -> None:
            state["requests"].append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {
                        key.lower(): value
                        for key, value in self.headers.items()
                    },
                }
            )

        def _json_response(
            self, status: int, payload: dict[str, Any], allow_cors: bool = True
        ) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            for key, value in self._cors(allow_cors).items():
                self.send_header(key, value)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_OPTIONS(self) -> None:
            self._record()
            if state["mode"] == "cors":
                self.send_response(403)
                self.send_header("Content-Length", "0")
                self.end_headers()
                return
            self.send_response(204)
            for key, value in self._cors(True).items():
                self.send_header(key, value)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            self._record()
            self._json_response(
                503, {"error": {"message": "model list unavailable"}}
            )

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            body = self.rfile.read(length).decode("utf-8") if length else ""
            state["requests"].append(
                {
                    "method": self.command,
                    "path": self.path,
                    "headers": {
                        key.lower(): value
                        for key, value in self.headers.items()
                    },
                    "body": body,
                }
            )
            mode = state["mode"]
            if mode == "cors":
                self._json_response(
                    200, {"choices": [{"message": {"content": "{}"}}]}, False
                )
                return
            content = json.dumps(
                {
                    "summary": (
                        "Custom no usage"
                        if mode == "no_usage"
                        else "Custom local summary"
                    ),
                    "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                    "alternatives": "candidate lines",
                    "uncertainty": "limited",
                }
            )
            if mode == "malformed":
                content = "{not-json"
            response: dict[str, Any] = {
                "choices": [
                    {
                        "finish_reason": "stop",
                        "message": {
                            "content": content,
                            "reasoning_content": "SECRET-LOCAL-REASONING",
                        },
                    }
                ]
            }
            if mode != "no_usage":
                response["usage"] = {
                    "prompt_tokens": 3,
                    "completion_tokens": 6,
                    "completion_tokens_details": {"reasoning_tokens": 4},
                    "total_tokens": 9,
                }
            self._json_response(200, response)

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(certificate, private_key)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    port = int(server.server_address[1])
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield {
        "url": f"https://127.0.0.1:{port}/v1",
        "state": state,
    }
    server.shutdown()
    thread.join(timeout=10)
    server.server_close()


@pytest.fixture(scope="module")
def playwright_instance():
    with sync_playwright() as playwright:
        yield playwright


@pytest.fixture(scope="module")
def browser(playwright_instance):
    instance = playwright_instance.chromium.launch()
    yield instance
    instance.close()


@pytest.fixture
def browser_page(browser) -> Iterator[Page]:
    context = browser.new_context(locale="en-US", ignore_https_errors=True)
    page = context.new_page()
    page.set_default_timeout(30_000)
    page.on("dialog", lambda dialog: dialog.accept())
    yield page
    context.close()


@pytest.fixture(scope="module", params=["chromium", "firefox", "webkit"])
def cross_browser(
    playwright_instance, request
) -> Iterator[tuple[str, Browser]]:
    instance = getattr(playwright_instance, request.param).launch()
    yield request.param, instance
    instance.close()


@pytest.fixture
def cross_browser_page(cross_browser) -> Iterator[tuple[str, Page]]:
    name, browser = cross_browser
    context = browser.new_context(locale="en-US", ignore_https_errors=True)
    page = context.new_page()
    page.set_default_timeout(30_000)
    page.on("dialog", lambda dialog: dialog.accept())
    yield name, page
    context.close()


def test_real_browser_engine_analyzes_cancels_and_restarts(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    console_errors: list[str] = []
    page.on(
        "console",
        lambda message: (
            console_errors.append(message.text)
            if message.type == "error"
            else None
        ),
    )
    page.goto(f"{live_analysis_url}/analysis")

    expect(page.get_by_role("heading", level=1)).to_have_text(
        "Position analysis"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()

    status = page.locator("[data-analysis-status]")
    expect(status).to_contain_text("Analyzing", timeout=30_000)
    expect(page.get_by_role("button", name="Cancel")).to_be_enabled()
    page.get_by_role("button", name="Cancel").click()
    expect(status).to_contain_text("Analysis cancelled")
    expect(page.get_by_role("button", name="Restart")).to_be_enabled()

    page.get_by_role("button", name="Restart").click()
    expect(status).to_contain_text("Analysis complete", timeout=30_000)
    expect(page.locator("[data-analysis-evaluation]")).not_to_be_empty()
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    expect(page.locator("[data-analysis-depth]")).not_to_be_empty()
    expect(page.locator("[data-analysis-nps]")).not_to_be_empty()
    expect(page.locator("[data-analysis-root-move]")).not_to_be_empty()
    board_source = page.locator("[data-analysis-board]").get_attribute("src")
    assert board_source is not None
    assert board_source.startswith("data:image/svg+xml;base64,")
    candidate_moves = page.locator(".candidate-line-moves").first.inner_text()
    assert candidate_moves.strip()
    assert "e2e4" not in candidate_moves

    assert console_errors == []


def test_browser_unlimited_budget_remains_cancellable(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("[data-setting-time-budget]").select_option("unlimited")
    page.locator("#analysis-fen").fill(_COMPLEX_FEN)
    page.get_by_role("button", name="Start analysis").click()
    cancel = page.get_by_role("button", name="Cancel")
    expect(cancel).to_be_enabled(timeout=30_000)
    cancel.click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis cancelled", timeout=30_000
    )


def test_browser_engine_uses_depth16_time_budget_and_wdl(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    worker_messages = _track_worker_messages(
        page, "__analysisWorkerMessages"
    )
    page.goto(f"{live_analysis_url}/analysis")
    expect(page.locator("[data-setting-time-budget]")).to_have_value(
        "2000"
    )
    page.locator("[data-setting-multipv]").select_option("1")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    messages = page.evaluate(f"() => {worker_messages}")
    assert "setoption name UCI_ShowWDL value true" in messages
    assert "setoption name MultiPV value 3" in messages
    assert "go depth 16 movetime 2000" in messages
    expect(page.locator("[data-candidate-line]")).to_have_count(1)


def test_browser_unlimited_budget_reaches_depth16_without_movetime(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    worker_messages = _track_worker_messages(
        page, "__analysisWorkerMessages"
    )
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("[data-setting-time-budget]").select_option("unlimited")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    messages = page.evaluate(f"() => {worker_messages}")
    assert "go depth 16" in messages
    assert not any("movetime" in message for message in messages)
    workspace = json.loads(_unified_workspace_record_text(page))
    current = workspace["current"]
    assert current["engine"]["timeBudget"] is None
    assert current["result"]["engine"]["reached_depth"] == 16
    assert current["result"]["engine"]["time_capped"] is False
    expect(page.locator("[data-analysis-provenance]")).to_contain_text(
        "Time budget Unlimited"
    )


def test_browser_short_budget_records_time_capped_metadata(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("[data-setting-time-budget]").select_option("500")
    page.locator("#analysis-fen").fill(_COMPLEX_FEN)
    page.locator("#analysis-move").fill("Bb7")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    workspace = json.loads(_unified_workspace_record_text(page))
    current = workspace["current"]
    metadata = current["result"]["assessment"]["metadata"]
    assert metadata["depth"] == 16
    assert metadata["time_budget_ms"] == 500
    assert metadata["reached_depth"] < 16
    assert metadata["time_capped"] is True
    assert current["engine"]["timeBudget"] == 500
    assert current["engine"]["depth"] == 16
    assert current["result"]["engine"]["reached_depth"] == metadata[
        "reached_depth"
    ]
    assert current["result"]["engine"]["time_capped"] is True
    provenance = page.locator("[data-analysis-provenance]")
    expect(provenance).to_contain_text("Time budget 500 ms")
    expect(provenance).to_contain_text("Reached depth")
    expect(provenance).to_contain_text("Time-capped")

    with page.expect_download() as download_info:
        page.locator("[data-position-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(
        encoding="utf-8"
    )
    assert "Time budget 500 ms" in pgn_content
    assert "Reached depth" in pgn_content
    assert "Time-capped positions 1" in pgn_content
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(
        encoding="utf-8"
    )
    assert "**Time budget:** 500 ms" in markdown
    assert "**Reached depth:**" in markdown
    assert "**Time-capped:** 1" in markdown


def test_browser_falls_back_to_estimated_evidence_without_native_wdl(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def discard_wdl(route) -> None:
        body = route.request.post_data_json
        for key in ("lines", "after_lines"):
            for line in body.get(key, []):
                line["wdl"] = None
        route.continue_(post_data=json.dumps(body))

    page.route("**/tools/analysis/assess", discard_wdl)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    expect(page.locator("[data-analysis-evidence]")).to_have_text(
        "Estimated WDL evidence"
    )
    _select_analysis_tab(page, "assessment")
    expect(page.locator("[data-assessment-evidence]")).to_have_text(
        "Estimated WDL evidence"
    )
    expect(page.locator("[data-assessment-wdl]")).to_be_hidden()
    expect(page.locator("[data-assessment-turning]")).to_contain_text(
        "Degraded"
    )
    page.unroute("**/tools/analysis/assess", discard_wdl)


def test_browser_names_the_mating_side_for_a_mate_evaluation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")

    def mate_lines(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "lines": [
                        {
                            "rank": 1,
                            "depth": 16,
                            "evaluation": {
                                "kind": "mate",
                                "value": 3,
                                "text": "+M3",
                            },
                            "moves": [{"uci": "e2e4", "san": "e4"}],
                        }
                    ]
                }
            ),
        )

    page.route("**/tools/analysis/lines", mate_lines)
    try:
        page.locator("#analysis-fen").fill(_START_FEN)
        page.get_by_role("button", name="Start analysis").click()
        expect(page.locator("[data-analysis-status]")).to_contain_text(
            "Analysis complete", timeout=30_000
        )
        expect(page.locator("[data-analysis-evaluation]")).to_have_text(
            "+M3 · White has a forced mate."
        )
    finally:
        page.unroute("**/tools/analysis/lines", mate_lines)


def test_browser_labels_a_mate_loss_without_a_fake_centipawn_value(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")

    def mate_loss_assessment(route) -> None:
        line = {
            "rank": 1,
            "depth": 16,
            "evaluation": {"kind": "cp", "value": 0, "text": "0.00"},
            "moves": [{"uci": "e2e4", "san": "e4", "fen": _AFTER_E4_FEN}],
        }
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "schema_version": 2,
                    "rules_version": "wdl-2026-11-27",
                    "wdl_status": "estimated",
                    "lines": [line],
                    "assessment": {
                        "move_class": "blunder",
                        "tags": [],
                        "loss_pct": 50.0,
                        "win_before_S": 0.5,
                        "win_after_S": 0.0,
                        "wdl_before_S": None,
                        "wdl_after_S": None,
                        "turning_score": None,
                        "turning_level": "degraded",
                        "possible_decisive_turn": True,
                        "delta_cp": None,
                        "eval_before_cp_S": 0,
                        "eval_after_cp_S": None,
                        "mate_before_S": None,
                        "mate_after_S": -2,
                        "second_best_loss_pct": None,
                        "is_key": True,
                        "key_reasons": ["move_quality", "turning_point"],
                        "cpl": None,
                        "mate_loss": True,
                        "only_legal_move": False,
                        "best_move": {
                            "uci": "d2d4",
                            "san": "d4",
                            "fen": _AFTER_E4_FEN,
                        },
                        "actual_move": {
                            "uci": "e2e4",
                            "san": "e4",
                            "fen": _AFTER_E4_FEN,
                        },
                        "best_evaluation": {
                            "kind": "cp",
                            "value": 0,
                            "text": "0.00",
                        },
                        "actual_evaluation": {
                            "kind": "mate",
                            "value": -2,
                            "text": "-M2",
                        },
                        "terminal": None,
                        "metadata": {
                            "schema_version": 2,
                            "rules_version": "wdl-2026-11-27",
                            "depth": 16,
                            "multipv": 3,
                            "wdl_status": "estimated",
                        },
                    },
                }
            ),
        )

    page.route("**/tools/analysis/assess", mate_loss_assessment)
    try:
        page.locator("#analysis-fen").fill(_START_FEN)
        page.locator("#analysis-move").fill("e4")
        page.get_by_role("button", name="Start analysis").click()
        expect(page.locator("[data-analysis-status]")).to_contain_text(
            "Analysis complete", timeout=30_000
        )
        _select_analysis_tab(page, "assessment")
        expect(page.locator("[data-assessment-cpl]")).to_have_text(
            "Mate loss"
        )
        expect(page.locator("[data-assessment-loss-pct]")).to_have_text(
            "50.0%"
        )
        expect(page.locator("[data-assessment-evidence]")).to_have_text(
            "Estimated WDL evidence"
        )
        expect(page.locator("[data-assessment-turning]")).to_have_text(
            "Degraded"
        )
        expect(
            page.locator("[data-assessment-turning-note]")
        ).to_be_visible()
        expect(page.locator("[data-assessment-key-badge]")).to_be_visible()
        expect(page.locator("[data-assessment-best-pv]")).not_to_be_empty()
        expect(page.locator("[data-position-facts] h4").first).to_have_text(
            "Exact facts"
        )
        expect(page.locator("[data-position-facts]")).not_to_contain_text("{")
        page.set_viewport_size({"width": 390, "height": 844})
        assert page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
        )
    finally:
        page.unroute("**/tools/analysis/assess", mate_loss_assessment)


def test_browser_reports_an_engine_start_failure(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")

    def fail_engine(route) -> None:
        route.abort()

    page.route("**/stockfish-19-lite-*.js", fail_engine)
    try:
        page.locator("#analysis-fen").fill(_START_FEN)
        page.get_by_role("button", name="Start analysis").click()
        expect(page.locator("[data-analysis-error]")).to_have_text(
            "Stockfish could not start or stopped unexpectedly. Reload the page and check that this browser supports Web Workers and WebAssembly.",
            timeout=30_000,
        )
        expect(page.locator("[data-analysis-status]")).to_have_text(
            "Analysis stopped."
        )
    finally:
        page.unroute("**/stockfish-19-lite-*.js", fail_engine)


def test_browser_assesses_an_actual_move_and_shows_its_facts(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-analysis-evidence]")).to_have_text(
        "Native WDL evidence"
    )
    _select_analysis_tab(page, "assessment")
    assessment = page.locator("[data-analysis-assessment]")
    expect(assessment).to_be_visible()
    expect(page.locator("[data-assessment-actual]")).to_have_text("e4 (e2e4)")
    expect(page.locator("[data-assessment-best]")).not_to_be_empty()
    expect(page.locator("[data-assessment-quality]")).to_have_text("")
    expect(page.locator("[data-assessment-loss-pct]")).to_have_text(
        re.compile(r"^\d+\.\d%$")
    )
    expect(page.locator("[data-assessment-cpl]")).to_have_text(re.compile(r"^\d+$"))
    expect(page.locator("[data-assessment-evidence]")).to_have_text(
        "Native WDL evidence"
    )
    expect(page.locator("[data-assessment-wdl]")).to_be_visible()
    expect(page.locator("[data-assessment-wdl-before]")).to_contain_text("W ")
    expect(page.locator("[data-assessment-turning]")).not_to_be_empty()
    expect(page.locator("[data-analysis-provenance]")).to_contain_text(
        "Stockfish 19"
    )
    expect(page.locator("[data-analysis-provenance]")).to_contain_text(
        "Depth 16"
    )
    expect(page.locator("[data-analysis-provenance]")).to_contain_text(
        "Time budget 2000 ms"
    )
    expect(page.locator("[data-analysis-provenance]")).to_contain_text(
        "Reached depth"
    )
    expect(page.locator("[data-assessment-after-fen]")).to_have_text(
        _AFTER_E4_FEN
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    expect(page.locator("[data-analysis-root-move]")).to_have_text(
        re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$")
    )
    assert page.locator("#analysis-fen").input_value() == _START_FEN
    assert page.locator("#analysis-move").input_value() == "e4"


def test_browser_shows_terminal_outcome_for_an_actual_move(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_FOOLS_MATE_SETUP_FEN)
    page.locator("#analysis-move").fill("Qh4#")
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "assessment")
    expect(page.locator("[data-assessment-actual]")).to_have_text(
        "Qh4# (d8h4)"
    )
    expect(page.locator("[data-assessment-quality]")).to_have_text("")
    expect(page.locator("[data-assessment-tags]")).to_have_text("Best")
    expect(page.locator("[data-assessment-outcome]")).to_have_text(
        "Checkmate — Black wins."
    )
    expect(page.locator("[data-assessment-outcome]")).to_be_visible()


def test_browser_marks_a_forced_actual_move(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_FORCED_CAPTURE_FEN)
    page.locator("#analysis-move").fill("Kxb2")
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "assessment")
    expect(page.locator("[data-assessment-quality]")).to_have_text("")
    expect(page.locator("[data-assessment-tags]")).to_have_text("Best")
    expect(page.locator("[data-assessment-only-legal]")).to_be_visible()
    expect(page.locator("[data-assessment-cpl]")).to_have_text("0")
    expect(page.locator("[data-assessment-outcome]")).to_have_text(
        "Draw by insufficient material."
    )


def test_browser_reports_an_illegal_actual_move_as_a_field_error(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e5")
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-move-error]")).to_have_text(
        "That move is not legal in this Position."
    )
    expect(page.locator("[data-analysis-status]")).to_have_text(
        "Enter a Full FEN to begin."
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()


def test_browser_steps_through_candidate_lines_without_mutating_input(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    board = page.locator("[data-analysis-board]")
    original_board = board.get_attribute("src")
    assert original_board is not None
    _select_analysis_tab(page, "lines")

    page.locator("[data-candidate-line-button]").first.click()
    playback = page.locator("[data-analysis-playback]")
    expect(playback).to_be_visible()
    expect(page.locator("[data-playback-status]")).to_contain_text("#1 · 1/")
    expect(board).not_to_have_attribute("src", original_board)
    first_board = board.get_attribute("src")

    page.get_by_role("button", name="Next").click()
    expect(page.locator("[data-playback-status]")).to_contain_text("#1 · 2/")
    expect(board).not_to_have_attribute("src", first_board)

    page.get_by_role("button", name="Previous").click()
    expect(page.locator("[data-playback-status]")).to_contain_text("#1 · 1/")
    expect(board).to_have_attribute("src", first_board)

    expect(page.locator("[data-analysis-telemetry]")).to_be_hidden()
    expect(page.locator(".analysis-summary")).to_be_hidden()

    page.get_by_role("button", name="Return to original Position").click()
    expect(page.locator("[data-playback-status]")).to_contain_text("#1 · 0/")
    expect(board).to_have_attribute("src", original_board)
    expect(page.locator("[data-analysis-telemetry]")).to_be_visible()
    expect(page.locator(".analysis-summary")).to_be_visible()
    assert page.locator("#analysis-fen").input_value() == _START_FEN

    second_line = page.locator("[data-candidate-line-button]").nth(1)
    second_line.click()
    expect(second_line).to_have_attribute("aria-pressed", "true")
    playback_status = page.locator("[data-playback-status]")
    expect(playback_status).to_contain_text("#2 · 1/")
    status_text = playback_status.inner_text()
    steps_match = re.search(r"1/(\d+)", status_text)
    assert steps_match is not None
    total_steps = int(steps_match.group(1))
    for step in range(2, total_steps + 1):
        page.get_by_role("button", name="Next").click()
        expect(playback_status).to_contain_text(f"#2 · {step}/{total_steps}")
    expect(page.get_by_role("button", name="Next")).to_be_disabled()
    expect(page.get_by_role("button", name="Return to original Position")).to_be_enabled()


def test_browser_restart_during_search_does_not_reuse_the_old_job(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_COMPLEX_FEN)
    page.get_by_role("button", name="Start analysis").click()

    status = page.locator("[data-analysis-status]")
    expect(status).to_contain_text("Analyzing", timeout=30_000)
    page.get_by_role("button", name="Restart").click()

    expect(status).to_contain_text("Analysis complete", timeout=30_000)
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    assert page.locator("[data-analysis-result]").get_attribute("hidden") is None


def test_browser_shows_terminal_result_without_candidate_lines(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_CHECKMATE_FEN)
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-terminal]")).to_have_text(
        "Checkmate — Black wins."
    )
    expect(page.locator("[data-analysis-status]")).to_have_text(
        "Analysis complete."
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(0)
    expect(page.get_by_role("button", name="Restart")).to_be_disabled()
    workspace = json.loads(_unified_workspace_record_text(page))
    engine = workspace["current"]["result"]["engine"]
    assert engine.get("time_budget_ms") is None
    assert engine["reached_depth"] is None
    assert engine.get("time_capped") is None

    page.reload()
    expect(page.locator("[data-analysis-terminal]")).to_have_text(
        "Checkmate — Black wins."
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    expect(page.locator("[data-analysis-stale]")).to_be_visible()


def test_browser_reports_placement_only_before_starting_engine(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill("8/8/8/8/8/8/4K3/7k")
    page.get_by_role("button", name="Start analysis").click()

    expect(page.locator("[data-analysis-error]")).to_have_text(
        "Use a Full FEN with six fields. Placement only is not enough for analysis."
    )
    expect(page.locator("[data-analysis-status]")).to_have_text(
        "Enter a Full FEN to begin."
    )


def test_browser_analyzes_a_complete_pgn_mainline(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Short"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. e4 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    expect(page.locator("#game_index")).to_be_visible()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    expect(page.get_by_role("button", name="Start Game Analysis")).to_be_visible()
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-game-title]")).to_be_visible()
    expect(page.locator("[data-game-title]")).to_contain_text("Alice")
    expect(page.locator("[data-game-telemetry]")).to_be_visible()
    expect(page.locator("[data-game-depth]")).not_to_be_empty()
    expect(page.locator("[data-game-nps]")).not_to_be_empty()
    expect(page.locator("[data-game-root-move]")).not_to_be_empty()
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_be_visible()
    page.locator("[data-game-moves] [data-ply='1']").click()
    expect(page.locator("[data-game-quality]")).not_to_be_empty()
    expect(page.locator("[data-game-lines] .candidate-line")).not_to_have_count(0)
    _select_analysis_tab(page, "lines")
    first_line = page.locator("[data-game-lines] .candidate-line").first
    line_button = first_line.locator("button.candidate-line-select")
    expect(line_button).to_contain_text("#1")
    line_button.click()
    expect(line_button).to_have_attribute("aria-pressed", "true")
    playback = page.locator("[data-game-playback]")
    playback_status = page.locator("[data-game-playback-status]")
    expect(playback).to_be_visible()
    expect(playback_status).to_contain_text("#1 · 0/")
    page.locator("[data-game-playback-next]").click()
    expect(playback_status).to_contain_text("#1 · 1/")
    page.locator("[data-game-playback-prev]").click()
    expect(playback_status).to_contain_text("#1 · 0/")
    page.locator("[data-game-playback-reset]").click()
    expect(playback).to_be_hidden()
    expect(page.locator("[data-game-quality]")).not_to_be_empty()
    _select_analysis_tab(page, "plies")
    expect(page.locator("[data-game-exact]")).not_to_be_empty()
    expect(page.locator("[data-game-indicators]")).not_to_be_empty()
    expect(page.locator("#pgn")).to_have_value(
        '[Event "Short"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. e4 *\n'
    )
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_analyzes_a_game_from_a_fen_position_with_mate_side(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[SetUp "1"]\n'
        f'[FEN "{_FOOLS_MATE_SETUP_FEN}"]\n'
        '[White "A"]\n[Black "B"]\n[Result "0-1"]\n\n'
        "2... Qh4# 0-1\n"
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    move = page.locator("[data-game-moves] [data-ply='1']")
    expect(move).to_contain_text("2... Qh4#")
    evaluation = page.locator("[data-game-evaluation]")
    expect(evaluation).to_contain_text("Black has a forced mate.")
    expect(evaluation).not_to_contain_text("0.00")
    move.click()
    expect(page.locator("[data-game-exact]")).not_to_be_empty()
    expect(page.locator("[data-game-indicators]")).not_to_be_empty()


def test_browser_cancels_and_continues_a_game_queue(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Two moves"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. e4 e5 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analyzing Position", timeout=20_000
    )
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis cancelled"
    )
    continue_button = page.get_by_role("button", name="Continue")
    expect(continue_button).to_be_enabled()
    continue_button.click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-game-moves] [data-ply]")).to_have_count(3)
    page.locator("[data-graph-ply='2']").click()
    expect(page.locator("[data-game-detail]")).to_be_visible()
    expect(page.locator("[data-game-detail-actual]")).to_contain_text("e5")


def test_browser_applies_local_multipv_and_resource_settings(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.evaluate("window.chessfenUiMarker = 42")
    expect(page.locator("[data-setting-time-budget]")).to_have_value(
        "2000"
    )
    page.locator("[data-setting-time-budget]").select_option("500")
    stored_settings = page.evaluate(
        "() => JSON.parse(localStorage.getItem('chessfen.analysis.settings.v1'))"
    )
    assert stored_settings["timeBudget"] == 500
    page.locator("[data-setting-multipv]").select_option("1")
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "checking runtime · depth 16"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "multithreaded · depth 16"
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(1)

    page.locator("[data-setting-resource]").select_option("full")
    expect(page.locator("[data-setting-resource-warning]")).to_be_visible()
    expect(page.locator("[data-engine-provenance]")).to_contain_text(
        "Stockfish 19 · Full"
    )
    expect(page.locator("[data-engine-provenance]")).to_contain_text(
        "Depth 16"
    )
    expect(page.locator("[data-engine-provenance]")).to_contain_text(
        "500 ms"
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()

    page.locator("[data-setting-resource]").select_option("lite")
    page.locator("[data-setting-multipv]").select_option("3")
    assert page.evaluate("window.chessfenUiMarker") == 42
    page.reload()
    expect(page.locator("[data-setting-time-budget]")).to_have_value(
        "500"
    )


def test_browser_restores_a_position_workspace_after_reload_and_new_page(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    page.reload()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    assert page.locator("#analysis-fen").input_value() == _START_FEN
    assert page.locator("#analysis-move").input_value() == "e4"

    second_page = page.context.new_page()
    second_page.set_default_timeout(30_000)
    second_page.goto(f"{live_analysis_url}/analysis")
    expect(second_page.locator("[data-analysis-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    expect(second_page.locator("[data-candidate-line]")).to_have_count(3)
    second_page.close()

    discard = page.locator("[data-workspace-discard]")
    expect(discard).to_be_visible()
    discard.click()
    expect(discard).to_be_hidden()
    page.reload()
    expect(page.locator("[data-analysis-status]")).to_have_text(
        "Enter a Full FEN to begin."
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()


def test_browser_restored_workspace_uses_the_canonical_full_fen(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_NONCANONICAL_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    page.reload()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    expect(page.locator("#analysis-fen")).to_have_value(_CANONICAL_START_FEN)
    expect(page.locator("[data-analysis-stale]")).to_be_hidden()
    expect(page.locator("[data-analysis-result]")).to_be_visible()


def test_browser_migrates_a_legacy_game_workspace_and_offers_resume(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.wait_for_function(
        "() => document.documentElement.dataset.gameWorkspaceReady === 'true'"
    )
    _seed_workspace(page, "game")
    page.reload()
    page.wait_for_function(
        "() => document.documentElement.dataset.gameWorkspaceReady === 'true'"
    )

    expect(page.locator("#pgn")).to_have_value(
        '[White "X"]\n[Black "Y"]\n\n1. e4 *'
    )
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "Analysis rules changed"
    )
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["drafts"]["game"]["pgn"].startswith('[White "X"]')
    assert unified["current"] is None


def test_browser_discards_a_saved_pre_v2_position_result(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    page.evaluate(
        """async (fen) => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put({
              id: "unified-current",
              version: 2,
              drafts: {
                position: { fen, move: "" },
                game: { pgn: "", gameIndex: "" },
              },
              current: {
                source: "position",
                input: { fen, move: "" },
                engine: null,
                settings: { preset: "standard", multipv: 3, resource: "lite" },
                status: "complete",
                result: { position: { fen, board_uri: "" }, lines: [] },
              },
            });
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }""",
        _START_FEN,
    )
    page.reload()
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )

    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis rules changed"
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["current"] is None


def test_browser_discarding_workspace_clears_legacy_and_unified_records(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    _seed_workspace(page, "game")
    page.reload()
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    discard = page.locator("[data-workspace-discard]")
    expect(discard).to_be_visible()
    discard.click()
    expect(discard).to_be_hidden()

    assert json.loads(_workspace_record_text(page)) is None
    assert json.loads(_unified_workspace_record_text(page)) is None

    page.reload()
    expect(page.locator("#analysis-fen")).to_have_value("")
    expect(page.locator("[data-analysis-result]")).to_be_hidden()


def test_browser_old_game_url_opens_the_unified_workspace(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")

    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=game"
    )
    expect(page.get_by_role("heading", level=1)).to_have_text(
        "PGN Game analysis"
    )
    expect(page.locator('[data-analysis-source-link="game"]')).to_have_attribute(
        "aria-current", "page"
    )


def test_browser_game_validation_error_preserves_the_current_result(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.locator("#pgn").fill(
        '[Event "Valid"]\n[White "A"]\n[Black "B"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    page.locator("#pgn").fill("not a pgn")
    page.get_by_role("button", name="Parse PGN").click()
    page.wait_for_load_state("load")
    expect(page.get_by_text("Invalid PGN")).to_be_visible()
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["current"]["source"] == "game"
    assert unified["current"]["gameData"]["white"] == "A"
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_source_switching_preserves_both_drafts(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    engine_requests: list[str] = []

    def track_engine_requests(request) -> None:
        if "/static/vendor/stockfish/" in request.url:
            engine_requests.append(request.url)

    page.on("request", track_engine_requests)
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.wait_for_function(
        "() => document.documentElement.dataset.gameWorkspaceReady === 'true'"
    )
    page.locator("#pgn").fill('[White "Draft"]\n[Black "Game"]\n\n1. e4 *')
    page.get_by_role("link", name="Position analysis").click()
    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=position"
    )
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("link", name="Game analysis").click()
    expect(page).to_have_url(f"{live_analysis_url}/analysis?source=game")
    page.wait_for_function(
        "() => document.documentElement.dataset.gameWorkspaceReady === 'true'"
    )
    expect(page.locator("#pgn")).to_have_value(
        '[White "Draft"]\n[Black "Game"]\n\n1. e4 *'
    )
    page.get_by_role("link", name="Position analysis").click()
    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=position"
    )
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    expect(page.locator("#analysis-fen")).to_have_value(_START_FEN)
    assert engine_requests == []


def test_browser_game_shows_best_great_miss_and_key_ply(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()
    first = fake_analysis["plies"][0]
    first["assessment"]["move_class"] = "normal"
    first["assessment"]["tags"] = ["best", "great"]
    first["assessment"]["is_key"] = False
    first["assessment"]["key_reasons"] = []
    first["is_key"] = False
    first["key_reasons"] = []
    second = copy.deepcopy(first)
    second.update(
        {
            "ply": 2,
            "number": 1,
            "side": "black",
            "uci": "e7e5",
            "san": "e5",
            "is_key": True,
            "key_reasons": ["move_quality"],
        }
    )
    second["assessment"].update(
        {
            "move_class": "blunder",
            "tags": ["miss"],
            "is_key": True,
            "key_reasons": ["move_quality"],
        }
    )
    second["exact_facts"] = {
        "before_fen": _START_FEN,
        "after_fen": _AFTER_E4_FEN,
        "piece": "pawn",
        "captured_piece": None,
        "captured_color": None,
        "promotion": None,
        "is_capture": False,
        "is_check": False,
        "is_checkmate": False,
        "is_castling": False,
        "material_change": {
            "white_points": 0,
            "black_points": 0,
            "white_pieces": 0,
            "black_pieces": 0,
        },
        "legal_move_count": 20,
        "castling_rights_before": "KQkq",
        "castling_rights": "KQkq",
        "attacked_before": [
            {
                "square": "e4",
                "piece": "pawn",
                "color": "white",
                "attackers": 4,
            }
        ]
        * 8,
        "attacked_after": [],
    }
    second["indicators"] = {
        "doubled_pawns": 0,
        "isolated_pawns": 0,
        "passed_pawns": 1,
        "open_files": 2,
        "king_zone_attackers": 3,
        "pawn_structure_change": {
            "doubled_pawns": 0,
            "isolated_pawns": 0,
            "passed_pawns": 1,
            "open_files": 2,
        },
    }
    fake_analysis["plies"].append(second)
    fake_analysis["key_plies"] = [2]
    fake_analysis["evaluations"].append(
        {"kind": "cp", "value": 10, "text": "+0.10"}
    )
    fake_analysis["summary"] = {"normal": 1, "blunder": 1, "best": 1, "great": 1, "miss": 1, "key": 1}

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 e5 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    expect(page.locator("[data-game-evidence]")).to_have_text(
        "Native WDL evidence"
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Depth 16"
    )
    expect(page.locator("[data-game-provenance]")).to_have_attribute(
        "role", "status"
    )
    expect(page.locator("[data-game-provenance]")).to_have_attribute(
        "aria-live", "polite"
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Time budget 2000 ms"
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Reached depth"
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Time-capped"
    )
    workspace = json.loads(_unified_workspace_record_text(page))
    searched = [
        entry
        for entry in workspace["current"]["engine"]["completed"]
        if isinstance(entry.get("reachedDepth"), int)
    ]
    capped = sum(1 for entry in searched if entry.get("timeCapped"))
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        f"Time-capped {capped}/{len(searched)}"
    )
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_contain_text(
        "Best"
    )
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_contain_text(
        "Great"
    )
    expect(page.locator("[data-game-moves] [data-ply='2']")).to_contain_text(
        "Blunder"
    )
    expect(page.locator("[data-game-moves] [data-ply='2']")).to_contain_text(
        "Miss"
    )
    page.locator("[data-game-key-filter]").check()
    expect(
        page.locator("[data-game-moves] [data-ply]:not([data-ply='0'])")
    ).to_have_count(1)
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_have_count(0)
    page.locator("[data-game-moves] [data-ply='2']").click()
    expect(page.locator("[data-game-quality]")).to_have_text(
        "Blunder · Miss"
    )
    expect(page.locator("[data-game-detail]")).to_be_visible()
    expect(page.locator("[data-game-detail-badges]")).to_contain_text("Miss")
    expect(page.locator("[data-game-detail-pv]")).not_to_be_empty()
    expect(page.locator("[data-game-detail-wdl-before]")).to_contain_text(
        "W "
    )
    expect(page.locator("[data-game-exact] h4")).to_have_text(
        "Exact facts"
    )
    expect(page.locator("[data-game-indicators] h4")).to_have_text(
        "Heuristic indicators"
    )
    expect(page.locator("[data-game-exact]")).not_to_contain_text("{")
    expect(page.locator("[data-game-indicators]")).not_to_contain_text("{")
    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )
    assert page.evaluate(
        """() => {
          const boxes = [...document.querySelectorAll(
            "[data-game-exact] .analysis-fact-list > div"
          )].map((node) => node.getBoundingClientRect());
          return boxes.every((left, index) =>
            boxes.every((right, other) =>
              index === other ||
              left.right <= right.left ||
              right.right <= left.left ||
              left.bottom <= right.top ||
              right.bottom <= left.top
            )
          );
        }"""
    )
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_source_switching_preserves_the_selected_game(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.locator("#pgn").fill(_PGN_TWO_GAMES)
    page.get_by_role("button", name="Parse PGN").click()
    page.locator("#game_index").select_option("1")
    page.get_by_role("link", name="Position analysis").click()
    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=position"
    )
    page.get_by_role("link", name="Game analysis").click()
    expect(page).to_have_url(f"{live_analysis_url}/analysis?source=game")
    page.get_by_role("button", name="Parse PGN").click()
    expect(page.locator("#game_index")).to_have_value("1")


def test_browser_game_result_becomes_stale_after_pgn_edit(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/analysis?source=game")
    page.locator("#pgn").fill(
        '[Event "Stale"]\n[White "A"]\n[Black "B"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=game"
    )
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-game-result-source]")).to_have_text(
        "Game analysis"
    )

    page.locator("#pgn").fill(
        '[Event "Stale"]\n[White "A"]\n[Black "B"]\n\n1. d4 *'
    )
    expect(page.locator("[data-game-stale]")).to_be_visible()
    expect(page.locator("[data-game-result]")).to_be_visible()
    expect(
        page.locator("[data-game-explanation-generate]")
    ).to_be_disabled()
    expect(page.locator("[data-game-batch-preview]")).to_be_disabled()
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_unified_workspace_labels_the_result_and_marks_it_stale(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/analysis")
    expect(page.locator("[data-analysis-source-nav]")).to_be_visible()
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-analysis-result-source]")).to_have_text(
        "Position analysis"
    )

    page.locator("#analysis-fen").fill(_AFTER_E4_FEN)
    stale = page.locator("[data-analysis-stale]")
    expect(stale).to_be_visible()
    expect(stale).to_contain_text("Stale")
    expect(page.locator("[data-analysis-result]")).to_be_visible()
    expect(page.locator("[data-explanation-generate]")).to_be_disabled()
    expect(page.locator("[data-position-summary-preview]")).to_be_disabled()

    page.locator("#analysis-fen").fill("not a position")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-error]")).to_have_text("Invalid FEN.")
    expect(page.locator("[data-analysis-result]")).to_be_visible()
    expect(stale).to_be_visible()

    page.locator("#analysis-fen").fill(_START_FEN)
    expect(stale).to_be_hidden()
    expect(page.locator("[data-explanation-generate]")).to_be_enabled()
    expect(page.locator("[data-position-summary-preview]")).to_be_enabled()


def test_browser_migrates_a_legacy_position_workspace_without_reusing_results(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.wait_for_selector(
        "[data-analysis-root][data-workspace-ready='true']"
    )
    page.evaluate(
        """async (fen) => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put({
              id: "current",
              version: 1,
              kind: "position",
              input: { fen, move: "e4" },
              settings: { preset: "fast", multipv: 2, resource: "lite" },
              presentation: { language: "en", audience: "club" },
              status: "complete",
              result: { position: {}, lines: [], assessment: null }
            });
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
          localStorage.setItem("chessfen.analysis.workspace.active", "1");
          localStorage.setItem(
            "chessfen.analysis.settings.v1",
            JSON.stringify({ timeBudget: 500 })
          );
        }""",
        _START_FEN,
    )
    page.reload()

    expect(page.locator("#analysis-fen")).to_have_value(_START_FEN)
    expect(page.locator("#analysis-move")).to_have_value("e4")
    expect(page.locator("[data-setting-multipv]")).to_have_value("2")
    expect(page.locator("[data-setting-resource]")).to_have_value("lite")
    expect(page.locator("[data-setting-time-budget]")).to_have_value("500")
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis rules changed"
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()
    migrated = page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          const read = (key) => new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readonly");
            const request = tx.objectStore("workspaces").get(key);
            request.onsuccess = () => resolve(request.result || null);
            request.onerror = () => reject(request.error);
          });
          const unified = await read("unified-current");
          const legacy = await read("current");
          db.close();
          return { unified, legacy };
        }"""
    )
    assert migrated["legacy"] is None
    assert migrated["unified"]["version"] == 2
    assert migrated["unified"]["drafts"]["position"]["fen"] == _START_FEN
    assert migrated["unified"]["drafts"]["game"] == {"pgn": "", "gameIndex": ""}
    assert migrated["unified"]["current"] is None


def test_browser_restores_a_game_workspace_from_the_get_page(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Restore"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. e4 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    restore = page.locator("[data-workspace-restore]")
    expect(restore).to_be_visible()
    expect(page.locator("[data-game-stale]")).to_be_hidden()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_be_visible()


def test_browser_game_page_workspace_banner_restores_and_discards(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[White "A"]\n[Black "B"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "C"]\n[Black "D"]\n\n1. d4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    banner = page.locator("[data-workspace-restore]")
    expect(banner).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    assert (
        page.evaluate(
            """() => JSON.parse(
              document.querySelector("[data-game-root]").dataset.game
            ).white"""
        )
        == "A"
    )

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "C"]\n[Black "D"]\n\n1. d4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    expect(banner).to_be_visible()
    page.locator("[data-workspace-discard-button]").click()
    expect(banner).to_be_hidden()
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_hidden()


def test_browser_reports_storage_failure_and_still_exports(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.evaluate(
        """() => {
          IDBObjectStore.prototype.put = function () {
            throw new DOMException("quota", "QuotaExceededError");
          };
        }"""
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "not being saved locally"
    )
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "Export them to keep a copy"
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "# ChessFEN Position Analysis" in markdown
    assert "## Candidate Lines" in markdown


def test_browser_reports_a_corrupt_workspace_without_breaking_analysis(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put({ id: "current", version: 99 });
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }"""
    )
    page.reload()
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "could not be read"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )


def test_browser_invalidates_engine_results_after_settings_change(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.locator("[data-setting-multipv]").select_option("2")
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "discarded because engine settings changed"
    )
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Engine settings changed. Start analysis again."
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()
    expect(page.locator("[data-candidate-line]")).to_have_count(0)
    assert page.locator("#analysis-fen").input_value() == _START_FEN


def test_browser_game_settings_change_invalidates_current_result(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    pgn_text = '[White "A"]\n[Black "B"]\n\n1. e4 *\n'
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(pgn_text)
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.locator("[data-setting-time-budget]").select_option("500")
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Engine settings changed. Start analysis again."
    )
    expect(page.locator("[data-game-result]")).to_be_hidden()
    expect(page.locator("[data-game-provenance]")).to_be_hidden()
    expect(page.locator("#pgn")).to_have_value(pgn_text)
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["current"] is None
    assert unified["drafts"]["game"]["pgn"] == pgn_text


def test_browser_discards_a_saved_result_without_budget_snapshot(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.evaluate(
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
          delete record.current.engine.timeBudget;
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put(record);
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }"""
    )
    page.reload()
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "discarded because engine settings changed"
    )
    expect(page.locator("[data-analysis-result]")).to_be_hidden()
    assert page.locator("#analysis-fen").input_value() == _START_FEN
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["current"] is None


def test_browser_discards_a_saved_game_result_without_budget_snapshot(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    pgn_text = (
        '[Event "Old"]\n[White "A"]\n[Black "B"]\n\n1. e4 e5 *\n'
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(pgn_text)
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.evaluate(
        """async (pgn) => {
          const root = document.querySelector("[data-game-root]");
          const gameData = JSON.parse(root.dataset.game);
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put({
              id: "unified-current",
              version: 2,
              drafts: {
                position: { fen: "", move: "" },
                game: { pgn, gameIndex: "0" },
              },
              current: {
                source: "game",
                input: { pgn, gameIndex: "0" },
                settings: {
                  multipv: 3,
                  resource: "lite",
                  timeBudget: 2000,
                },
                engine: {
                  name: "Stockfish",
                  version: "19.0.1",
                  resource: "lite",
                  runtime: "single-threaded",
                  mixed: false,
                  fallback: false,
                  multipv: 3,
                  engineMultipv: 3,
                  depth: 16,
                  completed: [],
                  wdlFallback: false,
                },
                presentation: { language: "en", audience: "club" },
                status: "incomplete",
                result: null,
                gameData,
                explanations: {},
                summaryExplanation: null,
                summaryMeta: null,
                usageTotals: {
                  prompt: 0,
                  completion: 0,
                  reasoning: 0,
                  total: 0,
                },
              },
            });
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }""",
        pgn_text,
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "discarded because engine settings changed"
    )
    expect(page.locator("[data-game-result]")).to_be_hidden()
    expect(page.locator("#pgn")).to_have_value(pgn_text)
    unified = json.loads(_unified_workspace_record_text(page))
    assert unified["current"] is None
    assert unified["drafts"]["game"]["pgn"] == pgn_text


def test_browser_resumes_the_first_incomplete_game_position(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Resume"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. e4 e5 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        re.compile(r"Analyzing Position [23]/3")
    )
    page.get_by_role("button", name="Cancel").click()
    expect(page.locator("[data-game-status]")).to_contain_text("cancelled")

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        re.compile(r"Restored [12]/3 Positions")
    )
    continue_button = page.get_by_role("button", name="Continue")
    expect(continue_button).to_be_enabled()
    continue_button.click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )


def test_browser_applies_engine_settings_without_page_reload(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    before_url = page.url
    page.locator("[data-setting-multipv]").select_option("2")
    assert page.url == before_url
    expect(page.locator("[data-analysis-result]")).to_be_hidden()
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "discarded"
    )
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )


def test_browser_confirms_start_over_existing_game_results(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    dialogs: list[str] = []
    page.on("dialog", lambda dialog: dialogs.append(dialog.message))
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    assert any("Restart analysis" in message for message in dialogs)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_requires_confirmation_before_restart(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    dialogs: list[str] = []
    page.on("dialog", lambda dialog: dialogs.append(dialog.message))
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.get_by_role("button", name="Restart").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    assert any("Restart analysis" in message for message in dialogs)


def test_browser_game_source_preserves_position_draft_without_prompt(
    browser, live_analysis_url: str
) -> None:
    context = browser.new_context(locale="en-US")
    page = context.new_page()
    page.set_default_timeout(30_000)
    dialogs: list[str] = []

    def accept_dialog(dialog) -> None:
        dialogs.append(dialog.message)
        dialog.accept()

    page.on("dialog", accept_dialog)
    try:
        page.goto(f"{live_analysis_url}/analysis")
        page.wait_for_selector(
            "[data-analysis-root][data-workspace-ready='true']"
        )
        _seed_workspace(page, "position")
        page.reload()
        page.wait_for_selector(
            "[data-analysis-root][data-workspace-ready='true']"
        )

        page.goto(f"{live_analysis_url}/tools/analysis/pgn")
        expect(page).to_have_url(
            f"{live_analysis_url}/analysis?source=game"
        )
        page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
        page.get_by_role("button", name="Parse PGN").click()
        page.get_by_role("button", name="Open Game").click()
        page.wait_for_load_state("load")
        page.wait_for_selector("[data-game-root][data-game-ready='true']")
        assert dialogs == []

        page.get_by_role("button", name="Start Game Analysis").click()
        expect(page.locator("[data-game-status]")).to_contain_text(
            "Analysis complete", timeout=30_000
        )
        workspace = json.loads(_unified_workspace_record_text(page))
        assert workspace["drafts"]["position"]["fen"] == _START_FEN
        assert workspace["current"]["source"] == "game"
        page.get_by_role("link", name="Position analysis").click()
        expect(page).to_have_url(
            f"{live_analysis_url}/analysis?source=position"
        )
        expect(
            page.locator('[data-source-current="game"]')
        ).to_be_visible()
        expect(
            page.locator('[data-source-current="position"]')
        ).to_be_hidden()
    finally:
        context.close()


def test_browser_parses_new_pgn_from_a_loaded_game_page(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")

    page.locator("#pgn").fill(
        '[White "C"]\n[Black "D"]\n\n1. d4 *\n\n'
        '[White "E"]\n[Black "F"]\n\n1. c4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.wait_for_load_state("load")
    expect(page.locator("#game_index")).to_be_visible()
    expect(page.locator("#game_index option")).to_have_count(2)
    assert page.locator("[data-game-root]").count() == 0


def test_browser_hides_credential_features_in_an_insecure_context(
    browser, live_analysis_url: str
) -> None:
    context = browser.new_context(locale="en-US")
    page = context.new_page()
    page.set_default_timeout(30_000)
    page.add_init_script(
        'Object.defineProperty(window, "isSecureContext", '
        "{ configurable: true, get: () => false });"
    )
    page.on("dialog", lambda dialog: dialog.accept())
    try:
        page.goto(f"{live_analysis_url}/settings")
        expect(page.locator("[data-llm-insecure]")).to_be_visible()
        expect(page.locator("[data-llm-provider]")).to_be_disabled()
        expect(page.get_by_role("button", name="Save LLM Profile")).to_be_disabled()

        page.goto(f"{live_analysis_url}/analysis")
        assert page.evaluate("() => window.isSecureContext") is False
        page.locator("#analysis-fen").fill(_START_FEN)
        page.get_by_role("button", name="Start analysis").click()
        expect(page.locator("[data-analysis-status]")).to_contain_text(
            "Analysis complete", timeout=30_000
        )
        expect(page.locator("[data-explanation-section]")).to_be_hidden()

        page.goto(f"{live_analysis_url}/tools/analysis/pgn")
        page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
        page.get_by_role("button", name="Parse PGN").click()
        page.get_by_role("button", name="Open Game").click()
        page.wait_for_load_state("load")
        page.wait_for_selector("[data-game-root][data-game-ready='true']")
        page.get_by_role("button", name="Start Game Analysis").click()
        expect(page.locator("[data-game-status]")).to_contain_text(
            "Analysis complete", timeout=30_000
        )
        expect(
            page.locator("[data-game-explanation-section]")
        ).to_be_hidden()
    finally:
        context.close()


def test_browser_localizes_dynamic_analysis_settings_messages(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/lang/zh?next=/tools/analysis/pgn")
    expect(page.locator("[data-llm-config-summary]")).to_have_text(
        "尚未配置 LLM Profile。"
    )
    page.locator("[data-setting-multipv]").select_option("2")
    expect(page.locator("[data-engine-runtime]")).to_have_text(
        "设置已保存。请重新打开棋局以应用。"
    )


def test_browser_settings_conditional_fields_and_draft_key(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    requests: list[str] = []

    def provider(route) -> None:
        requests.append(route.request.url)
        if route.request.method == "OPTIONS":
            route.fulfill(
                status=204,
                headers={
                    "Access-Control-Allow-Origin": "*",
                    "Access-Control-Allow-Headers": "authorization,content-type",
                    "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
                },
            )
            return
        route.fulfill(
            status=200,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Content-Type": "application/json",
            },
            body=json.dumps({"data": [{"id": "deepseek-flash"}]}),
        )

    page.route("https://api.deepseek.com/**", provider)
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/settings")
    kimi_region = page.locator("[data-kimi-region-field]")
    custom_dialect = page.locator("[data-custom-dialect-field]")
    expect(kimi_region).to_be_hidden()
    expect(custom_dialect).to_be_hidden()

    page.locator("[data-llm-provider]").select_option("kimi")
    expect(kimi_region).to_be_visible()
    expect(custom_dialect).to_be_hidden()
    page.locator("[data-llm-provider]").select_option("custom")
    expect(kimi_region).to_be_hidden()
    expect(custom_dialect).to_be_visible()

    page.locator("[data-llm-provider]").select_option("deepseek")
    page.locator("[data-llm-model]").fill("deepseek-flash")
    page.locator("[data-llm-api-key]").fill("sk-draft-key")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 1 Models")
    expect(page.locator("[data-llm-credential-state]")).to_have_text(
        "Not stored"
    )

    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")
    expect(page.locator("[data-llm-credential-state]")).to_have_text(
        "Stored · unlocked"
    )
    expect(page.locator("[data-llm-passphrase]")).to_have_value("")

    page.get_by_role("button", name="Lock", exact=True).click()
    expect(page.locator("[data-llm-credential-state]")).to_have_text(
        "Stored · locked"
    )
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Enter the passphrase"
    )
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-credential-state]")).to_have_text(
        "Stored · unlocked"
    )
    page.unroute("https://api.deepseek.com/**", provider)


def test_browser_secures_profile_and_generates_grounded_explanation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    captured: list[dict[str, Any]] = []

    def provider(route) -> None:
        request = route.request
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"data": [{"id": "gpt-5"}]}),
            )
            return
        captured.append(
            {
                "authorization": request.headers.get("authorization"),
                "body": request.post_data_json,
            }
        )
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "控制中心，稳步发展。",
                                        "best_move_rationale": "Candidate Lines 支持中心控制。",
                                        "missed_opportunities": "未发现引擎检测到的着法级遗漏。",
                                        "consequences": "局面继续沿候选变化发展。",
                                        "alternatives": "第二条变化同样合理。",
                                        "uncertainty": "战略判断仅基于已给出的引擎事实。",
                                    }
                                ),
                                "reasoning_content": "SECRET-RAW-REASONING",
                            }
                        }
                    ],
                    "usage": {"total_tokens": 123},
                }
            ),
        )

    page.route("https://api.openai.test/**", provider)
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-base-url]").fill("https://api.openai.test/v1")
    page.locator("[data-llm-model]").fill("gpt-5")
    page.locator("[data-llm-api-key]").fill("sk-test-secret-value")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "saved locally"
    )

    stored = page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-credentials", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          const record = await new Promise((resolve, reject) => {
            const tx = db.transaction("credentials", "readonly");
            const req = tx.objectStore("credentials").get("llm");
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
          });
          db.close();
          return {
            plaintext: JSON.stringify(record).includes("sk-test-secret-value"),
            ciphertextBytes: record.ciphertext.byteLength,
            local: JSON.stringify(localStorage).includes("sk-test-secret-value"),
          };
        }"""
    )
    assert stored["plaintext"] is False
    assert stored["local"] is False
    assert stored["ciphertextBytes"] > 0
    expect(page.locator("[data-llm-credential-state]")).to_contain_text(
        "unlocked"
    )

    page.get_by_role("button", name="Lock", exact=True).click()
    page.locator("[data-llm-passphrase]").fill("wrong passphrase")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Unlock failed")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("unlocked")

    page.goto(f"{live_analysis_url}/analysis")
    expect(page.locator("[data-llm-config-summary]")).to_have_text(
        "openai · gpt-5 · en/club"
    )
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "assessment")
    expect(page.locator("[data-assessment-explain]")).to_be_visible()
    page.locator("[data-assessment-explain]").click()
    expect(
        page.locator('[data-tab-name="explanations"]')
    ).to_have_attribute("aria-selected", "true")
    expect(page.locator("[data-explanation-section]")).to_be_visible()
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "控制中心，稳步发展。"
    )
    expect(page.locator("[data-explanation-best-rationale]")).to_have_text(
        "Candidate Lines 支持中心控制。"
    )
    expect(page.locator("[data-explanation-missed]")).to_have_text(
        "未发现引擎检测到的着法级遗漏。"
    )
    expect(page.locator("[data-explanation-consequences]")).to_have_text(
        "局面继续沿候选变化发展。"
    )
    expect(page.locator("[data-explanation-uncertainty]")).to_have_text(
        "战略判断仅基于已给出的引擎事实。"
    )
    assert captured
    assert captured[0]["authorization"] == "Bearer sk-test-secret-value"
    request_body = captured[0]["body"]
    system_prompt = request_body["messages"][0]["content"]
    assert "best_move_rationale" in system_prompt
    assert "missed_opportunities" in system_prompt
    assert "consequences" in system_prompt
    assert "no engine-detected move-level omission" in system_prompt
    payload = json.loads(
        request_body["messages"][1]["content"].split("\n", 1)[1]
    )
    assert payload["source"] == "position"
    assert payload["schema_version"] == 2
    assert payload["rules_version"] == "wdl-2026-11-27"
    assert payload["wdl_status"] == "native"
    assert "board_uri" not in payload["position"]
    assert payload["assessment"]["move_class"] == "blunder"
    assert payload["assessment"]["actual_move"]["san"] == "e4"
    assert payload["assessment"]["best_move"]["san"] == "d4"
    assert payload["best_line"]["moves"][0]["san"] == "d4"
    assert payload["candidate_lines"][0]["rank"] == 1
    assert request_body["reasoning_effort"] == "high"
    assert request_body["max_completion_tokens"] == 16384
    assert request_body["response_format"] == {"type": "json_object"}
    assert "SECRET-RAW-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-RAW-REASONING" not in workspace
    assert "sk-test-secret-value" not in workspace

    page.reload()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "控制中心，稳步发展。"
    )
    page.evaluate(
        """() => {
          const key = "chessfen.analysis.llm.profile.v1";
          const profile = JSON.parse(localStorage.getItem(key));
          profile.audience = "beginner";
          localStorage.setItem(key, JSON.stringify(profile));
        }"""
    )
    page.reload()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-explanation-stale]")).to_be_visible()
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    stale_markdown = Path(download_info.value.path()).read_text(
        encoding="utf-8"
    )
    assert "## Explanation" not in stale_markdown
    assert "控制中心，稳步发展。" not in stale_markdown
    page.unroute("https://api.openai.test/**", provider)


def test_browser_best_move_explanation_requires_no_omission_claim(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    captured: list[dict[str, Any]] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        captured.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "The actual move is Best.",
                                        "best_move_rationale": (
                                            "The Best line keeps the centre."
                                        ),
                                        "missed_opportunities": (
                                            "The actual move missed a "
                                            "central break."
                                        ),
                                        "consequences": (
                                            "The position stays balanced. "
                                            '<img src=x onerror="window.__xss=1">'
                                        ),
                                        "uncertainty": "Only engine facts.",
                                    }
                                )
                            }
                        }
                    ]
                }
            ),
        )

    page.route("https://api.openai.test/**", provider)
    _route_fake_key_assessment(
        page,
        best_uci="e2e4",
        best_san="e4",
    )
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-missed]")).to_have_text(
        "No engine-detected move-level omission was found."
    )
    expect(page.locator("[data-explanation-consequences]")).to_contain_text(
        '<img src=x onerror="window.__xss=1">'
    )
    assert page.evaluate("() => window.__xss") is None
    assert page.locator("[data-explanation-consequences] img").count() == 0
    body = captured[0]
    assert "no engine-detected move-level omission" in (
        body["messages"][0]["content"]
    )
    payload = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
    assert payload["assessment"]["actual_move"]["uci"] == (
        payload["assessment"]["best_move"]["uci"]
    )
    assert payload["assessment"]["actual_move"]["san"] == (
        payload["assessment"]["best_move"]["san"]
    )
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert (
        "**Missed opportunities:** "
        "No engine-detected move-level omission was found."
    ) in markdown
    assert "The actual move missed a central break." not in markdown
    page.unroute("https://api.openai.test/**", provider)


def test_browser_retries_an_incompatible_position_explanation_once(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    attempts: list[int] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        attempts.append(1)
        content = (
            json.dumps(
                {
                    "summary": "Old contract",
                    "why": "facts",
                    "alternatives": "lines",
                    "uncertainty": "none",
                }
            )
            if len(attempts) == 1
            else json.dumps(
                {
                    "summary": "Retried summary",
                    "best_move_rationale": "facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                    "alternatives": "lines",
                    "uncertainty": "none",
                }
            )
        )
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {"choices": [{"message": {"content": content}}]}
            ),
        )

    page.route("https://api.openai.test/**", provider)
    _route_fake_key_assessment(page)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("wrong passphrase")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "Unlock failed"
    )
    page.locator("[data-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Retried summary"
    )
    assert len(attempts) == 2
    page.unroute("https://api.openai.test/**", provider)


def test_browser_resolves_openai_reasoning_effort(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/settings")
    capabilities = page.locator("[data-llm-capabilities]")
    effort = page.locator("[data-llm-effort]")
    preview = page.locator("[data-llm-preview]")
    reasoning = page.locator("[data-llm-reasoning]")
    expect(capabilities).to_contain_text("unverified for this Model")
    expect(effort).to_be_disabled()
    assert json.loads(preview.inner_text()) == {
        "error": "reasoning_model_unknown"
    }
    reasoning.click()
    assert json.loads(preview.inner_text()) == {
        "error": "reasoning_model_unknown"
    }
    reasoning.check()

    page.locator("[data-llm-model]").fill("gpt-5")
    expect(capabilities).to_contain_text("max is confirmed as high")
    expect(effort).to_be_enabled()
    expect(reasoning).to_be_checked()
    expect(reasoning).to_be_disabled()
    expect(capabilities).to_contain_text("always enabled")
    body = json.loads(preview.inner_text())
    assert body["reasoning_effort"] == "high"
    assert body["max_completion_tokens"] == 16384

    effort.select_option("minimal")
    body = json.loads(preview.inner_text())
    assert body["reasoning_effort"] == "minimal"

    page.locator("[data-llm-model]").fill("gpt-5.1")
    expect(reasoning).to_be_enabled()
    expect(capabilities).to_contain_text("not supported by this Model")
    assert json.loads(preview.inner_text()) == {
        "error": "reasoning_effort_unsupported"
    }
    effort.select_option("high")
    reasoning.click()
    body = json.loads(preview.inner_text())
    assert body["reasoning_effort"] == "none"
    reasoning.check()
    body = json.loads(preview.inner_text())
    assert body["reasoning_effort"] == "high"

    page.locator("[data-llm-model]").fill("o3-mini")
    expect(effort.locator("option[value='minimal']")).to_be_disabled()
    body = json.loads(preview.inner_text())
    assert body["reasoning_effort"] == "high"


def _configure_mock_profile(
    page: Page, live_analysis_url: str, base_url: str = "https://api.openai.test/v1"
) -> None:
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-base-url]").fill(base_url)
    page.locator("[data-llm-model]").fill("gpt-5")
    page.locator("[data-llm-api-key]").fill("sk-test-secret-value")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")


def _configure_openrouter_profile(
    page: Page, live_analysis_url: str
) -> None:
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("openrouter")
    page.locator("[data-llm-model]").fill("openrouter-model")
    page.locator("[data-llm-api-key]").fill("sk-or-test")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")


def _configure_deepseek_profile(
    page: Page,
    live_analysis_url: str,
    model: str = "deepseek-flash",
    reasoning: bool = True,
) -> None:
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("deepseek")
    page.locator("[data-llm-model]").fill(model)
    if not reasoning:
        page.locator("[data-llm-reasoning]").uncheck()
    page.locator("[data-llm-api-key]").fill("sk-ds-test")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")


def _configure_kimi_profile(
    page: Page,
    live_analysis_url: str,
    region: str = "international",
    model: str = "kimi-k3",
    reasoning: bool = True,
) -> None:
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("kimi")
    page.locator("[data-llm-kimi-region]").select_option(region)
    page.locator("[data-llm-model]").fill(model)
    if not reasoning:
        page.locator("[data-llm-reasoning]").uncheck()
    page.locator("[data-llm-api-key]").fill("sk-kimi-test")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")


def _configure_custom_profile(
    page: Page,
    live_analysis_url: str,
    endpoint: str = "https://custom.test/v1",
    model: str = "custom-model",
    dialect: str = "openai",
    budget_field: str = "max_completion_tokens",
    effort: str = "max",
) -> None:
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("custom")
    page.locator("[data-llm-base-url]").fill(endpoint)
    page.locator("[data-llm-model]").fill(model)
    page.locator("[data-llm-custom-dialect]").select_option(dialect)
    page.locator("[data-llm-custom-budget-field]").select_option(budget_field)
    if effort:
        page.locator("[data-llm-effort]").select_option(effort)
    page.locator("[data-llm-api-key]").fill("sk-custom-secret")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")


def _credential_record_text(page: Page) -> str:
    return page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-credentials", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          const record = await new Promise((resolve, reject) => {
            const tx = db.transaction("credentials", "readonly");
            const req = tx.objectStore("credentials").get("llm");
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
          });
          db.close();
          return JSON.stringify(record);
        }"""
    )


def _workspace_record_text(page: Page) -> str:
    return page.evaluate(
        """async () => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          const record = await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readonly");
            const req = tx.objectStore("workspaces").get("current");
            req.onsuccess = () => resolve(req.result);
            req.onerror = () => reject(req.error);
          });
          db.close();
          return JSON.stringify(record || null);
        }"""
    )


def _unified_workspace_record_text(page: Page) -> str:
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
          return JSON.stringify(record || null);
        }"""
    )


def _route_fake_key_assessment(
    page: Page,
    *,
    best_uci: str = "d2d4",
    best_san: str = "d4",
    actual_uci: str = "e2e4",
    actual_san: str = "e4",
) -> None:
    same_move = best_uci == actual_uci
    actual_value = 20 if same_move else -80
    actual_text = "+0.20" if same_move else "-0.80"
    tags = ["best"] if same_move else []

    def handler(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(
                {
                    "schema_version": 2,
                    "rules_version": "wdl-2026-11-27",
                    "wdl_status": "native",
                    "lines": [
                        {
                            "rank": 1,
                            "depth": 16,
                            "evaluation": {
                                "kind": "cp",
                                "value": 20,
                                "text": "+0.20",
                            },
                            "moves": [
                                {
                                    "uci": best_uci,
                                    "san": best_san,
                                    "fen": _AFTER_E4_FEN,
                                }
                            ],
                        }
                    ],
                    "assessment": {
                        "move_class": "normal" if same_move else "blunder",
                        "tags": tags,
                        "loss_pct": 20.0,
                        "win_before_S": 0.5,
                        "win_after_S": 0.3,
                        "wdl_before_S": [0.5, 0.4, 0.1],
                        "wdl_after_S": [0.3, 0.4, 0.3],
                        "turning_score": 0.4,
                        "turning_level": "decisive",
                        "possible_decisive_turn": False,
                        "delta_cp": 100,
                        "eval_before_cp_S": 20,
                        "eval_after_cp_S": actual_value,
                        "mate_before_S": None,
                        "mate_after_S": None,
                        "second_best_loss_pct": None,
                        "is_key": True,
                        "key_reasons": ["move_quality", "turning_point"],
                        "cpl": 100,
                        "mate_loss": False,
                        "only_legal_move": False,
                        "best_move": {
                            "uci": best_uci,
                            "san": best_san,
                            "fen": (
                                _AFTER_E4_FEN
                                if same_move
                                else _START_FEN
                            ),
                        },
                        "actual_move": {
                            "uci": actual_uci,
                            "san": actual_san,
                            "fen": _AFTER_E4_FEN,
                        },
                        "best_evaluation": {
                            "kind": "cp",
                            "value": 20,
                            "text": "+0.20",
                        },
                        "actual_evaluation": {
                            "kind": "cp",
                            "value": actual_value,
                            "text": actual_text,
                        },
                        "terminal": None,
                        "metadata": {
                            "schema_version": 2,
                            "rules_version": "wdl-2026-11-27",
                            "depth": 16,
                            "multipv": 3,
                            "wdl_status": "native",
                        },
                    },
                }
            ),
        )

    page.route("**/tools/analysis/assess", handler)


def _select_analysis_tab(page: Page, name: str) -> None:
    page.locator(
        f'[data-analysis-tablist] [data-tab-name="{name}"]'
    ).click()
    expect(page.locator(f'[data-analysis-panel="{name}"]')).to_be_visible()


def _seed_workspace(page: Page, kind: str) -> None:
    page.evaluate(
        """async ({ kind, startFen }) => {
          const open = indexedDB.open("chessfen-analysis", 1);
          const db = await new Promise((resolve, reject) => {
            open.onupgradeneeded = () => {
              const database = open.result;
              if (!database.objectStoreNames.contains("workspaces")) {
                database.createObjectStore("workspaces", { keyPath: "id" });
              }
            };
            open.onsuccess = () => resolve(open.result);
            open.onerror = () => reject(open.error);
          });
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put({
              id: "current",
              version: 1,
              kind,
              updatedAt: Date.now(),
              input:
                kind === "game"
                  ? {
                      pgn: '[White "X"]\\n[Black "Y"]\\n\\n1. e4 *',
                      gameIndex: "0",
                    }
                  : { fen: startFen },
            });
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }""",
        {"kind": kind, "startFen": _START_FEN},
    )


def _single_ply_game_analysis() -> dict[str, Any]:
    return {
        "schema_version": 2,
        "rules_version": "wdl-2026-11-27",
        "wdl_status": "native",
        "depth": 16,
        "engine_multipv": 3,
        "time_budget_ms": 2000,
        "start_fen": _START_FEN,
        "evaluations": [
            {"kind": "cp", "value": 10, "text": "+0.10"},
            {"kind": "cp", "value": 10, "text": "+0.10"},
        ],
        "plies": [
            {
                "ply": 1,
                "number": 1,
                "side": "white",
                "uci": "e2e4",
                "san": "e4",
                "before_fen": _START_FEN,
                "after_fen": _AFTER_E4_FEN,
                "assessment": {
                    "move_class": "blunder",
                    "tags": [],
                    "loss_pct": 20.0,
                    "win_before_S": 0.5,
                    "win_after_S": 0.3,
                    "wdl_before_S": [0.5, 0.4, 0.1],
                    "wdl_after_S": [0.3, 0.4, 0.3],
                    "turning_score": 0.4,
                    "turning_level": "decisive",
                    "possible_decisive_turn": True,
                    "delta_cp": 100,
                    "eval_before_cp_S": 20,
                    "eval_after_cp_S": -80,
                    "mate_before_S": None,
                    "mate_after_S": None,
                    "second_best_loss_pct": None,
                    "is_key": True,
                    "key_reasons": ["move_quality", "turning_point"],
                    "cpl": 10,
                    "mate_loss": False,
                    "only_legal_move": False,
                    "best_move": {
                        "uci": "d2d4",
                        "san": "d4",
                        "fen": _START_FEN,
                    },
                    "actual_move": {
                        "uci": "e2e4",
                        "san": "e4",
                        "fen": _AFTER_E4_FEN,
                    },
                    "best_evaluation": {
                        "kind": "cp",
                        "value": 20,
                        "text": "+0.20",
                    },
                    "actual_evaluation": {
                        "kind": "cp",
                        "value": -80,
                        "text": "-0.80",
                    },
                    "terminal": None,
                    "metadata": {
                        "schema_version": 2,
                        "rules_version": "wdl-2026-11-27",
                        "depth": 16,
                        "multipv": 3,
                        "wdl_status": "native",
                        "time_budget_ms": 2000,
                        "reached_depth": 16,
                        "time_capped": False,
                    },
                },
                "is_key": True,
                "key_reasons": ["move_quality", "turning_point"],
                "evaluation_before": {
                    "kind": "cp",
                    "value": 20,
                    "text": "+0.20",
                },
                "evaluation_after": {
                    "kind": "cp",
                    "value": -80,
                    "text": "-0.80",
                },
                "exact_facts": {
                    "before_fen": _START_FEN,
                    "after_fen": _AFTER_E4_FEN,
                    "piece": "pawn",
                    "captured_piece": None,
                    "captured_color": None,
                    "promotion": None,
                    "is_capture": False,
                    "is_check": False,
                    "is_checkmate": False,
                    "is_castling": False,
                    "material_change": {
                        "white_points": 0,
                        "black_points": 0,
                        "white_pieces": 0,
                        "black_pieces": 0,
                    },
                    "legal_move_count": 20,
                    "castling_rights_before": "KQkq",
                    "castling_rights": "KQkq",
                    "attacked_before": [
                        {
                            "square": "e4",
                            "piece": "pawn",
                            "color": "white",
                            "attackers": 3,
                        }
                    ]
                    * 8,
                    "attacked_after": [],
                },
                "indicators": {
                    "doubled_pawns": 0,
                    "isolated_pawns": 0,
                    "passed_pawns": 1,
                    "open_files": 2,
                    "king_zone_attackers": 3,
                    "pawn_structure_change": {
                        "doubled_pawns": 0,
                        "isolated_pawns": 0,
                        "passed_pawns": 1,
                        "open_files": 2,
                    },
                },
            }
        ],
        "key_plies": [1],
        "summary": {"blunder": 1, "key": 1},
    }


def _two_ply_game_analysis() -> dict[str, Any]:
    analysis = copy.deepcopy(_single_ply_game_analysis())
    second = copy.deepcopy(analysis["plies"][0])
    second.update(
        {
            "ply": 2,
            "number": 1,
            "side": "black",
            "uci": "e7e5",
            "san": "e5",
            "before_fen": _AFTER_E4_FEN,
            "after_fen": _AFTER_E4_FEN,
            "is_key": False,
            "key_reasons": [],
            "exact_facts": {},
            "indicators": {},
        }
    )
    assessment = second["assessment"]
    assessment.update(
        {
            "move_class": "normal",
            "tags": ["best"],
            "loss_pct": 0.0,
            "win_before_S": 0.3,
            "win_after_S": 0.3,
            "wdl_before_S": [0.3, 0.4, 0.3],
            "wdl_after_S": [0.3, 0.4, 0.3],
            "turning_score": None,
            "turning_level": "non_turning",
            "possible_decisive_turn": False,
            "delta_cp": 0,
            "eval_before_cp_S": -80,
            "eval_after_cp_S": -80,
            "second_best_loss_pct": None,
            "is_key": False,
            "key_reasons": [],
            "cpl": 0,
            "best_move": {
                "uci": "e7e5",
                "san": "e5",
                "fen": _AFTER_E4_FEN,
            },
            "actual_move": {
                "uci": "e7e5",
                "san": "e5",
                "fen": _AFTER_E4_FEN,
            },
            "best_evaluation": {
                "kind": "cp",
                "value": -80,
                "text": "-0.80",
            },
            "actual_evaluation": {
                "kind": "cp",
                "value": -80,
                "text": "-0.80",
            },
        }
    )
    second["evaluation_before"] = {
        "kind": "cp",
        "value": -80,
        "text": "-0.80",
    }
    second["evaluation_after"] = {
        "kind": "cp",
        "value": -80,
        "text": "-0.80",
    }
    analysis["plies"].append(second)
    analysis["evaluations"].append(
        {"kind": "cp", "value": -80, "text": "-0.80"}
    )
    analysis["summary"] = {
        "normal": 1,
        "blunder": 1,
        "best": 1,
        "key": 1,
    }
    return analysis


@pytest.mark.parametrize(
    ("provider", "base_url", "model", "host", "key"),
    [
        (
            "openrouter",
            "https://openrouter.ai/api/v1",
            "openrouter-model",
            "openrouter.ai",
            "sk-or-test",
        ),
        (
            "deepseek",
            "https://api.deepseek.com",
            "deepseek-flash",
            "api.deepseek.com",
            "sk-ds-test",
        ),
        (
            "kimi",
            "https://api.moonshot.ai/v1",
            "kimi-k3",
            "api.moonshot.ai",
            "sk-kimi-test",
        ),
    ],
)
def test_browser_requires_new_provider_key_after_switch(
    browser_page: Page,
    live_analysis_url: str,
    provider: str,
    base_url: str,
    model: str,
    host: str,
    key: str,
) -> None:
    page = browser_page
    provider_requests: list[str] = []
    page.on(
        "request",
        lambda request: (
            provider_requests.append(request.url)
            if request.url.startswith(f"https://{host}/")
            else None
        ),
    )
    _configure_mock_profile(page, live_analysis_url)
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "api.openai.test"
    )

    page.locator("[data-llm-provider]").select_option(provider)
    expect(page.locator("[data-llm-base-url]")).to_have_value(base_url)
    expect(page.locator("[data-llm-consent]")).not_to_be_checked()
    expect(page.locator("[data-llm-confirm]")).not_to_be_checked()
    page.locator("[data-llm-model]").fill(model)
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "api.openai.test"
    )

    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Check the passphrase and Provider"
    )
    assert provider_requests == []

    page.locator("[data-llm-api-key]").fill(key)
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(host)
    expect(page.locator("[data-llm-credential-state]")).to_contain_text(
        "unlocked"
    )
    assert provider_requests == []


def test_browser_generates_a_selected_game_ply_explanation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "这一手争夺中心。",
                                        "best_move_rationale": "候选变化支持中心控制。",
                                        "missed_opportunities": "未发现引擎检测到的着法级遗漏。",
                                        "consequences": "局面继续沿候选变化发展。",
                                        "alternatives": "其他变化同样可行。",
                                        "uncertainty": "只基于引擎事实。",
                                    }
                                )
                            }
                        }
                    ]
                }
            ),
        )

    page.route("https://api.openai.test/**", provider)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Explain"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n1. f3 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-section]")).to_be_visible()
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "这一手争夺中心。"
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    page.locator("[data-game-moves] [data-ply='1']").click()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "这一手争夺中心。"
    )
    page.unroute("https://api.openai.test/**", provider)


def test_browser_game_source_without_open_game_has_no_type_error(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    errors: list[str] = []
    page.on("pageerror", lambda error: errors.append(str(error)))
    page.goto(f"{live_analysis_url}/analysis?source=game")
    expect(page.get_by_role("heading", level=1)).to_be_visible()
    assert errors == []


def test_browser_game_estimated_fallback_strips_native_wdl(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _two_ply_game_analysis()
    fake_analysis["wdl_status"] = "estimated"
    for ply in fake_analysis["plies"]:
        assessment = ply["assessment"]
        assessment["metadata"]["wdl_status"] = "estimated"
        assessment["wdl_before_S"] = None
        assessment["wdl_after_S"] = None
        assessment["turning_score"] = None
        assessment["turning_level"] = "degraded"
        assessment["possible_decisive_turn"] = ply["ply"] == 1
    captured_results: list[dict[str, Any]] = []

    def game_results(route) -> None:
        captured_results.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 e5 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-game-evidence]")).to_contain_text(
        "Estimated WDL evidence"
    )
    assert captured_results
    assert captured_results[0]["time_budget_ms"] == 2000
    expect(
        page.locator("[data-game-moves] [data-ply='1']")
    ).to_contain_text("Degraded")
    expect(
        page.locator("[data-game-moves] [data-ply='2']")
    ).not_to_contain_text("Degraded")
    with page.expect_request(
        lambda request: request.method == "POST"
        and request.url.endswith("/tools/analysis/lines")
    ) as request_info:
        page.locator("[data-game-moves] [data-ply='1']").click()
    body = request_info.value.post_data_json
    assert body is not None
    assert body["lines"]
    assert all(line.get("wdl") is None for line in body["lines"])

    page.evaluate(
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
          for (const entry of record.current.engine.completed) {
            for (const line of entry?.lines || []) {
              line.wdl = [0.5, 0.3, 0.2];
            }
          }
          record.current.engine.wdlFallback = true;
          await new Promise((resolve, reject) => {
            const tx = db.transaction("workspaces", "readwrite");
            tx.objectStore("workspaces").put(record);
            tx.oncomplete = resolve;
            tx.onerror = () => reject(tx.error);
          });
          db.close();
        }"""
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    with page.expect_request(
        lambda request: request.method == "POST"
        and request.url.endswith("/tools/analysis/lines")
    ) as request_info:
        page.locator("[data-game-moves] [data-ply='1']").click()
    restored_body = request_info.value.post_data_json
    assert restored_body is not None
    assert all(
        line.get("wdl") is None for line in restored_body["lines"]
    )
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_game_unlimited_budget_reaches_depth16(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    worker_messages = _track_worker_messages(
        page, "__gameWorkerMessages"
    )
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("[data-setting-time-budget]").select_option("unlimited")
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    messages = page.evaluate(f"() => {worker_messages}")
    assert "go depth 16" in messages
    assert not any("movetime" in message for message in messages)
    workspace = json.loads(_unified_workspace_record_text(page))
    current = workspace["current"]
    assert current["engine"]["timeBudget"] is None
    assert current["result"]["time_budget_ms"] is None
    assert current["result"]["plies"][0]["assessment"]["metadata"][
        "reached_depth"
    ] == 16
    assert current["result"]["plies"][0]["assessment"]["metadata"][
        "time_capped"
    ] is False
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Time budget Unlimited"
    )


def test_browser_game_detail_explanation_requires_key_and_grounds_payload(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    captured: list[dict[str, Any]] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        captured.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "Key Ply detail summary.",
                                        "best_move_rationale": (
                                            "The best line keeps the centre."
                                        ),
                                        "missed_opportunities": (
                                            "The actual Ply missed the central break."
                                        ),
                                        "consequences": (
                                            "The opponent equalises."
                                        ),
                                        "alternatives": "The second line.",
                                        "uncertainty": "Only engine facts.",
                                    }
                                )
                            }
                        }
                    ]
                }
            ),
        )

    fake_analysis = _two_ply_game_analysis()
    first_assessment = fake_analysis["plies"][0]["assessment"]
    first_assessment["mate_before_S"] = 3
    first_assessment["mate_after_S"] = -2
    first_assessment["metadata"]["reached_depth"] = 14
    first_assessment["metadata"]["time_capped"] = True

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://api.openai.test/**", provider)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Detail"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 *\n'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Reached depth"
    )
    expect(page.locator("[data-game-provenance]")).to_contain_text(
        "Time-capped"
    )

    page.locator("[data-game-moves] [data-ply='1']").click()
    detail_explain = page.locator("[data-game-detail-explain]")
    expect(detail_explain).to_be_visible()
    expect(
        page.locator("[data-game-detail-mate-before]")
    ).to_have_text("M3")
    expect(
        page.locator("[data-game-detail-mate-after]")
    ).to_have_text("M-2")
    expect(
        page.locator("[data-game-detail-reached]")
    ).to_have_text("14")
    expect(
        page.locator("[data-game-detail-time-capped]")
    ).to_have_text("Yes")
    detail_explain.click()
    expect(
        page.locator('[data-tab-name="explanations"]')
    ).to_have_attribute("aria-selected", "true")
    generate = page.get_by_role("button", name="Generate Explanation")
    expect(generate).to_be_enabled()
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    generate.click()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "Key Ply detail summary."
    )
    expect(
        page.locator("[data-game-explanation-best-rationale]")
    ).to_have_text("The best line keeps the centre.")
    expect(
        page.locator("[data-game-explanation-missed]")
    ).to_have_text("The actual Ply missed the central break.")
    expect(
        page.locator("[data-game-explanation-consequences]")
    ).to_have_text("The opponent equalises.")
    expect(
        page.locator("[data-game-explanation-uncertainty]")
    ).to_have_text("Only engine facts.")

    body = captured[0]
    system_prompt = body["messages"][0]["content"]
    assert "best_move_rationale" in system_prompt
    assert "missed_opportunities" in system_prompt
    assert "consequences" in system_prompt
    assert "no engine-detected move-level omission" in system_prompt
    payload = json.loads(body["messages"][1]["content"].split("\n", 1)[1])
    assert payload["source"] == "game"
    assert payload["provenance"]["schema_version"] == 2
    assert payload["provenance"]["wdl_status"] == "native"
    assert payload["provenance"]["engine"]["depth"] == 16
    assert payload["game"]["mainline"].startswith("1. e4")
    target = payload["target"]
    assert target["ply"] == 1
    assert target["actual_move"]["san"] == "e4"
    assert target["best_move"]["san"] == "d4"
    assert target["candidate_lines"]
    assert target["exact_facts"]["before_fen"] == _START_FEN

    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='2']").click()
    expect(detail_explain).to_be_hidden()
    _select_analysis_tab(page, "explanations")
    expect(generate).to_be_disabled()
    expect(page.locator("[data-game-explanation-output]")).to_be_hidden()
    expect(
        page.locator("[data-game-explanation-key-hint]")
    ).to_be_visible()
    page.unroute("https://api.openai.test/**", provider)


def test_browser_explanation_fingerprint_binds_source_and_prompt(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    result = page.evaluate(
        """async () => {
          const llm = await import("/static/js/analysis-llm.js");
          const profile = {
            provider: "openai",
            baseUrl: "https://api.openai.test/v1",
            model: "gpt-5",
            reasoningEnabled: true,
            reasoningEffort: "high",
            maxTokens: 16384,
            language: "en",
            audience: "club",
          };
          const payload = {
            source: "position",
            schema_version: 2,
            rules_version: "wdl-2026-11-27",
            wdl_status: "native",
            position: { fen: "start" },
            assessment: { actual_move: { san: "e4" } },
            best_line: { rank: 1 },
            candidate_lines: [{ rank: 1 }],
            engine: { depth: 18 },
          };
          const baseline = llm.explanationFingerprint(payload, profile);
          const changedSource = llm.explanationFingerprint(
            { ...payload, source: "game" },
            profile
          );
          const changedMove = llm.explanationFingerprint(
            {
              ...payload,
              assessment: { actual_move: { san: "f3" } },
            },
            profile
          );
          const changedPresentation = llm.explanationFingerprint(
            { ...payload, engine: { depth: 18, engine_multipv: 4 } },
            profile
          );
          const changedBudget = llm.explanationFingerprint(
            {
              ...payload,
              engine: { depth: 18, time_budget_ms: 4000 },
            },
            profile
          );
          const changedProvider = llm.explanationFingerprint(payload, {
            ...profile,
            model: "gpt-5.1",
          });
          const meta = {
            language: profile.language,
            audience: profile.audience,
            fingerprint: baseline,
          };
          return {
            promptVersion: llm.EXPLANATION_PROMPT_VERSION,
            stable:
              baseline ===
              llm.explanationFingerprint({ ...payload }, { ...profile }),
            changedSource: changedSource !== baseline,
            changedMove: changedMove !== baseline,
            changedPresentation: changedPresentation !== baseline,
            changedBudget: changedBudget !== baseline,
            changedProvider: changedProvider !== baseline,
            cacheValid: llm.explanationCacheState(
              payload,
              profile,
              meta
            ).valid,
            changedBudgetCacheValid: llm.explanationCacheState(
              {
                ...payload,
                engine: { depth: 18, time_budget_ms: 4000 },
              },
              profile,
              meta
            ).valid,
          };
        }"""
    )
    assert result["promptVersion"] == "key-ply-v2"
    assert result["stable"] is True
    assert result["changedSource"] is True
    assert result["changedMove"] is True
    assert result["changedPresentation"] is True
    assert result["changedBudget"] is True
    assert result["changedProvider"] is True
    assert result["cacheValid"] is True
    assert result["changedBudgetCacheValid"] is False


def test_browser_locks_the_llm_after_the_configured_idle_timeout(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.add_init_script("window.CHESSFEN_LLM_LOCK_MS = 150;")
    _configure_mock_profile(page, live_analysis_url)
    page.get_by_role("button", name="Lock", exact=True).click()
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("unlocked")
    expect(page.locator("html")).to_have_attribute("data-llm-locked", "false")
    expect(page.locator("html")).to_have_attribute(
        "data-llm-locked", "true", timeout=3_000
    )
    expect(page.locator("[data-llm-status]")).to_contain_text("after inactivity")


def test_browser_batches_key_ply_explanations_and_summary(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    requests: list[dict[str, Any]] = []
    invalid_sent = False
    second_batch_failed = False
    summary_failed = False

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        body = route.request.post_data_json
        requests.append(body)
        nonlocal invalid_sent, second_batch_failed, summary_failed
        request_payload = json.loads(body["messages"][1]["content"])
        content: dict[str, Any]
        if "targets" in request_payload:
            if not invalid_sent:
                invalid_sent = True
                time.sleep(0.3)
                content = {"unexpected": True}
            elif len(request_payload["targets"]) == 1 and not second_batch_failed:
                second_batch_failed = True
                route.fulfill(status=500, headers=headers)
                return
            else:
                explanations = [
                    {
                        "ply": target["ply"],
                        "summary": f"Key {target['ply']}",
                        "best_move_rationale": "facts",
                        "missed_opportunities": "No engine-detected move-level omission.",
                        "consequences": "The supplied Candidate Lines remain available.",
                        "alternatives": "lines",
                        "uncertainty": "none",
                    }
                    for target in request_payload["targets"]
                ]
                content = {"explanations": explanations}
        elif not summary_failed:
            summary_failed = True
            route.fulfill(status=500, headers=headers)
            return
        else:
            content = {"summary": "Overall", "uncertainty": "limited"}
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {"message": {"content": json.dumps(content)}}
                    ],
                    "usage": {
                        "prompt_tokens": 10,
                        "completion_tokens": 5,
                        "completion_tokens_details": {"reasoning_tokens": 2},
                        "total_tokens": 15,
                    },
                }
            ),
        )

    moves = ["e2e4", "e7e5", "g1f3", "b8c6", "f1b5", "a7a6"]
    plies = [
        {
            "ply": index + 1,
            "number": index // 2 + 1,
            "side": "white" if index % 2 == 0 else "black",
            "uci": uci,
            "san": san,
            "before_fen": _START_FEN,
            "after_fen": _AFTER_E4_FEN,
            "assessment": {
                "move_class": "blunder",
                "tags": [],
                "loss_pct": 20.0,
                "win_before_S": 0.5,
                "win_after_S": 0.3,
                "wdl_before_S": [0.5, 0.4, 0.1],
                "wdl_after_S": [0.3, 0.4, 0.3],
                "turning_score": 0.4,
                "turning_level": "decisive",
                "possible_decisive_turn": True,
                "delta_cp": 100,
                "eval_before_cp_S": 20,
                "eval_after_cp_S": -80,
                "mate_before_S": None,
                "mate_after_S": None,
                "second_best_loss_pct": None,
                "is_key": True,
                "key_reasons": ["move_quality", "turning_point"],
                "cpl": 10,
                "mate_loss": False,
                "only_legal_move": False,
                "best_move": {
                    "uci": "d2d4",
                    "san": "d4",
                    "fen": _START_FEN,
                },
                "actual_move": {
                    "uci": uci,
                    "san": san,
                    "fen": _AFTER_E4_FEN,
                },
                "best_evaluation": {
                    "kind": "cp",
                    "value": 20,
                    "text": "+0.20",
                },
                "actual_evaluation": {
                    "kind": "cp",
                    "value": -80,
                    "text": "-0.80",
                },
                "terminal": None,
                "metadata": {
                    "schema_version": 2,
                    "rules_version": "wdl-2026-11-27",
                    "depth": 16,
                    "multipv": 3,
                    "wdl_status": "native",
                },
            },
            "is_key": True,
            "key_reasons": ["move_quality", "turning_point"],
            "evaluation_before": {"kind": "cp", "value": 20, "text": "+0.20"},
            "evaluation_after": {"kind": "cp", "value": -80, "text": "-0.80"},
            "exact_facts": {},
            "indicators": {},
        }
        for index, (uci, san) in enumerate(
            zip(moves, ["e4", "e5", "Nf3", "Nc6", "Bb5", "a6"])
        )
    ]
    fake_analysis = {
        "schema_version": 2,
        "rules_version": "wdl-2026-11-27",
        "wdl_status": "native",
        "depth": 16,
        "engine_multipv": 3,
        "time_budget_ms": 2000,
        "start_fen": _START_FEN,
        "evaluations": [
            {"kind": "cp", "value": 10, "text": "+0.10"} for _ in range(7)
        ],
        "plies": plies,
        "key_plies": [1, 2, 3, 4, 5, 6],
        "summary": {"blunder": 6, "key": 6},
    }

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://api.openai.test/**", provider)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Batch"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 e5 2. Nf3 Nc6 3. Bb5 a6 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.locator("#analysis-multipv").select_option("2")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=60_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-batch-preview]").click()
    expect(page.locator("[data-game-batch-plan]")).to_contain_text(
        "6 Key Plies · 2 batch requests + 1 summary request"
    )
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Confirm and Generate").click()
    expect(page.locator("[data-game-batch-preview]")).to_be_disabled()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "batch failed", timeout=30_000
    )
    expect(page.locator("[data-game-batch-retry]")).to_be_visible()
    page.get_by_role("button", name="Retry failed batch").click()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "summary failed", timeout=30_000
    )
    expect(page.locator("[data-game-summary-retry]")).to_be_visible()
    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    partial_markdown = Path(download_info.value.path()).read_text(
        encoding="utf-8"
    )
    assert "## Key Ply explanations" in partial_markdown
    assert "## Overall summary" not in partial_markdown
    page.get_by_role("button", name="Retry summary").click()
    expect(page.locator("[data-game-overall-summary]")).to_be_visible()
    expect(page.locator("[data-game-summary-text]")).to_have_text("Overall")
    expect(page.locator("[data-game-token-usage]")).to_contain_text(
        "total 45"
    )
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-output]")).to_be_visible()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "Key 1"
    )
    expect(
        page.locator("[data-game-explanation-best-rationale]")
    ).to_have_text("facts")
    expect(
        page.locator("[data-game-explanation-missed]")
    ).to_have_text("No engine-detected move-level omission.")
    expect(
        page.locator("[data-game-explanation-consequences]")
    ).to_have_text("The supplied Candidate Lines remain available.")
    assert len(requests) == 6
    payloads = [json.loads(item["messages"][1]["content"]) for item in requests]
    assert [len(p.get("targets", [])) for p in payloads] == [5, 5, 1, 1, 0, 0]
    first_target = payloads[0]["targets"][0]
    assert first_target["candidate_lines"]
    assert "tactical_events" in first_target["candidate_lines"][0]
    assert first_target["candidate_lines"][0]["moves"][0]["san"]
    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "## Overall summary" in markdown
    assert "**Summary:** Overall" in markdown
    assert "**Provider:** openai" in markdown
    assert "**Model:** gpt-5" in markdown
    expect(page.locator("[data-game-batch-preview]")).to_be_enabled()

    page.locator("[data-game-restart]").click()
    expect(page.locator("[data-game-overall-summary]")).to_be_hidden()
    expect(page.locator("[data-game-token-usage]")).to_have_text("")
    expect(page.locator("[data-game-batch-status]")).to_have_text("")
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=60_000
    )
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-output]")).to_be_hidden()
    expect(page.locator("[data-game-explanation-usage]")).to_have_text("")
    workspace = _unified_workspace_record_text(page)
    assert "Overall" not in workspace
    assert "Key 1" not in workspace


def test_browser_generates_a_position_overall_summary(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "局面总结",
                                        "best_move_rationale": "引擎事实",
                                        "missed_opportunities": "未发现引擎检测到的着法级遗漏。",
                                        "consequences": "局面继续沿候选变化发展。",
                                        "alternatives": "候选变化",
                                        "uncertainty": "依据有限",
                                    }
                                )
                            }
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 4,
                        "completion_tokens": 3,
                        "completion_tokens_details": {"reasoning_tokens": 1},
                        "total_tokens": 7,
                    },
                }
            ),
        )

    page.route("https://api.openai.test/**", provider)
    _route_fake_key_assessment(page)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-position-summary-preview]").click()
    expect(page.locator("[data-position-summary-plan]")).to_contain_text(
        "1 overall Position summary request"
    )
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Confirm Summary Request").click()
    expect(page.locator("[data-position-summary-text]")).to_have_text("局面总结")
    expect(page.locator("[data-position-summary-usage]")).to_contain_text(
        "total 7"
    )
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text("局面总结")
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "## Explanation" in markdown
    assert "**Best move rationale:** 引擎事实" in markdown
    assert "**Missed opportunities:** 未发现引擎检测到的着法级遗漏。" in markdown
    assert "**Consequences:** 局面继续沿候选变化发展。" in markdown
    assert "## Position summary" in markdown
    assert "**Summary:** 局面总结" in markdown
    assert "**Provider:** openai" in markdown
    assert "**Model:** gpt-5" in markdown
    page.unroute("https://api.openai.test/**", provider)


def test_browser_openrouter_requires_reasoning_capabilities_and_routes_directly(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    chat_headers: list[dict[str, str]] = []
    chat_bodies: list[dict[str, Any]] = []
    chat_attempts: list[str] = []
    fail_mode = {"mode": ""}
    same_origin_posts: list[str] = []
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            if fail_mode["mode"] == "cors":
                route.fulfill(
                    status=403, headers={"Content-Type": "text/plain"}
                )
                return
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "data": [
                            {
                                "id": "openrouter-model",
                                "supported_parameters": [
                                    "reasoning",
                                    "reasoning_effort",
                                ],
                                "reasoning": {
                                    "supported_efforts": ["max", "high"]
                                },
                            }
                        ]
                    }
                ),
            )
            return
        chat_attempts.append(route.request.url)
        if fail_mode["mode"] == "abort":
            route.abort("failed")
            return
        if fail_mode["mode"] == "cors":
            route.abort("blockedbyresponse")
            return
        if fail_mode["mode"] == "routing":
            route.fulfill(
                status=400,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "error": {
                            "code": 400,
                            "message": "No endpoints support requested parameters",
                        }
                    }
                ),
            )
            return
        if fail_mode["mode"] == "malformed":
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {"choices": [{"message": {"content": "{not-json"}}]}
                ),
            )
            return
        chat_headers.append(
            {key.lower(): value for key, value in route.request.headers.items()}
        )
        chat_bodies.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "OpenRouter summary",
                                        "best_move_rationale": "facts",
                                        "missed_opportunities": "No engine-detected move-level omission.",
                                        "consequences": "The supplied Candidate Lines remain available.",
                                        "alternatives": "lines",
                                        "uncertainty": "none",
                                    }
                                ),
                                "reasoning": "SECRET-OPENROUTER-REASONING",
                            }
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 2,
                        "completion_tokens_details": {"reasoning_tokens": 1},
                        "total_tokens": 5,
                    },
                }
            ),
        )

    page.route("https://openrouter.ai/**", provider)
    _route_fake_key_assessment(page)
    _configure_openrouter_profile(page, live_analysis_url)
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 1 Models")
    preview = page.locator("[data-llm-preview]").inner_text()
    assert '"exclude": true' in preview
    assert '"require_parameters": true' in preview
    assert '"max_tokens": 16384' in preview
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "OpenRouter summary"
    )
    body = chat_bodies[-1]
    assert body["reasoning"] == {
        "enabled": True,
        "effort": "max",
        "exclude": True,
    }
    assert body["provider"] == {"require_parameters": True}
    assert body["max_tokens"] == 16384
    headers = chat_headers[-1]
    assert "http-referer" not in headers
    assert "x-openrouter-title" not in headers
    assert "x-title" not in headers
    expect(page.locator("[data-explanation-usage]")).to_contain_text("total 5")
    expect(page.locator("[data-explanation-usage]")).to_contain_text(
        "reasoning 1"
    )

    page.locator("[data-position-summary-preview]").click()
    expect(page.locator("[data-position-summary-plan]")).to_contain_text(
        "1 overall Position summary request"
    )
    page.locator("[data-position-summary-confirm]").click()
    expect(page.locator("[data-position-summary-text]")).to_have_text(
        "OpenRouter summary"
    )
    expect(page.locator("[data-position-summary-usage]")).to_contain_text(
        "total 5"
    )
    expect(page.locator("[data-position-summary-usage]")).to_contain_text(
        "reasoning 1"
    )
    summary_body = chat_bodies[-1]
    assert summary_body["reasoning"] == {
        "enabled": True,
        "effort": "max",
        "exclude": True,
    }
    assert summary_body["provider"] == {"require_parameters": True}
    assert summary_body["max_tokens"] == 16384

    assert "SECRET-OPENROUTER-REASONING" not in page.content()
    local_storage = page.evaluate("() => JSON.stringify(localStorage)")
    assert "SECRET-OPENROUTER-REASONING" not in local_storage
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-OPENROUTER-REASONING" not in workspace
    assert "OpenRouter summary" in workspace

    before_posts = len(same_origin_posts)
    before_bodies = len(chat_bodies)
    before_attempts = len(chat_attempts)
    expected_status = {
        "routing": "Provider rejected the request",
        "malformed": "could not be generated",
        "cors": "could not be reached from this browser",
        "abort": "could not be reached from this browser",
    }
    attempts = 0
    increments = {"routing": 1, "malformed": 2, "cors": 1, "abort": 1}
    for mode in ("routing", "malformed", "cors", "abort"):
        fail_mode["mode"] = mode
        page.get_by_role("button", name="Generate Explanation").click()
        expect(page.locator("[data-explanation-status]")).to_contain_text(
            expected_status[mode]
        )
        expect(page.locator("[data-explanation-summary]")).to_have_text(
            "OpenRouter summary"
        )
        expect(page.locator("[data-position-summary-text]")).to_have_text(
            "OpenRouter summary"
        )
        attempts += increments[mode]
        assert len(chat_attempts) == before_attempts + attempts
        assert len(chat_bodies) == before_bodies
        assert len(same_origin_posts) == before_posts
    page.unroute("https://openrouter.ai/**", provider)


def test_browser_blocks_openrouter_without_confirmed_reasoning_capabilities(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    chat_calls: list[str] = []

    def provider(route) -> None:
        chat_calls.append(route.request.url)
        route.fulfill(
            status=200,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Content-Type": "application/json",
            },
            body="{}",
        )

    page.route("https://openrouter.ai/**", provider)
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("openrouter")
    page.locator("[data-llm-model]").fill("unknown-model")
    page.locator("[data-llm-api-key]").fill("sk-or-test")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "Fetch Models to confirm Reasoning capabilities"
    )
    assert chat_calls == []
    page.unroute("https://openrouter.ai/**", provider)


def test_browser_recovers_openrouter_unsupported_effort_and_persists_capabilities(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "data": [
                        {
                            "id": "model-max",
                            "supported_parameters": ["reasoning"],
                            "reasoning": {"supported_efforts": ["max", "high"]},
                        },
                        {
                            "id": "model-high-only",
                            "supported_parameters": ["reasoning"],
                            "reasoning": {"supported_efforts": ["high"]},
                        },
                    ]
                }
            ),
        )

    page.route("https://openrouter.ai/**", provider)
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("openrouter")
    page.locator("[data-llm-model]").fill("model-high-only")
    page.locator("[data-llm-api-key]").fill("sk-or-test")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text("high")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "not supported"
    )
    expect(page.locator("[data-llm-effort] option[value='max']")).to_be_disabled()
    page.locator("[data-llm-effort]").select_option("high")
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.reload()
    expect(page.locator("[data-llm-model]")).to_have_value("model-high-only")
    expect(page.locator("[data-llm-effort]")).to_have_value("high")
    expect(page.locator("[data-llm-effort] option[value='max']")).to_be_disabled()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text("high")
    page.unroute("https://openrouter.ai/**", provider)


def test_browser_openrouter_batches_and_summarizes_game_with_malformed_retry(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    requests: list[dict[str, Any]] = []
    batch_attempts = 0

    def provider(route) -> None:
        nonlocal batch_attempts
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "data": [
                            {
                                "id": "openrouter-model",
                                "supported_parameters": ["reasoning"],
                                "reasoning": {
                                    "supported_efforts": ["max", "high"]
                                },
                            }
                        ]
                    }
                ),
            )
            return
        body = route.request.post_data_json
        requests.append(body)
        system = body["messages"][0]["content"]
        reasoning = ""
        usage = None
        if "detailed chess move Explanation" in system:
            content = json.dumps(
                {
                    "summary": "OpenRouter manual ply",
                    "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                    "alternatives": "candidate lines",
                    "uncertainty": "limited",
                }
            )
            reasoning = "SECRET-MANUAL-REASONING"
            usage = {
                "prompt_tokens": 3,
                "completion_tokens": 2,
                "completion_tokens_details": {"reasoning_tokens": 1},
                "total_tokens": 5,
            }
        else:
            payload = json.loads(body["messages"][1]["content"])
            if "targets" in payload:
                batch_attempts += 1
                if batch_attempts == 1:
                    content = "{not-json"
                else:
                    content = json.dumps(
                        {
                            "explanations": [
                                {
                                    "ply": target["ply"],
                                    "summary": "OpenRouter key ply",
                                    "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                                    "alternatives": "candidate lines",
                                    "uncertainty": "limited",
                                }
                                for target in payload["targets"]
                            ]
                        }
                    )
                    reasoning = "SECRET-BATCH-REASONING"
                usage = (
                    {
                        "prompt_tokens": 3,
                        "completion_tokens": 2,
                        "completion_tokens_details": {
                            "reasoning_tokens": 1
                        },
                        "total_tokens": 5,
                    }
                    if batch_attempts > 1
                    else None
                )
            else:
                content = json.dumps(
                    {
                        "summary": "OpenRouter game summary",
                        "uncertainty": "limited",
                    }
                )
                reasoning = "SECRET-SUMMARY-REASONING"
                usage = {
                    "prompt_tokens": 3,
                    "completion_tokens": 2,
                    "completion_tokens_details": {"reasoning_tokens": 1},
                    "total_tokens": 5,
                }
        message = {"content": content}
        if reasoning:
            message["reasoning"] = reasoning
        response: dict[str, Any] = {"choices": [{"message": message}]}
        if usage is not None:
            response["usage"] = usage
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(response),
        )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://openrouter.ai/**", provider)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_openrouter_profile(page, live_analysis_url)
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text("high")

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "OpenRouter"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "OpenRouter manual ply"
    )
    expect(page.locator("[data-game-explanation-usage]")).to_contain_text(
        "total 5"
    )
    expect(page.locator("[data-game-explanation-usage]")).to_contain_text(
        "reasoning 1"
    )

    page.locator("[data-game-batch-preview]").click()
    expect(page.locator("[data-game-batch-plan]")).to_contain_text(
        "1 Key Plies · 1 batch requests + 1 summary request"
    )
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Confirm and Generate").click()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "Key Ply explanations and summary complete.", timeout=30_000
    )
    expect(page.locator("[data-game-summary-text]")).to_have_text(
        "OpenRouter game summary"
    )
    expect(page.locator("[data-game-token-usage]")).to_contain_text("total 10")
    expect(page.locator("[data-game-token-usage]")).to_contain_text(
        "reasoning 2"
    )
    assert batch_attempts == 2
    assert len(requests) == 4
    assert requests[0]["messages"][0]["content"].startswith(
        "Return strict JSON for a detailed chess move Explanation"
    )
    manual_payload = json.loads(
        requests[0]["messages"][1]["content"].split("\n", 1)[1]
    )
    assert manual_payload["source"] == "game"
    assert manual_payload["target"]["move_class"] == "blunder"
    assert manual_payload["target"]["evaluation_before"]["value"] == 20
    payloads = [
        json.loads(item["messages"][1]["content"]) for item in requests[1:]
    ]
    assert [len(payload.get("targets", [])) for payload in payloads] == [1, 1, 0]
    target = payloads[-2]["targets"][0]
    assert target["move_class"] == "blunder"
    assert target["evaluation_before"]["value"] == 20
    assert "key_plies" in payloads[-1]
    for body in requests:
        assert body["reasoning"] == {
            "enabled": True,
            "effort": "max",
            "exclude": True,
        }
        assert body["provider"] == {"require_parameters": True}
        assert body["max_tokens"] == 16384
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "OpenRouter key ply"
    )
    assert "SECRET-MANUAL-REASONING" not in page.content()
    assert "SECRET-BATCH-REASONING" not in page.content()
    assert "SECRET-SUMMARY-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    for secret in (
        "SECRET-MANUAL-REASONING",
        "SECRET-BATCH-REASONING",
        "SECRET-SUMMARY-REASONING",
    ):
        assert secret not in workspace
    assert "OpenRouter game summary" in workspace
    page.unroute("https://openrouter.ai/**", provider)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_deepseek_preset_serializes_reasoning_usage_and_failures(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    chat_bodies: list[dict[str, Any]] = []
    chat_headers: list[dict[str, str]] = []
    chat_attempts: list[str] = []
    provider_requests: list[str] = []
    same_origin_posts: list[str] = []
    fail_mode = {"value": ""}
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        provider_requests.append(route.request.url)
        if route.request.method == "OPTIONS":
            if fail_mode["value"] == "cors":
                route.fulfill(
                    status=403, headers={"Content-Type": "text/plain"}
                )
                return
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "data": [
                            {"id": "deepseek-flash"},
                            {"id": "deepseek-v4-pro"},
                        ]
                    }
                ),
            )
            return
        chat_attempts.append(route.request.url)
        chat_headers.append(
            {key.lower(): value for key, value in route.request.headers.items()}
        )
        mode = fail_mode["value"]
        if mode == "abort":
            route.abort("failed")
            return
        if mode == "cors":
            route.abort("blockedbyresponse")
            return
        content = json.dumps(
            {
                "summary": "DeepSeek summary",
                "best_move_rationale": "engine facts",
                "missed_opportunities": "No engine-detected move-level omission.",
                "consequences": "The supplied Candidate Lines remain available.",
                "alternatives": "candidate lines",
                "uncertainty": "limited",
            }
        )
        finish_reason = "stop"
        if mode == "malformed":
            content = "{not-json"
        elif mode == "empty":
            content = ""
        elif mode == "length":
            content = '{"summary":"partial"'
            finish_reason = "length"
        elif mode == "incomplete":
            content = ""
            finish_reason = "insufficient_system_resource"
        else:
            chat_bodies.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": finish_reason,
                            "message": {
                                "content": content,
                                "reasoning_content": (
                                    "SECRET-DEEPSEEK-REASONING"
                                ),
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 6,
                        "completion_tokens_details": {"reasoning_tokens": 4},
                        "total_tokens": 9,
                    },
                }
            ),
        )

    page.route("https://api.deepseek.com/**", provider)
    _route_fake_key_assessment(page)
    _configure_deepseek_profile(page, live_analysis_url)
    expect(page.locator("[data-llm-base-url]")).to_have_value(
        "https://api.deepseek.com"
    )
    expect(page.locator("[data-llm-compatibility]")).to_be_visible()
    expect(page.locator("[data-llm-compatibility]")).to_contain_text(
        "unverified"
    )
    assert chat_attempts == []
    assert provider_requests == []

    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 2 Models")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "low, high, max"
    )
    expect(page.locator("[data-llm-effort] option[value='xhigh']")).to_be_disabled()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "enabled"}
    assert preview["reasoning_effort"] == "max"
    assert preview["max_tokens"] == 16384
    assert "max_completion_tokens" not in preview
    page.get_by_role("button", name="Test Connection").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Connection test succeeded"
    )
    assert chat_attempts == []

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "DeepSeek summary"
    )
    body = chat_bodies[-1]
    assert body["thinking"] == {"type": "enabled"}
    assert body["reasoning_effort"] == "max"
    assert body["max_tokens"] == 16384
    assert "max_completion_tokens" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert chat_headers[0]["authorization"] == "Bearer sk-ds-test"
    expect(page.locator("[data-explanation-usage]")).to_contain_text(
        "completion 6"
    )
    expect(page.locator("[data-explanation-usage]")).to_contain_text(
        "reasoning 4"
    )
    expect(page.locator("[data-explanation-usage]")).to_contain_text("total 9")
    assert "SECRET-DEEPSEEK-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-DEEPSEEK-REASONING" not in workspace
    assert "DeepSeek summary" in workspace

    before_attempts = len(chat_attempts)
    before_bodies = len(chat_bodies)
    before_posts = len(same_origin_posts)
    increments = {
        "malformed": 2,
        "empty": 2,
        "length": 1,
        "incomplete": 1,
        "cors": 1,
        "abort": 1,
    }
    attempts = 0
    for mode in increments:
        fail_mode["value"] = mode
        page.get_by_role("button", name="Generate Explanation").click()
        expect(page.locator("[data-explanation-status]")).to_contain_text(
            "could not be reached from this browser"
            if mode in {"cors", "abort"}
            else "could not be generated"
        )
        expect(page.locator("[data-explanation-summary]")).to_have_text(
            "DeepSeek summary"
        )
        attempts += increments[mode]
        assert len(chat_attempts) == before_attempts + attempts
        assert len(chat_bodies) == before_bodies
        assert len(same_origin_posts) == before_posts
    page.unroute("https://api.deepseek.com/**", provider)


def test_browser_deepseek_disables_optional_reasoning_and_blocks_unverified_off(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    chat_bodies: list[dict[str, Any]] = []
    same_origin_posts: list[str] = []
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"data": [{"id": "deepseek-flash"}]}),
            )
            return
        chat_bodies.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "DeepSeek no-thinking summary",
                                        "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                                        "alternatives": "candidate lines",
                                        "uncertainty": "limited",
                                    }
                                ),
                                "reasoning_content": None,
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 2,
                        "completion_tokens": 3,
                        "total_tokens": 5,
                    },
                }
            ),
        )

    page.route("https://api.deepseek.com/**", provider)
    _route_fake_key_assessment(page)
    _configure_deepseek_profile(
        page, live_analysis_url, "deepseek-flash", reasoning=False
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in preview

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "DeepSeek no-thinking summary"
    )
    body = chat_bodies[-1]
    assert body["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in body
    assert body["max_tokens"] == 16384

    before_chats = len(chat_bodies)
    before_posts = len(same_origin_posts)
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-model]").fill("deepseek-future")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "cannot be disabled for this unverified Model"
    )
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.goto(f"{live_analysis_url}/analysis")
    expect(page.locator("[data-analysis-status]")).to_contain_text("Restored")
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "cannot be disabled for this unverified Model"
    )
    assert len(chat_bodies) == before_chats
    assert len(same_origin_posts) == before_posts
    page.unroute("https://api.deepseek.com/**", provider)


def test_browser_deepseek_batches_summarizes_and_restores_game(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    requests: list[dict[str, Any]] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"data": [{"id": "deepseek-flash"}]}),
            )
            return
        body = route.request.post_data_json
        requests.append(body)
        payload = json.loads(body["messages"][1]["content"])
        if "targets" in payload:
            content = json.dumps(
                {
                    "explanations": [
                        {
                            "ply": target["ply"],
                            "summary": "DeepSeek key ply",
                            "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                            "alternatives": "candidate lines",
                            "uncertainty": "limited",
                        }
                        for target in payload["targets"]
                    ]
                }
            )
            reasoning = "SECRET-DEEPSEEK-BATCH-REASONING"
        else:
            content = json.dumps(
                {
                    "summary": "DeepSeek game summary",
                    "uncertainty": "limited",
                }
            )
            reasoning = "SECRET-DEEPSEEK-SUMMARY-REASONING"
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": content,
                                "reasoning_content": reasoning,
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 6,
                        "completion_tokens_details": {"reasoning_tokens": 4},
                        "total_tokens": 9,
                    },
                }
            ),
        )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://api.deepseek.com/**", provider)
    _route_fake_key_assessment(page)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_deepseek_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "DeepSeek"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-batch-preview]").click()
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Confirm and Generate").click()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "Key Ply explanations and summary complete.", timeout=30_000
    )
    expect(page.locator("[data-game-summary-text]")).to_have_text(
        "DeepSeek game summary"
    )
    expect(page.locator("[data-game-token-usage]")).to_contain_text("total 18")
    expect(page.locator("[data-game-token-usage]")).to_contain_text(
        "reasoning 8"
    )
    assert len(requests) == 2
    payloads = [json.loads(item["messages"][1]["content"]) for item in requests]
    assert len(payloads[0]["targets"]) == 1
    assert payloads[0]["targets"][0]["move_class"] == "blunder"
    assert payloads[0]["targets"][0]["evaluation_before"]["value"] == 20
    assert "key_plies" in payloads[1]
    for body in requests:
        assert body["thinking"] == {"type": "enabled"}
        assert body["reasoning_effort"] == "max"
        assert body["max_tokens"] == 16384
        assert "max_completion_tokens" not in body
    assert "SECRET-DEEPSEEK-BATCH-REASONING" not in page.content()
    assert "SECRET-DEEPSEEK-SUMMARY-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-DEEPSEEK-BATCH-REASONING" not in workspace
    assert "SECRET-DEEPSEEK-SUMMARY-REASONING" not in workspace
    assert "DeepSeek game summary" in workspace

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.locator("[data-workspace-restore]")).to_be_visible()
    with page.expect_navigation():
        page.locator("[data-workspace-restore-button]").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Restored from the local Analysis Workspace."
    )
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "DeepSeek key ply"
    )
    page.evaluate(
        """() => {
          const key = "chessfen.analysis.llm.profile.v1";
          const profile = JSON.parse(localStorage.getItem(key));
          profile.audience = "beginner";
          localStorage.setItem(key, JSON.stringify(profile));
        }"""
    )
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-stale]")).to_be_visible()
    page.unroute("https://api.deepseek.com/**", provider)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_deepseek_blocks_unsupported_reasoning_effort(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/settings")
    result = page.evaluate(
        """async () => {
          const module = await import("/static/js/analysis-llm.js");
          return module.providerRequestParameters({
            provider: "deepseek",
            model: "deepseek-flash",
            reasoningEnabled: true,
            reasoningEffort: "xhigh",
            maxTokens: 16384,
          });
        }"""
    )
    assert result == {"ok": False, "code": "reasoning_effort_unsupported"}


def test_browser_kimi_preset_regions_and_k3_request_contract(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    provider_requests: list[str] = []
    chat_bodies: list[dict[str, Any]] = []
    chat_headers: list[dict[str, str]] = []
    chat_attempts: list[str] = []
    same_origin_posts: list[str] = []
    fail_mode = {"value": ""}
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        provider_requests.append(route.request.url)
        if route.request.method == "OPTIONS":
            if fail_mode["value"] == "cors":
                route.fulfill(
                    status=403, headers={"Content-Type": "text/plain"}
                )
                return
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps(
                    {
                        "data": [
                            {"id": "kimi-k3", "supports_reasoning": True},
                            {"id": "kimi-k3.1-pro", "supports_reasoning": True},
                            {"id": "kimi-k2.6", "supports_reasoning": True},
                        ]
                    }
                ),
            )
            return
        chat_attempts.append(route.request.url)
        chat_headers.append(
            {key.lower(): value for key, value in route.request.headers.items()}
        )
        mode = fail_mode["value"]
        if mode == "abort":
            route.abort("failed")
            return
        if mode == "cors":
            route.abort("blockedbyresponse")
            return
        content = json.dumps(
            {
                "summary": "Kimi summary",
                "best_move_rationale": "engine facts",
                "missed_opportunities": "No engine-detected move-level omission.",
                "consequences": "The supplied Candidate Lines remain available.",
                "alternatives": "candidate lines",
                "uncertainty": "limited",
            }
        )
        finish_reason = "stop"
        if mode == "malformed":
            content = "{not-json"
        elif mode == "empty":
            content = ""
        elif mode == "length":
            content = '{"summary":"partial"'
            finish_reason = "length"
        else:
            chat_bodies.append(route.request.post_data_json)
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": finish_reason,
                            "message": {
                                "content": content,
                                "reasoning_content": "SECRET-KIMI-REASONING",
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 6,
                        "completion_tokens_details": {"reasoning_tokens": 4},
                        "total_tokens": 9,
                    },
                }
            ),
        )

    page.route("https://api.moonshot.ai/**", provider)
    page.route("https://api.moonshot.cn/**", provider)
    _route_fake_key_assessment(page)
    _configure_kimi_profile(page, live_analysis_url, "cn", "kimi-k3")
    expect(page.locator("[data-llm-base-url]")).to_have_value(
        "https://api.moonshot.cn/v1"
    )
    expect(page.locator("[data-kimi-region-field]")).to_be_visible()
    expect(page.locator("[data-llm-compatibility]")).to_contain_text(
        "unverified"
    )
    assert chat_attempts == []
    assert provider_requests == []

    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 3 Models")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "low, high, max"
    )
    expect(page.locator("[data-llm-reasoning]")).to_be_checked()
    expect(page.locator("[data-llm-reasoning]")).to_be_disabled()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["reasoning_effort"] == "max"
    assert "thinking" not in preview
    assert preview["max_completion_tokens"] == 16384
    assert "max_tokens" not in preview
    page.get_by_role("button", name="Test Connection").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Connection test succeeded"
    )
    assert chat_attempts == []

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Kimi summary"
    )
    body = chat_bodies[-1]
    assert body["reasoning_effort"] == "max"
    assert "thinking" not in body
    assert body["max_completion_tokens"] == 16384
    assert "max_tokens" not in body
    assert body["response_format"] == {"type": "json_object"}
    assert chat_headers[0]["authorization"] == "Bearer sk-kimi-test"
    expect(page.locator("[data-explanation-usage]")).to_contain_text("total 9")
    expect(page.locator("[data-explanation-usage]")).to_contain_text(
        "reasoning 4"
    )
    assert "SECRET-KIMI-REASONING" not in page.content()
    assert "SECRET-KIMI-REASONING" not in _unified_workspace_record_text(page)

    before_attempts = len(chat_attempts)
    before_bodies = len(chat_bodies)
    before_posts = len(same_origin_posts)
    increments = {
        "malformed": 2,
        "empty": 2,
        "length": 1,
        "cors": 1,
        "abort": 1,
    }
    attempts = 0
    for mode in increments:
        fail_mode["value"] = mode
        page.get_by_role("button", name="Generate Explanation").click()
        expect(page.locator("[data-explanation-status]")).to_contain_text(
            "could not be reached from this browser"
            if mode in {"cors", "abort"}
            else "could not be generated"
        )
        expect(page.locator("[data-explanation-summary]")).to_have_text(
            "Kimi summary"
        )
        attempts += increments[mode]
        assert len(chat_attempts) == before_attempts + attempts
        assert len(chat_bodies) == before_bodies
        assert len(same_origin_posts) == before_posts
    page.unroute("https://api.moonshot.ai/**", provider)
    page.unroute("https://api.moonshot.cn/**", provider)


def test_browser_kimi_model_contracts_and_unknown_block(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "data": [
                        {
                            "id": "kimi-future",
                            "supports_reasoning": True,
                        }
                    ]
                }
            ),
        )

    page.route("https://api.moonshot.ai/**", provider)
    _configure_kimi_profile(page, live_analysis_url, "international", "kimi-k2.6")
    expect(page.locator("[data-llm-effort]")).to_be_disabled()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "not applicable"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "enabled"}
    assert "reasoning_effort" not in preview
    assert preview["max_completion_tokens"] == 16384

    page.locator("[data-llm-reasoning]").uncheck()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "disabled"}
    assert "reasoning_effort" not in preview

    page.locator("[data-llm-model]").fill("kimi-k3")
    expect(page.locator("[data-llm-reasoning]")).to_be_checked()
    expect(page.locator("[data-llm-reasoning]")).to_be_disabled()
    expect(page.locator("[data-llm-effort]")).to_be_enabled()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "always enabled"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["reasoning_effort"] == "max"
    assert "thinking" not in preview

    page.locator("[data-llm-model]").fill("kimi-k2.7-code")
    expect(page.locator("[data-llm-reasoning]")).to_be_checked()
    expect(page.locator("[data-llm-reasoning]")).to_be_disabled()
    expect(page.locator("[data-llm-effort]")).to_be_disabled()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert "thinking" not in preview
    assert "reasoning_effort" not in preview
    assert preview["max_completion_tokens"] == 16384

    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 1 Models")
    page.locator("[data-llm-model]").fill("kimi-future")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "not in the verified capability matrix"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {"error": "kimi_model_unknown"}

    contracts = page.evaluate(
        """async () => {
          const module = await import("/static/js/analysis-llm.js");
          const base = {
            provider: "kimi",
            maxTokens: 16384,
          };
          return {
            k3: module.providerRequestParameters({
              ...base,
              model: "kimi-k3",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            k31: module.providerRequestParameters({
              ...base,
              model: "kimi-k3.1-pro",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            k31High: module.providerRequestParameters({
              ...base,
              model: "kimi-k3.1-pro-highspeed",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            k27High: module.providerRequestParameters({
              ...base,
              model: "kimi-k2.7-code-highspeed",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            k3Off: module.providerRequestParameters({
              ...base,
              model: "kimi-k3",
              reasoningEnabled: false,
              reasoningEffort: "max",
            }),
            k26: module.providerRequestParameters({
              ...base,
              model: "kimi-k2.6",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            k26Off: module.providerRequestParameters({
              ...base,
              model: "kimi-k2.6",
              reasoningEnabled: false,
              reasoningEffort: "max",
            }),
            unknown: module.providerRequestParameters({
              ...base,
              model: "kimi-future",
              reasoningEnabled: true,
              reasoningEffort: "max",
            }),
            sources: {
              international: module.kimiReasoningCapabilities(
                "kimi-k3",
                "international"
              ).source,
              cn: module.kimiReasoningCapabilities("kimi-k3", "cn").source,
            },
          };
        }"""
    )
    assert contracts["k3"]["body"]["reasoning_effort"] == "max"
    assert "thinking" not in contracts["k3"]["body"]
    assert contracts["k31"]["body"]["reasoning_effort"] == "max"
    assert contracts["k31High"]["body"]["reasoning_effort"] == "max"
    assert "thinking" not in contracts["k31High"]["body"]
    assert contracts["k27High"]["body"] == {
        "model": "kimi-k2.7-code-highspeed",
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 16384,
    }
    assert contracts["k3Off"] == {
        "ok": False,
        "code": "reasoning_mandatory",
    }
    assert contracts["k26"]["body"]["thinking"] == {"type": "enabled"}
    assert "reasoning_effort" not in contracts["k26"]["body"]
    assert contracts["k26Off"]["body"]["thinking"] == {"type": "disabled"}
    assert contracts["unknown"] == {
        "ok": False,
        "code": "kimi_model_unknown",
    }
    assert "platform.kimi.ai" in contracts["sources"]["international"]
    assert "platform.kimi.com" in contracts["sources"]["cn"]
    page.unroute("https://api.moonshot.ai/**", provider)


def test_browser_kimi_region_switch_isolates_credentials_and_models(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    provider_requests: list[str] = []

    def provider(route) -> None:
        provider_requests.append(route.request.url)
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        models = (
            [{"id": "kimi-k3"}]
            if "api.moonshot.cn" in route.request.url
            else [{"id": "kimi-k3.1-pro"}]
        )
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps({"data": models}),
        )

    page.route("https://api.moonshot.cn/**", provider)
    page.route("https://api.moonshot.ai/**", provider)
    _configure_kimi_profile(page, live_analysis_url, "cn", "kimi-k3")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Fetch Models").click()
    expect(
        page.locator("[data-llm-models] option[value='kimi-k3']")
    ).to_have_count(1)

    page.locator("[data-llm-kimi-region]").select_option("international")
    expect(page.locator("[data-llm-base-url]")).to_have_value(
        "https://api.moonshot.ai/v1"
    )
    expect(page.locator("[data-llm-consent]")).not_to_be_checked()
    expect(page.locator("[data-llm-confirm]")).not_to_be_checked()
    expect(page.locator("[data-llm-models] option")).to_have_count(0)
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "api.moonshot.cn"
    )

    before_requests = len(provider_requests)
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Confirm privacy consent and the exact request parameters"
    )
    assert len(provider_requests) == before_requests
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Check the passphrase and Provider"
    )
    assert len(provider_requests) == before_requests

    page.locator("[data-llm-api-key]").fill("sk-kimi-intl")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "api.moonshot.ai"
    )
    expect(page.locator("[data-llm-credential-state]")).to_contain_text(
        "unlocked"
    )

    before_requests = len(provider_requests)
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("Loaded 1 Models")
    expect(
        page.locator("[data-llm-models] option[value='kimi-k3.1-pro']")
    ).to_have_count(1)
    assert all(
        "api.moonshot.ai" in url
        for url in provider_requests[before_requests:]
    )
    page.unroute("https://api.moonshot.cn/**", provider)
    page.unroute("https://api.moonshot.ai/**", provider)


@pytest.mark.parametrize(
    ("region", "base_url", "model"),
    [
        ("international", "https://api.moonshot.ai/v1", "kimi-k3"),
        ("cn", "https://api.moonshot.cn/v1", "kimi-k2.6"),
    ],
)
def test_browser_kimi_batches_and_summarizes_in_both_regions(
    browser_page: Page,
    live_analysis_url: str,
    region: str,
    base_url: str,
    model: str,
) -> None:
    page = browser_page
    requests: list[dict[str, Any]] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"data": [{"id": model}]}),
            )
            return
        body = route.request.post_data_json
        requests.append(body)
        payload = json.loads(body["messages"][1]["content"])
        if "targets" in payload:
            content = json.dumps(
                {
                    "explanations": [
                        {
                            "ply": target["ply"],
                            "summary": "Kimi key ply",
                            "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                            "alternatives": "candidate lines",
                            "uncertainty": "limited",
                        }
                        for target in payload["targets"]
                    ]
                }
            )
            reasoning = "SECRET-KIMI-BATCH-REASONING"
        else:
            content = json.dumps(
                {
                    "summary": "Kimi game summary",
                    "uncertainty": "limited",
                }
            )
            reasoning = "SECRET-KIMI-SUMMARY-REASONING"
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": content,
                                "reasoning_content": reasoning,
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 6,
                        "completion_tokens_details": {"reasoning_tokens": 4},
                        "total_tokens": 9,
                    },
                }
            ),
        )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    host = base_url.removeprefix("https://").split("/")[0]
    page.route(f"https://{host}/**", provider)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_kimi_profile(page, live_analysis_url, region, model)
    expect(page.locator("[data-llm-base-url]")).to_have_value(base_url)

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Kimi"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analyzing", timeout=30_000
    )
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-batch-preview]").click()
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Confirm and Generate").click()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "Key Ply explanations and summary complete.", timeout=30_000
    )
    expect(page.locator("[data-game-summary-text]")).to_have_text(
        "Kimi game summary"
    )
    expect(page.locator("[data-game-token-usage]")).to_contain_text("total 18")
    expect(page.locator("[data-game-token-usage]")).to_contain_text(
        "reasoning 8"
    )
    assert len(requests) == 2
    payloads = [json.loads(item["messages"][1]["content"]) for item in requests]
    assert len(payloads[0]["targets"]) == 1
    assert payloads[0]["targets"][0]["move_class"] == "blunder"
    assert payloads[0]["targets"][0]["evaluation_before"]["value"] == 20
    assert "key_plies" in payloads[1]
    for body in requests:
        assert body["max_completion_tokens"] == 16384
        assert "max_tokens" not in body
        if model == "kimi-k3":
            assert body["reasoning_effort"] == "max"
            assert "thinking" not in body
        else:
            assert body["thinking"] == {"type": "enabled"}
            assert "reasoning_effort" not in body
    assert "SECRET-KIMI-BATCH-REASONING" not in page.content()
    assert "SECRET-KIMI-SUMMARY-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-KIMI-BATCH-REASONING" not in workspace
    assert "SECRET-KIMI-SUMMARY-REASONING" not in workspace
    assert "Kimi game summary" in workspace
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "Kimi key ply"
    )
    page.unroute(f"https://{host}/**", provider)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_custom_provider_complete_path_and_endpoint_isolation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    provider_requests: list[str] = []
    chat_bodies: list[dict[str, Any]] = []
    chat_headers: list[dict[str, str]] = []
    chat_attempts: list[str] = []
    same_origin_posts: list[str] = []
    other_requests: list[str] = []
    console_messages: list[str] = []
    fail_mode = {"value": ""}
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )
    page.on(
        "request",
        lambda request: (
            other_requests.append(request.url)
            if request.url.startswith("https://custom.test/v2")
            else None
        ),
    )
    page.on(
        "console",
        lambda message: console_messages.append(message.text),
    )

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        provider_requests.append(route.request.url)
        if route.request.method == "OPTIONS":
            if fail_mode["value"] == "cors":
                route.fulfill(
                    status=403, headers={"Content-Type": "text/plain"}
                )
                return
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=503,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"error": {"message": "unavailable"}}),
            )
            return
        chat_attempts.append(route.request.url)
        chat_headers.append(
            {key.lower(): value for key, value in route.request.headers.items()}
        )
        mode = fail_mode["value"]
        if mode == "abort":
            route.abort("failed")
            return
        if mode == "cors":
            route.abort("blockedbyresponse")
            return
        content = json.dumps(
            {
                "summary": (
                    "Custom no usage"
                    if mode == "no_usage"
                    else "Custom summary"
                ),
                "best_move_rationale": "engine facts",
                "missed_opportunities": "No engine-detected move-level omission.",
                "consequences": "The supplied Candidate Lines remain available.",
                "alternatives": "candidate lines",
                "uncertainty": "limited",
            }
        )
        if mode == "malformed":
            content = "{not-json"
        else:
            chat_bodies.append(route.request.post_data_json)
        response: dict[str, Any] = {
            "choices": [
                {
                    "finish_reason": "stop",
                    "message": {
                        "content": content,
                        "reasoning_content": "SECRET-CUSTOM-REASONING",
                    },
                }
            ]
        }
        if mode != "no_usage":
            response["usage"] = {
                "prompt_tokens": 3,
                "completion_tokens": 6,
                "completion_tokens_details": {"reasoning_tokens": 4},
                "total_tokens": 9,
            }
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(response),
        )

    page.route("https://custom.test/**", provider)
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("custom")
    expect(page.locator("[data-llm-base-url]")).to_have_value("")
    expect(page.locator("[data-custom-dialect-field]")).to_be_visible()
    expect(page.locator("[data-custom-budget-field]")).to_be_visible()
    expect(page.locator("[data-llm-compatibility]")).to_contain_text(
        "unverified"
    )
    assert provider_requests == []

    page.locator("[data-llm-base-url]").fill("http://custom.test/v1")
    page.locator("[data-llm-model]").fill("custom-model")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Provide an HTTPS Base URL"
    )

    page.locator("[data-llm-base-url]").fill("https://custom.test/v1")
    expect(page.locator("[data-llm-destination]")).to_contain_text(
        "https://custom.test/v1"
    )
    page.locator("[data-llm-model]").fill("custom-model")
    page.locator("[data-llm-api-key]").fill("sk-custom-secret")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")
    page.get_by_role("button", name="Fetch Models").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Model list could not be retrieved"
    )
    expect(page.locator("[data-llm-model]")).to_have_value("custom-model")
    page.get_by_role("button", name="Test Connection").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Connection test failed"
    )
    expect(page.locator("[data-llm-model]")).to_have_value("custom-model")

    page.locator("[data-llm-custom-dialect]").select_option("openai")
    page.locator("[data-llm-custom-budget-field]").select_option(
        "max_completion_tokens"
    )
    page.locator("[data-llm-effort]").select_option("max")
    page.locator("[data-llm-confirm]").check()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {
        "model": "custom-model",
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 16384,
        "reasoning_effort": "max",
    }
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-status]")).to_contain_text("saved locally")

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    before_posts = len(same_origin_posts)
    before_attempts = len(chat_attempts)
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom summary"
    )
    body = chat_bodies[-1]
    assert body["reasoning_effort"] == "max"
    assert body["max_completion_tokens"] == 16384
    assert "max_tokens" not in body
    assert "thinking" not in body
    assert chat_headers[0]["authorization"] == "Bearer sk-custom-secret"
    expect(page.locator("[data-explanation-usage]")).to_contain_text("total 9")
    expect(page.locator("[data-explanation-usage]")).to_contain_text(
        "reasoning 4"
    )
    assert "SECRET-CUSTOM-REASONING" not in page.content()
    assert "sk-custom-secret" not in page.content()
    assert "sk-custom-secret" not in page.evaluate(
        "() => JSON.stringify(localStorage)"
    )
    assert "sk-custom-secret" not in _credential_record_text(page)
    assert "sk-custom-secret" not in _unified_workspace_record_text(page)
    assert "SECRET-CUSTOM-REASONING" not in _unified_workspace_record_text(page)
    assert "sk-custom-secret" not in "\n".join(console_messages)
    assert len(same_origin_posts) == before_posts
    assert len(chat_attempts) == before_attempts + 1

    fail_mode["value"] = "no_usage"
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom no usage"
    )
    expect(page.locator("[data-explanation-usage]")).to_have_text("")

    fail_mode["value"] = "malformed"
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "could not be generated"
    )
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom no usage"
    )

    fail_mode["value"] = "cors"
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "could not be reached from this browser"
    )
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom no usage"
    )
    assert len(same_origin_posts) == before_posts

    page.goto(f"{live_analysis_url}/settings")
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "custom.test/v1"
    )
    page.locator("[data-llm-base-url]").fill("https://custom.test/v2")
    expect(page.locator("[data-llm-destination]")).to_contain_text(
        "https://custom.test/v2"
    )
    expect(page.locator("[data-llm-consent]")).not_to_be_checked()
    expect(page.locator("[data-llm-confirm]")).not_to_be_checked()
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Confirm privacy consent and the exact request parameters"
    )
    page.locator("[data-llm-consent]").check()
    page.locator("[data-llm-confirm]").check()
    page.get_by_role("button", name="Unlock").click()
    expect(page.locator("[data-llm-status]")).to_contain_text(
        "Check the passphrase and Provider"
    )
    assert other_requests == []

    page.locator("[data-llm-api-key]").fill("sk-custom-other")
    page.locator("[data-llm-passphrase]").fill("correct horse battery")
    page.locator("[data-llm-passphrase-confirm]").fill("correct horse battery")
    page.get_by_role("button", name="Save LLM Profile").click()
    expect(page.locator("[data-llm-credential-meta]")).to_contain_text(
        "custom.test/v2"
    )
    expect(page.locator("[data-llm-credential-state]")).to_contain_text(
        "unlocked"
    )
    assert other_requests == []
    page.unroute("https://custom.test/**", provider)


def test_browser_custom_provider_blocks_unresolved_dialect_controls(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/settings")
    page.locator("[data-llm-provider]").select_option("custom")
    page.locator("[data-llm-base-url]").fill("https://custom.test/v1")
    page.locator("[data-llm-model]").fill("custom-model")

    expect(page.locator("[data-llm-effort]")).to_be_disabled()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "Select a Reasoning dialect"
    )
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "generation token field"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {"error": "custom_dialect_unresolved"}

    page.locator("[data-llm-custom-budget-field]").select_option("max_tokens")
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {"error": "custom_dialect_unresolved"}

    page.locator("[data-llm-custom-dialect]").select_option("none")
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "This dialect sends no Reasoning fields"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {"error": "reasoning_dialect_conflict"}

    page.locator("[data-llm-reasoning]").uncheck()
    expect(page.locator("[data-llm-effort]")).to_be_disabled()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {
        "model": "custom-model",
        "response_format": {"type": "json_object"},
        "max_tokens": 16384,
    }

    page.locator("[data-llm-custom-dialect]").select_option("thinking")
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "disabled"}
    page.locator("[data-llm-reasoning]").check()
    expect(page.locator("[data-llm-effort]")).to_be_disabled()
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview["thinking"] == {"type": "enabled"}

    page.locator("[data-llm-custom-dialect]").select_option("openai")
    expect(page.locator("[data-llm-effort]")).to_be_enabled()
    expect(page.locator("[data-llm-capabilities]")).to_contain_text(
        "Choose an explicit Reasoning effort"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {"error": "reasoning_effort_unresolved"}

    page.locator("[data-llm-effort]").select_option("high")
    page.locator("[data-llm-custom-budget-field]").select_option(
        "max_completion_tokens"
    )
    preview = json.loads(page.locator("[data-llm-preview]").inner_text())
    assert preview == {
        "model": "custom-model",
        "response_format": {"type": "json_object"},
        "max_completion_tokens": 16384,
        "reasoning_effort": "high",
    }


def test_browser_custom_blocks_unresolved_generation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    provider_requests: list[str] = []

    def provider(route) -> None:
        provider_requests.append(route.request.url)
        route.fulfill(
            status=200,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Content-Type": "application/json",
            },
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "must not run",
                                        "best_move_rationale": "facts",
                                        "missed_opportunities": "none",
                                        "consequences": "none",
                                        "alternatives": "lines",
                                        "uncertainty": "none",
                                    }
                                )
                            }
                        }
                    ]
                }
            ),
        )

    page.route("https://custom.test/**", provider)
    _route_fake_key_assessment(page)
    _configure_custom_profile(
        page,
        live_analysis_url,
        dialect="",
        budget_field="",
        effort="",
    )
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "Select a Reasoning dialect"
    )
    assert provider_requests == []
    page.unroute("https://custom.test/**", provider)


def test_browser_custom_uses_real_cross_origin_provider(
    browser_page: Page,
    live_analysis_url: str,
    local_cross_origin_llm: dict[str, Any],
) -> None:
    page = browser_page
    local = local_cross_origin_llm
    local["state"]["mode"] = "success"
    local["state"]["requests"].clear()
    same_origin_posts: list[str] = []
    page.on(
        "request",
        lambda request: (
            same_origin_posts.append(request.url)
            if request.method == "POST"
            and request.url.startswith(live_analysis_url)
            else None
        ),
    )
    _configure_custom_profile(
        page, live_analysis_url, endpoint=local["url"]
    )
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-explanation-passphrase]").fill("correct horse battery")
    before_posts = len(same_origin_posts)
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom local summary"
    )
    posts = [
        request
        for request in local["state"]["requests"]
        if request["method"] == "POST"
    ]
    assert len(posts) == 1
    assert posts[0]["headers"]["authorization"] == "Bearer sk-custom-secret"
    body = json.loads(posts[0]["body"])
    assert body["reasoning_effort"] == "max"
    assert body["max_completion_tokens"] == 16384
    assert len(same_origin_posts) == before_posts

    local["state"]["mode"] = "cors"
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-explanation-status]")).to_contain_text(
        "could not be reached from this browser"
    )
    expect(page.locator("[data-explanation-summary]")).to_have_text(
        "Custom local summary"
    )
    posts = [
        request
        for request in local["state"]["requests"]
        if request["method"] == "POST"
    ]
    assert len(posts) >= 1
    assert len(same_origin_posts) == before_posts


def test_browser_game_exports_pgn_and_markdown(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()
    fake_analysis["plies"][0]["evaluation_after"] = {
        "kind": "cp",
        "value": -50,
        "text": "-0.50",
    }

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Export"]\n[White "Alice"]\n[Black "Bob"]\n[Result "*"]\n\n'
        "1. e4 {keep me} (1. d4 d5) *"
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    with page.expect_download() as download_info:
        page.locator("[data-game-export-pgn]").click()
    download = download_info.value
    assert download.suggested_filename.endswith(".pgn")
    pgn_content = Path(download.path()).read_text(encoding="utf-8")
    exported = chess.pgn.read_game(io.StringIO(pgn_content))
    assert exported is not None
    assert exported.headers["Event"] == "Export"
    assert "ChessFEN Analysis: schema 2" in (exported.comment or "")
    assert "rules wdl-2026-11-27" in (exported.comment or "")
    assert "WDL evidence native" in (exported.comment or "")
    assert "Time budget 2000 ms" in (exported.comment or "")
    assert "Reached depth" in (exported.comment or "")
    assert "Time-capped" in (exported.comment or "")
    first = exported.next()
    assert first is not None
    assert first.san() == "e4"
    assert len(exported.variations) == 2
    assert exported.variations[1].san() == "d4"
    assert "keep me" in (first.comment or "")
    assert "[%eval -0.50]" in (first.comment or "")
    assert "Move class: Blunder." in (first.comment or "")
    assert 4 in first.nags

    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    markdown_download = download_info.value
    assert markdown_download.suggested_filename.endswith(".md")
    markdown = Path(markdown_download.path()).read_text(encoding="utf-8")
    assert "# ChessFEN Game Analysis" in markdown
    assert "## Input PGN" in markdown
    assert "## Mainline evaluation" in markdown
    assert "## Key Ply details" in markdown
    assert "### 1. e4" in markdown
    assert "**Win-rate loss:** 20.0%" in markdown
    assert "**Turning Point:** Decisive" in markdown
    assert "**Key Ply:** Yes" in markdown
    assert "**Schema version:** 2" in markdown
    assert "**Rules version:** wdl-2026-11-27" in markdown
    assert "**WDL evidence:** Native" in markdown
    assert "**Time budget:** 2000 ms" in markdown
    assert "**Reached depth:**" in markdown
    assert "**Time-capped:**" in markdown
    assert "## Candidate Lines" in markdown
    candidate_section = markdown.split("## Candidate Lines", 1)[1].split(
        "## Provenance", 1
    )[0]
    assert "undefined" not in candidate_section
    assert re.search(r"1\. .+ · \S+", candidate_section)
    assert "Stockfish 19" in markdown
    assert "keep me" in markdown
    assert "sk-" not in markdown
    page.locator("[data-game-export-explanations]").uncheck()
    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    without_explanations = Path(download_info.value.path()).read_text(
        encoding="utf-8"
    )
    assert "## Key Ply explanations" not in without_explanations
    assert "**Generated Explanations:** Omitted" in without_explanations
    expect(page.locator("[data-game-export-status]")).to_contain_text(
        "Export ready."
    )
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_exports_estimated_evidence_and_degraded_turning(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()
    fake_analysis["wdl_status"] = "estimated"
    assessment = fake_analysis["plies"][0]["assessment"]
    assessment["metadata"]["wdl_status"] = "estimated"
    assessment["wdl_before_S"] = None
    assessment["wdl_after_S"] = None
    assessment["turning_score"] = None
    assessment["turning_level"] = "degraded"
    assessment["possible_decisive_turn"] = True

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    with page.expect_download() as download_info:
        page.locator("[data-game-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(encoding="utf-8")
    exported = chess.pgn.read_game(io.StringIO(pgn_content))
    assert exported is not None
    assert "WDL evidence estimated" in (exported.comment or "")
    assert "Time budget 2000 ms" in (exported.comment or "")
    assert "Reached depth" in (exported.comment or "")
    assert "Time-capped" in (exported.comment or "")
    first = exported.next()
    assert first is not None
    assert "Turning Point: Degraded." in (first.comment or "")
    assert "Move class: Blunder." in (first.comment or "")

    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "**WDL evidence:** Estimated" in markdown
    assert "**Time budget:** 2000 ms" in markdown
    assert "**Reached depth:**" in markdown
    assert "**Time-capped:**" in markdown
    assert "**Turning Point:** Degraded" in markdown
    assert "**Possible decisive change:** Yes" in markdown
    assert "**WDL before:**" not in markdown
    for legacy in ("Excellent", "Good", "Forced", "Brilliant"):
        assert legacy not in markdown
    page.unroute("**/tools/analysis/game/results", game_results)


@pytest.mark.parametrize(
    ("language", "heading"),
    [
        ("en", "# ChessFEN Game Analysis"),
        ("zh", "# ChessFEN 棋局分析"),
        ("de", "# ChessFEN-Partieanalyse"),
    ],
)
def test_browser_markdown_export_is_localized(
    browser_page: Page, live_analysis_url: str, language: str, heading: str
) -> None:
    page = browser_page
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(
        f"{live_analysis_url}/lang/{language}?next=/tools/analysis/pgn"
    )
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.locator('.pgn-form button[name="mode"][value="parse"]').click()
    page.locator('.pgn-form button[name="mode"][value="open"]').click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.locator("[data-game-start]").click()
    expect(page.locator("[data-game-export-pgn]")).to_be_visible(
        timeout=30_000
    )
    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert heading in markdown
    for fragment in {
        "en": [
            "**Schema version:** 2",
            "**Rules version:** wdl-2026-11-27",
            "**WDL evidence:** Native",
            "**Engine:** Stockfish 19",
            "**Search depth:** 16",
            "**MultiPV:** 3",
            "**Time budget:**",
            "**Reached depth:**",
            "**Time-capped:**",
            "**Provider:** Not available",
            "**Model:** Not available",
        ],
        "zh": [
            "**Schema 版本:** 2",
            "**规则版本:** wdl-2026-11-27",
            "**WDL 证据:** 原生",
            "**引擎:** Stockfish 19",
            "**搜索深度:** 16",
            "**MultiPV:** 3",
            "**时间预算:**",
            "**实际到达深度:**",
            "**受时间限制:**",
            "**Provider:** 暂无",
            "**模型:** 暂无",
        ],
        "de": [
            "**Schema-Version:** 2",
            "**Regelversion:** wdl-2026-11-27",
            "**WDL-Evidenz:** Nativ",
            "**Engine:** Stockfish 19",
            "**Suchtiefe:** 16",
            "**MultiPV:** 3",
            "**Zeitbudget:**",
            "**Erreichte Tiefe:**",
            "**Zeitbegrenzt:**",
            "**Provider:** Nicht verfügbar",
            "**Modell:** Nicht verfügbar",
        ],
    }[language]:
        assert fragment in markdown
    assert "sk-" not in markdown
    with page.expect_download() as download_info:
        page.locator("[data-game-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "sk-" not in pgn_content
    assert "ChessFEN Analysis: schema 2" in pgn_content
    assert "Move class: Blunder." in pgn_content
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_position_pgn_export_includes_move_assessment(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    _route_fake_key_assessment(page)
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.locator("#analysis-move").fill("e4")
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    with page.expect_download() as download_info:
        page.locator("[data-position-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(encoding="utf-8")
    exported = chess.pgn.read_game(io.StringIO(pgn_content))
    assert exported is not None
    comment = exported.comment or ""
    assert "ChessFEN Analysis: schema 2" in comment
    assert "WDL evidence native" in comment
    assert "Candidate Lines 3" in comment
    assert "Time budget 2000 ms" in comment
    assert "Reached depth" in comment
    assert "Time-capped" in comment
    assert "[%eval -0.80]" in comment
    assert "Win-rate loss: 20.0%." in comment
    assert "Move class: Blunder." in comment
    assert "Turning Point: Decisive." in comment

    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "**Move class:** Blunder" in markdown
    assert "**Win-rate loss:** 20.0%" in markdown
    assert "**Turning Point:** Decisive" in markdown
    assert "**Displayed Candidate Lines:** 3" in markdown


def test_browser_terminal_position_exports_without_wdl_evidence(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_CHECKMATE_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    with page.expect_download() as download_info:
        page.locator("[data-position-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(encoding="utf-8")
    exported = chess.pgn.read_game(io.StringIO(pgn_content))
    assert exported is not None
    assert "ChessFEN Analysis: schema 2" in (exported.comment or "")
    assert "WDL evidence not available" in (exported.comment or "")
    assert "Time budget not available" in (exported.comment or "")
    assert "Reached depth not available" in (exported.comment or "")
    assert "Time-capped positions not available" in (
        exported.comment or ""
    )

    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "**Schema version:** 2" in markdown
    assert "**WDL evidence:** Not available" in markdown
    assert "**Time budget:** Not available" in markdown
    assert "**Reached depth:** Not available" in markdown
    assert "**Time-capped:** Not available" in markdown


def test_browser_position_exports_pgn_and_markdown(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    with page.expect_download() as download_info:
        page.locator("[data-position-export-pgn]").click()
    pgn_content = Path(download_info.value.path()).read_text(encoding="utf-8")
    exported = chess.pgn.read_game(io.StringIO(pgn_content))
    assert exported is not None
    assert exported.headers["SetUp"] == "1"
    assert exported.headers["FEN"] == _START_FEN
    assert exported.board().fen() == _START_FEN
    assert "ChessFEN Analysis: schema 2" in (exported.comment or "")
    assert exported.next() is not None
    assert len(exported.variations) == 3

    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "# ChessFEN Position Analysis" in markdown
    assert "## Input Full FEN" in markdown
    assert _START_FEN in markdown
    assert "**Schema version:** 2" in markdown
    assert "**Rules version:** wdl-2026-11-27" in markdown
    assert "**WDL evidence:** Native" in markdown
    assert "**Time budget:** 2000 ms" in markdown
    assert "**Reached depth:**" in markdown
    assert "**Time-capped:**" in markdown
    assert "## Candidate Lines" in markdown
    assert "Stockfish 19" in markdown
    assert "sk-" not in markdown
    expect(page.locator("[data-position-export-status]")).to_contain_text(
        "Export ready."
    )


def test_browser_export_includes_optional_explanations_without_secrets(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "summary": "Export explanation summary.",
                                        "best_move_rationale": "Engine facts.",
                                        "missed_opportunities": "No engine-detected move-level omission.",
                                        "consequences": "The actual move keeps the position playable.",
                                        "alternatives": "Candidate Lines.",
                                        "uncertainty": "Limited evidence.",
                                    }
                                ),
                                "reasoning_content": "SECRET-EXPORT-REASONING",
                            }
                        }
                    ],
                    "usage": {"total_tokens": 12},
                }
            ),
        )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://api.openai.test/**", provider)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_mock_profile(page, live_analysis_url)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Export"]\n[White "A"]\n[Black "B"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Generate Explanation").click()
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "Export explanation summary."
    )

    with page.expect_download() as download_info:
        page.locator("[data-game-export-pgn]").click()
    included = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "Export explanation summary." in included
    assert "Best move rationale: Engine facts." in included
    assert (
        "Missed opportunities: No engine-detected move-level omission."
        in included
    )
    assert (
        "Consequences: The actual move keeps the position playable."
        in included
    )
    assert "[%eval" in included
    assert "sk-test-secret-value" not in included
    assert "correct horse battery" not in included
    assert "privacy consent" not in included.lower()
    assert "SECRET-EXPORT-REASONING" not in included

    page.locator("[data-game-export-explanations]").uncheck()
    with page.expect_download() as download_info:
        page.locator("[data-game-export-pgn]").click()
    omitted = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "Export explanation summary." not in omitted
    assert "[%eval" in omitted

    page.locator("[data-game-export-explanations]").check()
    with page.expect_download() as download_info:
        page.locator("[data-game-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "Export explanation summary." in markdown
    assert "**Provider:** openai" in markdown
    assert "**Model:** gpt-5" in markdown
    assert "sk-test-secret-value" not in markdown
    assert "correct horse battery" not in markdown
    assert "SECRET-EXPORT-REASONING" not in markdown
    page.unroute("https://api.openai.test/**", provider)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_custom_batches_and_summarizes_game(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    requests: list[dict[str, Any]] = []

    def provider(route) -> None:
        headers = {
            "Access-Control-Allow-Origin": "*",
            "Access-Control-Allow-Headers": "authorization,content-type",
            "Access-Control-Allow-Methods": "GET,POST,OPTIONS",
            "Access-Control-Max-Age": "0",
        }
        if route.request.method == "OPTIONS":
            route.fulfill(status=204, headers=headers)
            return
        if route.request.url.endswith("/models"):
            route.fulfill(
                status=200,
                headers={**headers, "Content-Type": "application/json"},
                body=json.dumps({"data": [{"id": "custom-model"}]}),
            )
            return
        body = route.request.post_data_json
        requests.append(body)
        payload = json.loads(body["messages"][1]["content"])
        if "targets" in payload:
            content = json.dumps(
                {
                    "explanations": [
                        {
                            "ply": target["ply"],
                            "summary": "Custom key ply",
                            "best_move_rationale": "engine facts",
                    "missed_opportunities": "No engine-detected move-level omission.",
                    "consequences": "The supplied Candidate Lines remain available.",
                            "alternatives": "candidate lines",
                            "uncertainty": "limited",
                        }
                        for target in payload["targets"]
                    ]
                }
            )
            reasoning = "SECRET-CUSTOM-BATCH-REASONING"
        else:
            content = json.dumps(
                {
                    "summary": "Custom game summary",
                    "uncertainty": "limited",
                }
            )
            reasoning = "SECRET-CUSTOM-SUMMARY-REASONING"
        route.fulfill(
            status=200,
            headers={**headers, "Content-Type": "application/json"},
            body=json.dumps(
                {
                    "choices": [
                        {
                            "finish_reason": "stop",
                            "message": {
                                "content": content,
                                "reasoning_content": reasoning,
                            },
                        }
                    ],
                    "usage": {
                        "prompt_tokens": 3,
                        "completion_tokens": 6,
                        "completion_tokens_details": {"reasoning_tokens": 4},
                        "total_tokens": 9,
                    },
                }
            ),
        )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("https://custom.test/**", provider)
    _route_fake_key_assessment(page)
    page.route("**/tools/analysis/game/results", game_results)
    _configure_custom_profile(
        page,
        live_analysis_url,
        dialect="openai",
        budget_field="max_tokens",
        effort="high",
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill(
        '[Event "Custom"]\n[White "A"]\n[Black "B"]\n[Result "*"]\n\n1. e4 *'
    )
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analyzing", timeout=30_000
    )
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    _select_analysis_tab(page, "explanations")
    page.locator("[data-game-batch-preview]").click()
    page.locator("[data-game-explanation-passphrase]").fill(
        "correct horse battery"
    )
    page.get_by_role("button", name="Confirm and Generate").click()
    expect(page.locator("[data-game-batch-status]")).to_contain_text(
        "Key Ply explanations and summary complete.", timeout=30_000
    )
    expect(page.locator("[data-game-summary-text]")).to_have_text(
        "Custom game summary"
    )
    expect(page.locator("[data-game-token-usage]")).to_contain_text("total 18")
    assert len(requests) == 2
    payloads = [json.loads(item["messages"][1]["content"]) for item in requests]
    assert len(payloads[0]["targets"]) == 1
    assert "key_plies" in payloads[1]
    for body in requests:
        assert body["reasoning_effort"] == "high"
        assert body["max_tokens"] == 16384
        assert "max_completion_tokens" not in body
    assert "SECRET-CUSTOM-BATCH-REASONING" not in page.content()
    assert "SECRET-CUSTOM-SUMMARY-REASONING" not in page.content()
    workspace = _unified_workspace_record_text(page)
    assert "SECRET-CUSTOM-BATCH-REASONING" not in workspace
    assert "SECRET-CUSTOM-SUMMARY-REASONING" not in workspace
    assert "Custom game summary" in workspace
    _select_analysis_tab(page, "plies")
    page.locator("[data-game-moves] [data-ply='1']").click()
    _select_analysis_tab(page, "explanations")
    expect(page.locator("[data-game-explanation-summary]")).to_have_text(
        "Custom key ply"
    )
    page.unroute("https://custom.test/**", provider)
    page.unroute("**/tools/analysis/game/results", game_results)


def test_browser_cross_browser_primary_workflows(
    cross_browser_page: tuple[str, Page], live_analysis_url: str
) -> None:
    name, page = cross_browser_page
    page.goto(f"{live_analysis_url}/settings")
    expect(page.locator("[data-llm-provider]")).to_be_visible()
    expect(page.get_by_role("button", name="Save LLM Profile")).to_be_visible()

    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=90_000
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    with page.expect_download() as download_info:
        page.locator("[data-position-export-markdown]").click()
    markdown = Path(download_info.value.path()).read_text(encoding="utf-8")
    assert "# ChessFEN Position Analysis" in markdown, name

    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=90_000
    )
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_be_visible()
    expect(page.locator("[data-game-export-pgn]")).to_be_visible()


def test_browser_old_position_url_opens_the_unified_workspace(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/tools/analysis")

    expect(page).to_have_url(
        f"{live_analysis_url}/analysis?source=position"
    )
    expect(page.locator("[data-analysis-source-nav]")).to_be_visible()
    expect(page.locator('[data-analysis-source-nav] [aria-current="page"]')).to_have_text(
        re.compile(r"Position analysis")
    )


def test_browser_position_mobile_keeps_the_result_board_first(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 844})
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )

    assert page.evaluate(
        """() => {
          const result = document.querySelector(
            ".analysis-workspace .result-panel"
          ).getBoundingClientRect();
          const source = document.querySelector(
            ".analysis-workspace .tool-panel"
          ).getBoundingClientRect();
          return result.top < source.top;
        }"""
    )
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )


@pytest.mark.parametrize("language", ["en", "zh", "de"])
def test_browser_localized_game_result_mobile_layout(
    browser_page: Page, live_analysis_url: str, language: str
) -> None:
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 844})
    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(
        f"{live_analysis_url}/lang/{language}"
        "?next=/analysis%3Fsource%3Dgame"
    )
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.locator('.pgn-form button[name="mode"][value="parse"]').click()
    page.locator('.pgn-form button[name="mode"][value="open"]').click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.locator("[data-game-start]").click()
    expect(page.locator("[data-game-moves] [data-ply='1']")).to_be_visible(
        timeout=30_000
    )
    labels = {
        "en": (
            "Only Key Plies",
            "Exact facts",
            "Time budget",
            "Reached depth",
            "Time-capped",
            "No",
            "Depth",
        ),
        "zh": (
            "仅关键半步",
            "确定事实",
            "时间预算",
            "实际到达深度",
            "受时间限制",
            "否",
            "深度",
        ),
        "de": (
            "Nur Schlüsselzüge",
            "Exakte Fakten",
            "Zeitbudget",
            "Erreichte Tiefe",
            "Zeitbegrenzt",
            "Nein",
            "Tiefe",
        ),
    }[language]
    expect(page.locator(".game-move-toolbar")).to_contain_text(labels[0])
    settingsSummary = page.locator("[data-engine-provenance]")
    expect(settingsSummary).to_contain_text(labels[2])
    expect(settingsSummary).to_contain_text(labels[6])
    provenance = page.locator("[data-game-provenance]")
    expect(provenance).to_contain_text(labels[2])
    expect(provenance).to_contain_text(labels[3])
    expect(provenance).to_contain_text(labels[4])
    page.locator("[data-game-moves] [data-ply='1']").click()
    expect(page.locator("[data-game-detail]")).to_be_visible()
    expect(page.locator("[data-game-exact] h4")).to_have_text(labels[1])
    expect(page.locator("[data-game-detail-reached]")).to_have_text("16")
    expect(
        page.locator("[data-game-detail-time-capped]")
    ).to_have_text(labels[5])
    expect(page.locator("[data-game-detail-pv]")).not_to_be_empty()
    assert page.evaluate(
        """() => {
          const boxes = [...document.querySelectorAll(
            "[data-game-exact] .analysis-fact-list > div"
          )].map((node) => node.getBoundingClientRect());
          return boxes.every((left, index) =>
            boxes.every((right, other) =>
              index === other ||
              left.right <= right.left ||
              right.right <= left.left ||
              left.bottom <= right.top ||
              right.bottom <= left.top
            )
          );
        }"""
    )
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )
    page.unroute("**/tools/analysis/game/results", game_results)


@pytest.mark.parametrize("language", ["zh", "de"])
def test_browser_localized_mobile_layout_has_no_overflow(
    browser_page: Page, live_analysis_url: str, language: str
) -> None:
    page = browser_page
    page.set_viewport_size({"width": 390, "height": 844})
    for path in ("/analysis", "/settings", "/analysis?source=game"):
        page.goto(f"{live_analysis_url}/lang/{language}?next={path}")
        expect(page.get_by_role("heading", level=1)).to_have_count(1)
        assert page.evaluate(
            "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
        ), f"{language} {path}"


def test_browser_multithread_stockfish_worker_proof(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    result = page.evaluate(
        """async () => {
          const capabilities = {
            secure: window.isSecureContext,
            isolated: window.crossOriginIsolated,
            sharedArrayBuffer: typeof SharedArrayBuffer !== "undefined",
            worker: typeof Worker !== "undefined",
          };
          const worker = new Worker(
            "/static/vendor/stockfish/stockfish-19-lite-multi.js"
          );
          const transcript = [];
          const workerErrors = [];
          worker.onerror = (event) => workerErrors.push(event.message);
          const waitFor = (needle, timeout = 30000) =>
            new Promise((resolve, reject) => {
              const timer = setTimeout(
                () => reject(new Error(`timeout: ${needle}`)),
                timeout
              );
              const inspect = (event) => {
                const text =
                  typeof event.data === "string"
                    ? event.data
                    : event.data?.data || "";
                transcript.push(text);
                if (text.startsWith(needle)) {
                  clearTimeout(timer);
                  worker.removeEventListener("message", inspect);
                  resolve(text);
                }
              };
              worker.addEventListener("message", inspect);
            });
          try {
            worker.postMessage("uci");
            const uciok = await waitFor("uciok");
            worker.postMessage("setoption name Threads value 2");
            worker.postMessage("setoption name Hash value 32");
            worker.postMessage("isready");
            const readyok = await waitFor("readyok");
            worker.postMessage("position startpos");
            worker.postMessage("go depth 5");
            const bestmove = await waitFor("bestmove");
            worker.terminate();
            return {
              capabilities,
              uciok,
              readyok,
              bestmove,
              transcript,
              workerErrors,
            };
          } catch (error) {
            worker.terminate();
            return {
              capabilities,
              error: String(error),
              transcript,
              workerErrors,
            };
          }
        }"""
    )
    assert result["capabilities"] == {
        "secure": True,
        "isolated": True,
        "sharedArrayBuffer": True,
        "worker": True,
    }
    assert "error" not in result, result
    assert result["uciok"] == "uciok"
    assert result["readyok"] == "readyok"
    assert result["bestmove"].startswith("bestmove ")
    for path in ("/", "/settings"):
        page.goto(f"{live_analysis_url}{path}")
        assert page.evaluate("() => window.crossOriginIsolated") is False


def test_browser_engine_uses_single_thread_without_isolation(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    multithread_requests: list[str] = []
    page.on(
        "request",
        lambda request: (
            multithread_requests.append(request.url)
            if "stockfish-19-lite-multi" in request.url
            else None
        ),
    )

    def no_isolation(route) -> None:
        response = route.fetch()
        headers = {
            key: value
            for key, value in response.headers.items()
            if key.lower()
            not in {
                "cross-origin-opener-policy",
                "cross-origin-embedder-policy",
            }
        }
        route.fulfill(response=response, headers=headers)

    page.route(f"{live_analysis_url}/analysis", no_isolation)
    page.goto(f"{live_analysis_url}/analysis")
    assert page.evaluate("() => window.crossOriginIsolated") is False
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "single-threaded"
    )
    assert multithread_requests == []
    page.unroute(f"{live_analysis_url}/analysis", no_isolation)


def test_browser_engine_falls_back_when_multithread_init_fails(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.add_init_script(
        """(() => {
          const NativeWorker = window.Worker;
          window.Worker = class extends NativeWorker {
            constructor(url, options) {
              super(url, options);
              if (String(url).includes("stockfish-19-lite-multi.js")) {
                setTimeout(
                  () => this.dispatchEvent(
                    new ErrorEvent("error", { message: "simulated init" })
                  ),
                  0
                );
              }
            }
          };
        })()"""
    )
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "single-threaded"
    )
    expect(page.locator("[data-candidate-line]")).to_have_count(3)
    expect(page.locator("[data-workspace-status]")).to_contain_text(
        "Multithreaded Stockfish was unavailable"
    )
    workspace = json.loads(_unified_workspace_record_text(page))
    assert workspace["current"]["engine"]["fallback"] is True
    page.reload()
    expect(page.locator("[data-analysis-status]")).to_contain_text("Restored")
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "single-threaded"
    )


def test_browser_engine_mid_run_fallback_preserves_completed_positions(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.add_init_script(
        """(() => {
          const NativeWorker = window.Worker;
          window.__engineSearches = 0;
          window.Worker = class extends NativeWorker {
            constructor(url, options) {
              super(url, options);
              if (!String(url).includes("stockfish-19-lite-multi.js")) return;
              const nativePost = this.postMessage.bind(this);
              this.postMessage = (message, ...args) => {
                nativePost(message, ...args);
                if (typeof message === "string" && message.startsWith("go ")) {
                  window.__engineSearches += 1;
                  if (window.__engineSearches === 2) {
                    setTimeout(
                      () => this.dispatchEvent(
                        new ErrorEvent("error", { message: "simulated search" })
                      ),
                      100
                    );
                  }
                }
              };
            }
          };
        })()"""
    )
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 e5 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    page.get_by_role("button", name="Start Game Analysis").click()
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=60_000
    )
    expect(page.locator("[data-engine-runtime]")).to_contain_text(
        "mixed runtime"
    )
    expect(page.locator("[data-game-moves] [data-ply='2']")).to_be_visible()
    page.locator("[data-game-moves] [data-ply='1']").click()
    expect(page.locator("[data-game-lines] .candidate-line")).to_have_count(3)
    expect(page.locator("[data-game-evaluation]")).not_to_be_empty()
    workspace = json.loads(_unified_workspace_record_text(page))
    assert workspace["current"]["engine"]["mixed"] is True
    assert workspace["current"]["engine"]["runtime"] == "single-threaded"


def test_browser_engine_stops_after_repeated_init_failures(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.add_init_script(
        """(() => {
          const NativeWorker = window.Worker;
          window.__workerStarts = 0;
          window.Worker = class extends NativeWorker {
            constructor(url, options) {
              super(url, options);
              window.__workerStarts += 1;
              setTimeout(
                () => this.dispatchEvent(
                  new ErrorEvent("error", { message: "simulated failure" })
                ),
                0
              );
            }
          };
        })()"""
    )
    page.goto(f"{live_analysis_url}/analysis")
    page.locator("#analysis-fen").fill(_START_FEN)
    page.get_by_role("button", name="Start analysis").click()
    expect(page.locator("[data-analysis-error]")).to_contain_text(
        "Stockfish could not start or stopped unexpectedly. Reload the page and check that this browser supports Web Workers and WebAssembly."
    )
    expect(page.locator("[data-analysis-status]")).to_contain_text(
        "Analysis stopped"
    )
    assert page.evaluate("() => window.__workerStarts") <= 2


def test_browser_analysis_accessibility_and_mobile_layout(
    browser_page: Page, live_analysis_url: str
) -> None:
    page = browser_page
    page.goto(f"{live_analysis_url}/analysis")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    expect(page.get_by_label("Full FEN")).to_be_visible()
    expect(page.get_by_label("Actual move")).to_be_visible()
    expect(page.locator("#analysis-multipv")).to_be_visible()
    expect(
        page.get_by_label("Time budget per Position")
    ).to_be_visible()
    expect(page.locator("#analysis-time-budget option")).to_have_count(5)
    expect(page.get_by_label("Engine resource")).to_be_visible()
    expect(page.locator("[data-llm-config-summary]")).to_have_text(
        "No LLM Profile configured."
    )
    status = page.locator("[data-analysis-status]")
    expect(status).to_have_attribute("role", "status")
    expect(status).to_have_attribute("aria-live", "polite")
    page.keyboard.press("Tab")
    focus = page.evaluate(
        """() => {
          const element = document.activeElement;
          const style = getComputedStyle(element);
          return {
            outlineStyle: style.outlineStyle,
            outlineWidth: style.outlineWidth,
            boxShadow: style.boxShadow,
          };
        }"""
    )
    assert focus["outlineStyle"] == "solid"
    assert focus["outlineWidth"] != "0px"

    page.set_viewport_size({"width": 390, "height": 844})
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )
    start = page.locator("[data-analysis-start]")
    start.scroll_into_view_if_needed()
    expect(start).to_be_in_viewport()

    page.goto(f"{live_analysis_url}/settings")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    expect(page.locator("#llm-provider")).to_be_visible()
    expect(page.locator("#llm-base-url")).to_be_visible()
    expect(page.locator("#llm-model")).to_be_visible()
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )

    fake_analysis = _single_ply_game_analysis()

    def game_results(route) -> None:
        route.fulfill(
            status=200,
            content_type="application/json",
            body=json.dumps(fake_analysis),
        )

    page.route("**/tools/analysis/game/results", game_results)
    page.goto(f"{live_analysis_url}/tools/analysis/pgn")
    expect(page.get_by_role("heading", level=1)).to_have_count(1)
    page.locator("#pgn").fill('[White "A"]\n[Black "B"]\n\n1. e4 *')
    page.get_by_role("button", name="Parse PGN").click()
    page.get_by_role("button", name="Open Game").click()
    page.wait_for_load_state("load")
    page.wait_for_selector("[data-game-root][data-game-ready='true']")
    start = page.locator("[data-game-start]")
    start.focus()
    page.keyboard.press("Enter")
    expect(page.locator("[data-game-status]")).to_contain_text(
        "Analysis complete", timeout=30_000
    )
    move = page.locator("[data-game-moves] [data-ply='1']")
    move_text = move.inner_text()
    assert re.search(
        "Best|Great|Miss|Inaccuracy|Mistake|Blunder",
        move_text,
    )
    assert re.search(r"[+-]?(?:\d+\.\d+|M\d+)", move_text)
    assert page.evaluate(
        """() => {
          const result = document.querySelector(
            ".analysis-workspace .result-panel"
          ).getBoundingClientRect();
          const source = document.querySelector(
            ".analysis-workspace .tool-panel"
          ).getBoundingClientRect();
          return result.top < source.top;
        }"""
    )
    tablist = page.get_by_role("tablist")
    expect(tablist).to_be_visible()
    plies_tab = page.get_by_role("tab", name="Plies")
    lines_tab = page.get_by_role("tab", name="Candidate Lines")
    explanations_tab = page.get_by_role("tab", name="Explanations")
    expect(plies_tab).to_have_attribute("aria-selected", "true")
    expect(page.locator('[data-analysis-panel="plies"]')).to_be_visible()
    lines_tab.click()
    expect(lines_tab).to_have_attribute("aria-selected", "true")
    expect(page.locator('[data-analysis-panel="lines"]')).to_be_visible()
    expect(page.locator('[data-analysis-panel="plies"]')).to_be_hidden()
    plies_tab.focus()
    page.keyboard.press("ArrowRight")
    expect(lines_tab).to_have_attribute("aria-selected", "true")
    explanations_tab.click()
    expect(page.locator('[data-analysis-panel="explanations"]')).to_be_visible()
    plies_tab.click()
    expect(page.locator('[data-analysis-panel="plies"]')).to_be_visible()
    graph = page.locator("[data-game-graph] svg")
    expect(graph).to_have_attribute("role", "group")
    expect(graph).to_have_attribute("aria-label", "Evaluation graph")
    expect(
        page.locator('[data-game-graph] [data-graph-ply="1"]')
    ).to_have_attribute("aria-label", "Evaluation graph 1")
    page.locator("[data-game-export-pgn]").scroll_into_view_if_needed()
    expect(page.locator("[data-game-export-pgn]")).to_be_in_viewport()
    assert page.evaluate(
        "() => document.documentElement.scrollWidth <= window.innerWidth + 1"
    )
