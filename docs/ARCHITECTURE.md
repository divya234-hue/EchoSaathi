# Architecture

One backend process serves the web app, the HTTP API and the live connections. In
development a second process, Vite, serves the page. Provider keys never leave the
backend.

```mermaid
flowchart LR
    PAGE["Web app"] -->|"/api: sign-in, history"| API["app/api"]
    PAGE <-->|"/ws: audio and messages"| WS["app/websocket"]
    EXO["Exotel"] <-->|"/exotel/ws"| CAR["exotel.py"]
    API --> SVC["app/services"]
    WS --> SVC
    CAR --> SVC
    CAR <-->|"the owner's page"| WS
    SVC --> DB[("PostgreSQL, or SQLite in development")]
    WS --> STT["stt.py"] <--> PRISMA["Gnani Prisma"]
    CAR --> STT
    WS --> TTS["tts.py"] <--> TIMBRE["Gnani Timbre"]
    CAR --> TTS
    WS --> LLM["llm.py"] --> MODEL["Chat model"]
```

Related guides: [HTTP API](API.md), [WebSocket](WEBSOCKET.md),
[security](SECURITY.md), [deployment](DEPLOYMENT.md).

There are two audio paths, and they differ in *where* the microphone and the
speaker are. The demo path puts both on the server (D-004). Talk mode
(`?mode=talk`, D-004 amendment) puts both on the phone so the user can hold it
between themselves and another person in the same room.

## Topology — the demo path (microphone on the server)

```
        caller (a person in the room, or a recorded clip)
                    │ voice
                    ▼
  ┌──────────────────────────────────────────┐
  │ LAPTOP / SERVER                          │
  │                                          │
  │  sounddevice mic ──► stt.MicSession      │
  │                          │ 1024-byte PCM │
  │                          ▼               │
  │                  Prisma v3.0 (wss)       │
  │                          │ transcript    │
  │  Call ◄──────────────────┘               │
  │      │  ▲                                │
  │      │  └── reply text ◄─────────────┐   │
  │      ▼                               │   │
  │  tts.speak ──► Timbre v3.0 (SSE) ──► speaker │
  └──────────────────┬───────────────────┼───┘
                     │ JSON over WebSocket│
                     ▼                    │
  ┌──────────────────────────────────────┴───┐
  │ PHONE / BROWSER: React app                │
  │  big text · reply chips · composer · pills │
  └───────────────────────────────────────────┘
```

In this mode the phone renders and sends replies. It captures no audio, so it
needs no HTTPS, no microphone permission and no tunnel — plain
`http://<lan-ip>:8080` works, and the reply comes out of the laptop's speaker.

## Topology — talk mode (microphone and speaker on the phone)

> ```
>   PHONE / BROWSER                              LAPTOP or VM (no audio I/O)
>   ┌──────────────────────────┐                ┌────────────────────────────┐
>   │ getUserMedia (48 kHz)    │                │  BrowserMic.feed            │
>   │ AudioWorklet → 16 kHz    │  1024-byte     │      │ FrameParser          │
>   │ 1024-byte frames ────────┼───binary──────►│      ▼ 32 ms pump           │
>   │                          │   over wss     │  Prisma v3.0 (wss)          │
>   │ Web Audio plays Timbre ◄─┼──base64 PCM───┤  Call → tts.stream_pcm       │
>   └──────────────────────────┘   `audio`      └────────────────────────────┘
> ```
>
> The server must be reachable but is not in the room: `sounddevice` is never
> opened, so a headless box or a remote VM works. The page needs a **secure
> context** (`https://` or `localhost`) for `getUserMedia`.

## Topology — the carrier pilot (a real phone line, opt-in)

```
   mobile ──PSTN──► Exotel ──wss /exotel/ws──► CarrierCall ──► Prisma v3.0
                      ▲                            │
                      └──── base64 8 kHz PCM ◄── Timbre v3.0 (the page's reply)
                                                   │
   PHONE / BROWSER: one page ◄── `carrier`, `transcript`, `speak`, `summary` ──┘
```

