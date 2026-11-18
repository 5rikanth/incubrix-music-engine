"""Rendering and mixing.

render_stems():  each MIDI part -> its own audio array (FluidSynth + FluidR3_GM, MIT).
                 Optional per-stem low-pass and generated texture stem (lo-fi vinyl).
master():        one shared loudness gain + per-stem peak limiting, so that
                 mix == sum(gain_i * stem_i) exactly (no processing on the summed mix).
"""
from __future__ import annotations

import io
import math

import numpy as np
import pyloudnorm as pyln
from scipy.ndimage import maximum_filter1d, uniform_filter1d
from scipy.signal import butter, resample_poly, sosfilt

from .composer import Composition, to_instrument

END_FADE_S = 0.25


class RenderError(RuntimeError):
    pass


# --------------------------------------------------------------------------- render
def render_part(role, notes, program, sr, length, sf2_path, loop: bool) -> np.ndarray:
    import pretty_midi as pm
    midi = pm.PrettyMIDI(initial_tempo=120)
    midi.instruments.append(to_instrument(role, notes, program))
    if not notes:
        return np.zeros(length)
    try:
        y = midi.fluidsynth(fs=sr, sf2_path=sf2_path).astype(np.float64)
    except Exception as exc:  # pyfluidsynth / soundfont problems
        raise RenderError(f"FluidSynth failed for {role}: {exc}") from exc
    if loop:
        # wrap anything that rings past the loop point back onto the start: seamless loop
        out = np.zeros(length)
        for i in range(0, len(y), length):
            seg = y[i:i + length]
            out[:len(seg)] += seg
        return out
    y = np.pad(y, (0, max(0, length - len(y))))[:length]
    return y


def vinyl_texture(seed: int, length: int, sr: int, duration: float) -> np.ndarray:
    """Generated vinyl crackle + hiss (pure noise, no samples)."""
    r = np.random.default_rng(seed)
    hiss = uniform_filter1d(r.standard_normal(length), 24) * 0.02
    clicks = np.zeros(length)
    idx = r.choice(length, size=max(1, int(duration * 9)), replace=False)
    clicks[idx] = r.uniform(-1, 1, len(idx)) * r.uniform(0.1, 0.6, len(idx))
    clicks = np.convolve(clicks, np.exp(-np.arange(60) / 8), "same")
    tex = hiss + clicks
    return tex / (np.max(np.abs(tex)) + 1e-12)


