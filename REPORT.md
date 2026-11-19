# REPORT — AI Background Music Engine for Video

Candidate: Srikanth · Repository: `5rikanth/incubrix-music-engine` · Live demo: `https://172-198-78-77.sslip.io`
Every number below comes from a file in `results/`; the [evidence index](#evidence-index) at the end links each claim to its file.

## 1. The problem and the decision that shapes everything

The brief's hard part is **real stems**: separate instrument parts that add up to the mix, and not one mix split into bands. That requirement, together with exact length and commercial safety, decided the approach.

| Approach considered | Real stems? | Exact length and section timing | Commercial safety | Cost | Verdict |
|---|---|---|---|---|---|
| A. Text-to-music model (one mixed file), then a source-separation model | No. Separation estimates parts from a mix, so stems bleed into each other and do not sum exactly. | Hard: models generate fixed chunks, so the track must be cut or stretched to fit. | Depends on the model. Well-known open weights such as MusicGen are non-commercial (CC BY-NC); others have revenue-limited licences. | GPU needed | Rejected: fails "real stems" in spirit and risks the licence must-have |
| B. Hosted music API that returns stems | Depends on the provider (often separated, not generated per part) | Partly: API-defined lengths | Depends on each provider's terms | Per-track API fees; outside dependency | Rejected for the default path: we can't verify stems or terms well enough, and it adds per-track cost |
| **C. Symbolic (MIDI) composition, each part rendered separately with a licensed soundfont** | **Yes, by construction.** Each stem is rendered alone, so the mix is exactly their weighted sum. | **Exact.** The tempo is chosen so the piece ends on a bar line, and sections snap to beats. | **Yes.** All notes are written by our code; MIT soundfont; LGPL synthesiser | CPU only, about $0.0001 per minute of music | **Chosen** |

The cost of C is **sound quality**. A General MIDI soundfont sounds like good virtual instruments, not like a produced record or a neural model. That is the main thing I would improve next (section 6).

## 2. How it works (one request, end to end)

1. **API** (`musicengine/api.py`) validates the request, checks the bearer token, rate limit and `Idempotency-Key` (Redis `SET NX` plus a hash of the request), stores the job and returns **202** with a `job_id`.
2. **Worker** (`musicengine/worker.py`) takes the job from a Redis list with `BLMOVE` into a processing list. A heartbeat lets another worker recover the job if a worker dies.
3. **Planner** (`planner/rules.py`) maps the prompt to one of 12 styles, a mood and energy per section, and a tempo feel. It flags vocals, named songs and artists, contradictions, non-English prompts and bad sections as **warnings**, so nothing is ignored silently. The planner is behind an adapter (`rules` / `mock` / `gemini` / `openai`). If an AI planner fails or times out, the job falls back to `rules` and records `PLANNER_FALLBACK`.
4. **Grid** (`composer.choose_grid`) picks the tempo in the style's range so that a whole number of bars fills the duration, with the last bar for a final chord and ring-out. If the user fixes the tempo, the piece ends with a final hit on the last bar line and rings out to the exact length. For a loop, the tempo is nudged so the loop holds whole bars, and the ringing tail is wrapped back onto the start. Section starts snap to the nearest beat, or to the bar line when that is within 0.25 s.
5. **Composer** writes one MIDI part per role (harmony, bass, melody, drums, plus a texture for lo-fi) from seeded motifs over generic chord progressions. Energy per section changes the density, velocity and which parts play. Each role gets its own seed, `sha256(seed, role, stem_seed)`, which is what makes "regenerate one stem" possible.
6. **Render**: each part is rendered alone through FluidSynth with FluidR3_GM.
7. **Master**: each stem gets a lookahead peak limiter. The gains are then set so the sum hits the target loudness (pyloudnorm, BS.1770), and the true peak is checked with 4× oversampling, repeating until both hold. There is **no processing on the summed bus**, so the mix equals `Σ gain_i·stem_i` exactly.
8. **Ducking** (optional) uses energy-based speech detection on the narration and a gain curve with 80 ms lookahead, 60 ms attack and 400 ms release. The default dip is −10 dB (configurable). The curve is stored in the manifest.
9. **Measure and store**: the pipeline measures length, loudness, true peak, the stem-sum residual, stem bleed and clicks at section changes, then writes the manifest and uploads everything to MinIO/S3. The status shows presigned links. An optional callback is signed with HMAC-SHA256.

## 3. What works: measured numbers

All 25 test inputs were run with the batch runner through the full service. The local run (`results/local-2026-11-18/`) used 2 vCPUs (Intel Xeon, 2.1 GHz) with 2 workers. The same 25 cases were run again on **19 Nov against the live demo URL** (Azure B2als_v2, 2 vCPU AMD, 4 GB; `results/live-2026-11-19/`): every case had the same status, warnings, tempo and key as the local run; length error 0.000 s, loudness −16.65 to −16.00 LUFS, true peak −1.05 dBTP worst, residual −126.8 dB worst. The evidence script (determinism, regenerate one stem, ducking) gave identical results on the live server.

**Must-have numbers over the 23 cases that produce audio:**

| Metric | Result | Brief's limit |
|---|---|---|
| Length error (mix and every stem) | **0.000 s** max | ≤ 0.05 s |
| Integrated loudness | **−16.67 to −16.00 LUFS** (21 of 23 at exactly −16.0) | −16 ± 1 LU |
| True peak | **−1.05 dBTP** worst (range −3.78 to −1.05) | ≤ −1 dBTP |
| Stem sum vs mix (residual) | **−126.9 dB** worst (range −132.3 to −126.9) | "equals the sum" |
| Stems per track | 3 (ambient), 4 (most styles), 5 (lo-fi, with the vinyl texture) | ≥ 3 |
| Sample rate | 48 kHz, 24-bit WAV | 48 kHz |
| Bleed between stems (largest correlation of a stem with any other) | **0.066** max, 0.012 median | measured (Outstanding) |
| Section change vs requested time | **0.31 s** max, every change on a beat | within 0.5 s, on a beat |

**Core level:** 12 distinct prompts give 12 different styles, with tempo, instruments and groove matching the description, from 10 s (rock) to 180 s (epic). I checked every style by ear. My first listening found "corporate" too upbeat and "lo-fi" not lo-fi enough; both were reworked (AI_USE.md, 17 Nov).

**Advanced level:**

| Item | Evidence | Result |
|---|---|---|
| Follows section plan | `sections[]` in each manifest: requested and actual start, `on_beat`, active stems | all changes on a beat, ≤ 0.31 s from the request |
| One musical piece | one tempo, key and `beat_times_s` / `bar_times_s` grid shared by all stems | yes, by construction |
| Voiceover ducking | `results/local-2026-11-18/evidence.json` | music **−10.0 dB** under speech; **−0.6 dB** in a 1 s pause, so it comes back; unchanged before speech |
| Change one part | `evidence.json` | after regenerating drums: harmony, bass and melody files byte-identical; drums changed |
| Seamless loop | `hard08_seamless_loop` | ends exactly on a bar line, tail wrapped; click score at the loop point 0.21 (the worst at section changes is 1.9; 0 is perfectly smooth) |
| Determinism | `evidence.json` | same request and seed twice gives the same mix SHA-256 |

**Hard cases** (inputs in `tests/cases/hard*.json`, each with a folder in `results/`):

| Case | What the engine did |
|---|---|
| 5 s track / 300 s track | both exact length; 300 s took 80 s to make |
| "calm but aggressive" | chose one mood and warned `PROMPT_CONTRADICTORY` |
| Real song and artist, asks for vocals | instrumental; `VOCALS_NOT_SUPPORTED`, `REFERENCE_NOT_COPIED` (names the artist, says only broad genre and mood are used) |
| Sections < 1.5 s apart, a section after the end | merged with `SECTIONS_TOO_CLOSE`, dropped with `SECTION_AFTER_END` |
| Hindi prompt / Spanish prompt | known mood words understood; `PROMPT_LANGUAGE_PARTIAL` |
| Narration with no speech / continuous speech | `NO_SPEECH_DETECTED` / `NARRATION_CONTINUOUS` (API tests `test_narration_without_speech_is_reported`, `test_continuous_narration_is_reported`) |
| Same Idempotency-Key twice / two jobs at once | same `job_id`, work done once; different body with the same key gives 409 `IDEMPOTENCY_KEY_REUSED`; parallel jobs independent (API tests) |
| Renderer fails once / always | `RENDER_RETRIED`, then success / job `failed` with `RENDER_FAILED`, `retryable: true` |
| Planner times out | falls back to rules, `PLANNER_FALLBACK`, job succeeds |
| 4 s requested | 422 `VALIDATION_ERROR` naming the field and limit |

**Production numbers:**

| Measure | Value |
|---|---|
| Time to make 60 s of music, first job after a worker starts ("cold") | 8.5 s (cinematic). Cold and warm are the same, because there is no model to load; the soundfont loads per render in well under a second. |
| Time to make 60 s of music, warm, 4 styles | 8.8 to 13.3 s (mean 10.8 s); about 5.5× faster than real time |
| Where the time goes | mastering (limiter and true-peak loop) about two-thirds, rendering about one-fifth, planning and composing < 0.1% |
| Throughput, one 2-vCPU server with 2 workers | 1,125 s of music in 131 s of wall time, so **8.6 minutes of music per minute** |
| Jobs at once per server | 2 (one per vCPU; the work is CPU-bound). More jobs wait in the queue; add workers or servers to scale. |
| Cost per minute of music | about **$0.0001** (VM at about $0.04/hour × 10.8 s of compute). No API or model fees. The VM costs about $0.04/hour whether busy or idle. |
| Live demo, brief's example request (45 s) | 45.0 s, −16.0 LUFS, −1.22 dBTP, residual −127.6 dB, made in 5.2 s |

## 4. What does not work, or only partly

- **Sound quality has a ceiling.** General MIDI instruments are clean but not "produced". Strings, horns and piano are convincing at background level; guitars and synths are the weakest. A listener can tell it is not a studio recording.
- **Prompt understanding is keyword-based.** The rules planner understands genre and mood words in English, plus some Hindi and Spanish mood words, and says when it understood only part of the prompt. Nuanced descriptions ("like a rainy Tokyo night") reduce to the nearest style. The Gemini and OpenAI planner adapters exist but are off by default.
- **Two loudness results are not exactly −16.0** (electronic −16.67, playful −16.46). Both are within tolerance. Their drums are dense, so the true-peak ceiling is reached before full loudness. Rock at 10 s peaks at −3.78 dBTP: quieter peaks than needed, which is harmless.
- **Speech detection is energy-based.** It works on clean voiceovers. Loud music beds or noisy recordings in the narration file could be mistaken for speech.
- **Very slow tempos.** Only the ambient style can drop below 60 BPM. There, snapping a section to the nearest beat can be up to 0.51 s from the requested time. All 25 test cases stayed at or below 0.31 s.
- **Outstanding level is not claimed.** I did not run CLAP prompt-match scoring or a blind listening test with 5 people, and I implemented only one approach, so there is no measured A-vs-B comparison.

## 5. Safety of the output

No audio from existing music is used anywhere. Every note is written by the composer from seeded random motifs over generic chord progressions, and the instrument sounds come from the MIT-licensed FluidR3_GM soundfont. A prompt that names a song or artist only influences broad genre and mood, and the job warns with the name. The manifest marks every output `"ai_generated": true` and lists every component with its licence. See SOURCES.md.

## 6. What I would do next

1. **Better instruments, same architecture.** Swap the GM soundfont for commercially licensed sample libraries (SFZ or SoundFont), or add a neural per-stem "timbre transfer" pass that keeps the notes and stems while improving sound.
2. **Measure quality properly.** Run CLAP (LAION, an independent audio-text model) for prompt match, and a blind A/B test with 5 or more listeners against a plain baseline.
3. **Use the AI planner where it helps**, mainly for long or non-English prompts. Keep the rules planner as the guaranteed fallback.
4. **Speed up mastering** (two-thirds of the time) with one-pass gain solving instead of the iterative limiter loop. Move to a non-burstable VM for steady load.
5. **Speech detection with a small VAD model** (for example Silero VAD, MIT) instead of energy.

## Evidence index

| Claim | File |
|---|---|
| All 25 cases: status, warnings, length, LUFS, true peak, residual, timings | `results/local-2026-11-18/summary.csv` |
| Per case: request, status, manifest, MIDI, MP3 mix, logs | `results/local-2026-11-18/<case>/` |
| Determinism, regenerate one stem, ducking | `results/local-2026-11-18/evidence.json` (from `scripts/evidence.py`) |
| Full service logs (JSON, with job_id and correlation_id) | `results/local-2026-11-18/service_logs.jsonl` |
| Live demo run (same 25 inputs against the public URL, 19 Nov) | `results/live-2026-11-19/` (made by `deploy/live_run.sh`) |
| Test suite (36 tests) | `tests/`; run `docker compose run --rm tests` |
| WAV mixes and stems | not committed (about 1 GB); regenerate any case from its `request.json` with the batch runner, locally or on the live demo (the same request and seed give the same mix, `evidence.json`) |
| Problems found and fixed | `AI_USE.md` |