This leg is **off unless `EXOTEL_WS_TOKEN` is set**; without it `/exotel/ws`
answers 503. A call is shown on the newest open page of the user who owns the
dialled number, or of the only user when sign-in is off. See
[`EXOTEL-BRIDGE.md`](EXOTEL-BRIDGE.md) and D-014's second amendment.

## Request path, in order

1. `sounddevice` captures 16 kHz audio on the server, or the page sends it as
   binary frames in talk mode.
2. `stt.py` splits it into 1024-byte frames and sends them at real-time
   cadence (32 ms at 16 kHz) to `wss://api.vachana.ai/stt/v3/stream`. In talk
   mode the frames wait in a queue of up to 128 (4 s) and are forwarded on a
   fixed schedule; see [Audio forwarding and the Windows
   timer](#audio-forwarding-and-the-windows-timer).
3. Prisma closes a VAD segment when it hears ~350 ms of silence and returns one
   final transcript. There are no interim results.
4. `Call.on_transcript` in `app/websocket/call.py` appends the line, pushes it to the page, and
   starts a best-effort chip request for that line (see below).
5. The user taps a chip or types; the page sends `{"type":"reply","text":…}`.
6. `tts.speak` streams Timbre SSE into a `RawOutputStream`, so audio starts
   before synthesis finishes. Cached clips replay from disk in ~0 ms. The
   language is `Call.reply_lang` — the caller's last detected one. In talk
   mode `tts.stream_pcm` feeds the same SSE stream to the page as `audio`
   messages and Web Audio plays it on the phone.
7. The call reports `speak` with the measured time-to-first-audio and the
   language used.

## Module ownership

| Module | Owns | Must not |
|---|---|---|
| `server.py` | startup: configuration, logging, TLS | hold application logic |
| `app/main.py`, `app/middleware.py` | routes, shutdown order, request IDs, headers, error format | know about calls |
| `app/core/` | settings, logging, errors, metrics, rate limits, passwords and tokens, runtime measurements (`runtime.py`), the Windows timer request (`timer.py`) | import routes or services |
| `app/api/` | HTTP validation, sign-in checks, responses | query the database directly |
| `app/services/` | accounts, history, phone routes | know about HTTP |
| `app/db/`, `migrations/` | tables, sessions, schema changes | hold business rules |
| `app/websocket/handler.py` | admitting a connection, limits, dispatch | hold call state |
| `app/websocket/call.py` | one conversation: listening, replies, half-duplex muting, summary | do audio DSP |
| `app/websocket/registry.py` | which pages and phone calls are live, and whose | guess an owner |
| `app/integrations/chat.py` | the chat model interface, timeout, retry, circuit breaker | hold prompts |
| `stt.py` | microphone, frame cadence, the Prisma socket and its reconnection | know about TTS |
| `tts.py` | Timbre streaming, speaker playback, cache | know about the microphone |
| `llm.py` | prompts and parsing for suggestions and summaries | ever raise into a call, or log the key |
| `exotel.py` | Exotel framing, routing to a page, hangup | log a phone number, or run without the token |
| `chips.py` | fixed phrases by language, the three-suggestion limit | call the network |
| `audio.py` | frame maths, G.711 codecs | own state |
| `gnani.py` | Gnani HTTP calls, retries | touch audio devices |
| `harness/` | phone-line simulation, accuracy measurement, offline translation evaluation and its synthetic benchmark | touch live calls, apart from the simulation; read production data |
| `web/src/call/` | the state of one call, and the parts of its screen ([FRONTEND.md](FRONTEND.md)) | open a socket or device directly |
| `web/src/ws.ts`, `talk.ts` | the socket and its reconnection; capture and playback | call a provider |
| `web/src/api.ts`, `auth.tsx` | HTTP calls; the access token, in memory only | store tokens in the browser |

The provider modules stay at the top level because the command-line tools and
tests import them; new code lives in `app/`.

## WebSocket protocol

One socket at `/ws`, JSON both ways. `web/src/types.ts` is the source of truth.

| Direction | Message | Meaning |
|---|---|---|
| server | `hello` | model names, the call mode (`server` \| `talk`), microphone availability, voice mode, whether the stream is phone-line degraded, and `translation` (`available`, `enabled`, `target`, `languages`; older pages ignore it) |
| server | `transcript` | one final caller sentence, with language, latency and an `id` that never repeats on this page (older pages ignore it) |
| server | `suggest` | 3 reply chips in the caller's detected language: one direct answer, then "please repeat" and "a little slower". Absent when the model is unavailable or slow, so the page keeps its static chips |
| server | `stt` | the speech-to-text connection is `reconnecting`, `ready` again, or `failed` after its retries |
| server | `retry` | a segment was too short or too noisy to trust; the caller is asked to repeat |
| server | `status` | `idle │ listening │ thinking │ speaking` |
| server | `speak` | a reply finished, with `ttfa_ms` and `cached` |
| server | `voice` | this call switched to `default` or `cloned` |
| server | `cloned_voice` | the same switch in the demo toggle's older shape (#21); mirrors `voice` so the switch survives a reload |
| server | `phone_line` | the microphone transform switched on or off; the page socket stays up (#32) |
| server | `summary` | end-of-call artefact: who called, what was agreed, what happens next; without accounts, also written to `cache/summary.json`. The first one is extractive and instant; a second with the same shape may follow with `who/agreed/next` rewritten (same facts, UI language) |
| server | `audio` | talk mode: one base64 s16le chunk of the reply (16 kHz mono); `final: true` with empty data marks the end of the stream |
| server | `carrier` | a real inbound call is live on this page (`from` is the masked last four digits) or has ended; while live, its audio is the capture source and the room microphone is closed |
| server | `capture` | talk mode: `ready` once the Prisma session is open and the page may send frames; `stopped` after the call ends, so the page releases the microphone; `error` if Prisma could not open |
| server | `translation_state` | the translation choice as the server applied it: `enabled` and `target`. Sent after every `set_translation`, also when it was refused |
| server | `translation` | one transcript translated (`status: ok`, with `text`), or why not (`failed` or `skipped`, with a fixed `reason`); `line_id` is the transcript's `id`. The transcript itself is never changed. Only sent after the page asked with `set_translation` |
| server | `error` | a failure with a stable `code` and text that is safe to show |
| client | `reply` | speak this text down the line; an optional `id` stops a resent reply being spoken twice |
| client | `start_capture` | talk mode's "Start listening" gesture: open the Prisma session, then answer `capture` |
| client | `set_voice` | switch this call between `default` and `cloned`; the server answers with `voice` and `cloned_voice` |
| client | `set_cloned_voice` | the demo toggle's older shape (#21); equivalent to `set_voice` |
| client | `set_translation` | optional: translate this page's transcripts into `target` (`en` or `hi`), or stop with `enabled: false`. The server checks the language and that translation is switched on, then answers `translation_state` (and `error` with `translation_unavailable` or `unsupported_language` if refused) |
| client | `set_phone_line` | switch the mic's phone-line transform for this call; answers `phone_line` |
| client | `end_call` | end the call for real: tell the page to stop capturing (talk mode), close the microphone and the Prisma socket, then answer `summary`. Nothing that arrives afterwards is transcribed or spoken |
| client | `new_call` | drop this session and start a fresh one with an empty transcript; server mode reopens the microphone, talk mode waits for a new `start_capture` gesture |

Every server message is additive: the UI ignores unknown `type` values, so
adding one does not require a coordinated deploy.

### Connection lifecycle

1. **Admission.** A browser first asks `POST /api/ws-ticket` for a single-use
   ticket (30 seconds) and offers it as a subprotocol; other clients send a
   bearer token. The handler checks the ticket or token and the page's origin,
   and refuses with `401` or `403` before the upgrade.
2. **Start.** The server sends `hello`. Each connection gets its own `Call`.
   Server microphone mode starts listening straight away, when a microphone
   is available. Talk mode waits for the page's `start_capture` and answers
   `capture: ready` once Prisma has accepted the connection.
3. **While open.** Message size, audio rate, control rate, invalid messages,
   pages per user and connection length are limited. The server pings every
   30 seconds, and closes a page that stops reading for 10 seconds.
4. **End.** `end_call` closes the microphone and the Prisma socket and sends
   the summary; `new_call` clears the conversation and starts again on the
   same connection.
5. **Disconnection.** The server releases the microphone, provider
   connections and any phone call. A signed-in user with history on keeps what
   was said. A page that reconnects gets a new conversation.
6. **Server stop.** Every page is closed with `1001`, and open connections get
   up to 3 seconds, before the rest of the shutdown (see
   [DEPLOYMENT.md](DEPLOYMENT.md#startup-shutdown-and-health-checks)).

Limits, close codes and their values are in [WEBSOCKET.md](WEBSOCKET.md).

## Half-duplex

The microphone hears the speaker. Without a guard, the app transcribes its own
reply and shows it as the caller talking — an echo loop that is obvious on
camera. `Call._reply` therefore sets `mic.muted = True` for the duration of
playback, and `stt.py` sends digital silence instead of captured
audio while muted.

Talk mode needs both halves of the same rule, because the speaker is now in the
same hand as the microphone:

- **Server:** `BrowserMic` sends silence while `muted`, which covers the
  window in which chunks are being sent to the page.
- **Page:** `talk.ts` drops outgoing frames (`setMuted(true)` on
  `status: speaking`) until the Web Audio player drains the last chunk, so the
  phone's own speaker output is never captured or sent. The drain callback is
  what re-opens it; a `status: listening` with an empty player is the fallback.

Consequence, accepted: the user cannot barge in, in either mode. Real echo
cancellation is out of scope for this build.

## Talk mode and HTTPS

`getUserMedia` and `AudioContext` need a **secure context**. `http://<lan-ip>:8080`
is not one, and the page's websocket becomes `wss://` when the page is `https://`
(`web/src/ws.ts` derives it from `location.protocol`). The chosen path is the
**ngrok tunnel**, documented in [`TALK-MODE.md`](TALK-MODE.md); `server.py --tls
cert.pem key.pem` serves HTTPS itself for a phone that already trusts a local
certificate, and `localhost` is a secure context for a desktop check.

Consequences, accepted and documented: a permission prompt the user must accept
once per origin; the tunnel URL changes on every restart, so the origin (and the
stored microphone permission) changes with it; iOS Safari needs the
`AudioContext` created/resumed inside the tap that starts listening, which is why
"Start listening" is a button and not an automatic start; and the first Prisma
handshake is ~2 s, so frames sent during it are queued (up to
`BROWSER_QUEUE_FRAMES` = 4 s) rather than dropped.

## Audio forwarding and the Windows timer

**The rule.** In talk mode, `BrowserMic._pump` forwards one queued frame, or
silence when the queue is empty, every 32 ms on an absolute schedule:
- A late frame is made up by slightly shorter gaps, never closer together than
  `MIN_GAP` (0.75 of a period, 24 ms).
- After a stall of more than `MAX_LATE_S` (0.5 s) it resumes instead of
  catching up. The frames still queued then reach Prisma later, or are dropped
  when the 128-frame queue is full.

None of this changed in the latest work.

**Why the timer matters.** The pump keeps up only if, on average, it wakes less
than about 8 ms after it asked to.
- Without a finer timer, Windows wakes the event loop on a 15.6 ms grid.
- In load tests on one Windows development machine (25 talk-mode calls,
  stand-in providers) the pump woke 8.5–8.7 ms late (median) and fell behind
  to 97.6–98.5% of real time. Transcripts were then about 2 seconds late.
- The system-wide timer reading did not predict this: lateness stayed at about
  8.5 ms even in seconds when Windows reported 1 ms. What matters is whether
  this process's own request is in effect.

**The request.** On Windows, `app/core/timer.py` asks for 1 ms resolution with
`timeBeginPeriod(1)` and gives it back with `timeEndPeriod(1)`.

```text
_lifecycle (app/main.py, an aiohttp cleanup context)
  TimerResolution().acquire()            first: before threads, sampler, metrics
  try:
      provider threads, runtime sampler, metrics
      yield                              the server runs
      on stop: drain call work, close translation, stop sampler,
               save metrics, close the database
  finally:
      release()                          last, and also when startup fails
```

- **Placement.** The release sits in the context's own `finally`. aiohttp's
  `run_app` runs no cleanup when startup raises, so a separate cleanup context
  would keep the request after a failed start.
- **Exactly once.** `acquire` asks once; asking again while it is held does
  nothing. `release` gives it back only if it was granted, and only once.
- **Never fatal.** Neither step raises. A missing `winmm`, a failing call or a
  refused request is logged and the server carries on without the finer timer.
  The log events are `timer.resolution_requested`, `timer.resolution_released`,
  `timer.resolution_unavailable`, `timer.resolution_refused` and
  `timer.resolution_release_failed`. They carry only an error type, a return
  code or the period.
- **Other platforms.** On Linux and macOS neither call is made, and the library
  is never loaded.
- **Hard kills.** A process killed without a clean stop never reaches the
  `finally`. Windows drops a process's request when it exits.

**What is verified.**
- Unit tests with a mocked `winmm` (`tests/test_timer_resolution.py`): one
  request at startup and one release at the end, also after a failed startup
  or a failed shutdown; no calls on other platforms; refused or failing calls.
- Once with the real `make_app()` and `web.run_app()` on Windows, stopped as
  Ctrl+C stops it: one request (granted), one release 0.7 ms after the stop,
  and asyncio sleeps 0.54 ms late (median) while running, against 11 ms before
  and after.

**Trade-off.** Finer wake-ups cost about 3 percentage points of one CPU core
in the load tests, and battery on a laptop, for as long as the server runs.
There is no setting to turn the request off.

**Sustained effect: inconclusive.**
- In two 3-minute runs that made the same request through a load-test switch,
  the pump woke 0.6 ms late (median), kept pace, and transcripts took
  27–29 ms (median).
- In two later runs, one with the server's own request and one with the
  switch, Windows honoured the request for only about 30 seconds per run. The
  pump then fell slowly behind again.
- Why has not been established. On Linux, where the container runs, the request
  does nothing; 25 calls there have not been measured since these changes.

The run reports, including the lifecycle check, are in
[reports/phase-7/](reports/phase-7/README.md).

## Users and data

Each connection has its own `Call`, so transcripts are never shared. The registry
looks up pages only by owner, and every history query includes the signed-in user.

```mermaid
erDiagram
    users ||--o{ refresh_tokens : "signs in with"
    users ||--o{ conversations : "saves"
    users ||--o{ phone_calls : "receives"
    users ||--o{ phone_routes : "answers"
    conversations ||--o{ messages : "contains"
```

| Table | Holds |
|---|---|
| `users` | email, password hash, role, whether to save history |
| `refresh_tokens` | hashes of issued refresh tokens, grouped by sign-in session |
| `conversations`, `messages` | finished conversations of users who turned history on |
| `phone_calls` | time, masked caller number and how the call ended, for users who turned history on |
| `phone_routes` | which user answers each phone number |

Deleting a user deletes all of their rows.

**The history setting** is enforced inside `HistoryService`, the only code that
writes conversations and call records, in the same transaction as the write. Any
new kind of call, including outbound calls if they are added, must save through
`record_phone_call`.

**Dashboard.** `web/src/pages/Dashboard.tsx` shows one page of ten conversations
at a time. Searching, date filtering and counting happen in the database, after
the limit to the signed-in user. The page turns the chosen days into moments,
because only the browser knows the user's time zone. Search reads the user's rows
without a text index, which suits a personal history; add one if histories grow to
many thousands of conversations.

Shared between users on purpose: the **speech cache**, keyed by text, voice,
model, rate and language, and, for operators and administrators, the **server's
microphone**, which is one physical device.

The speech cache holds at most 200 MB; the oldest clips are deleted first. The
process keeps an index of the clips, built by one scan of the folder on the first
store and checked against the disk at most every ten minutes, when a clip is
stored, so storing a clip does not otherwise list the folder. A clip that cannot
be deleted (on Windows, one being read) still counts towards the limit and is
tried again by a later store.

### One process

Live calls hold sockets and audio in memory, as do WebSocket tickets and rate
limits. A second process would not see them, so run one. Scaling out would need
shared call state and routing that sends a phone call to the process holding its
page. Redis is not used, because it would not solve that by itself.

Inside the process, blocking provider work (speech synthesis, suggestions,
summaries) shares one pool of `PROVIDER_THREADS` (64) threads, and its queue has
no limit. Translation has its own small pool, which refuses work when it is full.
Both pools, event-loop lag, memory, threads and unfinished call-closing work are
exported on `/metrics`: see
[Runtime measurements](DEPLOYMENT.md#runtime-measurements).

## Reply chips and the reply language

The chips are for the **caller's** language, not the UI locale. After a
transcript, the call asks the chip model (`llm.py`,
[`LLM-NOTES.md`](LLM-NOTES.md)) for one short direct answer in
`detected_language_code`; `chips.py` puts it first and appends the two safety
options from a reviewed table for that language. The request runs off the
message path, is capped at 6 s, and is cancelled when a newer line arrives. If
it fails, **no `suggest` message is sent** and the page shows `m.chips`, the
static locale row, exactly as before the feature.

The reply is spoken in `Call.reply_lang`, the caller's last detected language,
not the UI locale (D-012). `tts` takes `lang` through `speak`/`stream_pcm` and
`_sse_stream`, and the cache key includes it. `vachana-vc-v1` (the clone) takes
an embedding and no language, so a cloned reply is Hindi by construction: a
non-Hindi reply uses the default Timbre voice, which speaks all ten languages
(`tts.effective_mode`).

## End-of-call card

`Call._end` sends `build_summary` — a pure function over the transcript, so
the same call always yields the same card — **before** anything else. If
`llm.available()` (and `SUMMARY_LLM` is not `0`), it then asks the chip model for
`who/agreed/next` in the **UI locale** (`end_call.lang`, the card is for the
user, not the caller), merges only non-empty fields over the extractive ones,
and sends a second `summary` with the same shape. The page already replaces the
card on a second `summary`, so nothing in the UI changes. A slow or dead model
means the first card stays, and `SUMMARY_LLM=0` is the demo's switch back to the
deterministic card.

## Phone-line simulation

`server.py --phone-line` (or `PHONE_LINE=1`) passes `telephony=True` to
`stt.MicSession`. Capture stays at 16 kHz; the socket header asks for 8 kHz; and
every captured frame goes through `harness/phone_line.py`, which bands to
300–3400 Hz, decimates to 8 kHz, adds noise at 10 dB SNR and round-trips G.711
µ-law.

The 1024-byte rule is unchanged — only what a frame *represents* changes: two
16 kHz frames (2 × 32 ms) make one 8 kHz frame (64 ms), so the class buffers and
emits one frame per two received. The mode is fixed for the life of the socket;
switching it mid-call would require a different `x-sample-rate` and thus a new
connection.

## Translation evaluation (offline)

Nothing here runs inside the server. The evaluation reads files in the repository
and writes reports to `backend/harness/reports/` (ignored by git).

```
harness/data/translation/
  manifest.json      version, review policy and status, provenance, known gaps
  eval_config.json   check thresholds and quality gates, each with its rationale
  hi-en.jsonl        source, reference, category, names that must survive
  en-hi.jsonl
  reviewers.json     people who agreed to review (pseudonyms; edited by hand only)
  reviews/*.jsonl    one record per reviewer and sentence, added by
                     translation_review.py import, which refuses a file with any problem
        │
        ▼
translation_eval.py ── load_dataset: refuses other languages, repeated ids, missing fields;
        │              computes the review status from the records and refuses a
        │              manifest that claims otherwise; applies agreed revisions
        │
        ├─ a system: references | echo  (controls: prove the scoring, not a translator)
        │            file:<outputs>     (outputs made elsewhere)
        │            provider           (the server's prompt, parser and checks; only with
        │                                --allow-live, its own circuit breaker)
        ▼
mt_metrics.py ── chrF2, BLEU (own tokenizer), and checks: empty, copied source, wrong
        │        script, number dropped or invented, a name missing, length ratio
        ▼
report JSON + CSV ── per example and per pair; metrics that could not be computed
                     listed by name; gates "not_applicable" until the references have
                     named native-speaker reviewers; a hash of the results that does
                     not change between identical runs
```

`translation_bench.py` drives the real `TranslationService` with a stand-in
translator whose delays and failures come from a seeded random generator. It
measures this server's limits, timeouts, `busy` refusals and circuit breaker, never
a provider. Its report is labelled `synthetic`.

## Latency budget (measured)

| Stage | Typical |
|---|---|
| caller stops → transcript on screen | 450–600 ms (350 ms VAD silence + ~100 ms model) |
| user taps → first audio, uncached | ~760 ms |
| user taps → first audio, cached | ~0 ms |
| streaming frame cadence | 32 ms per 1024-byte frame |

These are the only numbers that belong in a demo. Anything else is an adjective.

## Failure modes and what the app does

| Failure | Behaviour |
|---|---|
| no API key | the server does not start, and says which variable to set |
| no microphone | `hello` carries `mic: false`, UI shows a red pill |
| TTS 500 (happens on valid input) | retried with backoff, as long as no audio has been played |
| 429 rate limit | same retry path, then surfaces an `error` message |
| credits exhausted (402) | surfaces `error`; nothing else can be done locally |
| page loses its connection | `web/src/ws.ts` reconnects with backoff and resumes listening; the server starts a new conversation |
| speech-to-text drops | up to five reconnections; the page shows `reconnecting`, then `ready` or `failed` |
| talk-mode audio falls behind (for example, coarse timer wake-ups on Windows) | frames wait in the 4-second queue; after 0.5 s behind, forwarding resumes without catching up (`audio_pump_resets_total`); a full queue drops its oldest frame (`audio_frames_total{stage="dropped"}`) |
| Windows refuses or lacks the 1 ms timer request | logged (`timer.resolution_refused` or `timer.resolution_unavailable`); the server runs with the default timer |
| page stops reading | closed after 10 s, so one stalled client cannot hold a call |
| database down | `/readyz` answers 503; sign-in and history fail; calls already open continue, but are not saved |
| chat model keeps failing | calls to it pause for 30 s after five failures in a row |
| talk mode, microphone refused | page shows `microphone blocked`; the server side never opened a device |
| talk mode, no HTTPS/localhost | page refuses before prompting and says the mode needs a secure context |
| talk mode, browser without AudioWorklet | page says the browser cannot capture; nothing is sent |
| chip model slow, dead or no key | no `suggest` message; the static locale chips stay on screen and the reply still works |
| card model slow, dead or no key | the extractive card is already on screen and is the one the user keeps |
| carrier bridge, no `EXOTEL_WS_TOKEN` | `/exotel/ws` answers 503; the app is exactly the demo build |
| carrier call, nobody has a page open | 409, no Prisma session opened, no credits spent |
| carrier call to an unknown number, or its owner has no free page | the call is ended and recorded in the log |
| more calls than `EXOTEL_MAX_CALLS` | 409 |
| carrier stream never starts, goes silent, or runs over 2 hours | ended after 10 s, 30 s or 2 hours |
| carrier hangup POST fails or is unconfigured | the media socket still closes (the session ends); the PSTN call is not guaranteed to drop — the UI never claims it did |
| cloned voice, non-Hindi reply | a `speak` with `lang: bn-IN` (say) uses the default Timbre voice, because the clone has no language parameter |
