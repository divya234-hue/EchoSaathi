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
| PostgreSQL only | `platform/test_postgres.py` | A timed-out query cancelled on the server, the pool recovering from terminated connections, a save blocked by a lock timing out and then saving once. Skipped without `TEST_DATABASE_URL` |
| Lists kept in two places | `platform/test_consistency.py` | Save stages and worker names used in the code match their allowlists both ways; the alert rules name only exported metrics and label values, watch every saving metric, have a severity and summary each and a firing case in the promtool tests, keep the critical backlog below the 720-minute limit and hold no credentials; the dashboard asks only for dimension values the server records |
| Saving health in the metrics API | `platform/test_metrics_persistence.py` | Failed saves by stage (save, retention, shutdown); restarts by worker (sampler, saver); the last save as a UTC time, unchanged by a failed save; nothing saved means `null`; no database; the same process-wide counts for every window while windowed figures differ; the whole unsaved backlog in `persistence.unsaved_minutes`, the same in every window (a 10-hour outage shows about 600 while the 1-hour window's count is at most 60), 0 after a save and without a database; 503 when the database cannot be read; no database or lock needed to read it; administrators only; earlier fields and the series answer unchanged. In `test_metrics_api.py` and `test_metrics_history.py`: comma lists of dimension values added up, from the database and from memory; repeated, empty or unknown values refused; with a 7-day retention, a 14-day window's `precision` says only 7 days are kept |
| Engineering metrics page | `web/src/test/metrics.test.tsx` | Each overview figure from the server's counts; "Not available" instead of 0 when a series or field is missing; empty windows; percentiles left out below 20 values; provider and connection outcomes; dropped and unsaved warnings; each window asked again and never shown under another's name; 503 with retry; a failed refresh keeps the last figures and says how old they are; refresh every minute; chart text alternatives and number tables; dates once a chart crosses midnight; only declared series requested; the menu link for administrators only; other roles see a refusal and make no request; a 403 from the server wins over the role the page believes and stops refreshing; the unsaved backlog taken from `persistence` (600 shown in every window while the 1-hour count is 60), with older servers' windowed count labelled as such; four requests per load and per refresh; Refresh and "Try again" inert while a request runs; the minute timer skips while one runs; changing the window clears the old window's error; a warning whose count changes keeps its element and words; coming back to the tab refreshes at once only when the figures are over a minute old |
| Transcript translation (phase 4) | `test_translation.py`, `platform/test_translation.py` | Hindi→English and English→Hindi through a fake provider; the original transcript never replaced; same language, unknown or unreviewed languages, empty and over-long lines skipped without a request; output checks (wrong script, the source sent back, a number changed, dropped or invented, runaway length, malformed or fenced JSON); provider failure, timeout and an unavailable provider reported, never ending the call; its circuit breaker separate from the one for suggestions and summaries, both ways; process-wide and per-page limits answered with `busy`; a slot freed only when its thread ends, also after a timeout or cancellation; its own threads, never the shared provider threads; the event loop stays free; measurements without languages, and a failing measurement not breaking a translation; off by default, unreviewed languages refused at startup; `set_translation` checked by the server (unavailable, unsupported targets); older pages see only optional additions and no translations; line ids never repeat across new calls; a per-page cache emptied with the conversation; a reply spoken while a translation waits; with history off nothing kept, with history on both texts and their languages; a translation still pending at the end neither sent nor saved; migration 0003 up and down keeping existing lines. **All with stand-ins: no real provider, no quality evaluation** |
| Translation evaluation (phase 6) | `test_translation_eval.py` | Review records: two agreeing acceptances make the set reviewed; one reviewer is partial; the required number configurable; agreed revisions replace drafts and may correct the name list; rejected sentences left out, all rejected not reviewed; accept against revise or reject, and different revisions, are conflicts; the manifest's status must match the records both ways; the same reviewer twice, blank decision, missing, out-of-range or boolean ratings, missing or future dates, stale hashes, copied text that differs, unknown fields and items, a revision without text, equal to the draft or losing a name or number, a rejection without reason and a reference given with accept all refused, every problem reported at once; unknown, unqualified and program-named reviewers, bad pseudonyms, missing attestation or qualification, wrong languages, repeated ids and reviewers listed in the manifest refused; `import` refusing a bad file without changing anything and adding a good one; `template` only for listed reviewers, its blank sheet refused on import; ratings refused for unknown items or reviewers, unqualified reviewers, duplicates, another system or a different output. chrF and BLEU against hand-worked values; the tokenizer; each check: a number changed, a day or a month changed, missing meaning, invented information, a name corrupted, empty output, the source sent back in the same language, the wrong script; Devanagari digits, case and nukta not counted as errors; mixed Hindi-English sentences passing; the shipped set loads, is balanced, never claims a review without named reviewers, and every reference passes its own checks; other or identical language pairs, mismatched rows, repeated ids, missing fields, unknown categories and malformed names refused; through a fake provider: malformed answers, an answer the server would hide still scored, failure, timeout, no provider, and its circuit breaker separate from the server's; `--system provider` refused without `--allow-live` and without a key, the key file not read when refused; identical runs giving the same results hash; JSON and CSV written; unavailable metrics listed; gates not applicable while references are unreviewed (also when marked reviewed with no reviewers) and pass or fail once reviewed; ratings loaded and checked; benchmark: overload refused at once, slow requests timed out, breaker opening and recovering. **No request leaves the machine** |
| Translation in the live call (phase 5) | `web/src/test/translation.test.tsx` | Controls only when the server offers translation; off until turned on; only English and Hindi offered; the server's answer decides the switch; the same language not asked twice; the interface language as first choice; turning off; original and translation labelled, in order, the original never replaced; every state in plain words with no provider reason shown; nothing extra for a line already in that language; results for another language, line, call or connection dropped; after a reconnect asked again once, waiting lines marked, old ids not colliding; a refusal shown as a notice without an error state and not asked again; older servers unchanged; suggestions and replies working while a translation waits; nothing said written to the console; keyboard only; a saved conversation's kept translation |
| Speech cache index (phase 7) | `test_tts_cache.py` | One folder scan serves every later store, and work per store does not grow with the cache; the 200 MB limit, oldest clips first, a clip stored twice counted once, a clip larger than the limit not kept, a clip appearing whole or not at all; the index rebuilt after a restart; concurrent stores sharing one scan and keeping the limit, an eviction never deleting a new copy; the ten-minute rescan noticing added and removed clips, never losing a clip stored or evicted during it, one at a time; clips vanishing during a scan; failed deletions, scans, rescans and writes |
| Runtime measurements and audio counters (phase 7) | `test_runtime.py`, `test_audio_frames.py` | Pool running and waiting counts, also after cancellation, an exception or shutdown; event-loop lag percentiles over the window and a blocked loop detected; memory read for this process; the sampler starting and stopping with the app; metric names kept and labels only from fixed sets; history-save and cleanup counts; audio frames counted by stage |
| Windows timer request (phase 7) | `test_timer_resolution.py` | One request and one release on Windows, none elsewhere; a missing `winmm`, a refused request or a failing call logged and never raised; startup asking once and shutdown giving it back once at the very end, also after a failed startup or a failed shutdown; the real app started and stopped on a test server. The real Windows call is checked on Windows only |
| Load test (phase 7) | `test_loadtest.py` | Scenarios validated; credentials and provider settings removed from the server's environment; report fields checked and summarised; runtime figures read from `/metrics` text; stand-ins; transcript markers matched by number, however late; per-bucket time series |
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
| PostgreSQL 17.12 (`postgres:17-alpine` in Docker), 21 December 2026, after the phase 3 audit fixes | Migrations: 0001 up, 0002 up, down to 0001, down to base, up to head, down to 0001, up to head, each with the expected tables; the migrated schema matches the models (no differences). Platform suite: 242 tests passed, two runs in a row, each in its own database, none left behind. `test_postgres.py`: a query that times out is cancelled on the server and the pool still works; the pool replaces connections the server terminated; a metrics save blocked by a table lock times out, keeps its minutes, then saves them once. Comma-list aggregation ran as part of the suite |
| Container stop, 21 December 2026, image from this repository, PostgreSQL 17 | Three `docker compose stop` runs with the `compose.yaml` stop settings: 1.09, 1.09 and 0.96 s, exit code 0, all 50 pending API requests saved each time (in the third, 25 saved while running and 25 by the final save); no failures logged. With the database paused: 13.17 s, exit code 0, `metrics.shutdown_save_failed` logged with 1 unsaved minute |
| Alert rules, 21 December 2026, Prometheus 3.17.0 | `promtool check rules`, `check config` and `test rules` passed (every alert fires when expected, none on a healthy server). In a throwaway Prometheus against the real image: target up with the token file, 10 rules loaded; with the database paused, `EchoSaathiMetricsSaveFailing` fired after about 5 minutes and `EchoSaathiMetricsSaveStale` after about 11; after it came back the backlog drained in 30 seconds with no minute dropped or saved twice |
| Statement coverage | 90% (63% before the upgrade, including the command-line tools that are now left out) |
| Web app | 47 tests passed; lint, types and build clean |
| Web app after engineering phase 3, 21 December 2026 | 70 tests passed, three runs in a row; lint, types and production build clean |
| After adding saving health to the metrics API, 21 December 2026, Windows 11, SQLite | Backend: 451 tests, 450 passed, 1 skipped; 92% of statements covered; the new tests passed three runs in a row. Web app: 73 tests passed, three runs in a row; lint, types and build clean. **Not run against PostgreSQL**: no server or running Docker engine was available |
| Phase 7 (speech cache index, runtime measurements, Windows timer request), 22 December 2026, Windows 11, SQLite | Backend: 755 tests, 750 passed, 0 failed, 5 skipped (the live API test, three PostgreSQL-only tests, and one check that runs only on platforms other than Windows); 93% of statements covered, excluding manual tools and the load test. `ruff check`, `ruff format --check` and `mypy` clean. Web app (unchanged since the last commit): 98 tests passed (`bun run test`); lint and build not run again. **Not run against PostgreSQL** for this phase; load results in [Phase 7 load tests](#phase-7-load-tests) |
| Phase 6 continued (dataset 0.2.0 and review workflow), 21 December 2026, Windows 11, SQLite | Backend: 646 tests, 642 passed, 0 failed, 4 skipped (the same four); 93% covered; `translation_review.py` 94%, `translation_eval.py` 96%. `ruff` and `mypy` clean, also on the four harness files. Mutation checks: with the duplicate-review check, the program-name check or the manifest-status comparison removed, its test failed. Web app (unchanged): 98 tests passed; lint and build clean. Controls on 210 sentences as in "Translation evaluation". **Still no provider run and no human review** |
| Phase 6 (translation evaluation), 21 December 2026, Windows 11, SQLite | Backend: 611 tests, 607 passed, 0 failed, 4 skipped (the same four); 93% of statements covered; `mt_metrics.py` 96%, `translation_eval.py` 96%, `translation_bench.py` 86%. `ruff` and `mypy` clean, also on the three harness files. Web app (unchanged): 98 tests passed; lint and build clean. Evaluation: controls and a synthetic benchmark only, see "Translation evaluation". **No provider run and no human review** |
| Phase 5 (translation in the live call), 21 December 2026, Windows 11 | Web app: 98 tests passed (16 new); lint, types and build clean. A mutation check: with the language check on results removed, the matching test failed. Backend (no backend change in this phase): 555 tests, 551 passed, 0 failed, 4 skipped, 93% covered, SQLite. Browser: see `docs/FRONTEND.md`, "Phase 5 browser check" |
| Phase 4 (transcript translation backend), 21 December 2026, Windows 11, SQLite | Backend: 555 tests, 551 passed, 0 failed, 4 skipped (the live API test and three PostgreSQL-only tests); 93% of statements covered; new modules 95–100%. `ruff` and `mypy` clean. Web app: 82 tests passed; lint and build clean. All translation tests use stand-in providers |
| Phase 4, 21 December 2026, PostgreSQL 17.12 (`postgres:17-alpine` in Docker, throwaway credentials) | Migrations: 0002 up, 0003 up, down to 0002, down to base, up to head, with the two translation columns present only at 0003; the migrated schema matches the models (no differences, types compared). Platform suite: 263 tests passed, none skipped, in its own database, none left behind |
| After the phase 3 audit fixes, 21 December 2026, Windows 11, SQLite | Backend: 494 tests, 490 passed, 4 skipped (the live API test and three PostgreSQL-only tests); 92% of statements covered; two full runs in a row, the shutdown tests three. Web app: 82 tests passed, three runs in a row; lint, types and build clean. **Not run against PostgreSQL**: no server, no PostgreSQL binaries and no running Docker engine were available, so migrations 0001 and 0002 up and down, timeout cancellation and pool recovery, aggregation and the private test database were not exercised there. A real container stop was not tested either |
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

## Translation evaluation

Offline, from `backend/`. Reports go to `harness/reports/` (not committed).

```bash
uv run python -m harness.translation_eval --system references   # control: must score 100
uv run python -m harness.translation_eval --system echo         # control: every line must be flagged
uv run python -m harness.translation_eval --system file:outputs.jsonl   # {"id", "output"} per line
uv run python -m harness.translation_bench                      # synthetic load, no provider
```

`--system provider --allow-live` sends all 210 sentences to the model provider and
spends credits. It refuses to start without `--allow-live`, and it has **not** been
run.

**Dataset** `harness/data/translation/`, version 0.2.0: 105 sentences Hindi→English
and 105 English→Hindi, 15 in each of everyday speech, questions and answers,
accessibility, names, numbers/dates/times, ambiguous sentences and Hindi-English
mixing. Written for this project; no real conversation or personal data. **The
references were drafted with an AI assistant and have not been reviewed by native
speakers**, and `manifest.json` says so. Other gaps: 15 per category is too few to
compare categories, one reference per sentence, written text rather than recognised
speech.

**Native-speaker review** (`harness/translation_review.py`, instructions for
reviewers in `harness/data/translation/REVIEWING.md`):

```bash
uv run python -m harness.translation_review check        # status, and every problem found
uv run python -m harness.translation_review template --reviewer hi-native-01 --pair en-hi --out sheet.jsonl
uv run python -m harness.translation_review import sheet.jsonl
```

- Reviewers are listed by a maintainer, by hand, in `reviewers.json`, under a
  pseudonym, with their native and fluent languages, how they know them, and
  `attested: true` once they have agreed to review without machine translation. No
  tool adds a reviewer. Ids that name a program (`ai`, `gpt`, `model`, `auto`,
  `bot` …) are refused. The list is empty.
- Each record gives one reviewer's decision on one sentence: `accept`, `revise`
  (with the new reference) or `reject` (with a reason). Accepting or revising also
  needs a meaning and a fluency rating from 1 to 5. A record carries the hash of the
  draft the reviewer saw, so a sentence changed later makes the review stale.
- `import` checks the new file together with every earlier one, refuses the
  **whole file** on any problem, and otherwise copies it to `reviews/` and updates
  the status in the manifest. Problems include an unknown or unqualified reviewer,
  the same reviewer twice on one sentence, a blank decision or rating, a future
  date, a stale hash, a revision equal to the draft, or a revision that loses a
  number or listed name.
- The status is **computed** from the records: a sentence needs two reviewers
  (`required_reviewers_per_item`) who agree (both accept, both revise to the same
  text, or both reject). A disagreement is a conflict, for the reviewers to settle.
  `load_dataset` refuses a manifest whose status differs from what the records
  support, so editing the manifest alone cannot mark the set reviewed.
- Human ratings of a system's outputs (`--ratings`, a CSV of id, reviewer,
  adequacy, fluency, and optionally system and output hash) follow the same reviewer
  rules. A rating for a different system, or for a different output than the run
  produced, is refused.

`check` on the shipped set: `unreviewed`, 0 reviewers, 210 of 210 sentences
unreviewed, no problems.

**What is measured.** chrF2 (character n-gram F-score, the main score) and BLEU,
both computed here without new dependencies. BLEU uses this project's tokenizer, so
it cannot be compared with sacreBLEU figures. Automatic checks flag an empty output,
the source sent back, the wrong script, a number dropped or invented, a listed name
or month missing, and an output far shorter or longer than the reference. COMET is
not available (no model or `torch` installed) and the report says so. Adequacy and
fluency come only from a CSV of ratings that people wrote (`--ratings`); there is
none. None of these scores shows human-level quality: chrF rewards shared characters,
not meaning, and the checks catch obvious failures only.

**Quality gates** in `eval_config.json`, each with its reason: no number errors, at
most 5% of names lost, no empty or copied outputs, at most 5% failed requests. No
minimum chrF is set until a reviewed baseline exists. Gates report
`not_applicable` for the controls and for any run while the references are
unreviewed.

**Results, 21 December 2026, dataset 0.2.0** (controls only, so they show the harness
works, not how well anything translates; reports in `harness/reports/`):

| System | Pair | Corpus chrF | Corpus BLEU | Lines flagged |
|---|---|---|---|---|
| `references` | hi-en, en-hi | 100 | 100 | 0 of 105 each |
| `echo` | en-hi | 0.93 | 0 | 105 of 105 |
| `echo` | hi-en | 4.78 | 0 | 105 of 105 |

**Synthetic benchmark** (`translation_bench.py`; a stand-in translator with seeded
delays drives the real `TranslationService`; Windows 11, one machine):

| Scenario | Offered | Result |
|---|---|---|
| Steady: 200 requests at 10 a second, 50–250 ms, 5% failures, 2% slower than the timeout | within capacity | 94% ok, 5% failed, 1% timed out, 0% busy; ok p50 142 ms, p95 242 ms; timeouts answered at about 1,015 ms (0.5 s timeout + 0.5 s grace); at most 3 of 4 slots seen busy |
| Overload: 200 requests at 60 a second, 200–400 ms | about 4.5× capacity | 34% ok, 66% refused as `busy` in 0.1 ms (p95 0.2 ms), none queued; 12.6 ok a second against a ceiling of 4 ÷ 0.3 s ≈ 13.3 |
| Circuit breaker: a provider failing every request | — | 5 requests sent, then `breaker_open` without a request; after the cooldown, the next requests succeed |

These are the server's own limits. Real provider latency, rate limits and failure
rates have not been measured.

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

## Phase 7 load tests

Run on 22 December 2026 on the same Windows 11 machine. They are longer than
the table above: 25 browser-microphone calls for 10 minutes (3 minutes for the timer
runs), with history and the language-model stand-in on. Every provider was a local
stand-in. Each run's JSON report, the validity logs and the analyses are in
[reports/phase-7/](reports/phase-7/README.md); the per-second data and the
diagnostic scripts are not in the repository.

Before and during each batch, a check required mains power, no sleep or
power-source events and no thermal throttling. A run that lost a condition was
stopped and its results were not used.

| Outcome | Runs | What they show |
|---|---|---|
| **Failed** (audio did not keep pace) | Before the cache fix: `win-25-r1`, `-r2`, `-r3`, `win-timer1ms`, `A`, `B`, `C`, and `linux-25` on WSL2 | 61.7–70.4% of real time on Windows and 34.5% on WSL2; 28.9–64.8% of frames dropped; 3,186–3,958 of 5,000 transcript markers lost. Turning WebSocket compression off (`B`) did not fix it |
| **Successful** (diagnosis) | `D`, with cache pruning disabled by a diagnostic hook | 100% of real time, no drops, no markers lost: the cache scan on every store was the cause |
| **Successful** (cache fix) | `E` (first version), `G1` and `G2` (final code) | 99.8–100% of real time, no drops, no markers lost. In `G1` and `G2` the cache peaked at 151.8 MB, with no eviction and no rescan |
| **Failed** (partly) | `F1`, a repeat of `E` | 98.7% of real time, 0.62% of frames dropped, 1,222 of 5,000 markers lost. Traced to audio forwarding on Windows, not the cache |
| **Invalid** | `F2` | Stopped when mains power was lost. Not used |
| **Failed** (forwarding on Windows) | `P1`, `R1`, normal timer, 3 minutes | 98.5% and 97.6% of real time; transcripts 2,195 and 2,111 ms late (median); wake-ups about 8.5 ms late on average |
| **Successful** (1 ms timer via the load-test switch) | `P2`, `R2`, 3 minutes | 100% of real time, no markers lost, transcripts 27–29 ms (median); wake-ups 0.6 ms late (median) |
| **Inconclusive** | `V1` (the server's own 1 ms request), `V2` (control with the load-test switch) | 100% and 99.7% of real time and no markers lost, but transcripts 156 and 204 ms late (median) and a growing backlog: Windows honoured the 1 ms request for only about 30 seconds of each run. Why has not been established |

`win-profile` ran with the stack sampler on, to find where time went; its figures
are not a timing result.

A separate check started the real `make_app()` and `web.run_app()` on Windows and
stopped them as Ctrl+C does: one `timeBeginPeriod(1)` and one `timeEndPeriod(1)`
call, with median sleep lateness of about 11 ms before, 0.54 ms while the server ran, and
11 ms again after (`pump2v/lifecycle-check.json`).

**Not verified:**

- Linux at 25 calls since these changes. The only Linux run, on WSL2, predates
  the cache fix, and the production container runs Linux.
- The speech cache's 200 MB eviction and ten-minute rescan under load; they have
  unit tests only.
- Whether the server's 1 ms request holds for a whole run.
- Load with real providers, real networks, other machines or more than 25 calls.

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
- Transcript translation against the real model provider, its latency there, and
  the quality of any Hindi↔English output; the provider's data-handling terms
- Translation quality: the evaluation's references are unreviewed (no reviewer is
  listed) and the provider has not been evaluated (see "Translation evaluation")
- A phone line shared by several users, beyond simulated calls
- The alert rules in a real Prometheus and Alertmanager deployment; they were
  checked with `promtool` and in a throwaway Prometheus only
- Stopping a container while calls are in progress
- Performance on Linux since the phase 7 changes, and any load test with real
  providers (see [Phase 7 load tests](#phase-7-load-tests))
