# EchoSaathi

**A real-time, multilingual AI voice assistant that helps Deaf and non-speaking people hold spoken conversations.**

![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)
![TypeScript 7](https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&logoColor=white)
![aiohttp](https://img.shields.io/badge/server-aiohttp-2C5BB4)

EchoSaathi turns the other person's speech into large on-screen text, suggests a reply in their language, and speaks the reply the user chooses. A Python asyncio server connects a React client to streaming speech-to-text, a language model and streaming text-to-speech. An optional pilot bridge carries the same conversation over a phone call through Exotel.

> **Project status:** working prototype. The browser and server-microphone paths are implemented. Telephony is an opt-in pilot. There are no user accounts, and the app is not hardened for public deployment. See [Current limitations](#current-limitations).

## Table of contents

- [Project overview](#project-overview)
- [Key features](#key-features)
- [System architecture](#system-architecture)
- [AI voice processing pipeline](#ai-voice-processing-pipeline)
- [Technology stack](#technology-stack)
- [Project structure](#project-structure)
- [Installation and local setup](#installation-and-local-setup)
- [Environment variables](#environment-variables)
- [API and WebSocket reference](#api-and-websocket-reference)
- [Testing](#testing)
- [Speech recognition benchmark](#speech-recognition-benchmark)
- [Security considerations](#security-considerations)
- [Current limitations](#current-limitations)
- [Roadmap](#roadmap)
- [Further documentation](#further-documentation)
- [Contributing](#contributing)
- [License](#license)

## Project overview

**Problem.** A spoken conversation shuts out someone who cannot hear the other person or cannot speak back. Captions cover only the listening half, and typing a reply still leaves it unspoken. In India the two people may also speak different languages or mix them.

**Approach.** EchoSaathi covers both directions:

1. The other person speaks, and their words appear as text with the detected language.
2. The user taps a suggested reply or types their own.
3. The reply is spoken aloud in the other person's language.

**The user stays in control.** The language model only *suggests* replies and drafts the end-of-call summary. It never speaks on its own: every reply is tapped or typed by the user. The one automatic utterance is a fixed acknowledgement ("Yes.") that can precede a reply on a phone call.

## Key features

| Feature | Status | Details |
|---|---|---|
| Streaming speech-to-text | Implemented | Gnani Prisma v3.0 over WebSocket, with automatic language detection |
| Streaming text-to-speech | Implemented | Gnani Timbre v3.0 over server-sent events; playback starts before synthesis finishes |
| Contextual reply suggestions | Implemented, optional | One LLM reply in the speaker's language, plus fixed "please repeat" and "a little slower" options; needs `LLM_API_KEY` |
| Server microphone mode | Implemented | The default: the machine running the backend listens and speaks, and the browser is the display and controls |
| Browser microphone mode | Implemented | `?mode=talk`: an AudioWorklet captures audio in the browser and Web Audio plays the reply |
| Call lifecycle | Implemented | Start, end and new-call handling, with state isolated per WebSocket connection |
| End-of-call summary | Implemented | An instant summary taken from the transcript, optionally refined by the LLM |
| Low-confidence handling | Implemented | Segments that look like noise trigger a "please repeat" notice instead of a guessed transcript |
| Multilingual interface | Implemented | English, Hindi, Bengali and Marathi, with three visual themes |
| Phone-line simulation | Implemented | Live 8 kHz, band-limited, µ-law and noise transform for testing |
| Voice cloning | Implemented, optional | Needs a voice embedding generated beforehand; applies to Hindi replies only |
| Exotel phone calls | **Pilot** | Inbound calls, one at a time; disabled unless `EXOTEL_WS_TOKEN` is set |

## System architecture

The backend is one aiohttp process on one port. It serves the built frontend, manages call state and makes every call to the AI providers, so API keys never reach the browser.

```mermaid
flowchart LR
    subgraph Client["Browser: React + TypeScript"]
        UI["Transcript, replies, summary"]
        TALK["talk.ts<br/>AudioWorklet + Web Audio"]
    end

    subgraph Server["Backend: Python + aiohttp"]
        CALL["server.py<br/>routes and call state"]
        STT["stt.py<br/>framing and streaming"]
        LLM["llm.py<br/>suggestions, summary"]
        CHIPS["chips.py<br/>fixed phrases"]
        TTS["tts.py<br/>streaming and cache"]
        EXO["exotel.py<br/>telephony pilot"]
        DEV["Server microphone<br/>and speaker"]
    end

    PRISMA["Gnani Prisma v3.0<br/>speech-to-text"]
    TIMBRE["Gnani Timbre v3.0<br/>text-to-speech"]
    MODEL["OpenCode Go<br/>chat completions"]
    PSTN["Exotel<br/>Voicebot applet"]

    UI <-->|"JSON over /ws"| CALL
    TALK <-->|"PCM audio over /ws"| CALL
    DEV -->|"captured audio"| STT
    CALL --> STT
    STT <-->|WebSocket| PRISMA
    CALL --> LLM
    LLM -->|HTTPS| MODEL
    CALL --> CHIPS
    CALL --> TTS
    TTS <-->|"HTTPS / SSE"| TIMBRE
    TTS -->|playback| DEV
    PSTN <-->|"/exotel/ws"| EXO
    EXO <--> CALL
    EXO --> STT
    EXO --> TTS
```

### One conversation turn in browser microphone mode

```mermaid
sequenceDiagram
    participant P as Other person
    participant B as Browser
    participant S as Backend
    participant G as Gnani STT / TTS
    participant L as LLM

    P->>B: Speaks
    B->>S: Binary PCM frames, 1024 bytes each
    S->>G: Frames at real-time cadence
    G-->>S: Final transcript and language
    S-->>B: transcript
    S->>L: Latest line and recent context
    L-->>S: One suggested reply
    S-->>B: suggest
    B->>S: reply (tapped or typed)
    S->>G: Text and language
    G-->>S: Audio chunks over SSE
    S-->>B: audio (base64 PCM)
    B->>P: Plays the reply
```

### Backend modules

| Module | Responsibility |
|---|---|
| [`server.py`](backend/server.py) | HTTP and WebSocket routes, the `Call` state machine, microphone muting, summaries, static file serving, optional TLS |
| [`stt.py`](backend/stt.py) | Server and browser microphone sessions, exact audio framing, the Prisma streaming connection, unusable-transcript detection |
| [`llm.py`](backend/llm.py) | Reply suggestions and summaries through a chat completions API; returns `None` on any failure, so a call never depends on it |
| [`tts.py`](backend/tts.py) | Timbre SSE streaming, speaker or network output, voice selection, on-disk audio cache |
| [`gnani.py`](backend/gnani.py) | `.env` loading, API key validation, Gnani REST client with retries, voice cloning calls |
| [`exotel.py`](backend/exotel.py) | Exotel media streaming, token check, paced outbound audio, call hangup |
| [`chips.py`](backend/chips.py) | Fixed "repeat", "slower" and acknowledgement phrases in 11 languages; limits each suggestion set to three |
| [`audio.py`](backend/audio.py) | PCM framing, WAV helpers and a NumPy G.711 µ-law codec |

### Design decisions

- **Half-duplex audio.** The microphone is replaced with silence while a reply plays, so the app never transcribes itself. The trade-off is that a reply cannot be interrupted.
- **Exact framing.** Prisma expects 1024-byte PCM frames at real-time cadence, so incoming audio is re-framed and paced on the server.
- **Optional AI degrades safely.** If the LLM is slow, failing or not configured, the interface keeps its built-in replies and the extracted summary.
- **Audio caching.** Synthesised replies are cached by text, voice, model, sample rate, voice mode and language, which avoids repeat latency and cost.

The reasoning behind these choices is recorded in [docs/DECISIONS.md](docs/DECISIONS.md).

## AI voice processing pipeline

| Stage | What happens | Provider |
|---|---|---|
| 1. Audio input | Mono 16-bit PCM at 16 kHz from the server microphone or browser, or at 8 kHz from Exotel | None |
| 2. Speech recognition | Audio streams to `prisma-v3.0` with `indic-auto` language detection; a final transcript arrives after a pause, with no partial results | Gnani |
| 3. Validation | Empty, punctuation-only or implausibly dense transcripts become a `retry` message | None |
| 4. Reply suggestion | The latest line and up to three recent lines go to the LLM, which is told not to invent facts; limited to 6 seconds | OpenCode Go (`deepseek-v4.1-flash` by default) |
| 5. User choice | The user taps a suggestion or types a reply | None |
| 6. Speech synthesis | The reply is synthesised in the last detected language by `timbre-v3.0`, or by `vachana-vc-v1` for a cloned Hindi voice | Gnani |
| 7. Audio output | Audio goes to the server speaker, the browser or the phone line, depending on the mode | None |
| 8. Summary | An extracted summary is sent at once; the LLM may then refine who called, what was agreed and what comes next | OpenCode Go |

## Technology stack

| Technology | Purpose | Usage in this project |
|---|---|---|
| Python 3.12+ | Backend language | Async server, audio processing and provider clients; `.python-version` selects 3.14 |
| aiohttp | Web server | HTTP routes, WebSocket endpoints and static files |
| websockets | WebSocket client | Streaming connection to Gnani Prisma |
| requests | HTTP client | Gnani REST and SSE, LLM completions and Exotel hangup |
| sounddevice | Audio device access | Server microphone capture and speaker playback |
| NumPy | Numerical audio processing | µ-law codec and phone-line simulation |
| React 19 | User interface | Single-screen conversation client |
| TypeScript 7 | Frontend language | Typed UI and WebSocket message definitions |
| Vite 8 | Frontend tooling | Development server, `/ws` proxy and production build |
| Tailwind CSS 4 | Styling | Layout utilities alongside CSS variables for themes |
| AudioWorklet and Web Audio | Browser audio | Resampling, capture and scheduled playback |
| Gnani Prisma and Timbre | Speech AI | Speech-to-text, text-to-speech and voice cloning |
| OpenCode Go | LLM endpoint | Reply suggestions and summary refinement |
| Exotel | Telephony | Pilot bridge for inbound calls |
| uv and Bun | Package management | Locked backend and frontend dependencies |
| unittest | Testing | Backend test suite |

## Project structure

```text
EchoSaathi/
├── backend/
│   ├── server.py             # Entry point: routes and call state
│   ├── stt.py                # Speech-to-text sessions
│   ├── llm.py                # Reply suggestions and summaries
│   ├── tts.py                # Text-to-speech and audio cache
│   ├── gnani.py              # Gnani client and .env loading
│   ├── exotel.py             # Telephony pilot
│   ├── chips.py              # Fixed multilingual phrases
│   ├── audio.py              # PCM and µ-law utilities
│   ├── clone_voice.py        # Voice cloning command-line tool
│   ├── talk_replay.py        # Replays a WAV file as a browser client
│   ├── stream_mic.py         # Microphone-to-transcript check
│   ├── test_stream_file.py   # WAV-to-transcript check (live API)
│   ├── probe.py              # Measures Gnani credit usage (live API)
│   ├── harness/              # Phone-line accuracy benchmark
│   ├── harness_report*.md    # Recorded benchmark results
│   ├── tests/                # Automated test suite
│   ├── .env.example
│   ├── pyproject.toml
│   └── uv.lock
├── web/
│   ├── src/
│   │   ├── App.tsx           # Main screen and message handling
│   │   ├── talk.ts           # Browser audio capture and playback
│   │   ├── ws.ts             # WebSocket client with reconnection
│   │   ├── types.ts          # WebSocket message types
│   │   ├── theme.tsx         # Theme selection
│   │   ├── components/       # UI components
│   │   └── i18n/             # en, hi, bn and mr translations
│   ├── public/               # Icon and web app manifest
│   ├── package.json
│   └── vite.config.ts
├── docs/                     # Architecture, decisions and API notes
└── README.md
```

## Installation and local setup

### Prerequisites

- [Git](https://git-scm.com/)
- [uv](https://docs.astral.sh/uv/), which can also install the Python version the project selects
- [Bun](https://bun.sh/)
- A Gnani API key from [app.gnani.ai/voice](https://app.gnani.ai/voice)
- A microphone and speaker on the backend machine for the default mode. On Linux, you may need to install the PortAudio system library.

### 1. Clone the repository

```bash
git clone https://github.com/divya234-hue/EchoSaathi.git
cd EchoSaathi
```

### 2. Install the backend

```bash
cd backend
uv sync
```

`uv sync` creates the virtual environment in `backend/.venv` and installs the locked dependencies. The `uv run` commands below use it automatically, so activation is optional:

```powershell
# Windows PowerShell
.venv\Scripts\Activate.ps1
```

```bash
# macOS or Linux
source .venv/bin/activate
```

### 3. Configure environment variables

From `backend/`:

```bash
cp .env.example .env
```

Open `.env` and set your key. The LLM key is optional and enables contextual suggestions:

```dotenv
GNANI_API_KEY=your-gnani-api-key
LLM_API_KEY=your-llm-api-key
```

### 4. Build the frontend

From the repository root:

```bash
cd web
bun install
bun run build
```

Build before starting the backend, because the server registers the built files at startup.

### 5. Start the application

From the repository root:

```bash
cd backend
uv run python server.py
```

| Mode | URL | Audio |
|---|---|---|
| Server microphone | <http://localhost:8080> | Microphone and speaker of the backend machine; listening starts when the page opens |
| Browser microphone | <http://localhost:8080/?mode=talk> | Microphone and speaker of the browser device; select **Start listening** |

### Frontend development with hot reload

Keep the backend running, then in a second terminal:

```bash
cd web
bun run dev
```

Open <http://localhost:5173>. Vite forwards `/ws` to the backend on port 8080.

### Using browser microphone mode on a phone

Browsers allow microphone access only over HTTPS or on `localhost`. Use an HTTPS tunnel, or serve TLS directly with a certificate the phone trusts:

```bash
uv run python server.py --tls cert.pem key.pem
```

Read [Security considerations](#security-considerations) before exposing the server through a tunnel. Full instructions are in [docs/TALK-MODE.md](docs/TALK-MODE.md).

### Optional: cloned voice

From `backend/`, provide 5–30 seconds of clean speech from one person who has given consent, then restart the server:

```bash
uv run python clone_voice.py build ref.wav
```

This writes `embedding.json`. Treat that file as sensitive biometric data and do not commit it.

## Environment variables

The backend reads `backend/.env`, or `.env` in the repository root if the first file does not exist. Variables already set in the shell take precedence. `.env.example` currently lists only `GNANI_API_KEY`; add any others you need.

### Core

| Variable | Purpose | Required | Example |
|---|---|---|---|
| `GNANI_API_KEY` | Authenticates speech-to-text and text-to-speech | **Yes** | `your-gnani-api-key` |
| `PORT` | Backend port; the default is `8080` | No | `8080` |
| `PHONE_LINE` | `1` starts with phone-line simulation on, the same as `--phone-line` | No | `1` |
| `SUMMARY_LLM` | `0` turns off LLM summary refinement | No | `0` |

### Language model

| Variable | Purpose | Required | Example |
|---|---|---|---|
| `LLM_API_KEY` | Enables reply suggestions and summary refinement | No | `your-llm-api-key` |
| `LLM_BASE_URL` | Overrides the chat completions base URL | No | `https://llm.example.com/v1` |
| `LLM_MODEL` | Overrides the model; the default is `deepseek-v4.1-flash` | No | `your-model-name` |
| `LLM_TIMEOUT` | Request timeout in seconds; the default is `6` | No | `6` |
| `LLM_SESSION` | Fixed session identifier; generated per process by default | No | `local-session` |

### Exotel pilot

| Variable | Purpose | Required | Example |
|---|---|---|---|
| `EXOTEL_WS_TOKEN` | Enables the bridge and authenticates incoming streams | For the pilot | `a-long-random-value` |
| `EXOTEL_API_KEY` | Username for the hangup request | For remote hangup | `your-exotel-api-key` |
| `EXOTEL_API_TOKEN` | Password for the hangup request | For remote hangup | `your-exotel-api-token` |
| `EXOTEL_SUBDOMAIN` | Exotel API subdomain or full hostname | For remote hangup | `api.exotel.com` |
| `EXOTEL_ACCOUNT_SID` | Account used when the stream does not supply one | Sometimes | `your-account-sid` |
| `EXOTEL_HANGUP_PATH` | Overrides the hangup path template | No | `/v1/Accounts/{account}/Calls/{sid}/Hangup` |

Two further variables are used only by tooling: `RUN_LIVE=1` enables the live API test, and `TALK_URL` changes the server address used by `talk_replay.py`.

## API and WebSocket reference

| Method | Path | Purpose | Authentication |
|---|---|---|---|
| `GET` | `/` | Serves the frontend, or a build notice if it has not been built | None |
| `GET` | `/assets/*` and other built files | Static frontend files | None |
| `GET` (WebSocket) | `/ws` | Client connection in server microphone mode | None |
| `GET` (WebSocket) | `/ws?mode=talk` | Client connection in browser microphone mode | None |
| `GET` (WebSocket) | `/exotel/ws?token=<token>` | Exotel media stream | `EXOTEL_WS_TOKEN` |
| `GET` (WebSocket) | `/exotel/ws/<token>` | The same stream, for consoles that drop query strings | `EXOTEL_WS_TOKEN` |

There is no REST API for calls or transcripts.

### `/ws`: client to server

| Message | Purpose |
|---|---|
| `{"type": "start_capture"}` | Begin listening in browser microphone mode |
| Binary frame | Mono 16-bit little-endian PCM at 16 kHz; the client sends 1024 bytes per frame |
| `{"type": "reply", "text": "..."}` | Speak a reply |
| `{"type": "end_call", "lang": "en"}` | End the call and request a summary in the given interface language |
| `{"type": "new_call"}` | Clear state and start again |
| `{"type": "set_phone_line", "enabled": true}` | Toggle phone-line simulation |
| `{"type": "set_voice", "mode": "cloned"}` | Select the `default` or `cloned` voice |
| `{"type": "set_cloned_voice", "enabled": true}` | Older equivalent of `set_voice` |

### `/ws`: server to client

| Type | Purpose |
|---|---|
| `hello` | Models, mode, microphone availability and current settings |
| `capture` | Browser capture state: `ready`, `stopped` or `error` |
| `transcript` | Recognised speech, detected language and latency |
| `suggest` | Reply suggestions in the speaker's language |
| `retry` | The last segment was not reliable enough to show |
| `status` | `speaking` or `listening` |
| `audio` | A base64 PCM reply chunk, in browser microphone mode |
| `speak` | Reply completed, with time to first audio and cache status |
| `summary` | End-of-call summary; a refined version may follow |
| `carrier` | A phone call started or ended, with the caller's number masked |
| `voice`, `cloned_voice`, `phone_line` | Confirmation of a setting |
| `error` | A human-readable failure |

Example messages from one turn (illustrative values):

```json
{"type": "transcript", "text": "Tomorrow at 10 a.m. is free.", "lang": "en-IN", "latency_ms": 120}
{"type": "suggest", "chips": ["I'll be there at 10 a.m.", "Please repeat that.", "A little slower, please."], "lang": "en-IN"}
{"type": "reply", "text": "I'll be there at 10 a.m."}
{"type": "speak", "text": "I'll be there at 10 a.m.", "ttfa_ms": 800, "cached": false, "lang": "en-IN"}
```

The typed definitions are in [web/src/types.ts](web/src/types.ts).

### `/exotel/ws` (pilot)

Handles Exotel `start`, `media` and `stop` events carrying base64 mono 16-bit PCM at 8 kHz. Replies are returned as `media` events:

```json
{"event": "media", "stream_sid": "<stream-sid>", "media": {"payload": "<base64 PCM>"}}
```

| Status | Meaning |
|---|---|
| `503` | The bridge is disabled because `EXOTEL_WS_TOKEN` is not set |
| `403` | The token is missing or wrong |
| `409` | No active page is open to receive the call, or another call is in progress |

Setup steps are in [docs/EXOTEL-BRIDGE.md](docs/EXOTEL-BRIDGE.md).

## Testing

The backend uses Python's built-in `unittest`. From `backend/`:

```bash
uv run python -m unittest discover -s tests -t .
```

**Latest verified run:** 235 tests, of which 234 passed and 1 was skipped (the live API test). Run on 20 December 2026 with Python 3.14.10 on Windows 11. No API key is needed.

| Area | What is covered |
|---|---|
| Server | WebSocket protocol, call lifecycle, muting, summaries and settings |
| Speech-to-text | Frame parsing, real-time pacing and unusable-transcript detection |
| Text-to-speech | Stream parsing, retries, caching and voice selection |
| Language model | Response parsing, timeouts and fallback behaviour |
| Telephony | Token check, media framing, page binding and hangup requests |
| Audio and benchmark | µ-law codec, phone-line simulation and error-rate calculation |
| Documentation | Every message type in `types.ts` appears in the architecture document |

**Mocked and live testing are separate.** The default suite replaces microphones, Gnani, the LLM and Exotel with stubs, so it verifies application logic and not provider availability. One opt-in test calls the real Gnani API and uses credits:

```bash
# macOS or Linux
RUN_LIVE=1 uv run python -m unittest tests.test_live_api -v
```

```powershell
# Windows PowerShell
$env:RUN_LIVE = "1"; uv run python -m unittest tests.test_live_api -v
```

There is no automated test against a real Exotel call. The project notes record manual calls on a trial line in November 2026.

The frontend has no automated tests. `bun run build` runs the TypeScript type check before building.

## Speech recognition benchmark

[`backend/harness/`](backend/harness) measures how telephone audio affects recognition. It synthesises known sentences, degrades them to 8 kHz µ-law with added noise, and compares the transcripts with the source text.

Recorded results for eight Hindi clips using Prisma v3.0:

| Audio condition | Word error rate | Character error rate |
|---|---|---|
| Clean, 16 kHz | 0.0% | 0.0% |
| Phone line, 10 dB SNR | 3.6% | 2.9% |
| Phone line, 5 dB SNR | 27.8% | 23.0% |
| Phone line, 0 dB SNR | 93.5% | 88.9% |

This is a small test on synthetic speech, with Hindi spelling variants normalised. It does not predict accuracy for human callers. Full reports: [Hindi](backend/harness_report.md) and [Bengali (provisional)](backend/harness_report_bn-IN.md).

To run it again (requires an API key and may use credits), from `backend/`:

```bash
uv run python -m harness.cli
```

## Security considerations

**In place**

- Provider keys are read from the environment and used only by the backend.
- `.env` files are excluded from Git.
- The Exotel bridge is off by default and compares its token in constant time.
- Caller numbers are masked to the last four digits before reaching the page or logs.
- TLS can be enabled with `--tls`; it is not on by default.

**Not in place**

- **`/ws` has no authentication, origin check or rate limit.** The server listens on all network interfaces, so anyone who can reach the port can open a session and use API credits. In the default mode, they can also receive transcripts from the backend machine's microphone.
- There are no user accounts, roles or authorization rules.
- The Exotel token travels in the URL, so proxies and tunnels may log it.
- Audio and reply text are sent to Gnani. Transcript text is also sent to the LLM provider when that feature is enabled.
- The latest summary and synthesised replies are stored unencrypted in `backend/cache/`. That folder and `backend/embedding.json` are not covered by `.gitignore`, so check before committing.

Run EchoSaathi on a trusted network. Put authentication in front of it before any wider exposure.

## Current limitations

- **No interruption.** The microphone is muted during replies, and overlapping speech is not separated.
- **Final transcripts only.** Text appears after the speaker pauses.
- **STT connection failures are not shown.** If the Prisma connection fails or closes, the interface can still appear to be listening. The session does not reconnect on its own.
- **Session length.** Project notes record a 15-minute limit on a Prisma streaming session.
- **Telephony is a pilot.** It handles one inbound call at a time, attached to the most recently opened page.
- **Shared microphone.** In the default mode, every open page listens through the same server microphone.
- **Cloned voice** works for Hindi replies only and is not used on phone calls.
- **Device coverage.** The project notes do not record browser microphone testing on a physical phone.
- **No persistence or operations tooling.** There is no database, transcript history, container image, CI pipeline, health endpoint or metrics.

## Roadmap

These items are **planned and not implemented**:

- [ ] User authentication and authorization
- [ ] Multi-user session isolation, including call routing to a specific user
- [ ] WebSocket hardening: authenticated connections, origin checks and rate limits
- [ ] Speech-to-text reconnection and visible connection errors
- [ ] Structured logging, metrics and health checks
- [ ] Container image, CI pipeline and deployment guide
- [ ] Frontend, end-to-end and real-device tests

## Further documentation

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Audio paths, protocol and failure modes |
| [Design decisions](docs/DECISIONS.md) | Choices, alternatives and consequences |
| [Browser microphone mode](docs/TALK-MODE.md) | Setup, measurements and troubleshooting |
| [Exotel bridge](docs/EXOTEL-BRIDGE.md) | Telephony setup and what was verified |
| [Gnani API notes](docs/API-NOTES.md) | Observed provider behaviour |
| [LLM notes](docs/LLM-NOTES.md) | Prompts, latency and limitations |

## Contributing

1. Fork the repository and create a focused branch.
2. Make your change, and add or update tests for any change in behaviour.
3. Run the backend tests and `bun run build` in `web/`.
4. If you change a WebSocket message, update both `web/src/types.ts` and `docs/ARCHITECTURE.md`.
5. Open a pull request describing the change and how you tested it.

Never commit API keys, phone numbers, call recordings or voice embeddings.

## License

This repository does not currently include a license file. Until one is added, no permission to reuse, modify or distribute the code is granted. Contact the maintainer with licensing questions.

## Maintainer

**Divya Bharti** · [@divya234-hue](https://github.com/divya234-hue)
