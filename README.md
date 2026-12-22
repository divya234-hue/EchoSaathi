# EchoSaathi
**A real-time, multilingual AI voice assistant that helps Deaf and non-speaking people hold spoken conversations.**
![Python 3.12+](https://img.shields.io/badge/Python-3.12%2B-3776AB?logo=python&logoColor=white)
![React 19](https://img.shields.io/badge/React-19-149ECA?logo=react&logoColor=white)
![TypeScript 7](https://img.shields.io/badge/TypeScript-7-3178C6?logo=typescript&logoColor=white)
![aiohttp](https://img.shields.io/badge/server-aiohttp-2C5BB4)

EchoSaathi turns the other person's speech into large on-screen text, suggests a reply in their language, and speaks the reply the user chooses. A Python asyncio server connects a React client to streaming speech-to-text, a language model and streaming text-to-speech. An optional pilot bridge carries the same conversation over a phone call through Exotel.

> **Project status:** beta. **Production readiness has not been established**: the app has not run in production or with real traffic. Accounts, private history, reconnection, monitoring and a container setup are in place and covered by automated tests with stand-in providers. Telephony is an opt-in pilot. See [Current limitations](#current-limitations) before deploying.

## Table of contents

- [Project overview](#project-overview)
- [Key features](#key-features)
- [Screenshots](#screenshots)
- [System architecture](#system-architecture)
- [AI voice processing pipeline](#ai-voice-processing-pipeline)
- [Technology stack](#technology-stack)
- [Project structure](#project-structure)
- [Installation and local setup](#installation-and-local-setup)
- [Deployment](#deployment)
- [Environment variables](#environment-variables)
- [API and WebSocket reference](#api-and-websocket-reference)
- [Testing](#testing)
- [Performance under load](#performance-under-load)
- [Translation evaluation](#translation-evaluation)
- [Speech recognition benchmark](#speech-recognition-benchmark)
- [Privacy, sign-in and security](#privacy-sign-in-and-security)
- [Current limitations](#current-limitations)
- [Future improvements](#future-improvements)
- [Further documentation](#further-documentation)
- [Contributing](#contributing)
- [Maintainer](#maintainer)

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
| Server microphone mode | Implemented | The machine running the backend listens and speaks, and the browser is the display. For operators, administrators, or a server without accounts |
| Browser microphone mode | Implemented | With a sound level and pause. The mode for ordinary users, or `?mode=talk`: an AudioWorklet captures audio in the browser and Web Audio plays the reply |
| Call lifecycle | Implemented | Start, end and new-call handling, with state isolated per WebSocket connection |
| End-of-call summary | Implemented | An instant summary taken from the transcript, optionally refined by the LLM |
| Low-confidence handling | Implemented | Segments that look like noise trigger a "please repeat" notice instead of a guessed transcript |
| Multilingual interface | Implemented | English, Hindi, Bengali and Marathi, with three visual themes |
| Phone-line simulation | Implemented | Live 8 kHz, band-limited, µ-law and noise transform for testing |
| Voice cloning | Implemented, optional | Needs a voice embedding generated beforehand; applies to Hindi replies only |
| Accounts | Implemented | Email and password, short sessions, three roles; can be turned off for personal use |
| Conversation history | Implemented, off by default | Each user may save transcripts, summaries and phone call records; audio is never saved |
| Dashboard | Implemented | Search saved conversations, filter them by date, read and delete them, on a phone or a computer |
| Reconnection | Implemented | The page and the speech-to-text connection recover on their own, show their state and mark where words may be missing |
| Reply status | Implemented | Each reply shows whether it is waiting, being spoken or failed, and can be said again |
| Accessible interface | Implemented | Keyboard use, visible focus, high contrast and large text; not yet tested with a screen reader |
| Monitoring | Implemented | Structured logs, health checks and Prometheus metrics |
| Exotel phone calls | **Pilot** | Inbound calls, routed to the user who owns the number; disabled unless `EXOTEL_WS_TOKEN` is set |
| Transcript translation | **Off by default** | Hindi↔English under the original words, when the server enables it and the user asks for it; quality not yet reviewed |

## Screenshots

Taken from the running app with a scripted test call; the conversations are sample data.

| A call on a laptop | Listening in the browser | Saved conversations |
|---|---|---|
| ![Transcript on the left, quick replies on the right](docs/screenshots/frontend-call.png) | ![The microphone is on, with a sound level and a Pause button](docs/screenshots/frontend-mic-on.png) | ![Dashboard with search, date filters and saved conversations](docs/screenshots/frontend-dashboard.png) |

More screens are in [docs/FRONTEND.md](docs/FRONTEND.md) and [docs/TALK-MODE.md](docs/TALK-MODE.md).

## System architecture

The backend is one aiohttp process on one port. It serves the built frontend, handles accounts and history, manages call state and makes every call to the AI providers, so API keys never reach the browser.

```mermaid
flowchart LR
    subgraph Client["Browser: React + TypeScript"]
        UI["Transcript, replies, summary"]
        TALK["talk.ts<br/>AudioWorklet + Web Audio"]
    end

    subgraph Server["Backend: Python + aiohttp"]
        API["app/api<br/>accounts and history"]
        CALL["app/websocket<br/>live conversations"]
        STT["stt.py<br/>framing and streaming"]
        LLM["llm.py<br/>suggestions, summary"]
        CHIPS["chips.py<br/>fixed phrases"]
        TTS["tts.py<br/>streaming and cache"]
        EXO["exotel.py<br/>telephony pilot"]
        DEV["Server microphone<br/>and speaker"]
    end

    DB[("PostgreSQL<br/>or SQLite")]
    PRISMA["Gnani Prisma v3.0<br/>speech-to-text"]
    TIMBRE["Gnani Timbre v3.0<br/>text-to-speech"]
    MODEL["OpenCode Go<br/>chat completions"]
    PSTN["Exotel<br/>Voicebot applet"]

    UI -->|"/api"| API
    API --> DB
    CALL --> DB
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
| [`server.py`](backend/server.py) | Entry point: configuration, logging, optional TLS |
| [`app/core/`](backend/app/core) | Settings, structured logging, errors, metrics, rate limits, passwords and tokens |
| [`app/api/`](backend/app/api) | HTTP endpoints for sign-in, history, administration and health |
| [`app/services/`](backend/app/services), [`app/db/`](backend/app/db) | Accounts, history and phone routes; tables and migrations |
| [`app/websocket/`](backend/app/websocket) | Connection checks and limits, call state, microphone muting, summaries |
| [`app/integrations/`](backend/app/integrations) | Replaceable chat model client with timeout, retry and circuit breaker; replaceable transcript translator with output checks and its own breaker |
| [`stt.py`](backend/stt.py) | Exact audio framing, Prisma streaming with reconnection, unusable-transcript detection |
| [`llm.py`](backend/llm.py) | Prompts for suggestions and summaries; returns `None` on failure, so a call never depends on it |
| [`tts.py`](backend/tts.py) | Timbre streaming, speaker or network output, voice selection, audio cache |
| [`gnani.py`](backend/gnani.py) | Gnani REST client with retries, voice cloning calls |
| [`exotel.py`](backend/exotel.py) | Phone media streaming, token check, routing, paced outbound audio, hangup |
| [`chips.py`](backend/chips.py) | Fixed "repeat", "slower" and acknowledgement phrases in 11 languages |
| [`audio.py`](backend/audio.py) | PCM framing, WAV helpers and a G.711 µ-law codec |

### Design decisions

- **Half-duplex audio.** The microphone is replaced with silence while a reply plays, so the app never transcribes itself. The trade-off is that a reply cannot be interrupted.
- **Exact framing.** Prisma expects 1024-byte PCM frames at real-time cadence, so incoming audio is re-framed and paced on the server.
- **Private by default.** History is opt-in, because a transcript also holds the other person's words. Every query is limited to the signed-in user.
- **One process.** Live calls hold audio and sockets in memory, so the app runs as a single process, without Redis.
- **Optional AI degrades safely.** If the LLM is slow, failing or not configured, the interface keeps its built-in replies and the extracted summary.
- **Audio caching.** Synthesised replies are cached by text, voice, model, sample rate, voice mode and language, which avoids repeat latency and cost. The cache holds at most 200 MB, oldest clips first out, tracked by an in-memory index so storing a clip does not list the folder.
- **A finer timer on Windows.** On Windows the server asks for 1 ms timer resolution while it runs, because audio forwarding needs timely wake-ups; see [Performance under load](#performance-under-load).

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
| React 19 | User interface | Conversation, sign-in, dashboard and settings screens |
| TypeScript 7 | Frontend language | Typed UI and WebSocket message definitions |
| Vite 8 | Frontend tooling | Development server, `/ws` proxy and production build |
| Tailwind CSS 4 | Styling | Layout utilities alongside CSS variables for themes |
| AudioWorklet and Web Audio | Browser audio | Resampling, capture and scheduled playback |
| Gnani Prisma and Timbre | Speech AI | Speech-to-text, text-to-speech and voice cloning |
| SQLAlchemy and Alembic | Data access | Async queries and migrations; PostgreSQL in production, SQLite in development |
| Argon2id and PyJWT | Sign-in | Password hashing and short-lived access tokens |
| Pydantic | Validation | Settings, request bodies and WebSocket messages |
| Prometheus client | Metrics | Optional `/metrics` endpoint |
| Docker Compose and GitHub Actions | Operations | Container setup and continuous integration, without automatic deployment |
| OpenCode Go | LLM endpoint | Reply suggestions and summary refinement |
| Exotel | Telephony | Pilot bridge for inbound calls |
| uv and Bun | Package management | Locked backend and frontend dependencies |
| unittest and Vitest | Testing | Backend and frontend test suites |

## Project structure

```text
EchoSaathi/
├── backend/
│   ├── server.py             # Entry point
│   ├── app/
│   │   ├── core/             # Settings, logging, security, metrics, limits,
│   │   │                     # runtime measurements, Windows timer request
│   │   ├── db/               # Tables and database engine
│   │   ├── services/         # Accounts, history, phone routes
│   │   ├── api/              # HTTP endpoints
│   │   ├── websocket/        # Live conversations
│   │   ├── integrations/     # Chat model client
│   │   └── cli.py            # Create accounts and change roles
│   ├── migrations/           # Database migrations
│   ├── stt.py, tts.py, llm.py, gnani.py, exotel.py   # Providers
│   ├── chips.py, audio.py    # Fixed phrases, audio utilities
│   ├── tests/                # Automated tests
│   ├── loadtest/             # Simultaneous-call test
│   ├── harness/              # Phone-line accuracy benchmark
│   └── .env.example
├── web/
│   └── src/
│       ├── Root.tsx          # Sign-in and page routing
│       ├── App.tsx, call/    # Conversation screen and its state
│       ├── pages/            # Sign-in, dashboard, settings
│       ├── components/       # Shared interface parts
│       ├── styles/           # Design tokens and styles
│       ├── api.ts, auth.tsx  # HTTP client and session
│       ├── ws.ts, talk.ts    # Live connection, audio capture and playback
│       ├── i18n/             # en, hi, bn and mr translations
│       └── test/
├── docs/
├── deploy/prometheus/        # Example alert rules
├── .github/workflows/ci.yml
├── Dockerfile
└── compose.yaml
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

Open `.env` and set your key. The LLM key is optional and enables contextual suggestions. Nothing else is needed for local use:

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

Open <http://localhost:8080>, create an account and select **Start listening**. Accounts are kept in a local SQLite file, `backend/data/echosaathi.db`.

**Using the backend machine's own microphone and speaker.** This mode hears a whole room, so it needs the `operator` role. Change the role, then reload the page:

```bash
uv run python -m app.cli set-role you@example.com operator
```

**Without accounts.** For one person on one computer, set `AUTH_REQUIRED=0`. The server is then reachable from that computer only and uses its microphone by default; open <http://localhost:8080/?mode=talk> to use the browser's.

```bash
# macOS or Linux
AUTH_REQUIRED=0 uv run python server.py
```

```powershell
# Windows PowerShell
$env:AUTH_REQUIRED = "0"; uv run python server.py
```

### Frontend development with hot reload

Keep the backend running, then in a second terminal:

```bash
cd web
bun run dev
```

Open <http://localhost:5173>. Vite forwards `/api` and `/ws` to the backend on port 8080.

### Using browser microphone mode on a phone

Browsers allow microphone access only over HTTPS or on `localhost`. Use an HTTPS tunnel, or serve TLS directly with a certificate the phone trusts:

```bash
uv run python server.py --tls cert.pem key.pem
```

Turn registration off with `REGISTRATION_OPEN=0` before exposing the server through a tunnel. Full instructions are in [docs/TALK-MODE.md](docs/TALK-MODE.md).

### Optional: cloned voice

From `backend/`, provide 5–30 seconds of clean speech from one person who has given consent, then restart the server:

```bash
uv run python clone_voice.py build ref.wav
```

This writes `embedding.json`. Treat that file as sensitive biometric data. Git ignores it.

## Deployment

`compose.yaml` runs the app with PostgreSQL. Set `GNANI_API_KEY` and `JWT_SECRET` in `backend/.env`, choose a `POSTGRES_PASSWORD`, then:

```bash
docker compose up --build -d
```

It listens on this machine only. [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) covers HTTPS, the first administrator, phone numbers, updates, backups and monitoring. Nothing is deployed automatically.

## Environment variables

The backend reads `backend/.env`, or `.env` in the repository root if the first file does not exist. Variables already set in the shell take precedence. Start from [`backend/.env.example`](backend/.env.example), which holds no real values; never commit the filled-in copy. The main ones:

| Variable | Purpose | Required |
|---|---|---|
| `GNANI_API_KEY` | Speech-to-text and text-to-speech | **Yes** |
| `LLM_API_KEY` | Reply suggestions and better summaries | No |
| `AUTH_REQUIRED` | `0` runs without accounts, on this machine only | No |
| `APP_ENV` | `production` turns on stricter rules and defaults | In production |
| `JWT_SECRET` | Signs sign-in tokens; at least 32 random characters | In production |
| `DATABASE_URL` | PostgreSQL address; a local SQLite file by default | In production |
| `REGISTRATION_OPEN` | Whether anyone can create an account; closed by default in production | No |
| `TRUST_PROXY` | `1` when running behind your own HTTPS proxy | Behind a proxy |
| `METRICS_TOKEN` | Enables and protects `/metrics` | No |
| `EXOTEL_WS_TOKEN` | Enables and protects the phone line | For the pilot |
| `TRANSLATION_ENABLED` | `1` lets pages ask for Hindi↔English transcript translation; off by default, see [the caveats](docs/DEPLOYMENT.md#transcript-translation) | No |

All settings and their defaults are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#settings).

## API and WebSocket reference

| Path | Purpose | Access |
|---|---|---|
| `/api/auth/*` | Register, sign in, refresh and sign out | Public, rate-limited |
| `/api/me`, `/api/conversations`, `/api/phone-calls` | Your settings, history and phone calls | Signed-in user |
| `/api/ws-ticket` | Single-use ticket for opening the WebSocket | Signed-in user |
| `/api/admin/*` | Users, phone routes and per-minute metrics history (`/api/admin/metrics`) | Administrator |
| `/ws` | Live conversation; `?mode=talk` uses the browser's audio | Ticket or access token |
| `/exotel/ws` | Exotel media stream | `EXOTEL_WS_TOKEN` |
| `/healthz`, `/readyz` | Health checks | Public |
| `/metrics` | Prometheus metrics | `METRICS_TOKEN` |

Example messages from one turn (illustrative values):

```json
{"type": "transcript", "text": "Tomorrow at 10 a.m. is free.", "lang": "en-IN", "latency_ms": 120}
{"type": "suggest", "chips": ["I'll be there at 10 a.m.", "Please repeat that.", "A little slower, please."], "lang": "en-IN"}
{"type": "reply", "text": "I'll be there at 10 a.m."}
{"type": "speak", "text": "I'll be there at 10 a.m.", "ttfa_ms": 800, "cached": false, "lang": "en-IN"}
```

Optional transcript translation, only after the page sends `set_translation` and only on a server with `TRANSLATION_ENABLED=1` (illustrative values):

```json
{"type": "set_translation", "enabled": true, "target": "en"}
{"type": "translation_state", "enabled": true, "target": "en"}
{"type": "transcript", "id": 7, "text": "कल 10 बजे आइए", "lang": "hi-IN", "latency_ms": 130}
{"type": "translation", "line_id": 7, "status": "ok", "text": "Come tomorrow at 10", "source_lang": "hi", "target_lang": "en", "cached": false, "reason": null}
```

Details: [HTTP API](docs/API.md), [WebSocket guide](docs/WEBSOCKET.md), [message table](docs/ARCHITECTURE.md#websocket-protocol) and [phone bridge](docs/EXOTEL-BRIDGE.md).

## Testing

No API key is needed. Providers are replaced by local stand-ins.

```bash
cd backend
uv run python -m unittest discover -s tests -t .
```

```bash
cd web
bun run lint
bun run test
bun run build
```

**Latest verified run**, 22 December 2026, Windows 11 with Python 3.14.10:

| Suite | Result |
|---|---|
| Backend | 755 tests: 750 passed, 5 skipped (the live API test, three PostgreSQL-only tests, and one check that runs only on platforms other than Windows); 93% of statements covered, excluding manual tools and the load test. On SQLite. `ruff check`, `ruff format --check` and `mypy` were clean |
| Frontend | 98 tests passed (`bun run test`). Lint and build were not run again for this update; `web/` has no changes since the last commit |

The platform suite (263 tests at the time) passed on PostgreSQL 17.12 in phase 4 of the upgrade, with none skipped. Later changes, including the server's startup and shutdown in `app/main.py`, have been tested on SQLite only.

A load test with 50 simultaneous simulated calls on one development machine had no errors. It excludes real provider delays. Methods, figures and what was **not** tested, including real provider and phone calls since the latest changes, are in [docs/TESTING.md](docs/TESTING.md).

## Performance under load

Measured on 22 December 2026 on one Windows 11 development machine with the load test in [`backend/loadtest/`](backend/loadtest): 25 simulated browser-microphone calls with history and the language-model stand-in on, and every provider replaced by a local stand-in. The run reports are in [docs/reports/phase-7/](docs/reports/phase-7/README.md); the per-second data and the diagnostic scripts are not. None of this predicts behaviour with real providers, real networks or other machines.

| Finding | Status |
|---|---|
| **Speech cache.** Storing a clip used to list and sort the whole cache folder, which slowed the server until audio fell behind. The cache now keeps an in-memory index | Two 10-minute runs: audio kept pace (100%), no frames dropped, no transcript markers lost, memory 123–130 MB and 21–22 threads throughout. The cache reached 152 MB, so **the 200 MB eviction and the ten-minute rescan were not exercised under load**; they are covered by unit tests only |
| **Audio forwarding on Windows.** Each browser-microphone call forwards one 32 ms frame every 32 ms. On Windows, without a finer timer, the server wakes on a 15.6 ms grid, about 8.5 ms late on average, and forwarding then falls slowly behind: in two 3-minute runs it reached 97.6–98.5% of real time, with transcripts about 2.1–2.2 seconds late (median) | Reproduced twice |
| **1 ms timer request (Windows only).** The server now asks Windows for 1 ms timer resolution while it runs. Before the server made this request itself, two 3-minute runs made the same request through a load-test switch: wake-ups were 0.6 ms late (median), forwarding kept pace and transcripts arrived in 27–29 ms (median). It costs about 3 percentage points of one CPU core more, and battery on a laptop | **Inconclusive.** In two later runs the same evening, one with the server's own request and one with the test switch, Windows honoured the request for only about 30 seconds per run. Those runs kept 99.7–100% of real time, but transcripts were 156–204 ms late (median) and the backlog grew. Why Windows stopped honouring it has not been established |
| **Linux** | Not measured at 25 calls since these changes. The production container runs Linux, where the timer request does nothing |

How the timer request starts and stops is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md#audio-forwarding-and-the-windows-timer); what to watch in operation is in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md#windows-and-linux).

## Translation evaluation

[`backend/harness/translation_eval.py`](backend/harness/translation_eval.py) scores Hindi↔English translations offline with chrF, BLEU and checks for lost numbers and names, wrong script, copied or empty output and odd length. The set has 105 sentences per direction (version 0.2.0). **Its reference translations were drafted with an AI assistant and have not been reviewed by native speakers**, so no quality result exists yet: only the control runs (the references themselves score 100; untranslated output is flagged on every line) and a synthetic load benchmark have been run. [`translation_review.py`](backend/harness/translation_review.py) imports native speakers' reviews; the review status is computed from those records, never set by hand. Instructions for reviewers: [REVIEWING.md](backend/harness/data/translation/REVIEWING.md). Evaluating the real provider uses credits and needs `--allow-live`; it has not been run. Details: [docs/TESTING.md](docs/TESTING.md#translation-evaluation).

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

## Privacy, sign-in and security

**Sign-in.**

- Accounts are on by default (`AUTH_REQUIRED=1`). Passwords are hashed with Argon2id. Access tokens are short-lived and stay in page memory; refresh tokens are in an `HttpOnly` cookie, stored hashed and replaced on each use.
- There are three roles. Only operators and administrators can use the server's own microphone.
- With `AUTH_REQUIRED=0` there are no accounts, and the server listens on this computer only.
- The WebSocket requires sign-in, checks the page's origin, and limits size, rate and duration.

**Privacy.**

- History is off until a user turns it on. Even then, only transcripts, summaries and phone call records are saved; audio is never saved.
- Users can reach only their own conversations and phone calls, and can delete them.
- Caller numbers are masked to the last four digits. Logs exclude conversation text and credentials.
- Audio and reply text are sent to Gnani, and transcript text to the LLM provider when it is configured. Tell the other person they are being transcribed.

**Translation.**

- Transcript translation is off on the server unless `TRANSLATION_ENABLED=1`. Even then, each user switches it on for their own call.
- The translation is shown under the original words, which are never changed. Its text goes to the configured model provider.
- Its quality has not been reviewed, and the provider's data-handling terms have not been checked.

[docs/SECURITY.md](docs/SECURITY.md) explains the design and its known gaps, such as no password reset. The project has not had an independent security review.

## Current limitations

- **Production readiness has not been established.** The app has not run in production, and no performance level is guaranteed.
- **Not proven with real traffic.** The latest changes were tested with stand-in providers, not with real Gnani, LLM or Exotel services.
- **Audio timing on Windows is not settled.** Without the 1 ms timer, browser-microphone audio falls behind at 25 calls. The timer request helped in two runs and was ignored by Windows after about 30 seconds in two later ones. See [Performance under load](#performance-under-load).
- **Load results are narrow.** They come from one Windows development machine with stand-in providers. Linux has not been measured at 25 calls since the latest changes. The speech cache's 200 MB eviction has not been exercised under load.
- **A long stall leaves lasting delay.** If audio forwarding falls more than 0.5 seconds behind, it resumes instead of catching up. The queued audio then reaches speech recognition up to 4 seconds late until the queue empties or overflows.
- **No interruption.** The microphone is muted during replies, and overlapping speech is not separated.
- **Final transcripts only.** Text appears after the speaker pauses.
- **A lost page connection starts a new conversation on the server.** The page reconnects and keeps its text on screen, but the new summary covers only what follows.
- **One process.** Do not run several copies behind one address. Restarting ends calls in progress.
- **Telephony is a pilot.** Inbound only, and the user must have the app open.
- **No password reset or email verification**, and no administration screen: accounts and phone routes are managed by command line and API.
- **Cloned voice** works for Hindi replies only and is not used on phone calls.
- **Device coverage.** Not tested on a physical phone, in Safari or Firefox, or with a screen reader.
- **Translations** of the newer Hindi, Bengali and Marathi screens need review by native speakers.
- **Transcript translation is unreviewed.** Hindi↔English, off on the server by default; when an operator turns it on, each user can switch it on in **Call options** and sees the translation under the original words. Its quality has not been checked by native speakers or measured against reviewed reference translations (the offline evaluation exists but its references are unreviewed), it has not been tried against the real model provider, and the provider's data-handling terms have not been verified.

## Future improvements

These follow from the limitations above. None of them is implemented.

- **Audio timing:**
  - Establish why Windows stopped honouring the timer request, and whether the server can keep it.
  - Measure Linux at 25 calls.
  - Decide whether forwarding should catch up after a long stall.
- **Real-world trials:** test with the real providers, physical phones, Safari, Firefox and a screen reader.
- **Translation:** have native speakers review the transcript translations and the newer interface translations.
- **Accounts:** add password reset, email verification and an administration screen.
- **Conversation:** add echo cancellation so a reply can be interrupted.
- **Scaling:** share call state so more than one server process can run.

## Further documentation

| Document | Contents |
|---|---|
| [Architecture](docs/ARCHITECTURE.md) | Modules, data, audio paths, protocol and failure modes |
| [HTTP API](docs/API.md) | Endpoints, errors and rate limits |
| [WebSocket guide](docs/WEBSOCKET.md) | Connecting, reliability, limits and close codes |
| [Security](docs/SECURITY.md) | Protections, data flows and known gaps |
| [Deployment](docs/DEPLOYMENT.md) | Containers, settings, backups and monitoring |
| [Frontend](docs/FRONTEND.md) | Design system, screens, accessibility results and gaps |
| [Testing](docs/TESTING.md) | Commands, coverage and load test results |
| [Phase 7 load-test reports](docs/reports/phase-7/README.md) | The original reports behind [Performance under load](#performance-under-load) |
| [Technical audit](docs/TECHNICAL_AUDIT.md) | The state of the project before the upgrade |
| [Implementation report](docs/IMPLEMENTATION_REPORT.md) | What changed, and what remains |
| [Design decisions](docs/DECISIONS.md) | Choices, alternatives and consequences |
| [Browser microphone mode](docs/TALK-MODE.md) | Setup, measurements and troubleshooting |
| [Exotel bridge](docs/EXOTEL-BRIDGE.md) | Telephony setup and what was verified |
| [Gnani API notes](docs/API-NOTES.md) | Observed provider behaviour |
| [LLM notes](docs/LLM-NOTES.md) | Prompts, latency and limitations |

## Contributing

1. Fork the repository and create a focused branch.
2. Make your change, and add or update tests for any change in behaviour.
3. Run the checks in [docs/TESTING.md](docs/TESTING.md#run-everything). CI runs the same ones.
4. If you change a WebSocket message, update both `web/src/types.ts` and `docs/ARCHITECTURE.md`.
5. Open a pull request describing the change and how you tested it.

Never commit API keys, phone numbers, call recordings or voice embeddings.

## Maintainer

**Divya Bharti** · [@divya234-hue](https://github.com/divya234-hue)
