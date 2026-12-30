# Tomato Live

Tomato Live is a food delivery backend that coordinates customers, restaurants and riders from payment through delivery. PostgreSQL protects rider assignments and capacity while Redis powers nearby rider discovery and live tracking.

[Deployed API](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/) · [Swagger UI](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/docs) · [OpenAPI schema](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/openapi.json) · [Readiness](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/health/ready)

## Features

- **Accounts** use Argon2 password verification, JWTs, role checks and resource ownership checks.
- **Orders** support customer-scoped idempotency and require successful payment before restaurant acceptance. Signed webhooks check timestamps and reject duplicate processing.
- **Dispatch** finds nearby riders with fresh location reports, reserves capacity and retries expired offers. Riders have 30 seconds to accept.
- **Tracking** streams order and location updates over Server-Sent Events (SSE) and estimates arrival from distance.
- **Support** answers customer questions using read-only order tools and OpenRouter, with a rule-based fallback. Admins can filter orders by cause of delay.

## Technology stack

Python 3.12, FastAPI, Uvicorn and Pydantic serve HTTP. SQLAlchemy uses async psycopg sessions and Alembic migrations. Redis backs GEO, presence, Pub/Sub and Celery's broker and results. HTTPX connects to OpenRouter.

See the [architecture guide](ARCHITECTURE.md) for transaction boundaries, dispatch recovery and scaling trade-offs.

## Run locally

Use Python 3.12, uv and Docker with Compose v2. The API demo also uses Bash, curl, jq and Python 3. From the repository root on a fresh checkout, run

```bash
uv sync --locked --all-groups --python 3.12
cp .env.example .env
```

### Environment configuration

Keep an existing `.env` if you have one. Add the following **local-only** settings to match the example database URL. Compose reads these separately from the application.

```dotenv
POSTGRES_USER=postgres
POSTGRES_PASSWORD=postgres
POSTGRES_DB=tomato_live
```

- Replace the blank `JWT_SECRET` and `PAYMENT_WEBHOOK_SECRET` values with separate random secrets. Run `openssl rand -hex 32` once per value. Keep the file private.
- Keep the example `DATABASE_URL` and `REDIS_URL` for host processes. Enable `ENABLE_EVAL_HOOKS=true` only in an isolated demo environment. Anyone with access to the actor generator can obtain tokens.
- For model responses, set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` to a valid key and a function-calling model ID supporting required tool calls. Without a configured model, support uses the rule-based answer.

### Start the services

For a small local test with one worker and no periodic dispatch scan, run from the repository root.

```bash
bash scripts/start-local.sh
```

Open [Swagger UI on port 8001](http://127.0.0.1:8001/docs). The launcher starts an isolated local PostgreSQL and Redis stack and uses the rule-based support response. It runs without Celery Beat, so sending a test order through the normal Ready transition triggers dispatch on demand. Ctrl+C stops the API and worker. Stop the local database containers with `docker compose --project-name tomato-live-local -f compose.test.yaml stop`.

For a local setup with periodic reconciliation, start the services separately.

```bash
docker compose up -d --wait postgres redis
uv run --locked alembic upgrade head
uv run --locked uvicorn app.main:app --reload --port 8000
```

Run each of these in a separate terminal at the repository root. Use one scheduler per broker.

```bash
uv run --locked celery -A app.workers.celery_app:celery_app worker --loglevel=INFO
```

```bash
uv run --locked celery -A app.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/tomato-live-beat
```

## API documentation

Open [local Swagger UI](http://127.0.0.1:8000/docs) to explore requests and responses. The [API reference](docs/API_REFERENCE.md) covers authentication, payment signatures, error codes and tracking events. Check [local readiness](http://127.0.0.1:8000/health/ready) for PostgreSQL and Redis connectivity.

## Delivery simulation

The repository provides a [six-step delivery demo](docs/API_REFERENCE.md#delivery-demo) using Bash, curl, jq and Python 3. There is no standalone simulator. Start the local stack with actor generation enabled, then run the blocks in one shell with the API's payment signing secret. The demo creates accounts, places and pays for an order, starts tracking, accepts a rider offer and completes delivery.

## Deployment

Build the Docker image, configure PostgreSQL and Redis, and run `alembic upgrade head` once per release. Start the API, Celery worker and one Beat scheduler per broker. The [deployment guide](docs/DEPLOYMENT.md) includes Docker commands, Northflank settings and a single-replica option.

## Limits and trade-offs

Dispatch is eventually consistent across PostgreSQL and the task queue. Redis outages affect rider discovery, scheduling and live streams. Reconnecting SSE clients receive the current state without missed events. ETA uses a fixed speed and distance multiplier without traffic data.

The single-replica launcher shares resources between the API and worker. Capacity at 50,000 orders per day remains unmeasured. A successful support response can come from the fallback when inference fails.
