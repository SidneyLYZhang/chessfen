from __future__ import annotations

import math
import re
from dataclasses import dataclass
from typing import Literal, TypeAlias

import chess

from chessfen.errors import CodedError
from chessfen.render import RenderOptions, data_uri, render_fen

BOARD_SIZE = 560
ANALYSIS_SCHEMA_VERSION = 2
ANALYSIS_RULES_VERSION = "wdl-2026-11-27"
ANALYSIS_DEPTH = 16
ANALYSIS_MULTIPV = 3

ScoreKind: TypeAlias = Literal["cp", "mate"]
MoveClass: TypeAlias = Literal["normal", "inaccuracy", "mistake", "blunder"]
WDLStatus: TypeAlias = Literal["native", "estimated"]
TurningLevel: TypeAlias = Literal[
    "non_turning",
    "light",
    "significant",
    "decisive",
    "degraded",
]
AnalysisTag: TypeAlias = Literal["best", "great", "miss"]
KeyReason: TypeAlias = Literal["move_quality", "turning_point"]

_MATE_SCORE = 100_000

_PIECE_ROLES = {
    chess.PAWN: "pawn",
    chess.KNIGHT: "knight",
    chess.BISHOP: "bishop",
    chess.ROOK: "rook",
    chess.QUEEN: "queen",
    chess.KING: "king",
}
_MATERIAL_POINTS = {
    chess.PAWN: 1,
    chess.KNIGHT: 3,
    chess.BISHOP: 3,
    chess.ROOK: 5,
    chess.QUEEN: 9,
}
_UCI_RE = re.compile(r"^[a-h][1-8][a-h][1-8][qrbn]?$", re.IGNORECASE)


class AnalysisInputError(CodedError):
    """A Position or engine result cannot be used for Position Analysis."""


@dataclass(frozen=True)
class TerminalResult:
    kind: str
    winner: str | None = None


@dataclass(frozen=True)
class MaterialSummary:
    white_points: int
    black_points: int
    white_pieces: int
    black_pieces: int


@dataclass(frozen=True)
class MaterialChange:
    white_points: int
    black_points: int
    white_pieces: int
    black_pieces: int


@dataclass(frozen=True)
class AttackedPiece:
    square: str
    piece: str
    color: str
    attackers: int


@dataclass(frozen=True)
class PositionFacts:
    fen: str
    side_to_move: str
    legal_move_count: int
    check: bool
    castling_rights: str
    material: MaterialSummary
    attacked: tuple[AttackedPiece, ...]


@dataclass(frozen=True)
class ActualMoveFacts:
    uci: str
    san: str
    before_fen: str
    after_fen: str
    piece: str
    captured_piece: str | None
    captured_color: str | None
    promotion: str | None
    is_capture: bool
    is_check: bool
    is_checkmate: bool
    is_castling: bool
    before: PositionFacts
    after: PositionFacts
    material_change: MaterialChange
    terminal: TerminalResult | None


@dataclass(frozen=True)
class PositionAnalysis:
    fen: str
    side_to_move: str
    board_uri: str
    terminal: TerminalResult | None
    actual_move: ActualMoveFacts | None


@dataclass(frozen=True)
class WDL:
    win: float
    draw: float
    loss: float

    def __post_init__(self) -> None:
        values = (self.win, self.draw, self.loss)
        if (
            any(
                not math.isfinite(value) or value < 0 or value > 1
                for value in values
            )
            or not math.isclose(sum(values), 1.0, abs_tol=1e-6)
        ):
            raise ValueError("invalid_wdl")

    @classmethod
    def from_per_mille(cls, win: int, draw: int, loss: int) -> WDL:
        if min(win, draw, loss) < 0 or win + draw + loss != 1000:
            raise ValueError("invalid_wdl")
        return cls(win / 1000, draw / 1000, loss / 1000)

    def reversed(self) -> WDL:
        return WDL(self.loss, self.draw, self.win)

    def as_tuple(self) -> tuple[float, float, float]:
        return (self.win, self.draw, self.loss)


@dataclass(frozen=True)
class CandidateInput:
    multipv: int
    depth: int
    score_kind: ScoreKind
    score_value: int
    pv: tuple[str, ...]
    wdl: WDL | None = None


