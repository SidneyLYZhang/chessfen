from __future__ import annotations

import io

import chess
import chess.pgn
import pytest
from fastapi.testclient import TestClient

from chessfen.analysis_export import (
    CandidateExport,
    ExportError,
    ExportExplanation,
    ExportMetadata,
    PlyAnnotation,
    annotated_game_pgn,
    position_pgn,
)

_EN = {"Accept-Language": "en"}
_ORIGIN = {"Origin": "http://testserver"}
_START_FEN = "rnbqkbnr/pppppppp/8/8/8/8/PPPPPPPP/RNBQKBNR w KQkq - 0 1"
_METADATA = ExportMetadata(
    schema_version=2,
    rules_version="wdl-2026-11-27",
    wdl_status="native",
    engine_version="Stockfish 19",
    depth=16,
    engine_multipv=3,
    display_lines=3,
    time_budget_ms=2000,
    reached_depth_min=14,
    reached_depth_max=16,
    time_capped_count=3,
)
_PGN = """[Event "Original"]
[Site "Local"]
[White "Alice"]
[Black "Bob"]
[Result "1-0"]

1. e4 {Original first move} (1. d4 d5) 1... e5 $1 2. Nf3 {Original knight} Nc6
3. Bb5 a6 1-0
"""
_SECOND_PGN = """[Event "Second"]
[White "Carol"]
[Black "Dan"]
[Result "0-1"]

1. d4 d5 0-1
"""
_EXPLANATION = ExportExplanation(
    summary="Central pressure.",
    best_move_rationale="The best line controls the centre.",
    missed_opportunities="The actual move omitted the central pawn break.",
    consequences="Black equalises after the actual move.",
    alternatives="The second line is playable.",
    uncertainty="Strategic intent is limited.",
)


def _read_game(content: str) -> chess.pgn.Game:
    game = chess.pgn.read_game(io.StringIO(content))
    assert game is not None
    return game


def test_game_export_preserves_source_and_attaches_annotations() -> None:
    content = annotated_game_pgn(
        _PGN,
        0,
        [
            PlyAnnotation(
                ply=1,
                move_class="normal",
                score_kind="cp",
                score_value=20,
                tags=("best",),
                cpl=0,
                mate_loss=False,
                explanation=_EXPLANATION,
            ),
            PlyAnnotation(
                ply=2,
                move_class="inaccuracy",
                score_kind="cp",
                score_value=-80,
                cpl=180,
                loss_pct=6.5,
                mate_loss=False,
            ),
        ],
        include_explanations=True,
        metadata=_METADATA,
    )
    game = _read_game(content)
    assert game.headers["Event"] == "Original"
    assert game.headers["White"] == "Alice"
    assert "schema 2" in (game.comment or "")
    assert "rules wdl-2026-11-27" in (game.comment or "")
    assert "WDL evidence native" in (game.comment or "")
    assert "depth 16" in (game.comment or "")
    assert "MultiPV 3" in (game.comment or "")
    assert "Time budget 2000 ms" in (game.comment or "")
    assert "Reached depth 14-16" in (game.comment or "")
    assert "Time-capped positions 3" in (game.comment or "")
    assert len(game.variations) == 2
    assert game.variations[1].san() == "d4"
    first = game.next()
    assert first is not None
    assert first.san() == "e4"
    assert "Original first move" in (first.comment or "")
    assert "[%eval 0.20]" in (first.comment or "")
    assert "Move class: Normal." not in (first.comment or "")
    assert "Tags: Best." in (first.comment or "")
    assert "Central pressure." in (first.comment or "")
    assert (
        "Best move rationale: The best line controls the centre."
        in (first.comment or "")
    )
    assert (
        "Missed opportunities: The actual move omitted the central pawn break."
        in (first.comment or "")
    )
    assert (
        "Consequences: Black equalises after the actual move."
        in (first.comment or "")
    )
    assert first.nags == set()
    second = first.next()
    assert second is not None
    assert second.san() == "e5"
    assert "[%eval -0.80]" in (second.comment or "")
    assert "[%cpl 180]" in (second.comment or "")
    assert "Win-rate loss: 6.5%." in (second.comment or "")
    assert "Move class: Inaccuracy." in (second.comment or "")
    assert second.nags == {1, 6}
    assert list(game.mainline_moves())[:3] == [
        chess.Move.from_uci("e2e4"),
        chess.Move.from_uci("e7e5"),
        chess.Move.from_uci("g1f3"),
    ]
    third = second.next()
    assert third is not None
    assert "Original knight" in (third.comment or "")


