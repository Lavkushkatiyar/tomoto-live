# Tomato Live

**AccioJob Round 2 · Food delivery backend**

Tomato Live coordinates customers, restaurants and riders from payment through delivery. The central problem is assigning a ready order once while riders move, offers time out and clients retry. PostgreSQL protects assignments and capacity. Redis supplies nearby riders and live updates. Customers can follow deliveries and ask support what is holding up an order.

[Architecture](ARCHITECTURE.md) · [API reference and runnable demo](docs/API_REFERENCE.md) · [Northflank deployment](docs/DEPLOYMENT.md) · [Evaluator walkthrough](docs/WALKTHROUGH.md)

## Implementation status

| Requirement | Repository evidence |
|---|---|
| M1 Authentication | Implemented · Argon2 password verification, HS256 JWTs, role and ownership checks, structured errors |
| M2 Orders | Implemented · customer-scoped idempotency, payment gate and role-specific transitions |
| M3 Rider locations | Implemented · Redis GEO, 60-second heartbeats and scheduled cleanup |
| M4 Dispatch | Implemented · nearest eligible candidates, 30-second offers, capacity reservations, expiration and reconciliation |
| M5 Tracking | Implemented · SSE snapshots, change events and distance-based ETA |
| M6 Payments | Implemented · signed success events, timestamp checks and duplicate protection |
| M7 Support | Implemented · OpenRouter tool calls, deterministic fallback and admin delay classification |
| G1/G2 Engineering | Partial · tests, CI, Docker and deployment instructions present. No simulator found. Live deployment and results unverified. |

## System at a glance

```mermaid
flowchart LR
  Users[Clients and payment sender] --> API[FastAPI]
  API -->|SSE| Users
  API --> DB[(PostgreSQL)]
  API <--> R[(Redis)]
  Beat[Celery Beat] --> R
  R <--> W[Celery worker]
  W --> DB
  API <-->|Support tools| AI[OpenRouter]
```

Python 3.12, FastAPI, Uvicorn and Pydantic serve HTTP. SQLAlchemy uses async psycopg sessions and Alembic migrations. Redis backs GEO, presence, Pub/Sub and Celery's broker and results. HTTPX connects to OpenRouter.

| Path | Contents |
|---|---|
| [app/main.py](app/main.py), [core](app/core), [db](app/db) | Router registration, probes, settings, errors and connections |
| [app/modules](app/modules) | Domain routers, schemas, models and services |
| [app/workers](app/workers) | Celery configuration, schedules and tasks |
| [migrations](migrations) | Alembic environment and revisions |
| [scripts](scripts), [tests](tests) | Evaluation startup, isolated integration runner and pytest suite |

## Run locally

Use Python 3.12, uv and Docker with Compose v2. The API demo also uses Bash, curl, jq and Python 3. From the repository root on a fresh checkout, run

```bash
uv sync --locked --all-groups --python 3.12
cp .env.example .env
```

Keep an existing `.env` if you have one. Add the following **local-only** settings to match the example database URL. Compose reads these separately from the application.

```dotenv
POSTGRES_USER=postgres
POSTGRES_PASSWORD=postgres
POSTGRES_DB=tomato_live
```

- Replace the blank `JWT_SECRET` and `PAYMENT_WEBHOOK_SECRET` values with separate random secrets. Run `openssl rand -hex 32` once per value. Keep the file private.
- Keep the example `DATABASE_URL` and `REDIS_URL` for host processes. Set `ENABLE_EVAL_HOOKS=true` for the demo. The public actor generator issues tokens.
- For model responses, set `OPENROUTER_API_KEY` and `OPENROUTER_MODEL` to a valid key and a function-calling model ID supporting required tool calls. Without a configured model, support uses the rule-based answer.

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

Open [Swagger UI](http://127.0.0.1:8000/docs) and [readiness](http://127.0.0.1:8000/health/ready), then run the [delivery demo](docs/API_REFERENCE.md#delivery-demo). The [public API](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/) exposes [Swagger UI](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/docs) and a separate [readiness check](https://acciojob--tomoto-api--bcjmddfr42g6.code.run/health/ready).

## Checks

```bash
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked pytest
bash scripts/test-integration.sh
```

The integration runner starts isolated PostgreSQL and Redis on ports 55432 and 56379, sets test URLs, migrates, runs pytest and removes its test volumes on exit. Use it for database and Redis coverage. These commands describe how to verify the implementation. No benchmark or simulator result is claimed.

## Limits and trade-offs

Dispatch is eventually consistent across the database and queue. A Redis outage affects discovery, scheduling and streams. SSE reconnects with current state only. ETA uses a fixed speed and distance multiplier without traffic. Support can return a valid fallback even when inference fails. The single-replica evaluation configuration shares resources between API and worker. Capacity at 50,000 orders/day remains unmeasured.

## Submission checklist

- [ ] Confirm the public GitHub repository opens without authentication and includes this revision.
- [ ] Add the working public API URL and verify readiness.
- [ ] Open deployed Swagger UI at `/docs`.
- [ ] Confirm worker execution and one running Beat scheduler.
- [ ] Confirm deployment migrations are at Alembic head.
- [ ] Enable and exercise evaluation hooks in the isolated evaluation environment.
- [ ] Configure the webhook secret and verify a signed payment.
- [ ] Confirm live OpenRouter tool calls with provider evidence.
- [ ] Record test results and supply simulator results if available.
- [x] Prepare the technical walkthrough and mandatory answers.
- [ ] Record or deliver the walkthrough.
- [x] Document known limitations and workload assumptions.
