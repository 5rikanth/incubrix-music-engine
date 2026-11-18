"""Composer: turns a MusicPlan into one MIDI part per stem on a shared tempo/bar grid.

Why MIDI first: every stem is written as notes on the same beat grid, in the
same key, and is later rendered on its own. That makes stems genuinely separate
instrument parts (must-have 2), makes exact length a matter of arithmetic
(must-have 1), and means no existing song can be copied (must-have 4): the
melodies come from a seeded random motif over generic chord progressions.

Each part uses its own random generator seeded from (seed, role, stem_seed), so
one stem can be regenerated with a new stem_seed while all others stay
bit-identical (Advanced: "change one part").
"""
from __future__ import annotations

import hashlib
import math
import random
from dataclasses import dataclass, field

import pretty_midi as pm

from .styles import STYLES, Style
from .theory import SCALES, chord, scale_pitch, voice

ROLES = ("harmony", "bass", "melody", "drums")
MIN_RING_S = 1.0  # minimum ring-out after the final hit when the tempo is fixed by the user


# --------------------------------------------------------------------------- plan / grid
@dataclass
class Section:
    start_s: float          # actual start (snapped to the beat grid)
    energy: int             # 0 calm .. 3 peak
    mood: str = ""
    requested_start_s: float | None = None


@dataclass
class MusicPlan:
    style: str
    duration_s: float
    tonic_pc: int
    scale: str
    sections: list[Section]
    seed: int = 0
    bpm: float | None = None             # user-fixed tempo; None = engine chooses
    bpm_scale: float = 1.0               # planner tempo modifier ("slow", "fast")
    loopable: bool = False
    stem_seeds: dict = field(default_factory=dict)   # role -> int, for regenerating one part
    warnings: list = field(default_factory=list)


@dataclass
class Grid:
    bpm: float
    beat_s: float
    bar_s: float
    n_bars: int              # bars that carry patterns (excluding the final-hit bar)
    end_mode: str            # "exact" (ends on bar line), "hit" (fixed tempo, ring out), "loop"
    final_hit_s: float | None

    def beat_times(self, duration):
        n = int(math.floor(duration / self.beat_s + 1e-9))
        return [round(i * self.beat_s, 4) for i in range(n + 1) if i * self.beat_s <= duration + 1e-9]

    def bar_times(self, duration):
        n = int(math.floor(duration / self.bar_s + 1e-9))
        return [round(i * self.bar_s, 4) for i in range(n + 1) if i * self.bar_s <= duration + 1e-9]


def choose_grid(plan: MusicPlan, style: Style) -> Grid:
    """Choose a tempo so the piece fits the duration on bar lines (or honour a fixed tempo)."""
    d = plan.duration_s
    lo, target, hi = style.bpm
    target = target * plan.bpm_scale
    if plan.bpm:
        bpm = float(plan.bpm)
        bar = 240.0 / bpm
        if plan.loopable:  # a loop must contain whole bars: nudge tempo minimally
            n = max(1, round(d / bar))
            new = n * 240.0 / d
            if abs(new - bpm) > 0.01:
                plan.warnings.append({"code": "TEMPO_ADJUSTED_FOR_LOOP",
                                      "message": f"Tempo changed from {bpm:g} to {new:.3f} BPM so the loop contains whole bars."})
            return Grid(new, 60 / new, 240 / new, n, "loop", None)
        # fixed tempo: final hit on the last bar line that leaves time to ring out
        k = int(math.floor((d - MIN_RING_S) / bar + 1e-9))
        k = max(k, 0)
        return Grid(bpm, 60 / bpm, bar, k, "hit", k * bar)
    # engine-chosen tempo: whole number of bars that exactly fills the duration
    best = None
    for n in range(1, 400):
        bpm = n * 240.0 / d
        if bpm > 240:
            break
        cost = abs(math.log(bpm / target))
        if not (lo * 0.85 <= bpm <= hi * 1.15):
            cost += 1.0
        if plan.loopable and n % len(style.progression):
            cost += 0.05      # prefer loops that complete the chord cycle
        if best is None or cost < best[0]:
            best = (cost, n, bpm)
    _, n, bpm = best
    if plan.loopable:
        return Grid(bpm, 60 / bpm, 240 / bpm, n, "loop", None)
    # last bar is the final-hit bar
    return Grid(bpm, 60 / bpm, 240 / bpm, max(n - 1, 0), "exact", (n - 1) * 240 / bpm)