@dataclass(frozen=True)
class Evaluation:
    kind: ScoreKind
    value: int
    text: str


@dataclass(frozen=True)
class LineMove:
    uci: str
    san: str
    fen: str


@dataclass(frozen=True)
class TacticalEvent:
    ply: int
    san: str
    event: str


@dataclass(frozen=True)
class CandidateLine:
    rank: int
    depth: int
    evaluation: Evaluation
    moves: tuple[LineMove, ...]
    tactical_events: tuple[TacticalEvent, ...] = ()
    wdl: WDL | None = None


@dataclass(frozen=True)
class MoveAssessment:
    cpl: int | None
    mate_loss: bool
    best_move: LineMove
    actual_move: LineMove
    best_evaluation: Evaluation
    actual_evaluation: Evaluation | None
    is_forced: bool
    terminal: TerminalResult | None


@dataclass(frozen=True)
class AnalysisMetadata:
    schema_version: int
    rules_version: str
    depth: int
    multipv: int
    wdl_status: WDLStatus
    time_budget_ms: int | None
    reached_depth: int | None
    time_capped: bool


@dataclass(frozen=True)
class MoveAssessmentV2:
    move_class: MoveClass
    tags: tuple[AnalysisTag, ...]
    loss_pct: float
    win_before_S: float
    win_after_S: float
    wdl_before_S: tuple[float, float, float] | None
    wdl_after_S: tuple[float, float, float] | None
    turning_score: float | None
    turning_level: TurningLevel
    possible_decisive_turn: bool
    delta_cp: int | None
    eval_before_cp_S: int | None
    eval_after_cp_S: int | None
    mate_before_S: int | None
    mate_after_S: int | None
    second_best_loss_pct: float | None
    is_key: bool
    key_reasons: tuple[KeyReason, ...]
    cpl: int | None
    mate_loss: bool
    only_legal_move: bool
    best_move: LineMove
    actual_move: LineMove
    best_evaluation: Evaluation
    actual_evaluation: Evaluation | None
    terminal: TerminalResult | None
    metadata: AnalysisMetadata


def parse_analysis_fen(value: str) -> chess.Board:
    text = value.strip()
    fields = text.split()
    if len(fields) == 1:
        raise AnalysisInputError("placement_only")
    if len(fields) != 6:
        raise AnalysisInputError("invalid_fen")
    try:
        board = chess.Board(text)
    except ValueError as exc:
        raise AnalysisInputError("invalid_fen") from exc
    if not board.is_valid():
        raise AnalysisInputError("illegal_position")
    return board


def _side_name(board: chess.Board) -> str:
    return "white" if board.turn == chess.WHITE else "black"


def _material_summary(board: chess.Board) -> MaterialSummary:
    points = {chess.WHITE: 0, chess.BLACK: 0}
    pieces = {chess.WHITE: 0, chess.BLACK: 0}
    for piece in board.piece_map().values():
        if piece.piece_type == chess.KING:
            continue
        points[piece.color] += _MATERIAL_POINTS[piece.piece_type]
        pieces[piece.color] += 1
    return MaterialSummary(
        white_points=points[chess.WHITE],
        black_points=points[chess.BLACK],
        white_pieces=pieces[chess.WHITE],
        black_pieces=pieces[chess.BLACK],
    )


def _attacked_pieces(board: chess.Board) -> tuple[AttackedPiece, ...]:
    pieces: list[AttackedPiece] = []
    for square, piece in board.piece_map().items():
        if piece.piece_type == chess.KING:
            continue
        attackers = board.attackers(not piece.color, square)
        if not attackers:
            continue
        pieces.append(
            AttackedPiece(
                square=chess.square_name(square),
                piece=_PIECE_ROLES[piece.piece_type],
                color="white" if piece.color == chess.WHITE else "black",
                attackers=len(attackers),
            )
        )
    return tuple(
        sorted(pieces, key=lambda item: (item.color, item.piece, item.square))
    )


