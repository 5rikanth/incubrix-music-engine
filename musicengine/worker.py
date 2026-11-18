"""Background worker: takes jobs from Redis, runs the pipeline, stores results, fires callbacks.

Run:  python -m musicengine.worker
Scale: run more worker containers (docker compose up --scale worker=3).
"""
from __future__ import annotations

import hashlib
import hmac
import io
import json
import logging
import signal
import time
import traceback

import httpx
import soundfile as sf

from .config import get_settings
from .jobs import JobStore, now
from .logs import job_id as job_ctx, correlation_id as corr_ctx, setup_logging
from .pipeline import JobError, run_job
from .storage import make_storage

log = logging.getLogger("musicengine.worker")
_stop = False


def sign(body: bytes, secret: str) -> str:
    return "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()


def send_callback(job: dict, settings) -> None:
    url = job.get("callback_url")
    if not url:
        return
    payload = {"job_id": job["job_id"], "status": job["status"], "finished_at": job["finished_at"],
               "result": {"manifest_key": (job.get("result") or {}).get("keys", {}).get("music_manifest.json")}
               if job["status"] == "succeeded" else None,
               "error": job.get("error")}
    body = json.dumps(payload, sort_keys=True).encode()
    headers = {"Content-Type": "application/json", "X-IncuBrix-Signature": sign(body, settings.callback_secret),
               "X-Correlation-Id": job.get("correlation_id") or ""}
    for attempt in range(3):
        try:
            r = httpx.post(url, content=body, headers=headers, timeout=settings.callback_timeout_s)
            log.info("callback sent", extra={"status_code": r.status_code, "attempt": attempt + 1})
            if r.status_code < 500:
                return
        except httpx.HTTPError as exc:
            log.warning("callback failed", extra={"attempt": attempt + 1, "error": str(exc)})
        time.sleep(2 ** attempt)


def load_base(job: dict, store: JobStore, storage) -> dict | None:
    """For a regenerate job: load the source job's manifest and stem audio."""
    regen = job["request"].get("regenerate")
    if not regen:
        return None
    src = store.get(regen["from_job"])
    if not src or src["status"] != "succeeded":
        raise JobError("SOURCE_JOB_NOT_READY", "the job to regenerate from has not succeeded", False)
    keys = src["result"]["keys"]
    manifest = json.loads(storage.get(keys["music_manifest.json"]))
    stems = {}
    for s in manifest["stems"]:
        data = storage.get(keys[s["file"]])
        stems[s["name"]], _ = sf.read(io.BytesIO(data), dtype="float64")
    if regen["stem"] not in stems:
        raise JobError("STEM_NOT_FOUND", f"stem '{regen['stem']}' does not exist in job {src['job_id']}; "
                                         f"available: {sorted(stems)}")
    return {"manifest": manifest, "stems": stems}


def process(job_id: str, store: JobStore, storage, settings) -> dict:
    job = store.get(job_id)
    if not job:
        return {}
    job_ctx.set(job_id)
    corr_ctx.set(job.get("correlation_id") or "")
    if job["status"] in ("succeeded", "failed"):        # already finished (e.g. duplicate queue entry)
        return job
    job = store.update(job_id, status="running", started_at=job.get("started_at") or now(),
                       heartbeat_at=now(), attempts=job.get("attempts", 0) + 1, stage="starting")
    log.info("job started", extra={"kind": job["kind"]})

    def progress(p: int, stage: str = ""):
        store.update(job_id, progress=int(p), stage=stage, heartbeat_at=now())

    try:
        base = load_base(job, store, storage)
        out = run_job(job_id, job["request"], settings, storage, progress, fault=job.get("fault"), base=base)
        job = store.update(job_id, status="succeeded", progress=100, stage="done", finished_at=now(),
                           result={"keys": out["keys"]}, warnings=out["manifest"]["warnings"],
                           summary={"style": out["manifest"]["plan"]["style"],
                                    "tempo_bpm": out["manifest"]["music"]["tempo_bpm"],
                                    "key": out["manifest"]["music"]["key"],
                                    "measured": {k: out["manifest"]["measured"][k] for k in
                                                 ("duration_s", "lufs", "true_peak_dbtp", "stem_sum_residual_db")},
                                    "timings_s": out["manifest"]["timings_s"],
                                    "cost_usd": out["manifest"]["cost"]["usd"]})
        log.info("job succeeded", extra={"total_s": out["manifest"]["timings_s"]["total_s"]})
    except JobError as exc:
        job = store.update(job_id, status="failed", stage="failed", finished_at=now(),
                           error={"code": exc.code, "message": exc.message, "retryable": exc.retryable,
                                  "details": exc.details})
        log.error("job failed", extra={"code": exc.code, "error": exc.message})
    except Exception as exc:  # unexpected bug: fail clearly, never silently
        job = store.update(job_id, status="failed", stage="failed", finished_at=now(),
                           error={"code": "INTERNAL_ERROR", "message": f"{type(exc).__name__}: {exc}",
                                  "retryable": True, "details": {}})
        log.error("job crashed", extra={"error": str(exc), "trace": traceback.format_exc()[-2000:]})
    send_callback(job, settings)
    return job


def main() -> None:
    settings = get_settings()
    setup_logging(settings.log_level)
    store = JobStore.from_settings(settings)
    storage = make_storage(settings)

    def stop(*_):
        global _stop
        _stop = True
    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    n = store.recover()
    log.info("worker started", extra={"requeued": n, "queue": settings.queue_name})
    while not _stop:
        jid = store.take(settings.worker_poll_s)
        if not jid:
            store.recover()
            continue
        try:
            process(jid, store, storage, settings)
        finally:
            store.done(jid)
            job_ctx.set("")
    log.info("worker stopped")


if __name__ == "__main__":
    main()