def snap_sections(plan: MusicPlan, grid: Grid) -> None:
    """Snap each section start to the nearest beat, or to the nearest bar when that is within 0.25 s, in place.

    The brief allows 0.5 s; snapping to a bar only when it is much closer keeps a margin, and the beat snap is
    at most half a beat away (0.5 s at the slowest style tempo, 60 BPM)."""
    for s in plan.sections:
        req = s.start_s if s.requested_start_s is None else s.requested_start_s
        s.requested_start_s = req
        if req <= 0:
            s.start_s = 0.0
            continue
        beat_snap = round(req / grid.beat_s) * grid.beat_s
        bar_snap = round(req / grid.bar_s) * grid.bar_s
        s.start_s = round(bar_snap if abs(bar_snap - req) <= 0.25 else beat_snap, 6)
    plan.sections.sort(key=lambda s: s.start_s)


# --------------------------------------------------------------------------- helpers
def role_rng(seed: int, role: str, stem_seed: int = 0) -> random.Random:
    h = hashlib.sha256(f"{seed}:{role}:{stem_seed}".encode()).hexdigest()
    return random.Random(int(h[:16], 16))


class Part:
    """Collects notes for one role with swing/humanise applied consistently."""

    def __init__(self, role, style: Style, rng: random.Random, beat_s: float):
        self.role, self.style, self.rng, self.beat = role, style, rng, beat_s
        self.notes: list[tuple[int, float, float, int]] = []

    def add(self, pitch, start, dur, vel, swing_ok=True):
        if swing_ok and self.style.swing:
            frac = (start / self.beat) % 1.0
            if abs(frac - 0.5) < 1e-6:
                start += self.style.swing * self.beat
        if self.style.humanize and start > 0:
            start = max(0.0, start + self.rng.uniform(-self.style.humanize, self.style.humanize))
            vel += self.rng.randint(-6, 5)
        self.notes.append((int(pitch), start, max(0.02, dur), int(max(1, min(127, vel)))))


# --------------------------------------------------------------------------- patterns
def harmony_bar(p: Part, pattern, t0, beat, tones, e, rng):
    bar = 4 * beat
    v = 50 + 10 * e
    if pattern == "pad":
        notes = list(tones)
        if e >= 2:
            notes.append(tones[0] + 12)
        if e >= 3:
            notes.append(tones[0] - 12)
        for n in notes:
            p.add(n, t0, bar * 0.995, v, swing_ok=False)
    elif pattern == "arp8":
        order = [0, 1, 2, 1, 0 + 3, 2, 1, 2]
        ext = tones + [t + 12 for t in tones]
        if e == 0:
            for i in (0, 2):
                p.add(ext[i * 2 % len(ext)], t0 + i * 2 * beat, 2 * beat, v - 4)
        else:
            for i, k in enumerate(order):
                p.add(ext[k % len(ext)], t0 + i * beat / 2, beat * 1.5, v - 6 + (6 if i % 4 == 0 else 0))
            if e >= 3:
                for n in tones:
                    p.add(n, t0, bar * 0.98, v - 18, swing_ok=False)
    elif pattern == "stabs8":
        if e == 0:
            for n in tones:
                p.add(n, t0, bar * 0.98, v - 6, swing_ok=False)
        else:
            step = 1.0 if e == 1 else 0.5
            for i in range(int(4 / step)):
                acc = 10 if i == 0 else 0
                for n in tones:
                    p.add(n, t0 + i * step * beat, step * beat * 0.6, v + acc)
    elif pattern == "lofi_comp":
        low = [n - 12 if n > 66 else n for n in tones]
        for n in low:
            p.add(n, t0 + 0.04, beat * 1.4, 50)
            p.add(n, t0 + 1.5 * beat, beat * 2.2, 44)
    elif pattern == "strum":
        hits = [(0, 1.0, 1), (2, 1.0, 1)] if e == 0 else [(0, .5, 1), (1, .5, 1), (1.5, .5, -1), (2.5, .5, -1), (3, .5, 1), (3.5, .5, -1)]
        for pos, ln, direction in hits:
            seq = tones if direction > 0 else list(reversed(tones))
            for j, n in enumerate(seq):
                p.add(n, t0 + pos * beat + j * 0.012, ln * beat * 1.6, v - (8 if direction < 0 else 0))
    elif pattern == "power8":
        root = tones[0]
        shape = [root, root + 7, root + 12]
        step = {0: 4.0, 1: 1.0}.get(e, 0.5)
        for i in range(int(4 / step)):
            for n in shape:
                p.add(n, t0 + i * step * beat, step * beat * 0.85, v + 8)
    elif pattern == "bounce":
        positions = [1, 3] if e == 0 else [0.5, 1.5, 2.5, 3.5]
        for pos in positions:
            for n in tones:
                p.add(n, t0 + pos * beat, beat * 0.3, v)
    elif pattern == "jazz_comp":
        for pos, ln in ((0, 0.6), (1.5, 0.5)) if e < 2 else ((0, 0.6), (1.5, 0.5), (3, 0.4)):
            for n in tones:
                p.add(n, t0 + pos * beat, ln * beat, v - 6)


