#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose --project-name tomato-live-test -f compose.test.yaml)
export TOMATO_TEST_POSTGRES_PORT="${TOMATO_TEST_POSTGRES_PORT:-55432}"
export TOMATO_TEST_REDIS_PORT="${TOMATO_TEST_REDIS_PORT:-56379}"
database_url="postgresql+psycopg://tomato_test:tomato_test@127.0.0.1:$TOMATO_TEST_POSTGRES_PORT/tomato_test"
redis_url="redis://127.0.0.1:$TOMATO_TEST_REDIS_PORT/0"

cleanup() {
    "${compose[@]}" down --volumes --remove-orphans
}
trap cleanup EXIT

"${compose[@]}" up --detach --wait

export DATABASE_URL="$database_url"
export REDIS_URL="$redis_url"
export TEST_DISPATCH_DATABASE_URL="$database_url"
export TEST_PAYMENT_DATABASE_URL="$database_url"
export TEST_RIDER_REDIS_URL="$redis_url"

uv run --locked alembic upgrade head
uv run --locked pytest "$@"
