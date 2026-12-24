# Alerts and webhooks

`services/alerts.py` turns ask states into alerts and delivers them to webhooks. It has
two parts: `AlertService` and `WebhookDispatcher`, both started by the app's lifespan
(and stopped after the streams, so a run's last state changes still alert). The routes
(webhooks CRUD, test button, delivery log, dead letters, the Events feed) are in
docs/api.md.

## Alert rules

An ask's spec can carry an alert rule (`AskSpec.alert`):

| Field | Meaning |
|---|---|
| `on` | the option key that raises the alert (`yes`, a count, a category) |
| `min_duration_s` | the incident must last this long before it alerts (default 0) |
| `cooldown_s` | the state must stay away from `on` this long before a new incident can start (default 60) |

`AlertService` reads every state change from the event bus (`EVENTS_TOPIC`). It ignores
changes the deep model rejected. For each ask with a rule it runs one `IncidentTracker`
per run:

- **Start.** An incident starts when the state becomes `on`. With the default yes/no
  debounce that is one confident reading (p(yes) >= 0.5, [docs/asks.md](asks.md)), so a
  rule with `min_duration_s` 0 alerts on one reading. Measured on real security clips (Decision-4B @256 / @512): 77 % / 74 %
  of incidents found at 0.0 / 2.1 false alarms per hour of footage without incidents. For fewer
  alerts on weak evidence use `min_duration_s` (the incident is dated by its readings, not
  by the slow exit) or the ask's `sensitivity: strict` (3 readings in a row at p >= 0.7:
  34 % / 40 % found, no false alarm on the same clips).
- **Flapping.** The incident goes on while the state flaps. It ends only when the state
  has been away from `on` for `cooldown_s`, checked when `on` comes back. A flapping
  state therefore gives **one** alert.
- **When it fires.** The alert fires once per incident, when the incident is `min_duration_s`
  old and the state is `on`.
  - Live streams: a timer.
  - Files analysed faster than real time: the media time of the next state change, or of the last
    frame when the file ends with the state on.
  - Time spent off within the cooldown counts towards the duration, so a door that
    flickers open-closed-open for a minute still alerts.
- **The alert record.** An `events` row of kind `alert`. Its id comes from run, ask and
  incident start, so a run resumed after a crash does not alert twice. In the same
  transaction one outbox row is written per enabled webhook whose event list is empty
  or holds `alert`.
- **Publishing.** The alert goes out on `ALERTS_TOPIC` and on the run's events topic,
  and the dispatcher is woken.

### After a restart

Incidents live in memory. When a run goes on in a new process (a deploy, a crash), the service reads
each ask's incident back from the stored state changes before the run's next change is looked at:

- **A state that is on and has not alerted** still does: at once if it has been on for
  `min_duration_s`, else when the rest of that time is up. The time counts in the run's media time,
  so the time the app was away does not count.
- **An incident that has alerted** stays the same incident: a state that flickers within the
  cooldown after the restart gives no second alert. So does an alert whose state change a crash cut off.
- An incident that was over before the restart is never raised afterwards.
- Only what was stored before the first change this process has yet to look at is read back, so
  changes stored while the service was behind, or the database away, are judged one by one.
- At most the newest 5000 state changes of an ask are read. A state that flapped through all of them
  without one cooldown in between counts as one incident, which has alerted if the run has any alert.
- Where retention removed the start of an incident, it counts as alerted.

A run that restarts to take an ask change keeps its incidents in memory.

### When an ask is edited during an incident

- A new wording, `min_duration_s` or `cooldown_s` applies to the incident that is going on: it keeps
  its start, and one that has alerted does not alert again. Alerts carry the question as it reads
  when they fire.
- A rule that is added, or whose `on` is changed, while the state is already on counts from when the
  state came on, so it can alert at once.
- An ask that is disabled (or deleted) stops waiting and does not alert. Enabled again, it is
  read back like after a restart.
- An ask leaves the alert service before its rows are deleted, which can take a while on a long
  history, so the other alerts do not wait for that. If the delete fails, the ask is back, and
  what changed meanwhile is judged then.

