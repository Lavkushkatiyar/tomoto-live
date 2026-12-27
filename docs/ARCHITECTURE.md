# Tomato Live architecture

## Runtime boundaries

```mermaid
flowchart TB
  C[Customer] -->|JWT requests| API[FastAPI and Uvicorn]
  API -->|SSE snapshots| C
  A[Restaurant, rider, admin] -->|JWT requests| API
  P[Payment sender] -->|Signed body| API
  API <-->|Async SQLAlchemy| DB[(PostgreSQL)]
  API <-->|GEO, presence, Pub/Sub| R[(Redis)]
  API -->|READY task| Q[Celery broker and results]
  B[Celery Beat] -->|Periodic tasks| Q
  Q ---|Same Redis URL| R
  Q <--> W[Celery worker]
  W <-->|Offers, locks, reconciliation| DB
  W <-->|Discovery and cleanup| R
  API <-->|HTTPS tool calls| L[OpenRouter]
```

[FastAPI](../app/main.py) registers the HTTP routers and exception handlers. [Authentication dependencies](../app/modules/auth/dependencies.py) decode the bearer token and verify the active user and current role in PostgreSQL. Services enforce relationships such as restaurant ownership and rider assignment. The API shares an [async Redis client](../app/core/redis.py) over the application lifespan.

PostgreSQL is authoritative for users, profiles, orders, payments, events, offers and rider counters. Those records need transactional updates, foreign keys and uniqueness under competing writes. Redis holds changing proximity and presence data, wakes streams and carries tasks. Losing a queue message does not erase the corresponding READY order. Losing location data requires fresh rider reports.

[API sessions](../app/db/session.py) use an async engine with five pooled connections and up to ten overflow connections per process. [Worker tasks](../app/workers/tasks.py) run async routines with short-lived engines using NullPool. Broker messages contain identifiers so tasks can check current state on execution.

## Order and payment lifecycle

```mermaid
stateDiagram-v2
    [*] --> Unpaid: Customer creates order
    Unpaid: PLACED / PENDING
    Paid: PLACED / SUCCEEDED
    Unpaid --> Paid: Verified payment.succeeded
    Paid --> ACCEPTED: Restaurant accepts
    ACCEPTED --> READY: Restaurant marks ready
    READY --> PICKED_UP: Assigned rider collects
    PICKED_UP --> DELIVERED: Assigned rider delivers
    Unpaid --> CANCELLED: Customer or admin
    Paid --> CANCELLED: Customer or admin
    ACCEPTED --> CANCELLED: Restaurant or admin
    READY --> CANCELLED: Restaurant or admin
    DELIVERED --> [*]
    CANCELLED --> [*]
```

The diagram separates two payment states of PLACED. Assignment changes `rider_id` while the order remains READY. [validate_transition](../app/modules/orders/state_machine.py) gates restaurant acceptance on payment success. [update_order_status](../app/modules/orders/service.py) locks the order with `FOR UPDATE`, refreshes it, checks access and transition, releases capacity when appropriate and commits. The [router](../app/modules/orders/router.py) then enqueues dispatch for READY and publishes tracking changes.

**Order retries.** In [create_order](../app/modules/orders/service.py), `generate_request_hash` hashes sorted compact JSON with the total formatted to two places. The key is scoped to the customer. A matching hash returns the current order. Reuse with different data returns 409. Concurrent inserts use `ON CONFLICT DO NOTHING` against `uq_orders_customer_idempotency_key`, followed by a read and hash check if another transaction won.

**Payment retries.** [verify_webhook_signature](../app/modules/payments/security.py) checks the timestamp and HMAC over the raw body before [payload validation](../app/modules/payments/dependencies.py). [process_payment_event](../app/modules/payments/services.py) compares the raw SHA-256 hash for a known event ID. For new events it locks the order, checks the amount, creates or reuses the unique payment per order and inserts the event using its primary key. A concurrent duplicate triggers a hash check and rollback of provisional writes. Changed bytes for the same ID conflict. Distinct valid IDs can reference one payment. Success updates payment and order payment status in the transaction. Only success events are implemented. There is no order-state gate on webhook processing or automatic refund on cancellation.

## Asynchronous dispatch

```mermaid
sequenceDiagram
    participant API as Order router
    participant DB as PostgreSQL
    participant Q as Redis broker
    participant W as Worker
    participant G as Redis GEO
    API->>DB: Commit READY
    API->>Q: Enqueue order ID
    Q->>W: dispatch_order_task
    W->>DB: Check order, pending offer and retry time
    W->>G: GEOSEARCH around restaurant, nearest first
    G-->>W: Candidate IDs and heartbeat checks
    W->>DB: Load availability and capacity in batches
    W->>DB: Lock order and filter expired riders in cycle
    alt Eligible candidate
        W->>DB: Lock order then rider, reserve and insert offer
        W->>Q: Schedule expiration at stored deadline
    else No eligible candidate
        W->>DB: Record cooldown if cycle exhausted
        Note over W,DB: Reconciliation revisits due orders
    end
```

