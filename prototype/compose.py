"""PS1 feasibility prototype: prompt preset -> bar-planned MIDI -> per-instrument stems -> mix.

Checks the must-haves that decide feasibility:
  - exact length (samples == duration * sr)
  - mix == sum(gain_i * stem_i)  (no master-bus processing)
  - loudness -16 LUFS +/- 1, true peak <= -1 dBTP
"""
import json, sys, math, random
import numpy as np, pretty_midi as pm, soundfile as sf, pyloudnorm as pyln
from scipy.signal import resample_poly

SR = 48000
SF2 = "/usr/share/sounds/sf2/FluidR3_GM.sf2"

# ---------- style presets (prompt -> plan would come from an LLM in the real system) ----------
STYLES = {
    "cinematic": dict(bpm=84, key=50, minor=True, prog=[0, 8, 3, 10], swing=0.0,
                      prog_names="i-VI-III-VII",
                      inst=dict(harmony=48, bass=42, melody=60), drums="cinematic"),
    # lo-fi: ii-V-I-vi jazz loop, 9th voicings, swung + humanised boom-bap, muffled (LPF), vinyl crackle stem
    "lofi": dict(bpm=70, key=53, minor=False, prog=[2, 7, 0, 9], swing=0.18, sevenths=True, ninths=True,
                 humanize=0.018, lpf=2000, crackle=True, flat_energy=True,
                 inst=dict(harmony=4, bass=32, melody=11), drums="lofi"),
    # corporate: calm-positive, broken-chord piano, soft claps + shaker, gentle dynamics
    "corporate": dict(bpm=96, key=55, minor=False, prog=[0, 7, 9, 5], swing=0.0, humanize=0.006,
                      inst=dict(harmony=0, bass=33, melody=25), drums="corporate"),
}
MAJOR = [0, 2, 4, 5, 7, 9, 11]
MINOR = [0, 2, 3, 5, 7, 8, 10]


