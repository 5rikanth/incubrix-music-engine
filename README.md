# IncuBrix AI Background Music Engine

This service turns a mood prompt and a video's timing into an **original instrumental track** that is exactly the requested length. Each job returns:

- `mix.wav` and `mix.mp3`
- `stems/*.wav`: 3 to 5 separate instrument parts
- `mix_ducked.wav` (only when a voiceover is supplied)
- `music_manifest.json`: tempo, key, beat and bar grid, stem gains, loudness, timings, cost and rights
- `composition.mid`

**Live demo:** `https://172-198-78-77.sslip.io` (web UI at `/ui`; API docs at `/docs`: click **Authorize** and paste the bearer token from the Submission Form)
**Report:** [REPORT.md](REPORT.md) · **Sources and licences:** [SOURCES.md](SOURCES.md) · **AI use:** [AI_USE.md](AI_USE.md) · **API contract:** [openapi.yaml](openapi.yaml)

## How it works

The engine writes music as notes, not audio. Each instrument part (harmony, bass, melody, drums, and for some styles a texture layer) is written as its own MIDI part. All parts share one tempo, key and bar grid, and each part is rendered **separately** through FluidSynth with the MIT-licensed FluidR3_GM soundfont. Because every stem is rendered on its own and there is no processing on the summed mix, `mix = Σ gain_i × stem_i` exactly (residual around −128 dB). The gains are recorded in the manifest.

```mermaid
flowchart LR
    C[Client / IncuBrix editor] -->|POST /api/v1/music/jobs<br/>Idempotency-Key, Bearer token| API[FastAPI service]
    API -->|202 job_id| C
    API -->|enqueue| Q[(Redis<br/>queue + job state)]
    Q --> W1[Worker 1]
    Q --> W2[Worker N]
    subgraph Worker pipeline
      P[1 Planner<br/>rules / Gemini / OpenAI / mock] --> G[2 Grid<br/>tempo so the piece<br/>ends on a bar line]
      G --> CMP[3 Composer<br/>one MIDI part per instrument]
      CMP --> R[4 Render each part<br/>FluidSynth + FluidR3_GM]
      R --> M[5 Per-stem limiter + gains<br/>-16 LUFS, ≤ -1 dBTP]
      M --> D[6 Optional ducking<br/>under narration]
      D --> MF[7 Measure + manifest]
    end
    W1 --- P
    MF -->|WAV, MP3, stems, manifest| S[(MinIO / any S3)]
    C -->|GET /api/v1/jobs/id| API
    S -->|presigned download links| C
    MF -.->|HMAC-signed callback| C
```

| Step | Module | What it does |
|---|---|---|
| Plan | `musicengine/planner/` | Turns the prompt into style, mood per section, tempo feel and warnings (contradictions, vocals asked for, named artists, other languages). The default `rules` planner needs no API key. Gemini and OpenAI adapters are optional and fall back to the rules planner if they fail. |
| Grid | `musicengine/composer.py` (`choose_grid`, `snap_sections`) | Picks a tempo so the piece ends on a bar line with time to ring out, and snaps section starts to the nearest beat. |
| Compose | `musicengine/composer.py`, `theory.py`, `styles.py` | Writes chord progression, bass line, melody motif and drum pattern per section for 12 styles. Energy changes at each section. |
| Render | `musicengine/audio.py` (`render_stems`) | Renders each MIDI part separately, so stems never contain other instruments. |
| Master | `musicengine/audio.py` (`master`, `limit`) | Applies a lookahead limiter to each stem, sets gains to hit the target loudness (pyloudnorm, ITU-R BS.1770) and checks true peak with 4× oversampling. |
| Duck | `musicengine/ducking.py` | Detects speech, then applies a gain curve with lookahead, attack 60 ms and release 400 ms. The default dip is 10 dB; the curve is saved in the manifest. |
| Store | `musicengine/storage.py` | Stores files in S3 (MinIO by default) or a local folder and returns presigned links. |

The 12 styles are cinematic, epic, lofi, corporate, electronic, acoustic, tense, playful, ambient, hiphop, rock and jazz. `GET /api/v1/styles` lists them with descriptions.

## Quick start (under 10 commands)

```bash
git clone https://github.com/5rikanth/incubrix-music-engine.git && cd incubrix-music-engine
cp .env.example .env                                  # defaults work locally, no API keys needed
docker compose up -d --build                          # API + 2 workers + Redis + MinIO
curl -s localhost:8000/ready                          # {"status":"ready",...}
curl -s -X POST localhost:8000/api/v1/music/jobs -H 'Content-Type: application/json' \
     -H 'Idempotency-Key: demo-1' -d '{"prompt":"warm acoustic pop, builds to an uplifting finish","duration_s":45,"seed":42}'
curl -s localhost:8000/api/v1/jobs/<job_id>           # status, progress 0-100, download links
docker compose run --rm tests                         # all 36 tests (unit, integration, end-to-end), no keys
```

