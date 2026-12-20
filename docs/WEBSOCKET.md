# WebSocket guide

How to connect to the live conversation socket and what to expect from it. The
list of every message is the protocol table in
[ARCHITECTURE.md](ARCHITECTURE.md#websocket-protocol); the typed definitions are
in [`web/src/types.ts`](../web/src/types.ts) and
[`backend/app/websocket/protocol.py`](../backend/app/websocket/protocol.py).

## Connecting

| Address | Audio |
|---|---|
| `/ws` | The server's microphone and speaker |
| `/ws?mode=talk` | The client's microphone and speaker |

The server microphone hears a whole room, so it is offered only to the `operator`
and `admin` roles (or when sign-in is off). Other users are given talk mode; read
`mode` in the `hello` message to see which one you got.

**Browsers** cannot send an `Authorization` header on a WebSocket. They ask
`POST /api/ws-ticket` for a ticket and offer two subprotocols:

```js
new WebSocket(url, ["echosaathi.v1", `ticket.${ticket}`]);
```

A ticket works once, for 30 seconds. It is not put in the URL because URLs are
often logged.

**Other clients** send `Authorization: Bearer <access token>`.

A refused connection is answered with a normal HTTP error (`401` or `403`) before
the upgrade.

## A conversation in talk mode

```mermaid
sequenceDiagram
    participant C as Client
    participant S as Server
    S->>C: hello
    C->>S: start_capture
    S->>C: capture (ready)
    loop while listening
        C->>S: binary audio, 1024 bytes
    end
    S->>C: transcript
    S->>C: suggest (optional)
    C->>S: reply
    S->>C: status (speaking)
    S->>C: audio chunks, then final
    S->>C: speak
    S->>C: status (listening)
    C->>S: end_call
    S->>C: capture (stopped)
    S->>C: summary (a better one may follow)
```

Audio is mono 16-bit little-endian PCM at 16 kHz. `capture: ready` is sent only
once the speech provider has accepted the connection.

## Reliability

| Situation | Behaviour |
|---|---|
| The speech provider drops | `stt: reconnecting`, then `ready`. Up to five retries with increasing delays; audio waits in a 4-second queue |
| It does not come back | `stt: failed`, and in talk mode `capture: error`. The user can start again |
| The client disconnects | The server releases the microphone, provider connections and any phone call. Signed-in users with history on keep what was said |
| The web app loses its connection | It reconnects with increasing delays and a new ticket. If it was listening, it starts listening again |
| A reply is sent twice | With the same `id`, it is spoken once |

After a reconnection the server starts a **new** conversation. The page keeps
what it already shows, but the earlier lines are not in the new summary.

## Limits

| Limit | Value | When exceeded |
|---|---|---|
| Message size | 64 KB | Connection closed |
| Audio frame | 8 KB | Counted as a violation |
| Audio rate | 64 frames per second, bursts of 256 | Extra frames dropped |
| Control messages | 10 per second, bursts of 40 | Closed with `1008` |
| Invalid messages | 20 per connection | Closed with `1008` |
| Reply length | 500 characters | `error` with code `invalid_message` |
| Waiting replies | 3 | `error` with code `too_many_replies` |
| Pages per user | 3 (`WS_MAX_CONNECTIONS_PER_USER`) | Oldest closed with `4409` |
| Connection length | 1 hour (`WS_MAX_SESSION_S`) | Closed with `4408`, after any phone call ends |
| Client not reading | 10 seconds | Closed with `1013` |

The server pings every 30 seconds and drops a connection that does not answer.

## Close codes

| Code | Reason | Should the client reconnect? |
|---|---|---|
| `1001` | The server is stopping | Yes, after a delay |
| `1008` | Too many or invalid messages | No |
| `1013` | The client was not reading | Yes, after a delay |
| `4401` | Signed out, disabled or permissions changed | Only after signing in again |
| `4408` | Maximum connection length | When the user asks |
| `4409` | Replaced by a newer page | No, or the two pages will replace each other |

## Error codes

`error` messages carry a stable `code` and a `message` that is safe to show:
`invalid_message`, `too_many_replies`, `tts_failed`, `no_cloned_voice`.

## Trying it without a browser

From `backend/`, with the server running, this sends a 16 kHz WAV file as if it
came from a phone. It uses real provider credits.

```bash
uv run python talk_replay.py recording.wav
```

Set `TALK_TOKEN` to an access token when sign-in is on, and `TALK_URL` to use
another server.
