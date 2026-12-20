# HTTP API

Served by the backend at the same address as the web app. Request and response
bodies are JSON. The WebSocket is described in [WEBSOCKET.md](WEBSOCKET.md).

With `AUTH_REQUIRED=0` there are no accounts, and only `/healthz`, `/readyz`,
`/metrics` and `/api/config` are useful; account endpoints answer `404` with
the code `accounts_disabled`.

## Authentication

1. `register` or `login` returns a short-lived **access token** (15 minutes by
   default) and sets a **refresh cookie** that scripts cannot read.
2. Send the access token as `Authorization: Bearer <token>`.
3. When it expires, call `refresh`. Each refresh cookie works once and is
   replaced.

`refresh` and `logout` use the cookie, so they also require the header
`X-Requested-With: echosaathi`. Register, login, refresh and logout requests that carry an `Origin`
from another site are refused.

```bash
curl -c jar -H 'Content-Type: application/json' \
  -d '{"email":"you@example.com","password":"a long passphrase"}' \
  http://localhost:8080/api/auth/login

curl -b jar -c jar -X POST -H 'X-Requested-With: echosaathi' \
  http://localhost:8080/api/auth/refresh
```

## Endpoints

### Sign-in

| Method and path | Body | Success | Notes |
|---|---|---|---|
| `POST /api/auth/register` | `email`, `password` (10–128 characters) | `201` session | `403` when registration is closed |
| `POST /api/auth/login` | `email`, `password` | `200` session | Same error for an unknown email and a wrong password |
| `POST /api/auth/refresh` | none | `200` session | Cookie and CSRF header required |
| `POST /api/auth/logout` | none | `204` | Ends this session and closes its pages |
| `POST /api/auth/logout-all` | none | `204` | Access token required; ends every session |

A session response:

```json
{
  "access_token": "<token>",
  "expires_in": 900,
  "user": {
    "id": "<uuid>",
    "email": "you@example.com",
    "role": "user",
    "save_history": false,
    "created_at": "2026-12-20T10:00:00Z"
  }
}
```

### Your account (access token required)

| Method and path | Body or query | Success |
|---|---|---|
| `GET /api/me` | none | `200` user |
| `PATCH /api/me` | `save_history`: true or false | `200` user |
| `DELETE /api/me` | `password` | `204`; deletes the account and all its data |
| `POST /api/ws-ticket` | none | `200` `{"ticket": "..."}`, valid once for 30 seconds |
| `GET /api/conversations` | `limit` (1–100, default 20), `offset`, and the filters below | `200` page of conversations, newest first |
| `GET /api/conversations/{id}` | none | `200` conversation with `messages` |
| `DELETE /api/conversations/{id}` | none | `204` |
| `GET /api/phone-calls` | `limit`, `offset` | `200` page of phone calls, caller number masked. New calls are added only while `save_history` is on |

Filters for `/api/conversations`, all optional and combined:

| Filter | Meaning |
|---|---|
| `q` | Up to 100 characters, found anywhere in the summary or in what was said. Upper and lower case are treated alike (for non-Latin alphabets, only on PostgreSQL) |
| `from` | Conversations that started at or after this moment |
| `to` | Conversations that started before this moment |

`from` and `to` are ISO 8601 times with a time zone, such as
`2026-03-10T00:00:00+05:30`; encode `+` as `%2B` in a URL. `total` counts the
matches. A time without a zone, `from` not before `to`, or an unknown parameter
returns `422`.

Pages have the form `{"items": [...], "total": 0, "limit": 20, "offset": 0}`.
Another user's conversation returns `404`, the same as one that does not exist.

### Administration (role `admin`)

| Method and path | Body | Success |
|---|---|---|
| `GET /api/admin/users` | none (`limit`, `offset`) | `200` page of users |
| `PATCH /api/admin/users/{id}` | `role` (`user`, `operator`, `admin`) and/or `is_active` | `200` user; their open pages are closed |
| `GET /api/admin/phone-routes` | none | `200` `{"items": [...]}` |
| `PUT /api/admin/phone-routes/{number}` | `user_id` | `200` route |
| `DELETE /api/admin/phone-routes/{number}` | none | `204` |

Administrators cannot change their own role or status, so the last one cannot be
locked out by accident. There is no administration screen.

### Operations

| Method and path | Purpose |
|---|---|
| `GET /healthz` | The process is running |
| `GET /readyz` | The database is reachable; `503` if not. Providers are not checked, because that costs credits |
| `GET /metrics` | Prometheus metrics. `404` unless `METRICS_TOKEN` is set; then requires it as a bearer token |
| `GET /api/config` | Whether sign-in is required and registration is open |

## Errors

```json
{"error": {"code": "invalid_credentials", "message": "Incorrect email or password.", "request_id": "..."}}
```

`code` is stable and `message` is safe to show. The same `request_id` is in the
`X-Request-ID` response header and the server log.

| Status | Codes |
|---|---|
| `401` | `unauthorized`, `invalid_credentials`, `token_expired`, `invalid_token`, `session_expired`, `not_signed_in`, `invalid_ticket` |
| `403` | `forbidden`, `csrf`, `origin_not_allowed`, `host_not_allowed`, `registration_closed`, `wrong_password` |
| `404` | `not_found`, `accounts_disabled` |
| `409` | `email_taken`, `self_change` |
| `415` | `invalid_content_type` |
| `422` | `validation_failed`, `invalid_email`, `invalid_number` |
| `429` | `rate_limited`, with a `Retry-After` header |
| `500` | `internal_error` |

Unknown body fields are rejected, and bodies are limited to 64 KB.

## Rate limits

| Action | Limit |
|---|---|
| Any `/api/` request | 300 per minute per address |
| Register | 10 per hour per address |
| Log in | 20 per minute per address, and 5 per minute per address and email |
| Refresh | 60 per minute per address |
| WebSocket ticket | 30 per minute per user |
| Delete account | 5 per 5 minutes per user |

Counters are held in memory and reset when the server restarts.