def bass_bar(p: Part, pattern, t0, beat, root, next_root, scale_tone, e, rng):
    v = 68 + 7 * e
    fifth = root + 7
    def q(pos, ln, n, vel=v):
        p.add(n, t0 + pos * beat, ln * beat * 0.95, vel)
    if pattern == "root_long" or (e == 0 and pattern in ("pedal_pulse", "octave8", "offbeat8", "pulse8")):
        q(0, 4, root, v - 6)
    elif pattern == "pedal_pulse":
        step = 1.0 if e == 1 else 0.5
        for i in range(int(4 / step)):
            q(i * step, step, root if i % 4 else root, v)
    elif pattern == "octave8":
        for i in range(8):
            q(i * 0.5, 0.5, root + (12 if i % 2 else 0))
    elif pattern == "offbeat8":
        for i in range(4):
            q(i + 0.5, 0.5, root)
        if e >= 3:
            for i in range(4):
                q(i, 0.25, root - 12, v - 10)
    elif pattern == "pulse8":
        for i in range(8):
            q(i * 0.5, 0.45, root, v - (0 if i % 2 == 0 else 8))
    elif pattern == "root_fifth_lazy":
        q(0, 1.5, root); q(2.5, 1.0, fifth)
    elif pattern == "root_fifth":
        if e <= 1:
            q(0, 2, root); q(2, 2, fifth if e else root)
        else:
            q(0, 1, root); q(1, 1, root); q(2, 1, fifth); q(3, 1, root + 12 if e >= 3 else root)
    elif pattern == "oompah":
        q(0, 1, root); q(2, 1, fifth - 12 if fifth - 12 > 30 else fifth)
        if e >= 2:
            q(3.5, 0.5, fifth)
    elif pattern == "808":
        q(0, 2.4, root, v + 10); q(2.5, 1.4, root if e < 2 else root + 12, v + 4)
    elif pattern == "walking":
        approach = next_root - 1 if next_root - 1 != root else next_root + 1
        for i, n in enumerate([root, root + 4 if scale_tone is None else scale_tone, fifth, approach]):
            q(i, 1, n, v - (6 if i else 0))


MELODY_RHYTHMS = {
    "lyrical": [[(0, 1.5), (1.5, .5), (2, 2)], [(0, 1), (1, 1), (2, 1.5), (3.5, .5)]],
    "heroic": [[(0, .75), (.75, .25), (1, 1), (2, 2)], [(0, 1), (1, .75), (1.75, .25), (2, 2)]],
    "sparse": [[(.5, 1), (1.5, 1.5), (3, 1)], [(1, 1.5), (2.5, 1.5)]],
    "pluck": [[(0, .5), (.5, .5), (1.5, .5), (2, 1), (3, .5), (3.5, .5)], [(0, 1), (1.5, .5), (2, .5), (2.5, 1.5)]],
    "lead": [[(0, 1), (1, .5), (1.5, .5), (2, 1), (3, 1)], [(0, .5), (.5, .5), (1, 1), (2.5, 1.5)]],
    "plinks": [[(0, .5), (2.5, .5)], [(1.5, .5), (3.5, .5)]],
    "bouncy": [[(0, .25), (.5, .25), (1, .25), (2, .25), (2.5, .25), (3, .5)], [(0, .5), (1, .25), (1.5, .25), (2, 1)]],
    "bell": [[(0, .5), (.75, .5), (1.5, .5), (3, .5)], [(0, 1), (2, .5), (2.75, .5)]],
}


