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

### Calls

| Variable | Default | Purpose |
|---|---|---|
| `WS_MAX_CONNECTIONS_PER_USER` | `3` | Open pages per user |
| `WS_MAX_SESSION_S` | `3600` | Longest page connection |
| `EXOTEL_MAX_CALLS` | `1` | Phone calls at the same time |
| `PHONE_LINE` | `0` | Start with the phone-line simulation on |
| `SUMMARY_LLM` | `1` | Let the language model improve summaries |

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

## Updating

Back up first. Migrations run before the new version starts.

```bash
git pull
docker compose up --build -d
```

Stopping or updating ends calls in progress; the server closes pages cleanly and
gives saves up to 15 seconds to finish. To return to an older version, check out
its commit and restore the backup if the update included a migration.

## Backups

```bash
docker compose exec -T database pg_dump -U echosaathi -Fc echosaathi > echosaathi.dump
docker compose exec -T database pg_restore -U echosaathi -d echosaathi --clean < echosaathi.dump
```

Try a restore before you rely on it; these commands have not been tested with this
project. Backups contain conversations, so encrypt them and limit access.

## Monitoring

- `/healthz` for liveness and `/readyz` for readiness. The image checks `/readyz`.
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
- Logs are JSON on standard output in production. Join entries by `request_id`
  or `connection_id`. No dashboards or alerts are provided.

## Scaling

**Run one copy.** Live calls, WebSocket tickets and rate limits are in that
process's memory, so a second copy behind the same address would break sign-in to
calls and phone routing. Measured capacity on one development machine is in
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
