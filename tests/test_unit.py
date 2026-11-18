"""Unit tests: theory, planner decisions, composer grid, mixer maths."""
import numpy as np
import pytest

from musicengine import audio
from musicengine.composer import compose
from musicengine.planner.rules import plan_from_request
from musicengine.theory import parse_key


@pytest.mark.parametrize("text,expected", [("D minor", (2, "minor")), ("F#", (6, "major")),
                                           ("Bb major", (10, "major")), ("a min", (9, "minor")), ("H", None)])
def test_parse_key(text, expected):
    assert parse_key(text) == expected


def codes(plan):
    return {w["code"] for w in plan.warnings}


def test_planner_picks_styles():
    cases = {"dark suspense thriller": "tense", "chill lofi study beat": "lofi", "epic trailer battle": "epic",
             "smooth jazz lounge": "jazz", "warm acoustic folk": "acoustic", "corporate product explainer": "corporate",
             "energetic synthwave": "electronic", "quirky cartoon comedy": "playful", "meditation spa": "ambient",
             "trap beat with 808": "hiphop", "aggressive rock riff for sports": "rock",
             "emotional orchestral film score": "cinematic"}
    for prompt, style in cases.items():
        assert plan_from_request({"prompt": prompt, "duration_s": 30}).style == style, prompt


def test_vocals_and_references_are_flagged():
    p = plan_from_request({"prompt": "make it sound like Blinding Lights by The Weeknd with female vocals",
                           "duration_s": 20})
    assert {"VOCALS_NOT_SUPPORTED", "REFERENCE_NOT_COPIED"} <= codes(p)


def test_contradictory_prompt():
    p = plan_from_request({"prompt": "calm but aggressive", "duration_s": 30})
    assert "PROMPT_CONTRADICTORY" in codes(p)
    assert max(s.energy for s in p.sections) <= 1


def test_non_english_prompt_understood_offline():
    p = plan_from_request({"prompt": "música tranquila y relajante para un vídeo", "duration_s": 30})
    assert p.style in ("ambient", "lofi")
    p = plan_from_request({"prompt": "शांत और सुंदर संगीत", "duration_s": 30})
    assert p.style == "ambient"


def test_sections_cleaned():
    p = plan_from_request({"prompt": "corporate", "duration_s": 20, "sections": [
        {"start_s": 0, "mood": "intro"}, {"start_s": 5.0, "mood": "build"}, {"start_s": 5.8, "mood": "peak"},
        {"start_s": 25, "mood": "outro"}]})
    c = codes(p)
    assert "SECTIONS_TOO_CLOSE" in c and "SECTION_AFTER_END" in c
    assert [round(s.start_s, 2) for s in p.sections] == [0.0, 5.0]


@pytest.mark.parametrize("duration,bpm,loop", [(5.0, None, False), (7.3, None, False), (45, None, False),
                                               (180, None, False), (20, 100, False), (20, 97, True)])
def test_grid_fits_duration(duration, bpm, loop):
    plan = plan_from_request({"prompt": "corporate", "duration_s": duration, "tempo_bpm": bpm, "loopable": loop,
                              "sections": [{"start_s": 0, "mood": "intro"}, {"start_s": duration / 2, "mood": "peak"}]})
    comp = compose(plan)
    g = comp.grid
    if g.end_mode == "exact" or g.end_mode == "loop":
        n_total = g.n_bars + (1 if g.end_mode == "exact" else 0)
        assert abs(n_total * g.bar_s - duration) < 1e-6
    else:
        assert g.final_hit_s <= duration - 1.0 + 1e-6
    for s in comp.sections:  # every section starts on a beat, within 0.5 s of the request
        assert abs(s.start_s / g.beat_s - round(s.start_s / g.beat_s)) < 1e-6
        assert abs(s.start_s - s.requested_start_s) <= 0.5 + 1e-9
    for notes in comp.parts.values():  # nothing sounds after the end (loops wrap at render time)
        if g.end_mode != "loop":
            assert all(st + d <= duration + 1e-6 for _, st, d, _ in notes)


def test_stem_seed_changes_only_that_part():
    req = {"prompt": "acoustic", "duration_s": 20, "seed": 5}
    a = compose(plan_from_request(req))
    b = compose(plan_from_request({**req, "stem_seeds": {"drums": 9}}))
    assert a.parts["harmony"] == b.parts["harmony"] and a.parts["bass"] == b.parts["bass"]
    assert a.parts["melody"] == b.parts["melody"]
    assert a.parts["drums"] != b.parts["drums"]


def test_master_is_exact_sum_and_hits_targets():
    sr = 48000
    rng = np.random.default_rng(1)
    t = np.arange(sr * 4) / sr
    stems = {"a": np.sin(2 * np.pi * 110 * t) * 0.5,
             "b": (rng.random(len(t)) < 0.001) * 0.9,   # spiky "drums"
             "c": np.sin(2 * np.pi * 440 * t) * 0.2}
    out, gains, info = audio.master(stems, {"a": 0.8, "b": 1.0, "c": 0.6}, sr)
    mix = audio.mix_of(out, gains)
    assert abs(audio.lufs(mix, sr) + 16) <= 1.0
    assert audio.true_peak_db(mix) <= -1.0
    assert audio.stem_sum_residual_db(out, gains, mix) < -200


def test_section_snap_stays_on_beat_with_margin():
    """Section changes land on a beat and stay inside the brief's 0.5 s window for every style tempo."""
    from musicengine.composer import Grid, MusicPlan, Section, snap_sections
    for bpm in (60, 72, 85.3, 96, 120, 140):
        beat = 60 / bpm
        grid = Grid(bpm, beat, 4 * beat, 32, "exact", None)
        for req in np.arange(0.3, 40, 0.37):
            plan = MusicPlan("corporate", 45.0, 0, "major", [Section(float(req), 1)])
            snap_sections(plan, grid)
            s = plan.sections[0]
            assert abs(s.start_s - req) <= min(0.5, max(beat / 2, 0.25)) + 1e-6, (bpm, req, s.start_s)
            assert abs(s.start_s / beat - round(s.start_s / beat)) < 1e-4   # start_s is stored to the microsecond