def make_motif(rng: random.Random) -> list[int]:
    """A 16-step contour in scale degrees (relative), mostly steps with a few leaps."""
    steps, cur = [], 0
    for _ in range(16):
        cur += rng.choice([-1, -1, 0, 1, 1, 2, -2, 1, 3, -3]) if rng.random() < 0.8 else rng.choice([-4, 4])
        cur = max(-3, min(7, cur))
        steps.append(cur)
    return steps


def melody_bar(p: Part, pattern, bar_idx, t0, beat, scale, tonic, chord_deg, motif, e, flat, rng):
    if e == 0 and not flat:
        return
    rhythms = MELODY_RHYTHMS[pattern]
    rhythm = rhythms[bar_idx % 2]
    base = 72 if pattern in ("plinks", "bell") else 67
    lift = 2 if e >= 2 else 0
    v = 62 + 8 * e
    for j, (pos, ln) in enumerate(rhythm):
        deg = motif[(j + 8 * (bar_idx % 2)) % len(motif)] + lift
        if pos == int(pos):  # strong positions: snap to the nearest chord tone
            ct = [chord_deg, chord_deg + 2, chord_deg + 4]
            deg = min(ct + [c + 7 for c in ct] + [c - 7 for c in ct], key=lambda c: abs(c - deg))
        pitch = tonic + scale_pitch(scale, deg)
        while pitch < base - 5:
            pitch += 12
        while pitch > base + 14:
            pitch -= 12
        p.add(pitch, t0 + pos * beat, ln * beat * 0.92, v + (6 if j == 0 else 0))
        if e >= 3 and pattern not in ("plinks", "sparse"):
            p.add(pitch - 12, t0 + pos * beat, ln * beat * 0.92, v - 14)


