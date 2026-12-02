from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, TypeAlias

import chess
import chess.pgn

from chessfen.analysis import (
    AnalysisTag,
    MoveClass,
    ScoreKind,
    TurningLevel,
    WDLStatus,
    parse_analysis_fen,
)
from chessfen.errors import CodedError
from chessfen.pgn import load_games, select_game

_MOVE_CLASS_NAGS: dict[str, int] = {
    "inaccuracy": 6,
    "mistake": 2,
    "blunder": 4,
}
_METADATA_PREFIX = "ChessFEN Analysis:"


class ExportError(CodedError):
    pass


ExportTimeBudget: TypeAlias = int | Literal["unavailable"] | None


@dataclass(frozen=True)
class ExportMetadata:
    schema_version: int
    rules_version: str
    wdl_status: WDLStatus | None
    engine_version: str
    depth: int
    engine_multipv: int
    display_lines: int
    time_budget_ms: ExportTimeBudget
    reached_depth_min: int | None
    reached_depth_max: int | None
    time_capped_count: int | None


@dataclass(frozen=True)
class ExportExplanation:
    summary: str
    best_move_rationale: str
    missed_opportunities: str
    consequences: str
    alternatives: str
    uncertainty: str


@dataclass(frozen=True)
class PlyAnnotation:
    ply: int
    move_class: MoveClass
    score_kind: ScoreKind
    score_value: int
    tags: tuple[AnalysisTag, ...] = ()
    cpl: int | None = None
    loss_pct: float | None = None
    turning_level: TurningLevel | None = None
    mate_loss: bool = False
    explanation: ExportExplanation | None = None


@dataclass(frozen=True)
class CandidateExport:
    rank: int
    score_kind: ScoreKind
    score_value: int
    moves: tuple[str, ...]


def _clamp_comment(value: str) -> str:
    text = " ".join(value.split())
    return text.replace("{", "(").replace("}", ")")


def _metadata_comment(metadata: ExportMetadata) -> str:
    wdl_status = metadata.wdl_status or "not available"
    if metadata.time_budget_ms == "unavailable":
        budget = "not available"
    elif metadata.time_budget_ms is None:
        budget = "Unlimited"
    else:
        budget = f"{metadata.time_budget_ms} ms"
    if metadata.reached_depth_min is None:
        reached = "not available"
    elif (
        metadata.reached_depth_max is None
        or metadata.reached_depth_max == metadata.reached_depth_min
    ):
        reached = str(metadata.reached_depth_min)
    else:
        reached = (
            f"{metadata.reached_depth_min}"
            f"-{metadata.reached_depth_max}"
        )
    time_capped = (
        "not available"
        if metadata.time_capped_count is None
        else str(metadata.time_capped_count)
    )
    return _clamp_comment(
        f"{_METADATA_PREFIX} "
        f"schema {metadata.schema_version}; "
        f"rules {metadata.rules_version}; "
        f"WDL evidence {wdl_status}; "
        f"{metadata.engine_version}; "
        f"depth {metadata.depth}; "
        f"MultiPV {metadata.engine_multipv}; "
        f"Candidate Lines {metadata.display_lines}; "
        f"Time budget {budget}; "
        f"Reached depth {reached}; "
        f"Time-capped positions {time_capped}."
    )


def _evaluation_tag(kind: ScoreKind, value: int) -> str:
    if kind == "mate":
        return f"#-{abs(value)}" if value < 0 else f"#{value}"
    return f"{value / 100:.2f}"


