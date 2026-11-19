"""HTTP API (FastAPI). All routes under /api/v1/ except /health, /ready and the docs.

Run:  uvicorn musicengine.api:app --host 0.0.0.0 --port 8000
"""
from __future__ import annotations

import json
import logging
import os
import time
import uuid

from fastapi import Depends, FastAPI, File, Header, Request, UploadFile
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from .config import get_settings
from .jobs import IdempotencyConflict, JobStore
from .logs import correlation_id, setup_logging
from .schemas import (ErrorResponse, JobAccepted, JobStatus, MusicJobRequest, RegenerateRequest,
                      UploadResponse)
from .storage import LocalStorage, make_storage
from .styles import STYLES

settings = get_settings()
setup_logging(settings.log_level)
log = logging.getLogger("musicengine.api")

ERRORS = {  # code -> (http status, retryable, meaning) ; listed in README
    "VALIDATION_ERROR": (422, False, "The request body or a parameter is invalid; see details."),
    "UNAUTHORIZED": (401, False, "Missing or wrong bearer token."),
    "RATE_LIMITED": (429, True, "Too many requests from this client; retry after the given seconds."),
    "NOT_FOUND": (404, False, "Unknown job, file or route."),
    "IDEMPOTENCY_KEY_REUSED": (409, False, "The Idempotency-Key was already used with a different request body."),
    "JOB_NOT_READY": (409, True, "The source job has not succeeded yet."),
    "STEM_NOT_FOUND": (404, False, "The requested stem does not exist in that job."),
    "UPLOAD_TOO_LARGE": (413, False, "The uploaded file is larger than the limit."),
    "SERVICE_UNAVAILABLE": (503, True, "A dependency (Redis or storage) is not reachable."),
    "INTERNAL_ERROR": (500, True, "Unexpected server error."),
    # job-level errors (returned inside a failed job)
    "RENDER_FAILED": (None, True, "Audio rendering failed after retries."),
    "ENCODE_FAILED": (None, True, "MP3 encoding failed."),
    "NARRATION_FETCH_FAILED": (None, True, "The narration URL could not be downloaded."),
    "NARRATION_URL_INVALID": (None, False, "narration_url is not http(s) or upload://."),
    "NARRATION_TOO_LARGE": (None, False, "The narration file is larger than the limit."),
    "NARRATION_UNREADABLE": (None, False, "The narration file has no readable audio (not an audio or video file)."),
    "SOURCE_JOB_NOT_READY": (None, False, "Regenerate: the source job has not succeeded."),
    "CLIPPING_DETECTED": (None, False, "Safety check: the mix would clip."),
}


class ApiError(Exception):
    def __init__(self, code: str, message: str, details: dict | None = None, status: int | None = None,
                 headers: dict | None = None):
        self.code, self.message, self.details = code, message, details or {}
        self.status = status or ERRORS[code][0]
        self.retryable = ERRORS[code][1]
        self.headers = headers or {}


def error_json(code, message, retryable, details=None, status=400, headers=None):
    return JSONResponse({"error": {"code": code, "message": message, "retryable": retryable,
                                   "details": details or {}}}, status_code=status, headers=headers)


app = FastAPI(title="IncuBrix AI Background Music Engine", version=settings.app_version,
              description="Original, commercially safe instrumental music that fits a video exactly, "
                          "with real instrument stems. Slow work runs as background jobs.",
              responses={401: {"model": ErrorResponse}, 422: {"model": ErrorResponse},
                         429: {"model": ErrorResponse}, 500: {"model": ErrorResponse}})

_store: JobStore | None = None
_storage = None


def store() -> JobStore:
    global _store
    if _store is None:
        _store = JobStore.from_settings(settings)
    return _store


def storage():
    global _storage
    if _storage is None:
        _storage = make_storage(settings)
    return _storage


# --------------------------------------------------------------------------- middleware
OPEN_PATHS = ("/health", "/ready", "/docs", "/openapi.json", "/redoc", "/files/", "/ui")


@app.middleware("http")
async def context_mw(request: Request, call_next):
    cid = request.headers.get("X-Correlation-Id") or uuid.uuid4().hex
    correlation_id.set(cid)
    t = time.perf_counter()
    path = request.url.path
    if settings.api_token and not path.startswith(OPEN_PATHS) and path != "/":
        if request.headers.get("Authorization") != f"Bearer {settings.api_token}":
            resp = error_json("UNAUTHORIZED", "Send 'Authorization: Bearer <token>'.", False, status=401)
            resp.headers["X-Correlation-Id"] = cid
            return resp
    if request.method == "POST" and settings.rate_limit_per_minute > 0:
        try:
            ip = request.headers.get("X-Forwarded-For", request.client.host if request.client else "?").split(",")[0]
            key = f"rl:{ip}:{int(time.time() // 60)}"
            n = store().r.incr(key)
            store().r.expire(key, 70)
            if n > settings.rate_limit_per_minute:
                retry = 60 - int(time.time()) % 60
                resp = error_json("RATE_LIMITED", f"Limit is {settings.rate_limit_per_minute} POST requests per "
                                  "minute.", True, {"retry_after_s": retry}, 429, {"Retry-After": str(retry)})
                resp.headers["X-Correlation-Id"] = cid
                return resp
        except Exception:  # rate limiting must never take the API down
            pass
    response = await call_next(request)
    response.headers["X-Correlation-Id"] = cid
    log.info("request", extra={"method": request.method, "path": path, "status": response.status_code,
                               "duration_ms": round((time.perf_counter() - t) * 1000, 1)})
    return response


