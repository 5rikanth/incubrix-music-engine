"""Measure the three claims REPORT.md makes beyond the batch summary, against any running service.

  python -m scripts.evidence --api https://<host> --token <token> --out results/evidence.json

1. Same request + same seed twice -> identical mix (determinism).
2. Regenerate one stem -> the other stem files are byte-identical, the chosen one changes.
3. Narration ducking -> how far the music dips under speech and how much it recovers in a pause.
"""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import time

import httpx
import numpy as np
import soundfile as sf

REQ = {"prompt": "warm, optimistic acoustic pop for a product launch, builds to an uplifting finish",
       "duration_s": 20.0, "seed": 7}


def wait(c, jid, timeout=300):
    t = time.time()
    while time.time() - t < timeout:
        j = c.get(f"/api/v1/jobs/{jid}").json()
        if j["status"] in ("succeeded", "failed"):
            return j
        time.sleep(1)
    raise TimeoutError(jid)


def submit(c, body, key):
    r = c.post("/api/v1/music/jobs", json=body, headers={"Idempotency-Key": key})
    r.raise_for_status()
    return wait(c, r.json()["job_id"])


def sha(url):
    return hashlib.sha256(httpx.get(url, timeout=120).content).hexdigest()


def speechlike(sr, total=10.0):
    """Two 'phrases' of modulated noise (1-4 s and 6-9 s) with a pause between them."""
    rng = np.random.default_rng(0)
    t = np.arange(int(total * sr)) / sr
    y = rng.normal(0, 0.2, t.size) * (0.5 + 0.5 * np.sin(2 * np.pi * 4 * t))
    y *= ((t > 1) & (t < 4)) | ((t > 6) & (t < 9))
    return y.astype(np.float32)


def rms_db(y, sr, a, b):
    seg = y[int(a * sr):int(b * sr)]
    return 20 * np.log10(np.sqrt(np.mean(seg ** 2)) + 1e-12)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", default="http://localhost:8000")
    ap.add_argument("--token", default="")
    ap.add_argument("--out", default="results/evidence.json")
    a = ap.parse_args()
    tag = hex(int(time.time()))[2:]
    c = httpx.Client(base_url=a.api.rstrip("/"), timeout=60,
                     headers={"Authorization": f"Bearer {a.token}"} if a.token else {})
    out = {}

    j1, j2 = submit(c, REQ, f"ev-{tag}-a"), submit(c, REQ, f"ev-{tag}-b")
    out["determinism"] = {"same_mix_sha256": sha(j1["result"]["files"]["mix.wav"]) == sha(j2["result"]["files"]["mix.wav"])}

    stems = [k for k in j1["result"]["files"] if k.startswith("stems/")]
    r = c.post(f"/api/v1/music/jobs/{j1['job_id']}/regenerate", json={"stem": "drums", "stem_seed": 99})
    r.raise_for_status()
    j3 = wait(c, r.json()["job_id"])
    out["regenerate_drums"] = {s: ("changed" if sha(j1["result"]["files"][s]) != sha(j3["result"]["files"][s])
                                   else "byte-identical") for s in stems}

    sr = 48000
    buf = io.BytesIO()
    sf.write(buf, speechlike(sr), sr, format="WAV")
    up = c.post("/api/v1/uploads", files={"file": ("vo.wav", buf.getvalue(), "audio/wav")})
    up.raise_for_status()
    j4 = submit(c, {**REQ, "duration_s": 10.0, "narration_url": up.json()["narration_url"]}, f"ev-{tag}-d")
    mix, _ = sf.read(io.BytesIO(httpx.get(j4["result"]["files"]["mix.wav"]).content))
    duck, _ = sf.read(io.BytesIO(httpx.get(j4["result"]["files"]["mix_ducked.wav"]).content))
    mono = lambda y: y.mean(axis=1) if y.ndim == 2 else y  # noqa: E731
    mix, duck = mono(mix), mono(duck)
    out["ducking"] = {
        "dip_under_speech_db": round(rms_db(duck, sr, 2.0, 3.5) - rms_db(mix, sr, 2.0, 3.5), 1),
        "change_in_pause_db": round(rms_db(duck, sr, 4.9, 5.3) - rms_db(mix, sr, 4.9, 5.3), 1),
        "change_before_speech_db": round(rms_db(duck, sr, 0.2, 0.6) - rms_db(mix, sr, 0.2, 0.6), 1),
    }
    with open(a.out, "w") as f:
        json.dump(out, f, indent=1)
    print(json.dumps(out, indent=1))


if __name__ == "__main__":
    main()
