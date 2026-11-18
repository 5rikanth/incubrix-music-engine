"""Small music-theory helpers: scales, chords, key parsing.

Everything works in MIDI note numbers. A "degree" is a 0-based scale step
(0 = tonic, 4 = dominant in a 7-note scale).
"""
from __future__ import annotations

import re

SCALES = {
    "major": [0, 2, 4, 5, 7, 9, 11],
    "minor": [0, 2, 3, 5, 7, 8, 10],
    "harmonic_minor": [0, 2, 3, 5, 7, 8, 11],
    "dorian": [0, 2, 3, 5, 7, 9, 10],
}

NOTE_NAMES = {"c": 0, "d": 2, "e": 4, "f": 5, "g": 7, "a": 9, "b": 11}
PITCH_NAMES = ["C", "C#", "D", "Eb", "E", "F", "F#", "G", "Ab", "A", "Bb", "B"]


def scale_pitch(scale: list[int], degree: int) -> int:
    """Semitone offset of a scale degree, extending across octaves (degree may be negative)."""
    octave, step = divmod(degree, 7)
    return scale[step] + 12 * octave


def chord(scale: list[int], degree: int, size: int = 3) -> list[int]:
    """Stacked-thirds chord on a degree: size 3 = triad, 4 = 7th, 5 = 9th. Returns semitone offsets."""
    return [scale_pitch(scale, degree + 2 * i) for i in range(size)]


def voice(tones: list[int], tonic_midi: int, low: int, high: int) -> list[int]:
    """Place chord tones (offsets from tonic) as MIDI notes inside [low, high] by octave shifts."""
    out = []
    for t in tones:
        p = tonic_midi + t
        while p < low:
            p += 12
        while p > high:
            p -= 12
        out.append(p)
    return sorted(set(out))


def parse_key(text: str | None) -> tuple[int, str] | None:
    """Parse 'D minor', 'F#', 'Bb major', 'a min' -> (pitch class 0-11, mode). None if unparseable."""
    if not text:
        return None
    m = re.match(r"^\s*([a-gA-G])\s*([#b♯♭]?)\s*(maj(or)?|min(or)?|m)?\s*$", text.strip())
    if not m:
        return None
    pc = NOTE_NAMES[m.group(1).lower()]
    acc = m.group(2)
    if acc in ("#", "♯"):
        pc += 1
    elif acc in ("b", "♭"):
        pc -= 1
    q = (m.group(3) or "").lower()
    mode = "minor" if q.startswith("min") or q == "m" else "major"
    return pc % 12, mode


def key_name(pc: int, mode: str) -> str:
    return f"{PITCH_NAMES[pc % 12]} {'minor' if 'minor' in mode else 'major'}"
