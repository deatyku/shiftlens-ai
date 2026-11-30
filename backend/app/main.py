from dataclasses import asdict
from datetime import datetime
import os
from typing import Literal
from uuid import UUID, uuid4

from fastapi import FastAPI, Header, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator
from sqlalchemy.exc import SQLAlchemyError
from starlette.datastructures import UploadFile
from starlette.formparsers import MultiPartException, MultiPartParser
from python_multipart.exceptions import MultipartParseError

from backend.app import history_access, persistence
from backend.app.imports import ImportValidationError, load_shift_files
from backend.app.imports.loader import SCHEMAS


app = FastAPI(title="ShiftLens AI")
origins = [origin.strip() for origin in os.environ.get("CORS_ALLOWED_ORIGINS", "").split(",") if origin.strip()]
if "*" in origins:
    raise ValueError("CORS_ALLOWED_ORIGINS requires exact origins")
if origins:
    app.add_middleware(
        CORSMiddleware, allow_origins=origins, allow_methods=["GET", "POST", "PUT"],
        allow_headers=["Authorization", "Content-Type", "Idempotency-Key"],
    )
MAX_IMPORT_BYTES = 2 * 1024 * 1024
PARTS = {name.removesuffix(".csv"): name for name in SCHEMAS}


class ApiError(Exception):
    def __init__(self, status, code, message, details=None):
        self.status, self.code, self.message = status, code, message
        self.details = details or {}


def json_response(payload, status=200, headers=None):
    return JSONResponse(payload, status, headers={"Cache-Control": "no-store", **(headers or {})})


def unavailable():
    return ApiError(503, "SERVICE_UNAVAILABLE", "PostgreSQL is unavailable or not migrated.")


@app.exception_handler(ApiError)
async def api_error(_request, error):
    headers = {"WWW-Authenticate": "Bearer"} if error.status == 401 else {}
    return json_response({
        "error": {"code": error.code, "message": error.message, "details": error.details},
        "request_id": str(uuid4()),
    }, error.status, headers)


@app.exception_handler(SQLAlchemyError)
async def database_error(request, _error):
    return await api_error(request, unavailable())


@app.exception_handler(RequestValidationError)
async def validation_error(request, _error):
    return await api_error(request, ApiError(422, "INPUT_INVALID", "Invalid request."))


@app.get("/healthz")
def health():
    return {"status": "ok"}


@app.get("/readyz")
def readiness():
    if not persistence.schema_ready(persistence.engine_from_env()):
        raise unavailable()
    return {"status": "ready"}


def access(request, role=None, *, history=False):
    header = request.headers.get("authorization")
    token = None
    if header is not None:
        scheme, _, token = header.partition(" ")
        if scheme.lower() != "bearer" or not token or len(token) > 512 or any(c.isspace() for c in token):
            raise ApiError(401, "AUTH_INVALID", "Invalid access token.")
    elif role or history:
        raise ApiError(401, "AUTH_REQUIRED", "Access token required.")
    engine = persistence.engine_from_env()
    if engine is None:
        raise unavailable()
    actor = persistence.lookup_actor(engine, token, include_token=history) if token is not None else None
    if token is not None and actor is None:
        raise ApiError(401, "AUTH_INVALID", "Invalid access token.")
    if role and role not in actor["roles"]:
        raise ApiError(403, "FORBIDDEN", "Insufficient role.")
    return engine, actor


def import_error(issues):
    return ApiError(422, "IMPORT_VALIDATION_FAILED", "The shift bundle is invalid.", {"issues": issues})


async def read_import(request):
    if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "multipart/form-data":
        raise ApiError(415, "INPUT_INVALID", "Expected multipart/form-data.")
    body = bytearray()
    async for chunk in request.stream():
        if len(body) + len(chunk) > MAX_IMPORT_BYTES:
            raise ApiError(413, "PAYLOAD_TOO_LARGE", "The import is limited to 2 MiB.")
        body.extend(chunk)

    async def stream():
        yield bytes(body)
        yield b""

    try:
        form = await MultiPartParser(request.headers, stream(), max_files=len(PARTS), max_fields=0).parse()
    except (MultiPartException, MultipartParseError, ValueError):
        raise import_error([{"file": None, "row": None, "field": None, "code": "INVALID_MULTIPART"}]) from None
    try:
        files = {}
        for part, upload in form.multi_items():
            filename = PARTS.get(part)
            if filename is None or filename in files or not isinstance(upload, UploadFile) or upload.filename != filename:
                raise import_error([{"file": filename, "row": None, "field": part, "code": "INVALID_PART"}])
            files[filename] = await upload.read()
        return files
    finally:
        await form.close()


@app.post("/api/v1/imports", status_code=201)
async def import_shift(request: Request):
    engine, actor = await run_in_threadpool(access, request, "MAINTAINER")
    files = await read_import(request)
    try:
        bundle = await run_in_threadpool(load_shift_files, files)
        result, created = await run_in_threadpool(persistence.store_import, engine, bundle, actor["id"])
    except ImportValidationError as exc:
        raise import_error([asdict(issue) for issue in exc.issues]) from None
    except persistence.ImportConflict:
        raise ApiError(409, "IMPORT_SOURCE_CONFLICT", "This shift already has a different source bundle.") from None
    return json_response({**result, "created": created}, 201 if created else 200)


def find(result, code):
    if result is None:
        raise ApiError(404, code, "The requested record was not found.")
    return result


