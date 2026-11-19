"""Voiceover ducking: lower the music under speech, bring it back smoothly in gaps.

Speech detection is a simple, explainable energy detector (no ML model, no licence
question): 10 ms frames, adaptive threshold above the noise floor, short gaps
bridged and very short blips ignored. The gain curve has a short look-ahead so the
music is already down when speech starts, a fast attack and a slow release, which
avoids audible "pumping".
"""
from __future__ import annotations

import subprocess

import numpy as np

HOP_S = 0.010


def decode_audio(data: bytes, sr: int) -> np.ndarray:
    """Decode any audio or video file (wav/mp3/flac/mp4/mov/...) to mono float at sr using ffmpeg.

    The bytes go through a temporary file, not a pipe: MP4/MOV keep their index (moov atom) at the end of the
    file, and ffmpeg cannot read those from a non-seekable pipe (it returns no samples without an error).
    """
    import os
    import tempfile
    fd, path = tempfile.mkstemp(prefix="narration-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        proc = subprocess.run(
            ["ffmpeg", "-hide_banner", "-loglevel", "error", "-i", path, "-vn", "-ac", "1", "-ar", str(sr),
             "-f", "f32le", "pipe:1"],
            capture_output=True, timeout=120, check=True)
    except FileNotFoundError as exc:
        raise ValueError("ffmpeg is not installed") from exc
    except subprocess.CalledProcessError as exc:
        raise ValueError(f"narration could not be decoded: {exc.stderr.decode(errors='ignore')[:200]}") from exc
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    audio = np.frombuffer(proc.stdout, dtype=np.float32).astype(np.float64)
    if audio.size == 0:
        raise ValueError("narration has no audio track")
    return audio


def detect_speech(voice: np.ndarray, sr: int, min_speech_s=0.12, bridge_s=0.30) -> np.ndarray:
    """Boolean speech mask on a 10 ms frame grid."""
    hop = int(sr * HOP_S)
    n = max(1, len(voice) // hop)
    frames = voice[: n * hop].reshape(n, hop)
    rms_db = 20 * np.log10(np.sqrt(np.mean(frames ** 2, axis=1)) + 1e-9)
    floor = np.percentile(rms_db, 10)
    peak = np.percentile(rms_db, 99)
    if peak - floor < 10:          # nothing stands out from the floor: treat as no speech
        return np.zeros(n, dtype=bool)
    thr = max(floor + 10, peak - 35)
    mask = rms_db > thr
    # bridge short gaps (between words), then drop very short blips (clicks, breaths)
    gap = int(bridge_s / HOP_S)
    idx = np.flatnonzero(mask)
    if len(idx):
        for a, b in zip(idx[:-1], idx[1:]):
            if 1 < b - a <= gap:
                mask[a:b] = True
    out = mask.copy()
    i = 0
    while i < n:
        if mask[i]:
            j = i
            while j < n and mask[j]:
                j += 1
            if (j - i) * HOP_S < min_speech_s:
                out[i:j] = False
            i = j
        else:
            i += 1
    return out


def gain_curve(mask: np.ndarray, duck_db: float, lookahead_s=0.08, attack_s=0.06, release_s=0.40) -> np.ndarray:
    """Per-frame gain in dB (0 = full music, duck_db under speech), smoothed."""
    n = len(mask)
    target = np.where(mask, duck_db, 0.0)
    la = int(lookahead_s / HOP_S)
    if la:  # start ducking slightly before speech begins
        shifted = target.copy()
        for k in range(1, la + 1):
            shifted[:-k] = np.minimum(shifted[:-k], target[k:])
        target = shifted
    a_att = np.exp(-HOP_S / attack_s)
    a_rel = np.exp(-HOP_S / release_s)
    out = np.empty(n)
    g = 0.0
    for i in range(n):
        a = a_att if target[i] < g else a_rel
        g = a * g + (1 - a) * target[i]
        out[i] = g
    return out


def duck(mix: np.ndarray, voice: np.ndarray, sr: int, duck_db: float = -10.0) -> tuple[np.ndarray, dict]:
    """Return (ducked mix, report). The voiceover itself is not mixed in."""
    n = len(mix)
    voice = np.pad(voice, (0, max(0, n - len(voice))))[:n]
    mask = detect_speech(voice, sr)
    curve_db = gain_curve(mask, duck_db)
    hop = int(sr * HOP_S)
    t_frames = np.arange(len(curve_db)) * hop + hop / 2
    gain = 10 ** (np.interp(np.arange(n), t_frames, curve_db) / 20)
    ducked = mix * gain
    # report: speech segments, achieved depth and a 50 ms-resolution curve
    segs, i = [], 0
    while i < len(mask):
        if mask[i]:
            j = i
            while j < len(mask) and mask[j]:
                j += 1
            segs.append([round(i * HOP_S, 3), round(j * HOP_S, 3)])
            i = j
        else:
            i += 1
    depth = float(np.median(curve_db[mask])) if mask.any() else 0.0
    step = int(0.05 / HOP_S)
    report = {
        "speech_detected": bool(mask.any()),
        "speech_segments_s": segs,
        "speech_fraction": round(float(mask.mean()) if len(mask) else 0.0, 3),
        "target_duck_db": duck_db,
        "median_duck_db_during_speech": round(depth, 2),
        "attack_s": 0.06, "release_s": 0.40, "lookahead_s": 0.08,
        "gain_curve_db": [[round(k * HOP_S, 2), round(float(curve_db[k]), 2)] for k in range(0, len(curve_db), step)],
    }
    return ducked, report
