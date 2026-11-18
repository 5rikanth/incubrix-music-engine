"""Copy a batch-runner folder into the repo test pack: requests, statuses, manifests, MIDI, MP3 mixes and
per-job logs (WAV mixes and stems are large and go into the separate audio pack).

  python -m scripts.pack_results --src /tmp/results --logs /tmp/logs --dst results/local-YYYY-MM-DD
"""
import argparse
import glob
import json
import os
import shutil

ap = argparse.ArgumentParser()
ap.add_argument("--src", required=True)
ap.add_argument("--logs", required=True, help="folder of JSON-lines service logs (api.log, worker*.log)")
ap.add_argument("--dst", required=True)
a = ap.parse_args()

lines = []
for f in glob.glob(os.path.join(a.logs, "*.log")):
    for line in open(f):
        if line.startswith("{"):
            lines.append((os.path.basename(f), json.loads(line)))
lines.sort(key=lambda x: x[1]["timestamp"])
shutil.rmtree(a.dst, ignore_errors=True)
os.makedirs(a.dst)
for case in sorted(os.listdir(a.src)):
    p = os.path.join(a.src, case)
    if not os.path.isdir(p):
        continue
    os.makedirs(os.path.join(a.dst, case))
    for f in ("request.json", "status.json", "music_manifest.json", "composition.mid", "mix.mp3"):
        if os.path.exists(os.path.join(p, f)):
            shutil.copy(os.path.join(p, f), os.path.join(a.dst, case, f))
    jid = json.load(open(os.path.join(p, "status.json"))).get("job_id")
    if jid:
        with open(os.path.join(a.dst, case, "logs.jsonl"), "w") as o:
            o.writelines(json.dumps({"source": fn, **j}) + "\n" for fn, j in lines if j.get("job_id") == jid)
for f in ("summary.csv", "summary.json", "evidence.json"):
    if os.path.exists(os.path.join(a.src, f)):
        shutil.copy(os.path.join(a.src, f), os.path.join(a.dst, f))
with open(os.path.join(a.dst, "service_logs.jsonl"), "w") as o:
    o.writelines(json.dumps({"source": fn, **j}) + "\n" for fn, j in lines)
print(f"packed {a.src} -> {a.dst}")
