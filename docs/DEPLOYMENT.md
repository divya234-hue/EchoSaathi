# Deployment

EchoSaathi runs as **one process** that serves the web app, the API and the live
connections. This guide uses the provided container setup. Nothing here deploys
automatically, and the project has not yet run in production; see
[the remaining risks](IMPLEMENTATION_REPORT.md#11-remaining-production-risks).

## What you need

- A Linux host with Docker and Docker Compose
- A domain name and an HTTPS proxy. Browsers allow the microphone only over HTTPS
- A Gnani API key; optionally an LLM key and an Exotel account

## First deployment

**1. Configure.** Create `backend/.env` from `backend/.env.example`:

```dotenv
GNANI_API_KEY=your-gnani-api-key
JWT_SECRET=at-least-32-random-characters
TRUST_PROXY=1
```

Generate the secret with
`python -c "import secrets; print(secrets.token_urlsafe(48))"`.

**2. Choose a database password**, in the shell or in a file named `.env` beside
`compose.yaml`. Use only letters and digits, because it becomes part of a URL.

```dotenv
POSTGRES_PASSWORD=your-database-password
```

**3. Start.** This builds the image, starts PostgreSQL, applies migrations and
then starts the app on `127.0.0.1:8080`:

```bash
docker compose up --build -d
docker compose ps
curl http://127.0.0.1:8080/readyz
```

**4. Create the first administrator.** It asks for a password:

```bash
docker compose run --rm app python -m app.cli create-user you@example.com --role admin
```

Registration is closed in production by default. Create accounts this way, or
set `REGISTRATION_OPEN=1`.

**5. Put HTTPS in front.** The proxy must pass WebSockets through and **keep the
original `Host` header**, which the server compares with `Origin`. With Caddy:

```text
app.example.com {
    reverse_proxy 127.0.0.1:8080
}
```

With nginx, inside an HTTPS `server` block:

```nginx
location / {
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header X-Forwarded-For $remote_addr;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 120s;
}
location /exotel/ {
    access_log off;  # the path can hold the phone-line token
    proxy_pass http://127.0.0.1:8080;
    proxy_http_version 1.1;
    proxy_set_header Host $http_host;
    proxy_set_header Upgrade $http_upgrade;
    proxy_set_header Connection "upgrade";
    proxy_read_timeout 120s;
}
```

These proxy examples have not been tested with this project. Set `TRUST_PROXY=1`
only when the app is reachable through your proxy alone; otherwise clients could
fake their address.

## Settings

Set these in `backend/.env` or the environment; the environment wins. Flags accept
`1` or `0`. The server refuses to start on an unsafe combination and says why.

### Application

| Variable | Default | Purpose |
|---|---|---|
| `APP_ENV` | `development` | `production` requires sign-in, PostgreSQL and `JWT_SECRET` |
| `HOST` | `0.0.0.0`, or `127.0.0.1` without sign-in | Address to listen on |
| `PORT` | `8080` | Port |
| `LOG_LEVEL` | `INFO` | `DEBUG`, `INFO`, `WARNING` or `ERROR` |
| `LOG_FORMAT` | `text`; `json` in production | Log style |
| `ALLOWED_ORIGINS` | none | Extra origins that may call the API, separated by commas. Not needed when the app serves its own page |
| `TRUST_PROXY` | `0` | Take the client address from `X-Forwarded-For` |
| `METRICS_TOKEN` | none | Turns `/metrics` on and protects it |

### Accounts and data

| Variable | Default | Purpose |
|---|---|---|
| `AUTH_REQUIRED` | `1` | `0` runs without accounts, for one person |
| `JWT_SECRET` | Random per start in development | Signs access tokens; at least 32 characters |
| `REGISTRATION_OPEN` | `1`; `0` in production | Whether anyone may create an account |
| `COOKIE_SECURE` | `0`; `1` in production | Send the refresh cookie over HTTPS only |
| `ACCESS_TOKEN_TTL_S` | `900` | Access token lifetime |
| `REFRESH_TOKEN_TTL_S` | `1209600` (14 days) | How long a sign-in lasts without use |
| `DATABASE_URL` | SQLite file in `backend/data/` | Set by `compose.yaml` |
| `DATABASE_POOL_SIZE` | `5` | PostgreSQL connections |
| `METRICS_RETENTION_DAYS` | `14` | Days of per-minute metrics kept in the database, from 1 to 90. Checked at startup |

### Calls

| Variable | Default | Purpose |
|---|---|---|
| `WS_MAX_CONNECTIONS_PER_USER` | `3` | Open pages per user |
| `WS_MAX_SESSION_S` | `3600` | Longest page connection |
| `EXOTEL_MAX_CALLS` | `1` | Phone calls at the same time |
| `PHONE_LINE` | `0` | Start with the phone-line simulation on |
| `SUMMARY_LLM` | `1` | Let the language model improve summaries |

### Transcript translation

Off by default. Read [Transcript translation](#transcript-translation) before turning it on.

| Variable | Default | Purpose |
|---|---|---|
| `TRANSLATION_ENABLED` | `0` | `1` lets pages ask for caller transcripts to be translated. Also needs `LLM_API_KEY` |
| `TRANSLATION_LANGUAGES` | `en,hi` | Languages offered, comma-separated. Only `en` and `hi` are accepted; anything else stops the server at startup |
| `TRANSLATION_TIMEOUT` | `5` | Seconds per translation, more than 0 and at most 15 |
| `TRANSLATION_MAX_CONCURRENT` | `4` | Translations in flight across the server, 1 to 16. Each uses one of translation's own threads, never the 64 shared with speech |
| `TRANSLATION_PER_CALL` | `2` | Translations in flight per page, 1 to 4 |

### Providers

| Variable | Default | Purpose |
|---|---|---|
| `GNANI_API_KEY` | **Required** | Speech recognition and voices |
| `LLM_API_KEY` | none | Turns on suggested replies and better summaries |
| `LLM_BASE_URL` | OpenCode Go | Chat completions address |
| `LLM_MODEL` | `deepseek-v4.1-flash` | Model name |
| `LLM_TIMEOUT` | `6` | Seconds |
| `LLM_SESSION` | Random per start | Provider session label; not used for sign-in |
| `EXOTEL_WS_TOKEN` | none | Turns the phone line on and protects it |
| `EXOTEL_API_KEY`, `EXOTEL_API_TOKEN`, `EXOTEL_ACCOUNT_SID`, `EXOTEL_SUBDOMAIN` | none | Needed to hang up calls |
| `EXOTEL_HANGUP_PATH` | `/v1/Accounts/{account}/Calls/{sid}/Hangup` | Override for the hangup address |

## Phone numbers

Connect Exotel as described in [EXOTEL-BRIDGE.md](EXOTEL-BRIDGE.md), then tell the
app who answers each number. Sign in as an administrator through the API, find the
user's `id`, and assign the number with its country code:

```bash
curl -H "Authorization: Bearer $TOKEN" https://app.example.com/api/admin/users

curl -X PUT -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"user_id":"<id>"}' \
  https://app.example.com/api/admin/phone-routes/<number>
```

The user must have the app open to receive a call.

## Conversation history

There is nothing to configure. Each user turns saving on in **Settings**. It
covers conversations and phone call records, and is off for new accounts, so the
server has no complete call log; use Exotel's for that. Users
find, read and delete conversations on the **Dashboard**. Administrators cannot
read other users' conversations through the app, but anyone with access to the
database or its backups can. Leave query strings out of your proxy's access log,
because dashboard searches appear there.

## Transcript translation

With `TRANSLATION_ENABLED=1` and `LLM_API_KEY` set, a page can ask for the caller's
transcripts to be translated between Hindi and English. The server sends nothing
until a user turns it on in the call's options (phase 5); the switch appears only
when translation is available. Replies the user sends are never translated.

**Before turning it on:**

- **Data.** Every transcript line the page asks for goes to the chat model provider
  (`LLM_BASE_URL`, OpenCode Go by default), as suggestions already do. Check that
  provider's terms on retention and training for your users' conversations. This
  has **not** been verified by the project. Turning translation on is your decision
  that those terms are acceptable.
- **Quality.** Hindi↔English translations have **not** been reviewed by native
  speakers or measured against reference translations. Outputs are checked
  automatically: not empty, not too long, in the right script, not a copy of the
  line, and every number kept. Those checks catch obvious failures, not wrong
  meanings. An offline evaluation exists (`backend/harness/translation_eval.py`,
  see `docs/TESTING.md`, "Translation evaluation"), but its reference translations
  are AI-drafted and **unreviewed**, and it has **not** been run against the
  provider. It gives no quality result to rely on yet.
- **Before relying on it,** in this order: have two native speakers per direction
  review the references (`backend/harness/data/translation/REVIEWING.md`) and import
  their reviews with `harness.translation_review import`; then, with the provider
  owner's approval because it uses credits, run
  `uv run python -m harness.translation_eval --system provider --allow-live` (210
  requests) and keep the report. The quality gates only say pass or fail after both.
- **Languages.** Only `en` and `hi` can be configured. Bengali, Marathi and the
  other recognised languages are refused until native speakers have reviewed
  their translations.

**What is kept.** With a user's history off, neither the transcript nor its
translation is stored. With history on, both are saved, each line with its
language and, if it was translated, the translation and its language. A
translation still pending when the call ends is dropped. Logs never contain
transcripts or translations, only a fixed failure reason.

**Limits and failures.** A translation that is slow, fails, meets an open circuit
breaker (five failures in a row pause translation for 30 seconds, separately from
suggestions and summaries), or finds every slot busy is reported to the page as
`failed` or `skipped`. The call continues either way. A synthetic benchmark
(`uv run python -m harness.translation_bench`, stand-in translator, no provider)
showed that with the default 4 slots, requests beyond them are refused as `busy` in
under 1 ms instead of queuing, and that capacity is about `slots ÷ provider
latency` (4 ÷ 0.3 s ≈ 13 translations a second on that machine). Real provider
latency has not been measured.

**Migration.** Revision `0003` adds two empty columns to `messages`
(`translation`, `translation_lang`) and changes nothing else. It can be undone with
`alembic downgrade 0002`, which deletes stored translations.

**Measurements.** `translations_total{outcome}` counts `ok`, `failed`, `timeout`,
`breaker_open` and `skipped`; `translation_seconds{outcome}` times requests sent to
the provider; `circuit_open{provider="translate"}` is 1 while translation is paused.
The admin metrics API has the same counts as the `translations` series, by outcome
and reason. None of them carries a language, user or conversation.

## Updating

Back up first. Migrations run before the new version starts.

```bash
git pull
docker compose up --build -d
```

Stopping or updating ends calls in progress; the server closes pages cleanly and
gives saves up to 12 seconds to finish (see [Durability](#metrics-history) for the
whole stop). To return to an older version, check out
its commit and restore the backup if the update included a migration.

## Backups

```bash
docker compose exec -T database pg_dump -U echosaathi -Fc echosaathi > echosaathi.dump
docker compose exec -T database pg_restore -U echosaathi -d echosaathi --clean < echosaathi.dump
```

Try a restore before you rely on it; these commands have not been tested with this
project. Backups contain conversations, so encrypt them and limit access.

The dump includes the metrics history (`metric_minutes`, `metric_flushes`). It
holds no personal data and nothing depends on it, so losing it loses charts only.
To leave it out, add `--exclude-table-data=metric_minutes
--exclude-table-data=metric_flushes` to `pg_dump`; the tables are then restored
empty and fill again from the next minute.

## Monitoring

- `/healthz` for liveness and `/readyz` for readiness. The image checks `/readyz`.
  With accounts on, `/readyz` answers 200 `{"status": "ok", "database": "ok",
  "schema": "ok"}` only when the database answers within 3 seconds **and** is at
  the newest migration this code ships. A database behind the code answers 503
  `{"status": "unavailable", "database": "ok", "schema": "outdated"}`; run the
  migrations (`docker compose run --rm migrate`). The revisions found and expected
  are logged (`readiness.schema_outdated`), not returned. Unreachable: 503 with
  `"database": "failed"`. Accounts off: 200 `{"status": "ok", "database": "disabled"}`.
- `/metrics` for Prometheus, with `METRICS_TOKEN` as the bearer token. Useful
  signals: `stt_connects_total` by outcome, `tts_requests_total`,
  `tts_first_audio_seconds`, `circuit_open`, `ws_connections`,
  `ws_rejected_total`, `phone_calls_total` and `http_requests_total` by status.
  Added for the engineering dashboard: `llm_purpose_seconds` and
  `llm_purpose_tokens_total` (by purpose), `reply_wait_seconds`,
  `reply_first_audio_seconds`, `suggestion_seconds`, `suggestions_total`,
  `ws_closes_total`, `ws_messages_total`, `call_events_total`,
  `stt_reconnects_total`, `stt_sessions_active` and `exotel_hangups_total`.
  Their definitions are in
  [AI_ENGINEERING_UPGRADE_PLAN.md](AI_ENGINEERING_UPGRADE_PLAN.md#4-metrics-definitions-and-schema).
  In `http_requests_total`, a page WebSocket counts as `101` however it ends, and
  `499` is a request whose client left before any answer was sent. Neither is a
  server error.
- `/api/admin/metrics` for administrators: see [Metrics history](#metrics-history).
- Logs are JSON on standard output in production. Join entries by `request_id`
  or `connection_id`.
- Alert rules for the metrics history are in `deploy/prometheus`; see
  [Alerts](#alerts). They are examples to install: nothing in this repository runs
  Prometheus or Alertmanager.

## Metrics history

The server saves the measurements behind the engineering dashboard to the
database, one row per minute, series and pair of dimension values, and keeps them
for `METRICS_RETENTION_DAYS` days. This needs accounts (`AUTH_REQUIRED=1`):
without a database the server keeps two hours in memory and the API is off.

**What is stored.** The table `metric_minutes` holds counts, sums, maxima, the
last level of gauges and a 41-bucket latency histogram. The series names and
dimension values come from a fixed list in `backend/app/core/telemetry.py`;
anything else is stored as `other`. There are no user IDs, email addresses, phone
numbers, conversation IDs, languages, transcripts, replies or error messages, and
no link to the users table. `metric_flushes` records which minutes this process
has saved, so that a retry cannot count a minute twice.

**Migration.** Revision `0002` adds both tables and changes no existing table.
With Compose the `migrate` service applies it before the app starts. Without
containers run `uv run --no-dev alembic upgrade head`. A SQLite database is
upgraded when the server starts. PostgreSQL is never upgraded by the server: if
the migration was skipped, saving fails, the failure is logged once a minute as
`metrics.save_failed`, and the unsaved minutes stay in memory (see below).

**How saving works.** Two background tasks wake a few seconds after each minute
starts. The sampler records the level of each gauge (`pages_open`,
`stt_sessions`, `phone_calls_active`) so that every minute has one; it never uses
the database, so it keeps going when the database is slow or down. The saver
saves the minutes that ended at least two minutes ago, 30 minutes per transaction,
each transaction limited to 20 seconds. A minute that already has a row, for
example from before a restart, is added to. If either task fails unexpectedly it
is logged as `metrics.worker_failed` and restarted after 1, 2, 4 … seconds, at
most a minute. Saving never holds up calls: measurements go to memory, and the
database work happens outside the lock that recording uses.

**Durability.** A measurement is only durable once its minute has been saved.

| Situation | What happens to measurements |
|---|---|
| Normal running | Saved 2 to 3 minutes after the minute ends |
| Database unavailable | Kept in memory and retried every minute. Up to 12 hours of unsaved minutes are kept; after that the oldest minute is dropped each minute |
| Database back | The backlog is saved within a minute or two, oldest first |
| Clean stop | Everything, including the current minute, is saved within 10 seconds. If that fails, it is lost, and the log says how many minutes (`metrics.shutdown_save_failed`) |
| Crash, power loss or forced kill | Every unsaved minute is lost: normally the last 3 minutes, during a database outage up to 12 hours |

A clean stop has three steps, each with its own limit, set in `app/main.py` and
`app/services/metrics.py`:

| Step | Limit |
|---|---|
| Close open connections and pages | 3 seconds (aiohttp's default would be 60) |
| Let call summaries and history saves finish | 12 seconds |
| Save the metrics | 10 seconds |

At most 25 seconds in all. `compose.yaml` allows 30 (`stop_grace_period`) before
the container is killed; a test keeps the sum, plus 3 seconds, within it. A shorter
grace period loses the last minutes.

Measured on 21 December 2026 with the image built from this repository, the same
stop settings as `compose.yaml` and PostgreSQL 17 (Docker Desktop on Windows 11):
three ordinary `docker compose stop` runs took 1.09, 1.09 and 0.96 seconds, exited
with code 0, and saved every pending measurement (50 of 50 requests each time,
including minutes not yet due for saving). With the database paused during the
stop, it took 13.17 seconds, exited with code 0, and logged
`metrics.shutdown_save_failed` with the one minute it could not save. Open calls
during a stop were not part of these runs.

**Watching it.** Prometheus series, without per-user labels:

| Series | Meaning |
|---|---|
| `metrics_unsaved_minutes` | Minutes held only in memory. Normally 3 or less; growing means saving fails |
| `metrics_last_save_timestamp_seconds` | When minutes were last saved. Older than a few minutes means the history is stale |
| `metrics_save_failures_total{stage}` | Failed saves (`save`), deletions (`retention`) and shutdown saves (`shutdown`) |
| `metrics_dropped_minutes_total` | Unsaved minutes dropped to keep memory bounded. Any increase is lost data |
| `metrics_worker_restarts_total{worker}` | Restarts of the `sampler` or `saver` task after an unexpected error |

The same events are logged: `metrics.save_failed`, `metrics.retention_failed` and
`metrics.shutdown_save_failed` with the number of unsaved minutes, and
`telemetry.unsaved_minutes_dropped`. In the API, `persistence.unsaved_minutes` and
`dropped_minutes` are the same figures for the current process. The overview's
top-level `unsaved_minutes` is different: it counts only the unsaved minutes inside
the requested window, so after a 10-hour outage a 1-hour window shows about 60
while the process holds about 600. Saved minutes are kept in
memory for two hours.

**Retention.** Rows older than the retention are deleted at startup and then once
a day, an hour of minutes per transaction. Deletion only touches saved rows, and
the shortest retention is one day.

**Reading it.** Two endpoints, for administrators only (checked by the server;
everyone else gets 401 or 403, and 404 when accounts are off):

| Request | Returns |
|---|---|
| `GET /api/admin/metrics?window=1h` | Every series over the window, by dimension pair |
| `GET /api/admin/metrics/series?name=llm_latency&window=24h&a=suggest&b=ok` | One series as evenly spaced points; `a` and `b` are optional filters |
| `GET /api/admin/metrics/series?name=provider_requests&window=1h&a=tts&b=ok,cached` | The same, with several values of a dimension added up: `b=ok,cached` counts both outcomes together |

`a` and `b` take one value or a comma-separated list of distinct values, without
spaces, at most 96 characters. Each value must be one the series declares (or
`other`); a repeated or empty value is refused with 422. The answer echoes `a`
and `b` as sent.

A read waits at most 10 seconds, for the saver and the database together, and then
answers 503. `window` is one of `1h`, `6h`, `24h`, `7d` and `14d`. Points are 1, 5, 15, 60 or
180 minutes apart, so a series has at most 168 points. The window includes the
current minute, which is incomplete. Timings are in milliseconds. `p50_ms` and
`p95_ms` are read from the histogram, so each is an upper estimate up to 25% above
the true value and never above the maximum; they are left out (`null`) when a group
has fewer than 20 values. Gauge `average` is the mean of the level at the end of
each minute. An unknown window, series or dimension value is refused with 422. If
the database cannot be read the answer is 503 `metrics_unavailable`. When the
window reaches back further than `METRICS_RETENTION_DAYS`, `precision` ends with a
sentence saying only that many days are kept, so a total is not read as the whole
window's.

The overview also has a `persistence` block: how saving has gone **since this
server process started**. It is read from the Prometheus series in the table under
"Watching it", so the two always agree.

```json
"persistence": {
  "scope": "process",
  "process_started_at": "2026-12-21T06:00:12Z",
  "database": true,
  "save_failures": {"save": 3, "retention": 0, "shutdown": 0},
  "worker_restarts": {"sampler": 0, "saver": 1},
  "unsaved_minutes": 2,
  "last_saved_at": "2026-12-21T09:58:02Z"
}
```

| Field | Meaning |
|---|---|
| `scope` | Always `process`. The counts are not for the requested window: they are the same for every window, and start again at 0 when the server restarts |
| `process_started_at` | When this server process started, in UTC |
| `database` | False when the server keeps no metrics history at all |
| `save_failures` | Failed attempts by stage: `save` (saving minutes), `retention` (deleting expired ones), `shutdown` (the final save while stopping). A `shutdown` failure happens as the process ends, so in practice only its log line and the Prometheus scrape before exit show it |
| `worker_restarts` | Background tasks restarted after an unexpected error: `sampler` (gauges) and `saver` |
| `unsaved_minutes` | Every minute held only in memory, whatever the window: what a restart would lose. Equal to `metrics_unsaved_minutes`. 0 without a database |
| `last_saved_at` | The last time a chunk of minutes was saved, in UTC, to the second. `null` until the first save in this process. A failed save leaves it unchanged, so it grows old while saving is stuck; with saving every minute, anything older than about 5 minutes means trouble |

When the database cannot be read at all, the overview answers 503 and this block
is not shown; Prometheus still has the same figures.

**In the web app.** Administrators see **Metrics** in the menu (`#/metrics`). The
page reads the two endpoints above: four requests per load or refresh (the
overview, one latency series, and the provider chart's served and failed outcomes
as two comma lists). It refreshes every minute while it is open, at once when the
tab comes back into view with figures over a minute old, and never starts a
request while one is running. It warns when minutes were dropped, saving is
behind (more than 5 unsaved minutes in `persistence.unsaved_minutes`), or nothing
has been saved for over 5 minutes. The warnings hold no counts, so a refresh does
not make a screen reader announce them again; the counts are under "Metrics
saving". It shows failed saves, task restarts, the unsaved backlog and the last
save from the `persistence` block, labelled as counts since the server started.
With a server older than `persistence.unsaved_minutes`, it shows the window's count
labelled "in this window".

**Recovery.** The history is not needed to run. If the tables are damaged, stop
the server, empty them (`DELETE FROM metric_minutes; DELETE FROM metric_flushes;`)
and start it again. Do not downgrade to `0001` for this: since revision `0003`,
that also deletes saved transcript translations.

## Alerts

`deploy/prometheus/echosaathi-metrics.rules.yml` holds alerting rules for the
metrics history, and `deploy/prometheus/scrape-config.example.yml` a scrape job to
go with them. **They are not deployed by this repository and are not active
anywhere unless you install them.** What was checked, on 21 December 2026:

- `promtool check rules` and `promtool check config` (Prometheus 3.17.0): valid.
- `promtool test rules echosaathi-metrics.rules.test.yml`: every alert fires at the
  expected time with the expected labels, and none fires on a healthy server.
- A unit test keeps the rules in step with the metric names and label values the
  server exports (`tests/platform/test_consistency.py`).
- In a throwaway Prometheus scraping the real image: the target was up through
  the bearer token file, all ten rules loaded, and pausing the database made
  `EchoSaathiMetricsSaveFailing` fire after about 5 minutes and
  `EchoSaathiMetricsSaveStale` after about 11. After the database came back the
  backlog drained within 30 seconds and the stale alert cleared.

No Alertmanager routing was tested, and none of this is running in any real
environment.

| Alert | Fires when | Severity |
|---|---|---|
| `EchoSaathiScrapeDown` | `/metrics` cannot be read for 5 minutes (server down, or wrong token) | critical |
| `EchoSaathiScrapeMissing` | The `echosaathi` job has no targets for 15 minutes | warning |
| `EchoSaathiMetricsSaveFailing` | 3 or more failed saves in 15 minutes | warning |
| `EchoSaathiMetricsRetentionFailing` | A failed deletion of expired rows in the last day | warning |
| `EchoSaathiMetricsBacklogGrowing` | More than 10 unsaved minutes for 5 minutes | warning |
| `EchoSaathiMetricsBacklogCritical` | More than 360 unsaved minutes (half the 720 kept before dropping) | critical |
| `EchoSaathiMetricsSaveStale` | The last save is over 10 minutes old | critical |
| `EchoSaathiMetricsNeverSaved` | No save 15 minutes after the process started | critical |
| `EchoSaathiMetricsMinutesDropped` | Any minute dropped in the last 10 minutes | critical |
| `EchoSaathiMetricsWorkerRestarting` | A metrics task restarted more than 3 times in 30 minutes | warning |

The rules assume a server with a database (without one nothing is ever saved and
`EchoSaathiMetricsNeverSaved` fires) and the job name `echosaathi`.
`EchoSaathiMetricsNeverSaved` uses `process_start_time_seconds`, which the
Prometheus client exports on Linux only, so it works with the container image but
not with a server run on Windows.

**Install.**

1. Put the metrics token in a file only Prometheus can read, for example
   `/etc/prometheus/secrets/echosaathi-metrics-token`, holding the same value as
   `METRICS_TOKEN`. Do not put the token in `prometheus.yml` or commit it.
2. Add the job from `scrape-config.example.yml` to `prometheus.yml`, with your
   server's address, and copy the rules file to the path under `rule_files`.
3. Route the `severity` label in Alertmanager to whoever is on call.

**Verify.**

```bash
promtool check rules echosaathi-metrics.rules.yml
promtool test rules echosaathi-metrics.rules.test.yml
promtool check config prometheus.yml
```

Then, in Prometheus, check that `up{job="echosaathi"}` is 1 and that the rules
show under *Alerts*. To see one fire, stop the database for 15 minutes on a test
server: `EchoSaathiMetricsSaveFailing` and then `EchoSaathiMetricsSaveStale`
should fire. Once it is back, the stale alert clears within a minute or two, but
`EchoSaathiMetricsSaveFailing` keeps firing until the last failure is 15 minutes
old: it reports that saves failed recently, not that they still fail.

## Scaling

**Run one copy.** Live calls, WebSocket tickets, rate limits and the unsaved
minutes of metrics are in that process's memory, so a second copy behind the same
address would break sign-in to calls and phone routing. Two copies saving the same
metrics minute could also lose one copy's counts. Measured capacity on one development machine is in
[TESTING.md](TESTING.md#load-test). To serve separate groups, run separate
deployments.

## Without containers

Set the same variables, then from `backend/`:

```bash
uv sync --frozen --no-dev
uv run --no-dev alembic upgrade head
uv run --no-dev python server.py
```

Build the web app first with `bun install --frozen-lockfile && bun run build` in
`web/`.