# --------------------------------------------------------------------------- error handlers
@app.exception_handler(ApiError)
async def api_error_handler(_, exc: ApiError):
    return error_json(exc.code, exc.message, exc.retryable, exc.details, exc.status, exc.headers)


@app.exception_handler(RequestValidationError)
async def validation_handler(_, exc: RequestValidationError):
    errs = [{"field": ".".join(str(p) for p in e["loc"] if p != "body"), "problem": e["msg"]} for e in exc.errors()]
    return error_json("VALIDATION_ERROR", "The request is invalid.", False, {"errors": errs}, 422)


@app.exception_handler(StarletteHTTPException)
async def http_handler(_, exc: StarletteHTTPException):
    code = "NOT_FOUND" if exc.status_code == 404 else "VALIDATION_ERROR" if exc.status_code < 500 else "INTERNAL_ERROR"
    return error_json(code, str(exc.detail), exc.status_code >= 500, {}, exc.status_code)


@app.exception_handler(Exception)
async def unhandled(_, exc: Exception):
    log.exception("unhandled error")
    if "redis" in type(exc).__module__.lower() or "ConnectionError" in type(exc).__name__:
        return error_json("SERVICE_UNAVAILABLE", "A dependency is not reachable.", True, {}, 503)
    return error_json("INTERNAL_ERROR", "Unexpected server error.", True, {}, 500)


# --------------------------------------------------------------------------- helpers
def job_view(job: dict) -> dict:
    result = None
    if job["status"] == "succeeded" and job.get("result"):
        keys = job["result"]["keys"]
        st = storage()
        files = {name: st.url(key) for name, key in keys.items()}
        result = {"files": files, "manifest_url": files.get("music_manifest.json"),
                  "stems": sorted(n[len("stems/"):-4] for n in keys if n.startswith("stems/")),
                  "summary": job.get("summary")}
    return {"job_id": job["job_id"], "kind": job["kind"], "status": job["status"], "progress": job["progress"],
            "stage": job.get("stage", ""), "created_at": job["created_at"], "started_at": job.get("started_at"),
            "finished_at": job.get("finished_at"), "attempts": job.get("attempts", 0),
            "warnings": job.get("warnings", []), "result": result, "error": job.get("error")}


def fault_from(header: str | None) -> str | None:
    if header and settings.allow_fault_injection:
        if header not in ("planner_timeout", "render_error_once", "render_fatal"):
            raise ApiError("VALIDATION_ERROR", "unknown X-Fault-Inject value",
                           {"allowed": ["planner_timeout", "render_error_once", "render_fatal"]})
        return header
    return None


def enqueue(kind: str, body: dict, idem: str | None, request: Request, callback: str | None, fault: str | None):
    try:
        job, replay = store().create(kind, body, idem, {"callback_url": callback, "fault": fault,
                                                         "correlation_id": correlation_id.get()})
    except IdempotencyConflict as exc:
        raise ApiError("IDEMPOTENCY_KEY_REUSED", "This Idempotency-Key was used with a different request body.",
                       {"existing_job_id": str(exc)})
    status_url = f"{settings.public_base_url.rstrip('/')}/api/v1/jobs/{job['job_id']}"
    log.info("job accepted", extra={"job_id": job["job_id"], "kind": kind, "idempotent_replay": replay})
    return JSONResponse({"job_id": job["job_id"], "status": job["status"], "status_url": status_url,
                         "idempotent_replay": replay}, status_code=202, headers={"Location": status_url})


# --------------------------------------------------------------------------- routes
@app.get("/health", tags=["ops"])
def health():
    """Liveness: the process is up."""
    return {"status": "ok", "version": settings.app_version}


@app.get("/ready", tags=["ops"])
def ready():
    """Readiness: Redis, storage and the soundfont are available."""
    checks = {}
    try:
        checks["redis"] = bool(store().r.ping())
    except Exception:
        checks["redis"] = False
    checks["storage"] = bool(storage().ready())
    checks["soundfont"] = os.path.exists(settings.soundfont_path)
    ok = all(checks.values())
    body = {"status": "ready" if ok else "not_ready", "checks": checks}
    if ok:
        body["queue_depth"] = store().queue_depth()
    return JSONResponse(body, status_code=200 if ok else 503)


@app.post("/api/v1/music/jobs", status_code=202, response_model=JobAccepted, tags=["music"],
          responses={409: {"model": ErrorResponse}})