def _position_facts(board: chess.Board) -> PositionFacts:
    return PositionFacts(
        fen=board.fen(),
        side_to_move=_side_name(board),
        legal_move_count=board.legal_moves.count(),
        check=board.is_check(),
        castling_rights=board.castling_xfen(),
        material=_material_summary(board),
        attacked=_attacked_pieces(board),
    )


def _board_uri(board: chess.Board) -> str:
    rendered = render_fen(
        board.fen(),
        RenderOptions(
            size=BOARD_SIZE,
            coordinates=True,
            output_format="svg",
        ),
    )
    return data_uri(rendered.media_type, rendered.image_bytes)


def _san_parts(value: str) -> tuple[str, str]:
    normalized = value.replace("0-0-0", "O-O-O").replace("0-0", "O-O")
    if normalized.endswith(("+", "#")):
        return normalized[:-1], normalized[-1]
    return normalized, ""


def _validate_san_text(value: str, canonical: str) -> None:
    entered_core, entered_suffix = _san_parts(value)
    canonical_core, canonical_suffix = _san_parts(canonical)
    valid_suffix = (
        entered_suffix == ""
        or entered_suffix == canonical_suffix
        or (entered_suffix == "+" and canonical_suffix == "#")
    )
    if entered_core != canonical_core or not valid_suffix:
        raise AnalysisInputError("invalid_move")


def parse_actual_move(board: chess.Board, value: str) -> chess.Move:
    text = value.strip()
    if not text:
        raise AnalysisInputError("invalid_move")
    if _UCI_RE.fullmatch(text):
        try:
            move = chess.Move.from_uci(text.lower())
        except ValueError as exc:
            raise AnalysisInputError("invalid_move") from exc
        if move not in board.legal_moves:
            raise AnalysisInputError("invalid_move")
        return move
    try:
        move = board.parse_san(text)
    except ValueError as exc:
        raise AnalysisInputError("invalid_move") from exc
    if move is None or move == chess.Move.null() or move not in board.legal_moves:
        raise AnalysisInputError("invalid_move")
    _validate_san_text(text, board.san(move))
    return move


def assess_actual_move(board: chess.Board, value: str) -> ActualMoveFacts:
    before = _position_facts(board)
    move = parse_actual_move(board, value)
    san = board.san(move)
    moved_piece = board.piece_at(move.from_square)
    if moved_piece is None:
        raise AnalysisInputError("invalid_move")

    captured_piece = board.piece_at(move.to_square)
    if captured_piece is None and board.is_en_passant(move):
        captured_square = move.to_square + (
            -8 if board.turn == chess.WHITE else 8
        )
        captured_piece = board.piece_at(captured_square)

    after_board = board.copy(stack=False)
    after_board.push(move)
    after = _position_facts(after_board)
    return ActualMoveFacts(
        uci=move.uci(),
        san=san,
        before_fen=before.fen,
        after_fen=after_board.fen(),
        piece=_PIECE_ROLES[moved_piece.piece_type],
        captured_piece=(
            _PIECE_ROLES[captured_piece.piece_type]
            if captured_piece is not None
            else None
        ),
        captured_color=(
            ("white" if captured_piece.color == chess.WHITE else "black")
            if captured_piece is not None
            else None
        ),
        promotion=(
            _PIECE_ROLES[move.promotion]
            if move.promotion is not None
            else None
        ),
        is_capture=board.is_capture(move),
        is_check=after_board.is_check(),
        is_checkmate=after_board.is_checkmate(),
        is_castling=board.is_castling(move),
        before=before,
        after=after,
        material_change=MaterialChange(
            white_points=after.material.white_points
            - before.material.white_points,
            black_points=after.material.black_points
            - before.material.black_points,
            white_pieces=after.material.white_pieces
            - before.material.white_pieces,
            black_pieces=after.material.black_pieces
            - before.material.black_pieces,
        ),
        terminal=terminal_result(after_board),
    )


def terminal_result(board: chess.Board) -> TerminalResult | None:
    if board.is_checkmate():
        return TerminalResult(
            kind="checkmate", winner="white" if board.turn == chess.BLACK else "black"
        )
    if board.is_stalemate():
        return TerminalResult(kind="stalemate")
    if board.is_insufficient_material():
        return TerminalResult(kind="insufficient_material")
    if board.is_seventyfive_moves():
        return TerminalResult(kind="seventyfive_moves")
    return None


