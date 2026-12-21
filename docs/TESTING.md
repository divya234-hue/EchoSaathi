# Testing

No API key, microphone or phone line is needed. Providers are replaced by local
stand-ins, so these tests check this application, not Gnani, Exotel or the
language model.

## Run everything

Backend, from `backend/`:

```bash
uv run coverage run -m unittest discover -s tests -t .
uv run coverage report            # fails below 80%
uv run ruff check . && uv run ruff format --check . && uv run mypy
```

Web app, from `web/`:

```bash
bun run lint
bun run test
bun run build                     # includes the type check
```

Against PostgreSQL instead of SQLite:

```bash
TEST_DATABASE_URL=postgresql+asyncpg://postgres:test@localhost:5432/postgres \
  uv run python -m unittest discover -s tests/platform -t .
```

`TEST_DATABASE_URL` only names the server and the account. The tests never write to
the database it names. Each run creates its own database
(`echosaathi_test_<process>_<random>`), migrates it, empties its tables before
each test, and drops it when the run ends. The account therefore needs permission
to create databases (`CREATEDB`). A run that is killed can leave its database
behind; any database named `echosaathi_test_…` is safe to drop.

## What is covered

| Area | Files in `backend/tests/` | Examples |
|---|---|---|
| Accounts | `platform/test_auth.py` | Registration, token rotation and reuse, sign-out, roles, cross-site requests, rate limits |
| Isolation and history | `platform/test_history.py` | One user cannot read or delete another's data; saving is off by default |
| Dashboard | `platform/test_dashboard.py` | Search, dates and paging; no access across users, even for administrators; nothing saved while history is off |
| WebSocket | `platform/test_websocket.py`, `test_server.py`, `test_browser_mic.py` | Tickets, origins, invalid messages, limits, cleanup after a disconnect |
| Speech recognition | `platform/test_speech.py`, `test_stt.py` | Reconnection, pacing, reported failures |
| Providers | `platform/test_providers.py`, `test_llm.py`, `test_tts.py`, `test_tts_stream.py` | Timeouts, retries, circuit breaker, cancellation, cache |
| Phone calls | `platform/test_carrier.py`, `test_exotel.py` | Routing by number, timeouts, hangup, masked numbers |
| Call privacy | `platform/test_call_privacy.py` | No call record while history is off, including changes during a call and a slow hangup; owners, earlier records, account deletion |
| Measurements | `test_telemetry.py`, `platform/test_instrumentation.py`, `platform/test_disconnects.py` | Percentiles, fixed dimension values, thread safety, timing of replies and suggestions, how connections end (normal, abnormal, closed by the server) without counting as HTTP 500, a client that leaves early as 499, real 500s still counted, no personal data in measurements |
| Metrics history | `platform/test_metrics_history.py`, `platform/test_metrics_api.py` | One row per minute and dimensions, saving after the grace period, no double counting on repeated saves or a retry after an unclear commit, adding to a minute saved before a restart, a failed save kept and retried, measurements during a save, late measurements, shutdown save, the background task, gauges sampled every minute, bounded memory during an outage, batched retention, the retention setting's limits, percentiles across database and memory, evenly spaced series, reads that leave the event loop free, safe 503, administrators only, 404 without accounts, refused windows and dimension values, no personal data stored |
| Metrics reliability | `platform/test_metrics_reliability.py` | Gauges sampled while a save hangs, a hung save timed out and retried, a slow read answered with 503, reads served between chunks of a long catch-up, a crashed background task logged, counted and restarted with growing delays, no duplicate tasks on a second start, the Prometheus series for unsaved, dropped and failed saves, the shutdown log with the number of unsaved minutes, an admin read after a 12-hour outage that holds the event loop for under 50 ms, each PostgreSQL test run on its own database, no measurements left over from an earlier test |
| Platform | `platform/test_platform.py` | Settings, log redaction, headers, migrations, health, metrics; `/readyz` answers 503 `schema: outdated` when the database is behind the newest migration or was never migrated, without the revisions in the answer |
| Provider outcomes | `platform/test_outcomes.py` | A timeout is told from a failure by the exception's type, not its name: `requests` read and connect timeouts and a speech handshake `TimeoutError` are timeouts, an exception merely named like one is not; a language model answer that arrives after its deadline is a timeout, counted against the circuit breaker, and not used |
| Stopping | `platform/test_shutdown.py` | Connection, cleanup and metrics-save limits add up, with a margin, to less than `stop_grace_period` in `compose.yaml`; `server.py` passes the connection limit to aiohttp; with a request, a background task and the database all hanging, a stop ends within the sum and logs the minutes it could not save |
| Lists kept in two places | `platform/test_consistency.py` | Save stages and worker names used in the code match their allowlists both ways; the alert rules name only exported metrics and label values, watch every saving metric, have a severity and summary each, keep the critical backlog below the 720-minute limit and hold no credentials; the dashboard asks only for dimension values the server records |
| Saving health in the metrics API | `platform/test_metrics_persistence.py` | Failed saves by stage (save, retention, shutdown); restarts by worker (sampler, saver); the last save as a UTC time, unchanged by a failed save; nothing saved means `null`; no database; the same process-wide counts for every window while windowed figures differ; the whole unsaved backlog in `persistence.unsaved_minutes`, the same in every window (a 10-hour outage shows about 600 while the 1-hour window's count is at most 60), 0 after a save and without a database; 503 when the database cannot be read; no database or lock needed to read it; administrators only; earlier fields and the series answer unchanged. In `test_metrics_api.py` and `test_metrics_history.py`: comma lists of dimension values added up, from the database and from memory; repeated, empty or unknown values refused |
| Engineering metrics page | `web/src/test/metrics.test.tsx` | Each overview figure from the server's counts; "Not available" instead of 0 when a series or field is missing; empty windows; percentiles left out below 20 values; provider and connection outcomes; dropped and unsaved warnings; each window asked again and never shown under another's name; 503 with retry; a failed refresh keeps the last figures and says how old they are; refresh every minute; chart text alternatives and number tables; dates once a chart crosses midnight; only declared series requested; the menu link for administrators only; other roles see a refusal and make no request; a 403 from the server wins over the role the page believes and stops refreshing; the unsaved backlog taken from `persistence` (600 shown in every window while the 1-hour count is 60), with older servers' windowed count labelled as such; four requests per load and per refresh; Refresh and "Try again" inert while a request runs; the minute timer skips while one runs; changing the window clears the old window's error; a warning whose count changes keeps its element and words; coming back to the tab refreshes at once only when the figures are over a minute old |
| Web app | `web/src/test/` | Token refresh, reconnection, sign-in errors, reply states, microphone pause, navigation, settings, dashboard search, paging, deletion and failures |

## Results

Run on 20 December 2026.

| Check | Result |
|---|---|
| Backend, Windows 11, Python 3.14.10 | 347 tests: 346 passed, 1 skipped (the live API test); two runs in a row |
| Backend after engineering phase 1, 21 December 2026, Windows 11 | 375 tests: 374 passed, 1 skipped; 91% of statements covered. Not yet repeated on Linux or PostgreSQL |
| Backend after engineering phase 2, 21 December 2026, Windows 11, SQLite | 419 tests: 418 passed, 1 skipped; 91% of statements covered. **Not run against PostgreSQL**: no PostgreSQL server or Docker engine was available. The new queries were only compiled for PostgreSQL, not executed |
| Backend after the phase 2 reliability fixes, 21 December 2026, Windows 11, SQLite | 437 tests: 436 passed, 1 skipped; 92% of statements covered. The reliability tests passed three runs in a row. **Still not run against PostgreSQL**, for the same reason: neither a server nor a running Docker engine was available, so the private test database setup is also untested there |
| Backend, Linux container | The same 347 tests, two runs, same result |
| Backend, PostgreSQL 17 | 112 platform tests passed; migrations match the models |
| Statement coverage | 90% (63% before the upgrade, including the command-line tools that are now left out) |
| Web app | 47 tests passed; lint, types and build clean |
| Web app after engineering phase 3, 21 December 2026 | 70 tests passed, three runs in a row; lint, types and production build clean |
| After adding saving health to the metrics API, 21 December 2026, Windows 11, SQLite | Backend: 451 tests, 450 passed, 1 skipped; 92% of statements covered; the new tests passed three runs in a row. Web app: 73 tests passed, three runs in a row; lint, types and build clean. **Not run against PostgreSQL**: no server or running Docker engine was available |
| After the phase 3 audit fixes, 21 December 2026, Windows 11, SQLite | Backend: 489 tests, 488 passed, 1 skipped; 92% of statements covered; two full runs in a row, the shutdown tests three. Web app: 82 tests passed, three runs in a row; lint, types and build clean. **Not run against PostgreSQL**: no server, no PostgreSQL binaries and no running Docker engine were available, so migrations 0001 and 0002 up and down, timeout cancellation and pool recovery, aggregation and the private test database were not exercised there. A real container stop was not tested either |
| Metrics page persistence states in Microsoft Edge, 21 December 2026, real server with stand-in providers | Saving stuck, nothing saved yet, no database, and a 600-minute backlog with 60 in the window: axe-core (WCAG 2.2 A and AA) found no violations in any. The backlog card showed 600. One refresh made 1 overview and 3 series requests (2 of them provider). A refresh that changed the backlog from 40 to 41 left the warning element in place with no change inside it. Four presses of Refresh during a running request sent one request. The real server's `/readyz` answered `"schema": "ok"` on a database migrated by Alembic |
| Metrics page in Microsoft Edge, real server with stand-in providers, sample rows in SQLite | axe-core (WCAG 2.2 A and AA rules): no violations at 1280, 768, 390 and 320 px, in the three themes, with a chart's number table open, and at 200% text. No sideways page scrolling. Arrow keys change the window; focus ring visible. A normal user sees no menu link, the page makes no metrics request, and the server answers that user's token with 403 and no token with 401 |
| `ruff`, `mypy` | Clean |
| `pip-audit`, `bun audit` | No known vulnerabilities |

The lowest coverage is in `gnani.py` (31%), whose voice-cloning and file functions
are used by manual tools, and `tts.py` (77%), where local speaker playback is not
tested.

**CI on GitHub** ran once, on commit `ff99820`. The web, image and secret-scan jobs
passed. The backend job failed on the missing documentation row, so its later steps
(coverage, PostgreSQL, migrations, dependency audit) have not yet run there. Check the latest
run on GitHub for the current state.

## Load test

`backend/loadtest/run.py` runs the real server in a second process, with local
stand-ins for speech recognition and synthesis. Each simulated caller streams audio
in real time, sends replies, and loses its provider connection once.

```bash
uv run python loadtest/run.py                       # 1, 10, 25 and 50 calls
uv run python loadtest/run.py --calls 25 --seconds 30
```

Measured on 20 December 2026: Windows 11, 16 logical processors, Python 3.14.10,
20 seconds per row, with server and callers on the same machine. Times are
median / 95th percentile in milliseconds.

| Calls at once | Audio pace | Transcript delivery | First audio of a reply | Recovery after a provider drop | Errors |
|---|---|---|---|---|---|
| 1 | 99.8% of real time | 82 / 167 | 18 / 24 | 455 (1 of 1) | 0 |
| 10 | 99.5% | 53 / 97 | 15 / 25 | 429 / 478 (10 of 10) | 0 |
| 25 | 99.9% | 50 / 80 | 17 / 27 | 339 / 489 (25 of 25) | 0 |
| 50 | 99.9% | 48 / 76 | 14 / 27 | 393 / 492 (50 of 50) | 0 |

After every run, no page or provider connection was left open.

**How to read this.** These are the server's own delays. Real calls add the
provider's and the network's time, which are much larger. The test does not cover
50 real provider sessions, provider account limits, long calls, or 50 phone calls.
It is not a capacity promise.

## Manual checks

| Check | Result |
|---|---|
| Full flow in Microsoft Edge with a simulated microphone and stand-in providers: register, turn on history, talk, reply, recover from a provider drop, end, read history, reload, sign out | Passed twice on 20 December 2026 |
| Dashboard in Microsoft Edge with the real server and sample conversations, at 320, 390 and 1280 pixels wide: search in English and Hindi, dates, paging, reading, deletion. `axe-core` found no WCAG A or AA violations in the three themes | Passed on 20 December 2026 |
| Redesigned web app in Microsoft Edge, with the real server for accounts and history and a scripted call: 4 languages, 3 themes, widths from 320 to 1366 pixels, 200% text, high contrast, keyboard focus, lost connection, simulated microphone. Details in [FRONTEND.md](FRONTEND.md#5-accessibility-results) | Passed on 20 December 2026; no `axe-core` violations |
| Container image and Compose: health, migrations, non-root user, read-only files, no private files inside, clean stop | Passed on 20 December 2026 |
| Sign-up through the Vite development server | Passed on 20 December 2026, after fixing a proxy setting that blocked it |

## Not tested

- Real Gnani, language model or Exotel services since this upgrade. One opt-in
  test calls Gnani and uses credits: `RUN_LIVE=1 uv run python -m unittest tests.test_live_api -v`
- A physical phone or tablet, Safari or Firefox
- Screen readers, and translations by native speakers
- A phone line shared by several users, beyond simulated calls
- The Prometheus alert rules in `deploy/prometheus` with `promtool` or a running
  Prometheus; they are checked only against the exported metric names
- Stopping a real container within its grace period