def test_game_export_uses_standard_nags_for_each_move_class() -> None:
    content = annotated_game_pgn(
        _PGN,
        0,
        [
            PlyAnnotation(1, "normal", "cp", 20),
            PlyAnnotation(2, "inaccuracy", "cp", -80),
            PlyAnnotation(3, "mistake", "cp", -200),
            PlyAnnotation(4, "blunder", "cp", -500),
            PlyAnnotation(5, "normal", "cp", 0),
            PlyAnnotation(6, "normal", "cp", 0),
        ],
        include_explanations=False,
        metadata=_METADATA,
    )
    game = _read_game(content)
    node = game.next()
    assert node is not None
    expected = [
        set(),
        {1, 6},
        {2},
        {4},
        set(),
        set(),
    ]
    for nags in expected:
        assert node.nags == nags
        following = node.next()
        if following is None:
            break
        node = following


def test_game_export_selects_one_game_and_can_omit_explanations() -> None:
    pgn = _PGN + "\n" + _SECOND_PGN
    content = annotated_game_pgn(
        pgn,
        1,
        [
            PlyAnnotation(
                ply=1,
                move_class="normal",
                score_kind="cp",
                score_value=10,
                cpl=20,
                mate_loss=False,
                explanation=_EXPLANATION,
            )
        ],
        include_explanations=False,
        metadata=_METADATA,
    )
    game = _read_game(content)
    assert game.headers["Event"] == "Second"
    assert game.headers["White"] == "Carol"
    assert "Central pressure." not in content
    assert "Move class: Normal." not in content
    assert "Alice" not in content


def test_game_export_rejects_invalid_ply_and_comment_braces() -> None:
    with pytest.raises(ExportError):
        annotated_game_pgn(
            _PGN,
            0,
            [
                PlyAnnotation(
                    ply=99,
                    move_class="normal",
                    score_kind="cp",
                    score_value=0,
                    cpl=0,
                    mate_loss=False,
                )
            ],
            include_explanations=True,
            metadata=_METADATA,
        )
    content = annotated_game_pgn(
        _PGN,
        0,
        [
            PlyAnnotation(
                ply=1,
                move_class="normal",
                score_kind="cp",
                score_value=0,
                cpl=0,
                mate_loss=False,
                explanation=ExportExplanation(
                    summary="braces } here",
                    best_move_rationale="rationale",
                    missed_opportunities="missed",
                    consequences="consequence",
                    alternatives="alt",
                    uncertainty="unknown",
                ),
            )
        ],
        include_explanations=True,
        metadata=_METADATA,
    )
    assert "braces } here" not in content
    assert "braces ) here" in content


def test_position_export_uses_fen_setup_and_legal_variations() -> None:
    content = position_pgn(
        _START_FEN,
        [
            CandidateExport(
                rank=1,
                score_kind="cp",
                score_value=30,
                moves=("e2e4", "e7e5"),
            ),
            CandidateExport(
                rank=2,
                score_kind="cp",
                score_value=20,
                moves=("d2d4", "d7d5"),
            ),
        ],
        "Position summary.",
        include_explanations=True,
        metadata=_METADATA,
    )
    game = _read_game(content)
    assert game.headers["SetUp"] == "1"
    assert game.headers["FEN"] == _START_FEN
    assert game.board().fen() == _START_FEN
    first = game.next()
    assert first is not None
    assert first.san() == "e4"
    assert len(game.variations) == 2
    assert game.variations[1].san() == "d4"
    assert "Position summary." in (game.comment or "")
    assert "schema 2" in (game.comment or "")
    assert "rules wdl-2026-11-27" in (game.comment or "")
    assert "WDL evidence native" in (game.comment or "")
    assert "Time budget 2000 ms" in (game.comment or "")
    assert "Reached depth 14-16" in (game.comment or "")
    assert "#1 0.30" in (first.comment or "")


def test_position_export_includes_assessment_and_provenance() -> None:
    content = position_pgn(
        _START_FEN,
        [],
        None,
        include_explanations=False,
        metadata=_METADATA,
        assessment=PlyAnnotation(
            ply=1,
            move_class="blunder",
            score_kind="cp",
            score_value=-80,
            tags=("miss",),
            cpl=100,
            loss_pct=20.0,
            turning_level="decisive",
        ),
    )
    game = _read_game(content)
    comment = game.comment or ""
    assert "schema 2" in comment
    assert "Candidate Lines 3" in comment
    assert "[%eval -0.80]" in comment
    assert "Win-rate loss: 20.0%." in comment
    assert "Move class: Blunder." in comment
    assert "Tags: Miss." in comment
    assert "Turning Point: Decisive." in comment


def test_position_export_rejects_illegal_candidate_line() -> None:
    with pytest.raises(ExportError):
        position_pgn(
            _START_FEN,
            [
                CandidateExport(
                    rank=1,
                    score_kind="cp",
                    score_value=0,
                    moves=("e2e5",),
                )
            ],
            None,
            include_explanations=False,
            metadata=_METADATA,
        )


