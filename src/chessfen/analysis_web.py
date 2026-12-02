from __future__ import annotations

from dataclasses import asdict
from urllib.parse import urlsplit

import chess
from fastapi import APIRouter, File, Form, Request, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from pydantic import BaseModel, ConfigDict, Field, model_validator

from chessfen.analysis import (
    ANALYSIS_RULES_VERSION,
    ANALYSIS_SCHEMA_VERSION,
    AnalysisInputError,
    AnalysisTag,
    CandidateInput,
    CandidateLine,
    MoveClass,
    PositionAnalysis,
    ScoreKind,
    TurningLevel,
    WDL,
    WDLStatus,
    analyze_position,
    assess_position_v2,
    candidate_lines,
    line_wdl_status,
    line_win_probability,
    parse_analysis_fen,
    terminal_result,
)
from chessfen.analysis_export import (
    CandidateExport,
    ExportError,
    ExportExplanation,
    ExportMetadata,
    PlyAnnotation,
    annotated_game_pgn,
    position_pgn,
)
from chessfen.game_analysis import (
    MAX_GAME_PLIES,
    GameAnalysis,
    PawnStructureChange,
    PlyIndicators,
    analyze_game,
    position_indicators,
)
from chessfen.limits import PGN_MAX_BYTES
from chessfen.pgn import (
    PgnError,
    count_plies,
    load_games,
    select_game,
    summarize,
)
from chessfen.templating import render_response

router = APIRouter(prefix="/tools")
page_router = APIRouter()


class FenRequest(BaseModel):
    fen: str = Field(max_length=200)


class PositionRequest(FenRequest):
    move: str | None = Field(default=None, max_length=30)


class ScoreRequest(BaseModel):
    kind: ScoreKind
    value: int = Field(ge=-100_000, le=100_000)


class WdlRequest(BaseModel):
    win: float = Field(ge=0, le=1)
    draw: float = Field(ge=0, le=1)
    loss: float = Field(ge=0, le=1)

    @model_validator(mode="after")
    def validate_distribution(self) -> WdlRequest:
        if abs(self.win + self.draw + self.loss - 1.0) > 1e-6:
            raise ValueError("invalid_wdl")
        return self


class LineRequest(BaseModel):
    multipv: int = Field(ge=1, le=5)
    depth: int = Field(ge=0, le=200)
    score: ScoreRequest
    wdl: WdlRequest | list[float] | None = None
    pv: list[str] = Field(min_length=1, max_length=64)


class LinesRequest(FenRequest):
    lines: list[LineRequest] = Field(min_length=1, max_length=5)


class AssessmentRequest(LinesRequest):
    move: str = Field(min_length=1, max_length=30)
    after_lines: list[LineRequest] = Field(default_factory=list, max_length=5)
    time_budget_ms: int | None = Field(default=None, ge=1, le=60_000)


class GameLineRequest(BaseModel):
    lines: list[LineRequest] = Field(default_factory=list, max_length=5)


class GameResultsRequest(BaseModel):
    start_fen: str = Field(max_length=200)
    moves: list[str] = Field(max_length=MAX_GAME_PLIES)
    time_budget_ms: int | None = Field(default=None, ge=1, le=60_000)
    positions: list[GameLineRequest] = Field(
        max_length=MAX_GAME_PLIES + 1
    )


class ExportExplanationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    summary: str = Field(max_length=4000)
    best_move_rationale: str = Field(max_length=4000)
    missed_opportunities: str = Field(max_length=4000)
    consequences: str = Field(max_length=4000)
    alternatives: str = Field(default="", max_length=4000)
    uncertainty: str = Field(max_length=4000)


class ExportProvenanceRequest(BaseModel):
    schema_version: int = Field(ge=1)
    rules_version: str = Field(max_length=100)
    wdl_status: WDLStatus | None = None
    engine_version: str = Field(max_length=100)
    depth: int = Field(ge=0, le=200)
    engine_multipv: int = Field(ge=1, le=5)
    display_lines: int = Field(ge=1, le=5)
    time_budget_ms: int | None = Field(default=None, ge=1, le=60_000)
    reached_depth_min: int | None = Field(default=None, ge=0, le=200)
    reached_depth_max: int | None = Field(default=None, ge=0, le=200)
    time_capped_count: int | None = Field(
        default=None, ge=0, le=MAX_GAME_PLIES
    )


class PlyAnnotationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ply: int = Field(ge=1, le=MAX_GAME_PLIES)
    move_class: MoveClass
    tags: list[AnalysisTag] = Field(default_factory=list, max_length=4)
    score_kind: ScoreKind
    score_value: int = Field(ge=-100_000, le=100_000)
    cpl: int | None = Field(default=None, ge=0)
    loss_pct: float | None = Field(default=None, ge=0, le=100)
    turning_level: TurningLevel | None = None
    mate_loss: bool = False
    explanation: ExportExplanationRequest | None = None


class GamePgnExportRequest(ExportProvenanceRequest):
    model_config = ConfigDict(extra="forbid")

    pgn: str = Field(max_length=PGN_MAX_BYTES)
    game_index: int = Field(ge=0)
    include_explanations: bool = True
    annotations: list[PlyAnnotationRequest] = Field(
        max_length=MAX_GAME_PLIES
    )


class PositionCandidateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rank: int = Field(ge=1, le=5)
    score_kind: ScoreKind
    score_value: int = Field(ge=-100_000, le=100_000)
    moves: list[str] = Field(min_length=1, max_length=64)


class PositionAssessmentRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    move_class: MoveClass
    tags: list[AnalysisTag] = Field(default_factory=list, max_length=4)
    score_kind: ScoreKind
    score_value: int = Field(ge=-100_000, le=100_000)
    cpl: int | None = Field(default=None, ge=0)
    loss_pct: float | None = Field(default=None, ge=0, le=100)
    turning_level: TurningLevel | None = None
    mate_loss: bool = False


class PositionPgnExportRequest(ExportProvenanceRequest):
    model_config = ConfigDict(extra="forbid")

    fen: str = Field(max_length=200)
    include_explanations: bool = True
    comment: str | None = Field(default=None, max_length=20_000)
    assessment: PositionAssessmentRequest | None = None
    candidates: list[PositionCandidateRequest] = Field(
        default_factory=list, max_length=5
    )


def _wdl_from_request(value: WdlRequest | list[float] | None) -> WDL | None:
    if value is None:
        return None
    try:
        if isinstance(value, WdlRequest):
            return WDL(value.win, value.draw, value.loss)
        if len(value) != 3:
            raise ValueError("invalid_wdl")
        return WDL(float(value[0]), float(value[1]), float(value[2]))
    except (TypeError, ValueError) as exc:
        raise AnalysisInputError("invalid_candidate_line") from exc


def _candidate_inputs(lines: list[LineRequest]) -> list[CandidateInput]:
    return [
        CandidateInput(
            multipv=line.multipv,
            depth=line.depth,
            score_kind=line.score.kind,
            score_value=line.score.value,
            pv=tuple(line.pv),
            wdl=_wdl_from_request(line.wdl),
        )
        for line in lines
    ]


def _line_payload(
    line: CandidateLine, mover_is_white: bool
) -> dict[str, object]:
    return {
        "rank": line.rank,
        "depth": line.depth,
        "evaluation": asdict(line.evaluation),
        "wdl": (
            list(line.wdl.as_tuple()) if line.wdl is not None else None
        ),
        "win_probability": round(
            line_win_probability(line, mover_is_white), 6
        ),
        "moves": [asdict(move) for move in line.moves],
        "tactical_events": [
            asdict(event) for event in line.tactical_events
        ],
    }


def _lines_payload(
    lines: tuple[CandidateLine, ...], mover_is_white: bool
) -> list[dict[str, object]]:
    return [_line_payload(line, mover_is_white) for line in lines]

