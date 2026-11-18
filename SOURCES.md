# SOURCES.md: everything this service uses, and its licence

**Summary.** The default path uses no AI music model, no samples or loops, and no recordings of existing music. Every note is written by this repository's code. Instrument sounds come from an MIT-licensed soundfont. All shipped Python code depends only on permissive (MIT, BSD, Apache) or LGPL libraries. Copyleft or source-available servers (MinIO, Redis 7.4+, FFmpeg's GPL build) run only as **separate, unmodified programs** that the service talks to over a network protocol or a command line. None of these licences apply to the generated audio. Each item below links to its licence or terms.

AI coding assistants used to *build* this repository are listed in [AI_USE.md](AI_USE.md), not here.

## 1. Default generation path (what makes the music)

| Component | Role | Licence | Commercial use of output | Link |
|---|---|---|---|---|
| This repository's composer (`musicengine/`) | Writes every note: chords, bass, melody and drums from seeded motifs over generic progressions | Candidate's own code | Yes: original composition | — |
| FluidR3_GM soundfont (Debian `fluid-soundfont-gm`), by Frank Wen | Instrument sounds | MIT ("I hereby release Fluid under the MIT license") | Yes | https://packages.debian.org/stable/fluid-soundfont-gm |
| FluidSynth 2.x (Debian `fluidsynth`) | Software synthesiser that renders each MIDI part | LGPL-2.1+ (dynamically linked, unmodified) | Yes: the LGPL does not cover audio it renders | https://github.com/FluidSynth/fluidsynth/blob/master/LICENSE |
| pyfluidsynth 1.3.4 | Python binding to FluidSynth | LGPL-2.1 | Yes | https://github.com/nwhitehead/pyfluidsynth |
| pretty_midi 0.2.10, mido 1.3 | MIDI data structures | MIT | Yes | https://github.com/craffel/pretty-midi/blob/main/LICENSE.txt · https://github.com/mido/mido/blob/main/LICENSE |
| pyloudnorm 0.1.1 | ITU-R BS.1770 loudness meter | MIT | Yes | https://github.com/csteinmetz1/pyloudnorm/blob/master/LICENSE |
| NumPy 2.2, SciPy 1.15 | Signal processing (limiter, resampling for true peak, filters) | BSD-3-Clause | Yes | https://numpy.org/doc/stable/license.html · https://github.com/scipy/scipy/blob/main/LICENSE.txt |
| soundfile 0.13 (libsndfile) | WAV reading and writing | BSD-3-Clause (libsndfile LGPL-2.1) | Yes | https://github.com/bastibe/python-soundfile/blob/master/LICENSE |
| FFmpeg (Debian package) with LAME | MP3 encoding, narration decoding; run as a separate command-line process | Debian's FFmpeg is a GPL-2.0+ build; LAME is LGPL-2.0 | Yes: neither licence applies to the audio files it produces, and the service does not link FFmpeg | https://ffmpeg.org/legal.html · https://lame.sourceforge.io/license.txt |

**No copying of existing music.** The composer never reads audio or MIDI from outside the repository. Prompts that name a song or artist only affect the broad style and mood, and the job returns a `REFERENCE_NOT_COPIED` warning naming the reference. Requests for vocals return `VOCALS_NOT_SUPPORTED`. Output is always instrumental.

**AI labelling.** Every manifest contains `"ai_generated": true`, a label, and a `rights` block listing these components.

## 2. Optional AI planner providers (off by default)

The planner turns the prompt into a small JSON plan (style name, mood per section, tempo feel). It never produces audio. The default `PLANNER_PROVIDER=rules` uses no external service. The adapters below are only called if a key is configured, and they fall back to `rules` on any failure.

| Provider | Adapter | Terms (commercial use of outputs) |
|---|---|---|
| Google Gemini API | `planner/__init__.py` (`gemini`) | Gemini API Additional Terms: https://ai.google.dev/gemini-api/terms |
| OpenAI API | `planner/__init__.py` (`openai`) | OpenAI Services Agreement / Terms of Use: https://openai.com/policies/ |
| Mock | `mock` | Built in; used by tests, no network |

The live demo runs with `rules`, so no prompts are sent to any AI provider.

