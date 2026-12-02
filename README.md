# Stripe-format checkout webhook listener (local)

A standard-library Python 3.9+ listener that receives Stripe-format `checkout.session.completed` webhooks, verifies the HMAC signature, reconciles the payment against a reference CSV, and forwards exactly four fields to a notification receiver. **Local fixtures only - no live Stripe payments are processed.**

## Files
| File | Purpose |
|---|---|
| `listener.py` | Webhook listener (`127.0.0.1:8765`) - the completed integration |
| `receiver.py` | Local authenticated receiver (`127.0.0.1:8766/notify`), writes `receipts.jsonl` |
| `sign_and_send.py` | Signs and sends the fixture cases (unchanged) |
| `run_matrix.py` | Runs the 12 cases + retry regression, fills `Test_Case_Matrix.csv`, writes `testing_logs.txt` |
| `extra_tests.py` | Supplementary: duplicate-after-restart and 10-way concurrency checks |
| `checkout_transactions.csv`, `events/` | Reference data and source fixtures (unchanged) |
| `reference/API_CONTRACT.md` | The contract this implements |

## Installation
No dependencies. Python 3.9+ only. Clone/extract and open three terminals in the project folder.

## Environment variables
Never commit values. `.env.example` lists names; it is **not** auto-loaded - export them in every terminal.

| Variable | Used by | Meaning |
|---|---|---|
| `WEBHOOK_SECRET` | listener, sign_and_send | HMAC-SHA256 signing secret (random, e.g. 48 hex chars) |
| `RECEIVER_TOKEN` | listener, receiver | Bearer token the listener sends and the receiver requires |
| `RECEIVER_URL` | listener | `http://127.0.0.1:8766/notify` |
| `DEDUP_DB` | listener (optional) | Path of the dedup database; default `./processed_events.sqlite3` |

```bash
export WEBHOOK_SECRET="$(python -c 'import secrets;print(secrets.token_hex(24))')"
export RECEIVER_TOKEN="$(python -c 'import secrets;print(secrets.token_hex(24))')"
export RECEIVER_URL=http://127.0.0.1:8766/notify
```
```powershell
$env:WEBHOOK_SECRET='<random>'; $env:RECEIVER_TOKEN='<random>'; $env:RECEIVER_URL='http://127.0.0.1:8766/notify'
```
Terminal 1 `python receiver.py` - Terminal 2 `python listener.py` - Terminal 3 `python run_matrix.py` (or individual `python sign_and_send.py <case>`).

## Endpoints
* `POST http://127.0.0.1:8765/webhook` - header `Stripe-Signature: t=<unix>,v1=<hex>`; body = raw JSON event (max 64 KiB). Other paths: 404.
* `POST http://127.0.0.1:8766/notify` (receiver) - `Authorization: Bearer <RECEIVER_TOKEN>`.

Both bind to loopback only.

## Authentication
`v1 = HMAC-SHA256(WEBHOOK_SECRET, "<t>" + "." + <original raw body bytes>)`, compared with `hmac.compare_digest`. `|now - t| <= 300 s` is required. Verification happens on the original bytes **before** any JSON parsing. Signature values and tokens are never logged or returned.

## Processing and mapping
1. Signature/timestamp invalid or missing -> **401**.
2. Invalid JSON, non-object, or missing/invalid event `id`/`type` -> **400**.
3. `type != checkout.session.completed` -> **200** `ignored`, nothing forwarded.
4. Require `data.object.id`, `customer_email`, `currency`, `payment_status` (non-empty strings) and `amount_total` (positive integer, booleans rejected), else **400**.
5. `payment_status != "paid"` -> **422**. Otherwise `id`, email, amount and currency must exactly match a `paid` row in `checkout_transactions.csv`, else **422**.
6. Duplicate event ID (already forwarded) -> **200** `duplicate`, nothing forwarded.
7. Forward `{session_id, customer_email, amount_total, currency}` (from `data.object.id`, `customer_email`, `amount_total`, `currency`) with the bearer token, 2 s timeout.

| Receiver outcome | Listener response |
|---|---|
| HTTP 200 | **200** `forwarded`; event ID persisted |
| Other HTTP status / unreachable | **502**; event **not** marked complete (retry eligible) |
| Timeout (2 s) | **504**; event **not** marked complete (retry eligible) |
| Unexpected internal error | **500** generic message |

## Duplicate protection
Successful event IDs are stored in SQLite (`processed_events.sqlite3`, `PRIMARY KEY event_id`, committed before the 200 is returned), so they survive restarts. A per-event-ID lock serializes concurrent deliveries of the same event: 10 simultaneous requests produced 1 forward and 9 duplicates.

**Resetting state before a new test run** (stop both servers first):
```bash
rm -f processed_events.sqlite3* receipts.jsonl *.flag
```
Dedup state path: `./processed_events.sqlite3` (or `DEDUP_DB`). Both it and `receipts.jsonl` are git-ignored (`.gitignore`).

## Running the tests
`python run_matrix.py` requires an empty `receipts.jsonl`. It runs the 12 cases in order (duplicate directly after valid), measures the real receipt delta, fills the result columns of `Test_Case_Matrix.csv`, appends the optional retry regression (`receiver_failure --retry`, `timeout --retry`, after a 6 s wait) and writes `testing_logs.txt`. `python extra_tests.py restart|concurrent` runs the supplementary checks. Evidence of delivery is `receipts.jsonl` - not a Slack or Stripe receipt.