def drums_bar(p: Part, kit, bar_idx, t0, beat, e, rng):
    def h(note, pos, vel, ln=0.15):
        p.add(note, t0 + pos * beat, ln, vel)
    K, S, SS, CL, CH, OH, CR, RD = 36, 38, 37, 39, 42, 46, 49, 51
    if kit == "none":
        return
    if kit == "cinematic":
        if e == 0:
            if bar_idx % 2 == 0:
                h(41, 0, 70, .5)
        else:
            for pos in (0, 1.5, 3) if e == 1 else (0, 0.75, 1.5, 2, 3, 3.5):
                h(41 if e == 1 else 45, pos, 82 + 8 * e)
            if e >= 2:
                h(K, 0, 112)
            if e >= 3:
                h(47, 2.5, 95); h(48, 3.5, 100)
    elif kit == "epic":
        if e == 0:
            h(K, 0, 85, .6)
        else:
            for pos in (0, 1.5, 2.5) if e == 1 else (0, 1, 1.5, 2, 2.5, 3):
                h(41, pos, 90 + 6 * e)
            if e >= 2:
                h(K, 0, 118); h(S, 1, 100); h(S, 3, 105)
            if e >= 3 and bar_idx % 4 == 3:
                for i in range(8):
                    h(S, 2 + i * 0.25, 70 + i * 6)
    elif kit == "lofi":
        for i in range(8):
            pos = i * 0.5
            if i in (0, 3) or (e >= 2 and i == 5):
                h(K, pos, 80)
            if i in (2, 6):
                h(SS if e < 2 else S, pos, 62)
            h(CH, pos, 30 if i % 2 else 40, .08)
    elif kit == "corporate":
        for i in range(8):
            pos = i * 0.5
            if e >= 1 and i in (0, 4):
                h(K, pos, 72 + 6 * e)
            if e >= 1 and i in (2, 6):
                h(CL, pos, 55 + 8 * e)
            h(70, pos, (40 if i % 2 else 52) + 6 * e, .08)
    elif kit == "four_floor":
        for i in range(4):
            if e >= 1:
                h(K, i, 108)
            h(CH if e < 3 else OH, i + 0.5, 60 + 8 * e, .1)
        if e >= 1:
            h(CL, 1, 90); h(CL, 3, 90)
        if e >= 2:
            for i in range(8):
                h(CH, i * 0.5, 40, .05)
    elif kit == "acoustic":
        for i in range(8):
            h(54 if e >= 1 else 70, i * 0.5, 40 + (14 if i % 2 == 0 else 0) + 5 * e, .1)
        if e >= 1:
            h(K, 0, 78); h(K, 2, 74)
        if e >= 2:
            h(S if e >= 3 else SS, 1, 75); h(S if e >= 3 else SS, 3, 75)
    elif kit == "tense":
        h(K, 0, 90 if e else 70); h(K, 0.3, 70 if e else 55)
        if e >= 1:
            for i in range(8):
                h(41, i * 0.5, 55 + 6 * e, .1)
        if e >= 2:
            h(S, 1, 95); h(S, 3, 100)
        if e >= 3:
            for i in range(4):
                h(45, 3 + i * 0.25, 85 + 5 * i)
    elif kit == "playful":
        for pos in (0.5, 1.5, 2.5, 3.5):
            h(76, pos, 60 + 5 * e, .1)
        h(75, 0, 70)
        if e >= 2:
            h(K, 0, 75); h(K, 2, 70); h(SS, 1, 70); h(SS, 3, 70)
    elif kit == "trap":
        if e == 0:
            for i in range(8):
                h(CH, i * 0.5, 45, .05)
            return
        h(K, 0, 110); h(K, 2.75, 95)
        h(CL, 2, 100); h(S, 2, 80)
        step = 0.5 if e == 1 else 0.25
        for i in range(int(4 / step)):
            h(CH, i * step, 55 + (10 if i % 2 == 0 else 0), .05)
        if e >= 3 and bar_idx % 2 == 1:
            for i in range(6):
                h(CH, 3.25 + i * 0.125, 50 + 6 * i, .03)
    elif kit == "rock":
        if e == 0:
            for i in range(8):
                h(CH, i * 0.5, 45, .08)
            return
        h(K, 0, 110); h(K, 2, 105)
        if e >= 2:
            h(K, 2.5, 95)
        h(S, 1, 105); h(S, 3, 108)
        for i in range(8):
            h(RD if e >= 3 else CH, i * 0.5, 60 + (12 if i % 2 == 0 else 0), .1)
    elif kit == "jazz":
        for pos, vel in ((0, 62), (1, 58), (1.5, 48), (2, 62), (3, 58), (3.5, 48)):
            h(RD, pos, vel + 4 * e, .2)
        h(44, 1, 45); h(44, 3, 45)
        if e >= 1:
            h(K, 0, 45, .1)
        if e >= 2:
            h(SS, 2.5, 48)


DRUM_FILL_KITS = {"cinematic", "epic", "four_floor", "acoustic", "tense", "rock", "trap", "corporate"}


# --------------------------------------------------------------------------- composition
@dataclass
class Composition:
    parts: dict                     # role -> list of (pitch, start, dur, vel)
    programs: dict                  # role -> GM program (drums -> None)
    grid: Grid
    sections: list[Section]
    style: Style


def energy_at(sections: list[Section], t: float) -> int:
    e = sections[0].energy
    for s in sections:
        if s.start_s <= t + 1e-9:
            e = s.energy
    return e