The service runs in its own task. A stream only publishes to the bus, which never
blocks, so alerting never slows a stream down.

### How long an alert is kept

An alert is an `events` row like a state change, and goes with its stream's history setting
(`retention_days`, [operations.md](operations.md#retention)):

- **A stream that keeps everything** (the setting empty, the default) keeps every alert, with its
  picture.
- **An acknowledged alert** goes once it is older than the stream's N days, like any event.
- **An alert nobody has acknowledged is kept 30 more days** (N + 30,
  `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`; 0: no extra time), with its event row and picture,
  then removed like the rest. N is the setting retention works with at that moment (during a
  stream's waiting period after a shorter setting, the previous one). Acknowledging an alert does
  **not** keep it: it then follows N. To keep alerts longer, raise the stream's setting or
  `OPENSPAN03_RETENTION_UNACKED_EXTRA_DAYS`; to keep everything while you look, set
  `OPENSPAN03_RETENTION_DRY_RUN=true`.
- Its age is proven before it goes: its run ended more than N + 30 days ago, or a kept picture of
  the run at or after the alert is that old (its own picture, normally). An alert without a picture
  on a run that is still going stays until that run ends.
- The first time this rule runs on a database (1.2.1) such alerts are only counted, for
  `OPENSPAN03_RETENTION_GRACE_HOURS` hours (24 by default). With that set to 0 there is no counting
  period: unacknowledged alerts older than N + 30 days go on the first pass, within about 5 minutes
  of the upgrade ([upgrade.md](upgrade.md) says what to do first).
- The webhook deliveries in the outbox are not part of this: they are a delivery log, not alerts.
  Their copies of an alert are never removed, and a delivery sent again later carries links to an
  alert that retention may have removed.

### The deep model and an alert

In a live run the fast model's change is shown at once as pending and the deep model
checks it in the background. The alert waits for that check, but never for long: one
deadline of **6 s** (`confirm_deadline_s`, queue wait included) counts from the change, and
when the deep model has not answered by then the change stands as unconfirmed (`confirmed:
null`), is stored, alerts and goes to the webhooks. So a hung or slow deep model adds at most
6 s plus one beat (the default model gives 1 to 2.6 beats a second, [models.md](models.md#what-was-measured)) to a change, its alert and its webhook; a
healthy one adds well under a second. The answer is applied when it comes, also while no frame does
(the camera was cut off right after the change) or the fast model is down. A rejection that arrives in time still stops the alert
(a change the deep model rejected never alerts). While confirmations miss their deadline the
stream is `degraded` with the cause (or, beside a worse one, the note) `deep_endpoint_slow`; it goes away when the deep model answers, or 60 s
after the last miss.

### When the database is away

State changes and alert decisions made while the database cannot be reached are **held in
memory, in order,** and written when it is back:

- A state change the service cannot process (it needs the ask's rule from the database)
  or an alert it decided but cannot write waits in a queue. The alert's incident, grouping and
  cooldown are decided in memory as usual, so they are consistent afterwards.
- The service tries again after 0.5 s, then every 1, 2, 4 s, up to every 5 s. Nothing
  overtakes what waits: a new change joins the queue behind it. Alerts are written first,
  then changes, each in the order they came.
- The alert is written once (its id comes from run, ask and incident start): the `events` row and one outbox
  item per webhook in one transaction, then it goes out on the bus and the dispatcher is woken.
  Its time (`t_media_ms`) is the incident's true start and `at` is when the alert was decided; the webhook body
  has `"delayed": true`. An alert held for a `min_duration_s` wait counts the held time towards it,
  but a wait that is over first looks at the ask's changes that are still held.
- **Cap:** 200 alerts and 2000 state changes (all streams together). Beyond that the newest are
  dropped and counted: `openspan03_alerts_lost` (Prometheus), `openspan03_alerts_held` shows what
  waits now, and while the database is down each stream's `database_down` detail says how many
  are held and how many were lost.
- **A run that was never stored** (the database went away just as it started, and it ended before the
  database was back) cannot have an alert: its alert is given up and counted as lost once the database
  has answered for 60 s without the run's row, so the alerts behind it go on.
- **A restart loses what is held.** The hold is memory only: if the app process dies (or is
  stopped while the database is still away) the held alerts and changes are gone, the log says
  how many, and their webhooks never fire. There is no durability beyond the database itself.
  A run that is resumed afterwards re-derives its states from the stored decisions, but an
  alert whose state change was never stored can be missed.
- A frozen database (`docker pause`) holds the write instead; nothing is held by the service.

## Webhook delivery

Each request is a JSON `POST`:

| Header | Value |
|---|---|
| `Content-Type` | `application/json` |
| `User-Agent` | `Open-Span-03-Webhooks/1` |
| `X-OpenSpan03-Event` | `alert` or `test` |
| `X-OpenSpan03-Delivery` | outbox item id; the same on every retry of that item |
| `X-OpenSpan03-Signature` | `t=<unix seconds>,v1=<hex>` |

Body of an alert:

```json
{"alert_id": "...", "ask": {"id": "...", "question": "Is the gate open?"}, "at": "2026-12-08T21:04:05+00:00",
 "confirmed": null, "frame_id": "...", "run_id": "...", "state": "yes",
 "stream": {"id": "...", "name": "Gate"}, "t_media_ms": 81200, "type": "alert"}
```

### Checking the signature

`v1` is HMAC-SHA256, keyed with the webhook's secret, over the ASCII bytes of `t`, a
dot, then the raw body. A receiver should:

1. Recompute the HMAC and compare it in constant time.
2. Reject a `t` more than **5 minutes** away from its own clock (the replay window).
3. Drop any `X-OpenSpan03-Delivery` id it has already seen in that window. Delivery is at
   least once, so a request can arrive twice.

Each attempt is signed anew, so a retry carries a fresh `t`.
`adapters/notify/webhooks.verify()` is the reference implementation:

```python
import hashlib, hmac, time

def verify(secret: str, header: str, body: bytes, window_s: int = 300) -> bool:
    try:
        parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
        t, got = int(parts["t"]), parts["v1"].encode("ascii")
    except (KeyError, ValueError, UnicodeError):
        return False  # a header that does not parse is a failed check, not a crash
    if abs(time.time() - t) > window_s:
        return False
    mac = hmac.new(secret.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest().encode()
    return hmac.compare_digest(mac, got)
```

`examples/webhook_receiver.py` is a complete receiver: it also refuses a body over 1 MiB before
reading it and acknowledges a delivery id it has already seen without acting twice.

### The outbox

Webhook secrets are stored encrypted (Fernet, like stream URLs) and decrypted only to
sign. The `webhook_outbox` table makes delivery survive restarts. `WebhookDispatcher`
polls it every 5 s and is also woken by each new alert.

1. **Claim.** Due items move their `next_attempt_at` one lease (60 s) ahead, in one
   statement: `UPDATE ... WHERE id IN (SELECT ... FOR UPDATE SKIP LOCKED) RETURNING`.
   Several dispatchers (several app processes) never claim the same item: an item
   another transaction is claiming is skipped. If the process dies mid-delivery, the
   item is tried again after the lease. Nothing is lost, but it can be delivered twice
   (a crash, or a database failure, after the receiver answered and before the result was stored:
   the item is sent again after the 60 s lease with the same `X-OpenSpan03-Delivery` id). So the
   guarantee is **at least once**, never exactly once: a receiver de-duplicates on the
   `X-OpenSpan03-Delivery` header (the same id on every retry and re-send of an item).
2. **Send.** The sender checks the URL policy on every request: `http`/`https` only, and
   loopback, link-local and metadata addresses are blocked by default for webhooks,
   and the connection goes to the address the policy checked (a name that answers differently
   the second time is refused), with the receiver's own `Host` and TLS name. Redirects are
   not followed, only the first 64 KiB of an answer is read, and 10 s is the limit for the
   whole attempt, not for each read. At most 4 deliveries run at once, all as async
   I/O on the event loop.
3. **Record** the result:

| Result | What happens |
|---|---|
| 2xx | `delivered` |
| 408, 425, 429, 5xx, timeout, connection error | retry after 10 s × 2^(attempt−1), at most 1 h, times a random 0.5 to 1; at least the receiver's `Retry-After` on 429/503 |
| other 4xx, 3xx, URL blocked | `failed` at once (retrying cannot help) |
| 8th failed attempt | `failed` |
| webhook deleted or disabled | `failed` |

`failed` is the dead letter. The row keeps `attempts` and `last_error`.

**What `delivered` means.** A row becomes `delivered` in one place (`WebhookDispatcher._deliver`),
only after the sender returned `ok`, which the HTTP sender says only for a 2xx status of that
request. A timeout, a reset, a 3xx, a 4xx, a 5xx, a blocked URL or a sender that raises is never
`delivered`. The result is stored after the receiver answered, so a crash in between leaves the
row `pending` (leased): it is sent again with the same `X-OpenSpan03-Delivery` id, never marked
without an answer. An open breaker only moves `next_attempt_at`; it drops no row. A requeue
touches `failed` rows only (a `delivered` row answers 409). With `DEBUG` logging each attempt
writes one line: delivery id, alert id, attempt number, receiver (without credentials), result,
status code, milliseconds and the monotonic time it was sent.

**Circuit breaker.** There is one breaker per webhook. After 5 failures in a row, the
webhook's due items wait 60 s (times a random 0.5 to 1) without using up attempts.
Then one trial request goes out, and its result closes or reopens the breaker.

**Test button.** `send_test(webhook)` sends one signed `test` request at once, outside
the outbox and without retries. It returns a `DeliveryResult` (`ok`, `status`, `error`,
`latency_ms`, `permanent`).

## Webhooks through the API

- The secret (`whsec_` and 43 random characters) is made by the server, shown once in
  the response that made it (POST, or PATCH with `rotate_secret`), stored encrypted and
  never returned again.
- The URL passes the webhook URL policy when saved and before every request
  (docs/sources.md). Responses show it without user, password, query or fragment.
- `failed` deliveries are the dead letters: `GET /dead-letters`, and `POST
  /dead-letters/{id}/requeue` or `POST /webhooks/{id}/requeue-failed` put them back to
  pending with attempts from 0.
- Acknowledging an alert (`POST /events/{id}/ack`) only marks it seen; it changes
  nothing for webhooks. On a stream with a history setting an acknowledged alert goes after N
  days, an unacknowledged one after N + 30 (above).

## Tests

| Check | Where | Footage |
|---|---|---|
| a flapping state from a real run (scripted model on a real clip, batch) gives one signed alert per incident; the receiver verifies every HMAC; the Events feed lists the same alerts | `tests/integration/test_live_api_real.py`, PostgreSQL | real 1280x720 H.264 (gen007); the model's answers are scripted |
| two dispatchers with their own connection pools drain 300 items: no item twice (the old read-then-update claim delivered all 300 twice) | `tests/integration/test_outbox_concurrency.py`, PostgreSQL | synthetic rows |
| a row is `delivered` only after a 2xx (status table, resets while the answer is read, a raising sender), a crash between the answer and the stored result retries after the lease with the same id, an open breaker loses no row, a requeue cannot touch a delivered row | `tests/unit/test_alert_delivery_guarantees.py`; the requeue also on PostgreSQL in `tests/integration/test_outbox_requeue.py` | synthetic |
| the fault suite (scenarios 5, 7, 8) checks every stored alert against a receiver that records each request and keeps what a reset removed (`GET /receiver/archive`) | `backend/tests/fault/` | real clip as the camera |
| a restart in the middle of an incident: the wait goes on, no second alert, a history of 200 000 changes | `tests/unit/test_alerts_restart.py`; PostgreSQL in `tests/integration/test_webhooks_postgres.py` | drawn frames, synthetic rows |
| rules, retries, breaker, API routes | `tests/unit/test_alerts.py`, `tests/unit/test_api_live.py` | synthetic |

## Not done here

- An acknowledged state-change event can be rewritten unacknowledged when its run
  writes the event again (its end time). Alerts are written once and are not affected.