def test_export_routes_require_origin_and_forbid_extra_fields(
    client: TestClient,
) -> None:
    payload = {
        "pgn": _PGN,
        "game_index": 0,
        "include_explanations": False,
        "schema_version": 2,
        "rules_version": "wdl-2026-11-27",
        "wdl_status": "native",
        "engine_version": "Stockfish 19",
        "depth": 16,
        "engine_multipv": 3,
        "display_lines": 3,
        "time_budget_ms": 500,
        "reached_depth_min": 12,
        "reached_depth_max": 14,
        "time_capped_count": 1,
        "annotations": [
            {
                "ply": 1,
                "move_class": "normal",
                "tags": ["best"],
                "score_kind": "cp",
                "score_value": 20,
                "cpl": 0,
                "loss_pct": 0.0,
                "turning_level": "non_turning",
                "mate_loss": False,
            }
        ],
    }
    denied = client.post("/tools/analysis/export/game/pgn", json=payload)
    assert denied.status_code == 403
    assert denied.json() == {"error": {"code": "invalid_origin"}}
    response = client.post(
        "/tools/analysis/export/game/pgn",
        json=payload,
        headers={**_EN, **_ORIGIN},
    )
    assert response.status_code == 200
    content = response.json()["content"]
    assert "Move class: Normal." not in content
    assert "Tags: Best." in content
    assert "schema 2" in content
    assert "rules wdl-2026-11-27" in content
    assert "Time budget 500 ms" in content
    assert "Reached depth 12-14" in content
    assert "Time-capped positions 1" in content
    mismatch = client.post(
        "/tools/analysis/export/game/pgn",
        json={**payload, "schema_version": 1},
        headers={**_EN, **_ORIGIN},
    )
    assert mismatch.status_code == 400
    assert mismatch.json() == {"error": {"code": "invalid_export"}}
    secret = {**payload, "api_key": "sk-secret"}
    rejected = client.post(
        "/tools/analysis/export/game/pgn",
        json=secret,
        headers={**_EN, **_ORIGIN},
    )
    assert rejected.status_code == 422
    assert "sk-secret" not in rejected.text
    omitted = {
        key: value
        for key, value in payload.items()
        if key
        not in {
            "time_budget_ms",
            "reached_depth_min",
            "reached_depth_max",
            "time_capped_count",
        }
    }
    missing = client.post(
        "/tools/analysis/export/game/pgn",
        json=omitted,
        headers={**_EN, **_ORIGIN},
    )
    assert missing.status_code == 200
    omitted_content = missing.json()["content"]
    assert "Time budget not available" in omitted_content
    assert "Reached depth not available" in omitted_content
    assert "Time-capped positions not available" in omitted_content


def test_position_export_route_declares_schema_and_rejects_mismatch(
    client: TestClient,
) -> None:
    payload = {
        "fen": _START_FEN,
        "include_explanations": False,
        "comment": None,
        "schema_version": 2,
        "rules_version": "wdl-2026-11-27",
        "wdl_status": "native",
        "engine_version": "Stockfish 19",
        "depth": 16,
        "engine_multipv": 3,
        "display_lines": 3,
        "time_budget_ms": 500,
        "reached_depth_min": 12,
        "reached_depth_max": 14,
        "time_capped_count": 1,
        "candidates": [],
    }
    response = client.post(
        "/tools/analysis/export/position/pgn",
        json=payload,
        headers={**_EN, **_ORIGIN},
    )
    assert response.status_code == 200
    content = response.json()["content"]
    assert "schema 2" in content
    assert "Time budget 500 ms" in content
    assert "Reached depth 12-14" in content
    assert "Time-capped positions 1" in content
    terminal_payload = {**payload}
    terminal_payload.pop("wdl_status")
    terminal = client.post(
        "/tools/analysis/export/position/pgn",
        json=terminal_payload,
        headers={**_EN, **_ORIGIN},
    )
    assert terminal.status_code == 200
    assert "WDL evidence not available" in terminal.json()["content"]
    unavailable = client.post(
        "/tools/analysis/export/position/pgn",
        json={
            **payload,
            "time_budget_ms": None,
            "reached_depth_min": None,
            "reached_depth_max": None,
        },
        headers={**_EN, **_ORIGIN},
    )
    assert unavailable.status_code == 200
    assert "Time budget Unlimited" in unavailable.json()["content"]
    assert "Reached depth not available" in unavailable.json()["content"]
    mismatch = client.post(
        "/tools/analysis/export/position/pgn",
        json={**payload, "rules_version": "legacy"},
        headers={**_EN, **_ORIGIN},
    )
    assert mismatch.status_code == 400
    assert mismatch.json() == {"error": {"code": "invalid_export"}}