class HistoryFilters(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    machine_id: str | None = Field(default=None, min_length=1, max_length=120)
    product: str | None = Field(default=None, min_length=1, max_length=240)
    source_shift_id: str | None = Field(default=None, min_length=1, max_length=120)
    start: AwareDatetime | None = Field(default=None, alias="from")
    end: AwareDatetime | None = Field(default=None, alias="to")
    limit: int = Field(default=25, ge=1, le=100)
    offset: int = Field(default=0, ge=0, le=2_147_483_647)

    @field_validator("start", "end", mode="before")
    @classmethod
    def iso_bounds(cls, value):
        return datetime.fromisoformat(value) if isinstance(value, str) else value

    @model_validator(mode="after")
    def valid_range(self):
        if self.start is not None and self.end is not None and self.start >= self.end:
            raise ValueError("Expected a nonempty time range")
        return self


def history_scope(request):
    engine, actor = access(request, history=True)
    scope = history_access.authorize(engine, actor)
    if scope is None:
        raise ApiError(403, "FORBIDDEN", "Insufficient history access.")
    return engine, actor, scope


def history_response(payload):
    return json_response(payload, headers={"Cache-Control": "private, no-store"})


@app.get("/api/v1/access")
def access_modes(request: Request):
    engine, actor = access(request, history=True)
    return history_response({
        "master": "MASTER" in actor["roles"],
        "history": history_access.authorize(engine, actor) is not None,
    })

def history_id(value):
    try:
        return UUID(value)
    except ValueError:
        raise ApiError(422, "INPUT_INVALID", "Invalid shift identifier.") from None


@app.get("/api/v1/history/shifts")
def history_shifts(request: Request):
    engine, _, scope = history_scope(request)
    query = request.query_params
    if len(query.multi_items()) != len(query):
        raise ApiError(422, "INPUT_INVALID", "Invalid history filters.")
    try:
        filters = HistoryFilters.model_validate(dict(query))
    except ValidationError:
        raise ApiError(422, "INPUT_INVALID", "Invalid history filters.") from None
    return history_response(persistence.list_history(engine, scope, **filters.model_dump()))


@app.get("/api/v1/history/shifts/{shift_id}")
def history_summary(shift_id: str, request: Request):
    engine, actor, scope = history_scope(request)
    shift = persistence.read_shift(engine, history_id(shift_id), actor, history_scope=scope)
    return history_response(find(shift, "SHIFT_NOT_FOUND"))


@app.get("/api/v1/history/shifts/{shift_id}/timeline")
def history_timeline(shift_id: str, request: Request):
    engine, _, scope = history_scope(request)
    items = find(persistence.read_timeline(engine, history_id(shift_id), history_scope=scope), "SHIFT_NOT_FOUND")
    return history_response({"items": items})


@app.get("/api/v1/history/shifts/{shift_id}/slow-cycles")
def history_slow_cycles(shift_id: str, request: Request):
    engine, _, scope = history_scope(request)
    items = find(persistence.read_slow_cycles(engine, history_id(shift_id), scope), "SHIFT_NOT_FOUND")
    return history_response({"items": items})


@app.get("/api/v1/shifts")
def shifts(request: Request):
    engine, actor = access(request)
    return json_response({"items": persistence.list_shifts(engine, actor)})


@app.get("/api/v1/shifts/{shift_id}")
def shift_summary(shift_id: UUID, request: Request):
    engine, actor = access(request)
    return json_response(find(persistence.read_shift(engine, shift_id, actor), "SHIFT_NOT_FOUND"))


@app.get("/api/v1/shifts/{shift_id}/timeline")
def timeline(shift_id: UUID, request: Request):
    engine, actor = access(request)
    return json_response({"items": find(persistence.read_timeline(engine, shift_id, actor), "SHIFT_NOT_FOUND")})


@app.get("/api/v1/shifts/{shift_id}/stop-events")
def stops(shift_id: UUID, request: Request):
    engine, actor = access(request)
    return json_response({"items": find(persistence.read_stops(engine, shift_id, actor), "SHIFT_NOT_FOUND")})


@app.get("/api/v1/stop-events/{event_id}")
def stop(event_id: UUID, request: Request):
    engine, actor = access(request)
    return json_response(find(persistence.read_stop(engine, event_id, actor), "STOP_NOT_FOUND"))


@app.post("/api/v1/stop-events/{event_id}/analyses", status_code=201)
def analyze_stop(event_id: UUID, request: Request, idempotency_key: UUID | None = Header(default=None), demo: bool = False):
    engine, actor = access(request, "MASTER")
    from backend.app import analysis, groq_demo

    try:
        result = analysis.analyze(engine, event_id, actor, idempotency_key, demo=demo)
    except groq_demo.DemoNotAllowed:
        raise ApiError(403, "DEMO_ANALYSIS_NOT_ALLOWED", "The demo analysis permit is unavailable for this stop.") from None
    except analysis.AnalysisBusy:
        raise ApiError(409, "ANALYSIS_IN_PROGRESS", "An analysis is already in progress.") from None
    except analysis.AnalysisQuotaExceeded:
        raise ApiError(429, "ANALYSIS_QUOTA_EXCEEDED", "The confirmed free allowance is unavailable.") from None
    return json_response(find(result, "STOP_NOT_FOUND"), 201)


class DecisionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    category: Literal["BREAKDOWN", "CHANGEOVER", "MATERIAL_WAIT", "OTHER"]
    expected_version: int = Field(ge=0, le=2_147_483_647)
    comment: str | None = Field(default=None, max_length=500)


@app.put("/api/v1/stop-events/{event_id}/decision")
def decide(event_id: UUID, request: Request, body: DecisionInput):
    engine, actor = access(request, "MASTER")
    try:
        result = persistence.write_decision(engine, event_id, actor, body.category, body.comment, body.expected_version)
    except persistence.DecisionConflict as exc:
        raise ApiError(409, "DECISION_VERSION_CONFLICT", "The decision version changed.",
                       {"current_version": exc.current_version}) from None
    return json_response(find(result, "STOP_NOT_FOUND"))
