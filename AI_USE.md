# AI_USE.md — IncuBrix Assessment 1: AI Background Music Engine

Candidate: Srikanth
This file lists every AI tool used to build this submission, what it was used for, and what I did myself.
It is kept as a running log and updated each working session.

## 1. AI tools used

| Tool | Version / plan | Used for |
|---|---|---|
| Claude (Anthropic), via claude.ai | Claude Opus 5.5 | Reading and comparing the four briefs; choosing the problem statement; designing the architecture; writing and debugging code; drafting documentation |
| ChatGPT (OpenAI) | (fill in model) | Second opinion on the problem-statement choice |

AI models used *inside* the product at runtime (not coding assistants) are listed separately in SOURCES.md.

## 2. How the work was divided

- **AI-generated:** first drafts of code, tests and documentation, written by Claude from my instructions and the brief.
- **My work:** choosing the approach, reviewing and running every piece of code, listening checks on all audio, deciding what to keep or change, and filling in the Submission Form.
- **Verification:** every number reported in REPORT.md and the Submission Form comes from scripts in this repository, not from AI estimates.

## 3. Session log

### 2026-11-17 — choice of problem statement and feasibility prototype

| What | AI's role | My role | Evidence |
|---|---|---|---|
| Compared PS1–PS4 and the four Growth Engineer options | Claude summarised the briefs and ranked them by risk; ChatGPT critiqued that ranking | Read the briefs, weighed both views, chose PS1 + Growth Option 3 | (link to chat export) |
| Identified the stem-sum risk | ChatGPT pointed out that master-bus processing breaks "mix = sum of stems"; Claude proposed per-stem limiting instead | Accepted the design rule | `prototype/compose.py` |
| Prototype `prototype/compose.py` | Claude wrote the bar-planned MIDI composer, per-stem rendering with FluidSynth + FluidR3_GM (MIT), loudness loop and per-stem limiter | Reviewed the code; listened to the outputs | `prototype/out/*/manifest.json` |
| Licence check | Claude found that the preinstalled TimGM6mb soundfont is GPL-2 and switched to FluidR3_GM (MIT) | Confirmed the licence text | SOURCES.md |
| Measured results | Script output (no AI estimates): length error 0.000 s; stems-sum residual −149 dB; −16.3 to −16.9 LUFS; true peak −1.4 to −1.7 dBTP | Ran it | `prototype/out/*/manifest.json` |

### 2026-11-18 — full service, deployment, measurements and documentation

| What | AI's role | My role | Evidence |
|---|---|---|---|
| Service (`musicengine/`): API, Redis queue, workers, storage, planner adapters, ducking, regenerate-one-stem, batch runner | Claude wrote the code and tests from the brief's Integration Standard | Reviewed the design (stems rendered separately, no master-bus processing), ran the tests, chose what to keep | `tests/`, `openapi.yaml` |
| Deployment to Azure | Claude wrote `docker-compose.prod.yml`, `deploy/Caddyfile`, `deploy/setup_server.sh` and diagnosed each failure from logs I pasted | Created the Azure VM, ran every command on the server, kept the keys and token private | `deploy/`, section 4 below |
| Measurements | Claude wrote `scripts/evidence.py` and `scripts/pack_results.py`; every number is printed by these scripts or the batch runner, never estimated | Ran them locally and on the live demo | `results/` |
| Section-timing margin | While checking results, Claude found one section change exactly 0.5 s from its request (the brief's limit) and tightened the bar-snap rule to 0.25 s, with a test | Approved the change | `musicengine/composer.py`, `tests/test_unit.py` |
| Licence review | Claude checked every dependency's licence; found that the manifest called Debian's FFmpeg an "LGPL build" (it is GPL, run as a separate program) and corrected it; documented Redis 7.4+ and MinIO licences | Read SOURCES.md | `SOURCES.md` |
| README, REPORT, SOURCES | Claude drafted them from the measured results | Checked them against the results and edited | `README.md`, `REPORT.md`, `SOURCES.md` |

## 4. Things AI got wrong (and how they were fixed)

| Date | Problem | Fix |
|---|---|---|
| 2026-11-17 | First prototype missed the loudness target by up to 4.5 dB because drum transients hit the true-peak ceiling | Added a lookahead limiter to each stem before summing |
| 2026-11-17 | My listening check: "corporate" was too upbeat and "lo-fi" did not sound like lo-fi | Corporate: 112 to 96 BPM, broken-chord piano, shaker and soft claps. Lo-fi: 9th chords, swung and humanised boom-bap, per-stem low-pass filter, generated vinyl-crackle stem |
| 2026-11-17 | My listening check on v2: lo-fi should be more relaxed and monotonous; corporate approved | Lo-fi: ~70 BPM, a single steady energy level (the loop repeats), softer drums and keys, low-pass lowered from 2.6 kHz to 2 kHz |
| 2026-11-17 | Loudness loop stopped on a stale measurement, so lo-fi came out at -17.65 LUFS (outside the 1 LU tolerance) | Re-measure after every limiting pass; now -16.24 LUFS |
| 2026-11-18 | Docker images: MinIO's official image no longer exists on Docker Hub; workers crashed in the container because pretty_midi imports pkg_resources | Switched to Chainguard's MinIO build (configurable); pinned setuptools<81. Found by deploying to the real server, not by the in-sandbox tests (lesson: run the test pack inside the built image) |
| 2026-11-18 | On the server, the OpenAPI contract test failed (29/30) and the live batch hit the API's own 20/min rate limit (20/25) | Contract regenerated with Python 3.12, the same as the image (3.13 words HTTP 422 differently); starlette pinned; the `tests` service now shares the API image (it had been running a stale image that `up --build` never rebuilt); batch runner waits for Retry-After on 429. Result: 30/30 tests inside the deployed image, 25/25 cases behave as specified on the live URL |
| 2026-11-19 | My test of the live demo: `/docs` had no way to enter the bearer token, and a video (MP4) used as the voiceover was reported as "no speech" | OpenAPI now declares bearer auth (Authorize button). Narration is decoded from a temporary file instead of a pipe (MP4 keeps its index at the end of the file, and ffmpeg read no samples from a pipe without raising an error); a file with no audio now fails with `NARRATION_UNREADABLE`. Regression tests added (36 tests) |
| 2026-11-19 | I asked for a simple UI for trying the engine | Claude wrote `/ui` (one static page calling the same `/api/v1` routes with the user's token): prompt presets, length, mood changes, voiceover upload, mix and per-stem players, "new take" per stem. Checked end to end in headless Chrome before deploying |
