# AccioJob Round 2 walkthrough

## Before recording

Start the [local stack](../README.md#run-locally) or use an isolated evaluation deployment. Prepare the [six demo blocks](API_REFERENCE.md#delivery-demo) in one Bash session. Open Swagger, worker logs and the source links below. Keep secrets, tokens and provider account details off screen. Use one nearby online rider and run dispatch and acceptance together. Refresh location before showing ETA if narration takes more than a minute.

## Suggested recording · 5 minutes 40 seconds

| Time | Show | Explain |
|---|---|---|
| 0:00–0:25 | Swagger and readiness | A customer pays, a restaurant prepares the order and one eligible rider delivers it. Retries must preserve the assignment and capacity limits. |
| 0:25–1:00 | [Runtime diagram](../ARCHITECTURE.md#runtime-boundaries) and [task schedule](../app/workers/celery_app.py) | PostgreSQL owns business state. Redis holds live rider positions and carries queue and stream notifications. Beat schedules recovery work. |
| 1:00–1:55 | Demo steps 1–3. Show PLACED and PENDING, repeat step 2 with the same key, then sign and submit payment. | Compare order IDs. The payment changes to SUCCEEDED while the order remains PLACED. Show [validate_transition](../app/modules/orders/state_machine.py) and its payment gate. |
| 1:55–2:35 | Explain [find_nearby_available_riders](../app/modules/riders/service.py), then run step 4 at the end of this segment. | Refresh the rider heartbeat, mark ACCEPTED then READY and point out the dispatch task in worker logs. The customer stream is already open. |
| 2:35–3:15 | Immediately run step 5. Show the assigned rider ID and [accept_dispatch_offer](../app/modules/dispatch/services.py). | Acceptance consumes one reservation. The order remains READY until pickup. Explain the deadline check under lock. |
| 3:15–4:05 | Run the pickup and movement lines of step 6 separately. Point to the stream and [calculate_order_eta](../app/modules/tracking/service.py). | Compare pickup and delivery legs. A position update can be labeled eta_updated when the estimate changes. Pause between writes to see separate snapshots. |
| 4:05–5:05 | Refresh position and run the support request from step 6. Open [generate_ai_answer](../app/modules/support/openrouter.py) and [classify_delay_reason](../app/modules/support/delay.py). | Compare status, reason and ETA with tracking. Show provider evidence if available. With an existing admin token, show the active order before delivery. |
| 5:05–5:40 | Finish step 6. Show DELIVERED, the terminal SSE event and the final GET. | Explain the active-slot release in [release_order_capacity](../app/modules/orders/service.py). Close with the fixed-speed ETA and unmeasured peak capacity. |

## Mandatory questions

### How do you prevent double assignment?

Show [create_dispatch_offer and accept_dispatch_offer](../app/modules/dispatch/services.py), the [offer indexes](../app/modules/dispatch/models.py) and the [rider constraints](../app/modules/riders/models.py).

Two workers can discover the same candidate. Creating an offer locks the order first and reuses any pending offer. The worker then locks the rider and checks free capacity before reserving one slot in the same transaction as the offer insert. Different orders competing for the last slot serialize on the rider row.

For acceptance, the service looks up the order ID, then locks and reloads the order, rider and offer in that order. It checks ownership, recipient, pending status, deadline, READY state, absence of an assignment and an existing reservation. Assigning the rider, resolving the offer and moving one reserved slot to active all commit together. A failed check rolls back. A retry of the winning acceptance returns the current order without charging capacity again.

Two partial unique indexes independently cap pending and accepted offers at one each per order. The order lock and validation prevent conflicting transitions. The rider check constraint also prevents active plus reserved slots from exceeding capacity.

### What happens when a rider accepts after the timeout?

Show [get_rider_offers, accept_dispatch_offer and expire_dispatch_offer](../app/modules/dispatch/services.py), then [expire_offer_task](../app/workers/tasks.py).

The 30-second deadline lives on the offer. Listing hides it at the deadline. A client may still hold the ID, so acceptance checks the current UTC time again under lock. If the row is pending and `expires_at <= now`, the API returns **409 OFFER_EXPIRED** even if Celery is behind. If expiration already committed, it returns **409 OFFER_NOT_PENDING**. A retry of an already successful assignment follows the accepted-retry path.

The rejected request rolls back. The reservation stays occupied until expiration or cancellation resolves it. The expiration worker locks the same rows, ignores already resolved offers and reschedules early execution. When due it marks EXPIRED and decrements reserved slots once. It queues redispatch only for an unassigned READY order. Riders who timed out are skipped for that cycle. Exhausting a nonempty candidate list starts the cooldown. Reconciliation handles missed work.

### How do rider location writes scale?

Show [update_rider_location, store_rider_locations and cleanup_offline_riders](../app/modules/riders/service.py), then [publish_rider_location_events](../app/modules/tracking/events.py).

Each authenticated report verifies profile ownership, then pipelines a GEO update, latest-location hash and 60-second heartbeat in Redis. Frequent movement overwrites current coordinates without inserting a PostgreSQL history row. Discovery uses distance-sorted GEO results, checks heartbeat keys in batches and loads eligible database profiles. Missing heartbeats exclude riders immediately from discovery even before scheduled cleanup removes the GEO member. Lua rechecks presence before removal.

PostgreSQL still handles user, rider and active-order reads. Each active order receives a Pub/Sub notification, and each subscriber may reload a snapshot. To size the system, measure reports per second and concurrent streams alongside peak orders. Daily order count alone cannot predict those costs.

## Follow-up questions

| Question | Short answer and source |
|---|---|
| What if the worker crashes? | [collect_reconciliation_work](../app/workers/tasks.py) finds overdue pending offers and due, unassigned READY orders without pending offers. Beat schedules this every five seconds by default. Recovery requires a healthy broker and worker. |
| What if a task runs twice? | [dispatch_order](../app/modules/dispatch/services.py) reuses pending offers. Expiration locks and rechecks PENDING before changing counters. Duplicate scheduling is possible. |
| How is capacity restored? | [release_order_capacity](../app/modules/orders/service.py) releases active slots on delivery or assigned cancellation. Pending cancellation and expiration return reserved slots. Acceptance exchanges one reserved slot for one active slot. |
| How is the payment sender verified? | [verify_webhook_signature](../app/modules/payments/security.py) checks a timestamp within 300 seconds and compares the HMAC-SHA256 digest of timestamp, dot and raw bytes with a constant-time comparison. The payment service checks the amount. |
| How are retries identified? | [create_order](../app/modules/orders/service.py) scopes a key to a customer and hashes normalized input. [process_payment_event](../app/modules/payments/services.py) uses event ID and raw-body hash. Conflicting reuse returns 409. |
| What if SSE disconnects? | Reopen the authenticated GET. [stream_order_tracking](../app/modules/tracking/stream.py) subscribes and sends a fresh snapshot. There is no event replay. A terminal snapshot closes the connection. |
| How do tools work? | [support_tool_result](../app/modules/support/tools.py) exposes five read-only views of the authorized order. For “Where is my order?” the model must retrieve status and tracking before generating text. |
| How do you reduce hallucinations? | [answer_is_consistent](../app/modules/support/openrouter.py) screens contradictions and unsupported estimates. It is heuristic. The model can replace only the answer text. Status, ETA and delay classification remain server-derived. |
| What if OpenRouter fails? | [answer_customer_question](../app/modules/support/service.py) prepares a deterministic answer first. Missing configuration, timeouts, HTTP errors and invalid tool sequences can return that answer. A 200 response alone cannot demonstrate live inference. |
| What would you scale next? | Measure queue age, database waits, GEO result sizes and stream fan-out. Then separate API and worker resources, tune concurrency to connection budgets, batch reconciliation and consider isolating Redis workloads. These are future improvements. |
