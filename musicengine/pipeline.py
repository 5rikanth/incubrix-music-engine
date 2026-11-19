"""One job, end to end: request -> plan -> MIDI parts -> stems -> mix -> (ducked mix) -> files + manifest.

Every number in the manifest is measured from the files that were actually written.
"""
from __future__ import annotations

import io
import json
import logging
import math
import subprocess
import time
from datetime import datetime, timezone

import httpx
import numpy as np
import pretty_midi as pm
import soundfile as sf

from . import audio
from .composer import ROLES, compose, energy_at
from .ducking import decode_audio, duck
from .planner import make_plan
from .styles import STYLES

log = logging.getLogger("musicengine.pipeline")
STEM_PEAK_DBFS = -1.0


class JobError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, details: dict | None = None):
        super().__init__(message)
        self.code, self.message, self.retryable, self.details = code, message, retryable, details or {}


RIGHTS = [
    {"component": "Composition engine (this repository)", "role": "writes all notes from seeded random motifs over "
     "generic chord progressions", "licence": "candidate's own code", "url": ""},
    {"component": "FluidR3_GM soundfont", "role": "instrument sounds", "licence": "MIT",
     "url": "https://github.com/FluidSynth/fluidsynth/wiki/SoundFont"},
    {"component": "FluidSynth", "role": "software synthesiser (dynamically linked library)", "licence": "LGPL-2.1",
     "url": "https://github.com/FluidSynth/fluidsynth/blob/master/LICENSE"},
    {"component": "pretty_midi", "role": "MIDI handling", "licence": "MIT",
     "url": "https://github.com/craffel/pretty-midi/blob/main/LICENSE.txt"},
    {"component": "pyloudnorm", "role": "ITU-R BS.1770 loudness meter", "licence": "MIT",
     "url": "https://github.com/csteinmetz1/pyloudnorm/blob/master/LICENSE"},
    {"component": "FFmpeg (Debian package) with LAME",
     "role": "MP3 encoding and narration decoding, run as a separate command-line program (not linked)",
     "licence": "GPL-2.0+ build of FFmpeg; LAME is LGPL-2.0; neither licence applies to the audio it produces",
     "url": "https://ffmpeg.org/legal.html"},
]
PLANNER_TERMS = {
    "gemini": "https://ai.google.dev/gemini-api/terms",
    "openai": "https://openai.com/policies/business-terms/",
}


def _wav_roundtrip(y: np.ndarray, sr: int) -> tuple[bytes, np.ndarray]:
    data = audio.wav_bytes(y, sr)
    back, _ = sf.read(io.BytesIO(data), dtype="float64")
    return data, back


def _mp3(wav: bytes) -> bytes:
    p = subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", "pipe:0", "-codec:a", "libmp3lame",
                        "-b:a", "192k", "-f", "mp3", "pipe:1"], input=wav, capture_output=True, timeout=120)
    if p.returncode:
        raise JobError("ENCODE_FAILED", f"MP3 encoding failed: {p.stderr.decode(errors='ignore')[:200]}", True)
    return p.stdout


def fetch_narration(url: str, settings, storage) -> bytes:
    if url.startswith("upload://"):
        return storage.get(url[len("upload://"):])
    if not url.startswith(("http://", "https://")):
        raise JobError("NARRATION_URL_INVALID", "narration_url must be http(s) or an upload:// reference")
    try:
        with httpx.stream("GET", url, timeout=settings.narration_timeout_s, follow_redirects=True) as r:
            r.raise_for_status()
            buf = bytearray()
            for chunk in r.iter_bytes():
                buf.extend(chunk)
                if len(buf) > settings.narration_max_bytes:
                    raise JobError("NARRATION_TOO_LARGE", f"narration is larger than {settings.narration_max_bytes} bytes")
            return bytes(buf)
    except JobError:
        raise
    except httpx.HTTPError as exc:
        raise JobError("NARRATION_FETCH_FAILED", f"could not download narration: {exc}", retryable=True) from exc


