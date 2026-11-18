"""Test setup: no API keys, no Redis server, no MinIO. fakeredis + local storage + in-process worker."""
import io
import os
import sys
import tempfile

import numpy as np
import pytest

TMP = tempfile.mkdtemp(prefix="musicengine-test-")
os.environ.update({
    "STORAGE_BACKEND": "local", "LOCAL_STORAGE_DIR": os.path.join(TMP, "out"),
    "PUBLIC_BASE_URL": "http://testserver", "PLANNER_PROVIDER": "rules", "ALLOW_FAULT_INJECTION": "true",
    "RATE_LIMIT_PER_MINUTE": "0", "API_TOKEN": "", "CALLBACK_SECRET": "test-secret",
})
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))

import fakeredis  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from musicengine import api  # noqa: E402
from musicengine.config import get_settings  # noqa: E402
from musicengine.jobs import JobStore  # noqa: E402
from musicengine.storage import LocalStorage  # noqa: E402


@pytest.fixture()
def env():
    s = get_settings()
    store = JobStore(fakeredis.FakeRedis(decode_responses=True), s)
    storage = LocalStorage(s.local_storage_dir, s.public_base_url)
    api._store, api._storage = store, storage
    client = TestClient(api.app)
    return {"client": client, "store": store, "storage": storage, "settings": s}


def run_queue(env):
    """Process every queued job in-process, like the worker would."""
    from musicengine.worker import process
    st = env["store"]
    while True:
        jid = st.take(0.01)
        if not jid:
            return
        process(jid, st, env["storage"], env["settings"])
        st.done(jid)


def fetch_wav(env, url):
    import soundfile as sf
    key = url.split("/files/", 1)[1]
    y, sr = sf.read(io.BytesIO(env["storage"].get(key)), dtype="float64")
    return y, sr


def speechlike(sr=48000, pattern=((0.0, 2.0, False), (2.0, 4.0, True), (4.0, 5.5, False), (5.5, 8.0, True),
                                   (8.0, 10.0, False))):
    """Synthetic 'voice': band-limited noise bursts with syllable-rate modulation, separated by silence."""
    from scipy.signal import butter, sosfilt
    total = pattern[-1][1]
    n = int(total * sr)
    rng = np.random.default_rng(0)
    y = np.zeros(n)
    sos = butter(4, [200, 3000], "band", fs=sr, output="sos")
    for a, b, speak in pattern:
        if speak:
            i, j = int(a * sr), int(b * sr)
            t = np.arange(j - i) / sr
            y[i:j] = sosfilt(sos, rng.standard_normal(j - i)) * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t)) * 0.3
    y += rng.standard_normal(n) * 1e-4
    return y
