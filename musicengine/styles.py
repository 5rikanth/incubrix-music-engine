"""Style library: one entry per musical style the engine can write.

Each style is data only. The composer reads it to choose tempo, key, chords,
instruments (General MIDI program numbers) and which pattern each part plays.
Patterns themselves live in composer.py.

All instruments are General MIDI programs rendered with the FluidR3_GM
soundfont (MIT licence). No vocal or choir programs are used (must-have 3).
"""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class Style:
    name: str
    description: str
    bpm: tuple[int, int, int]          # (min, default, max)
    scale: str                         # key of theory.SCALES
    tonic_pc: int                      # default tonic pitch class (0 = C)
    progression: tuple[int, ...]       # chord degrees, one chord per bar
    chord_size: int                    # 3 triad, 4 seventh, 5 ninth
    programs: dict                     # role -> GM program
    patterns: dict                     # role -> pattern name
    kit: str                           # drum pattern name ("none" = no drum stem)
    swing: float = 0.0                 # fraction of a beat to delay off-beat 8ths
    humanize: float = 0.0              # max random timing offset (s)
    flat_energy: bool = False          # steady looping feel: ignore build-ups unless sections are given
    lowpass_hz: float | None = None    # per-stem low-pass (lo-fi tone)
    texture: str | None = None         # extra generated texture stem ("vinyl")
    stem_gains: dict = field(default_factory=dict)  # relative mix balance before loudness


# Roles and their stem names. Every style produces harmony, bass and melody;
# most also produce drums, so every output has at least 3 instrument stems.
STYLES: dict[str, Style] = {
    "cinematic": Style(
        "cinematic", "orchestral, emotional, film-score strings and horns",
        (70, 84, 100), "minor", 2, (0, 5, 2, 6), 3,
        {"harmony": 48, "bass": 42, "melody": 60},
        {"harmony": "pad", "bass": "pedal_pulse", "melody": "lyrical"}, "cinematic",
        stem_gains={"drums": 0.9, "bass": 0.8, "harmony": 0.75, "melody": 0.75}),
    "epic": Style(
        "epic", "trailer-style, heroic brass, big drums",
        (88, 100, 120), "minor", 9, (0, 5, 2, 6), 3,
        {"harmony": 48, "bass": 43, "melody": 61},
        {"harmony": "stabs8", "bass": "octave8", "melody": "heroic"}, "epic",
        stem_gains={"drums": 1.0, "bass": 0.8, "harmony": 0.7, "melody": 0.8}),
    "lofi": Style(
        "lofi", "lo-fi hip hop, relaxed, jazzy chords, dusty and steady",
        (66, 72, 82), "major", 5, (1, 4, 0, 5), 5,
        {"harmony": 4, "bass": 32, "melody": 11},
        {"harmony": "lofi_comp", "bass": "root_fifth_lazy", "melody": "sparse"}, "lofi",
        swing=0.18, humanize=0.018, flat_energy=True, lowpass_hz=2000, texture="vinyl",
        stem_gains={"drums": 1.1, "bass": 0.8, "harmony": 0.7, "melody": 0.55, "texture": 0.12}),
    "corporate": Style(
        "corporate", "calm, positive, clean piano and guitar for business and product videos",
        (88, 96, 108), "major", 7, (0, 4, 5, 3), 3,
        {"harmony": 0, "bass": 33, "melody": 25},
        {"harmony": "arp8", "bass": "root_fifth", "melody": "pluck"}, "corporate", humanize=0.006,
        stem_gains={"drums": 0.6, "bass": 0.8, "harmony": 0.7, "melody": 0.6}),
    "electronic": Style(
        "electronic", "electronic dance / synthwave, synth bass, four-on-the-floor",
        (110, 122, 128), "minor", 9, (0, 5, 2, 6), 3,
        {"harmony": 89, "bass": 38, "melody": 81},
        {"harmony": "pad", "bass": "offbeat8", "melody": "lead"}, "four_floor",
        stem_gains={"drums": 1.0, "bass": 0.85, "harmony": 0.6, "melody": 0.55}),
    "acoustic": Style(
        "acoustic", "warm acoustic folk / acoustic pop, strummed guitar",
        (90, 100, 116), "major", 7, (0, 3, 5, 4), 3,
        {"harmony": 25, "bass": 32, "melody": 73},
        {"harmony": "strum", "bass": "root_fifth", "melody": "lyrical"}, "acoustic", humanize=0.008,
        stem_gains={"drums": 0.7, "bass": 0.8, "harmony": 0.75, "melody": 0.6}),
    "tense": Style(
        "tense", "suspense / thriller, dark pulses, tremolo strings",
        (80, 92, 110), "harmonic_minor", 4, (0, 0, 5, 4), 3,
        {"harmony": 44, "bass": 38, "melody": 0},
        {"harmony": "pad", "bass": "pulse8", "melody": "plinks"}, "tense",
        stem_gains={"drums": 0.9, "bass": 0.85, "harmony": 0.7, "melody": 0.55}),
    "playful": Style(
        "playful", "quirky, bouncy, light-hearted, pizzicato and xylophone",
        (108, 118, 132), "major", 0, (0, 3, 4, 0), 3,
        {"harmony": 45, "bass": 58, "melody": 13},
        {"harmony": "bounce", "bass": "oompah", "melody": "bouncy"}, "playful",
        stem_gains={"drums": 0.7, "bass": 0.7, "harmony": 0.7, "melody": 0.7}),
    "ambient": Style(
        "ambient", "ambient, atmospheric, slow evolving pads, meditative",
        (60, 66, 76), "major", 4, (0, 3, 5, 3), 4,
        {"harmony": 89, "bass": 35, "melody": 8},
        {"harmony": "pad", "bass": "root_long", "melody": "sparse"}, "none", flat_energy=True,
        stem_gains={"bass": 0.7, "harmony": 0.8, "melody": 0.5}),
    "hiphop": Style(
        "hiphop", "modern hip hop / trap beat, 808 bass, crisp hats",
        (68, 76, 90), "minor", 1, (0, 5, 3, 4), 3,
        {"harmony": 90, "bass": 39, "melody": 10},
        {"harmony": "pad", "bass": "808", "melody": "bell"}, "trap",
        stem_gains={"drums": 1.0, "bass": 0.9, "harmony": 0.55, "melody": 0.55}),
    "rock": Style(
        "rock", "energetic rock, driven guitars, live drums",
        (110, 124, 140), "minor", 4, (0, 5, 6, 0), 2,
        {"harmony": 29, "bass": 34, "melody": 30},
        {"harmony": "power8", "bass": "octave8", "melody": "lead"}, "rock",
        stem_gains={"drums": 1.0, "bass": 0.85, "harmony": 0.7, "melody": 0.55}),
    "jazz": Style(
        "jazz", "smooth jazz, walking bass, swing ride, piano comping",
        (100, 120, 140), "major", 5, (1, 4, 0, 0), 4,
        {"harmony": 0, "bass": 32, "melody": 11},
        {"harmony": "jazz_comp", "bass": "walking", "melody": "sparse"}, "jazz", swing=0.22, humanize=0.01,
        stem_gains={"drums": 0.7, "bass": 0.85, "harmony": 0.7, "melody": 0.6}),
}

DEFAULT_STYLE = "corporate"