def _annotation_comment(
    annotation: PlyAnnotation,
    include_explanations: bool,
) -> str:
    parts = [
        f"[%eval {_evaluation_tag(annotation.score_kind, annotation.score_value)}]"
    ]
    if annotation.cpl is not None:
        parts.append(f"[%cpl {annotation.cpl}]")
    if annotation.loss_pct is not None:
        parts.append(f"Win-rate loss: {annotation.loss_pct:.1f}%.")
    if annotation.move_class != "normal":
        parts.append(
            f"Move class: {annotation.move_class.capitalize()}."
        )
    if annotation.tags:
        parts.append(
            "Tags: "
            + ", ".join(tag.capitalize() for tag in annotation.tags)
            + "."
        )
    if annotation.turning_level and annotation.turning_level != "non_turning":
        parts.append(
            f"Turning Point: {annotation.turning_level.capitalize()}."
        )
    if annotation.mate_loss:
        parts.append("Mate lost.")
    explanation = annotation.explanation
    if include_explanations and explanation is not None:
        details = (
            f"Explanation: {explanation.summary} | "
            f"Best move rationale: {explanation.best_move_rationale} | "
            f"Missed opportunities: {explanation.missed_opportunities} | "
            f"Consequences: {explanation.consequences}"
        )
        if explanation.alternatives:
            details += f" | Alternatives: {explanation.alternatives}"
        details += f" | Uncertainty: {explanation.uncertainty}"
        parts.append(_clamp_comment(details))
    return " ".join(parts)


def annotated_game_pgn(
    pgn_text: str,
    game_index: int,
    annotations: list[PlyAnnotation],
    *,
    include_explanations: bool,
    metadata: ExportMetadata,
) -> str:
    games = load_games(pgn_text)
    game = select_game(games, game_index)
    metadata_comment = _metadata_comment(metadata)
    if _METADATA_PREFIX not in (game.comment or ""):
        game.comment = " ".join(
            part for part in [game.comment, metadata_comment] if part
        )
    nodes: dict[int, chess.pgn.ChildNode] = {}
    node: chess.pgn.GameNode = game
    for ply, _move in enumerate(game.mainline_moves(), start=1):
        next_node = node.next()
        if next_node is None:
            raise ExportError("invalid_export")
        node = next_node
        nodes[ply] = node

    seen: set[int] = set()
    for annotation in annotations:
        if annotation.ply in seen or annotation.ply not in nodes:
            raise ExportError("invalid_export")
        seen.add(annotation.ply)
        target = nodes[annotation.ply]
        generated = _annotation_comment(annotation, include_explanations)
        target.comment = " ".join(
            part for part in [target.comment, generated] if part
        )
        nag = _MOVE_CLASS_NAGS.get(annotation.move_class)
        if nag is not None:
            target.nags.add(nag)
    return str(game) + "\n"


def _candidate_comment(candidate: CandidateExport) -> str:
    evaluation = _evaluation_tag(candidate.score_kind, candidate.score_value)
    return f"#{candidate.rank} {evaluation}"


def position_pgn(
    fen: str,
    candidates: list[CandidateExport],
    comment: str | None,
    *,
    include_explanations: bool,
    metadata: ExportMetadata,
    assessment: PlyAnnotation | None = None,
) -> str:
    board = parse_analysis_fen(fen)
    game = chess.pgn.Game()
    game.setup(board.fen())
    game.headers["SetUp"] = "1"
    game.headers["FEN"] = board.fen()
    game.headers.update(
        {
            "Event": "ChessFEN Position Analysis",
            "Site": "ChessFEN",
            "Date": "????.??.??",
            "Round": "-",
            "White": "?",
            "Black": "?",
            "Result": "*",
        }
    )
    comments = [_metadata_comment(metadata)]
    if assessment is not None:
        comments.append(
            _annotation_comment(assessment, include_explanations=False)
        )
    if include_explanations and comment:
        comments.append(_clamp_comment(comment))
    game.comment = " ".join(comments)

    for candidate in candidates:
        line_board = board.copy(stack=False)
        moves: list[chess.Move] = []
        for uci in candidate.moves:
            try:
                move = chess.Move.from_uci(uci)
            except ValueError as exc:
                raise ExportError("invalid_export") from exc
            if move not in line_board.legal_moves:
                raise ExportError("invalid_export")
            moves.append(move)
            line_board.push(move)
        if not moves:
            raise ExportError("invalid_export")
        # PGN has no variation slot before the first move. The first Candidate
        # Line is therefore the mainline and the rest are root variations; all
        # still begin from the supplied FEN without a fabricated predecessor.
        node: chess.pgn.GameNode = game
        for move_index, move in enumerate(moves):
            child = node.add_variation(move)
            if move_index == 0:
                child.comment = _candidate_comment(candidate)
            node = child
    return str(game) + "\n"