def chord_tones(root, minor_key, scale, sevenths=False, ninths=False):
    """Diatonic triad / 7th / 9th built on chromatic root offset."""
    deg = min(range(7), key=lambda i: (scale[i] - root) % 12)
    idx = [deg, deg + 2, deg + 4] + ([deg + 6] if sevenths else []) + ([deg + 8] if ninths else [])
    return [scale[i % 7] + 12 * (i // 7) for i in idx]


def plan_bars(duration, bpm_target, beats=4):
    """Pick a bar count so tempo stays near the target and the piece ends on a bar line."""
    bar_s = beats * 60 / bpm_target
    n = max(2, round(duration / bar_s))
    return n, n * beats * 60 / duration  # (bars, exact bpm)


def compose(style, duration, seed):
    st = STYLES[style]
    rng = random.Random(seed)
    n_bars, bpm = plan_bars(duration, st["bpm"])
    beat = 60 / bpm
    bar = 4 * beat
    scale = MINOR if st["minor"] else MAJOR
    key = st["key"]
    parts = {k: pm.Instrument(program=v, name=k) for k, v in st["inst"].items()}
    drums = pm.Instrument(program=0, is_drum=True, name="drums")

    def energy(b):  # 3 sections: intro / build / peak; final bar is the ending hit
        if st.get("flat_energy"):  # steady, looping feel (lo-fi): one energy level throughout
            return 1
        f = b / max(1, n_bars - 1)
        return 0 if f < 0.3 else (1 if f < 0.65 else 2)

    hum = st.get("humanize", 0.0)

    def note(inst, p, s, d, v):
        if hum and s > 0:  # loose timing + velocity variation (deterministic via seed)
            s = max(0.0, s + rng.uniform(-hum, hum)); v += rng.randint(-8, 6)
        inst.notes.append(pm.Note(velocity=int(max(1, min(127, v))), pitch=int(p), start=s, end=min(s + d, duration)))

    motif = [rng.choice([0, 1, 2, 2, 3, 4, 4, 5]) for _ in range(8)]
    for b in range(n_bars):
        t0 = b * bar
        root = st["prog"][b % len(st["prog"])]
        ct = chord_tones(root, st["minor"], scale, st.get("sevenths", False), st.get("ninths", False))
        e = energy(b)
        last = b == n_bars - 1
        if last:  # deliberate ending: one sustained final chord + hit on the downbeat
            tonic = chord_tones(0, st["minor"], scale)
            for c in tonic:
                note(parts["harmony"], key + c, t0, duration - t0, 80)
            note(parts["bass"], key - 24, t0, duration - t0, 95)
            note(parts["melody"], key + 12 + tonic[0], t0, duration - t0, 85)
            if style == "cinematic":
                note(drums, 49, t0, 2.0, 100)  # crash
            note(drums, 36, t0, 0.5, 110 if style == "cinematic" else 80)
            break
        # harmony
        if style == "corporate":  # gentle broken-chord arpeggio (eighths), sustained
            arp = [ct[0], ct[1], ct[2], ct[1] + 12 if e else ct[1], ct[0] + 12, ct[2], ct[1], ct[2]]
            for i, c in enumerate(arp):
                note(parts["harmony"], key + c, t0 + i * beat / 2, beat * 1.5, 52 + 6 * e)
        elif style == "lofi":  # lazy Rhodes comping: chord on 1, re-hit on the "and" of 2
            for c in ct:
                note(parts["harmony"], key + c - 12 * (c > 12), t0 + 0.04, beat * 1.4, 50)
                note(parts["harmony"], key + c - 12 * (c > 12), t0 + 1.5 * beat + st["swing"] * beat, beat * 2.2, 44)
        else:
            for c in ct:
                note(parts["harmony"], key + c, t0, bar * 0.98, 55 + 12 * e)
        # bass
        if e == 0 and style == "cinematic":
            note(parts["bass"], key - 24 + root, t0, bar, 70)
        elif style in ("lofi", "corporate"):  # simple, warm root-fifth bass
            pat = [(0, 1.5, 0), (2.5, 1.0, 7)] if style == "lofi" else [(0, 2, 0), (2, 2, 7 if e else 0)]
            for off, ln, iv in pat:
                note(parts["bass"], key - 24 + root + iv, t0 + off * beat, ln * beat * 0.95, 70 + 6 * e)
        else:
            for i, (off, ln) in enumerate([(0, 1.5), (1.5, 0.5), (2, 1.5), (3.5, 0.5)] if e else [(0, 2), (2, 2)]):
                note(parts["bass"], key - 24 + root + (12 if (style == "corporate" and i % 2) else 0),
                     t0 + off * beat, ln * beat * 0.95, 75 + 10 * e)
        # melody: 2-bar motif, mapped to current chord/scale, quiet in intro
        if e >= 1 or (style == "lofi" and b % 2):
            rhythm = [0, 1, 1.5, 2, 3] if b % 2 == 0 else [0, 0.5, 1, 2.5]
            if style == "lofi":  # sparse, laid-back phrases with space
                rhythm = [0.5, 1.5, 3] if b % 2 == 0 else [1, 2.5]
            for j, off in enumerate(rhythm):
                deg = motif[(j + 4 * (b % 2)) % 8] + (2 if e == 2 else 0)
                sc_idx = scale.index(ct[0] % 12) if ct[0] % 12 in scale else 0
                p = key + 12 + scale[(sc_idx + deg) % 7] + 12 * ((sc_idx + deg) // 7)
                sw = st["swing"] * beat if (off % 1) == 0.5 else 0
                note(parts["melody"], p, t0 + off * beat + sw, beat * 0.9, 70 + 10 * e)
        # drums
        dk = st["drums"]
        for i in range(8):
            s = t0 + i * beat / 2 + (st["swing"] * beat if i % 2 else 0)
            if dk == "lofi":  # boom-bap: kick 1 & "and of 2" (+3 at peak), side-stick 2 & 4, soft swung hats
                if e == 0 and b % 2 == 0 and i != 0:
                    continue
                if i in (0, 3) or (e == 2 and i == 5):
                    note(drums, 36, s, 0.2, 78)
                if i in (2, 6):
                    note(drums, 37, s, 0.2, 60)
                note(drums, 42, s, 0.08, 30 if i % 2 else 40)
                continue
            if dk == "corporate":  # light: kick 1 & 3, soft clap 2 & 4, shaker eighths
                if e >= 1 and i in (0, 4):
                    note(drums, 36, s, 0.2, 72 + 6 * e)
                if e >= 1 and i in (2, 6):
                    note(drums, 39, s, 0.2, 55 + 8 * e)
                note(drums, 70, s, 0.08, (40 if i % 2 else 52) + 6 * e)
                continue
            if dk == "cinematic":
                if e >= 1 and i in (0, 3, 6):
                    note(drums, 41 if e == 1 else 45, s, 0.3, 90 + 10 * e)
                if e == 0 and i == 0 and b % 2 == 0:
                    note(drums, 41, s, 0.5, 70)
                if i == 0 and e == 2:
                    note(drums, 36, s, 0.3, 115)
            else:
                if e == 0 and dk == "pop":
                    if i % 2 == 0: note(drums, 42, s, 0.1, 50)
                    continue
                if i in (0, 5) or (dk == "pop" and i == 4 and e == 2):
                    note(drums, 36, s, 0.2, 100)
                if i in (2, 6):
                    note(drums, 38, s, 0.2, 90 if dk == "pop" else 75)
                note(drums, 42, s, 0.1, (55 if i % 2 else 70) + 8 * e)
        if b > 0 and energy(b - 1) != e and style == "cinematic":  # section change lands on the downbeat
            note(drums, 49, t0, 1.5, 95)
    parts["drums"] = drums
    sections = [dict(start_s=round(next(b for b in range(n_bars) if energy(b) == k) * bar, 3), energy=k) for k in (0, 1, 2) if any(energy(b) == k for b in range(n_bars))]
    return parts, dict(bpm=round(bpm, 3), bars=n_bars, key_midi=key, mode="minor" if st["minor"] else "major",
                       sections=sections, beat_times=[round(i * beat, 4) for i in range(int(duration / beat) + 1)])


def render(inst, duration):
    m = pm.PrettyMIDI(initial_tempo=120)
    m.instruments.append(inst)
    y = m.fluidsynth(fs=SR, sf2_path=SF2).astype(np.float64)
    n = int(round(duration * SR))
    y = np.pad(y, (0, max(0, n - len(y))))[:n]
    fade = int(0.25 * SR)  # end inside the final bar's sustained chord: no hard cut
    y[-fade:] *= np.linspace(1, 0, fade) ** 2
    return y


def limit(x, ceiling, look_ms=3, rel_ms=60):
    """Simple lookahead peak limiter applied to one stem (smooth gain, no clipping)."""
    from scipy.ndimage import maximum_filter1d
    la = int(SR * look_ms / 1000)
    env = maximum_filter1d(np.abs(x), size=2 * la + 1)
    gr = np.minimum(1.0, ceiling / np.maximum(env, 1e-9))
    a = math.exp(-1 / (SR * rel_ms / 1000))
    out = np.empty_like(gr); g = 1.0
    for i, v in enumerate(gr):  # instant attack (lookahead covers it), exponential release
        g = v if v < g else a * g + (1 - a) * v
        out[i] = g
    return x * out


def true_peak_db(x):
    return 20 * np.log10(np.max(np.abs(resample_poly(x, 4, 1))) + 1e-12)


def run(style, duration, seed, out):
    import os; os.makedirs(out, exist_ok=True)
    parts, plan = compose(style, duration, seed)
    stems = {k: render(v, duration) for k, v in parts.items()}
    st = STYLES[style]
    base = {"drums": 0.9, "bass": 0.8, "harmony": 0.7, "melody": 0.75}
    if style == "corporate":
        base.update(drums=0.6, melody=0.6)
    if st.get("lpf"):  # muffled lo-fi tone, applied per stem so the sum stays exact
        from scipy.signal import butter, sosfilt
        sos = butter(4, st["lpf"], "low", fs=SR, output="sos")
        stems = {k: sosfilt(sos, y) for k, y in stems.items()}
        base.update(drums=1.1, melody=0.55)
    if st.get("crackle"):  # vinyl texture: own stem, generated from noise (no samples, no licence issue)
        r = np.random.default_rng(seed); n = len(next(iter(stems.values())))
        hiss = np.convolve(r.standard_normal(n), np.ones(24) / 24, "same") * 0.02
        clicks = np.zeros(n); idx = r.choice(n, size=int(duration * 9), replace=False)
        clicks[idx] = r.uniform(-1, 1, len(idx)) * r.uniform(0.1, 0.6, len(idx))
        clicks = np.convolve(clicks, np.exp(-np.arange(60) / 8), "same")
        tex = hiss + clicks
        fade = int(0.25 * SR); tex[-fade:] *= np.linspace(1, 0, fade) ** 2
        stems["texture"] = tex / np.max(np.abs(tex))
        base["texture"] = 0.12
    meter = pyln.Meter(SR)
    # Loudness loop: normalise with one shared gain; if the sum overshoots -1 dBTP,
    # tame transients INSIDE each stem (per-stem limiter), never on the master bus,
    # so mix == sum(gain_i * stem_i) stays exact.
    def measure():
        raw = sum(base[k] * stems[k] for k in stems)
        g = 10 ** ((-16 - meter.integrated_loudness(raw)) / 20)
        gains = {k: base[k] * g for k in stems}
        return gains, true_peak_db(sum(gains[k] * stems[k] for k in stems))

    gains, tp = measure()
    for _ in range(12):
        if tp <= -1.1:
            break
        for k in stems:  # pull each stem's peaks down by the overshoot (+ margin)
            stems[k] = limit(stems[k], 10 ** ((-(tp + 1.4)) / 20) * np.max(np.abs(stems[k])))
        gains, tp = measure()  # always re-measure after limiting
    if tp > -1.0:  # last resort: lower overall gain, report it as a warning
        gains = {k: v * 10 ** ((-1.05 - tp) / 20) for k, v in gains.items()}
    mix = sum(gains[k] * stems[k] for k in stems)
    for k, y in stems.items():
        sf.write(f"{out}/stem_{k}.wav", y.astype(np.float32), SR, subtype="FLOAT")
    sf.write(f"{out}/mix.wav", mix.astype(np.float32), SR, subtype="FLOAT")
    recon = sum(gains[k] * sf.read(f"{out}/stem_{k}.wav")[0] for k in stems)
    mix_r = sf.read(f"{out}/mix.wav")[0]
    resid = 20 * np.log10(np.sqrt(np.mean((recon - mix_r) ** 2)) / np.sqrt(np.mean(mix_r ** 2)))
    report = dict(style=style, requested_s=duration, delivered_s=len(mix_r) / SR,
                  length_err_s=abs(len(mix_r) / SR - duration),
                  lufs=round(meter.integrated_loudness(mix_r), 2), true_peak_dbtp=round(true_peak_db(mix_r), 2),
                  stem_sum_residual_db=round(resid, 1), gains={k: round(v, 4) for k, v in gains.items()},
                  bpm=plan["bpm"], bars=plan["bars"], sections=plan["sections"])
    json.dump(dict(report, plan=plan), open(f"{out}/manifest.json", "w"), indent=1)
    return report


if __name__ == "__main__":
    for style, dur in [("cinematic", 20.0), ("lofi", 30.0), ("corporate", 20.0), ("corporate", 7.3)]:
        print(json.dumps(run(style, dur, 42, f"out/{style}_{dur}")))