def run_job(job_id: str, req: dict, settings, storage, progress=lambda p, msg="": None,
            fault: str | None = None, base: dict | None = None) -> dict:
    """Run one music job. `base` = {"manifest", "stems"} of a previous job when regenerating one stem."""
    t_start = time.perf_counter()
    timings = {}
    sr = int(req.get("output", {}).get("sample_rate") or settings.default_sample_rate)
    target = float(req.get("output", {}).get("target_lufs", settings.default_target_lufs))
    formats = req.get("output", {}).get("formats") or ["wav", "mp3"]
    duration = float(req["duration_s"])
    n = int(round(duration * sr))

    # 1. plan
    progress(5, "planning")
    t = time.perf_counter()
    plan = make_plan(req, settings, fault)
    timings["plan_s"] = time.perf_counter() - t

    # 2. compose (all parts on one tempo/bar grid)
    progress(15, "composing")
    t = time.perf_counter()
    comp = compose(plan)
    timings["compose_s"] = time.perf_counter() - t
    style = comp.style

    # 3. render each part on its own (retry once on a renderer failure)
    progress(25, "rendering stems")
    t = time.perf_counter()
    regen_role = (req.get("regenerate") or {}).get("stem")
    stems = None
    for attempt in range(1, settings.max_attempts + 1):
        try:
            if fault == "render_fatal" or (fault == "render_error_once" and attempt == 1):
                raise audio.RenderError(f"injected fault: renderer crashed (attempt {attempt})")
            if base and regen_role:
                only = {regen_role: comp.parts[regen_role]}
                tmp = type(comp)(only, {regen_role: comp.programs[regen_role]}, comp.grid, comp.sections, style)
                stems = audio.render_stems(tmp, duration, sr, settings.soundfont_path, plan.seed)
            else:
                stems = audio.render_stems(comp, duration, sr, settings.soundfont_path, plan.seed)
            if attempt > 1:
                plan.warnings.append({"code": "RENDER_RETRIED",
                                      "message": f"Renderer failed on attempt 1 and succeeded on attempt {attempt}."})
            break
        except audio.RenderError as exc:
            log.warning("render attempt failed", extra={"attempt": attempt, "error": str(exc)})
            if attempt == settings.max_attempts:
                raise JobError("RENDER_FAILED", f"Audio rendering failed after {attempt} attempts: {exc}",
                               retryable=True) from exc
    timings["render_s"] = time.perf_counter() - t

    # 4. loudness + peaks; mix is the exact sum of gain * stem
    progress(65, "mixing")
    t = time.perf_counter()
    if base and regen_role:
        stems, gains, minfo = _regenerate(base, stems, regen_role, style, sr, target, settings)
    else:
        stems, gains, minfo = audio.master(stems, style.stem_gains, sr, target, settings.true_peak_ceiling_dbtp)
        # store each stem normalised to -1 dBFS peak; fold the scale into its gain
        for k in list(stems):
            peak = float(np.max(np.abs(stems[k]))) or 1.0
            sc = 10 ** (STEM_PEAK_DBFS / 20) / peak
            stems[k] = stems[k] * sc
            gains[k] = gains[k] / sc
    timings["master_s"] = time.perf_counter() - t

    # 5. write files (measure what is written, not what was intended)
    progress(80, "encoding")
    t = time.perf_counter()
    files, stem_back = {}, {}
    for k, y in stems.items():
        data, back = _wav_roundtrip(y, sr)
        stem_back[k] = back
        files[f"stems/{k}.wav"] = (data, "audio/wav")
    mix = audio.mix_of(stem_back, gains)
    if np.max(np.abs(mix)) >= 1.0:
        raise JobError("CLIPPING_DETECTED", "mix would clip after encoding", retryable=False)
    mix_data, mix_back = _wav_roundtrip(mix, sr)
    files["mix.wav"] = (mix_data, "audio/wav")
    if "mp3" in formats:
        files["mix.mp3"] = (_mp3(mix_data), "audio/mpeg")

    # 6. optional ducking under narration
    ducking = None
    if req.get("narration_url"):
        progress(85, "ducking under narration")
        td = time.perf_counter()
        try:
            voice = decode_audio(fetch_narration(req["narration_url"], settings, storage), sr)
        except ValueError as exc:
            raise JobError("NARRATION_UNREADABLE", f"the narration file could not be read as audio: {exc}",
                           retryable=False) from exc
        ducked, ducking = duck(mix_back, voice, sr, settings.duck_db)
        dd, _ = _wav_roundtrip(ducked, sr)
        files["mix_ducked.wav"] = (dd, "audio/wav")
        if not ducking["speech_detected"]:
            plan.warnings.append({"code": "NO_SPEECH_DETECTED",
                                  "message": "No speech was found in the narration; mix_ducked.wav equals the mix."})
        elif ducking["speech_fraction"] > 0.9:
            plan.warnings.append({"code": "NARRATION_CONTINUOUS",
                                  "message": "Speech covers almost the whole narration; the music stays ducked "
                                             "most of the time."})
        timings["duck_s"] = time.perf_counter() - td

    # 7. measurements
    sec_times = [s.start_s for s in comp.sections if s.start_s > 0]
    measured = {
        "duration_s": len(mix_back) / sr,
        "length_error_s": abs(len(mix_back) / sr - duration),
        "stem_lengths_ok": all(len(v) == len(mix_back) for v in stem_back.values()),
        "lufs": round(audio.lufs(mix_back, sr), 2),
        "true_peak_dbtp": round(audio.true_peak_db(mix_back), 2),
        "stem_sum_residual_db": round(audio.stem_sum_residual_db(stem_back, gains, mix_back), 1),
        "bleed_estimate": audio.bleed_estimate(stem_back),
        "click_score_at_sections": audio.clicks_at(mix_back, sr, sec_times),
        "click_score_at_loop_point": (audio.clicks_at(np.concatenate([mix_back[-sr:], mix_back[:sr]]), sr, [1.0])
                                      if comp.grid.end_mode == "loop" else None),
    }
    if abs(measured["lufs"] - target) > 1.0:
        plan.warnings.append({"code": "LOUDNESS_OFF_TARGET",
                              "message": f"Measured {measured['lufs']} LUFS vs target {target} (more than 1 LU)."})

    # 8. manifest
    timings["total_s"] = time.perf_counter() - t_start
    manifest = build_manifest(job_id, req, plan, comp, gains, measured, ducking, timings, settings, sr, files)
    files["music_manifest.json"] = (json.dumps(manifest, indent=1).encode(), "application/json")
    files["composition.mid"] = (_midi_bytes(comp), "audio/midi")

    progress(92, "uploading")
    keys = {}
    for name, (data, ctype) in files.items():
        keys[name] = storage.put(f"jobs/{job_id}/{name}", data, ctype)
    manifest_out = dict(manifest, files={k: v for k, v in keys.items()})
    storage.put(f"jobs/{job_id}/music_manifest.json", json.dumps(manifest_out, indent=1).encode(), "application/json")
    timings["upload_s"] = time.perf_counter() - t
    return {"keys": keys, "manifest": manifest_out}


