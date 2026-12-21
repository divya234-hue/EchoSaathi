# AI engineering upgrade: audit and plan

Plan for two features: an **AI engineering dashboard** and **real-time translation**.
It was written on 21 December 2026 from commit `c25ea93`. Nothing in the
application was changed to write it.

Status: **approved on 21 December 2026, with the decisions in
[section 12](#12-decisions-and-progress). Phase 1 is done; phase 2 waits for review.**

## Contents

1. [Current architecture](#1-current-architecture)
2. [Files to change](#2-files-to-change)
3. [New files](#3-new-files)
4. [Metrics: definitions and schema](#4-metrics-definitions-and-schema)
5. [Translation pipeline](#5-translation-pipeline)
6. [HTTP API](#6-http-api)
7. [WebSocket messages](#7-websocket-messages)
8. [Security and privacy](#8-security-and-privacy)
9. [Test plan](#9-test-plan)
10. [Phases](#10-phases)
11. [Risks, breaking changes and open questions](#11-risks-breaking-changes-and-open-questions)
12. [Decisions and progress](#12-decisions-and-progress)

---

## 1. Current architecture

### Backend

One aiohttp process (`backend/server.py` → `app/main.py:make_app`). Live call state
is held in memory, so the app cannot run as several processes (D-017).

| Part | Where | What matters for this plan |
|---|---|---|
| Startup | `app/main.py`, `app/context.py` | `Context` holds settings, the page registry and the database services. Provider calls run in a 64-thread pool |
| WebSocket | `app/websocket/handler.py` | Admission (ticket or bearer, origin check), rate limits per connection, dispatch, `hello`, a session limit |
| One call | `app/websocket/call.py` (`Call`) | Transcript → `transcript` message → suggestions in the background. Replies are spoken one at a time, in order, under `speaking`. End → quick summary → model summary → save |
| Protocol | `app/websocket/protocol.py`, `web/src/types.ts` | Pydantic models for client messages. Unknown types are ignored, which allows additive changes |
| Speech to text | `stt.py` | Prisma v3.0 streaming, `language_code: indic-auto`, provider-reported `latency` and `audio_duration_ms` per final transcript. Reconnects up to 5 times |
| Text to speech | `tts.py` | Timbre v3.0 over SSE, disk cache, `reply_language()` = caller's language or `hi-IN`. The cloned voice is Hindi only |
| Language model | `llm.py` → `app/integrations/chat.py` | OpenAI-compatible client, OpenCode Go `deepseek-v4.1-flash`. Deadline, one retry, **one shared circuit breaker**, metrics. Blocking, run with `asyncio.to_thread` |
| Telephony | `exotel.py` | The carrier feeds the owner's page through `Call.on_transcript` and speaks through `Carrier.speak` |
| Accounts | `app/services/auth.py`, `app/api/security.py` | Roles `user` < `operator` < `admin`. `require_user(request, Role.ADMIN)` guards admin routes |
| History | `app/services/history.py` | Only when the user has `save_history`. Every query is limited to one user |
| Metrics | `app/core/metrics.py`, `/metrics` | Prometheus, in-process, with fixed label sets. `/metrics` needs `METRICS_TOKEN` |
| Logs | `app/core/logging.py` | Event name plus fields, secret field names and patterns redacted. Rule: never log conversation text |
| Configuration | `app/core/config.py` | `Settings` at startup; `LLMConfig`, `ExotelConfig` read when used. `tests/test_docs.py` checks that every variable is in `docs/DEPLOYMENT.md` |

**Measured today:** STT latency as reported by Prisma, TTS time to first audio
(uncached only), LLM duration (successes only), request counts per outcome for STT
connections, TTS and LLM, open sockets, active phone calls, open circuits.

**Not measured today:** LLM latency by purpose, failed-request duration, time a
reply waits behind another, time from transcript to suggestions, abnormal socket
closes, active speech sessions, anything about translation. No measurement history
is kept: Prometheus counters start again at zero on every restart, and nothing
stores them.

### Languages today

| Layer | Languages | Evidence |
|---|---|---|
| Recognition (Prisma v3.0) | "9 Indic + English", automatic detection | `docs/API-NOTES.md`. **Which nine is not recorded in the repository** |
| Speech (Timbre v3.0) | "all 10 languages" per voice | `docs/API-NOTES.md`, same gap |
| Fixed phrases (`chips.py`) | en, hi, bn, mr, gu, pa, or, ta, te, kn, ml | 11 entries, one more than the 10 above, so one of them is not a Prisma language |
| Language model prompt (`llm.py`) | The same 11 | No quality check per language |
| Interface | en, hi, bn, mr | `web/src/i18n` |
| Translation | Before phase 4: **none**; Gnani's notes say Prisma does not translate. Since phase 4: en↔hi on the server, off by default, **quality not reviewed** | `docs/API-NOTES.md`; `app/core/languages.py` |

Detection is not reliable between close languages: a Bengali line was detected as
`mr-IN` in one of two runs (`docs/LLM-NOTES.md`).

### Frontend

React 19 + TypeScript, hash routes `#/`, `#/dashboard[/id]`, `#/settings`
(`web/src/router.ts`, `Root.tsx`). The call stays mounted under other pages.
`call/useCall.ts` holds call state, `Transcript.tsx` draws lines, `TopBar.tsx` holds
navigation. The design system and its rules are in [FRONTEND.md](FRONTEND.md).
`api.ts` already knows the user's `role`. **There is no chart library**, and the
only runtime dependencies are React and React DOM.

### Tests

Backend: 347 tests (1 live test skipped) with fake providers
(`tests/platform/base.py`: `FakeMic`, patched `tts` and `llm`), SQLite or
PostgreSQL. Load test: `backend/loadtest/run.py`, up to 50 simulated calls.
Frontend: 47 Vitest tests with a fake socket. All must keep passing.

---

## 2. Files to change

| File | Change | Phase |
|---|---|---|
| `backend/app/core/metrics.py` | New Prometheus series (section 4). Existing names and labels stay | 1 |
| `backend/app/integrations/chat.py` | `purpose` for each request; time failures as well; separate breaker per purpose | 1 |
| `backend/llm.py` | Pass `purpose`; give translation its own `ChatClient` and breaker | 1, 4 |
| `backend/app/websocket/call.py` | Timing points, line ids, translation hooks, reply waiting time | 1, 4 |
| `backend/app/websocket/handler.py` | Abnormal-close counter, `hello.translation`, dispatch of new messages | 1, 4 |
| `backend/app/websocket/protocol.py` | `set_translation`, `translate_reply` | 4 |
| `backend/app/websocket/registry.py` | Gauge of active calls (with speech running) | 1 |
| `backend/stt.py` | Count reconnections and active sessions. Hand-formatted file: keep its style | 1 |
| `backend/exotel.py` | Outcome of hang-up requests. Hand-formatted file | 1 |
| `backend/app/core/config.py` | `TRANSLATION_ENABLED`, `TRANSLATION_TIMEOUT`, `TRANSLATION_TARGETS`, `METRICS_RETENTION_DAYS` | 2, 4 |
| `backend/app/context.py`, `app/main.py` | Telemetry store, translator, new routes, rollup and pruning tasks | 1, 2, 4 |
| `backend/app/api/system.py` | `/api/config` says whether translation is available | 4 |
| `backend/app/api/schemas.py` | Response models for the metrics API | 2 |
| `backend/app/db/models.py` | `MetricMinute` table (phase 2). Optional translation columns on `Message` (phase 6) | 2, 6 |
| `backend/tests/platform/base.py` | Fake translator; telemetry reset between tests | 1, 4 |
| `web/src/types.ts` | New message types, `id` on `transcript`, `translation` on `Line` | 4 |
| `web/src/call/useCall.ts`, `call/Transcript.tsx`, `App.tsx` | Show translations; preview a translated reply before it is spoken | 5 |
| `web/src/router.ts`, `Root.tsx`, `components/TopBar.tsx` | `#/engineering`, shown to administrators only | 3 |
| `web/src/api.ts` | Metrics requests | 3 |
| `web/src/pages/Settings.tsx` | Translation on/off and target language | 5 |
| `web/src/i18n/*.ts` | New strings in four languages | 3, 5 |
| `web/src/styles/pages.css`, `call.css` | Dashboard and translated-line styles | 3, 5 |
| Docs | `API.md`, `WEBSOCKET.md`, `ARCHITECTURE.md`, `SECURITY.md`, `DEPLOYMENT.md`, `TESTING.md`, `FRONTEND.md`, `DECISIONS.md` (D-019, D-020), `README.md`, `LLM-NOTES.md` | Each phase |

## 3. New files

| File | Purpose |
|---|---|
| `backend/app/core/telemetry.py` | In-process store: per-minute counts and latency buckets, thread-safe, bounded label values |
| `backend/app/services/telemetry.py` | Writes minute rollups to the database, reads windows, deletes old rows |
| `backend/app/api/engineering.py` | `GET /api/admin/metrics/...` |
| `backend/migrations/versions/0002_metric_minutes.py` | Rollup table |
| `backend/app/integrations/translation.py` | `Translator` protocol, model-based translator, checks on its output |
| `backend/app/websocket/translation.py` | Per-call queue: cache, concurrency limit, cancellation, messages |
| `backend/harness/mt_metrics.py`, `harness/translation_eval.py`, `harness/translation_bench.py` | Offline evaluation (chrF, BLEU, output checks) and a synthetic load benchmark, no new dependency. Built in phase 6 (named `mt_metrics.py`, not `chrf.py`) |
| `backend/harness/data/translation/<src>-<tgt>.jsonl` | Reference translations. **Must be written or checked by native speakers** |
| `backend/tests/test_telemetry.py`, `test_translation.py`, `test_chrf.py` (built in phase 6 as `test_translation_eval.py`); `tests/platform/test_engineering_api.py`, `test_translation_ws.py` | Tests |
| `web/src/pages/Engineering.tsx`, `components/ui/Chart.tsx` | Dashboard page; small SVG line and bar charts, no library |
| `web/src/test/engineering.test.tsx`, `translation.test.tsx` | Tests |

---

## 4. Metrics: definitions and schema

### Rules

- Times use `time.monotonic()` inside the server. No clock from the browser or a
  provider is mixed with server time.
- Labels come from fixed lists in code. Any other value becomes `other`. Never a
  user, conversation, phone number, text, URL or error message.
- A latency is recorded only for requests that produced a result, unless the name
  says otherwise. Cached results are counted, not timed.
- A percentile is shown only when the window has at least 20 values. Otherwise the
  dashboard shows the count and "not enough data".

### Definitions

| # | Metric | Formula | Collection point |
|---|---|---|---|
| M1 | STT latency (provider-reported) | Prisma's `latency` field per final transcript, in ms. **Its exact meaning is not documented by Gnani**, so it is labelled "as reported" | `Call.on_transcript` (exists as `stt_latency_seconds`) |
| M2 | Speech segment length | `audio_duration_ms` per transcript. Context only, not a latency | `Call.on_transcript` |
| M3 | Translation latency | `t(result ready) − t(translation started)`, uncached, by outcome | `websocket/translation.py` |
| M4 | LLM latency | Duration of `ChatClient.ask`, retries included, by `purpose` ∈ {suggest, summary, translate} and outcome ∈ {ok, failed} | `chat.py` |
| M5 | TTS time to first audio | `t(first audio chunk ready) − t(synthesis started)`, uncached | `tts.py` (exists as `tts_first_audio_seconds`) |
| M6 | Reply waiting time | `t(synthesis started) − t(reply message received)`. Time spent behind an earlier reply | `Call.queue_reply` → `Call._reply` |
| M7 | Reply response latency (end to end, system only) | `t(first audio sent to page, phone or speaker) − t(reply received)` = M6 + M5 + sending | `Call._reply`, `_speak_to_page`, `Carrier.speak` |
| M8 | Suggestion latency | `t(suggest sent) − t(transcript sent)` | `Call._suggest` |
| M9 | Translation display latency | `t(translation sent) − t(transcript sent)` = queue time + M3 | `websocket/translation.py` |
| M10 | Provider outcome rate | `failed / (ok + failed + timeout)` per provider and window. `skipped` (circuit open) and `cached` are shown separately | All providers |
| M11 | WebSocket failures | Refused before opening (401, 403, 429 on `/ws`), closed by the server per reason, closed abnormally (code 1006 or none) | Middleware, `handler.py` |
| M12 | Speech connection health | Connection attempts by outcome, reconnections, give-ups | `stt.py` |
| M13 | Request counts | HTTP by route template and status class; WebSocket messages by type; transcripts; replies | Middleware, `handler.py`, `call.py` |
| M14 | Concurrent sessions | Gauges: open pages, calls with speech running, phone calls. Per minute: last value and maximum | `registry.py`, `stt.py` |
| M15 | Translation quality | **Offline only**: chrF and BLEU against reference translations, plus the M16 checks (section 5.7). Harness built in phase 6; **no result yet**: references unreviewed, provider not run | `harness/translation_eval.py` |
| M16 | Translation output checks | Share of outputs that are empty, in the wrong script, unchanged from the source, or of extreme length ratio. **These are warning signs, not accuracy** | `integrations/translation.py` |

Two things are deliberately **not** measured:

- **Caller stops speaking → text on screen.** The server does not know when speech
  ended; Prisma waits for 350 ms of silence (450 ms on phone audio) before it ends
  a segment. The dashboard shows M1 and states this.
- **Time the user takes to choose a reply.** It measures a person, not the system.

**No accuracy figure** for transcription or translation is shown without an
evaluation set with reference labels. The existing `harness/` measures word error
rate on synthetic Hindi and Bengali clips; that result may be shown only with its
own caveats (synthetic speech, eight clips).

### Storage

As built in phase 2, the schema and windows differ from this proposal; see
[Phase 2](#phase-2-metrics-storage-and-api-done-21-december-2026).

1. **In memory** (`app/core/telemetry.py`): one record per minute per series, kept
   for 24 hours. Each record holds count, sum, maximum and counts in fixed latency
   buckets. Bucket bounds grow by a factor of 1.25 from 10 ms to 60 s, so a
   percentile read from them is within 25% of the true value; the dashboard says
   so. Thread-safe, because provider calls finish in worker threads.
2. **Database**: once a minute, finished minutes are written to `metric_minutes`.
   Rows older than `METRICS_RETENTION_DAYS` (proposed default 14) are deleted daily.
   A restart loses at most the current minute.
3. **Prometheus** stays as it is, for operators who run their own monitoring.

```text
metric_minutes
  minute      timestamptz   start of the minute, UTC         ┐
  metric      varchar(32)   e.g. llm_latency                  │ primary key
  dim_a       varchar(24)   e.g. provider or purpose, or ""   │
  dim_b       varchar(24)   e.g. outcome, or ""               ┘
  count       integer
  sum_ms      bigint        null for counters
  max_ms      integer       null for counters
  buckets     json          latency bucket counts, null for counters
```

No user id, conversation id, language of a particular user, or text. Language is
not stored as a dimension at minute level (section 8).

---

## 5. Translation pipeline

### 5.1 What gets translated

1. **The other person's words → the user's reading language.** The original line
   always stays on screen; the translation appears below it, marked as machine
   translation.
2. **The user's typed reply → the other person's language**, only on request. The
   result is shown for checking and editing, and is spoken only when the user
   presses Speak. Nothing is ever spoken without that tap.

Suggested replies are already written in the caller's language. Showing their
meaning in the user's language is a possible later step (section 11).

### 5.2 Languages

- **Targets:** start with the four interface languages (en, hi, bn, mr), set by
  `TRANSLATION_TARGETS`.
- **Sources:** what Prisma detects. A pair is enabled only after it passes the
  offline evaluation (5.7). Until then it is available only as a marked
  "experimental" option, if at all.
- **Same language:** when source and target share a base code (`hi-IN` and `hi`),
  nothing is sent.
- **Unknown or doubtful source:** the model is told the detected language as a
  hint, and instructed to translate from whatever language the text is actually in.
  This covers the Bengali/Marathi confusion.

### 5.3 Provider

| Option | Assessment |
|---|---|
| **Existing language model (recommended to start)** | No new supplier and no new key. The same provider already receives every caller line for suggestions. Unknown quality per language until measured. Each line costs one more request |
| Gnani | The repository records no Gnani translation service. Usable only if Gnani confirms one exists |
| A dedicated translation service (cloud or self-hosted) | Possibly better for Indian languages. Adds a supplier, a key and a data flow. Needs your approval |

The design hides the provider behind a `Translator` protocol, so it can be changed
later without touching the call.

### 5.4 Flow for a caller line

```text
Prisma ─ transcript ─► Call.on_transcript
                         ├─ send {transcript, id, text, lang}       (unchanged timing)
                         ├─ suggestions, as today
                         └─ LineTranslator.submit(id, text, lang)    if translation is on
                              ├─ same language → nothing
                              ├─ in this call's cache → send at once
                              ├─ queue full → send {translation, id, status: "skipped"}
                              └─ worker (2 per call, 16 per process)
                                   └─ model, own breaker, TRANSLATION_TIMEOUT
                                        ├─ passes checks → send {translation, id, status: "ok"}
                                        └─ failure       → send {translation, id, status: "failed"}
```

- **The transcript is never delayed** by translation.
- **Line ids** are a counter per `Call` that never resets, so a late result from an
  earlier call cannot attach to a new line. Pending work is cancelled by `new_call`,
  `end_call` and `close`.
- **No duplicates:** a cache per call, keyed by normalised text, source base and
  target base (256 entries). There is no cache shared between users. A page that
  reconnects starts a new server conversation and does not ask again for old lines.
- **Order:** every result names its line, so results may arrive in any order.
- **Failure:** the original stays and the page shows "Translation unavailable". The
  model is not asked again automatically; the user can tap "Translate" on that line.
- **Output checks** before sending: not empty, at most 3× the source length, in the
  target's script, and not identical to the source. A failed check counts as
  `failed` with a fixed reason.
- **Phone calls** go through `Call.on_transcript`, so they work the same way.

### 5.5 Flow for a reply

`translate_reply {id, text}` → model → `reply_translation {id, text, target_lang}`.
The page puts the result in the reply box with "Will be spoken in Hindi", for
editing. The user presses Speak, which sends the existing `reply` message. The
speaking path does not change.

### 5.6 Timeouts and capacity

`asyncio.wait_for` around `asyncio.to_thread` stops waiting, **not the thread**.
The thread runs until the HTTP timeout. Translation therefore gets its own limits
(proposed: 5 s, at most 16 at once in the process), so it cannot use up the 64
shared provider threads that speech synthesis also needs. The load test is extended
to show the effect (section 9).

### 5.7 Evaluating quality

- Reference set: per language pair, at least 100 sentences of the kind this app
  meets (appointments, deliveries, offices), with a translation written or checked
  by a native speaker.
- `harness/translation_eval.py` translates each sentence with the configured
  provider and reports chrF, plus the output checks of M16. It is run by hand
  because it uses credits, and its results are stored as a report file.
- The dashboard shows the latest report, with the date, set size and pairs covered.
  It says "no evaluation" for any pair without one.
- Phase 6 status: the harness exists; the set has 105 sentences per direction,
  drafted with an AI assistant and **not** checked by native speakers. A review
  workflow exists for them (`harness/translation_review.py`). The dashboard part is
  not built.

### 5.8 History

Changed in phase 4, at the owner's request: when history is on, the original and
its translation are both kept. Migration `0003` adds nullable `messages.translation`
and `messages.translation_lang`, filled only for a translated line of a user who
keeps history, and deleted with the conversation like everything else. With history
off, neither is stored.

---

## 6. HTTP API

All new routes are administrator-only (`require_user(request, Role.ADMIN)`), return
aggregates only, and answer `404 accounts_disabled` when sign-in is off.

| Method and path | Query | Answer |
|---|---|---|
| `GET /api/admin/metrics/summary` | `window` ∈ {15m, 1h, 24h, 7d} | For each latency: count, p50, p95, max. For each provider: ok, failed, timeout, skipped, cached and failure rate. Current and peak sessions. Socket failures by reason |
| `GET /api/admin/metrics/series` | `metric` (fixed list), `window`, `step` ∈ {1m, 5m, 1h} | `[{t, count, p50, p95}]` or `[{t, value}]` |
| `GET /api/admin/metrics/evaluations` | — | Latest offline reports: date, provider, pair, set size, chrF |
| `GET /api/config` (existing) | — | Adds `"translation": {"available": bool, "targets": [...]}` |

Example:

```json
{
  "window": "1h",
  "generated_at": "2026-12-21T10:00:00Z",
  "latency_ms": {
    "stt_reported": {"count": 412, "p50": 180, "p95": 420, "max": 910},
    "translation":  {"count": 398, "p50": 1900, "p95": 3600, "max": 5000}
  },
  "providers": {
    "llm.translate": {"ok": 390, "failed": 6, "timeout": 2, "skipped": 0, "failure_rate": 0.02}
  },
  "sessions": {"pages_now": 3, "pages_peak": 7, "phone_calls_now": 0},
  "precision": "percentiles are within 25% of the true value"
}
```

## 7. WebSocket messages

All changes are additive. Old pages ignore the new server messages, and the server
already ignores client message types it does not know.

| Direction | Message | Fields |
|---|---|---|
| server | `hello` (existing) | Adds `translation: {available, enabled, target}` |
| server | `transcript` (existing) | Adds `id: int` |
| client | `set_translation` | `enabled: bool`, `target: "en"｜"hi"｜"bn"｜"mr"` (checked against `TRANSLATION_TARGETS`) |
| server | `translation_state` | `enabled`, `target`: the setting as accepted |
| server | `translation` | `line_id`, `status: "ok"｜"failed"｜"skipped"`, and when ok: `text`, `source_lang`, `target_lang`, `cached`. When not ok: `reason` ∈ {timeout, provider, check, busy, unavailable} |
| client | `translate_line` | `line_id`: try one line again |
| client | `translate_reply` | `id` (≤ 64 characters), `text` (≤ 500) |
| server | `reply_translation` | `id`, `status`, `text`, `source_lang`, `target_lang` |

The same per-connection limit as today (10 control messages a second) applies, and
`translate_reply` also counts against the translation queue.

---

## 8. Security and privacy

| Concern | Measure |
|---|---|
| Who sees metrics | Administrators only. Aggregates only; no route returns a transcript, user or conversation |
| No cross-user exposure | Translations travel only on the socket of the call they belong to. No cache shared between users. The existing history isolation is unchanged |
| Logs | New events log a fixed reason and a duration: never text, a translation, a prompt, a language pair with a user id, or a provider's response body. Tests check this, as the existing redaction tests do |
| Data sent to the model provider | Already: every caller line (suggestions) and the transcript (summary). New: typed replies, when the user asks for a translation. Translation is off by default and documented in `SECURITY.md` |
| Identifying people from metrics | With few users, "Bengali at 10:31" could point to one person. Language is therefore not a dimension in stored minutes. Language pairs appear only in offline evaluation reports |
| High-cardinality labels | Fixed value lists in code, `other` for anything else, and a test that fails if a label value is not on the list |
| Retention | `METRICS_RETENTION_DAYS`; daily deletion; in-memory data kept 24 hours |
| Provider failures | Each purpose has its own breaker, so failing translations cannot switch off suggestions. Errors reach the page as fixed codes |
| User control | Translation never sends anything to the other person on its own. A translated reply is spoken only after the user presses Speak |
| Wrong translations | Marked as machine translation, original always visible, detected language shown |

---

## 9. Test plan

**Must keep passing:** all 347 backend tests, all 47 frontend tests, lint, types,
build, documentation checks, and the PostgreSQL platform tests.

| Area | New tests |
|---|---|
| Telemetry | Minute rollover; percentile from buckets against known values; labels outside the list become `other`; thread safety (recording from many threads); 24-hour limit |
| Persistence | Minutes written once; rows deleted after retention; works on SQLite and PostgreSQL; migration matches the model |
| Metrics API | 401 signed out, 403 for `user` and `operator`, 200 for `admin`; no user id, email or text anywhere in any answer; window validation |
| Timing points | With fake providers and a fake clock: M6, M7, M8, M9 equal the injected delays; failures counted, cache hits not timed |
| Translator (fake provider) | Output checks; timeout; breaker opens after failures and does not affect suggestions; prompt asks to translate, not to answer |
| WebSocket translation | `transcript` arrives before `translation`; same language sends nothing; cache prevents a second request; results after `new_call` are dropped; queue overflow gives `skipped`; failure keeps the line; `set_translation` with an invalid target is refused; phone call path |
| Reply translation | Result is never spoken by itself; only a following `reply` is spoken |
| Logs | Translation failures and successes log no text (captured log records) |
| Evaluation | chrF against published examples; the report contains no credentials |
| Frontend | Admin sees the dashboard link and others do not; direct `#/engineering` as a user shows "not available"; loading, empty, "not enough data" and error states; charts have text alternatives; translated line below the original with `lang` attributes; failure message and retry; reply preview needs a second tap; settings saved; four languages |
| Load | `loadtest/run.py --translate`: 25 and 50 calls with a slow fake translator. Pass if audio pace stays ≥ 99% and speech replies are not delayed by translation |
| Browser | Dashboard and translated lines at 320–1366 px, axe-core, keyboard |

---

## 10. Phases

Each phase ends with every test suite passing and the docs updated. Translation
stays off by default until phase 6.

| Phase | Work | Changes schema? | Visible to users? |
|---|---|---|---|
| **1 Instrumentation** | `telemetry.py`; M4, M6–M8, M10–M14; separate breakers; new Prometheus series | No | No |
| **2 Metrics API and storage** | `metric_minutes` migration, rollup and retention tasks, admin endpoints | Yes, one new table | No |
| **3 Engineering dashboard** | `#/engineering` page: latency, providers, sessions, socket failures; SVG charts | No | Administrators |
| **4 Translation backend** | Provider protocol, model translator, per-call queue, messages, M3, M9, M16 | Yes, two nullable columns (changed from "No", see 5.8) | No (off by default) |
| **5 Translation interface** | Settings, translated lines, retry, reply preview | No | Yes, when enabled |
| **6 Evaluation** | chrF harness, reference sets, report on the dashboard; optional saved translations | Optional | Administrators |
| **7 Load and release check** | Load test with translation, browser checks, docs, D-019 and D-020 | No | — |

Instrumentation comes first so that translation latency and failures are measured
from the first day the feature exists.

---

## 11. Risks, breaking changes and open questions

### Architecture risks

1. **Thread pool.** Translation adds blocking requests to a pool that speech
   synthesis also uses. Section 5.6 caps it; the load test must confirm it.
2. **Cost.** Translating every line roughly doubles the number of model requests.
3. **Quality is unknown.** `deepseek-v4.1-flash` has not been tested as a
   translator for any pair. It may answer the line instead of translating it, or
   add details. Prompt rules, output checks, and evaluation before enabling a pair
   reduce this but do not remove it.
4. **Wrong source language.** Detection confuses close languages. The translation
   is then wrong, or right for the wrong reason. Showing the detected language helps
   the user notice.
5. **Gender and politeness** in Hindi and Marathi replies (already seen in
   suggestions). The reply preview leaves the user to correct it.
6. **One process.** Metrics in memory are lost on restart (at most one minute once
   stored), and several processes would each count separately.
7. **Small user numbers** make even aggregates somewhat identifying (section 8).
8. **Hand-formatted modules** (`stt.py`, `tts.py`, `exotel.py`) are excluded from
   the formatter; edits must follow their style.

### Possible breaking changes

| Change | Effect | Mitigation |
|---|---|---|
| Changing labels of existing Prometheus series | Breaks existing scrapes and alerts | Add new series; keep old names and labels |
| New migration | `alembic upgrade head` must run on deployment | Documented in `DEPLOYMENT.md`; tested on both databases |
| New settings | `tests/test_docs.py` fails if not documented | Document them in the same phase |
| `transcript.id`, `hello.translation` | None: additive | Tests for old-page behaviour |
| Splitting the LLM breaker | A failing provider now opens two breakers separately | Intended; tested |

### Missing information (decisions for you)

1. **Translation direction and target.** Translate the other person's words into
   the interface language, or into a separate "reading language" setting? Should
   typed replies be translated too (section 5.5)?
2. **Who sees the dashboard.** Administrators only (proposed), or operators too?
3. **Metrics storage.** Database rollups with 14-day retention (proposed), or in
   memory only?
4. **Provider.** Is the existing model acceptable for translation, considering cost
   and the provider's terms for this data? Is another supplier acceptable if
   evaluation shows poor quality?
5. **Languages.** The exact list Prisma v3.0 detects and Timbre v3.0 speaks needs
   confirming from Gnani's documentation or a live check, which uses credits.
6. **Reference translations.** Who can write or check them, for which pairs?
7. **Saving translations** in history (phase 6): wanted or not?
8. **Glosses for suggested replies** (their meaning in the user's language): wanted?

### Recommended order

1 → 2 → 3 (dashboard working with existing providers), then 4 → 5 (translation,
already measured), then 6 (evaluation before any pair is called supported), then
7. Phases 1 and 4 can be built in parallel if needed, since they touch different
parts of `call.py` only lightly.

---

## 12. Decisions and progress

### Decisions (21 December 2026)

| Question | Decision |
|---|---|
| Translation | The other person's words into the interface language by default, or a separately chosen reading language. Typed replies optionally, always shown for review and editing, never spoken without approval. The original always stays |
| Dashboard | Administrators only, enforced by the server |
| Metrics | Stored in the database for 14 days, deleted automatically. No text, user ids, conversation ids or language labels in stored dimensions. Measuring must not affect calls |
| Provider | The existing language model, behind a provider interface, with its own breaker, timeout and concurrency limit. Off by default. Its data-handling terms must be checked before real sensitive conversations are sent. Quality not assumed until evaluated |
| Languages | Only verified languages are enabled. No live provider checks without approval |
| Evaluation | Framework first. Hindi↔English when native-speaker references exist; Bengali and Marathi only after native review. No invented references or scores |
| Extras | Translations saved only when history is on. Meanings of suggested replies in the reading language |

### Phase 1: instrumentation (done, 21 December 2026)

`backend/app/core/telemetry.py` keeps every series per minute in memory (24 hours
in phase 1; two hours once saved since phase 2), with the dimension values fixed in
code. Recording never raises and never
waits, and it is thread-safe. Each series with a Prometheus twin updates both.
Nothing is stored in the database yet, and no frontend or schema file changed.

| Metric (section 4) | Series | Recorded in |
|---|---|---|
| M1, M2 | `stt_reported_latency`, `stt_segment` | `Call.on_transcript` |
| M4 | `llm_latency` (purpose × ok, failed, timeout), `llm_tokens` | `ChatClient.ask` |
| M5 | `tts_first_audio` | `Call._reply` |
| M6, M7 | `reply_wait`, `reply_first_audio` (page, phone, speaker × cached, uncached) | `Call.queue_reply`, `Call._reply` |
| M8 | `suggestion_latency`, `suggestions` (ok, empty, failed, timeout, cancelled) | `Call._suggest` |
| M10 | `provider_requests` (stt, tts, exotel, llm.suggest, llm.summary × outcome) | `stt.py`, `Call._reply`, `chat.py`, `exotel.py` |
| M11 | `ws_closes` (normal, server, abnormal); refusals as `http_requests` in area `ws` with 4xx | `handler.py`, middleware |
| M12 | `stt_reconnects`, `provider_requests` for `stt` | `stt.py` |
| M13 | `http_requests` (area × status class), `ws_messages` (type), `call_events` | Middleware, `handler.py`, `call.py` |
| M14 | `pages_open`, `stt_sessions`, `phone_calls_active` (latest and peak per minute) | `registry.py`, `stt.py` |

Differences from the plan:

- **Breakers.** Suggestions and summaries still share the existing `llm` breaker, so
  `circuit_open{provider="llm"}` keeps its meaning. Translation gets its own breaker
  in phase 4.
- **M7** adds the provider's own time to first audio to the waiting time. On a phone
  call it measures the reply's first audio; a short acknowledgement that may play
  before it is not counted.
- **Who closed a connection** is recorded by `Call.disconnect`. The close code cannot
  tell, because after the server closes it holds the code the page answered with.
- **Exotel hang-ups** count as `skipped` when hang-up is not configured.

Not measured yet: M3, M9 and M16 (translation, phase 4) and M15 (evaluation, phase 6).

### Review fixes before phase 2 (21 December 2026)

- **H1.** A page WebSocket was recorded as an HTTP 500 however it ended, because
  aiohttp cancels the handler when the page leaves. The middleware now records the
  status already sent (`101` for a WebSocket, via `on_response_prepare`) and `499`
  for a request whose client left before any answer. Real server errors are still
  `500`. Labels are unchanged; `499` is a new value of `status`.
- **M3.** `ws.disconnected` is now logged, with the outcome, before the cleanup
  await at which aiohttp cancels the handler, so it is logged for normal closes too.
- Tests: `platform/test_disconnects.py`. Four of its five tests fail without the fix.

### Phase 2: metrics storage and API (done, 21 December 2026)

Operational details (migration, outage behaviour, retention, backup, recovery and
the API) are in [DEPLOYMENT.md](DEPLOYMENT.md#metrics-history).

| Part | Where |
|---|---|
| Tables `metric_minutes` and `metric_flushes`, revision `0002` | `backend/app/db/models.py`, `backend/migrations/versions/0002_metric_minutes.py` |
| Closing, saving and bounded memory | `backend/app/core/telemetry.py` |
| Background task, gauge sampling, retention, reads | `backend/app/services/metrics.py` |
| `GET /api/admin/metrics`, `GET /api/admin/metrics/series` | `backend/app/api/metrics.py` |
| `METRICS_RETENTION_DAYS` (default 14, 1 to 90) | `backend/app/core/config.py` |

Differences from section 4 and section 6:

- **Schema.** `minute` is a `BIGINT` count of UTC minutes, so grouping into steps is
  integer division on both databases. The histogram is 41 integer columns
  (`b00`…`b40`) with `bucket_version`, not JSON, so the database adds up a 14-day
  window without sending rows to Python. Columns are `count`, `sum_value`,
  `max_value` and `last_value`, so gauges fit the same row: for gauges `count` is
  the number of samples and `last_value` the level at the end of the minute.
- **Retries.** `metric_flushes` holds one marker per saved minute per process,
  written in the same transaction, so a retry after a commit with an unclear
  outcome does not add the minute twice.
- **Routes.** `/api/admin/metrics` (not `/summary`) returns every series by
  dimension pair: counts; average, maximum, p50 and p95 for timings; current, peak
  and average for gauges. `/api/admin/metrics/series` takes `name` and optional `a`
  and `b`; the step follows from the window (1h, 6h, 24h, 7d, 14d → 1, 5, 15, 60,
  180 minutes). Failure rates and grouping for the dashboard are left to phase 3,
  which can compute them from the counts. Invalid input is refused with 422, as
  elsewhere in the API.
- **Memory.** Saved minutes are kept for two hours; unsaved minutes for up to 12
  hours while the database is unavailable, then the oldest are dropped with a
  warning. The window always includes the current, incomplete minute.

Not verified: PostgreSQL. No PostgreSQL server or Docker engine was available, so
the new code ran on SQLite only; the queries were compiled for PostgreSQL but not
executed. Run the suite with `TEST_DATABASE_URL` before relying on it there.

### Phase 2 reliability fixes (21 December 2026)

From the read-only audit of phase 2. Tests are in
`backend/tests/platform/test_metrics_reliability.py`.

| Audit finding | Change |
|---|---|
| A hung database stopped gauge sampling and saving, and admin reads waited behind it | Gauges are sampled by their own task. Each saved chunk of up to 30 minutes is one transaction with a 20-second limit, and the lock is released between chunks. Retention deletes have a 30-second limit per slice. Reads wait at most 10 seconds, then return 503 |
| A background task that crashed stopped silently | Both tasks are supervised: the error is logged with its stack trace, `metrics_worker_restarts_total` is increased, and the task restarts after 1, 2, 4 … up to 60 seconds. A second `start()` does not create more tasks |
| Admin reads held the event loop for about half a second after a long outage | Adding up memory and building rows run in a worker thread; minutes are closed every minute even when saving fails. Measured worst stall after a 12-hour outage: about 25 ms, against 486 ms before |
| Failed saves, the unsaved backlog and dropped minutes were not visible | Five new Prometheus series with fixed labels; the shutdown log gives the number of unsaved minutes |
| The durability limits were not documented | [DEPLOYMENT.md](DEPLOYMENT.md#metrics-history) gives the normal delay, the 12-hour memory limit, loss on crash or forced stop, outage behaviour and the single-process limit |
| PostgreSQL tests could see each other's metric rows and save markers | Each run creates and drops its own database on the test server and never writes to the database named in `TEST_DATABASE_URL`; tables are emptied before each test |

Still open: the 30-second container stop is not measured end to end; a clock that
steps backwards puts measurements into an earlier minute; a window longer than the
retention returns partial data without saying so; `/readyz` does not check the
migration revision; the metrics routes have no rate limit; each dropped minute logs
its own warning. Running two copies of the backend can still lose counts.

Not verified: PostgreSQL, again. No server and no running Docker engine were
available, so the private test database setup and the queries are untested there.

### Phase 3: engineering metrics dashboard (done, 21 December 2026)

The page is `#/metrics` (`web/src/pages/metrics/`), described in
[FRONTEND.md](FRONTEND.md#engineering-metrics-page). It reads only
`GET /api/admin/metrics` and `GET /api/admin/metrics/series`; no backend file
changed.

Differences from sections 2, 3 and 10:

- **Address and files.** `#/metrics` rather than `#/engineering`, to match the menu
  label and the API. The page is in `pages/metrics/`, and the chart sits beside it
  rather than in `components/ui/`, because nothing else uses it.
- **Language.** The page is in English only (`lang="en"`); only its menu label is
  translated. The plan's "four languages" test applies to the menu label only.
- **Saving health.** Failed saves, task restarts and the last save were added to
  the overview afterwards, as a `persistence` block (below).

Verified: 70 web tests, lint, types and production build; axe-core in Microsoft
Edge at four widths, three themes and 200% text with no violations; the server's
403 to a normal user. Not verified: screen readers, Safari, Firefox, physical phones,
and PostgreSQL (still required before staging).

### Phase 3 addition: saving health in the API (21 December 2026)

`GET /api/admin/metrics` has a new `persistence` block, documented in
[DEPLOYMENT.md](DEPLOYMENT.md#metrics-history), with failed saves by stage, task
restarts by worker and the last successful save. All earlier fields are unchanged;
the series endpoint is unchanged.

- **Source.** The existing Prometheus series, read through `prometheus_client`'s
  public `collect()`. No new counter, and no change to metric names or labels.
- **Semantics.** Process-lifetime counts with `"scope": "process"` and the process
  start time. Prometheus keeps no history, so a count for a window cannot be
  given honestly; the answer is the same for every window.
- **Unknown values.** `last_saved_at` is `null` before the first save. When the
  database cannot be read, the overview answers 503 as before, so the block is not
  shown then; Prometheus still has it.
- **Cost.** Reading the block is synchronous, without I/O or the lock.

Tests: `backend/tests/platform/test_metrics_persistence.py` and the web tests for
the page. Not verified: PostgreSQL.

### Phase 3 audit fixes (21 December 2026)

The read-only audit of phase 3 found two medium issues and several low ones.

- **M1, backlog read per window.** The overview's `unsaved_minutes` counts only the
  minutes inside the window, so a 1-hour window showed about 60 during a 10-hour
  outage. `persistence.unsaved_minutes` now gives the whole backlog
  (`store.unsaved_count()`, the same as `metrics_unsaved_minutes`). The page uses
  it for the card, the warning and "Metrics saving". The top-level field is
  unchanged and documented as windowed.
- **M2, no warning when the database is down.** The page cannot load during an
  outage, so the warning has to come from outside it. Alert rules and a scrape
  job are in `deploy/prometheus`: save failures, backlog growth, a stale or missing
  save, dropped minutes, task restarts and the scrape itself. They are examples,
  not deployed anywhere real.
- **Fewer requests.** The series endpoint accepts comma lists in `a` and `b` and
  adds the values up (backward compatible: one value works as before). The
  provider chart makes 2 requests instead of 5, so each refresh makes 4 instead
  of 7.
- **Page behaviour.** Warnings are keyed by kind and hold no counts; changing the
  window clears an old error; refresh and retry do nothing while a request runs;
  the page refreshes when the tab comes back with figures over a minute old.
- **Timeouts.** `ProviderError` carries `timeout`, set from the exception's type
  where it is caught (`requests.Timeout`, `TimeoutError`), never from its name. A
  language model answer that arrives after its deadline counts as a timeout and
  a breaker failure, and is not used.
- **Readiness.** `/readyz` also checks that the database is at the newest migration
  and answers 503 `schema: outdated` if not.
- **Stopping.** aiohttp's connection shutdown is limited to 3 seconds (its default
  is 60) and the background drain to 12, so the worst case, with the 10-second
  metrics save, is 25 seconds, within the 30-second grace period.
- **Label lists.** Tests keep the save stages and worker names used in the code
  equal to their allowlists, the alert rules to the exported metrics, and the
  dashboard's dimension values to the server's.

Not verified: PostgreSQL (no server, binaries or Docker engine available), a real
container stop, and the alert rules in a running Prometheus.

### Pre-staging verification (21 December 2026)

- **PostgreSQL 17.12** in Docker: migrations up and down, schema identical to the
  models, the platform suite passing twice, and new PostgreSQL-only tests for query
  cancellation, pool recovery and a lock-blocked save.
- **Container stop:** three runs of about 1 second, exit 0, every pending minute
  saved; with the database paused, 13 seconds and the loss logged.
- **Alert rules:** `promtool` checks and unit tests pass; in a throwaway Prometheus
  the save-failure and stale-save alerts fired during a paused database.
- **Audit leftovers fixed:** the provider failure card now leaves skipped requests
  out of its share, as the table does; a window longer than the retention says so
  in `precision`.
- **Left as they are:** no rate limit on the admin-only metrics routes; one log
  line per dropped minute; a backwards clock step merging minutes; SQLite without
  WAL (development only); the provider chart's two requests can fall a minute apart.

### Phase 4: translation backend (done, 21 December 2026)

Implemented, tested with stand-in providers only:

- `app/core/languages.py`: the allowlist, English and Hindi only. Any other code in
  `TRANSLATION_LANGUAGES` stops the server at startup.
- `app/integrations/translation.py`: a `Translator` protocol and `ModelTranslator`,
  which uses the existing chat model through `ChatClient` with its own
  `CircuitBreaker("translate")`. Output checks: not empty, at most 3× the source
  plus 20 characters, at least 60% of letters in the target script, not the source
  unchanged, and the same numbers as the source (Devanagari digits included).
  `ChatClient.ask_outcome` reports `ok`, `failed`, `timeout` or `breaker_open`;
  `ask` is unchanged for existing callers.
- `app/services/translation.py`: off unless `TRANSLATION_ENABLED=1`; its own thread
  pool (`TRANSLATION_MAX_CONCURRENT`, default 4), never the 64 shared provider
  threads; `busy` instead of queueing; a slot is freed when its thread ends;
  timeout `TRANSLATION_TIMEOUT` (default 5 s) plus 0.5 s.
- `app/websocket/translation.py`: per page, after `set_translation` only; at most
  `TRANSLATION_PER_CALL` (default 2) in flight; a 256-entry cache per page; work
  cancelled on end, new call, close and change of target; late results dropped.
- WebSocket: optional `transcript.id`, `hello.translation`, client
  `set_translation`, server `translation_state` and `translation`. Nothing changes
  for a page that does not send `set_translation`.
- History: migration `0003` (see 5.8).
- Measurements: `translations` (outcome × reason) and `translation_latency` in the
  admin metrics; `translations_total{outcome}` and `translation_seconds{outcome}` in
  Prometheus; `set_translation` in `ws_messages`. No language, user or text.

Differences from this plan: M3 is `translation_latency` (provider requests,
uncached). M9 (display latency) is **not** measured separately. M16 is available
only as the count of `failed`/`invalid` results, not split by check. Not included,
as planned: any interface (phase 5), translating replies, `translate_line`.

**Not verified:** translation quality (no native-speaker review, no reference
set), behaviour and latency against the real provider (no live calls were made),
and the provider's data-handling terms. Translation stays off by default.

Tests: SQLite 555 run, 551 passed, 4 skipped, 93% coverage; PostgreSQL 17.12
platform suite 263 passed; migrations up and down on PostgreSQL with no schema
difference; web app 82 passed, lint and build clean.

### Phase 5: translation in the live call (done, 21 December 2026)

Frontend only; no server or protocol change.

- **Controls:** in **Call options**, only when `hello.translation.available`. A
  switch, off by default, with a machine-translation warning; once the server
  confirms, English or हिंदी (the page offers no other language whatever the server
  lists). The call bar shows the language in use.
- **Lines:** "Original" on the caller's words; below them "Translating…", then the
  translation labelled with its language, or a short note (busy, not available,
  language not translatable, not translated). Nothing for a line already in that
  language. No provider reason is shown.
- **Matching:** by `line_id`, the connection the line arrived on, and the language
  asked for that line, so late, old-language, old-call and old-connection results
  are dropped. Changing language or turning it off clears waiting lines.
- **Reconnecting:** the choice is sent again once after `hello`; lines still waiting
  are marked not available; a refused choice is not asked again.
- **History:** a saved conversation shows a kept translation under the original.
- **Not included:** asking again for one failed line (needs a server message),
  translating replies, a reply preview, and Phase 6 evaluation.

Tests: web app 98 passed (16 new); backend unchanged, 555 run, 551 passed, 4 skipped.
Browser check in Edge with axe-core at 1280, 390 and 320 px, light theme and reduced
motion: no violations, no sideways scrolling; one layout fault found and fixed (the
new badge squeezed the call bar on phones).


### Phase 6: translation evaluation (done, 21 December 2026; no quality result yet)

Offline tooling only; no change to the server, the protocol or the web app.

- **Dataset** `backend/harness/data/translation/`, version 0.1.0: 42 sentences per
  direction (hi→en, en→hi), 6 in each of seven categories. Original sentences, no
  personal data. `manifest.json` records that the references were **drafted with an
  AI assistant and not reviewed by native speakers**, with no reviewers listed, and
  lists the gaps (42 rather than 100, one reference, written text, masculine forms
  by default).
- **Metrics** `harness/mt_metrics.py`: chrF2 and BLEU with no new dependency (BLEU
  uses its own tokenizer: not comparable with sacreBLEU), and checks for empty or
  copied output, wrong script, numbers dropped or invented, listed names missing and
  length ratio. COMET unavailable (no model or `torch`); adequacy and fluency only
  from a ratings file people wrote.
- **Runner** `harness/translation_eval.py`: controls (`references`, `echo`), outputs
  from a file, or the provider through the server's own prompt, parser and checks,
  with its own circuit breaker and only with `--allow-live`. JSON and CSV reports,
  per example and per pair, with a results hash that identical runs reproduce.
- **Gates** `eval_config.json`: number errors 0, names lost ≤ 5%, empty or copied
  outputs 0, failures ≤ 5%; no chrF minimum until a reviewed baseline exists. Always
  `not_applicable` while the references are unreviewed.
- **Benchmark** `harness/translation_bench.py`: the real `TranslationService` with a
  seeded stand-in, labelled synthetic. Excess load refused as `busy` in under 1 ms;
  throughput close to slots ÷ latency; the breaker opens after 5 failures and
  recovers.
- **Not done:** native-speaker review, a provider run (needs the owner's approval
  for credits), real provider latency, the dashboard view of the latest report.

Tests: backend 611 run, 607 passed, 4 skipped (56 new), 93% covered; web app
unchanged, 98 passed. Results in `docs/TESTING.md`, "Translation evaluation".

### Phase 6 continued: larger set and native-speaker review (21 December 2026)

- **Dataset 0.2.0:** 105 sentences per direction, 15 per category (ids 07–15 added),
  still drafted with an AI assistant and still `unreviewed`. Every reference passes
  its own checks.
- **Review workflow** `harness/translation_review.py`, with instructions for
  reviewers in `harness/data/translation/REVIEWING.md` (meaning, fluency, names,
  numbers, dates and times, code-switching, ambiguity, gender, and 1–5 rating
  anchors). Reviewers are listed by hand in `reviewers.json` under pseudonyms;
  program-like ids are refused; no tool adds one. `template` makes a review sheet;
  `import` validates it with every earlier file and refuses it whole on any problem;
  `check` reports status and problems.
- **Status is computed, not declared:** two agreeing reviewers per sentence by
  default; disagreements are conflicts; `load_dataset` refuses a manifest whose
  status the records do not support. Gates stay `not_applicable` until every
  sentence is accepted, revised or rejected.
- **Ratings** of system outputs follow the same reviewer rules and are refused for
  the wrong system, a different output, duplicates or unknown items.
- **Not done:** any actual review (no reviewer is listed), a provider run.
