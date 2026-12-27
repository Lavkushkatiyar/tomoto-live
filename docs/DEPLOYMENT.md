# Deploying Tomato Live

The [Dockerfile](../Dockerfile) builds a Python 3.12 image from the repository root, installs locked runtime dependencies with uv and runs as UID 10001. It includes Alembic and the [single-replica launcher](../scripts/start-evaluation.sh). The default command starts only Uvicorn. The local Compose file provisions development data services only.

## Runtime configuration

Use a private runtime secret store. Supply the appropriate values to the API, worker, scheduler and migration job. [Settings](../app/core/config.py) reads environment variables and caches them per process. Restart affected processes after changes.

| Variable | Deployment value |
|---|---|
| `APP_ENV` | `production`. This alone does not enforce secure settings. |
| `DATABASE_URL` | `postgresql+psycopg://<user>:<encoded-password>@<host>:5432/<database>?sslmode=require` for a TLS endpoint. Follow the database's CA verification requirements. |
| `REDIS_URL` | Shared Redis TCP URL for API, tasks, broker and results. Use the TLS example below for Upstash. |
| `JWT_SECRET` | Strong random signing key, identical across API replicas. Replace the development default. |
| `PAYMENT_WEBHOOK_SECRET` | Independent high-entropy key shared with the webhook sender. Unset yields 503. A blank string can become an empty signing key. |
| `OPENROUTER_API_KEY`, `OPENROUTER_MODEL` | Required for live inference. Use an authorized model ID supporting function calls and both required and disabled tool choices. Allow outbound HTTPS to `openrouter.ai`. |
| `ENABLE_EVAL_HOOKS` | Defaults to `false`. Set `true` only for isolated simulations. Anyone reaching the hook can create users and obtain tokens. |

Use PostgreSQL with a persistent database and a migration role able to create tables, enum types, constraints and indexes. Local Compose uses PostgreSQL 16 and Redis 7. Percent-encode URL credentials. For Upstash use the service hostname and TCP endpoint, for example

```text
rediss://default:<encoded-password>@<upstash-host>:6379/0?ssl_cert_reqs=required
```

If readiness reports Redis unavailable and logs show `Invalid SSL Certificate Requirements Flag: CERT_REQUIRED`, set `ssl_cert_reqs=required` in the runtime `REDIS_URL` and restart all affected services. The async Redis client expects lowercase values. Keep certificate verification enabled.

Redis must support GEO, hashes, expiry, transactions, Lua, Pub/Sub and Celery broker operations. A REST URL cannot serve these clients. Keep database and Redis ports private. Budget for persistent stream connections, broker traffic and provider command limits.

### Optional settings and defaults

| Purpose | Defaults |
|---|---|
| Identity | `APP_NAME=Tomato Live`, `JWT_ALGORITHM=HS256` (only supported value), `JWT_EXPIRATION_MINUTES=60` |
| Discovery | `RIDER_SEARCH_RADIUS_KM=5`, `RIDER_SEARCH_BATCH_SIZE=20` |
| Scheduling | `DISPATCH_RETRY_INTERVAL_SECONDS=5`, `DISPATCH_CYCLE_COOLDOWN_SECONDS=30` |
| ETA | `ETA_AVERAGE_SPEED_KMH=20`, `ETA_ROAD_FACTOR=1.3`, `ETA_PICKUP_BUFFER_SECONDS=120` |
| Provider | `OPENROUTER_TIMEOUT_SECONDS=10` for HTTPX, with an overall inference cap of 30 seconds |

## Build and release

Run from the root. For these Docker examples, supply a private Docker-compatible `runtime.env` outside the repository with container-reachable hosts. Inside a container, loopback refers to that container.

```bash
docker build -t tomato-live .
runtime_env="$HOME/runtime.env"
docker run --rm --env-file "$runtime_env" tomato-live alembic upgrade head
docker run --rm --env-file "$runtime_env" tomato-live alembic current
docker run --rm --env-file "$runtime_env" tomato-live alembic heads
```

Compare the current revision with head before starting services. Run migrations once per release against the intended database. Neither startup mode migrates automatically.

Run the following as separate processes with the same image and shared services.

```bash
docker run --rm --env-file "$runtime_env" -p 127.0.0.1:8000:8000 tomato-live
docker run --rm --env-file "$runtime_env" tomato-live celery -A app.workers.celery_app:celery_app worker --loglevel=INFO
docker run --rm --env-file "$runtime_env" tomato-live celery -A app.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/celerybeat-schedule
```

## Northflank

1. Use the repository root as build context and select the root Dockerfile. Attach runtime configuration and reachable PostgreSQL and Redis services. Run the migration commands above as a one-off job using the built image, starting with `alembic upgrade head`.
2. Choose **one** process layout. For a combined deployment, set one replica and override the command with `/app/scripts/start-evaluation.sh`. It runs Uvicorn and a worker with embedded Beat, concurrency 1 and a schedule file in `/tmp`. If either child exits, the launcher stops the other. For independent scaling use the commands below on separate services. Keep one Beat instance per broker across deployments.
3. Expose only the API's HTTP port 8000 through public HTTPS. Preserve authorization and signature headers, disable response buffering for SSE and allow idle periods longer than the 10-second stream wait. Workers and Beat need no public port.
4. Set the liveness path to `/health`. Check `/health/ready` before routing traffic. Configure the sender for `POST /api/payments/webhook` with the same signing key and synchronized clocks.
5. Disable actor generation after testing and isolate or retire generated data and tokens. Disabling the route does not revoke issued JWTs.

| Separate service | Container command |
|---|---|
| API (default) | `uvicorn app.main:app --host 0.0.0.0 --port 8000` |
| Worker | `celery -A app.workers.celery_app:celery_app worker --loglevel=INFO` |
| Beat | `celery -A app.workers.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/celerybeat-schedule` |

## Release checks

```bash
BASE=https://acciojob--tomoto-api--bcjmddfr42g6.code.run
curl -fsS "$BASE/health"
curl -fsS "$BASE/health/ready"
curl -fsS "$BASE/openapi.json" >/dev/null
```

Liveness reports `ok`. Readiness runs PostgreSQL `SELECT 1` and Redis `PING`, returning `ready` or 503. Neither checks migrations, Celery or inference. Open `/docs`, inspect Beat logs for reconciliation and cleanup, then confirm worker execution and assignment with the [delivery demo](API_REFERENCE.md#delivery-demo). Check provider activity separately since HTTP 200 from support can be a fallback.
