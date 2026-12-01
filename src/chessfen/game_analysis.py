from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, dataclass, field

import chess

from chessfen.analysis import (
    ANALYSIS_DEPTH,
    ANALYSIS_MULTIPV,
    ANALYSIS_RULES_VERSION,
    ANALYSIS_SCHEMA_VERSION,
    AnalysisInputError,
    CandidateInput,
    Evaluation,
    KeyReason,
    MoveAssessmentV2,
    WDLStatus,
    assess_actual_move,
    assess_position_v2,
    candidate_lines,
    line_wdl_status,
    parse_analysis_fen,
    terminal_result,
)

MAX_GAME_PLIES = 400


@dataclass(frozen=True)
class PositionIndicators:
    doubled_pawns: int
    isolated_pawns: int
    passed_pawns: int
    open_files: int
    king_zone_attackers: int


@dataclass(frozen=True)
class PawnStructureChange:
    doubled_pawns: int
    isolated_pawns: int
    passed_pawns: int
    open_files: int


@dataclass(frozen=True)
class PlyIndicators:
    doubled_pawns: int
    isolated_pawns: int
    passed_pawns: int
    open_files: int
    king_zone_attackers: int
    pawn_structure_change: PawnStructureChange


@dataclass(frozen=True)
class GamePly:
    ply: int
    number: int
    side: str
    uci: str
    san: str
    before_fen: str
    after_fen: str
    assessment: MoveAssessmentV2
    is_key: bool
    key_reasons: tuple[KeyReason, ...]
    evaluation_before: Evaluation
    evaluation_after: Evaluation
    exact_facts: Mapping[str, object]
    indicators: PlyIndicators


@dataclass(frozen=True)
class GameAnalysis:
    schema_version: int
    rules_version: str
    wdl_status: WDLStatus
    depth: int
    engine_multipv: int
    time_budget_ms: int | None
    start_fen: str
    evaluations: tuple[Evaluation, ...]
    plies: tuple[GamePly, ...]
    key_plies: tuple[int, ...]
    summary: dict[str, int] = field(default_factory=dict)


def _pawns(board: chess.Board, color: chess.Color) -> dict[int, list[int]]:
    files: dict[int, list[int]] = {}
    for square in board.pieces(chess.PAWN, color):
        files.setdefault(chess.square_file(square), []).append(
            chess.square_rank(square)
        )
    return files


def position_indicators(board: chess.Board) -> PositionIndicators:
    white = _pawns(board, chess.WHITE)
    black = _pawns(board, chess.BLACK)

    def doubled(pawns: dict[int, list[int]]) -> int:
        return sum(max(0, len(ranks) - 1) for ranks in pawns.values())

    def isolated(pawns: dict[int, list[int]]) -> int:
        return sum(
            1
            for file, ranks in pawns.items()
            if (file - 1 not in pawns) and (file + 1 not in pawns)
            for _ in ranks
        )

    def passed(pawns: dict[int, list[int]], enemies: dict[int, list[int]], color: chess.Color) -> int:
        total = 0
        for file, ranks in pawns.items():
            enemy_files = (file - 1, file, file + 1)
            for rank in ranks:
                blockers = [
                    enemy_rank
                    for enemy_file in enemy_files
                    for enemy_rank in enemies.get(enemy_file, [])
                    if (enemy_rank > rank if color == chess.WHITE else enemy_rank < rank)
                ]
                if not blockers:
                    total += 1
        return total

    white_files = {chess.square_file(square) for square in board.pieces(chess.PAWN, chess.WHITE)}
    black_files = {chess.square_file(square) for square in board.pieces(chess.PAWN, chess.BLACK)}
    open_files = sum(1 for file in range(8) if file not in white_files and file not in black_files)

    king_zone = 0
    for color in (chess.WHITE, chess.BLACK):
        king = board.king(color)
        if king is None:
            continue
        files = range(max(0, chess.square_file(king) - 1), min(8, chess.square_file(king) + 2))
        ranks = range(max(0, chess.square_rank(king) - 1), min(8, chess.square_rank(king) + 2))
        attacked = {
            square
            for square in (
                chess.square(file, rank) for file in files for rank in ranks
            )
            if board.attackers(not color, square)
        }
        king_zone += len(attacked)

    return PositionIndicators(
        doubled_pawns=doubled(white) + doubled(black),
        isolated_pawns=isolated(white) + isolated(black),
        passed_pawns=passed(white, black, chess.WHITE)
        + passed(black, white, chess.BLACK),
        open_files=open_files,
        king_zone_attackers=king_zone,
    )


def _summary_counts() -> dict[str, int]:
    return {
        "normal": 0,
        "inaccuracy": 0,
        "mistake": 0,
        "blunder": 0,
        "best": 0,
        "great": 0,
        "miss": 0,
        "key": 0,
    }