ANALYSIS_CSP = (
    "default-src 'self'; "
    "script-src 'self' 'wasm-unsafe-eval'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self' https:; "
    "worker-src 'self'; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)

SETTINGS_CSP = (
    "default-src 'self'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data:; "
    "connect-src 'self' https:; "
    "base-uri 'none'; "
    "form-action 'self'; "
    "frame-ancestors 'none'"
)


def _analysis_headers(response: HTMLResponse) -> HTMLResponse:
    response.headers["Content-Security-Policy"] = ANALYSIS_CSP
    response.headers["Cache-Control"] = "no-store"
    response.headers["Cross-Origin-Opener-Policy"] = "same-origin"
    response.headers["Cross-Origin-Embedder-Policy"] = "require-corp"
    return response


_JSON_HEADERS = {
    "Cache-Control": "no-store",
    "X-Content-Type-Options": "nosniff",
}


def _json_response(
    payload: dict[str, object], status_code: int = 200
) -> JSONResponse:
    return JSONResponse(
        payload,
        status_code=status_code,
        headers=_JSON_HEADERS,
    )


def analysis_error(code: str, status_code: int = 400) -> JSONResponse:
    return _json_response(
        {"error": {"code": code}}, status_code=status_code
    )


def _is_same_origin(request: Request) -> bool:
    origin = request.headers.get("origin")
    host = request.headers.get("host")
    if not origin or not host:
        return False
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site is not None and fetch_site != "same-origin":
        return False
    parsed = urlsplit(origin)
    return (
        parsed.scheme == request.url.scheme
        and parsed.netloc.lower() == host.lower()
    )


def _analysis_page_response(
    request: Request, template: str, context: dict[str, object] | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return _analysis_headers(
        render_response(request, template, context, status_code=status_code)
    )


@page_router.get("/analysis")
def analysis_page(request: Request) -> HTMLResponse:
    source = (
        "game"
        if request.query_params.get("source") == "game"
        else "position"
    )
    return _analysis_page_response(
        request,
        "analysis.html",
        {
            "source": source,
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "rules_version": ANALYSIS_RULES_VERSION,
            "pgn": "",
            "game_index": "",
            "games": [],
            "game_data": None,
            "error": None,
        },
    )


@page_router.post("/analysis")
def analysis_unified_submit(
    request: Request,
    pgn: str = Form(""),
    pgn_file: UploadFile | None = File(None),
    game_index: str = Form(""),
    mode: str = Form(""),
) -> HTMLResponse:
    return _game_submit(
        request,
        pgn=pgn,
        pgn_file=pgn_file,
        game_index=game_index,
        mode=mode,
    )


@router.get("/analysis")
def legacy_analysis_page() -> RedirectResponse:
    return RedirectResponse("/analysis?source=position", status_code=307)


def _decode_pgn_bytes(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("latin-1")


def _pgn_page(
    request: Request,
    *,
    pgn: str = "",
    game_index: str = "",
    games: list[dict[str, object]] | None = None,
    game_data: dict[str, object] | None = None,
    error: str | None = None,
    status_code: int = 200,
) -> HTMLResponse:
    return _analysis_page_response(
        request,
        "analysis.html",
        {
            "source": "game",
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "rules_version": ANALYSIS_RULES_VERSION,
            "pgn": pgn,
            "game_index": game_index,
            "games": games or [],
            "game_data": game_data,
            "error": error,
        },
        status_code,
    )


def _game_payload(game: chess.pgn.Game) -> dict[str, object]:
    count = count_plies(game)
    if count > MAX_GAME_PLIES:
        raise PgnError("analysis_too_long")
    board = game.board()
    start_fen = board.fen()
    positions = [start_fen]
    terminal_positions = [terminal_result(board) is not None]
    moves: list[dict[str, object]] = []
    for move in game.mainline_moves():
        before = board.fen()
        side = "white" if board.turn == chess.WHITE else "black"
        number = board.fullmove_number
        san = board.san(move)
        board.push(move)
        after = board.fen()
        positions.append(after)
        terminal_positions.append(terminal_result(board) is not None)
        moves.append(
            {
                "ply": len(moves) + 1,
                "number": number,
                "side": side,
                "san": san,
                "uci": move.uci(),
                "before_fen": before,
                "after_fen": after,
            }
        )
    return {
        "start_fen": start_fen,
        "pgn": str(game),
        "positions": positions,
        "terminal_positions": terminal_positions,
        "moves": moves,
        "total_plies": count,
        "white": game.headers.get("White", "?"),
        "black": game.headers.get("Black", "?"),
        "result": game.headers.get("Result", "*"),
    }


@router.get("/analysis/pgn")
def analysis_pgn_page() -> RedirectResponse:
    return RedirectResponse("/analysis?source=game", status_code=307)


@router.post("/analysis/pgn", response_model=None)
def legacy_analysis_pgn_submit(
    request: Request,
) -> HTMLResponse | RedirectResponse:
    if not _is_same_origin(request):
        return _pgn_page(
            request, error="invalid_origin", status_code=403
        )
    return RedirectResponse("/analysis?source=game", status_code=307)


def _game_submit(
    request: Request,
    *,
    pgn: str,
    pgn_file: UploadFile | None,
    game_index: str,
    mode: str,
) -> HTMLResponse:
    if not _is_same_origin(request):
        return _pgn_page(
            request, error="invalid_origin", status_code=403
        )
    if pgn_file is not None and pgn_file.filename:
        raw = pgn_file.file.read()
        if len(raw) > PGN_MAX_BYTES:
            return _pgn_page(
                request, pgn=pgn, error="pgn_too_large", status_code=400
            )
        pgn = _decode_pgn_bytes(raw)
    elif len(pgn.encode("utf-8")) > PGN_MAX_BYTES:
        return _pgn_page(
            request, pgn=pgn, error="pgn_too_large", status_code=400
        )
    try:
        games = load_games(pgn)
    except PgnError as exc:
        return _pgn_page(request, pgn=pgn, error=exc.code, status_code=400)
    summaries = [
        asdict(summarize(game, index)) for index, game in enumerate(games)
    ]
    if mode == "parse" or not game_index:
        return _pgn_page(request, pgn=pgn, games=summaries)
    try:
        index = int(game_index)
    except ValueError:
        return _pgn_page(
            request,
            pgn=pgn,
            games=summaries,
            error="invalid_game",
            status_code=400,
        )
    try:
        game = select_game(games, index)
        game_data = _game_payload(game)
    except PgnError as exc:
        return _pgn_page(
            request,
            pgn=pgn,
            game_index=str(index),
            games=summaries,
            error=exc.code,
            status_code=400,
        )
    return _pgn_page(
        request,
        pgn=pgn,
        game_index=str(index),
        games=summaries,
        game_data=game_data,
    )


@router.post("/analysis/game/results")
def analysis_game_results(
    request: Request, payload: GameResultsRequest
) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    positions = [
        _candidate_inputs(position.lines) for position in payload.positions
    ]
    try:
        analysis = analyze_game(
            payload.start_fen,
            payload.moves,
            positions,
            time_budget_ms=payload.time_budget_ms,
        )
    except AnalysisInputError as exc:
        return analysis_error(exc.code)
    except (ValueError, chess.IllegalMoveError):
        return analysis_error("invalid_game_results")
    return _json_response(asdict(analysis))


def _export_metadata(
    payload: ExportProvenanceRequest,
) -> ExportMetadata:
    if (
        payload.schema_version != ANALYSIS_SCHEMA_VERSION
        or payload.rules_version != ANALYSIS_RULES_VERSION
    ):
        raise ExportError("invalid_export")
    return ExportMetadata(
        schema_version=payload.schema_version,
        rules_version=payload.rules_version,
        wdl_status=payload.wdl_status,
        engine_version=payload.engine_version,
        depth=payload.depth,
        engine_multipv=payload.engine_multipv,
        display_lines=payload.display_lines,
        time_budget_ms=(
            payload.time_budget_ms
            if "time_budget_ms" in payload.model_fields_set
            else "unavailable"
        ),
        reached_depth_min=payload.reached_depth_min,
        reached_depth_max=payload.reached_depth_max,
        time_capped_count=payload.time_capped_count,
    )


@router.post("/analysis/export/game/pgn")
def analysis_export_game_pgn(
    request: Request, payload: GamePgnExportRequest
) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    try:
        metadata = _export_metadata(payload)
    except ExportError:
        return analysis_error("invalid_export")
    annotations = [
        PlyAnnotation(
            ply=item.ply,
            move_class=item.move_class,
            tags=tuple(item.tags),
            score_kind=item.score_kind,
            score_value=item.score_value,
            cpl=item.cpl,
            loss_pct=item.loss_pct,
            turning_level=item.turning_level,
            mate_loss=item.mate_loss,
            explanation=(
                ExportExplanation(
                    summary=item.explanation.summary,
                    best_move_rationale=item.explanation.best_move_rationale,
                    missed_opportunities=item.explanation.missed_opportunities,
                    consequences=item.explanation.consequences,
                    alternatives=item.explanation.alternatives,
                    uncertainty=item.explanation.uncertainty,
                )
                if item.explanation is not None
                else None
            ),
        )
        for item in payload.annotations
    ]
    try:
        content = annotated_game_pgn(
            payload.pgn,
            payload.game_index,
            annotations,
            include_explanations=payload.include_explanations,
            metadata=metadata,
        )
    except ValueError:
        return analysis_error("invalid_export")
    return _json_response(
        {
            "filename": "chessfen-game-analysis.pgn",
            "content": content,
        }
    )


@router.post("/analysis/export/position/pgn")
def analysis_export_position_pgn(
    request: Request, payload: PositionPgnExportRequest
) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    try:
        metadata = _export_metadata(payload)
    except ExportError:
        return analysis_error("invalid_export")
    candidates = [
        CandidateExport(
            rank=item.rank,
            score_kind=item.score_kind,
            score_value=item.score_value,
            moves=tuple(item.moves),
        )
        for item in payload.candidates
    ]
    assessment = (
        PlyAnnotation(
            ply=1,
            move_class=payload.assessment.move_class,
            tags=tuple(payload.assessment.tags),
            score_kind=payload.assessment.score_kind,
            score_value=payload.assessment.score_value,
            cpl=payload.assessment.cpl,
            loss_pct=payload.assessment.loss_pct,
            turning_level=payload.assessment.turning_level,
            mate_loss=payload.assessment.mate_loss,
        )
        if payload.assessment is not None
        else None
    )
    try:
        content = position_pgn(
            payload.fen,
            candidates,
            payload.comment,
            include_explanations=payload.include_explanations,
            metadata=metadata,
            assessment=assessment,
        )
    except ValueError:
        return analysis_error("invalid_export")
    return _json_response(
        {
            "filename": "chessfen-position-analysis.pgn",
            "content": content,
        }
    )


def _position_actual_payload(
    position: PositionAnalysis,
) -> dict[str, object] | None:
    actual = position.actual_move
    if actual is None:
        return None
    payload = asdict(actual)
    before = position_indicators(parse_analysis_fen(actual.before_fen))
    after = position_indicators(parse_analysis_fen(actual.after_fen))
    payload["indicators"] = asdict(
        PlyIndicators(
            doubled_pawns=after.doubled_pawns,
            isolated_pawns=after.isolated_pawns,
            passed_pawns=after.passed_pawns,
            open_files=after.open_files,
            king_zone_attackers=after.king_zone_attackers,
            pawn_structure_change=PawnStructureChange(
                doubled_pawns=after.doubled_pawns
                - before.doubled_pawns,
                isolated_pawns=after.isolated_pawns
                - before.isolated_pawns,
                passed_pawns=after.passed_pawns
                - before.passed_pawns,
                open_files=after.open_files - before.open_files,
            ),
        )
    )
    return payload


@router.post("/analysis/position")
def analysis_position(
    request: Request, payload: PositionRequest
) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    try:
        position = analyze_position(payload.fen, payload.move)
    except AnalysisInputError as exc:
        return analysis_error(exc.code)
    return _json_response(
        {
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "rules_version": ANALYSIS_RULES_VERSION,
            "fen": position.fen,
            "side_to_move": position.side_to_move,
            "board_uri": position.board_uri,
            "terminal": (
                asdict(position.terminal) if position.terminal is not None else None
            ),
            "actual_move": _position_actual_payload(position),
            "candidate_lines": [],
        }
    )


@router.post("/analysis/lines")
def analysis_lines(request: Request, payload: LinesRequest) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    try:
        lines = candidate_lines(
            payload.fen, _candidate_inputs(payload.lines)
        )
        mover_is_white = parse_analysis_fen(payload.fen).turn == chess.WHITE
        wdl_status = line_wdl_status(lines)
    except AnalysisInputError as exc:
        return analysis_error(exc.code)
    return _json_response(
        {
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "rules_version": ANALYSIS_RULES_VERSION,
            "wdl_status": wdl_status,
            "lines": _lines_payload(lines, mover_is_white),
        }
    )


@router.post("/analysis/assess")
def analysis_assess(
    request: Request, payload: AssessmentRequest
) -> JSONResponse:
    if not _is_same_origin(request):
        return analysis_error("invalid_origin", status_code=403)
    try:
        lines, assessment = assess_position_v2(
            payload.fen,
            payload.move,
            _candidate_inputs(payload.lines),
            _candidate_inputs(payload.after_lines),
            time_budget_ms=payload.time_budget_ms,
        )
        mover_is_white = parse_analysis_fen(payload.fen).turn == chess.WHITE
    except AnalysisInputError as exc:
        return analysis_error(exc.code)
    return _json_response(
        {
            "schema_version": ANALYSIS_SCHEMA_VERSION,
            "rules_version": ANALYSIS_RULES_VERSION,
            "wdl_status": assessment.metadata.wdl_status,
            "lines": _lines_payload(lines, mover_is_white),
            "assessment": asdict(assessment),
        }
    )