Open `http://localhost:8000/ui` for a one-page web UI (prompt, length, mood changes, voiceover; plays the mix and each stem), or `http://localhost:8000/docs` to try every route.

## Tests and batch runner

```bash
docker compose run --rm tests                                           # 36 tests, no API keys
python -m musicengine.batch --input tests/cases --out results/run1 \
       --api http://localhost:8000 [--token T] [--skip-audio]           # 25 test inputs
python -m scripts.evidence --api http://localhost:8000 --out results/evidence.json  # determinism, regenerate, ducking
python -m scripts.export_openapi                                        # regenerate openapi.yaml (run with Python 3.12)
```

The batch runner reads a folder of `*.json` requests, or one `.json`/`.jsonl` file. For each case it writes `request.json`, `status.json` and every output file into `<out>/<case>/`. It also writes `summary.csv` and `summary.json`. Failed and rejected cases are kept. A request file may carry `"_headers"` (for example `X-Fault-Inject`) to test failures.

What the tests cover: validation errors, 404s, idempotency (same key → same job; same key with a different body → 409), two jobs at once, auth, the full job end to end, regenerating one stem, ducking with an uploaded narration (and with silent or continuous narration), retry then failure on render errors, planner provider failure with fallback, exact length, stem sum, loudness and the OpenAPI file matching the service.

## API

| Method and path | Purpose |
|---|---|
| `POST /api/v1/music/jobs` | Start a job (202 with `job_id`, `status_url`). Header `Idempotency-Key` is supported on every POST. |
| `POST /api/v1/music/jobs/{job_id}/regenerate` | Regenerate one stem (`{"stem":"drums","stem_seed":99}`). The other stem files stay byte-identical. |
| `GET /api/v1/jobs/{job_id}` | Status (`queued`, `running`, `succeeded`, `failed`), progress 0–100, warnings, error, result links |
| `POST /api/v1/uploads` | Upload a narration file; returns an `upload://` reference for `narration_url` |
| `GET /api/v1/styles` | Available styles |
| `GET /health`, `GET /ready` | Liveness; readiness (Redis, storage, soundfont) |

Optional `callback_url`: when the job ends, the final status is POSTed with `X-IncuBrix-Signature: sha256=<HMAC-SHA256 of the body with CALLBACK_SECRET>`.

Logs are one JSON object per line with `timestamp`, `level`, `message`, `job_id` and `correlation_id`. `correlation_id` comes from the request's `X-Correlation-Id` header, or is generated and returned in the same header.

### Error codes

Every error has this shape: `{"error": {"code", "message", "retryable", "details"}}`.

| Code | HTTP | Retryable | Meaning |
|---|---|---|---|
| `VALIDATION_ERROR` | 422 | no | The request body or a parameter is invalid; `details.errors` lists each field |
| `UNAUTHORIZED` | 401 | no | Missing or wrong bearer token |
| `RATE_LIMITED` | 429 | yes | Too many POSTs from this client; wait `Retry-After` seconds |
| `NOT_FOUND` | 404 | no | Unknown job, file or route |
| `IDEMPOTENCY_KEY_REUSED` | 409 | no | The key was already used with a different body |
| `JOB_NOT_READY` | 409 | yes | Regenerate: the source job has not succeeded yet |
| `STEM_NOT_FOUND` | 404 | no | Regenerate: no stem with that name in the job |
| `UPLOAD_TOO_LARGE` | 413 | no | Upload is over `NARRATION_MAX_BYTES` |
| `SERVICE_UNAVAILABLE` | 503 | yes | Redis or storage is not reachable |
| `INTERNAL_ERROR` | 500 | yes | Unexpected server error |
| `RENDER_FAILED` | in job | yes | Audio rendering failed after `MAX_ATTEMPTS` tries |
| `ENCODE_FAILED` | in job | yes | MP3 encoding failed |
| `NARRATION_FETCH_FAILED` | in job | yes | The narration URL could not be downloaded |
| `NARRATION_URL_INVALID` | in job | no | `narration_url` is not `http(s)://` or `upload://` |
| `NARRATION_TOO_LARGE` | in job | no | The narration file is over the limit |
| `NARRATION_UNREADABLE` | in job | no | The narration file has no readable audio (not an audio or video file) |
| `SOURCE_JOB_NOT_READY` | in job | no | Regenerate: the source job had not succeeded |
| `CLIPPING_DETECTED` | in job | no | Safety check: the mix would clip |

### Warning codes (job succeeded, but the engine changed or ignored something)

