"""Integration + end-to-end tests through the HTTP API with an in-process worker."""
import hashlib
import io
import json
import os

import numpy as np
import soundfile as sf
import yaml

from conftest import fetch_wav, run_queue, speechlike
from musicengine import api, audio

REQ = {"prompt": "warm, optimistic acoustic pop for a product launch, builds to an uplifting finish",
       "duration_s": 12.0, "sections": [{"start_s": 0, "mood": "calm intro"}, {"start_s": 4.0, "mood": "build-up"},
                                        {"start_s": 8.0, "mood": "uplifting peak"}], "seed": 42,
       "output": {"formats": ["wav"]}}


def submit(c, body, key=None, headers=None):
    h = dict(headers or {})
    if key:
        h["Idempotency-Key"] = key
    return c.post("/api/v1/music/jobs", json=body, headers=h)


def test_health_ready(env):
    c = env["client"]
    assert c.get("/health").json()["status"] == "ok"
    r = c.get("/ready")
    assert r.status_code == 200 and r.json()["checks"]["redis"] is True


def test_validation_error_format(env):
    r = submit(env["client"], {"prompt": "x", "duration_s": 2})
    assert r.status_code == 422
    e = r.json()["error"]
    assert e["code"] == "VALIDATION_ERROR" and e["retryable"] is False and e["details"]["errors"]


def test_unknown_job_404(env):
    r = env["client"].get("/api/v1/jobs/nope")
    assert r.status_code == 404 and r.json()["error"]["code"] == "NOT_FOUND"


def test_idempotency(env):
    c = env["client"]
    a = submit(c, REQ, "key-1")
    b = submit(c, REQ, "key-1")
    assert a.status_code == b.status_code == 202
    assert a.json()["job_id"] == b.json()["job_id"] and b.json()["idempotent_replay"] is True
    assert env["store"].queue_depth() == 1                  # work enqueued once
    d = submit(c, {**REQ, "seed": 7}, "key-1")
    assert d.status_code == 409 and d.json()["error"]["code"] == "IDEMPOTENCY_KEY_REUSED"


def test_two_jobs_at_once_are_independent(env):
    c = env["client"]
    a = submit(c, REQ, "a").json()["job_id"]
    b = submit(c, {**REQ, "seed": 2}, "b").json()["job_id"]
    assert a != b and env["store"].queue_depth() == 2


def test_auth(env, monkeypatch):
    monkeypatch.setattr(api.settings, "api_token", "s3cret")
    c = env["client"]
    assert submit(c, REQ).status_code == 401
    assert submit(c, REQ, headers={"Authorization": "Bearer s3cret"}).status_code == 202
    assert c.get("/health").status_code == 200


def test_end_to_end_music_job(env):
    c = env["client"]
    jid = submit(c, REQ, "e2e").json()["job_id"]
    assert c.get(f"/api/v1/jobs/{jid}").json()["status"] == "queued"
    run_queue(env)
    j = c.get(f"/api/v1/jobs/{jid}").json()
    assert j["status"] == "succeeded" and j["progress"] == 100, j
    files = j["result"]["files"]
    mix, sr = fetch_wav(env, files["mix.wav"])
    assert sr == 48000 and abs(len(mix) / sr - REQ["duration_s"]) <= 0.05
    manifest = json.loads(env["storage"].get(files["music_manifest.json"].split("/files/")[1]))
    stems = {s["name"]: fetch_wav(env, files[s["file"]])[0] for s in manifest["stems"]}
    gains = {s["name"]: s["gain"] for s in manifest["stems"]}
    assert len(stems) >= 3 and all(len(y) == len(mix) for y in stems.values())
    assert audio.stem_sum_residual_db(stems, gains, mix) < -90          # mix == sum(gain * stem)
    assert abs(audio.lufs(mix, sr) + 16) <= 1.0 and audio.true_peak_db(mix) <= -1.0
    for s, req in zip(manifest["sections"], REQ["sections"]):
        assert abs(s["start_s"] - req["start_s"]) <= 0.5
    assert manifest["rights"]["components"] and manifest["ai_generated"] is True


