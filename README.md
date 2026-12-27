# Northflank deployment

Build the root `Dockerfile` with the repository root as the build context. Expose
HTTP port `8000` and use `/health` for the service health check. Set the runtime
environment variables from `.env.example` in Northflank, including `APP_ENV=production`,
`DATABASE_URL`, `JWT_SECRET`, and `REDIS_URL`. Apply `alembic upgrade head` against
the deployment database before starting the service. Set `ENABLE_EVAL_HOOKS=true`
on the evaluation deployment if the evaluator needs those endpoints.

Use Upstash's Redis TCP endpoint in `REDIS_URL`:

```text
rediss://default:<url-encoded-password>@<upstash-host>:6379/0?ssl_cert_reqs=required
```

The API, both Celery Redis connections (broker and result backend), and tasks use
this URL. `rediss://` enables TLS and `ssl_cert_reqs=required` requires a trusted
certificate. Use the Upstash hostname so Redis can verify the certificate hostname.

For evaluation, run one replica and set the Northflank custom command to
`/app/scripts/start-evaluation.sh`. This starts Uvicorn and a Celery worker with
embedded Beat, which runs the existing dispatch reconciliation and offline rider
cleanup schedules. Run one Beat instance per broker to avoid duplicate scheduling.

The image defaults to running the API. To run a standalone worker, override the
command with `celery -A app.workers.celery_app:celery_app worker`.
