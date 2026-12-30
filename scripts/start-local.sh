#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "${BASH_SOURCE[0]}")/.."

export TOMATO_TEST_POSTGRES_PORT=55433
export TOMATO_TEST_REDIS_PORT=56380
export DATABASE_URL="postgresql+psycopg://tomato_test:tomato_test@127.0.0.1:$TOMATO_TEST_POSTGRES_PORT/tomato_test"
export REDIS_URL="redis://127.0.0.1:$TOMATO_TEST_REDIS_PORT/0"

docker compose --project-name tomato-live-local -f compose.test.yaml up -d --wait
uv run --locked alembic upgrade head

uv run --locked uvicorn app.main:app --host 127.0.0.1 --port 8001 &
api_pid=$!
uv run --locked celery -A app.workers.celery_app:celery_app worker \
    --concurrency=1 --prefetch-multiplier=1 --loglevel=INFO &
worker_pid=$!

stop_children() {
    kill -TERM "$api_pid" "$worker_pid" 2>/dev/null || true
    wait "$api_pid" "$worker_pid" || true
}

trap stop_children EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
wait -n "$api_pid" "$worker_pid"