def _white_perspective(
    white_to_move: bool, score_kind: ScoreKind, score_value: int
) -> Evaluation:
    value = score_value if white_to_move else -score_value
    if score_kind == "cp":
        if value == 0:
            text = "0.00"
        else:
            text = f"{value / 100:+.2f}"
        return Evaluation(kind="cp", value=value, text=text)
    if value == 0:
        text = "M0"
    elif value > 0:
        text = f"+M{value}"
    else:
        text = f"-M{abs(value)}"
    return Evaluation(kind="mate", value=value, text=text)


def candidate_lines(
    fen: str, candidates: list[CandidateInput]
) -> tuple[CandidateLine, ...]:
    root = parse_analysis_fen(fen)
    if len({item.multipv for item in candidates}) != len(candidates):
        raise AnalysisInputError("invalid_candidate_line")
    lines: list[CandidateLine] = []
    for candidate in sorted(candidates, key=lambda item: item.multipv):
        board = root.copy(stack=False)
        moves: list[LineMove] = []
        events: list[TacticalEvent] = []
        try:
            for ply, uci in enumerate(candidate.pv, start=1):
                move = chess.Move.from_uci(uci)
                if move not in board.legal_moves:
                    raise ValueError(uci)
                move_events: list[str] = []
                if board.is_capture(move):
                    move_events.append("capture")
                if board.is_en_passant(move):
                    move_events.append("en_passant")
                if move.promotion is not None:
                    move_events.append("promotion")
                if board.is_castling(move):
                    move_events.append("castling")
                san = board.san(move)
                board.push(move)
                moves.append(LineMove(uci=uci, san=san, fen=board.fen()))
                if board.is_checkmate():
                    move_events.append("checkmate")
                elif board.is_check():
                    move_events.append("check")
                events.extend(
                    TacticalEvent(ply=ply, san=san, event=event)
                    for event in move_events
                )
        except ValueError as exc:
            raise AnalysisInputError("invalid_candidate_line") from exc
        if not moves:
            raise AnalysisInputError("invalid_candidate_line")
        lines.append(
            CandidateLine(
                rank=candidate.multipv,
                depth=candidate.depth,
                evaluation=_white_perspective(
                    root.turn == chess.WHITE,
                    candidate.score_kind,
                    candidate.score_value,
                ),
                moves=tuple(moves),
                tactical_events=tuple(events),
                wdl=candidate.wdl,
            )
        )
    return tuple(lines)


def _mover_score(evaluation: Evaluation, mover_is_white: bool) -> int:
    value = evaluation.value if mover_is_white else -evaluation.value
    if evaluation.kind == "mate":
        if value > 0:
            return _MATE_SCORE
        if value < 0:
            return -_MATE_SCORE
    return value


def _loss_for_move(
    best: Evaluation, actual: Evaluation, mover_is_white: bool
) -> tuple[int | None, bool]:
    best_score = _mover_score(best, mover_is_white)
    actual_score = _mover_score(actual, mover_is_white)
    if best_score >= _MATE_SCORE:
        if actual_score >= _MATE_SCORE:
            return 0, False
        return None, True
    if actual_score >= _MATE_SCORE:
        return 0, False
    if actual_score <= -_MATE_SCORE:
        return (None, True) if best_score > -_MATE_SCORE else (0, False)
    if best_score <= -_MATE_SCORE:
        return 0, False
    return max(0, best_score - actual_score), False


def evaluation_gap(
    best: Evaluation, alternative: Evaluation, mover_is_white: bool
) -> int:
    return max(
        0,
        _mover_score(best, mover_is_white)
        - _mover_score(alternative, mover_is_white),
    )


def evaluation_transition(
    before: Evaluation, after: Evaluation
) -> tuple[int, bool]:
    mate_changed = (before.kind == "mate") != (after.kind == "mate")
    if before.kind == "mate" or after.kind == "mate":
        if before.kind == after.kind == "mate" and before.value != after.value:
            mate_changed = True
        return 0, mate_changed
    return abs(after.value - before.value), False