def _regenerate(base: dict, new_stems: dict, role: str, style, sr: int, target: float, settings):
    """Keep every other stem file and its gain; fit the new stem to the old one's level."""
    old_manifest = base["manifest"]
    old = base["stems"]                       # name -> array (as stored, -1 dBFS peak)
    gains = {s["name"]: s["gain"] for s in old_manifest["stems"]}
    new = new_stems[role]
    peak = float(np.max(np.abs(new))) or 1.0
    new = new * (10 ** (STEM_PEAK_DBFS / 20) / peak)
    old_rms = np.sqrt(np.mean((gains[role] * old[role]) ** 2)) + 1e-12
    gains[role] = float(old_rms / (np.sqrt(np.mean(new ** 2)) + 1e-12))
    stems = dict(old)
    stems[role] = new
    info = {"regenerated_stem": role}
    for _ in range(8):  # only the NEW stem is ever limited
        mix = audio.mix_of(stems, gains)
        lv = audio.lufs(mix, sr)
        shared = 10 ** ((target - lv) / 20)
        g2 = {k: v * shared for k, v in gains.items()}
        tp = audio.true_peak_db(audio.mix_of(stems, g2))
        if tp <= settings.true_peak_ceiling_dbtp - 0.1:
            gains = g2
            break
        stems[role] = audio.limit(stems[role], 10 ** (-(tp - settings.true_peak_ceiling_dbtp + 0.4) / 20)
                                  * np.max(np.abs(stems[role])), sr)
    else:
        gains = g2
    return stems, gains, info


def _midi_bytes(comp) -> bytes:
    from .composer import to_instrument
    m = pm.PrettyMIDI(initial_tempo=comp.grid.bpm)
    for role, notes in comp.parts.items():
        m.instruments.append(to_instrument(role, notes, comp.programs[role]))
    buf = io.BytesIO()
    m.write(buf)
    return buf.getvalue()


