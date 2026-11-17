# IncuBrix AI Background Music Engine

Turns a mood prompt and a video's timing into an original instrumental track, delivered as a finished mix plus separate instrument stems.

Status: **feasibility prototype** (`prototype/compose.py`). The full service (API, background jobs, Docker, storage) is in progress.

## Prototype

```bash
pip install pretty_midi pyfluidsynth pyloudnorm soundfile numpy scipy
sudo apt-get install fluidsynth fluid-soundfont-gm   # FluidR3_GM soundfont, MIT licence
cd prototype && python3 compose.py                   # writes out/<style>_<duration>/
```

Each output folder has `mix.wav`, one `stem_*.wav` per instrument and a `manifest.json` with the measured length, loudness, true peak and stem-sum residual.