def _assess_position_base(
    fen: str,
    actual_value: str,
    before_candidates: list[CandidateInput],
    after_candidates: list[CandidateInput],
) -> tuple[tuple[CandidateLine, ...], MoveAssessment]:
    before_lines = candidate_lines(fen, before_candidates)
    if not before_lines:
        raise AnalysisInputError("invalid_candidate_line")
    root = parse_analysis_fen(fen)
    actual_uci = parse_actual_move(root, actual_value)
    actual_san = root.san(actual_uci)
    actual_board = root.copy(stack=False)
    actual_board.push(actual_uci)
    actual_move = LineMove(
        uci=actual_uci.uci(),
        san=actual_san,
        fen=actual_board.fen(),
    )
    is_forced = root.legal_moves.count() == 1
    best_evaluation = before_lines[0].evaluation
    terminal = terminal_result(actual_board)

    if terminal is not None and terminal.kind == "checkmate":
        assessment = MoveAssessment(
            cpl=0,
            mate_loss=False,
            best_move=before_lines[0].moves[0],
            actual_move=actual_move,
            best_evaluation=best_evaluation,
            actual_evaluation=None,
            is_forced=is_forced,
            terminal=terminal,
        )
        return before_lines, assessment

    if terminal is not None:
        actual_evaluation = Evaluation(kind="cp", value=0, text="0.00")
    else:
        if not after_candidates:
            raise AnalysisInputError("invalid_candidate_line")
        after_lines = candidate_lines(actual_board.fen(), after_candidates)
        if not after_lines:
            raise AnalysisInputError("invalid_candidate_line")
        actual_evaluation = after_lines[0].evaluation

    cpl, mate_loss = _loss_for_move(
        best_evaluation,
        actual_evaluation,
        root.turn == chess.WHITE,
    )
    assessment = MoveAssessment(
        cpl=cpl,
        mate_loss=mate_loss,
        best_move=before_lines[0].moves[0],
        actual_move=actual_move,
        best_evaluation=best_evaluation,
        actual_evaluation=actual_evaluation,
        is_forced=is_forced,
        terminal=terminal,
    )
    return before_lines, assessment


def _estimated_win_probability(
    evaluation: Evaluation, mover_is_white: bool
) -> float:
    score = _mover_score(evaluation, mover_is_white)
    if evaluation.kind == "mate":
        if score > 0:
            return 1.0
        if score < 0:
            return 0.0
        return 0.0
    scaled = 0.00368208 * score
    if scaled >= 0:
        return 1.0 / (1.0 + math.exp(-scaled))
    exponential = math.exp(scaled)
    return exponential / (1.0 + exponential)


def line_wdl_status(lines: tuple[CandidateLine, ...]) -> WDLStatus:
    native = [line.wdl is not None for line in lines]
    if any(native) and not all(native):
        raise AnalysisInputError("wdl_source_mismatch")
    return "native" if native and all(native) else "estimated"


def line_win_probability(line: CandidateLine, mover_is_white: bool) -> float:
    if line.wdl is not None:
        return line.wdl.win
    return _estimated_win_probability(line.evaluation, mover_is_white)


def _move_class(loss_pct: float) -> MoveClass:
    if loss_pct < 5.0:
        return "normal"
    if loss_pct < 10.0:
        return "inaccuracy"
    if loss_pct < 15.0:
        return "mistake"
    return "blunder"


def _snap_loss(value: float) -> float:
    return round(value, 6)


def _mover_cp(evaluation: Evaluation | None, mover_is_white: bool) -> int | None:
    if evaluation is None or evaluation.kind != "cp":
        return None
    return evaluation.value if mover_is_white else -evaluation.value


def _mover_mate(
    evaluation: Evaluation | None, mover_is_white: bool
) -> int | None:
    if evaluation is None or evaluation.kind != "mate":
        return None
    return evaluation.value if mover_is_white else -evaluation.value


