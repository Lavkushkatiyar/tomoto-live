# Tomato Live · file-by-file walkthrough

Start with the route for the feature you’re asked about. Follow the arrows in order. At each handoff, say what data crosses the boundary and where the write commits. The file tables give you the next tab to open.

[Startup](#startup-and-shared-code) · [Identity](#identity-and-demo-actors) · [Orders and payments](#orders-and-payments) · [Redis, Celery and dispatch](#redis-celery-and-dispatch) · [Tracking](#live-tracking) · [Support](#customer-support-and-admin) · [Migrations](#migrations-in-upgrade-order) · [Tests](#tests-by-flow)

## Follow one order

```text
Launch services -> migrate PostgreSQL -> start API, worker and Beat
    |
    v
Login or create demo actors -> place order -> confirm payment
    |
    v
Restaurant marks READY -> commit order -> Celery gets order ID
    |
    v
Redis finds nearby riders -> PostgreSQL reserves a slot and saves an offer
    |
    v
Rider accepts -> picked up -> delivered -> release active slot

Location and order changes -> Redis signal -> tracking stream -> customer
Customer question -> order facts + delay rules -> OpenRouter or fallback
```

| If asked to show… | Open these files in this order |
| --- | --- |
| Where the app starts | [scripts/start-local.sh:12](../scripts/start-local.sh#L12) → [app/main.py:25](../app/main.py#L25) → [app/core/redis.py:12](../app/core/redis.py#L12) |
| Who can access an order | [app/modules/auth/dependencies.py:32](../app/modules/auth/dependencies.py#L32) → [app/modules/orders/service.py:140](../app/modules/orders/service.py#L140) |
| What happens when the restaurant marks READY | [app/modules/orders/router.py:97](../app/modules/orders/router.py#L97) → [app/modules/orders/service.py:192](../app/modules/orders/service.py#L192) → [app/modules/orders/router.py:111](../app/modules/orders/router.py#L111) → [app/workers/tasks.py:93](../app/workers/tasks.py#L93) |
| How a Redis result becomes an offer | [app/modules/dispatch/services.py:195](../app/modules/dispatch/services.py#L195) → [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) → [app/modules/dispatch/services.py:44](../app/modules/dispatch/services.py#L44) |
| Who wins when acceptance and expiry race | [app/modules/dispatch/services.py:334](../app/modules/dispatch/services.py#L334) → [app/modules/dispatch/services.py:444](../app/modules/dispatch/services.py#L444) → [tests/test_dispatch_offers_postgres.py:984](../tests/test_dispatch_offers_postgres.py#L984) |
| How the customer gets live data | [app/modules/riders/router.py:25](../app/modules/riders/router.py#L25) → [app/modules/tracking/events.py:38](../app/modules/tracking/events.py#L38) → [app/modules/tracking/stream.py:45](../app/modules/tracking/stream.py#L45) → [app/modules/tracking/service.py:118](../app/modules/tracking/service.py#L118) |
| What the model sees and what happens when it fails | [app/modules/support/router.py:44](../app/modules/support/router.py#L44) → [app/modules/support/service.py:30](../app/modules/support/service.py#L30) → [app/modules/support/tools.py:36](../app/modules/support/tools.py#L36) → [app/modules/support/openrouter.py:208](../app/modules/support/openrouter.py#L208) → [app/modules/support/service.py:63](../app/modules/support/service.py#L63) |

## Startup and shared code

| Open | What to point out | Follow next |
| --- | --- | --- |
| [README.md:44](../README.md#L44) | Local entry points and how to start the API and worker stack. | [scripts/start-local.sh:12](../scripts/start-local.sh#L12) or [compose.yaml:1](../compose.yaml#L1) |
| [.python-version:1](../.python-version#L1) | Pins the project's default interpreter version. | [pyproject.toml:9](../pyproject.toml#L9) |
| [pyproject.toml:9](../pyproject.toml#L9) | Declares runtime dependencies, tooling and the packaged command. | [uv.lock:1](../uv.lock#L1) · [src/tomato_live/__init__.py:1](../src/tomato_live/__init__.py#L1) |
| [uv.lock:1](../uv.lock#L1) | Resolved dependencies used by local tooling, CI and the image. | [Dockerfile:12](../Dockerfile#L12) · [.github/workflows/ci.yml:25](../.github/workflows/ci.yml#L25) |
| [.env.example:1](../.env.example#L1) | Lists example settings for PostgreSQL, Redis, identity, dispatch and support. | [app/core/config.py:8](../app/core/config.py#L8) |
| [compose.yaml:1](../compose.yaml#L1) | Starts normal local PostgreSQL and Redis. | [alembic.ini:1](../alembic.ini#L1) |
| [compose.test.yaml:1](../compose.test.yaml#L1) | Provides isolated PostgreSQL and Redis with configurable ports. | [scripts/start-local.sh:6](../scripts/start-local.sh#L6) · [scripts/test-integration.sh:4](../scripts/test-integration.sh#L4) |
| [scripts/start-local.sh:12](../scripts/start-local.sh#L12) | Starts isolated dependencies, migrates, then runs Uvicorn and a worker. This launcher runs without Beat. | [migrations/env.py:51](../migrations/env.py#L51) · [app/main.py:25](../app/main.py#L25) · [app/workers/celery_app.py:11](../app/workers/celery_app.py#L11) |
| [Dockerfile:11](../Dockerfile#L11) | Installs locked dependencies and runs the API as a non-root user. | [app/main.py:25](../app/main.py#L25) · [scripts/start-evaluation.sh:4](../scripts/start-evaluation.sh#L4) |
| [scripts/start-evaluation.sh:4](../scripts/start-evaluation.sh#L4) | Runs the API and worker with embedded Beat for the single-replica layout. | [app/main.py:25](../app/main.py#L25) · [app/workers/celery_app.py:26](../app/workers/celery_app.py#L26) |
| [app/main.py:25](../app/main.py#L25) | Wires routes, exception handlers and Redis lifespan. Readiness checks PostgreSQL and Redis. | [app/main.py:31](../app/main.py#L31) · [app/main.py:100](../app/main.py#L100) · [app/core/redis.py:12](../app/core/redis.py#L12) |
| [app/core/config.py:8](../app/core/config.py#L8) | Reads validated environment settings and caches them per process. | [app/db/session.py:14](../app/db/session.py#L14) · [app/core/redis.py:12](../app/core/redis.py#L12) · [app/workers/celery_app.py:11](../app/workers/celery_app.py#L11) |
| [app/core/redis.py:12](../app/core/redis.py#L12) | Owns the async API Redis client and provides it to route dependencies. | [app/modules/riders/router.py:25](../app/modules/riders/router.py#L25) · [app/modules/orders/router.py:142](../app/modules/orders/router.py#L142) |
| [app/db/session.py:14](../app/db/session.py#L14) | Defines the async engine, session factory, request dependency and ORM base. | [app/modules/auth/dependencies.py:16](../app/modules/auth/dependencies.py#L16) · [migrations/env.py:24](../migrations/env.py#L24) |
| [app/core/exceptions.py:121](../app/core/exceptions.py#L121) | Registers handlers that format application, HTTP and validation errors. | [app/core/exceptions.py:43](../app/core/exceptions.py#L43) · [app/main.py:29](../app/main.py#L29) |
| [src/tomato_live/__init__.py:1](../src/tomato_live/__init__.py#L1) | Placeholder behind the packaged console script. Uvicorn loads the actual API from the app module. | [pyproject.toml:26](../pyproject.toml#L26) · [app/main.py:25](../app/main.py#L25) |
| [.dockerignore:1](../.dockerignore#L1) | Controls what enters the Docker build context. | [Dockerfile:1](../Dockerfile#L1) |
| [.gitignore:1](../.gitignore#L1) | Defines exclusions for local Git files. | [.env.example:1](../.env.example#L1) |

## Identity and demo actors

| Open | What to point out | Follow next |
| --- | --- | --- |
| [app/modules/auth/router.py:17](../app/modules/auth/router.py#L17) | Login calls the service, then returns a signed bearer token. | [app/modules/auth/service.py:11](../app/modules/auth/service.py#L11) · [app/modules/auth/security.py:29](../app/modules/auth/security.py#L29) |
| [app/modules/auth/service.py:11](../app/modules/auth/service.py#L11) | Uses the user record and verifies the password in a thread pool. | [app/modules/auth/models.py:11](../app/modules/auth/models.py#L11) · [app/modules/auth/security.py:25](../app/modules/auth/security.py#L25) |
| [app/modules/auth/security.py:21](../app/modules/auth/security.py#L21) | Handles password verification and JWT issue and decode. | [app/modules/auth/schemas.py:19](../app/modules/auth/schemas.py#L19) · [app/modules/auth/dependencies.py:32](../app/modules/auth/dependencies.py#L32) |
| [app/modules/auth/dependencies.py:32](../app/modules/auth/dependencies.py#L32) | Decodes the bearer token, fetches the current user, checks active status and current role. | [app/modules/auth/dependencies.py:55](../app/modules/auth/dependencies.py#L55) · [app/modules/orders/service.py:140](../app/modules/orders/service.py#L140) |
| [app/modules/auth/schemas.py:9](../app/modules/auth/schemas.py#L9) | Defines login request, token response and token payload. | [app/modules/auth/router.py:17](../app/modules/auth/router.py#L17) · [app/modules/auth/security.py:29](../app/modules/auth/security.py#L29) |
| [app/modules/auth/models.py:11](../app/modules/auth/models.py#L11) | Persists email, password hash, role and active status. | [app/modules/auth/enums.py:4](../app/modules/auth/enums.py#L4) · [app/modules/restaurants/models.py:35](../app/modules/restaurants/models.py#L35) · [app/modules/riders/models.py:48](../app/modules/riders/models.py#L48) |
| [app/modules/auth/enums.py:4](../app/modules/auth/enums.py#L4) | Defines customer, restaurant, rider and admin roles. | [app/modules/auth/dependencies.py:55](../app/modules/auth/dependencies.py#L55) · [app/modules/orders/state_machine.py:8](../app/modules/orders/state_machine.py#L8) |
| [app/modules/evaluation/router.py:23](../app/modules/evaluation/router.py#L23) | Provides the optional demo actor endpoint and checks the enable flag. | [app/modules/evaluation/schemas.py:11](../app/modules/evaluation/schemas.py#L11) · [app/modules/evaluation/service.py:47](../app/modules/evaluation/service.py#L47) |
| [app/modules/evaluation/schemas.py:11](../app/modules/evaluation/schemas.py#L11) | Defines actor counts, location centre, rider capacity and token-bearing responses. | [app/modules/evaluation/service.py:47](../app/modules/evaluation/service.py#L47) |
| [app/modules/evaluation/service.py:47](../app/modules/evaluation/service.py#L47) | Creates users and profiles, issues tokens and seeds rider positions. | [app/modules/auth/security.py:29](../app/modules/auth/security.py#L29) · [app/modules/restaurants/models.py:15](../app/modules/restaurants/models.py#L15) · [app/modules/riders/models.py:20](../app/modules/riders/models.py#L20) · [app/modules/riders/service.py:41](../app/modules/riders/service.py#L41) |
| [app/modules/restaurants/models.py:15](../app/modules/restaurants/models.py#L15) | Links a restaurant profile to its owning user and stores the pickup point. | [app/modules/orders/service.py:73](../app/modules/orders/service.py#L73) · [app/modules/dispatch/services.py:195](../app/modules/dispatch/services.py#L195) |

**Say at the handoff:** “The JWT identifies the user. The restaurant and rider profile IDs are separate, so services check the profile’s user ID when authorizing the action.”

## Orders and payments

| Open | What to point out | Follow next |
| --- | --- | --- |
| [app/modules/orders/router.py:56](../app/modules/orders/router.py#L56) | Binds customer, idempotency header and request body for order creation. The same file exposes detail, status and tracking. | [app/modules/orders/schemas.py:10](../app/modules/orders/schemas.py#L10) · [app/modules/orders/service.py:54](../app/modules/orders/service.py#L54) |
| [app/modules/orders/schemas.py:10](../app/modules/orders/schemas.py#L10) | Defines validated order input, Decimal total, status request and response contracts. | [app/modules/orders/service.py:29](../app/modules/orders/service.py#L29) · [app/modules/orders/models.py:87](../app/modules/orders/models.py#L87) |
| [app/modules/orders/service.py:54](../app/modules/orders/service.py#L54) | Creates or replays an order using the customer/key constraint and normalized request hash. | [app/modules/orders/models.py:40](../app/modules/orders/models.py#L40) · [app/modules/orders/service.py:140](../app/modules/orders/service.py#L140) |
| [app/modules/orders/service.py:192](../app/modules/orders/service.py#L192) | Locks the order, validates access and transition, releases capacity if needed, then commits. | [app/modules/orders/state_machine.py:53](../app/modules/orders/state_machine.py#L53) · [app/modules/orders/service.py:250](../app/modules/orders/service.py#L250) · [app/modules/orders/router.py:111](../app/modules/orders/router.py#L111) |
| [app/modules/orders/state_machine.py:8](../app/modules/orders/state_machine.py#L8) | Lists actor permissions and applies payment and rider guards. | [app/modules/orders/enums.py:4](../app/modules/orders/enums.py#L4) · [tests/test_order_state_machine.py:1](../tests/test_order_state_machine.py#L1) |
| [app/modules/orders/enums.py:4](../app/modules/orders/enums.py#L4) | Defines the fulfilment and payment states used across routes and services. | [app/modules/orders/models.py:75](../app/modules/orders/models.py#L75) · [app/modules/payments/models.py:50](../app/modules/payments/models.py#L50) |
| [app/modules/orders/models.py:24](../app/modules/orders/models.py#L24) | Defines order relationships, idempotency, dispatch cycle and retry fields. | [app/modules/dispatch/models.py:63](../app/modules/dispatch/models.py#L63) · [migrations/versions/57f1d0d65923_add_dispatch_cycles.py:18](../migrations/versions/57f1d0d65923_add_dispatch_cycles.py#L18) |
| [app/modules/payments/router.py:37](../app/modules/payments/router.py#L37) | Accepts a verified webhook event and forwards it with the raw bytes. | [app/modules/payments/dependencies.py:19](../app/modules/payments/dependencies.py#L19) · [app/modules/payments/services.py:136](../app/modules/payments/services.py#L136) |
| [app/modules/payments/dependencies.py:19](../app/modules/payments/dependencies.py#L19) | Checks configuration, verifies the raw-body signature, then validates the payload. | [app/modules/payments/security.py:15](../app/modules/payments/security.py#L15) · [app/modules/payments/schemas.py:18](../app/modules/payments/schemas.py#L18) |
| [app/modules/payments/security.py:15](../app/modules/payments/security.py#L15) | Verifies the timestamp and signature. | [tests/test_payment_security.py:1](../tests/test_payment_security.py#L1) |
| [app/modules/payments/schemas.py:9](../app/modules/payments/schemas.py#L9) | Validates event data, amount and type. | [app/modules/payments/enums.py:4](../app/modules/payments/enums.py#L4) · [app/modules/payments/services.py:44](../app/modules/payments/services.py#L44) |
| [app/modules/payments/enums.py:4](../app/modules/payments/enums.py#L4) | Defines the supported success event. | [app/modules/payments/models.py:80](../app/modules/payments/models.py#L80) |
| [app/modules/payments/services.py:136](../app/modules/payments/services.py#L136) | Checks repeat event ID, locks and validates the order, creates or reuses the payment, records the event and commits success. | [app/modules/payments/services.py:28](../app/modules/payments/services.py#L28) · [app/modules/payments/services.py:44](../app/modules/payments/services.py#L44) · [app/modules/payments/services.py:71](../app/modules/payments/services.py#L71) · [app/modules/payments/services.py:102](../app/modules/payments/services.py#L102) |
| [app/modules/payments/models.py:22](../app/modules/payments/models.py#L22) | Enforces one payment per order and stores event IDs and body hashes. | [app/modules/payments/models.py:65](../app/modules/payments/models.py#L65) · [tests/test_payment_postgres.py:24](../tests/test_payment_postgres.py#L24) |

**Say at the handoff:** “A successful webhook changes the payment state. The restaurant uses the status route to move the order forward. When the READY write commits, the router sends the order ID to Celery.”

## Redis, Celery and dispatch

```text
Rider POST -> store latest coordinates, GEO member and expiring heartbeat

READY commit -> broker -> dispatch task
    -> GEO candidates -> heartbeat filter -> database capacity check
    -> locked reservation + offer -> schedule expiry

Accept -> convert reservation to active assignment
Expire -> release reservation -> redispatch
Missed task -> Beat reconciliation -> queue the work again
```

| Open | What to point out | Follow next |
| --- | --- | --- |
| [app/modules/riders/router.py:25](../app/modules/riders/router.py#L25) | Handles location, offer listing and acceptance. These rider URLs expose the dispatch service to the client. | [app/modules/riders/service.py:83](../app/modules/riders/service.py#L83) · [app/modules/dispatch/services.py:287](../app/modules/dispatch/services.py#L287) · [app/modules/dispatch/services.py:334](../app/modules/dispatch/services.py#L334) |
| [app/modules/riders/schemas.py:6](../app/modules/riders/schemas.py#L6) | Sets Redis GEO coordinate bounds and defines the latest location shape. | [app/modules/riders/service.py:41](../app/modules/riders/service.py#L41) · [app/modules/riders/service.py:70](../app/modules/riders/service.py#L70) |
| [app/modules/riders/service.py:41](../app/modules/riders/service.py#L41) | Writes GEO position, location hash and 60-second heartbeat in one Redis pipeline. | [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) · [app/modules/tracking/events.py:38](../app/modules/tracking/events.py#L38) |
| [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) | Finds nearby candidates in distance order, checks heartbeat, then reads availability and capacity from PostgreSQL. | [app/modules/riders/models.py:85](../app/modules/riders/models.py#L85) · [app/modules/dispatch/services.py:44](../app/modules/dispatch/services.py#L44) |
| [app/modules/riders/service.py:161](../app/modules/riders/service.py#L161) | Removes stale GEO entries after an atomic heartbeat check. | [app/workers/tasks.py:181](../app/workers/tasks.py#L181) · [app/workers/celery_app.py:26](../app/workers/celery_app.py#L26) |
| [app/modules/riders/models.py:20](../app/modules/riders/models.py#L20) | Defines capacity, reserved slots, active orders and availability. | [app/modules/dispatch/services.py:125](../app/modules/dispatch/services.py#L125) · [app/modules/orders/service.py:250](../app/modules/orders/service.py#L250) |
| [app/workers/celery_app.py:11](../app/workers/celery_app.py#L11) | Configures broker and result backend, loads tasks and schedules reconciliation and cleanup. | [app/workers/tasks.py:93](../app/workers/tasks.py#L93) · [app/workers/tasks.py:130](../app/workers/tasks.py#L130) |
| [app/workers/tasks.py:93](../app/workers/tasks.py#L93) | Runs dispatch, then schedules expiry using the offer's stored deadline. | [app/modules/dispatch/services.py:195](../app/modules/dispatch/services.py#L195) · [app/workers/tasks.py:108](../app/workers/tasks.py#L108) |
| [app/workers/tasks.py:130](../app/workers/tasks.py#L130) | Collects overdue offers and due unassigned READY orders for recovery. | [app/workers/tasks.py:164](../app/workers/tasks.py#L164) · [app/modules/dispatch/services.py:444](../app/modules/dispatch/services.py#L444) |
| [app/modules/dispatch/services.py:195](../app/modules/dispatch/services.py#L195) | Checks current order state, discovers riders and tries candidates. | [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) · [app/modules/dispatch/services.py:147](../app/modules/dispatch/services.py#L147) · [app/modules/dispatch/services.py:44](../app/modules/dispatch/services.py#L44) |
| [app/modules/dispatch/services.py:44](../app/modules/dispatch/services.py#L44) | Locks order and rider, then reserves one slot and saves the pending offer in a transaction. | [app/modules/dispatch/models.py:24](../app/modules/dispatch/models.py#L24) · [app/workers/tasks.py:93](../app/workers/tasks.py#L93) |
| [app/modules/dispatch/services.py:334](../app/modules/dispatch/services.py#L334) | Locks order, rider and offer to convert a valid reservation into an assignment. | [app/modules/riders/router.py:84](../app/modules/riders/router.py#L84) · [app/modules/orders/service.py:250](../app/modules/orders/service.py#L250) |
| [app/modules/dispatch/services.py:444](../app/modules/dispatch/services.py#L444) | Expires due offers, releases reserved capacity and reports whether to redispatch. | [app/workers/tasks.py:108](../app/workers/tasks.py#L108) · [app/modules/dispatch/services.py:147](../app/modules/dispatch/services.py#L147) |
| [app/modules/dispatch/models.py:20](../app/modules/dispatch/models.py#L20) | Defines offer deadlines, status, cycle and partial uniqueness indexes. | [app/modules/dispatch/enums.py:4](../app/modules/dispatch/enums.py#L4) · [migrations/versions/3d8c109ff030_enforce_unique_accepted_dispatch_offer.py:21](../migrations/versions/3d8c109ff030_enforce_unique_accepted_dispatch_offer.py#L21) |
| [app/modules/dispatch/enums.py:4](../app/modules/dispatch/enums.py#L4) | Defines pending, accepted, expired and cancelled offer states. | [app/modules/dispatch/services.py:334](../app/modules/dispatch/services.py#L334) · [app/modules/orders/service.py:250](../app/modules/orders/service.py#L250) |
| [app/modules/dispatch/schemas.py:6](../app/modules/dispatch/schemas.py#L6) | Defines the rider poll response with offer and order IDs. | [app/modules/riders/router.py:48](../app/modules/riders/router.py#L48) |

**Say at the handoff:** “Discovery gives me candidates. PostgreSQL decides who gets the slot. Celery schedules and retries work, and Beat helps rediscover work from committed rows.”

## Live tracking

| Open | What to point out | Follow next |
| --- | --- | --- |
| [app/modules/orders/router.py:142](../app/modules/orders/router.py#L142) | Authorizes the customer or admin, closes the initial read transaction, and opens SSE. | [app/modules/tracking/stream.py:45](../app/modules/tracking/stream.py#L45) |
| [app/modules/tracking/events.py:16](../app/modules/tracking/events.py#L16) | Builds per-order channels and publishes wake-ups for status, assignment and rider position updates. | [app/modules/orders/router.py:124](../app/modules/orders/router.py#L124) · [app/modules/riders/router.py:84](../app/modules/riders/router.py#L84) · [app/modules/tracking/stream.py:45](../app/modules/tracking/stream.py#L45) |
| [app/modules/tracking/stream.py:45](../app/modules/tracking/stream.py#L45) | Subscribes before loading the first snapshot, then refreshes on messages or a timed wait. Closes at completion. | [app/modules/tracking/service.py:118](../app/modules/tracking/service.py#L118) · [app/modules/tracking/stream.py:26](../app/modules/tracking/stream.py#L26) |
| [app/modules/tracking/service.py:118](../app/modules/tracking/service.py#L118) | Reads current order and rider data for the snapshot. Also serves the support context loader. | [app/modules/tracking/service.py:53](../app/modules/tracking/service.py#L53) · [app/modules/riders/service.py:70](../app/modules/riders/service.py#L70) · [app/modules/support/tools.py:49](../app/modules/support/tools.py#L49) |
| [app/modules/tracking/schemas.py:9](../app/modules/tracking/schemas.py#L9) | Defines the snapshot sent over SSE, including location and ETA when available. | [app/modules/tracking/stream.py:19](../app/modules/tracking/stream.py#L19) |
| [app/modules/tracking/enums.py:4](../app/modules/tracking/enums.py#L4) | Defines SSE and notification event names. | [app/modules/tracking/stream.py:26](../app/modules/tracking/stream.py#L26) · [app/modules/tracking/events.py:20](../app/modules/tracking/events.py#L20) |

**Say at the handoff:** “Redis tells the stream when to look again. The SSE event carries the current snapshot, so a missed wake-up can be covered by a later read.”

## Customer support and admin

```text
Support route -> customer ownership -> read order context -> fallback
    |
    v
OpenRouter may request tools -> server returns facts for the same order
    -> final text -> consistency check -> validated text or fallback

Admin route -> read page of active orders -> same delay rules -> list
```

| Open | What to point out | Follow next |
| --- | --- | --- |
| [app/modules/support/router.py:44](../app/modules/support/router.py#L44) | Binds the customer-authenticated support request. The admin listing uses its own role dependency. | [app/modules/support/service.py:30](../app/modules/support/service.py#L30) · [app/modules/support/router.py:65](../app/modules/support/router.py#L65) |
| [app/modules/support/service.py:30](../app/modules/support/service.py#L30) | Builds fallback, ends the database transaction before AI inference, and chooses the answer text. | [app/modules/support/tools.py:36](../app/modules/support/tools.py#L36) · [app/modules/support/delay.py:94](../app/modules/support/delay.py#L94) · [app/modules/support/openrouter.py:208](../app/modules/support/openrouter.py#L208) |
| [app/modules/support/service.py:68](../app/modules/support/service.py#L68) | Loads a page of nonterminal orders and classifies each before applying the optional reason filter. | [app/modules/support/tools.py:49](../app/modules/support/tools.py#L49) · [app/modules/support/delay.py:23](../app/modules/support/delay.py#L23) |
| [app/modules/support/tools.py:36](../app/modules/support/tools.py#L36) | Authorizes the order and loads payment, offer, tracking and availability facts. | [app/modules/orders/service.py:168](../app/modules/orders/service.py#L168) · [app/modules/payments/models.py:22](../app/modules/payments/models.py#L22) · [app/modules/dispatch/models.py:20](../app/modules/dispatch/models.py#L20) · [app/modules/tracking/service.py:118](../app/modules/tracking/service.py#L118) |
| [app/modules/support/tools.py:93](../app/modules/support/tools.py#L93) | Computes nearby availability for a READY unassigned order using heartbeat, capacity and cycle history. | [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) · [app/modules/support/delay.py:36](../app/modules/support/delay.py#L36) |
| [app/modules/support/tools.py:132](../app/modules/support/tools.py#L132) | Turns the already-authorized context into five read-only tool responses. | [app/modules/support/schemas.py:25](../app/modules/support/schemas.py#L25) · [app/modules/support/openrouter.py:242](../app/modules/support/openrouter.py#L242) |
| [app/modules/support/delay.py:23](../app/modules/support/delay.py#L23) | Classifies the observed wait state. The same file builds the deterministic answer. | [app/modules/support/enums.py:4](../app/modules/support/enums.py#L4) · [app/modules/support/delay.py:94](../app/modules/support/delay.py#L94) |
| [app/modules/support/openrouter.py:208](../app/modules/support/openrouter.py#L208) | Selects required tools, validates calls, sends tool results and requests final phrasing within a timeout. | [app/modules/support/openrouter.py:134](../app/modules/support/openrouter.py#L134) · [app/modules/support/openrouter.py:174](../app/modules/support/openrouter.py#L174) · [app/modules/support/openrouter.py:282](../app/modules/support/openrouter.py#L282) |
| [app/modules/support/schemas.py:10](../app/modules/support/schemas.py#L10) | Defines the question, structured reply, tool result and admin list contracts. | [app/modules/support/router.py:44](../app/modules/support/router.py#L44) · [app/modules/support/tools.py:132](../app/modules/support/tools.py#L132) |
| [app/modules/support/enums.py:4](../app/modules/support/enums.py#L4) | Defines the deterministic delay reason labels. | [app/modules/support/delay.py:23](../app/modules/support/delay.py#L23) · [app/modules/support/service.py:68](../app/modules/support/service.py#L68) |

**Say at the handoff:** “The server chooses the authorized order, computes the facts and builds a fallback. The model can improve the wording. The structured fields come from the server.”

## Migrations in upgrade order

[alembic.ini:1](../alembic.ini#L1) locates the migration environment. [migrations/env.py:8](../migrations/env.py#L8) loads configuration and all six model modules into shared metadata. [migrations/script.py.mako:1](../migrations/script.py.mako#L1) is the template used to generate migration files. Apply revisions in this order to reach the schema used by the running app.

| Open | Change | Runtime connection |
| --- | --- | --- |
| [migrations/versions/2da6f1da8865_create_users_table.py:22](../migrations/versions/2da6f1da8865_create_users_table.py#L22) | Users and roles. | [app/modules/auth/models.py:11](../app/modules/auth/models.py#L11) |
| [migrations/versions/cbb7c7aaf6c0_create_rider_and_restaurant_profiles.py:21](../migrations/versions/cbb7c7aaf6c0_create_rider_and_restaurant_profiles.py#L21) | Restaurant and rider profiles. | [app/modules/restaurants/models.py:15](../app/modules/restaurants/models.py#L15) · [app/modules/riders/models.py:20](../app/modules/riders/models.py#L20) |
| [migrations/versions/ec31f7940b4b_creates_order_tables.py:21](../migrations/versions/ec31f7940b4b_creates_order_tables.py#L21) | Orders and lookup indexes. | [app/modules/orders/models.py:24](../app/modules/orders/models.py#L24) |
| [migrations/versions/b0aede63bf3e_add_order_idempotency_fields.py:21](../migrations/versions/b0aede63bf3e_add_order_idempotency_fields.py#L21) | Adds the original idempotency columns and uniqueness rule. | [app/modules/orders/service.py:29](../app/modules/orders/service.py#L29) |
| [migrations/versions/99d3f3c9d93b_add_order_idempotency_fields.py:18](../migrations/versions/99d3f3c9d93b_add_order_idempotency_fields.py#L18) | Preserves the intermediate migration revision. | [migrations/versions/7a1d9e6c4b20_correct_order_idempotency_constraint.py:24](../migrations/versions/7a1d9e6c4b20_correct_order_idempotency_constraint.py#L24) |
| [migrations/versions/7a1d9e6c4b20_correct_order_idempotency_constraint.py:24](../migrations/versions/7a1d9e6c4b20_correct_order_idempotency_constraint.py#L24) | Replaces the original key/hash uniqueness rule with customer/key uniqueness. | [app/modules/orders/models.py:40](../app/modules/orders/models.py#L40) · [app/modules/orders/service.py:84](../app/modules/orders/service.py#L84) |
| [migrations/versions/288db5b27eeb_add_payments_and_payment_events.py:22](../migrations/versions/288db5b27eeb_add_payments_and_payment_events.py#L22) | Adds payment and event tables. | [app/modules/payments/models.py:22](../app/modules/payments/models.py#L22) |
| [migrations/versions/c3a8731efa7b_create_dispatch_offers_table.py:31](../migrations/versions/c3a8731efa7b_create_dispatch_offers_table.py#L31) | Adds offers and pending uniqueness. | [app/modules/dispatch/models.py:24](../app/modules/dispatch/models.py#L24) |
| [migrations/versions/3d8c109ff030_enforce_unique_accepted_dispatch_offer.py:21](../migrations/versions/3d8c109ff030_enforce_unique_accepted_dispatch_offer.py#L21) | Adds accepted-offer uniqueness. | [app/modules/dispatch/services.py:334](../app/modules/dispatch/services.py#L334) |
| [migrations/versions/57f1d0d65923_add_dispatch_cycles.py:18](../migrations/versions/57f1d0d65923_add_dispatch_cycles.py#L18) | Persists cycles, retry timestamps and expired-offer lookup. | [app/modules/dispatch/services.py:147](../app/modules/dispatch/services.py#L147) · [app/workers/tasks.py:130](../app/workers/tasks.py#L130) |

## Tests by flow

| Open | Follow it back to |
| --- | --- |
| [tests/test_health_endpoints.py:1](../tests/test_health_endpoints.py#L1) | [app/main.py:95](../app/main.py#L95) for liveness and readiness. |
| [tests/test_auth.py:1](../tests/test_auth.py#L1) | [app/modules/auth/router.py:17](../app/modules/auth/router.py#L17) and [app/modules/auth/security.py:48](../app/modules/auth/security.py#L48) for login and tokens. |
| [tests/test_auth_service.py:1](../tests/test_auth_service.py#L1) | [app/modules/auth/service.py:11](../app/modules/auth/service.py#L11) for normalized email and password verification. |
| [tests/test_authorization.py:1](../tests/test_authorization.py#L1) | [app/modules/auth/dependencies.py:55](../app/modules/auth/dependencies.py#L55) for role checks. |
| [tests/test_evaluation.py:1](../tests/test_evaluation.py#L1) | [app/modules/evaluation/router.py:23](../app/modules/evaluation/router.py#L23) for the hook and request behavior. |
| [tests/test_evaluation_service.py:1](../tests/test_evaluation_service.py#L1) | [app/modules/evaluation/service.py:47](../app/modules/evaluation/service.py#L47) for actor and profile creation. |
| [tests/test_order_endpoints.py:1](../tests/test_order_endpoints.py#L1) | [app/modules/orders/router.py:56](../app/modules/orders/router.py#L56) for order endpoints. |
| [tests/test_orders_service.py:1](../tests/test_orders_service.py#L1) | [app/modules/orders/service.py:54](../app/modules/orders/service.py#L54) for idempotency and other service decisions. |
| [tests/test_order_state_machine.py:1](../tests/test_order_state_machine.py#L1) | [app/modules/orders/state_machine.py:53](../app/modules/orders/state_machine.py#L53) for allowed transitions and guards. |
| [tests/test_payment_security.py:1](../tests/test_payment_security.py#L1) | [app/modules/payments/security.py:15](../app/modules/payments/security.py#L15) for signature verification behavior. |
| [tests/test_payment_webhook.py:1](../tests/test_payment_webhook.py#L1) | [app/modules/payments/dependencies.py:19](../app/modules/payments/dependencies.py#L19) and [app/modules/payments/router.py:37](../app/modules/payments/router.py#L37) for webhook request handling. |
| [tests/test_payment_service.py:1](../tests/test_payment_service.py#L1) | [app/modules/payments/services.py:136](../app/modules/payments/services.py#L136) for event recording and duplicate handling. |
| [tests/test_payment_postgres.py:24](../tests/test_payment_postgres.py#L24) | [app/modules/payments/services.py:136](../app/modules/payments/services.py#L136) for concurrent webhook writes. |
| [tests/test_rider_location.py:1](../tests/test_rider_location.py#L1) | [app/modules/riders/service.py:41](../app/modules/riders/service.py#L41) and [app/modules/riders/router.py:25](../app/modules/riders/router.py#L25) for Redis state and location authorization. |
| [tests/test_rider_discovery.py:1](../tests/test_rider_discovery.py#L1) | [app/modules/riders/service.py:107](../app/modules/riders/service.py#L107) for proximity, presence and capacity. |
| [tests/test_dispatch_worker.py:1](../tests/test_dispatch_worker.py#L1) | [app/workers/tasks.py:93](../app/workers/tasks.py#L93) for dispatch and expiry orchestration. |
| [tests/test_dispatch_offers_postgres.py:1](../tests/test_dispatch_offers_postgres.py#L1) | [app/modules/dispatch/services.py:44](../app/modules/dispatch/services.py#L44) for reservations and races. Open the [last-slot race](../tests/test_dispatch_offers_postgres.py#L290), [real-worker retry](../tests/test_dispatch_offers_postgres.py#L769), or [accept-versus-expire race](../tests/test_dispatch_offers_postgres.py#L984). |
| [tests/test_tracking_events.py:1](../tests/test_tracking_events.py#L1) | [app/modules/tracking/events.py:20](../app/modules/tracking/events.py#L20) for notifications. |
| [tests/test_tracking_service.py:1](../tests/test_tracking_service.py#L1) | [app/modules/tracking/service.py:53](../app/modules/tracking/service.py#L53) for ETA and snapshots. |
| [tests/test_tracking_stream.py:12](../tests/test_tracking_stream.py#L12) | [app/modules/tracking/stream.py:45](../app/modules/tracking/stream.py#L45) for SSE changes and completion. |
| [tests/test_support.py:1](../tests/test_support.py#L1) | [app/modules/support/service.py:30](../app/modules/support/service.py#L30) and [app/modules/support/openrouter.py:208](../app/modules/support/openrouter.py#L208) for authorization, tool use and fallback. |

**Test entry points.** [.github/workflows/ci.yml:25](../.github/workflows/ci.yml#L25) installs the locked environment, checks lint and formatting, and runs [scripts/test-integration.sh:4](../scripts/test-integration.sh#L4). That script starts [compose.test.yaml:1](../compose.test.yaml#L1), applies migrations and runs pytest. [.pre-commit-config.yaml:1](../.pre-commit-config.yaml#L1) wires local hooks. [ptw.ini:1](../ptw.ini#L1) configures the legacy watch runner, and [pyproject.toml](../pyproject.toml) contains the project test and watcher configuration.

## Package files and companion guides

- App package files mark the import structure. Start at [app/__init__.py](../app/__init__.py), [app/core/__init__.py](../app/core/__init__.py), [app/modules/__init__.py](../app/modules/__init__.py) and [app/workers/__init__.py](../app/workers/__init__.py). Feature packages are [app/modules/auth/__init__.py](../app/modules/auth/__init__.py), [app/modules/dispatch/__init__.py](../app/modules/dispatch/__init__.py), [app/modules/evaluation/__init__.py](../app/modules/evaluation/__init__.py), [app/modules/payments/__init__.py](../app/modules/payments/__init__.py), [app/modules/restaurants/__init__.py](../app/modules/restaurants/__init__.py), [app/modules/riders/__init__.py](../app/modules/riders/__init__.py), [app/modules/support/__init__.py](../app/modules/support/__init__.py) and [app/modules/tracking/__init__.py](../app/modules/tracking/__init__.py). [tests/__init__.py](../tests/__init__.py) marks the test package.
- For exact HTTP calls, use [API reference and demo](API_REFERENCE.md#delivery-demo). For setup, use [deployment](DEPLOYMENT.md). For design decisions, use [ARCHITECTURE.md](../ARCHITECTURE.md) and [project cheat sheet](PROJECT_CHEAT_SHEET.md). For spoken interview answers, use [walkthrough Q&A](WALKTHROUGH_QA.md).