## 3. Service and infrastructure

| Component | Role | Licence | Notes | Link |
|---|---|---|---|---|
| FastAPI 0.115, Starlette 0.41, Uvicorn 0.34 | HTTP API | MIT / BSD-3 / BSD-3 | | https://github.com/fastapi/fastapi/blob/master/LICENSE |
| Pydantic 2.10, pydantic-settings 2.7 | Validation, settings | MIT | | https://github.com/pydantic/pydantic/blob/main/LICENSE |
| python-multipart 0.0.20 | File uploads | Apache-2.0 | | https://github.com/Kludex/python-multipart/blob/master/LICENSE.txt |
| redis-py 5.2 | Redis client | MIT | | https://github.com/redis/redis-py/blob/master/LICENSE |
| boto3 1.35 | S3 client | Apache-2.0 | | https://github.com/boto/boto3/blob/develop/LICENSE |
| httpx 0.28 | HTTP client (narration fetch, callbacks, batch runner) | BSD-3 | | https://github.com/encode/httpx/blob/master/LICENSE.md |
| PyYAML 6.0 | openapi.yaml export | MIT | | https://github.com/yaml/pyyaml/blob/main/LICENSE |
| Redis server (`redis:7-alpine` image) | Job queue and state | Redis ≤ 7.2: BSD-3. Redis 7.4+: RSALv2 / SSPLv1 (source-available) | Runs unmodified as its own container and is reached only over the Redis protocol. For a production distribution, set `REDIS_IMAGE=valkey/valkey:8-alpine` (Valkey, BSD-3, drop-in compatible). | https://redis.io/legal/licenses/ · https://github.com/valkey-io/valkey/blob/unstable/COPYING |
| MinIO (Chainguard build, `cgr.dev/chainguard/minio`) | S3-compatible object storage in docker compose | AGPL-3.0 | Separate, unmodified container reached only over the S3 HTTP API with boto3; no MinIO code is in the service. The brief allows MinIO in the compose file. Any S3 store (AWS S3, Cloudflare R2, Ceph, Azure via an S3 gateway) works via the `S3_*` settings. | https://github.com/minio/minio/blob/master/LICENSE · https://images.chainguard.dev/directory/image/minio/overview |
| Python 3.12 (`python:3.12-slim`, Debian) | Runtime image | PSF licence; Debian packages under their own free licences | | https://docs.python.org/3/license.html |
| Caddy 2 | HTTPS reverse proxy (live demo only) | Apache-2.0 | | https://github.com/caddyserver/caddy/blob/master/LICENSE |
| Let's Encrypt | TLS certificate for the demo | Free; Subscriber Agreement | | https://letsencrypt.org/repository/ |
| sslip.io | DNS name for the demo's IP address | Free public service | | https://sslip.io/ |
| Microsoft Azure (B2als_v2 VM, India South Central, Azure for Students credit) | Hosting the live demo | Azure terms | about $0.04/hour; no other paid services | https://azure.microsoft.com/support/legal/ |

## 4. Tests and test data

| Component | Role | Licence |
|---|---|---|
| pytest 8.3 | Test runner | MIT (https://github.com/pytest-dev/pytest/blob/main/LICENSE) |
| fakeredis 2.26 | In-memory Redis for tests | BSD-3 (https://github.com/cunla/fakeredis-py/blob/master/LICENSE) |
| Test narration | Speech-like noise bursts generated in code (`tests/conftest.py`, `scripts/evidence.py`) | Own code: no real voice is used anywhere |
| Test prompts (`tests/cases/*.json`) | Written for this assessment. One prompt names a real artist only to test that nothing is copied. | Own work |

## 5. Not used (considered and rejected)

| Option | Why it is not in the default path |
|---|---|
| Meta MusicGen weights | CC BY-NC 4.0: non-commercial (https://github.com/facebookresearch/audiocraft/blob/main/LICENSE_weights) |
| Text-to-music model, then source separation (for example Demucs, MIT) | Separated stems are estimates from one mix, so they bleed and do not sum exactly. This fails the "real stems" requirement. |
| Hosted music APIs | Terms and stem quality vary by provider and add a per-track cost. Not needed for the must-haves. |
