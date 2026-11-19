#!/usr/bin/env bash
# Run the 25 test inputs and the evidence script against the PUBLIC demo URL, from the demo server itself,
# and pack the results (requests, statuses, manifests, MIDI, MP3 mixes, per-job logs) for the repository.
#   bash deploy/live_run.sh            -> ~/live-results.tgz
set -uo pipefail
cd ~/music-engine
DC="sudo docker compose -f docker-compose.yml -f docker-compose.prod.yml"
URL="${LIVE_URL:-https://172-198-78-77.sslip.io}"
DAY="$(date -u +%F)"
$DC exec -T api sh -c "rm -rf /tmp/live && python -m musicengine.batch --input tests/cases --out /tmp/live --api $URL --token \"\$API_TOKEN\" --run-id live-$DAY" || exit 1
$DC exec -T api sh -c "python -m scripts.evidence --api $URL --token \"\$API_TOKEN\" --out /tmp/live/evidence.json" | tail -15
rm -rf /tmp/live /tmp/livelogs ~/live-pack ~/live-results.tgz && mkdir -p /tmp/livelogs
$DC cp api:/tmp/live /tmp/live || { echo "copy failed"; exit 1; }
$DC logs --no-color --no-log-prefix --since 90m api > /tmp/livelogs/api.log
$DC logs --no-color --no-log-prefix --since 90m worker > /tmp/livelogs/worker.log
python3 scripts/pack_results.py --src /tmp/live --logs /tmp/livelogs --dst ~/live-pack/live-"$DAY" || exit 1
tar -czf ~/live-results.tgz -C ~/live-pack . && ls -la ~/live-results.tgz
