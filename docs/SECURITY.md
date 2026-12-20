# Security

What EchoSaathi protects, how, and what it does not cover. The findings that led
to this design are in [TECHNICAL_AUDIT.md](TECHNICAL_AUDIT.md). This is a
description by the project, not the result of an independent security review.

## Reporting a problem

Do not put vulnerability details in a public issue. Contact the maintainer
privately first. There is no formal disclosure programme yet.

## Accounts and sessions

| Control | Implementation |
|---|---|
| Passwords | Argon2id; 10–128 characters; never logged or returned |
| Access token | Signed JWT, 15 minutes, kept in page memory only |
| Refresh token | 384 random bits in an `HttpOnly`, `SameSite=Strict` cookie limited to `/api/auth`; stored only as a hash; replaced on every use |
| Stolen refresh token | Reusing an old one ends that whole session, apart from a 10-second allowance for two tabs refreshing together |
| Signing out | Takes effect at once: every request checks the session in the database, and open pages are closed |
| Cross-site requests | `Origin` check, plus a custom header on cookie-based requests |
| Account discovery | Login gives the same answer, in similar time, for an unknown email and a wrong password. Registration does reveal that an email is taken |
| Guessing | Rate limits per address and per address and account; see [API.md](API.md#rate-limits) |

Roles are `user`, `operator` (may also use the server's microphone) and `admin`
(may also manage users and phone routes). The first administrator is created from
the command line, never through the API.

## Conversations

- Each conversation belongs to one connection and one user. Queries are always
  limited to the signed-in user, and tests check that one user cannot read,
  delete or receive another's data.
- A phone call reaches only the user who owns the dialled number. A call to a
  number nobody owns is ended, not shown to someone else.
- **Saving history is off by default**, because a transcript also holds the
  other person's words. When it is on, text, summaries and phone call records
  are stored; audio never is.
- **The setting counts at the moment of saving**, which is when a conversation or
  call ends. It is read in the same transaction as the write, so background work
  that finishes late cannot save anything after history is turned off. Turning it
  off during a call means that the call is not kept; turning it on during a call
  means that it is.
- **Turning history off deletes nothing.** Earlier conversations and call records
  stay visible to their owner. Conversations can be deleted one by one.
- **Phone call records** hold the start and end times, the carrier's call ID, the
  last four digits of the caller's number and how the call ended. They follow the
  same setting and belong to the owner of the dialled number. They can be deleted
  only with the account.
- With history off, the server still keeps anonymous call counts and writes
  technical log events, such as that a call started or ended. These hold no
  digits of the caller's number. Exotel keeps its own call records.
- Deleting an account deletes its conversations, phone call records, phone
  routes and sessions.

## WebSocket and phone line

- `/ws` requires a sign-in, through a single-use 30-second ticket, and rejects
  other websites' origins. Sizes, rates, reply length and connection time are
  limited; see [WEBSOCKET.md](WEBSOCKET.md#limits).
- `/exotel/ws` is off until `EXOTEL_WS_TOKEN` is set, and compares it in constant
  time. Identifiers from the carrier are validated before they are used in a
  request that carries credentials.
- Caller numbers are masked to the last four digits before they reach a page, the
  database or a log.

## Running without accounts

`AUTH_REQUIRED=0` is for one person on their own computer. The server then
listens on `127.0.0.1` only and refuses unexpected `Host` headers. It will not
start in production this way. If you also set `HOST=0.0.0.0`, anyone on your
network can listen and spend your provider credits.

## Secrets

- Keys are read from the environment or `backend/.env`, are used only by the
  backend and never reach the browser.
- Logs use fixed event names, not conversation text. A filter also removes
  tokens, keys and long numbers from messages that come from elsewhere.
- `.env` files, databases, certificates, recordings and voice embeddings are
  ignored by Git and excluded from the container image. CI checks the image.

**Git history.** `gitleaks` scanned all 12 commits on 20 December 2026 and found no
secrets, so no key needs to be rotated because of this repository. Earlier test
code contained one realistic phone number. It has been replaced, but it remains
in history; if it is someone's real number, consider rewriting history.

If a key is ever exposed, revoke it at the provider first, then replace it in the
environment and restart. Changing `JWT_SECRET` invalidates access tokens; signed-in
pages get new ones from their refresh cookies. To end all sessions as well, delete
the rows of the `refresh_tokens` table.

## Browser protections

Responses carry a content security policy, `X-Frame-Options: DENY`, `nosniff`, a
strict referrer policy and a permissions policy that allows only the microphone.
Production adds HSTS.

## Data sent to others

| Recipient | Data |
|---|---|
| Gnani | Speech audio and reply text |
| LLM provider, if configured | Transcript text |
| Exotel, if configured | Phone audio |
| Google Fonts | The visitor's address, when the page loads its fonts |

Tell people they are being transcribed, and check the privacy law and provider
agreements that apply to you. This project makes no compliance claim.

## Known gaps

- **No email verification or password reset.** An administrator cannot reset a
  password either. Someone who forgets it needs a new account.
- No multi-factor sign-in.
- Failed attempts to guess the phone-line token are not rate-limited. Use a long
  random value.
- The phone-line token may be part of the URL, because some Exotel consoles
  support nothing else. Keep it out of your proxy's access log.
- Conversations are not encrypted by the application. Use an encrypted disk or
  database.
- Rate limits are per process and reset on restart.
- Saved history has no automatic expiry.
- Dashboard search words are part of a request address. The server does not log
  them, but a proxy's access log may.
- Synthesised replies are cached as unencrypted audio files in `backend/cache`,
  up to 200 MB.