The HTTP request need not wait for discovery, a rider response or a retry cycle. Enqueue happens after commit and can fail independently. The router logs a broker OperationalError. Periodic reconciliation covers this gap.

1. [dispatch_order](../app/modules/dispatch/services.py) exits for absent, assigned or non-READY orders, reuses a pending offer and respects future retry times.
2. [find_nearby_available_riders](../app/modules/riders/service.py) searches within 5 km by default. It pipelines heartbeat existence checks and loads online profiles in groups of 20, preserving ascending distance. Batch size limits each lookup, not the total GEO result. A rider must be available with spare capacity.
3. `prepare_dispatch_candidates` rechecks the order under lock. It excludes riders whose offers expired in this cycle. If a nonempty discovery result is exhausted by that filter, it sets `dispatch_retry_at` 30 seconds ahead by default. Once due, a nonempty discovery increments the cycle and clears the timestamp. Empty discovery simply waits for reconciliation.
4. `create_dispatch_offer` runs a separate transaction per candidate. It rechecks dispatchability, pending offer, cooldown and cycle exclusion, then locks the rider and rechecks database availability and capacity. A candidate who lost capacity can be skipped. Heartbeat and distance are discovery-time observations outside that transaction.

## Offer acceptance, timeout and capacity

```mermaid
flowchart TD
  P[Pending offer reserves one slot] --> L[Lock order, rider and offer]
  L --> V{Pending and before deadline?}
  V -->|Yes, valid recipient and order| A[Commit assignment and convert reservation to active]
  V -->|Late pending acceptance| X[409 OFFER_EXPIRED and rollback]
  X --> T[Expiration task or reconciliation]
  P --> T
  T --> D{Still pending and due under locks?}
  D -->|Yes| E[Expire and release reservation]
  D -->|Early| S[Reschedule at deadline]
  D -->|Already resolved| N[No change]
  E --> R[Redispatch if READY and unassigned]
  P -->|Order cancelled| C[Cancel pending offer and release reservation]
  A -->|Delivery or valid cancellation| F[Release active slot]
```

[Dispatch services](../app/modules/dispatch/services.py) serialize competing operations on the order. After an initial offer lookup, `accept_dispatch_offer` locks order → rider → offer and reloads rows. It validates the rider's user and recipient, checks PENDING and `expires_at > now`, requires an unassigned READY order and checks for a reservation. It decrements reserved slots, increments active orders, sets the order rider and resolves the offer as ACCEPTED in **one commit**. Exceptions roll back. A retry of the accepted offer with the same assigned rider returns the current order without repeating counter changes.

- [Offer indexes](../app/modules/dispatch/models.py) `uq_dispatch_offers_pending_order` and `uq_dispatch_offers_accepted_order` each enforce at most one row per order in their respective status. The order lock and state checks govern transitions between statuses.
- [Rider checks](../app/modules/riders/models.py) require positive capacity, nonnegative counters and `active_orders + reserved_slots <= capacity`. Reservation and offer creation commit together. The rider lock protects the last free slot even across different orders.
- [release_order_capacity](../app/modules/orders/service.py) decrements active orders on delivery or assigned cancellation. Unassigned cancellation resolves any pending offer as CANCELLED and releases its reservation.
- A 30-second deadline is enforced even if the worker is delayed. Late acceptance rolls back without releasing the slot. `expire_dispatch_offer` takes the same lock order, ignores resolved offers, reschedules early execution via the task wrapper and releases a due reservation exactly once in the expiration transaction. A subsequent acceptance sees `OFFER_NOT_PENDING`.

### Recovery and duplicate delivery

[Celery configuration](../app/workers/celery_app.py) uses Redis for broker and results. Dispatch and expiration use late acknowledgements. This permits redelivery in some failures and does not guarantee execution exactly once. A duplicate dispatch can reuse a pending offer and schedule another expiration. The locked status check makes duplicate expiration harmless.

Every five seconds by default, Beat schedules [reconcile_dispatch_task](../app/workers/tasks.py). `collect_reconciliation_work` finds overdue pending offers and READY orders without a rider, pending offer or future cooldown. It queues expiration and dispatch respectively. This covers a crash after reservation but before scheduling expiration, or after expiration but before redispatch. Recovery depends on working database, broker, Beat and workers. The interval is a scan cadence, not a completion deadline.

## Live location and ETA