| Code | When |
|---|---|
| `VOCALS_NOT_SUPPORTED` | The prompt asks for vocals, singing or rap. Output stays instrumental. |
| `REFERENCE_NOT_COPIED` | The prompt names a real song or artist. Only broad genre and mood are used. |
| `PROMPT_CONTRADICTORY` | The prompt has opposite moods (for example "calm but aggressive"). The engine says which one it chose. |
| `STYLE_DEFAULTED` | The prompt has no recognisable genre or mood words. The `corporate` style is used. |
| `PROMPT_LANGUAGE_PARTIAL` | The prompt is not in English. Known mood words are understood; the rest are ignored. |
| `KEY_NOT_UNDERSTOOD` | The `key` value could not be parsed. The style default is used. |
| `SECTIONS_TOO_CLOSE` | Sections are less than `MIN_SECTION_GAP_S` apart. They are merged. |
| `SECTION_AFTER_END` | A section starts after the end of the track. It is dropped. |
| `TEMPO_ADJUSTED_FOR_LOOP` | `loopable`: the tempo was nudged so the loop holds whole bars. |
| `RENDER_RETRIED` | Rendering failed once and succeeded on retry. |
| `PLANNER_FALLBACK` | The AI planner failed or timed out. The rules planner was used. |
| `NO_SPEECH_DETECTED` | The narration has no speech. `mix_ducked.wav` equals the mix. |
| `NARRATION_CONTINUOUS` | Speech covers over 90% of the narration. The music stays ducked most of the time. |
| `LOUDNESS_OFF_TARGET` | The measured loudness is more than 1 LU from the target. |

Fault injection for demos and tests (only when `ALLOW_FAULT_INJECTION=true`): header `X-Fault-Inject: planner_timeout | render_error_once | render_fatal`.

## Settings

All settings are environment variables, read by `musicengine/config.py`. `.env.example` lists every one with its default.

| Group | Variables |
|---|---|
| Service | `APP_VERSION`, `LOG_LEVEL`, `PUBLIC_BASE_URL`, `API_TOKEN` (empty = no auth), `RATE_LIMIT_PER_MINUTE` (POSTs per IP, default 20), `ALLOW_FAULT_INJECTION`, `API_PORT`, `WORKERS` |
| Queue and state | `REDIS_URL`, `REDIS_IMAGE`, `QUEUE_NAME`, `JOB_TTL_S`, `WORKER_POLL_S`, `MAX_ATTEMPTS` |
| Storage | `STORAGE_BACKEND` (`s3` or `local`), `LOCAL_STORAGE_DIR`, `S3_ENDPOINT_URL`, `S3_PUBLIC_ENDPOINT_URL`, `S3_BUCKET`, `S3_ACCESS_KEY`, `S3_SECRET_KEY`, `S3_REGION`, `LINK_EXPIRY_S`, `MINIO_IMAGE`, `MINIO_PORT`, `MINIO_CONSOLE_PORT` |
| Audio | `SOUNDFONT_PATH`, `DEFAULT_SAMPLE_RATE`, `DEFAULT_TARGET_LUFS`, `TRUE_PEAK_CEILING_DBTP`, `MIN_DURATION_S`, `MAX_DURATION_S`, `MIN_SECTION_GAP_S`, `DUCK_DB`, `NARRATION_MAX_BYTES`, `NARRATION_TIMEOUT_S` |
| Planner | `PLANNER_PROVIDER` (`rules`, `mock`, `gemini` or `openai`), `PLANNER_MODEL`, `PLANNER_TIMEOUT_S`, `GEMINI_API_KEY`, `OPENAI_API_KEY` |
| Callbacks | `CALLBACK_SECRET`, `CALLBACK_TIMEOUT_S` |
| Cost model | `COMPUTE_COST_PER_HOUR_USD`, `PLANNER_COST_PER_CALL_USD` |

## Deploying (how the live demo runs)

The demo is one Azure VM (B2als_v2: 2 vCPU, 4 GB RAM, Ubuntu 24.04, India South Central). `docker-compose.prod.yml` adds Caddy for automatic HTTPS (Let's Encrypt), and `deploy/setup_server.sh` installs Docker, writes a `.env` with random secrets and starts everything:

```bash
bash deploy/setup_server.sh              # on a fresh Ubuntu VM with ports 80/443 open
alias dc='sudo docker compose -f docker-compose.yml -f docker-compose.prod.yml'
dc up -d --build && dc run --rm tests     # deploy and test inside the deployed image
```

Secrets live only in the server's `.env`. That file is never committed and is excluded by `.gitignore`.

## Repository layout

```
musicengine/      service code (api, worker, jobs, pipeline, planner/, composer, audio, ducking, storage, config)
tests/            pytest suite + tests/cases/ (12 core and 13 hard-case requests)
scripts/          export_openapi.py, evidence.py
deploy/           Caddyfile, setup_server.sh
prototype/        the first feasibility script (kept for history)
results/          batch-runner outputs used in REPORT.md
```
