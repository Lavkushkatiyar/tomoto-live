# Tomato Live · 20-minute backend walkthrough Q&A

Use the timed route for rehearsal. The questions below it are follow-ups. Answers are written in first person so you can say them aloud. The requirement areas come from the repository's README, architecture, API reference and tests. A separate assignment brief wasn't available in the checkout. [README](../README.md#features) · [Architecture](../ARCHITECTURE.md) · [API reference](API_REFERENCE.md)

[20-minute route](#20-minute-route) · [Foundations](#foundations-orders-and-payment) · [Redis and tracking](#redis-geospatial-discovery-and-tracking) · [Celery and dispatch](#celery-dispatch-and-concurrent-writes) · [Customer support](#customer-support-and-openrouter) · [Demo and tests](#demo-deployment-tests-and-trade-offs)

## 20-minute route

| Time | What to say or show |
| --- | --- |
| 0:00–2:00 | Use the opening answer and trace one order on the diagram. Explain what PostgreSQL, Redis and Celery each own. |
| 2:00–5:00 | Cover identity, idempotent order creation, verified payment and the transition to READY. If showing code, start at the order status route. |
| 5:00–9:00 | Explain Redis GEO, heartbeat TTL, how we find an eligible rider, and why tracking uses SSE and Pub/Sub. |
| 9:00–13:00 | Follow the Celery task from READY to reservation. Explain acceptance versus expiry, the lock order and Beat recovery. |
| 13:00–18:00 | Walk through one customer question. Show ownership, the deterministic classifier, tool calling, and fallback. Cover the admin view if asked. |
| 18:00–20:00 | Name the strongest tests and discuss one limitation. Use a concrete example such as a lost READY enqueue or an OpenRouter timeout. |

### Q1. What did you build? Give me a 45-second overview.

**Say:** “I built the backend for a food delivery order from placement through delivery. A customer places an order, a signed webhook confirms payment, and the restaurant marks it ready. A Celery worker finds nearby riders using Redis and reserves one slot for an offer. PostgreSQL protects the order, assignment and capacity when operations race. The customer gets live updates over SSE. The support endpoint checks ownership and answers using the same order facts, with an optional OpenRouter response and a rule-based fallback.” [App entry point](../app/main.py#L25) · [Architecture](../ARCHITECTURE.md)

```text
Customer places order -> PLACED, payment PENDING
    |
    v
Signed payment webhook -> payment SUCCEEDED, order still PLACED
    |
    v
Restaurant ACCEPTED -> Restaurant READY -> queue dispatch
    |
    v
Worker finds nearby riders -> saves offer and reserves a slot
    |
    v
Rider accepts -> assignment saved, order still READY
    |
    v
Rider PICKED_UP -> Rider DELIVERED -> release slot, close tracking

Along the way:
Rider GPS -> Redis -> tracking stream -> customer
Customer question -> authorized order facts -> support answer
```

### Q2. Where would you take me if I asked to see the code?

**Say:** “I'd follow a single order ID across the router, worker, database transaction and support request.”

| To show | Open here |
| --- | --- |
| Commit READY and enqueue the order ID | [Order status route](../app/modules/orders/router.py#L97) |
| Query Redis GEO and check live riders | [Rider discovery](../app/modules/riders/service.py#L107) |
| Reserve capacity and create the offer | [Offer transaction](../app/modules/dispatch/services.py#L44) |
| Trace dispatch, expiry and periodic recovery | [Celery tasks](../app/workers/tasks.py#L93) · [Reconciliation](../app/workers/tasks.py#L130) |
| Authenticate the support request and build the fallback | [Support route](../app/modules/support/router.py#L44) · [Support service](../app/modules/support/service.py#L30) |
| Show the five tool responses and model loop | [Support tools](../app/modules/support/tools.py#L132) · [OpenRouter adapter](../app/modules/support/openrouter.py#L208) |
| Find the exact curl requests for a live demo | [Delivery demo](API_REFERENCE.md#delivery-demo) |

## Foundations, orders and payment

### Q3. Why this stack and how is the code organized?

**Say:** “FastAPI handles HTTP, validation and dependency injection, and Uvicorn runs it. Pydantic defines input and output contracts. Async SQLAlchemy and psycopg handle PostgreSQL access, and Alembic versions the schema. I use Redis for fast-changing location, wake-up signals and the Celery broker. Routers handle HTTP, services apply business rules and own transactions, and models define database constraints. HTTPX calls OpenRouter.” [Dependencies](../pyproject.toml#L9) · [Database session](../app/db/session.py#L14) · [App wiring](../app/main.py#L25)

### Q4. How do you authenticate and authorize a request?

**Say:** “Login verifies an Argon2 password hash in a thread pool and issues a signed JWT. Each protected request validates the token and reads the current user from PostgreSQL. An inactive user or changed role invalidates authentication. A role check establishes what the user can attempt. A service check then establishes whether they own that order, restaurant or rider profile. A rider's profile ID and the user ID in the token are separate IDs.” [Login](../app/modules/auth/service.py#L11) · [JWT](../app/modules/auth/security.py#L29) · [Authorization](../app/modules/auth/dependencies.py#L32) · [Order ownership](../app/modules/orders/service.py#L140)

### Q5. What happens if the customer submits the same order twice?

**Say:** “The client sends an idempotency key. I scope it to the customer and hash the validated request using stable JSON and a two-decimal total. A replay with the same key and request returns the existing order. Changing the request under that key returns 409. Concurrent inserts are handled by a PostgreSQL unique constraint and an insert that reads the winning row if it loses the race.” [Create order](../app/modules/orders/service.py#L29) · [Unique constraint](../app/modules/orders/models.py#L40)

### Q6. Why are order status and payment status separate? Who can change them?

**Say:** “Payment and fulfilment happen through different entry points. The webhook can set payment to SUCCEEDED while the order remains PLACED. The owning restaurant can accept a paid order and mark it ready. The assigned rider can mark it picked up and delivered. The customer can cancel their PLACED order. The owning restaurant can cancel ACCEPTED or READY, and an admin can cancel in those three cancellable states. We lock the order before checking and committing a transition.” [Transition rules](../app/modules/orders/state_machine.py#L8) · [Status transaction](../app/modules/orders/service.py#L192)

### Q7. How do you decide whether a payment webhook is valid?

**Say:** “I verify the timestamp and HMAC signature against the raw body before parsing it as a payment event. The allowed timestamp skew is five minutes. Then I lock the order, compare the Decimal amount with the order total, and persist the successful event and payment state in the same transaction. The current webhook supports payment success.” [Webhook dependency](../app/modules/payments/dependencies.py#L19) · [Signature verification](../app/modules/payments/security.py#L15) · [Payment transaction](../app/modules/payments/services.py#L136)

### Q8. Why have a payment table and a payment event table?

**Say:** “The payment belongs to one order. The event identifies a specific provider notification. Repeating the same event ID with identical bytes is safe, and a different body under the same ID conflicts. Different valid event IDs can belong to the same payment. A duplicate insert rechecks the stored fingerprint and rolls back any provisional writes. The current flow can record a valid success after cancellation and has no automatic refund workflow.” [Payment models](../app/modules/payments/models.py#L22) · [Event recording](../app/modules/payments/services.py#L102) · [Concurrency test](../tests/test_payment_postgres.py#L24)

### Q9. How do you create actors for a demo?

**Say:** “The evaluation endpoint creates customer, restaurant and rider accounts and returns their tokens and IDs. It seeds nearby locations for demo riders. The hook is disabled by default and belongs in an isolated environment because anyone who can call it when enabled can obtain actor tokens. During the demo I send a fresh rider location before marking READY so discovery has a current heartbeat even if the seeded one expired.” [Evaluation guard](../app/modules/evaluation/router.py#L23) · [Actor generation](../app/modules/evaluation/service.py#L47) · [Demo](API_REFERENCE.md#delivery-demo)

## Redis, geospatial discovery and tracking

```text
Rider location POST -> Redis GEO index + latest location + heartbeat
                            |
                            v
                    nearby IDs -> live heartbeat -> PostgreSQL capacity
                            |
                            v
                    worker tries to reserve a rider

Order status, assignment or rider location -> Redis Pub/Sub signal
    -> SSE reloads current facts -> customer sees a fresh snapshot
```

### Q10. What exactly lives in Redis?

**Say:** “I use a GEO index for nearby riders, a hash per rider for the latest coordinates and timestamp, and a heartbeat key per rider for presence. Pub/Sub carries tracking wake-ups. Celery uses the same Redis endpoint for its broker and result backend. PostgreSQL keeps durable orders, payments, offers and capacity counts.” [Redis writes](../app/modules/riders/service.py#L41) · [Tracking channel](../app/modules/tracking/events.py#L16) · [Celery configuration](../app/workers/celery_app.py#L11)

### Q11. What are the key names, and why does only the heartbeat expire?

**Say:** “`riders:geo` indexes rider positions. `rider:{id}:location` holds the last coordinates and server timestamp. `rider:{id}:heartbeat` expires after 60 seconds and is renewed by a report. This lets the backend distinguish the last known location from whether the rider is live. The three writes are grouped in a transactional Redis pipeline, and Redis GEO expects longitude first.” [Key definitions](../app/modules/riders/service.py#L19) · [Location writes](../app/modules/riders/service.py#L41)

### Q12. Walk me through nearby rider discovery.

**Say:** “I search around the restaurant, within five kilometres by default, using GEOSEARCH ordered nearest first. I batch heartbeat checks in groups of 20 and fetch the matching rider profiles from PostgreSQL. A live rider still needs database availability and spare capacity. I preserve Redis distance order and recheck capacity under locks when creating an offer. Twenty is the lookup batch size. The GEO query can return the whole matching set.” [Search](../app/modules/riders/service.py#L107) · [Defaults](../app/core/config.py#L15) · [Locked reservation](../app/modules/dispatch/services.py#L44)

### Q13. Why use Redis GEO instead of a PostgreSQL geospatial implementation?

**Say:** “Rider GPS changes often and discovery needs a quick nearby query plus freshness checks. Redis gives me both in the same service and avoids frequent durable GPS writes. PostgreSQL already owns the capacity decision. The trade-off is that we combine two systems, and location can change between discovery and reservation. I would revisit a database geospatial design if durable GPS history or richer spatial queries became requirements.” [Discovery](../app/modules/riders/service.py#L107) · [Reservation](../app/modules/dispatch/services.py#L44)

### Q14. Why use Lua for cleanup? What if a rider reports during cleanup?

**Say:** “A cleanup job scans the GEO members. For each member, a Lua script checks heartbeat absence and removes the member in one operation. If a fresh report already recreated the heartbeat, the script sees it and leaves the entry. The latest location hash can remain after cleanup. Discovery also checks heartbeat existence, so a stale GEO member is already excluded before cleanup removes it.” [Lua](../app/modules/riders/service.py#L21) · [Cleanup](../app/modules/riders/service.py#L161) · [Schedule](../app/workers/celery_app.py#L26)

### Q15. Why SSE instead of WebSockets or browser polling?

**Say:** “The rider already writes positions through HTTP POST. The tracking request only needs updates from server to customer. SSE gives me that stream over one HTTP request. A Redis signal tells the stream when to check again, and a timed refresh also catches missed notifications. Each connected stream still uses resources and reloads state independently.” [Tracking endpoint](../app/modules/orders/router.py#L142) · [Stream](../app/modules/tracking/stream.py#L45)

### Q16. What if we miss a Pub/Sub message or reconnect?

**Say:** “Pub/Sub is a wake-up signal. The SSE stream subscribes before reading its first snapshot, then refreshes on a signal or after a ten-second wait. Reconnecting returns a fresh snapshot. Several changes can combine into one update, and there is no replay history. On an observed terminal transition, the stream emits completion and closes.” [Publish](../app/modules/tracking/events.py#L20) · [Snapshots and terminal close](../app/modules/tracking/stream.py#L45)

### Q17. How is ETA calculated? What changes after pickup?

**Say:** “Before pickup I add the Haversine distances from rider to restaurant and from restaurant to destination, then add a two-minute pickup buffer. After pickup I use rider to destination with no pickup buffer. The default speed is 20 km/h and the road multiplier is 1.3. Delivery returns zero. If the rider is missing or their position is stale, or the order is cancelled, ETA is unavailable. This estimates travel from coordinates and fixed assumptions.” [ETA implementation](../app/modules/tracking/service.py#L28) · [Settings](../app/core/config.py#L33)

### Q18. What happens if Redis is unavailable?

**Say:** “PostgreSQL still holds committed order, payment and offer state. Redis failure can stop location writes, rider discovery, Celery messaging and SSE. Readiness returns 503 when Redis cannot be reached. Support can leave Redis-derived observations unknown and answer from available database facts for the handled Redis errors. Once Redis and the worker stack recover, reconciliation can revisit eligible dispatch work. Riders may need to send fresh positions.” [Readiness](../app/main.py#L100) · [Support context](../app/modules/support/tools.py#L63) · [Recovery scan](../app/workers/tasks.py#L130)

## Celery, dispatch and concurrent writes

```text
API commits READY -> Redis broker -> Celery worker -> PostgreSQL saves offer
                                                        |
                                                        v
                                             expiration task scheduled

Rider accepts in time -> reservation becomes active assignment
Offer expires         -> reservation released -> dispatch again

Beat -> reconciliation task -> find overdue offers or undispatched READY orders
```

### Q19. Why use Celery? What do the broker, worker, backend and Beat each do?

**Say:** “The Redis broker carries task messages. The Celery worker runs discovery, expiry, cleanup and reconciliation independently of the HTTP request. The Redis result backend stores task results with a 300-second expiry. Beat publishes scheduled jobs, including reconciliation every five seconds by default and cleanup every minute. PostgreSQL is where I check the outcome of an offer or assignment.” [Celery setup](../app/workers/celery_app.py#L11) · [Tasks](../app/workers/tasks.py#L93)

### Q20. Why commit READY before publishing the task? What if publish fails?

**Say:** “A worker can consume a task immediately, so the transaction commits READY before I send the order ID. Publishing can still fail after the commit. The route logs the broker error, and Beat's reconciliation scans for READY orders that are unassigned, have no pending offer and are due. The same recovery covers an offer committed before its expiry task was scheduled.” [Post-commit enqueue](../app/modules/orders/router.py#L104) · [Reconciliation](../app/workers/tasks.py#L130)

### Q21. What happens in the worker after it gets an order ID?

**Say:** “It reads current state and exits if the order is missing, assigned or no longer READY. It can reuse a pending offer and respects a future retry timestamp. It searches near the restaurant, rechecks dispatchability under the order lock, and tries eligible candidates in distance order. If a rider loses their last slot after discovery, the next candidate can be tried.” [Worker wrapper](../app/workers/tasks.py#L54) · [Dispatcher](../app/modules/dispatch/services.py#L195)

### Q22. What prevents two orders taking the same last rider slot?

**Say:** “Discovery gives candidates. The reservation transaction locks the order and then the rider. After the rider lock, it checks spare capacity again, increments the reservation, and inserts the offer in the same transaction. PostgreSQL enforces that active orders plus reserved slots stay within capacity. Partial unique indexes also limit an order to one pending and one accepted offer.” [Reservation transaction](../app/modules/dispatch/services.py#L44) · [Rider constraints](../app/modules/riders/models.py#L24) · [Offer indexes](../app/modules/dispatch/models.py#L24)

### Q23. What happens when acceptance and expiration race?

**Say:** “Both paths use order, rider, then offer locks. Acceptance checks the recipient, READY state, pending status and the stored deadline. Successful acceptance moves one reserved slot to active and assigns the rider in the same transaction. If acceptance arrives late while the offer is pending, it returns 409 and expiry handles the release. If expiry already resolved the offer, acceptance sees a nonpending offer. An already accepted offer for the same assignment can be retried without incrementing active orders again.” [Accept](../app/modules/dispatch/services.py#L334) · [Expire](../app/modules/dispatch/services.py#L444) · [Race test](../tests/test_dispatch_offers_postgres.py#L984)

### Q24. What does capacity look like during a complete order?

**Say:** “For capacity one, the counters are zero reserved and zero active initially. The offer changes that to one reserved and zero active. Acceptance changes it to zero reserved and one active. Delivery releases the active slot. If the offer expires or the order is cancelled before assignment, the reservation is released. A valid cancellation after assignment releases the active slot.” [Reservation](../app/modules/dispatch/services.py#L125) · [Acceptance counters](../app/modules/dispatch/services.py#L419) · [Terminal release](../app/modules/orders/service.py#L250)

### Q25. How do you retry after expiry without repeatedly offering to the same rider?

**Say:** “Each offer records the order's dispatch cycle. Riders with EXPIRED offers are skipped for that order in that cycle. When discovery finds candidates but they have all been excluded by prior expirations, I store a cooldown, default 30 seconds. Once due, a nonempty discovery can begin the next cycle. An empty discovery waits for the next reconciliation scan. The offer itself has a separate 30-second deadline.” [Offer TTL](../app/modules/dispatch/services.py#L27) · [Cycle preparation](../app/modules/dispatch/services.py#L147) · [Cooldown setting](../app/core/config.py#L31)

### Q26. Does Celery guarantee one execution? What if an expiry task runs early?

**Say:** “Dispatch and expiry use late acknowledgements, and a task can be delivered more than once. Worker operations handle this by checking current state and using transactions. A repeated dispatch may reuse an offer and schedule another expiry task. Once an offer has resolved, expiry does nothing. If an expiry task runs early, it schedules another attempt at the database deadline. Reconciliation also checks overdue offers.” [Task wrappers](../app/workers/tasks.py#L93) · [Expire service](../app/modules/dispatch/services.py#L444)

### Q27. Why use an out-of-process worker and separate database sessions?

**Say:** “Dispatch must survive the end of the request. It also has delayed jobs and periodic recovery, which belong in the worker system. Messages carry IDs, and workers load current state in fresh sessions. FastAPI reuses a connection pool, while the Celery async wrappers use short-lived engines with NullPool and dispose them after use.” [API sessions](../app/db/session.py#L14) · [Worker sessions](../app/workers/tasks.py#L35)

### Q28. What would you check if an order is READY and no offer appears?

**Say:** “I'd check that the order is unassigned, whether there is already a pending offer, and whether a cooldown is in effect. Then I'd check worker and Beat health, and verify that the rider has reported recently, is near the restaurant and has free capacity. The quick local launcher runs a worker without Beat. That can test the normal READY enqueue, but the full periodic recovery demo needs Beat.” [Dispatch checks](../app/modules/dispatch/services.py#L195) · [Search filters](../app/modules/riders/service.py#L107) · [Local launch paths](../README.md#start-the-services)

### Q29. Would you replace the reconciliation scan with an outbox?

**Say:** “An outbox would write an event record in the same database transaction as READY and let a separate publisher send it with retries. That gives a durable publication record and more visibility into enqueue lag. The current implementation recovers from the order and offer tables directly, so there is less infrastructure. Consumer idempotency would still matter with an outbox.” [Current enqueue](../app/modules/orders/router.py#L111) · [Current recovery](../app/workers/tasks.py#L130)

## Customer support and OpenRouter

```text
Customer asks about an order -> verify customer and ownership
    -> read order, payment, dispatch and tracking facts
    -> classify current state and build a fallback
    -> end database transaction
    -> OpenRouter configured?
       | yes                          | no
       v                              v
       request read-only tools         return fallback
       -> return server-bound facts
       -> request final text
       -> check text against facts
          | passes                    | fails or times out
          v                           v
          replace answer text          return fallback
```

### Q30. Walk me through “Why is my order taking so long?”

**Say:** “The customer sends a question and order ID to `POST /api/support/ask`. I validate their token, require the customer role and check they own that order. I load the order, payment, offers, tracking and rider availability, then compute the reason and a fallback answer. If the provider is configured, the model requests the necessary facts as tools, and the server returns them from the authorized context. Validated model text can replace the fallback's wording. The structured status, delay reason and ETA come from the application.” [Route](../app/modules/support/router.py#L44) · [Fact assembly](../app/modules/support/tools.py#L36) · [Orchestration](../app/modules/support/service.py#L30)

### Q31. What is a delay reason? Is the system measuring lateness?

**Say:** “The classifier describes what the order is currently waiting on. For example, payment pending, restaurant preparation, rider assignment, pickup, offline rider or in transit. A terminal order has no delay reason. Unknown observations can yield UNKNOWN. We don't store a promised delivery time or breach threshold, so I describe the current stage and estimate without claiming the delivery is overdue.” [Classifier](../app/modules/support/delay.py#L23) · [Support prompt](../app/modules/support/openrouter.py#L83)

### Q32. Give a concrete example of the classifier with an order that is READY.

**Say:** “If there is a valid pending offer, I report RIDER_ASSIGNMENT_PENDING. Without an assignment or valid offer, an eligible rider means assignment is pending, and a confirmed empty eligible set means RIDER_UNAVAILABLE. If I cannot observe availability, I can return UNKNOWN. Once a rider is assigned, READY means pickup is pending unless the rider is observed offline. The classifier uses presence and offer state at the time it is called.” [READY branches](../app/modules/support/delay.py#L36) · [Candidate availability](../app/modules/support/tools.py#L93)

### Q33. What are the five tools and what does each expose?

**Say:** “Each tool serializes a small portion of the server's authorized context. The model requests the tool by name.”

| Tool | Facts supplied by the server |
| --- | --- |
| `get_order_status` | Order ID, fulfilment status, creation and update times. |
| `get_order_tracking` | Whether a rider is assigned, observed presence, location update time and ETA. |
| `get_dispatch_history` | Cycle, retry time, and offer status and timestamps. |
| `get_payment_status` | Payment status for the authorized order. |
| `classify_delay_reason` | The reason returned by our application rules. |

[Tool implementations](../app/modules/support/tools.py#L132) · [Tool result schemas](../app/modules/support/schemas.py#L25)

### Q34. How do you force the model to gather the right facts?

**Say:** “The backend selects required tools with keyword rules. A question such as ‘Why am I waiting?’ requires status, tracking, dispatch history and reason. A payment-only question requires payment status. The model gets up to three tool rounds with tool calling required. After enough tools respond, the adapter requests final text with tools disabled. If the model never gathers the required facts, I return the fallback. Keyword detection is a simple heuristic.” [Tool selection](../app/modules/support/openrouter.py#L174) · [Model loop](../app/modules/support/openrouter.py#L208)

### Q35. Can a prompt make the model read another order, cancel it or refund it?

**Say:** “I treat the question as untrusted input. Order ownership is checked before the provider call. The adapter accepts only allowlisted tool names and rejects caller-supplied arguments, apart from an empty provider placeholder that it ignores. The application resolves tools against the same preloaded context. All five are read-only and support has no cancel, refund or dispatch tool. The authorization and tool boundary live in code.” [Ownership](../app/modules/support/tools.py#L36) · [Tool validation](../app/modules/support/openrouter.py#L134) · [Tool implementation](../app/modules/support/tools.py#L132)

### Q36. What information goes to the provider?

**Say:** “The adapter sends the system instructions, the customer's question, and structured results from whichever tools run. Those results can contain the order ID, status, timestamps, offer history, presence and ETA. The tracking tool exposes freshness and ETA without including raw GPS coordinates. The provider credential goes in the HTTPS authorization header. Free-text questions can contain information users type, so I'd consider retention and data minimization before setting production policy.” [Provider request](../app/modules/support/openrouter.py#L94) · [Messages](../app/modules/support/openrouter.py#L216) · [Tool schemas](../app/modules/support/schemas.py#L25)

### Q37. What keeps the final answer grounded? Can the model still be wrong?

**Say:** “Required tools give the model evidence. Then I screen the output for selected contradictions in status, payment, assignment, presence, location and ETA. A detected contradiction gives the deterministic response. These checks are phrase and pattern based, so they can miss paraphrases or reject legitimate wording. The API's structured fields remain deterministic even when the natural-language text comes from the model.” [Consistency checks](../app/modules/support/openrouter.py#L282) · [Response selection](../app/modules/support/service.py#L63)

### Q38. What if OpenRouter is slow, unconfigured or returns malformed output?

**Say:** “The deterministic answer is built first. Missing credentials or model, an HTTP failure or timeout, malformed output, insufficient tool coverage, or rejected output can all lead to fallback. I configure HTTPX's timeout separately and cap total model processing at 30 seconds. The API can return HTTP 200 with a fallback, so I would check provider activity to prove model use.” [Provider configuration](../app/modules/support/openrouter.py#L94) · [Total timeout and checks](../app/modules/support/openrouter.py#L208) · [Fallback](../app/modules/support/service.py#L43) · [Release checks](DEPLOYMENT.md#release-checks)

### Q39. Why end the database transaction before AI inference?

**Say:** “I load the context and build the fallback first, then end the database transaction before calling the external model. That avoids holding a database transaction while waiting on an outside service. The trade-off is that an order can change during inference. The answer reflects the context we read for that request.” [Support service](../app/modules/support/service.py#L30) · [Session configuration](../app/db/session.py#L23)

### Q40. Why use OpenRouter directly? Is there RAG or an agent framework?

**Say:** “The facts are structured and scoped to a single authorized order. I call OpenRouter through HTTPX and implement a small bounded function-calling loop. The model is configurable. The application already has explicit tools for the relevant facts, so the workflow uses SQL and Redis reads and has no vector retrieval or agent framework. A compatible model needs to support required tool calls and the final tools-disabled turn.” [HTTPX adapter](../app/modules/support/openrouter.py#L94) · [Function calling](../app/modules/support/openrouter.py#L208) · [Provider configuration](DEPLOYMENT.md#runtime-configuration)

### Q41. Can support tell me what happens if the rider goes offline?

**Say:** “An assigned rider with a confirmed missing heartbeat can yield RIDER_OFFLINE while awaiting pickup or in transit. An unavailable Redis lookup can leave presence unknown. ETA requires a fresh position and a present heartbeat. The support response can explain what we know from the database and omit the estimate when the live facts are missing.” [Support context](../app/modules/support/tools.py#L63) · [Delay rules](../app/modules/support/delay.py#L36) · [ETA freshness](../app/modules/tracking/service.py#L53)

### Q42. How does the admin endpoint work? Does it ask the AI?

**Say:** “The route requires an admin. It reads a page of nonterminal orders and applies the same deterministic classifier to each. The optional reason filter runs after database pagination, so a page can be short or empty even if later orders match. Waiting seconds come from the last order update, so they are approximate. This route does not call OpenRouter.” [Admin route](../app/modules/support/router.py#L65) · [Admin service](../app/modules/support/service.py#L68)

### Q43. What would you improve in support for wider deployment?

**Say:** “I'd measure provider latency, failure reasons, fallback rate and cost. Then I'd test a labeled set of questions against expected facts and add limits around request volume and dispatch history. Given more traffic, I'd consider pooling HTTP connections and using a lower inference budget. For stricter fact guarantees, I'd generate sentences from structured claims the server can validate.” [HTTP client](../app/modules/support/openrouter.py#L94) · [Tool history](../app/modules/support/tools.py#L149) · [Consistency filter](../app/modules/support/openrouter.py#L282)

## Demo, deployment, tests and trade-offs

### Q44. What would you show live if you only have time for one order?

**Say:** “I'd generate actors, place an order, show that payment must succeed before acceptance, then submit the signed event. I would open tracking, report rider location, change the order to READY and accept its offer. After pickup I'd ask support ‘Where is my order?’ and finish with DELIVERED and ETA zero. I'd keep the order ID visible through each step.” [Runnable demo](API_REFERENCE.md#delivery-demo)

**If showing code only:** Open the READY enqueue, locked offer creation and `answer_customer_question`. Point out where the source of truth changes from the request to the committed order row, to derived tracking and support facts. [Order route](../app/modules/orders/router.py#L97) · [Offer creation](../app/modules/dispatch/services.py#L44) · [Support service](../app/modules/support/service.py#L30)

### Q45. How do you prove the provider was actually used during the demo?

**Say:** “A successful support response can come from either path. I'd show configured provider activity or request logs without exposing credentials. In an isolated local rehearsal I can intentionally leave the provider unset and show the deterministic response. The support tests mock model calls and also verify fallback separately.” [Release checks](DEPLOYMENT.md#release-checks) · [Tool-call test](../tests/test_support.py#L269) · [Fallback test](../tests/test_support.py#L354)

### Q46. What tests give the strongest evidence?

**Say:** “I'd point to the PostgreSQL tests that make different orders race for the last slot, and acceptance race against expiration. The suite also tests a real Celery worker redispatching after expiry or cooldown, and a concurrent webhook test verifies one payment per order. For support I show authorization, scoped tool calls and provider failure fallback. The integration script uses dedicated PostgreSQL and Redis services.” [Last-slot test](../tests/test_dispatch_offers_postgres.py#L290) · [Expiry race test](../tests/test_dispatch_offers_postgres.py#L984) · [Worker test](../tests/test_dispatch_offers_postgres.py#L769) · [Webhook test](../tests/test_payment_postgres.py#L24) · [Support tests](../tests/test_support.py#L169) · [Integration script](../scripts/test-integration.sh#L15)

### Q47. How would you run this locally or deploy it?

**Say:** “Locally I start PostgreSQL and Redis with Compose, apply Alembic, and run Uvicorn, a worker and one Beat scheduler. The deployment image uses locked dependencies and a non-root user. Its default runs the API. The evaluation launcher runs the API and a worker with embedded Beat in one replica. For independent scaling I'd deploy those processes separately and keep one Beat schedule per broker.” [Local setup](../README.md#run-locally) · [Build and release](DEPLOYMENT.md#build-and-release) · [Container](../Dockerfile#L11)

### Q48. Does readiness prove the entire backend works?

**Say:** “Liveness checks whether the API responds. Readiness performs SELECT 1 and Redis PING. I check migrations separately and run a small end-to-end order to demonstrate that the broker, worker and tracking path are operating. I check provider activity separately because support can succeed through fallback.” [Health routes](../app/main.py#L95) · [Release checks](DEPLOYMENT.md#release-checks)

### Q49. Can this handle 50,000 orders per day?

**Say:** “That target averages about 0.58 orders per second if arrivals are uniform. It doesn't tell us peak load or how many rider reports, streams, retries and support calls each order creates. I haven't established that capacity with a load test. I'd measure peak API and queue latency, Redis and PostgreSQL load, connection usage, lock waits and SSE fan-out under a representative workload.” [Workload and limits](../ARCHITECTURE.md#workload-and-limits)

### Q50. Which bottleneck would you look at first and how would you scale it?

**Say:** “I'd first measure queue age, GEO result sizes and connection count for the actual traffic pattern. Dispatch workers can scale separately from the API, but more workers also compete for database connections and busy rider rows. GEO fetches the full matching set, reconciliation gathers matching IDs, and each stream can trigger its own snapshot reads. If measurement points there, I'd bound scans, reduce duplicate refresh work and evaluate separating broker traffic from tracking Redis.” [GEO query](../app/modules/riders/service.py#L123) · [Reconciliation query](../app/workers/tasks.py#L130) · [Stream loop](../app/modules/tracking/stream.py#L78)

### Q51. What trade-off would you highlight if the reviewer asks what's unfinished?

**Say:** “The core order and offer invariants have database protections. Around that, I chose eventual recovery between PostgreSQL and Celery, best-effort live tracking, and a bounded optional model call. For a larger production rollout, I'd prioritize measuring that recovery path, working out Redis isolation and capacity, and adding the missing refund and operational monitoring workflows according to requirements.” [Dispatch recovery](../app/workers/tasks.py#L130) · [Tracking events](../app/modules/tracking/events.py#L20) · [Support response](../app/modules/support/service.py#L43)

## Last-minute numbers

| Number | What it means |
| --- | --- |
| 60 minutes | Default JWT expiry. [Settings](../app/core/config.py#L17) |
| 300 seconds | Payment timestamp skew tolerance. [Webhook security](../app/modules/payments/security.py#L10) |
| 5 km / 20 IDs | Default rider search radius and per-batch lookup size. [Settings](../app/core/config.py#L15) |
| 60 seconds | Rider heartbeat TTL. Rider GEO cleanup is separately scheduled once a minute. [Heartbeat](../app/modules/riders/service.py#L19) · [Beat](../app/workers/celery_app.py#L26) |
| 30 seconds / 30 seconds / 5 seconds | Offer acceptance window, default cycle cooldown, default reconciliation cadence. [Offer TTL](../app/modules/dispatch/services.py#L27) · [Settings](../app/core/config.py#L31) |
| 10 seconds | SSE waits up to this long before checking the next snapshot without a notification. [SSE loop](../app/modules/tracking/stream.py#L78) |
| 20 km/h / 1.3 / 120 seconds | Default ETA speed, road multiplier and pre-pickup buffer. [Settings](../app/core/config.py#L33) |
| 3 tool rounds / 30 seconds | Maximum model tool rounds and total inference cap. The final text call follows the tool rounds within that cap. [OpenRouter limits](../app/modules/support/openrouter.py#L14) |
