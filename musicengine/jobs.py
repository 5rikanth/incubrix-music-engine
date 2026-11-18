"""Job state and queue in Redis.

job:<id>        JSON document with status, progress, request, result, error
idem:<key>      Idempotency-Key -> {job_id, request_hash}   (SET NX, so two identical POSTs race safely)
<queue>         list of job ids waiting
<queue>:processing   list of job ids a worker has taken (moved back on worker restart)
"""
from __future__ import annotations

import hashlib
import json
import uuid
from datetime import datetime, timezone

import redis


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def request_hash(body: dict) -> str:
    return hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()


class IdempotencyConflict(Exception):
    pass


class JobStore:
    def __init__(self, r: redis.Redis, settings):
        self.r, self.s = r, settings
        self.q = settings.queue_name
        self.processing = f"{self.q}:processing"

    @classmethod
    def from_settings(cls, settings):
        return cls(redis.Redis.from_url(settings.redis_url, decode_responses=True), settings)

    # ---------------------------------------------------------------- create
    def create(self, kind: str, request: dict, idem_key: str | None, extra: dict | None = None) -> tuple[dict, bool]:
        """Create and enqueue a job. Returns (job, replayed). Same key + same body -> same job, no new work."""
        h = request_hash({"kind": kind, **request})
        job_id = uuid.uuid4().hex
        if idem_key:
            k = f"idem:{idem_key}"
            claimed = self.r.set(k, json.dumps({"job_id": job_id, "hash": h}), nx=True, ex=self.s.job_ttl_s)
            if not claimed:
                prev = json.loads(self.r.get(k) or "{}")
                if prev.get("hash") != h:
                    raise IdempotencyConflict(prev.get("job_id"))
                job = self.get(prev["job_id"])
                if job:
                    return job, True
                # extremely unlikely: key claimed but job not written yet by the other request
                import time
                for _ in range(20):
                    time.sleep(0.05)
                    job = self.get(prev["job_id"])
                    if job:
                        return job, True
        job = {"job_id": job_id, "kind": kind, "status": "queued", "progress": 0, "stage": "queued",
               "created_at": now(), "started_at": None, "finished_at": None, "attempts": 0, "request": request,
               "result": None, "error": None, "warnings": [], "idempotency_key": idem_key, **(extra or {})}
        self.save(job)
        self.r.lpush(self.q, job_id)
        return job, False

    # ---------------------------------------------------------------- read/write
    def get(self, job_id: str) -> dict | None:
        raw = self.r.get(f"job:{job_id}")
        return json.loads(raw) if raw else None

    def save(self, job: dict) -> None:
        self.r.set(f"job:{job['job_id']}", json.dumps(job, default=str), ex=self.s.job_ttl_s)

    def update(self, job_id: str, **fields) -> dict:
        job = self.get(job_id) or {}
        job.update(fields)
        self.save(job)
        return job

    # ---------------------------------------------------------------- queue
    def take(self, timeout: float) -> str | None:
        """Atomically move the next job id to the processing list."""
        return self.r.blmove(self.q, self.processing, timeout, "RIGHT", "LEFT")

    def done(self, job_id: str) -> None:
        self.r.lrem(self.processing, 0, job_id)

    def recover(self, stale_s: float = 300) -> int:
        """Jobs left in 'processing' by a crashed worker (no heartbeat for stale_s) go back to the queue.

        Live jobs keep a fresh heartbeat, so other running workers are never disturbed.
        """
        n = 0
        for jid in self.r.lrange(self.processing, 0, -1):
            job = self.get(jid)
            hb = (job or {}).get("heartbeat_at") or (job or {}).get("started_at")
            age = (datetime.now(timezone.utc) - datetime.fromisoformat(hb)).total_seconds() if hb else 1e9
            if job and job["status"] in ("queued", "running") and age > stale_s:
                if self.r.lrem(self.processing, 1, jid):
                    self.update(jid, status="queued", stage="requeued after worker crash")
                    self.r.rpush(self.q, jid)
                    n += 1
            elif not job:
                self.r.lrem(self.processing, 1, jid)
        return n

    def queue_depth(self) -> int:
        return int(self.r.llen(self.q))
