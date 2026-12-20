# Implementation report

Upgrade of EchoSaathi from a prototype to a multi-user application, completed
20 December 2026. The starting point is commit `37fe62d`.

**In short:** every serious finding of the [audit](TECHNICAL_AUDIT.md) that could
be fixed in code has been. The application is ready for a supervised trial, not
for unattended production, mainly because nothing here has been tried with real
providers, real phone calls or physical devices since the changes.

**Update, 20 December 2026:** the history page became a dashboard with search and
date filters ([section 13](#13-dashboard-update)), and phone call records now follow
the history setting ([section 14](#14-call-record-privacy)). The web app was then
redesigned ([section 15](#15-frontend-upgrade)). Sections 1–12 describe
the first upgrade, and their figures are from that time.

## 1. Original architecture and problems

One Python process served the page, held the live call and called the providers.
It had no accounts, database, monitoring, CI or container. The main problems:

| Problem | Evidence |
|---|---|
| Anyone who could reach the port could listen to the server's microphone and spend credits; other websites could connect too | Reproduced |
| A phone call appeared on whichever page had opened last | Code |
| Audio reached the speech provider at 85.5% of real time, so transcripts fell 2.2 s behind in 15 s | Measured |
| A failed speech connection was invisible: the page said it was listening | Reproduced |
| One malformed message ended the connection with an error | Reproduced |

The full list, S1–S9 and R1–R10, is in the audit.

## 2. Changes implemented

| Area | Change | Audit items |
|---|---|---|
| Structure | `server.py` became a small entry point; routes, call state, services, database and settings are separate modules in `backend/app/` | Debt |
| WebSocket | Validated messages, size and rate limits, send timeouts, tracked background work, defined close codes | S4, R3, R5, R6 |
| Speech recognition | Pacing by absolute deadlines, reconnection, honest `ready` and `failed` states, bounded queue | R1, R2, R9 |
| Speech synthesis | Shorter timeouts, cancellation, size-limited cache with atomic writes | R7 |
| Language model | Replaceable provider interface, overall deadline, one retry, circuit breaker | R10 |
| Phone line | Calls reach the number's owner; validation, timeouts, and a recorded end reason | S3, S7, R8 |
| Web app | Reconnects and resumes listening; shows connection problems and offers a retry | R4 |

## 3. New features

- Accounts with three roles, short sessions, sign-out everywhere and account deletion
- Conversation history, off until the user turns it on, with deletion
- Sign-in, history and settings screens in English, Hindi, Bengali and Marathi
- Phone numbers assigned to users, through an administrator API
- Health checks, Prometheus metrics and structured logs
- Container image, Compose setup, CI workflow and load test

Existing features were kept: both microphone modes, suggestions, summaries, voice
cloning, phone-line simulation and the Exotel pilot. The original single-user
behaviour is available with `AUTH_REQUIRED=0`.

**Changed behaviour to know about.** Sign-in is now on by default. Ordinary users
get the browser's microphone; the server's microphone needs the `operator` role.

## 4. Files

77 files were added and 49 changed, compared with `37fe62d`.

| Location | New | Changed |
|---|---|---|
| `backend/app/` | Application package | |
| `backend/migrations/`, `alembic.ini` | Database migrations | |
| `backend/tests/platform/`, `backend/loadtest/` | Integration tests and load test | Existing tests point at the new modules |
| `backend/` | | `server.py`, `stt.py`, `tts.py`, `llm.py`, `gnani.py`, `exotel.py`, `talk_replay.py`, dependencies |
| `web/src/` | `Root`, `api`, `auth`, `router`, `errorText`, `pages/`, `AccountMenu`, `Sheet`, `test/` | `App`, `ws`, `talk`, `types`, translations, styles |
| Root | `Dockerfile`, `compose.yaml`, `.dockerignore`, `.github/workflows/ci.yml` | `.gitignore`, `README.md` |
| `docs/` | This report, audit, security, API, WebSocket, deployment, testing | Architecture, decisions, phone and talk-mode guides |

`git diff --stat 37fe62d` lists every file.

## 5. Database and migrations

There was no database before. One migration, `0001_initial_schema`, creates
`users`, `refresh_tokens`, `conversations`, `messages`, `phone_calls` and
`phone_routes`. All user data is deleted with the user. SQLite is used and migrated
automatically in development; production requires PostgreSQL, migrated as a
deployment step. No data needed to be moved.

## 6. Security improvements

- Argon2id passwords; short-lived access tokens; rotating, hashed refresh tokens
  with reuse detection
- Single-use WebSocket tickets, origin checks and cross-site request protection
- Data limited to its owner, with tests for access across users
- Rate limits, message limits and browser security headers
- Masked phone numbers; no conversation text or credentials in logs
- Secrets, databases and recordings kept out of Git and the container image
- No secrets found in Git history and no known vulnerable dependencies

Details and gaps are in [SECURITY.md](SECURITY.md).

## 7. Test results and coverage

| | Before | After |
|---|---|---|
| Backend tests | 235 | 326 (325 passed, 1 live test skipped) |
| Frontend tests | 0 | 23 passed |
| Statement coverage | 63% | 90%, now excluding manual tools |
| Lint and type checks | None; 64 lint findings | Clean |

Testing also found problems in the upgrade itself, all fixed: a race on Linux when
writing a summary, sign-in blocked through the Vite development server, and
unknown API addresses not answered in JSON. The first CI run on GitHub failed on a
missing documentation row, now added. The corrected workflow has not run on
GitHub yet. See [TESTING.md](TESTING.md#results).

## 8. Performance measurements

| Measurement | Before | After |
|---|---|---|
| Audio pace over 15 s | 85.5% of real time | 99.8% |
| Audio waiting after 15 s | 2,208 ms | 64 ms |

With 50 simulated calls on one development machine, audio kept 99.9% of real time,
transcripts were delivered in 48 ms (median), all 50 calls recovered from a
provider drop and there were no errors. These figures exclude real provider
delays; the method is in [TESTING.md](TESTING.md#load-test). Real end-to-end
delay was not measured.

## 9. Incomplete features

- Email verification, password reset and multi-factor sign-in
- An administration screen; phone routes and roles use the API or command line
- Resuming the same conversation after a page reconnects or the server restarts
- Interrupting a reply while it plays, and partial transcripts
- Automatic expiry of saved history
- Retrying speech recognition during a phone call after all reconnections fail
- Dashboards, alerts and automatic deployment
- Outbound phone calls

## 10. Manual configuration required

1. Provide `GNANI_API_KEY`, and optionally `LLM_API_KEY`.
2. For production, set `JWT_SECRET` and `POSTGRES_PASSWORD`, and put an HTTPS
   proxy in front. Follow [DEPLOYMENT.md](DEPLOYMENT.md).
3. Create the first administrator from the command line.
4. For phone calls, configure Exotel and its settings, then assign each number to
   a user.
5. Set up backups, log collection and alerts.
6. Add a license file. Without one, others have no right to use the code.

## 11. Remaining production risks

| Risk | What to do |
|---|---|
| Real Gnani, LLM and Exotel services not tried since the changes | Supervised trial first; keep a person available |
| No physical phone, Safari, Firefox or screen reader tested | Test on the devices your users have |
| One process: a restart ends every call, and capacity is limited to one machine | Update outside busy hours; check provider account limits |
| Forgotten passwords cannot be recovered | Add password reset before opening registration |
| Speech providers receive conversations | Review consent, privacy law and provider agreements |
| Hindi, Bengali and Marathi wording of the new screens is unreviewed | Native-speaker review |
| Speech recognition is still given the project's former names as hint words, in `stt.py` | Choose new ones and compare accuracy with real audio |
| No independent security review; proxy and backup examples untested | Review and rehearse before launch |

People may rely on this application to communicate. It should not be their only way
to reach emergency services.

## 12. Recommended next steps

1. Push these changes and confirm that CI passes.
2. Run the live API test, then a full conversation with real keys.
3. Test on an Android phone and an iPhone over HTTPS.
4. Make supervised phone calls, including two users with different numbers.
5. Add email verification and password reset.
6. Have the translations and the privacy wording reviewed.
7. Replace the screenshots, which still show the former product name.
8. Decide whether conversations must survive a reconnection before planning for
   more than one process.

## 13. Dashboard update

**What was added**

- A responsive dashboard at `#/dashboard`: date, duration, type and summary of
  each saved conversation, with a page for reading the whole of it. Old
  `#/history` links still work.
- Search in summaries and everything said, and filtering by date
- Ten conversations per page, loaded one page at a time
- Deletion from the list or the conversation, after a confirmation
- Loading, empty, no-match and error states, with a retry
- Keyboard and screen-reader support: labelled fields, announced results, and
  focus that follows page changes and deletions

**What changed on the server.** `GET /api/conversations` accepts `q`, `from` and
`to`. No new tables, migration, setting or dependency was needed. One privacy gap
was closed: a late improvement to a saved summary was still written if the user had
turned history off in the meantime.

**Tests.** Ten backend and fourteen frontend tests were added. All passed, with the
platform tests also run on PostgreSQL. Results and the browser check are in [TESTING.md](TESTING.md#results).

**Limits**

- Duration runs from opening the page or starting a new call until the end, as on
  the existing summary card. It can include time before anyone spoke.
- Search has no text index and does not correct spelling.
- Phone call records were still kept when history was off. Section 14 changes this.
- No export, bulk deletion or automatic expiry.
- Not tested with a real screen reader, on a physical phone, or in Safari or
  Firefox. The new Hindi, Bengali and Marathi wording needs native review.

## 14. Call record privacy

**Decision.** When a user has history off, no new phone call record is stored
either. The existing setting controls both, and there is no new one.

| Case | Behaviour |
|---|---|
| History off when the call ends, including for new accounts | Nothing is stored |
| History on when the call ends | The call is stored for the number's owner |
| Setting changed during a call | The value when the call ends decides, as for conversations |
| Late work, such as a slow hangup or a closed page | The setting is read in the same transaction as the write, so nothing is stored after it is turned off |
| Records saved earlier | Kept, and still visible to their owner |
| Account deleted, even during a call | All records are deleted and none is added |

**Changes.** The check is inside `HistoryService.record_phone_call`, the only place
that writes call records. The `carrier.live` log event no longer includes the last
digits of the caller's number. The Settings and Dashboard text in all four languages
now says that the setting covers phone calls. There is no migration, and no existing
data was changed.

**Outbound calls.** EchoSaathi cannot place calls, so only inbound calls could be
tested from start to finish. The rule does not depend on direction, and a test
covers the shared save step that an outbound feature would have to use.

**Effect to know about.** History is off for new accounts, so their calls now leave
no record in EchoSaathi. Operators who need a full call log should use Exotel's.

**Tests.** Eleven backend integration tests were added. Nine of them failed before the
change. All 347 backend tests (one skipped) and all 37 frontend tests pass; see
[TESTING.md](TESTING.md#results).

## 15. Frontend upgrade

The audit, plan, design system and detailed results are in [FRONTEND.md](FRONTEND.md).
The server, its API and the dependencies did not change.

| Phase | Completed |
|---|---|
| 1 Audit | 27 findings and a plan, written before any change |
| 2 Design system | Shared sizes, colours and components; layouts from 320 px up |
| 3 Dashboard | Navigation, account menu, date shortcuts, page numbers, clearer empty and error states, translated delete dialog |
| 4 Live call | Follows new words; status of every reply with "Say again"; marked connection gaps; microphone level and pause; two columns on wide screens |
| 5 Sign-in | Errors beside their fields, "Show password", language and theme before sign-in |
| 6 Accessibility | Visible focus, high contrast, 200% text, names for screen readers |
| 7 Quality | 10 tests added and existing ones updated for the new screens |

**Moved, not removed.** The phone-line and cloned-voice switches are now under "Call
options" during a call.

**Tests.** All 47 frontend and 347 backend tests (one skipped) pass, and types, lint
and the production build are clean. 96 axe-core scans across languages, themes and
sizes found no violations.

**Not done.** Password reset has no screen, because the server does not support it.
The app has not been tried on a physical phone, in Safari or Firefox, with a screen
reader or with real providers. New translations need native review.
