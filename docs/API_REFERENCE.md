# Tomato Live API

[Delivery demo](#delivery-demo) · [Local Swagger](http://127.0.0.1:8000/docs) · [Router registration](../app/main.py)

Paths are relative to the API origin. All path IDs are UUIDs. Examples abbreviate UUIDs as `<order>`, `<rider>`, etc. The demo uses returned values. Each protected role below requires `Authorization: Bearer <token>`. Send `Content-Type: application/json` for JSON bodies. Public routes need no bearer token. Other required headers are listed per operation. GET requests take no body.

[Authentication](../app/modules/auth/dependencies.py) checks the JWT, active user and matching role. Protected routes can return 401 for missing, invalid or expired credentials and 403 for a role or ownership mismatch. Invalid path, body, header or query fields generally return 422 with a list of field errors. [Handled errors](../app/core/exceptions.py) use this envelope

```json
{"error":{"code":"PAYMENT_REQUIRED","message":"Payment must succeed before order acceptance","details":null}}
```

## GET /

Public project overview. No headers or body required. Returns 200 JSON with the project name, description, API version, features, technology stack, documentation and health links, GitHub repository and developer. No route-specific errors or dependency checks.

```bash
curl -fsS http://127.0.0.1:8000/ | jq '{name, api_version, documentation, health, readiness}'
```

Example output for the selected fields

```json
{
  "name": "Tomato Live",
  "api_version": "0.1.0",
  "documentation": {"swagger": "/docs", "redoc": "/redoc", "openapi": "/openapi.json"},
  "health": "/health",
  "readiness": "/health/ready"
}
```

## Health, accounts and test actors

| Method and path | Access and request | Success example | Errors |
|---|---|---|---|
| `GET /health` | Public | 200 `{"status":"ok"}` | No dependency checks or route-specific errors |
| `GET /health/ready` | Public | 200 `{"status":"ready"}` | 503 `SERVICE_UNAVAILABLE` for PostgreSQL or Redis |
| `POST /api/auth/login` | Public · `{"email":"user@example.com","password":"<password>"}` | 200 `{"access_token":"<jwt>","token_type":"bearer"}` | 401 invalid credentials, 422 invalid email or password outside 1–128 characters |

### POST /api/eval/actors

Public when `ENABLE_EVAL_HOOKS=true`. Supply all three counts (0–1000 each), a positive integer capacity and a center point (latitude ±90, longitude ±180).

```json
{"riders":1,"restaurants":1,"customers":1,"near":{"lat":12.97,"lng":77.59},"rider_capacity":2}
```

200 returns rider and restaurant **profile IDs**, customer user IDs and ready-to-use tokens. Rider positions are seeded near the center. No admin or login passwords are returned.

```json
{"riders":[{"id":"<rider>","token":"<jwt>","capacity":2}],"restaurants":[{"id":"<restaurant>","token":"<jwt>"}],"customers":[{"id":"<customer>","token":"<jwt>"}]}
```

Errors include 404 when disabled, 422 for invalid fields and 503 for unavailable rider location storage.

## Orders

### POST /api/orders

Customer. Include `Idempotency-Key: <unique-key>` (1–255 characters with at least one non-whitespace character). Send a positive total with up to 12 digits and two decimal places, latitude ±90 and longitude ±180.

```json
{"restaurant_id":"<restaurant>","total":249.50,"delivery_latitude":12.98,"delivery_longitude":77.60}
```

201, including on a matching retry, returns a summary of the current order.

```json
{"id":"<order>","status":"PLACED","total":249.5,"payment_status":"PENDING"}
```

404 `RESTAURANT_NOT_FOUND`, 409 `IDEMPOTENCY_KEY_CONFLICT` for a changed request under the same customer/key, or 422 for missing key or invalid fields.

### GET /api/orders/{order_id}

Owning customer, owning restaurant, assigned rider or admin. A pending offer alone grants no access. Errors include 403 for unrelated users and 404 `ORDER_NOT_FOUND`.

**Order detail** is the shared 200 response for retrieval, status changes and offer acceptance. This example shows the result immediately after a rider accepts.

```json
{
  "id":"<order>","status":"READY","total":249.5,"payment_status":"SUCCEEDED",
  "customer_id":"<customer>","restaurant_id":"<restaurant>","rider_id":"<rider>",
  "delivery_latitude":12.98,"delivery_longitude":77.6,
  "created_at":"2026-01-01T10:00:00Z","updated_at":"2026-01-01T10:02:00Z"
}
```

### POST /api/orders/{order_id}/status

Send the target state, for example `{"status":"READY"}`. Returns 200 order detail as above with the new status. Immediately after transitioning to READY, `rider_id` is null. Access also requires the relationship checked by GET.

| From | Target | Authorized role |
|---|---|---|
| PLACED | ACCEPTED | Restaurant after payment succeeds |
| ACCEPTED | READY | Restaurant |
| READY | PICKED_UP | Assigned rider |
| PICKED_UP | DELIVERED | Assigned rider |
| PLACED | CANCELLED | Customer or admin |
| ACCEPTED or READY | CANCELLED | Restaurant or admin |

403 for a forbidden transition or relationship, 404 for missing order, 409 for `INVALID_STATUS_TRANSITION`, `PAYMENT_REQUIRED` or the state machine's `RIDER_NOT_ASSIGNED` guard, 422 for an unknown status. Access checks can reject an unassigned rider before validation.

## Payments

### POST /api/payments/webhook

Payment sender, authenticated by `X-Signature: t=<unix-seconds>,v1=<64-hex-digits>`. No bearer token. The only supported type is `payment.succeeded`. Supply a 1–255 character event ID and an amount matching the order total with the same precision rules.

```json
{"id":"evt-<order>","type":"payment.succeeded","data":{"order_id":"<order>","amount":249.50}}
```

[Signature verification](../app/modules/payments/security.py) computes HMAC-SHA256 over the timestamp text, one literal dot and the exact request bytes using the UTF-8 secret. The header has no spaces. The accepted time difference is at most 300 seconds in either direction. See [step 3](#3-sign-and-submit-payment) for signing code.

200 `{"status":"ok"}` also acknowledges an identical replay with a valid signature. Changed whitespace alone changes the stored payload hash. Errors include 400 `INVALID_SIGNATURE` or `INVALID_TIMESTAMP`, 404 `ORDER_NOT_FOUND`, 409 `PAYMENT_AMOUNT_MISMATCH` or `PAYMENT_EVENT_CONFLICT`, 422 `INVALID_PAYMENT_EVENT` after signature verification and 503 `WEBHOOK_NOT_CONFIGURED` if the secret is absent.

## Rider operations

All three require the rider token matching the path profile. Each can return 403 for another rider, 404 `RIDER_NOT_FOUND` or 422 for malformed input.

| Method and path | Request | Success example | Additional errors |
|---|---|---|---|
| `POST /api/riders/{rider_id}/location` | `{"lat":12.97,"lng":77.59}` · finite latitude ±85.05112878, longitude ±180 | 204 empty body | 503 location storage unavailable |
| `GET /api/riders/{rider_id}/offers` | No body | 200 `{"offers":[{"offer_id":"<offer>","order_id":"<order>"}]}` | Shared errors above |
| `POST /api/riders/{rider_id}/offers/{offer_id}/accept` | No body | 200 [order detail](#get-apiordersorder_id) with rider assigned and status READY on first acceptance | 403 wrong recipient, 404 `OFFER_NOT_FOUND`, 409 `OFFER_EXPIRED`, `OFFER_NOT_PENDING` or `ORDER_NOT_DISPATCHABLE` |

Offers appear oldest first, only while pending, unexpired and attached to an unassigned READY order. An empty list is valid. A matching accepted retry returns current order detail.

## Tracking

### GET /api/orders/{order_id}/track

Owning customer or admin. No body. Use `Accept: text/event-stream` for clarity. Errors before streaming include 403 for another customer's order or wrong role and 404 for a missing order. A connection failure after headers can interrupt the stream.

200 `text/event-stream` starts with a snapshot. Each event ends with a blank line.

```text
event: snapshot
data: {"order_id":"<order>","status":"READY","rider_id":null,"lat":null,"lng":null,"location_updated_at":null,"eta_seconds":null}

event: heartbeat
data: {}

```

Changes use `status_updated`, `rider_assigned`, `eta_updated`, `location_updated` or `order_completed` with full snapshots. Reconnect with a new GET for current state. Terminal orders close after the final event or initial terminal snapshot.

## Support and administration

### POST /api/support/ask

Owning customer. Send `{"order_id":"<order>","question":"Where is my order?"}` with 1–2000 characters after trimming. 200 example with illustrative ETA and wording

```json
{"answer":"Your order is on its way.","order_id":"<order>","status":"PICKED_UP","delay_reason":"IN_TRANSIT","eta_seconds":180}
```

ETA and delay reason may be null. Provider errors can produce a deterministic 200 response. Other errors include 403 for an unrelated order, 404 for a missing order and 422 for an invalid question or ID.

### GET /api/admin/orders

Admin only. Optional query parameters are `limit` (1–100, default 50), `offset` (0–10000, default 0) and `delay_reason`. No body. A valid admin account must already exist. 403 for non-admins, 422 for invalid bounds or reason.

```json
{"orders":[{"id":"<order>","status":"READY","delay_reason":"PICKUP_PENDING","waiting_seconds":24}]}
```

200 lists nonterminal orders newest first. Filtering happens **after** pagination, so an empty page can precede matches. Waiting time approximates seconds since the last order update. Reasons are `PAYMENT_PENDING`, `RESTAURANT_ACCEPTANCE_PENDING`, `RESTAURANT_PREPARATION`, `RIDER_UNAVAILABLE`, `RIDER_ASSIGNMENT_PENDING`, `PICKUP_PENDING`, `RIDER_OFFLINE`, `IN_TRANSIT` and `UNKNOWN`.

```bash
curl -fsS -H 'Authorization: Bearer <admin-token>' \
  'http://127.0.0.1:8000/api/admin/orders?limit=10&offset=0&delay_reason=PICKUP_PENDING'
```

## Delivery demo

Run the blocks in order in one Bash session with curl, jq and Python 3. Start the [local services](../README.md#run-locally) with hooks enabled. Use an isolated area without competing online riders. For a hosted demo, set `BASE` in step 1 to your isolated API origin. Stop on any HTTP error and keep tokens and signing keys private.

### 1. Generate actors

```bash
BASE=http://127.0.0.1:8000
json=(-H 'Content-Type: application/json')
actors=$(curl -fsS "${json[@]}" "$BASE/api/eval/actors" \
  -d '{"riders":1,"restaurants":1,"customers":1,"near":{"lat":12.97,"lng":77.59},"rider_capacity":2}')
rid=$(jq -er '.riders[0].id' <<<"$actors")
shop=$(jq -er '.restaurants[0].id' <<<"$actors")
customer="Authorization: Bearer $(jq -er '.customers[0].token' <<<"$actors")"
restaurant="Authorization: Bearer $(jq -er '.restaurants[0].token' <<<"$actors")"
rider="Authorization: Bearer $(jq -er '.riders[0].token' <<<"$actors")"
```

### 2. Create an order

```bash
order=$(curl -fsS "${json[@]}" -H "$customer" -H "Idempotency-Key: demo-$shop" \
  "$BASE/api/orders" -d "{\"restaurant_id\":\"$shop\",\"total\":249.50,\"delivery_latitude\":12.98,\"delivery_longitude\":77.60}")
echo "$order" | jq
oid=$(jq -er '.id' <<<"$order")
url="$BASE/api/orders/$oid"
```

### 3. Sign and submit payment

Enter the same secret configured on the server when prompted. Keep the body byte-for-byte identical between signing and sending.

```bash
read -rsp 'Webhook secret: ' PAYMENT_WEBHOOK_SECRET
echo
export PAYMENT_WEBHOOK_SECRET
body=$(printf '{"id":"evt-%s","type":"payment.succeeded","data":{"order_id":"%s","amount":249.50}}' "$oid" "$oid")
ts=$(date +%s)
sig=$(printf '%s.%s' "$ts" "$body" | python3 -c '
import hashlib, hmac, os, sys
print(hmac.new(os.environ["PAYMENT_WEBHOOK_SECRET"].encode(), sys.stdin.buffer.read(), hashlib.sha256).hexdigest())')
unset PAYMENT_WEBHOOK_SECRET
curl -fsS "${json[@]}" -H "X-Signature: t=$ts,v1=$sig" \
  --data-binary "$body" "$BASE/api/payments/webhook"
curl -fsS -H "$customer" "$url" | jq
```

### 4. Start tracking and dispatch

The background stream prints into this terminal. Run steps 4 and 5 together to stay inside the offer window.

```bash
transition() {
  curl -fsS "${json[@]}" -H "$1" "$url/status" -d "{\"status\":\"$2\"}" | jq
}
report_position() {
  curl -fsS "${json[@]}" -H "$rider" "$BASE/api/riders/$rid/location" -d "$1"
}
transition "$restaurant" ACCEPTED
curl -N -fsS -H "$customer" -H 'Accept: text/event-stream' "$url/track" &
stream_pid=$!
report_position '{"lat":12.97,"lng":77.59}'
transition "$restaurant" READY
```

### 5. Poll for this order and accept

```bash
offers="$BASE/api/riders/$rid/offers"
for attempt in {1..20}; do
  offer=$(curl -fsS -H "$rider" "$offers" | jq -r --arg id "$oid" \
    '.offers[] | select(.order_id == $id) | .offer_id')
  [[ -n "$offer" ]] && break
  sleep 1
done
if [[ -n "$offer" ]]; then
  curl -fsS -X POST -H "$rider" "$offers/$offer/accept" | jq
else
  echo 'No matching offer. Check worker and Beat, refresh location and retry step 5.'
fi
```

Continue only after seeing the assigned rider. If the offer expired, allow for the cycle cooldown before retrying.

### 6. Pick up, move, ask support and deliver

```bash
transition "$rider" PICKED_UP
report_position '{"lat":12.976,"lng":77.596}'
curl -fsS "${json[@]}" -H "$customer" "$BASE/api/support/ask" \
  -d "{\"order_id\":\"$oid\",\"question\":\"Where is my order?\"}" | jq
transition "$rider" DELIVERED
wait "$stream_pid"
curl -fsS -H "$customer" "$url" | jq
```

Look for DELIVERED, payment SUCCEEDED and a terminal stream snapshot with ETA zero. Rapid changes may be combined into one snapshot.
