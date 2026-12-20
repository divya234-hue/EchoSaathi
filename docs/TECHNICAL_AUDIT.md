# Technical audit

Audit of EchoSaathi at commit `37fe62d`, completed 20 December 2026 **before** any
upgrade work. It describes the original code. For what changed afterwards, see
[IMPLEMENTATION_REPORT.md](IMPLEMENTATION_REPORT.md).

Findings marked **measured** or **reproduced** were confirmed by running the
code. The rest come from reading it.

## 1. Original architecture

One aiohttp process on one port served the built React app and two WebSocket
routes, and made every provider call.

| Module | Role | Lines of note |
|---|---|---|
| `server.py` | Routes, the `Call` state machine, summaries, TLS, startup | Transport, business logic and configuration in one file |
| `stt.py` | Microphone sessions and Prisma streaming | Two session classes with duplicated lifecycle code |
| `llm.py` | Suggestions and summaries | Prompts and HTTP transport together |
| `tts.py` | Timbre streaming, playback, disk cache | |
| `gnani.py` | REST client and `.env` loading | Exits the process at import without a key |
| `exotel.py` | Telephony pilot | Module globals `_page` and `_live` |
| `chips.py`, `audio.py` | Fixed phrases; PCM and µ-law | Clean, 100% covered |

There was no database, user model, HTTP API, structured logging, metrics, CI or
container image.

## 2. Features

| Feature | State at audit |
|---|---|
| Server microphone and browser microphone modes | Implemented |
| Streaming STT and TTS, reply suggestions, summaries | Implemented |
| Voice cloning, phone-line simulation, four UI languages | Implemented |
| Exotel inbound calls | Partial: one call per process, attached to the newest page |
| STT failure reporting | Partial: designed in the protocol, unreachable in practice (R2) |
| Authentication, history, monitoring, deployment | Missing |

## 3. Security findings

| ID | Severity | Finding |
|---|---|---|
| S1 | Critical | `/ws` had no authentication, and the server bound to `0.0.0.0`. Anyone who could reach the port could spend API credits and, in the default mode, read transcripts from the server's microphone. |
| S2 | High | `/ws` did not check `Origin` (**reproduced**), so any website open in a browser on the same machine could connect. |
| S3 | High | An inbound phone call attached to the most recently opened page. With more than one user, one person's call would appear on another's screen. |
| S4 | Medium | No rate limits, and `/ws` accepted 4 MiB messages. |
| S5 | Medium | Raw provider errors were sent to the browser. |
| S6 | Medium | `backend/cache/` (call summaries, speech) and `backend/embedding.json` (voice biometric) were not in `.gitignore` (**verified**). |
| S7 | Medium | Call and account IDs from Exotel events were placed in an authenticated request URL without validation. |
| S8 | Low | No security headers. |
| S9 | Low | The Exotel token travels in the URL, so proxies may log it. |

**Secrets in Git history.** All commits were searched for key, token, private-key,
JWT and phone-number patterns. No credentials were found, and no `.env` file was
ever committed, so no rotation is required. This was a pattern search, not a
dedicated scanner. One realistic phone number appears in `tests/test_exotel.py`;
if it is a real line, it remains in history.

**Dependencies.** `pip-audit` and `bun audit` reported no known vulnerabilities.

## 4. Reliability findings

| ID | Severity | Finding |
|---|---|---|
| R1 | High | **Audio was sent slower than real time (measured: 85.5% of real time over 15 s on Windows 11).** Each frame's delay was counted from the previous send, so timer error accumulated. Transcripts fell about 2.2 s behind in 15 s; once the 4 s queue filled, speech was dropped. |
| R2 | High | **STT connection failures were silent (reproduced).** Connecting happened in a background task whose error nobody read, so the page was told `ready` and then heard nothing. There was no reconnection. |
| R3 | High | **`{"type":"reply","text":5}` crashed the connection (reproduced)** with an `AttributeError`. |
| R4 | Medium | After a network drop in browser microphone mode, the page still showed "listening" while the new server session discarded its audio. |
| R5 | Medium | Reply tasks were not tracked: they could be garbage-collected mid-run and continued after a page closed. Queued replies were unlimited. |
| R6 | Medium | A slow or stalled client could block a call indefinitely, because sends had no timeout. |
| R7 | Medium | Provider timeouts were 120 s, and TTS streams could not be cancelled. |
| R8 | Medium | No timeout for an Exotel stream that connects and never starts, goes silent or never ends. |
| R9 | Low | The server microphone queue was unbounded. |
| R10 | Low | The LLM had no retry, and no circuit breaker to stop calls during an outage. |

## 5. Scalability limits

- All live state is in process memory, so the app runs as **one process**.
- Exotel supported one call per process.
- Provider calls use blocking `requests` in the default thread pool, which caps
  concurrent synthesis.
- The TTS cache grew without limit.
- The server microphone is one physical device shared by every page in that mode.

## 6. Technical debt

- The header wordmark in `App.tsx` was double-encoded and displayed as garbage;
  `pyproject.toml` had the same damage. Several files began with a byte-order mark.
- `test_index_is_served` expected the word "divya" and would fail once the
  frontend had been built.
- `llm` transport tests ran without a key, so two of them returned before
  reaching the code they were meant to test.
- Configuration was read from `os.environ` in four modules.
- 64 `ruff` findings with a standard rule set; no linter, formatter or type
  checker was configured.
- Older documents mention a `scripts/` directory and an `AGENTS.md` that are not
  in the repository, and screenshots show a previous product name.
- There is no license file.

## 7. Test baseline

235 backend tests (234 passed, 1 live test skipped). Statement coverage was
**63%** including command-line tools. Gaps: `gnani.py` 22%, `stt.py` 68%,
`tts.py` 73%. No frontend tests and no CI.

## 8. Prioritised plan

| Priority | Work | Addresses |
|---|---|---|
| 1 | Configuration, errors, logging and package structure | Debt |
| 2 | Authentication, database, per-user isolation | S1, S3 |
| 3 | WebSocket validation, limits and lifecycle | S2, S4, R3–R6 |
| 4 | STT pacing and reconnection, LLM and TTS resilience | R1, R2, R7, R9, R10 |
| 5 | Exotel routing, validation and timeouts | S3, S7, R8 |
| 6 | Frontend sign-in, history, connection states | R4 |
| 7 | Metrics, tests, containers, CI, documentation | Operations |

### Deliberately not planned

| Option | Reason |
|---|---|
| Redis | Live calls hold sockets and audio in one process. Sharing rate limits across processes would not make calls shareable, so Redis would add an operational dependency without a benefit today. |
| Microservices, Kubernetes | One process serves the workload; nothing needs independent scaling. |
| Replacing aiohttp | It already serves HTTP and WebSockets well; a rewrite would risk working code. |
| Moving the provider modules into a package | `stt`, `tts`, `gnani` and others are imported by six command-line tools and 200+ tests. Moving them changes paths, not design. |