def test_regenerate_one_stem_keeps_others(env):
    c = env["client"]
    jid = submit(c, REQ, "regen-src").json()["job_id"]
    run_queue(env)
    src = c.get(f"/api/v1/jobs/{jid}").json()["result"]["files"]
    r = c.post(f"/api/v1/music/jobs/{jid}/regenerate", json={"stem": "drums", "stem_seed": 99})
    assert r.status_code == 202
    run_queue(env)
    new = c.get(f"/api/v1/jobs/{r.json()['job_id']}").json()
    assert new["status"] == "succeeded", new
    nf = new["result"]["files"]
    h = lambda url: hashlib.sha256(env["storage"].get(url.split("/files/")[1])).hexdigest()  # noqa: E731
    for stem in ("harmony", "bass", "melody"):
        assert h(src[f"stems/{stem}.wav"]) == h(nf[f"stems/{stem}.wav"]), stem   # bit-identical
    assert h(src["stems/drums.wav"]) != h(nf["stems/drums.wav"])
    bad = c.post(f"/api/v1/music/jobs/{jid}/regenerate", json={"stem": "vocals"})
    assert bad.status_code == 404 and bad.json()["error"]["code"] == "STEM_NOT_FOUND"


def test_ducking_with_uploaded_narration(env):
    c = env["client"]
    sr = 48000
    voice = speechlike(sr)
    buf = io.BytesIO()
    sf.write(buf, voice, sr, format="WAV")
    up = c.post("/api/v1/uploads", files={"file": ("vo.wav", buf.getvalue(), "audio/wav")}).json()
    body = {**REQ, "duration_s": 10.0, "sections": None, "narration_url": up["narration_url"]}
    body = {k: v for k, v in body.items() if v is not None}
    jid = submit(c, body, "duck").json()["job_id"]
    run_queue(env)
    j = c.get(f"/api/v1/jobs/{jid}").json()
    assert j["status"] == "succeeded", j
    mix, _ = fetch_wav(env, j["result"]["files"]["mix.wav"])
    ducked, _ = fetch_wav(env, j["result"]["files"]["mix_ducked.wav"])

    def rms(y, a, b):
        return np.sqrt(np.mean(y[int(a * sr):int(b * sr)] ** 2))
    drop_speech = 20 * np.log10(rms(ducked, 2.5, 3.5) / rms(mix, 2.5, 3.5))
    drop_gap = 20 * np.log10(rms(ducked, 4.9, 5.3) / rms(mix, 4.9, 5.3))
    assert -15 <= drop_speech <= -8, drop_speech       # music drops 8-15 dB under speech
    assert drop_gap > -3, drop_gap                     # and comes back in the gap


def _duck_job(env, voice, sr, key):
    c = env["client"]
    buf = io.BytesIO()
    sf.write(buf, voice, sr, format="WAV")
    up = c.post("/api/v1/uploads", files={"file": ("vo.wav", buf.getvalue(), "audio/wav")}).json()
    body = {k: v for k, v in {**REQ, "duration_s": 10.0, "sections": None,
                              "narration_url": up["narration_url"]}.items() if v is not None}
    jid = submit(c, body, key).json()["job_id"]
    run_queue(env)
    return c.get(f"/api/v1/jobs/{jid}").json()


def test_narration_without_speech_is_reported(env):
    sr = 48000
    j = _duck_job(env, np.zeros(10 * sr, dtype=np.float32), sr, "duck-silent")
    assert j["status"] == "succeeded", j
    assert "NO_SPEECH_DETECTED" in [w["code"] for w in j["warnings"]]


def test_continuous_narration_is_reported(env):
    sr = 48000
    voice = speechlike(sr, pattern=((0.0, 0.2, False), (0.2, 10.0, True)))
    j = _duck_job(env, voice, sr, "duck-continuous")
    assert j["status"] == "succeeded", j
    assert "NARRATION_CONTINUOUS" in [w["code"] for w in j["warnings"]]


