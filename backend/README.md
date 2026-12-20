# EchoSaathi backend

Python 3.12+ and asyncio. Serves the web app, accounts and history, and runs live
conversations between the page or a phone call and the speech providers.

```bash
cd backend
cp .env.example .env                      # add your GNANI_API_KEY
uv sync
uv run python server.py                   # http://localhost:8080
AUTH_REQUIRED=0 uv run python server.py   # no accounts, this computer only
```

On Windows PowerShell, set the variable first: `$env:AUTH_REQUIRED = "0"`.

| Path | Job |
|---|---|
| `server.py` | entry point: configuration, logging, TLS |
| `app/` | the application: `core`, `db`, `services`, `api`, `websocket`, `integrations` |
| `app/cli.py` | create an account or change a role |
| `migrations/` | database schema changes (Alembic) |
| `stt.py` | microphone or the page's 1024-byte frames → Prisma v3.0 streaming, with reconnection |
| `tts.py` | text → Timbre v3.0 → speaker, page or phone; cached by hash |
| `llm.py` | suggested replies and summaries: prompts and parsing |
| `exotel.py` | phone pilot: Exotel AgentStream, routing to the owner's page, hangup |
| `chips.py` | fixed "please repeat" and "a little slower" phrases by language |
| `audio.py` | 1024-byte frame maths, G.711 µ-law |
| `gnani.py` | Gnani HTTP client with retries |
| `tests/` | unit tests; `tests/platform/` runs the whole app with stand-in providers |
| `loadtest/` | many simultaneous calls against stand-in providers |
| `harness/` | phone-line accuracy: degrade clean audio and measure word error rate |
| `probe.py`, `stream_mic.py`, `test_stream_file.py`, `talk_replay.py`, `clone_voice.py` | manual tools that call the real Gnani API and use credits |

Module boundaries are in [ARCHITECTURE.md](../docs/ARCHITECTURE.md), settings in
[DEPLOYMENT.md](../docs/DEPLOYMENT.md#settings) and test commands in
[TESTING.md](../docs/TESTING.md).

## Changing the database

Edit `app/db/models.py`, then create and review a migration:

```bash
uv run alembic revision --autogenerate -m "describe the change"
uv run alembic upgrade head
uv run alembic check
```

SQLite is migrated when the server starts. PostgreSQL is migrated as a deployment
step.

## Measuring phone-line accuracy

```fish
uv run python -m harness.cli            # 8 clips, 10/5/0 dB SNR sweep
uv run python -m harness.cli --levels 15,10 -n 10
uv run python -m harness.cli --rebuild  # ignore the transcript cache
```

Writes `harness_report.md` (the table) and `harness_report.json`. Every clip is
synthesised from known text, so the reference is exact; transcripts and audio
are cached by hash, so re-runs of the same level cost nothing.

| module | job |
|---|---|
| `degrade.py` | band-limit → 8 kHz → noise → µ-law round trip (pure numpy) |
| `wer.py` | Indic normalisation (nukta, candrabindu, digits), WER and CER |
| `corpus.py` | reference clips via TTS, cached |
| `cli.py` | the sweep, the table, the report |

Measured on 8 clips, `hi-IN`: 0.0% clean, 3.6% at 10 dB SNR, 27.8% at 5 dB,
93.5% at 0 dB. That last number is the point — at 0 dB the system should ask
for a repeat, not invent words.

A second corpus, `bn-IN` (ten sentences), is measured with
`uv run python -m harness.cli --lang bn-IN` and writes
`harness_report_bn-IN.md`. Its reference is **provisional**: no native speaker
has checked the Bengali sentences (#12), and `wer.normalize` folds Devanagari
only (D-015), so the Bengali number is not comparable with the Hindi one.


## Two facts that cost an evening

1. **Frame size is exact.** The STT socket takes raw PCM s16le mono in frames of
   *exactly* 1024 bytes — 512 samples, i.e. 32 ms at 16 kHz — at real-time cadence.
2. **Prisma v3.0 is opt-in.** Without `model=prisma-v3.0` you silently get v2.5.
   The `3` in `/stt/v3` is the URL version, not the model version.

Also: TTS intermittently returns `500` on perfectly valid input — `gnani.py` retries it.
