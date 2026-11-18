"""Batch runner: send every test input to the API and collect all results in one folder.

Usage:
  python -m musicengine.batch --input tests/cases --out results/ --api http://localhost:8000 [--token T]

--input is a folder of *.json request files, or one .json/.jsonl file (a list or one request per line).
For each case it writes <out>/<case>/request.json, status.json, every result file, and a summary row in
<out>/summary.csv + <out>/summary.json. Failed and rejected cases are kept, not skipped.
"""
from __future__ import annotations

import argparse
import csv
import json
import time
import uuid
from pathlib import Path

import httpx


def load_cases(path: Path) -> list[tuple[str, dict]]:
    if path.is_dir():
        return [(p.stem, json.loads(p.read_text())) for p in sorted(path.glob("*.json"))]
    text = path.read_text()
    if path.suffix == ".jsonl":
        return [(f"case_{i:03d}", json.loads(l)) for i, l in enumerate(text.splitlines()) if l.strip()]
    data = json.loads(text)
    data = data if isinstance(data, list) else [data]
    return [(d.pop("_name", f"case_{i:03d}"), d) for i, d in enumerate(data)]


def run(args) -> int:
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    headers = {"Authorization": f"Bearer {args.token}"} if args.token else {}
    client = httpx.Client(base_url=args.api.rstrip("/"), headers=headers, timeout=60)
    cases = load_cases(Path(args.input))
    pending, rows = {}, []
    for name, req in cases:
        d = out / name
        d.mkdir(exist_ok=True)
        (d / "request.json").write_text(json.dumps(req, indent=1))
        extra = req.pop("_headers", {})
        for _ in range(6):  # respect the service's rate limit: wait Retry-After and try again
            r = client.post("/api/v1/music/jobs", json=req,
                            headers={"Idempotency-Key": f"batch-{args.run_id}-{name}", **extra})
            if r.status_code != 429:
                break
            wait = int(r.headers.get("Retry-After", "10"))
            print(f"[{name}] rate limited, waiting {wait}s")
            time.sleep(wait + 1)
        if r.status_code != 202:
            (d / "status.json").write_text(json.dumps(r.json(), indent=1))
            rows.append({"case": name, "status": f"rejected {r.status_code}",
                         "error": r.json().get("error", {}).get("code")})
            print(f"[{name}] rejected: {r.status_code} {r.text[:120]}")
            continue
        pending[name] = r.json()["job_id"]
        print(f"[{name}] queued {pending[name]}")
    t0 = time.time()
    while pending and time.time() - t0 < args.timeout:
        for name, jid in list(pending.items()):
            j = client.get(f"/api/v1/jobs/{jid}").json()
            if j["status"] not in ("succeeded", "failed"):
                continue
            d = out / name
            (d / "status.json").write_text(json.dumps(j, indent=1))
            row = {"case": name, "job_id": jid, "status": j["status"],
                   "warnings": ";".join(w["code"] for w in j.get("warnings", [])),
                   "error": (j.get("error") or {}).get("code")}
            if j["status"] == "succeeded":
                for fname, url in j["result"]["files"].items():
                    if args.skip_audio and fname.endswith((".wav", ".mp3")) and fname != "mix.wav":
                        continue
                    dest = d / fname
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(httpx.get(url, timeout=120).content)
                m = json.loads((d / "music_manifest.json").read_text())
                row.update({"style": m["plan"]["style"], "bpm": m["music"]["tempo_bpm"], "key": m["music"]["key"],
                            "requested_s": m["request"]["duration_s"], **{k: m["measured"][k] for k in (
                                "duration_s", "length_error_s", "lufs", "true_peak_dbtp", "stem_sum_residual_db")},
                            "stems": len(m["stems"]), "total_s": m["timings_s"]["total_s"],
                            "cost_usd": m["cost"]["usd"]})
            rows.append(row)
            print(f"[{name}] {j['status']} {row.get('error') or ''}")
            del pending[name]
        time.sleep(1)
    for name, jid in pending.items():
        rows.append({"case": name, "job_id": jid, "status": "timeout"})
    (out / "summary.json").write_text(json.dumps(rows, indent=1))
    keys = sorted({k for r in rows for k in r}, key=lambda k: (k != "case", k))
    with open(out / "summary.csv", "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)
    print(f"done: {len(rows)} cases -> {out}/summary.csv")
    return 0 if all(r["status"] == "succeeded" for r in rows) else 1


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--input", required=True)
    ap.add_argument("--out", required=True)
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--timeout", type=float, default=1800)
    ap.add_argument("--skip-audio", action="store_true", help="download only mix.wav + manifest")
    ap.add_argument("--run-id", default=uuid.uuid4().hex[:8])
    raise SystemExit(run(ap.parse_args()))


if __name__ == "__main__":
    main()