def test_render_failure_is_retried_then_reported(env):
    c = env["client"]
    ok = submit(c, REQ, "f1", {"X-Fault-Inject": "render_error_once"}).json()["job_id"]
    bad = submit(c, REQ, "f2", {"X-Fault-Inject": "render_fatal"}).json()["job_id"]
    run_queue(env)
    j1, j2 = c.get(f"/api/v1/jobs/{ok}").json(), c.get(f"/api/v1/jobs/{bad}").json()
    assert j1["status"] == "succeeded" and "RENDER_RETRIED" in {w["code"] for w in j1["warnings"]}
    assert j2["status"] == "failed" and j2["error"]["code"] == "RENDER_FAILED" and j2["error"]["retryable"] is True


def test_planner_provider_failure_falls_back(env, monkeypatch):
    monkeypatch.setattr(env["settings"], "planner_provider", "gemini")
    monkeypatch.setattr(env["settings"], "gemini_api_key", "invalid")
    c = env["client"]
    jid = submit(c, REQ, "pf", {"X-Fault-Inject": "planner_timeout"}).json()["job_id"]
    run_queue(env)
    j = c.get(f"/api/v1/jobs/{jid}").json()
    assert j["status"] == "succeeded" and "PLANNER_FALLBACK" in {w["code"] for w in j["warnings"]}


def test_openapi_file_matches_service():
    path = os.path.join(os.path.dirname(os.path.dirname(__file__)), "openapi.yaml")
    with open(path) as f:
        on_disk = yaml.safe_load(f)
    assert on_disk == json.loads(json.dumps(api.app.openapi())), "run: python -m scripts.export_openapi"
    assert on_disk["openapi"].startswith("3.1")
    assert all(p.startswith("/api/v1/") or p in ("/health", "/ready") for p in on_disk["paths"])


def test_web_ui_is_served_without_token(env, monkeypatch):
    monkeypatch.setattr(api.settings, "api_token", "secret")   # the page itself needs no token; its API calls do
    client = env["client"]
    assert client.post("/api/v1/music/jobs", json={"prompt": "x", "duration_s": 10}).status_code == 401
    r = client.get("/ui")
    assert r.status_code == 200 and "Generate music" in r.text and "/api/v1/music/jobs" in r.text


def _upload_job(env, data, name, ctype, key):
    c = env["client"]
    up = c.post("/api/v1/uploads", files={"file": (name, data, ctype)}).json()
    body = {k: v for k, v in {**REQ, "duration_s": 10.0, "sections": None,
                              "narration_url": up["narration_url"]}.items() if v is not None}
    jid = submit(c, body, key).json()["job_id"]
    run_queue(env)
    return c.get(f"/api/v1/jobs/{jid}").json()


def test_video_file_as_narration_is_decoded(env, tmp_path):
    """MP4 keeps its index at the end; it must be decoded from a file, not a pipe (regression, 19 Nov)."""
    import subprocess
    sr = 48000
    wav = tmp_path / "vo.wav"
    sf.write(wav, speechlike(sr), sr)
    mp4 = tmp_path / "vo.mp4"
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-f", "lavfi", "-i", "color=c=black:s=64x64:d=10",
                    "-i", str(wav), "-shortest", "-c:v", "libx264", "-c:a", "aac", str(mp4)], check=True)
    j = _upload_job(env, mp4.read_bytes(), "vo.mp4", "video/mp4", "duck-mp4")
    assert j["status"] == "succeeded", j
    assert "NO_SPEECH_DETECTED" not in [w["code"] for w in j["warnings"]]


def test_unreadable_narration_fails_clearly(env):
    j = _upload_job(env, b"this is not audio", "vo.wav", "audio/wav", "duck-bad")
    assert j["status"] == "failed" and j["error"]["code"] == "NARRATION_UNREADABLE", j
