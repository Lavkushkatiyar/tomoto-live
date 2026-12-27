#!/bin/bash
set -eu

uvicorn app.main:app --host 0.0.0.0 --port 8000 &
api_pid=$!
celery -A app.workers.celery_app:celery_app worker --beat --concurrency=1 \
    --loglevel=INFO --schedule=/tmp/celerybeat-schedule &
worker_pid=$!

stop_children() {
    kill -TERM "$api_pid" "$worker_pid" 2>/dev/null || true
    wait "$api_pid" "$worker_pid" || true
}

trap 'stop_children; exit 143' TERM INT
status=0
wait -n "$api_pid" "$worker_pid" || status=$?
stop_children
exit "$status"