```mermaid
sequenceDiagram
    participant Rider
    participant API
    participant R as Redis
    participant DB as PostgreSQL
    participant S as SSE stream
    participant C as Customer
    C->>API: GET track with bearer token
    API->>DB: Check order access
    S->>R: Subscribe and await confirmation
    S->>DB: Read current order
    S->>R: Read location and presence if assigned
    S-->>C: Initial snapshot
    Rider->>API: POST location
    API->>R: GEOADD, HSET, SET heartbeat
    API->>DB: Find rider's READY and PICKED_UP orders
    API->>R: Publish per-order notification
    R-->>S: Wake stream
    S->>DB: Reload order and pickup point as needed
    S->>R: Read position and heartbeat
    S->>S: Compute ETA and compare snapshots
    S-->>C: Changed snapshot or heartbeat
```

[store_rider_locations](../app/modules/riders/service.py) uses a transactional pipeline for `riders:geo` (longitude first), `rider:{id}:location` (coordinates and server UTC time) and `rider:{id}:heartbeat` (60-second TTL). Only the heartbeat expires automatically. Every 60 seconds cleanup scans GEO and runs Lua to recheck absence before removal, avoiding removal based solely on an earlier stale read. The last location hash can persist.

SSE fits one-way updates over HTTP. Rider writes already use POST, so the stream needs no bidirectional WebSocket protocol. [Tracking events](../app/modules/tracking/events.py) publish best-effort notifications to `order:{id}:tracking`. [stream_order_tracking](../app/modules/tracking/stream.py) subscribes before reading the snapshot. It reloads on a message or after a 10-second wait using fresh database sessions. A change emits one event in priority order of completion, status, assignment, ETA and location. Nonterminal iterations also emit a heartbeat. Lost notifications can be covered by refresh. Intermediate changes can coalesce. Streams have no replay log or event IDs.

[calculate_order_eta](../app/modules/tracking/service.py) uses Haversine distances in km. Before pickup it sums rider → restaurant and restaurant → destination. After pickup it uses rider → destination. Defaults give `ceil(km × 1.3 / 20 × 3600)` seconds plus 120 seconds before pickup. Delivery returns zero. Cancellation, missing assignment, missing heartbeat or a missing or at least 60-second-old position yields null. A stale last position can still appear on an active order. Terminal snapshots omit coordinates. No route network, traffic or promised deadline is modeled.

## Customer support

```mermaid
flowchart TD
  Q[Customer question] --> Auth[Authorize order and load facts]
  Auth --> Rules[Compute delay reason and fallback]
  Rules --> Config{Provider configured?}
  Config -->|Yes| AI[OpenRouter required tool calls]
  AI --> Tools[Validate calls and return server-bound facts]
  Tools --> More{Required facts collected?}
  More -->|Retry within three rounds| AI
  More -->|Yes| Final[Request text with tools disabled]
  Final --> Check{Consistent answer?}
  Check -->|Yes| Answer[Replace answer text only]
  Check -->|No| F[Return fallback]
  Config -->|No| F
  More -->|Exhausted| F
  AI -->|Timeout or provider error| F
```

[answer_customer_question](../app/modules/support/service.py) loads an authorized [order context](../app/modules/support/tools.py), builds the fallback and commits before external inference. OpenRouter provides a single chat-completions interface with configurable model selection. It receives the question and requested tool results. The model has no direct database access or write tool.

[generate_ai_answer](../app/modules/support/openrouter.py) requires tools based on question keywords. For example, a delay question requires `get_order_status`, `get_dispatch_history`, `get_order_tracking` and `classify_delay_reason`. A payment-only question requires `get_payment_status`. Calls are validated against this allowlist and cannot choose a different order. Up to three tool rounds precede one final text request. The overall inference timeout is capped at 30 seconds.

[classify_delay_reason](../app/modules/support/delay.py) checks terminal state, payment, restaurant stage, assignment, offers, rider availability and presence. Admin listing uses the same rules without calling the model. These describe operational state, not an SLA breach. Missing Redis facts can leave availability unknown. `answer_is_consistent` screens selected status, payment, assignment, location and ETA claims. These language checks are heuristic. Provider errors, missing tool coverage and detected contradictions fall back to deterministic text. Structured fields always come from application logic.

## Workload and limits

50,000 orders/day averages about **0.58 orders/second** if evenly distributed. That figure excludes peaks, repeated rider reports, concurrent streams, retries and support calls. It is a design input, not a load-test result.

- Short transactions localize contention to competing orders or riders. Separate workers allow discovery to scale independently. Watch lock waits, connection counts and queue age before increasing concurrency.
- Redis avoids durable GPS writes, but authentication, ownership and active-order lookups still read PostgreSQL. Dense searches return all nearby members. Each SSE subscriber consumes a Pub/Sub connection and triggers snapshot reads.
- Reconciliation collects all matching IDs. Admin classification loads context per order. Large backlogs or many subscribers warrant measuring query volume, batching scans and testing fan-out under peak load.
- One Redis service handles several workloads. Outages affect ingestion, discovery, streams and task delivery together. The evaluation launcher shares a replica and uses worker concurrency one. Neither provider quotas nor host resources have been benchmarked here.