def _mate_state_changed(
    before: Evaluation,
    after: Evaluation | None,
    terminal: TerminalResult | None,
) -> bool:
    before_mate = before.kind == "mate"
    after_mate = after is not None and after.kind == "mate"
    if terminal is not None and terminal.kind == "checkmate":
        after_mate = True
    if before_mate != after_mate:
        return True
    return bool(
        before_mate
        and after_mate
        and after is not None
        and before.value * after.value < 0
    )


def _native_turning_point(
    before: Evaluation,
    after: Evaluation | None,
    wdl_before: WDL,
    wdl_after: WDL,
    terminal: TerminalResult | None,
) -> tuple[float, TurningLevel, bool]:
    score = round(
        abs(wdl_after.win - wdl_before.win)
        + abs(wdl_after.draw - wdl_before.draw)
        + abs(wdl_after.loss - wdl_before.loss),
        3,
    )
    if _mate_state_changed(before, after, terminal):
        return score, "decisive", True
    delta_cp = (
        abs(after.value - before.value)
        if after is not None
        and before.kind == after.kind == "cp"
        else None
    )
    if delta_cp is None:
        return score, "non_turning", False
    if score >= 0.40 and delta_cp >= 100:
        return score, "decisive", True
    if score >= 0.25 and delta_cp >= 50:
        return score, "significant", False
    if score >= 0.15 and delta_cp >= 30:
        return score, "light", False
    return score, "non_turning", False