def compose(plan: MusicPlan) -> Composition:
    style = STYLES[plan.style]
    grid = choose_grid(plan, style)
    snap_sections(plan, grid)
    scale = SCALES[plan.scale]
    tonic = 48 + plan.tonic_pc          # C3-based tonic for voicing
    beat, bar = grid.beat_s, grid.bar_s
    d = plan.duration_s
    roles = [r for r in ROLES if not (r == "drums" and style.kit == "none")]
    parts = {}
    sec_bounds = [s.start_s for s in plan.sections] + [d + 10]
    pattern_end = grid.final_hit_s if grid.end_mode in ("exact", "hit") else d

    for role in roles:
        rng = role_rng(plan.seed, role, plan.stem_seeds.get(role, 0))
        part = Part(role, style, rng, beat)
        motif = make_motif(rng)
        n_pattern_bars = grid.n_bars if grid.end_mode != "hit" else int(math.ceil(pattern_end / bar))
        for b in range(n_pattern_bars):
            t0 = b * bar
            deg = style.progression[b % len(style.progression)]
            nxt = style.progression[(b + 1) % len(style.progression)]
            # generate this bar once per energy level active inside it, keep notes of the active section
            active = sorted({energy_at(plan.sections, t0 + k * beat) for k in range(4)} | {energy_at(plan.sections, t0)})
            for e in active:
                scratch = Part(role, style, rng, beat)
                if role == "harmony":
                    tones = voice(chord(scale, deg, style.chord_size), tonic + 12, 55, 76)
                    harmony_bar(scratch, style.patterns["harmony"], t0, beat, tones, e, rng)
                elif role == "bass":
                    root = tonic - 12 + scale_pitch(scale, deg) % 12
                    nroot = tonic - 12 + scale_pitch(scale, nxt) % 12
                    tone3 = tonic - 12 + scale_pitch(scale, deg + 2) % 12
                    bass_bar(scratch, style.patterns["bass"], t0, beat, root, nroot, tone3, e, rng)
                elif role == "melody":
                    melody_bar(scratch, style.patterns["melody"], b, t0, beat, scale, tonic + 12, deg, motif, e,
                               style.flat_energy, rng)
                else:
                    drums_bar(scratch, style.kit, b, t0, beat, e, rng)
                for (pitch, s, dur, vel) in scratch.notes:
                    # section window for this energy level
                    for i, sec in enumerate(plan.sections):
                        if sec.energy != e:
                            continue
                        lo, hi = sec_bounds[i], sec_bounds[i + 1]
                        end = s + dur
                        if lo - 0.03 <= s < hi:
                            part.notes.append((pitch, s, min(end, hi) - s, vel))
                        elif s < lo < end - 0.05 and role in ("harmony", "bass"):
                            part.notes.append((pitch, lo, min(end, hi) - lo, vel))   # re-attack at section start
            # crash on the downbeat when energy rises into a new section
        if role == "drums" and style.kit in DRUM_FILL_KITS:
            for i, sec in enumerate(plan.sections[1:], start=1):
                if sec.energy > plan.sections[i - 1].energy and sec.start_s < pattern_end:
                    part.notes.append((49, sec.start_s, 1.5, 96))
        # ----- ending: final hit on the bar line, ringing to the end of the track
        if grid.end_mode in ("exact", "hit") and grid.final_hit_s is not None:
            t = grid.final_hit_s
            ring = d - t
            part.notes = [(p_, s, min(dur, max(0.02, t - s + 0.05)), v) for (p_, s, dur, v) in part.notes if s < t - 1e-6]
            if role == "harmony":
                for n in voice(chord(scale, 0, 3), tonic + 12, 55, 76):
                    part.notes.append((n, t, ring, 78))
            elif role == "bass":
                part.notes.append((tonic - 12, t, ring, 92))
            elif role == "melody":
                part.notes.append((tonic + 24 if tonic + 24 <= 84 else tonic + 12, t, ring, 80))
            elif role == "drums":
                if style.kit in DRUM_FILL_KITS:
                    part.notes.append((49, t, min(ring, 2.5), 100))
                part.notes.append((36, t, 0.4, 100 if style.kit in DRUM_FILL_KITS else 70))
        # clip everything to the track (loops wrap their tail later, at render time)
        if grid.end_mode != "loop":
            part.notes = [(p_, s, min(dur, d - s), v) for (p_, s, dur, v) in part.notes if s < d - 0.01]
        parts[role] = sorted(part.notes, key=lambda n: n[1])
    programs = {r: (None if r == "drums" else style.programs[r]) for r in roles}
    return Composition(parts, programs, grid, plan.sections, style)


def to_instrument(role: str, notes, program) -> pm.Instrument:
    inst = pm.Instrument(program=program or 0, is_drum=program is None, name=role)
    for pitch, s, dur, vel in notes:
        inst.notes.append(pm.Note(velocity=vel, pitch=pitch, start=float(s), end=float(s + dur)))
    return inst