def analyze_game(
    start_fen: str,
    ucis: list[str],
    positions: list[list[CandidateInput]],
    *,
    time_budget_ms: int | None = None,
) -> GameAnalysis:
    if len(ucis) > MAX_GAME_PLIES:
        raise ValueError("analysis_too_long")
    if len(positions) != len(ucis) + 1:
        raise ValueError("invalid_game_results")
    root = parse_analysis_fen(start_fen)
    evaluations: list[Evaluation] = []
    plies: list[GamePly] = []
    board = root.copy(stack=False)
    summary = _summary_counts()
    wdl_statuses: set[WDLStatus] = set()
    max_multipv = ANALYSIS_MULTIPV

    for index, uci in enumerate(ucis):
        previous_quality = (
            plies[-1].assessment.move_class if plies else None
        )
        before_lines, assessment = assess_position_v2(
            board.fen(),
            uci,
            positions[index],
            positions[index + 1],
            previous_opponent_quality=previous_quality,
            time_budget_ms=time_budget_ms,
        )
        wdl_statuses.add(assessment.metadata.wdl_status)
        max_multipv = max(
            max_multipv, assessment.metadata.multipv
        )
        evaluations.append(before_lines[0].evaluation)
        exact = assess_actual_move(board, uci)
        before_indicators = position_indicators(board)
        after_indicators = position_indicators(
            parse_analysis_fen(exact.after_fen)
        )
        facts = {
            "before_fen": exact.before_fen,
            "after_fen": exact.after_fen,
            "piece": exact.piece,
            "captured_piece": exact.captured_piece,
            "captured_color": exact.captured_color,
            "promotion": exact.promotion,
            "is_capture": exact.is_capture,
            "is_check": exact.is_check,
            "is_checkmate": exact.is_checkmate,
            "is_castling": exact.is_castling,
            "material_change": asdict(exact.material_change),
            "legal_move_count": exact.before.legal_move_count,
            "castling_rights_before": exact.before.castling_rights,
            "castling_rights": exact.after.castling_rights,
            "attacked_before": [
                asdict(item) for item in exact.before.attacked
            ],
            "attacked_after": [
                asdict(item) for item in exact.after.attacked
            ],
        }
        indicators = PlyIndicators(
            doubled_pawns=after_indicators.doubled_pawns,
            isolated_pawns=after_indicators.isolated_pawns,
            passed_pawns=after_indicators.passed_pawns,
            open_files=after_indicators.open_files,
            king_zone_attackers=after_indicators.king_zone_attackers,
            pawn_structure_change=PawnStructureChange(
                doubled_pawns=after_indicators.doubled_pawns
                - before_indicators.doubled_pawns,
                isolated_pawns=after_indicators.isolated_pawns
                - before_indicators.isolated_pawns,
                passed_pawns=after_indicators.passed_pawns
                - before_indicators.passed_pawns,
                open_files=after_indicators.open_files
                - before_indicators.open_files,
            ),
        )
        plies.append(
            GamePly(
                ply=index + 1,
                number=board.fullmove_number,
                side="white" if board.turn == chess.WHITE else "black",
                uci=uci,
                san=exact.san,
                before_fen=exact.before_fen,
                after_fen=exact.after_fen,
                assessment=assessment,
                is_key=assessment.is_key,
                key_reasons=assessment.key_reasons,
                evaluation_before=assessment.best_evaluation,
                evaluation_after=(
                    assessment.actual_evaluation
                    or assessment.best_evaluation
                ),
                exact_facts=facts,
                indicators=indicators,
            )
        )
        summary[assessment.move_class] += 1
        for tag in assessment.tags:
            summary[tag] += 1
        if assessment.is_key:
            summary["key"] += 1
        board.push(chess.Move.from_uci(uci))

    if len(wdl_statuses) > 1:
        raise AnalysisInputError("wdl_source_mismatch")
    wdl_status: WDLStatus = (
        next(iter(wdl_statuses)) if wdl_statuses else "estimated"
    )

    try:
        final_lines = candidate_lines(
            board.fen(), positions[-1]
        )
        if not final_lines:
            raise ValueError("invalid_game_results")
        final_status = line_wdl_status(final_lines)
        if wdl_statuses and final_status != wdl_status:
            raise AnalysisInputError("wdl_source_mismatch")
        if not wdl_statuses:
            wdl_status = final_status
        evaluations.append(final_lines[0].evaluation)
    except AnalysisInputError:
        raise
    except ValueError:
        if plies and terminal_result(board) is not None:
            evaluations.append(plies[-1].evaluation_after)
        else:
            raise
    key_plies = tuple(ply.ply for ply in plies if ply.is_key)
    return GameAnalysis(
        schema_version=ANALYSIS_SCHEMA_VERSION,
        rules_version=ANALYSIS_RULES_VERSION,
        wdl_status=wdl_status,
        depth=ANALYSIS_DEPTH,
        engine_multipv=max_multipv,
        time_budget_ms=time_budget_ms,
        start_fen=start_fen,
        evaluations=tuple(evaluations),
        plies=tuple(plies),
        key_plies=key_plies,
        summary=summary,
    )
