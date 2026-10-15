#!/usr/bin/env bash
# Separate alert latency from exports, GeoIP downloads and AI workloads.
set -euo pipefail
pids=()
stop_children() {
  trap - TERM INT EXIT
  kill "${pids[@]}" 2>/dev/null || true
  wait || true
}
trap stop_children TERM INT EXIT
celery -A oriflux.workers.celery_app worker --queues alerts --hostname alerts@%h --loglevel INFO --concurrency 1 &
pids+=("$!")
celery -A oriflux.workers.celery_app worker --beat --queues background --hostname background@%h --loglevel INFO --concurrency 1 &
pids+=("$!")
uvicorn oriflux.workers.main:app --no-proxy-headers --host 0.0.0.0 --port 8000 &
pids+=("$!")
wait -n "${pids[@]}" || true
echo "workers: a process exited; stopping all siblings" >&2
exit 1