def create_music_job(body: MusicJobRequest, request: Request,
                     idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=200),
                     x_fault_inject: str | None = Header(None, alias="X-Fault-Inject")):
    """Start a music job. Returns 202 with a job_id; poll GET /api/v1/jobs/{job_id}."""
    data = body.model_dump(exclude_none=True)
    return enqueue("music", data, idempotency_key, request, body.callback_url, fault_from(x_fault_inject))


@app.post("/api/v1/music/jobs/{job_id}/regenerate", status_code=202, response_model=JobAccepted, tags=["music"],
          responses={404: {"model": ErrorResponse}, 409: {"model": ErrorResponse}})
def regenerate_stem(job_id: str, body: RegenerateRequest, request: Request,
                    idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=200)):
    """Regenerate ONE stem of a finished job with a new seed; every other stem file stays identical."""
    src = store().get(job_id)
    if not src:
        raise ApiError("NOT_FOUND", f"job {job_id} not found")
    if src["status"] != "succeeded":
        raise ApiError("JOB_NOT_READY", f"job {job_id} is {src['status']}")
    stems = sorted(n[len("stems/"):-4] for n in src["result"]["keys"] if n.startswith("stems/"))
    if body.stem not in stems:
        raise ApiError("STEM_NOT_FOUND", f"stem '{body.stem}' not in job {job_id}", {"available": stems})
    req = dict(src["request"])
    seeds = dict(req.get("stem_seeds") or {})
    seeds[body.stem] = body.stem_seed if body.stem_seed is not None else seeds.get(body.stem, 0) + 1
    req["stem_seeds"] = seeds
    req["regenerate"] = {"from_job": job_id, "stem": body.stem}
    return enqueue("regenerate", req, idempotency_key, request, body.callback_url, None)


@app.get("/api/v1/jobs/{job_id}", response_model=JobStatus, tags=["jobs"], responses={404: {"model": ErrorResponse}})
def get_job(job_id: str):
    """Job status (queued, running, succeeded, failed), progress 0-100 and result links."""
    job = store().get(job_id)
    if not job:
        raise ApiError("NOT_FOUND", f"job {job_id} not found")
    return job_view(job)


@app.post("/api/v1/uploads", response_model=UploadResponse, tags=["files"],
          responses={413: {"model": ErrorResponse}})
async def upload(file: UploadFile = File(...),
                 idempotency_key: str | None = Header(None, alias="Idempotency-Key", max_length=200)):
    """Upload a narration file; use the returned narration_url in a music job."""
    data = await file.read()
    if len(data) > settings.narration_max_bytes:
        raise ApiError("UPLOAD_TOO_LARGE", f"limit is {settings.narration_max_bytes} bytes")
    import hashlib
    uid = (idempotency_key and hashlib.sha256(idempotency_key.encode()).hexdigest()[:24]) or uuid.uuid4().hex
    name = os.path.basename(file.filename or "narration")[:80]
    key = storage().put(f"uploads/{uid}/{name}", data, file.content_type or "application/octet-stream")
    return {"upload_id": uid, "narration_url": f"upload://{key}", "bytes": len(data)}


@app.get("/api/v1/styles", tags=["music"])
def list_styles():
    """Styles the engine can write (the planner picks one from the prompt)."""
    return {"styles": [{"name": k, "description": v.description, "bpm_range": [v.bpm[0], v.bpm[2]]}
                       for k, v in STYLES.items()]}


@app.get("/files/{key:path}", include_in_schema=False)
def local_file(key: str):
    st = storage()
    if not isinstance(st, LocalStorage):
        raise ApiError("NOT_FOUND", "file serving is only enabled for local storage")
    try:
        return FileResponse(st.path(key))
    except FileNotFoundError:
        raise ApiError("NOT_FOUND", "file not found")


@app.get("/", include_in_schema=False)
def root():
    return {"service": "incubrix-music-engine", "ui": "/ui", "docs": "/docs", "health": "/health"}


UI_FILE = os.path.join(os.path.dirname(__file__), "static", "ui.html")


@app.get("/ui", include_in_schema=False)
def ui():
    """A one-page web UI for trying the engine; it calls the same /api/v1 routes with the user's token."""
    with open(UI_FILE, encoding="utf-8") as f:
        return HTMLResponse(f.read())


# --------------------------------------------------------------------------- OpenAPI: declare the bearer token
# The token is checked in context_mw; declaring it here adds the "Authorize" button to /docs and documents it.
def _openapi_with_auth():
    if app.openapi_schema:
        return app.openapi_schema
    from fastapi.openapi.utils import get_openapi
    schema = get_openapi(title=app.title, version=app.version, description=app.description, routes=app.routes)
    schema.setdefault("components", {})["securitySchemes"] = {
        "bearerAuth": {"type": "http", "scheme": "bearer",
                       "description": "Required when API_TOKEN is set (the public demo). Click Authorize and paste the token; requests then carry the header Authorization: Bearer YOUR_TOKEN."}}
    schema["security"] = [{"bearerAuth": []}]
    for path in ("/health", "/ready"):
        for op in schema.get("paths", {}).get(path, {}).values():
            op["security"] = []
    app.openapi_schema = schema
    return schema


app.openapi = _openapi_with_auth