def assess_position_v2(
    fen: str,
    actual_value: str,
    before_candidates: list[CandidateInput],
    after_candidates: list[CandidateInput],
    *,
    previous_opponent_quality: MoveClass | None = None,
    time_budget_ms: int | None = None,
) -> tuple[tuple[CandidateLine, ...], MoveAssessmentV2]:
    before_lines, base = _assess_position_base(
        fen, actual_value, before_candidates, after_candidates
    )
    root = parse_analysis_fen(fen)
    mover_is_white = root.turn == chess.WHITE
    after_lines = (
        candidate_lines(base.actual_move.fen, after_candidates)
        if base.terminal is None
        else ()
    )
    source = line_wdl_status(before_lines)
    if after_lines and line_wdl_status(after_lines) != source:
        raise AnalysisInputError("wdl_source_mismatch")

    best_line = before_lines[0]
    best_win = line_win_probability(best_line, mover_is_white)
    if after_lines:
        if (
            source == "native"
            and after_lines[0].wdl is not None
        ):
            actual_win = after_lines[0].wdl.loss
        else:
            after_win = line_win_probability(
                after_lines[0], not mover_is_white
            )
            actual_win = 1.0 - after_win
    elif base.terminal is not None and base.terminal.kind == "checkmate":
        mover_won = (
            (base.terminal.winner == "white") == mover_is_white
        )
        actual_win = 1.0 if mover_won else 0.0
    elif base.terminal is not None:
        actual_win = 0.0
    else:
        raise AnalysisInputError("invalid_candidate_line")

    loss_raw = max(0.0, (best_win - actual_win) * 100.0)
    loss_pct = round(loss_raw, 1)
    if base.is_forced:
        loss_raw = 0.0
        loss_pct = 0.0
    loss_for_class = _snap_loss(loss_raw)
    move_class = _move_class(loss_for_class)
    is_best = base.actual_move.uci == base.best_move.uci
    tags: list[AnalysisTag] = []
    if is_best:
        tags.append("best")

    second_best_loss: float | None = None
    if len(before_lines) > 1:
        second_win = line_win_probability(
            before_lines[1], mover_is_white
        )
        second_best_loss_raw = max(
            0.0, (best_win - second_win) * 100.0
        )
        second_best_loss = round(second_best_loss_raw, 1)
        if (
            is_best
            and _snap_loss(second_best_loss_raw) >= 10.0
        ):
            tags.append("great")

    if (
        previous_opponent_quality in {"mistake", "blunder"}
        and loss_for_class >= 10.0
    ):
        tags.append("miss")

    if source == "native":
        if after_lines:
            wdl_after = after_lines[0].wdl
            if wdl_after is None:
                raise AnalysisInputError("wdl_source_mismatch")
            mover_wdl_after = wdl_after.reversed()
        elif base.terminal is not None and base.terminal.kind == "checkmate":
            mover_wdl_after = (
                WDL(1.0, 0.0, 0.0)
                if (base.terminal.winner == "white") == mover_is_white
                else WDL(0.0, 0.0, 1.0)
            )
        elif base.terminal is not None:
            mover_wdl_after = WDL(0.0, 1.0, 0.0)
        else:
            raise AnalysisInputError("invalid_candidate_line")
        wdl_before = best_line.wdl
        if wdl_before is None:
            raise AnalysisInputError("wdl_source_mismatch")
        turning_score, turning_level, possible = _native_turning_point(
            base.best_evaluation,
            base.actual_evaluation,
            wdl_before,
            mover_wdl_after,
            base.terminal,
        )
        wdl_before_out = wdl_before.as_tuple()
        wdl_after_out = mover_wdl_after.as_tuple()
    else:
        turning_score = None
        possible = (
            _mate_state_changed(
                base.best_evaluation,
                base.actual_evaluation,
                base.terminal,
            )
            or loss_for_class >= 15.0
        )
        turning_level = "degraded"
        wdl_before_out = None
        wdl_after_out = None

    best_cp = _mover_cp(base.best_evaluation, mover_is_white)
    after_cp = _mover_cp(base.actual_evaluation, mover_is_white)
    delta_cp = (
        abs(after_cp - best_cp)
        if best_cp is not None and after_cp is not None
        else None
    )
    key_reasons: list[KeyReason] = []
    if move_class in {"mistake", "blunder"}:
        key_reasons.append("move_quality")
    if turning_level in {"light", "significant", "decisive"} or possible:
        key_reasons.append("turning_point")
    max_reached_depth = max(
        (line.depth for line in before_lines), default=None
    )
    reached_depth = (
        min(max_reached_depth, ANALYSIS_DEPTH)
        if max_reached_depth is not None
        else None
    )
    time_capped = (
        time_budget_ms is not None
        and (
            reached_depth is None
            or reached_depth < ANALYSIS_DEPTH
        )
    )

    assessment = MoveAssessmentV2(
        move_class=move_class,
        tags=tuple(tags),
        loss_pct=loss_pct,
        win_before_S=round(best_win, 6),
        win_after_S=round(actual_win, 6),
        wdl_before_S=wdl_before_out,
        wdl_after_S=wdl_after_out,
        turning_score=(
            round(turning_score, 3)
            if turning_score is not None
            else None
        ),
        turning_level=turning_level,
        possible_decisive_turn=possible,
        delta_cp=delta_cp,
        eval_before_cp_S=best_cp,
        eval_after_cp_S=after_cp,
        mate_before_S=_mover_mate(
            base.best_evaluation, mover_is_white
        ),
        mate_after_S=_mover_mate(
            base.actual_evaluation, mover_is_white
        ),
        second_best_loss_pct=second_best_loss,
        is_key=bool(key_reasons),
        key_reasons=tuple(key_reasons),
        cpl=base.cpl,
        mate_loss=base.mate_loss,
        only_legal_move=base.is_forced,
        best_move=base.best_move,
        actual_move=base.actual_move,
        best_evaluation=base.best_evaluation,
        actual_evaluation=base.actual_evaluation,
        terminal=base.terminal,
        metadata=AnalysisMetadata(
            schema_version=ANALYSIS_SCHEMA_VERSION,
            rules_version=ANALYSIS_RULES_VERSION,
            depth=ANALYSIS_DEPTH,
            multipv=max(ANALYSIS_MULTIPV, len(before_lines)),
            wdl_status=source,
            time_budget_ms=time_budget_ms,
            reached_depth=reached_depth,
            time_capped=time_capped,
        ),
    )
    return before_lines, assessment


def analyze_position(
    value: str, actual_move: str | None = None
) -> PositionAnalysis:
    board = parse_analysis_fen(value)
    actual_facts = (
        assess_actual_move(board, actual_move)
        if actual_move is not None and actual_move.strip()
        else None
    )
    return PositionAnalysis(
        fen=board.fen(),
        side_to_move=_side_name(board),
        board_uri=_board_uri(board),
        terminal=terminal_result(board),
        actual_move=actual_facts,
    )