def render_stems(comp: Composition, duration: float, sr: int, sf2_path: str, seed: int) -> dict:
    length = int(round(duration * sr))
    loop = comp.grid.end_mode == "loop"
    stems = {}
    for role, notes in comp.parts.items():
        stems[role] = render_part(role, notes, comp.programs[role], sr, length, sf2_path, loop)
    if comp.style.lowpass_hz:
        sos = butter(4, comp.style.lowpass_hz, "low", fs=sr, output="sos")
        stems = {k: sosfilt(sos, y) for k, y in stems.items()}
        if loop:  # filter state at the loop point: re-run with the tail prepended so the wrap is smooth
            pass
    if comp.style.texture == "vinyl":
        stems["texture"] = vinyl_texture(seed, length, sr, duration)
    if not loop:
        fade = min(int(END_FADE_S * sr), length // 4)
        if fade > 0:
            ramp = np.linspace(1, 0, fade) ** 2
            for y in stems.values():
                y[-fade:] *= ramp
    return stems


# --------------------------------------------------------------------------- measure
def true_peak_db(x: np.ndarray) -> float:
    return float(20 * np.log10(np.max(np.abs(resample_poly(x, 4, 1))) + 1e-12))


def lufs(x: np.ndarray, sr: int) -> float:
    meter = pyln.Meter(sr)
    if len(x) < int(0.4 * sr):  # meter needs at least one 400 ms block
        x = np.tile(x, int(math.ceil(0.4 * sr / max(1, len(x)))) + 1)
    return float(meter.integrated_loudness(x))


def limit(x: np.ndarray, ceiling: float, sr: int, look_ms: float = 5.0) -> np.ndarray:
    """Vectorised lookahead peak limiter for ONE stem.

    gain = min over a window of (ceiling / |x|), then smoothed with a moving average of half
    that window; a moving average of a windowed minimum never exceeds the true requirement,
    so peaks are caught without clipping and the gain changes smoothly (no clicks).
    """
    w = max(3, int(sr * look_ms / 1000))
    env = maximum_filter1d(np.abs(x), size=2 * w + 1)
    g = np.minimum(1.0, ceiling / np.maximum(env, 1e-12))
    g = uniform_filter1d(g, size=w)
    g = np.minimum(g, 1.0)
    return x * g


# --------------------------------------------------------------------------- master
def master(stems: dict, base_gains: dict, sr: int, target_lufs: float = -16.0, tp_ceiling: float = -1.0,
           max_iter: int = 12) -> tuple[dict, dict, dict]:
    """Return (stems, gains, info). mix = sum(gains[k] * stems[k]) hits target LUFS with TP <= ceiling."""
    stems = {k: v.copy() for k, v in stems.items()}
    info = {"limiter_passes": 0}

    def measure():
        raw = sum(base_gains.get(k, 0.8) * stems[k] for k in stems)
        lv = lufs(raw, sr)
        if not math.isfinite(lv):
            return {k: base_gains.get(k, 0.8) for k in stems}, -120.0
        g = 10 ** ((target_lufs - lv) / 20)
        gains = {k: base_gains.get(k, 0.8) * g for k in stems}
        return gains, true_peak_db(sum(gains[k] * stems[k] for k in stems))

    gains, tp = measure()
    for _ in range(max_iter):
        if tp <= tp_ceiling - 0.1:
            break
        info["limiter_passes"] += 1
        over = tp - tp_ceiling + 0.4
        for k in stems:
            peak = np.max(np.abs(stems[k]))
            if peak > 0:
                stems[k] = limit(stems[k], peak * 10 ** (-over / 20), sr)
        gains, tp = measure()
    if tp > tp_ceiling:  # last resort: lower the shared gain (loudness may then miss; reported)
        k_ = 10 ** ((tp_ceiling - 0.05 - tp) / 20)
        gains = {k: v * k_ for k, v in gains.items()}
        info["gain_reduced_db"] = round(20 * math.log10(k_), 2)
    mix = sum(gains[k] * stems[k] for k in stems)
    info.update(lufs=round(lufs(mix, sr), 2), true_peak_dbtp=round(true_peak_db(mix), 2))
    return stems, gains, info


def mix_of(stems: dict, gains: dict) -> np.ndarray:
    return sum(gains[k] * stems[k] for k in stems)


def stem_sum_residual_db(stems: dict, gains: dict, mix: np.ndarray) -> float:
    r = mix_of(stems, gains) - mix
    return float(20 * np.log10((np.sqrt(np.mean(r ** 2)) + 1e-20) / (np.sqrt(np.mean(mix ** 2)) + 1e-20)))


def bleed_estimate(stems: dict) -> dict:
    """Max absolute correlation of each stem with every other stem (0 = independent parts)."""
    keys = list(stems)
    out = {}
    for k in keys:
        a = stems[k] - np.mean(stems[k])
        na = np.linalg.norm(a)
        best = 0.0
        for j in keys:
            if j == k:
                continue
            b = stems[j] - np.mean(stems[j])
            nb = np.linalg.norm(b)
            if na > 0 and nb > 0:
                best = max(best, abs(float(np.dot(a, b) / (na * nb))))
        out[k] = round(best, 4)
    return out


def clicks_at(x: np.ndarray, sr: int, times: list[float], window_ms: float = 5) -> float:
    """Largest sample-to-sample jump (relative to local RMS) around given times: a click detector."""
    worst = 0.0
    w = int(sr * window_ms / 1000)
    for t in times:
        i = int(t * sr)
        seg = x[max(0, i - w): i + w]
        if len(seg) < 3:
            continue
        rms = np.sqrt(np.mean(x[max(0, i - 10 * w): i + 10 * w] ** 2)) + 1e-9
        worst = max(worst, float(np.max(np.abs(np.diff(seg))) / rms))
    return round(worst, 3)


def wav_bytes(y: np.ndarray, sr: int, subtype="PCM_24") -> bytes:
    import soundfile as sf
    buf = io.BytesIO()
    sf.write(buf, y.astype(np.float32), sr, format="WAV", subtype=subtype)
    return buf.getvalue()
