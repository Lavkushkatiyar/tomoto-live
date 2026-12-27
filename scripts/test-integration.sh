#!/usr/bin/env bash
set -euo pipefail

compose=(docker compose --project-name tomato-live-test -f compose.test.yaml)
database_url="postgresql+psycopg://tomato_test:tomato_test@127.0.0.1:55432/tomato_test"
redis_url="redis://127.0.0.1:56379/0"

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