def build_manifest(job_id, req, plan, comp, gains, measured, ducking, timings, settings, sr, files) -> dict:
    from .theory import key_name
    g = comp.grid
    d = plan.duration_s
    prov = getattr(plan, "planner", {"provider": "rules"})
    compute_cost = timings["total_s"] / 3600 * settings.compute_cost_per_hour_usd
    planner_cost = settings.planner_cost_per_call_usd if prov.get("provider") in ("gemini", "openai") \
        and not prov.get("fallback") else 0.0
    sections = []
    for i, s in enumerate(comp.sections):
        active = [r for r, notes in comp.parts.items()
                  if any(abs(st - s.start_s) < 1e-6 or (s.start_s <= st < (comp.sections[i + 1].start_s
                         if i + 1 < len(comp.sections) else d)) for (_, st, _, _) in notes)]
        sections.append({"mood": s.mood, "energy": s.energy, "requested_start_s": s.requested_start_s,
                         "start_s": round(s.start_s, 4),
                         "snap_error_s": round(abs(s.start_s - (s.requested_start_s or 0.0)), 4),
                         "on_beat": True, "active_stems": active})
    rights = list(RIGHTS)
    if prov.get("provider") in PLANNER_TERMS:
        rights.append({"component": f"{prov['provider']} API ({prov.get('model')})",
                       "role": "reads the prompt and returns planning hints only (no audio, no notes)",
                       "licence": "provider terms: output owned by the customer", "url": PLANNER_TERMS[prov['provider']]})
    stems = []
    for k, gain in gains.items():
        prog = comp.programs.get(k)
        stems.append({
            "name": k, "file": f"stems/{k}.wav", "gain": gain, "gain_db": round(20 * math.log10(gain), 3),
            "instrument": ("drum kit (GM channel 10)" if k == "drums" else
                           "generated vinyl crackle/hiss" if k == "texture" else pm.program_to_instrument_name(prog)),
            "gm_program": prog,
            "produced_by": ("seeded noise generator (no samples)" if k == "texture" else
                            "MIDI part written by the composer, rendered on its own with FluidSynth + FluidR3_GM"),
            "stem_seed": plan.stem_seeds.get(k, 0),
        })
    return {
        "schema_version": "1.0",
        "job_id": job_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "engine": {"name": "incubrix-music-engine", "version": settings.app_version, "approach": "symbolic (MIDI) "
                   "composition rendered per instrument"},
        "ai_generated": True,
        "label": "AI-generated music (algorithmic composition)",
        "request": {k: v for k, v in req.items() if k not in ("callback_url",)},
        "seed": plan.seed,
        "plan": {"style": plan.style, "style_description": STYLES[plan.style].description,
                 "language": getattr(plan, "language", "en"), "planner": prov},
        "music": {"tempo_bpm": round(g.bpm, 4), "time_signature": "4/4",
                  "key": key_name(plan.tonic_pc, plan.scale), "scale": plan.scale,
                  "bar_duration_s": round(g.bar_s, 6), "beat_duration_s": round(g.beat_s, 6),
                  "end_mode": g.end_mode, "final_hit_s": None if g.final_hit_s is None else round(g.final_hit_s, 4),
                  "loopable": g.end_mode == "loop",
                  "beat_times_s": g.beat_times(d), "bar_times_s": g.bar_times(d)},
        "sections": sections,
        "stems": stems,
        "mix": {"file": "mix.wav", "formula": "mix = sum(gain_i * stem_i) over all stems, sample by sample",
                "sample_rate": sr, "target_lufs": float(req.get("output", {}).get("target_lufs", -16.0)),
                "true_peak_ceiling_dbtp": settings.true_peak_ceiling_dbtp},
        "measured": measured,
        "ducking": ducking,
        "warnings": plan.warnings,
        "timings_s": {k: round(v, 3) for k, v in timings.items()},
        "cost": {"usd": round(compute_cost + planner_cost, 6), "compute_usd": round(compute_cost, 6),
                 "planner_usd": planner_cost, "model": "compute_cost_per_hour_usd x job time + planner call"},
        "rights": {"output_licence": "Original composition generated for the customer; free for commercial use. "
                                     "No samples, loops or recordings of existing music are used.",
                   "components": rights},
    }
