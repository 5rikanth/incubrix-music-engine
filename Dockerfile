FROM python:3.12-slim

# FluidSynth (synth), FluidR3_GM soundfont (MIT), FFmpeg (MP3 + narration decoding)
RUN apt-get update \
 && apt-get install -y --no-install-recommends fluidsynth fluid-soundfont-gm ffmpeg curl \
 && rm -rf /var/lib/apt/lists/*

WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY musicengine ./musicengine
COPY scripts ./scripts
COPY tests ./tests
COPY openapi.yaml pytest.ini ./

ENV PYTHONUNBUFFERED=1 SOUNDFONT_PATH=/usr/share/sounds/sf2/FluidR3_GM.sf2
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --retries=5 CMD curl -fs http://localhost:8000/health || exit 1
CMD ["uvicorn", "musicengine.api:app", "--host", "0.0.0.0", "--port", "8000"]
