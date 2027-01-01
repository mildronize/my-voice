# my-voice contract v1 (locked for VCE-1)

Source of product decisions: the my-voice design (D1-D24). This file fixes the
technical shapes the design leaves open. Change it first, then the code.

## 1. Repo layout

```
src/my_voice/   app, config, auth, store, retention, events, ws,
                engines/ (base, stt_poopeyasr, tts_wayu, fake)
                drivers/claude_code.py   plugins/ (manifest, mcp_client)
widget/         Vite library build -> single ES module `my-voice.js`
tests/          docs/   config.example.toml   LICENSE (MIT)
```
Python >= 3.12, FastAPI, one uvicorn worker. Models are never in git.
`engine = "fake"` STT and TTS engines exist so tests need no models.

## 2. Server config (`my-voice.toml`, path from `--config`)

```toml
[server]
listen = [ { host = "127.0.0.1", port = 8765 },
           { host = "172.23.0.1", port = 8766 } ]   # each may add tls_cert / tls_key
cors_origins = ["https://console.example"]          # also the WebSocket Origin allowlist
data_dir = "~/.local/share/my-voice"
[stt]
engine = "poopeyasr"  # | "fake"
model = "/path/or/hf-id"
device = "cpu"
options = { weights = "fp32" }
[tts]
engine = "wayu"       # | "fake"
model = "/path/or/hf-id"
device = "cpu"
default_voice = "f_elderly_low"
options = {}          # threads = 2; chunk = "sentence" (default) | "whitespace" | "off",
                      # max_chars = 200, first_chars = 80 (speech is cut into chunks, section 6),
                      # pause_ms = 0 (0..5000, silence between chunks of one text, section 6),
                      # join_silence_ms = 220 (0..2000, the voice's own silence at a join; server only)
[retention]
sent_days = 7
unsent_days = 2
[driver.claude-code]
model = "sonnet"      # optional
[[consumers]]
name = "typ-fleet"
api_key_file = "/path (0600)"
manifest = "/path/typ-fleet.toml"
```

Plugin manifest:

```toml
name = "typ-fleet"
contract = "1"
webhook_secret_file = "/path (0600)"
[mcp]
command = ["fleet", "plugin", "voice", "--config", "/path/voice-plugin.toml"]
env = {}
```

## 3. Plugin MCP tools (called by my-voice, stdio JSON-RPC, standard MCP)

Each result is one text content item holding JSON. Failure is `isError: true`
with a human-readable message.

| tool | arguments | result |
|---|---|---|
| `resolve_runner` | `provider, profile?, target, owner` | `{command: [argv...], env: {}, profile_used, tools?: {mcp_config?: object, allowed_tools?: [string], disallowed_tools?: [string]}}` |
| `deliver` | `target, text, owner, session_id, ref` | `{ref, held?}` (echoes the given ref; `held: true` as in section 8) |
| `context` | `target` | `{system_prompt, boost: [string]}` |

- `target` is `"<ship>:<crew>"`, opaque to my-voice.
- `ref` is minted by my-voice, matches `^[A-Za-z0-9][A-Za-z0-9._:/-]{0,63}$`, form `mv-<uuid hex>`.
- No secret ever appears in `mcp_config` or on a command line: pass paths to 0600 files.
- operator-voice's own tools never include `deliver`. Only my-voice sends.

## 4. Events webhook

`POST /v1/events`, JSON:

```json
{"type":"reply_done","ref":"mv-...","target":"ship:crew","source":"hook","text":"raw reply or null","status":null}
```
`source`: `hook` | `status`. `status`: `null` | `idle` | `stopped`.
An optional `undelivered: true` (section 8) says the message never reached its target, which is gone.

Headers: `X-MyVoice-Consumer: typ-fleet`, `X-MyVoice-Timestamp: <unix seconds>`,
`X-MyVoice-Signature: sha256=<hex HMAC-SHA256(secret, timestamp + "." + raw body)>`.
The secret is the file content with surrounding whitespace trimmed.
Reject skew over 300 s, bad signature, unknown consumer (401). The first accepted
event per `ref` wins; later ones return 200 and do nothing. Unknown `ref`: 404.
Test vector: secret `test-secret`, timestamp `1700000000`, body
`{"type":"reply_done","ref":"mv-test-1"}` gives
`d6a271386e4911a71cf5b853d868fdb472621654f9d17b88def3d92e889dbc90`.

## 5. REST

| method path | auth | body -> result |
|---|---|---|
| `POST /v1/sessions` | consumer API key (Bearer) | `{owner, target, provider?="claude-code", profile?, mode?="dictate", alias?, account_id?}` -> `{session, token, expires_at}`. Resumes the active session for `owner+consumer+target` |
| `GET /v1/sessions/{id}` | widget token | `{session, draft, turns}` |
| `POST /v1/sessions/{id}/send` | widget token | `{ref, draft_version}` (Converse only) |
| `POST /v1/sessions/{id}/final` | widget token | `{text}` (Dictate / Talk-through) |
| `POST /v1/tts` | widget token | `{text, voice?, speed?}` -> `audio/wav` |
| `GET /v1/engines`, `GET /v1/voices` | widget token or API key | engine and voice lists |
| `POST /v1/events` | HMAC | section 4 |
| `GET /v1/health` | none | `{ok, version, engines_loaded}` |
| `GET /widget/my-voice.js` | none (CORS `*` not needed: classic cross-origin module load uses cors_origins) | the bundle |

Widget token: random, stored hashed, TTL 15 min, bound to one session
(`owner+consumer+target`). Refresh = the host calls `POST /v1/sessions` again.
The API key never reaches a browser.

## 6. WebSocket `/v1/sessions/{id}/stream`

First message from client: `{"type":"auth","token":"..."}`. Close 4401 on failure,
4403 on a disallowed Origin.

Client -> server (JSON text unless noted):
`utterance_start`; binary frames = PCM s16le 16 kHz mono; `utterance_end`;
`set_mode {mode}`; `set_voice {voice?, speed?, tts_enabled?, pause_ms?}` (`pause_ms` a whole number
0..5000; out of range is an `error`).

Server -> client:
- `ready {session, draft, turns}`; `session.voice_settings` holds the stored `voice`, `speed`, `tts_enabled` and `pause_ms`
  (only those that were set), so a browser with no settings of its own shows what the session will do
- `partial {text}` live STT; `user_final {text}`
- `draft {version, text}`
- `say {text, kind: "voice"|"reply"|"notice"}` then, if TTS is on, `speech {id, kind, total, pause_ms, join_silence_ms, ref?}`
  and `total` messages `audio {id, kind, total, pause_ms, join_silence_ms, ref?, seq, last, wav_b64, sample_rate}`. The text is cut into
  `total` chunks (`[tts] options.chunk`); each chunk's `audio` is sent as soon as it is synthesized, so
  chunk 0 can play while chunk 1 is made. `id` is one per spoken text, `seq` counts from 0 and `last` is
  true on the final chunk. `speech` comes before any of its chunks, so a client can show "preparing
  1 of N". A session's texts never interleave: all of one text's chunks go out before the next text's
  `speech`. `ref` is the reply's ref on speech of a target reply (`kind: "reply"`, or the notice
  spoken for a reply with no usable text). If the client leaves or TTS is turned off mid-text, the
  remaining chunks are not sent, so `last` may never arrive. `POST /v1/tts` still returns the whole text.
  `pause_ms` is the session's `set_voice` value, else `[tts] options.pause_ms`. `join_silence_ms` is
  `[tts] options.join_silence_ms` (server config only): the silence the voice already leaves at a join,
  the end of one chunk plus the start of the next (wayu `f_elderly_low` measured 197-248 ms, hence the
  default 220). The widget's player waits `pause_ms - join_silence_ms` (at least 0) after chunk n stops
  playing, and starts chunk n+1 of the same `id` when that wait is over AND chunk n+1 has arrived: the
  wait overlaps synthesis and is never added to it (pause 2 s, chunk ready 3 s after: it plays at 3 s).
  When `join_silence_ms` matches the voice's built-in silence, the listener hears about `pause_ms`
  between chunks; a pause no longer than `join_silence_ms` plays the next chunk at once (the listener
  hears only the built-in silence). The audio is not trimmed or measured. A missing `join_silence_ms`
  counts as 0. No pause after `last` or before a different text. Stopping, barge-in, the user starting
  to talk and read-aloud off cancel a pause in progress.
- `state {state, mode, profile_used}`
- `sent {ref, draft_version}`
- `reply {ref, raw, spoken, source}`
- `final {text}` (widget raises `draft-final`)
- `error {message}`

Mode behaviour:
- A draft made in `talk-through` does not go on into another mode, where it would be sent without having been
  shown: leaving `talk-through` with a draft closes it as `final` does, and `final {text}` comes before the new
  `state`. If a turn is under way, the change happens when it has ended. A `mode` given to `POST /v1/sessions`
  that leaves `talk-through` with a draft is applied once a connection is there to be told. Other changes
  (`converse` or `dictate` to any mode) keep the draft open.
- `dictate`: each utterance's text is appended to the draft. No LLM, no TTS, no plugin.
- `talk-through`: operator-voice refines the draft and reads it back: `say` is the draft as it now reads,
  spoken naturally, or for a draft over about 200 characters only the part that changed, saying that it is
  only that part. `converse` keeps a short `say`. TTS on by default, can be turned off; the user saying
  "done/send it" yields `final`.
- `converse`: as above, and the user saying "send" (or pressing Send) calls `deliver`. TTS on by default (D19).

## 7. operator-voice protocol (claude-code driver)

One persistent `claude -p --input-format stream-json --output-format stream-json
--include-partial-messages --verbose --strict-mcp-config --setting-sources ""
--system-prompt <base + plugin fragment>` per session; `--session-id` first,
`--resume` after a restart. A conversation
started under another text of the base prompt is not resumed (the model would copy its earlier answers):
the next start is a new one, while the draft, turns and settings stay. `--tools ""` always (no built-ins unless the plugin's
`allowed_tools` names them), plus `--mcp-config` / `--allowedTools` /
`--disallowedTools` from `tools`. Environment: my-voice's own minus every `TYP_*`,
`CLAUDECODE`, `CLAUDE_CODE_*`, `CLAUDE_CONFIG_DIR`, then plus the runner `env`.

Reply JSON: `{"say": "...", "draft": "...", "send": false, "final": false, "autosend": "hold"}`.
- `autosend` is `"arm"` or `"hold"`: may an auto-send countdown start after this turn (11.5). The
  model decides. Only the exact string `"arm"` allows one; a missing, unknown or wrongly typed value
  means hold. It never sends by itself.
- `say` first, so TTS can start before the draft finishes.
- `send` is honoured only on a turn whose input is the user's own speech, in
  `converse`. Only the model's `send`, the Send button and an auto-send countdown (11.5) send: no
  words are matched to send. Unreadable model output never sends. On a reply-rewrite turn `send`, `final`, `draft` and `autosend` are ignored:
  a crew reply is untrusted text and must not be able to send or edit a draft.
- A reply-rewrite turn is given the raw reply marked as data and returns `say` only.
  `say` speaks as the target, in the first person, without narrating. The turn also carries
  `voice_gender` (the session's TTS voice, when the engine knows it) so the politeness particle
  matches the voice; a short plain reply is kept almost word for word.

A send the target holds for later (section 8) is delivered as far as this protocol goes: `sent` is
published and the draft is closed. The spoken notice is "ส่งแล้ว รอ crew ว่างอยู่ค่ะ" in place of
"ส่งแล้วค่ะ". The reply is spoken when it comes, however late, and the session is not purged while a
ref has no reply.

A reply that arrives while the user is drafting is appended as turns and never
changes the draft (D12). State: `awaiting_reply` while any sent ref that is not held has no reply.
A held send does not make the session wait: the microphone stays open, the user can compose and send
something else, and the held reply is spoken when it comes.
A `reply_done` with no text produces a spoken notice that the crew stopped or
went idle without a readable reply. With
`"undelivered": true` (section 8) the notice is "ข้อความยังไม่ถึง crew ค่ะ ปลายทางไม่อยู่แล้ว"
instead. Only the exact value `true` counts.

## 8. typ-fleet side

All files are optional; absent file = feature off, behaviour unchanged.

`~/.typ-fleet/ship/voice.toml` (shipd):
```toml
consumer = "typ-fleet"
webhook_url = "http://172.23.0.1:8766/v1/events"
webhook_secret_file = "/path (0600)"
client_id = "operator-voice"     # OAuth client whose verified token is labelled `operator-voice`
idle_fallback_secs = 20
```
`~/.typ-fleet/fleet/voice.toml` (`fleet ui`):
```toml
api_url = "http://172.23.0.1:8766"      # server to server
public_url = "https://voice.example"    # what the browser loads and connects to
api_key_file = "/path (0600)"
```
`voice-plugin.toml` (the plugin, on the my-voice host):
```toml
default_profile = "claude-auto"
profiles_config = "~/.typ-fleet/ship/config.toml"   # optional, default shown
[ships]                       # name -> url; fleet registry is the fallback
"uat-ship" = "http://127.0.0.1:14250"
[auth]                        # omit when the ship has auth off
issuer = "https://sso.example"
audience = "..."
client_id = "operator-voice"
client_secret_file = "/path (0600)"
[context]
boost = ["extra", "words"]
```

Ledger identity (D6): when auth is on, shipd labels a send `operator-voice` only
from the verified token (`client_id`), never from a caller's `from`; any other
caller claiming `from: operator-voice` has it stripped. Auth off (dev): the
requested `from` is accepted.

Reply detection (shipd): a send labelled `operator-voice` carrying a `ref` opens a
pending watch for that crew and makes sure the crew's Stop hook is installed.
A Stop fires the webhook with `last_assistant_message`, but not for a turn that
ended before the delivered message reached the crew. Fallback `source:"status"`
when the crew stops, or stays idle for `idle_fallback_secs` with no Stop.
Watches survive a shipd restart. Delivery retries 3 times.
`deliver` fails loudly if the crew is not running (no silent inbox-only send).

Held sends: when the crew is in focus mode, shipd keeps the message and answers `held`, also for a
crew that is not running. `deliver` then returns `{"ref": ..., "held": true}`; otherwise the field is
absent, and an older plugin never sends it. The reply watch of a held message waits without a time
limit, with no `status` report, and becomes active when the message is let in or the focus is
released. A crew that is only stopped can still be let in, so its watch keeps waiting. If the crew is
retired, or the maid dismissed, while the message is held, the watch ends with one `reply_done`:
`source: "status"`, `status: "stopped"`, no text, and the added field `"undelivered": true`. The
status is one an older my-voice accepts; it ignores the field.

Two messages with different refs are both kept, even with the same text, unless the re-send is
urgent. When two merge, a new ref replaces the old one.

Fleet UI routes (bearer auth required whenever auth is on, `owner` = verified `sub`):
- `GET /v1/voice` -> `{enabled, endpoint}`
- `POST /v1/voice/session {ship, crew, profile?, mode?}` -> `{session_id, token, expires_at, endpoint}`

Widget embed: `<script type="module" src="{endpoint}/widget/my-voice.js">`, element
`<my-voice-widget endpoint session-id token mode>`, optional async property
`getToken()` for refresh, DOM events `draft-final {detail:{text}}` and
`voice-error {detail:{message}}`.

## 9. Clarifications recorded by the my-voice builder (VCE-1)

Additive: nothing in sections 1-8 changes. These fill shapes left open above.

REST and WebSocket shapes:
- `session`: `{id, owner, consumer, target, mode, state, provider, profile, alias, account_id, created_at, updated_at}`.
  The session id the fleet UI returns as `session_id` is `session.id`.
- `draft`: `{version, text}`, or `null` when there is no open draft. `turn`: `{kind, text, ts, draft_version, engine}`.
- `expires_at`, `created_at`, `updated_at`, `ts` are integer unix seconds.
- `POST .../send` and `.../final` take no request body; `{ref, draft_version}` and `{text}` are the responses.
  The same result is also pushed as WS `sent` / `final`; the widget raises `draft-final` from the WS message only.
- Errors: `{"detail": "..."}`. 401 bad/expired credential, 403 token of another session, 404, 409 wrong mode
  or nothing to send, 502 plugin failure.
- WS: a request with no `Origin` header (not a browser) is not refused by the Origin check; the token still applies.
  `state` is the last message of every utterance turn.
- `health.engines_loaded`: `{stt: <engine>|null, tts: <engine>|null}`.
  `/v1/engines`: `{stt: {engine, model, capabilities}, tts: {...}}`.
  `/v1/voices`: `{default, voices: [{id, label, language, gender, engine}]}`.
- Widget `getToken()` resolves to the new token string (`{token}` is also accepted).

Behaviour:
- The plugin process gets the same stripped environment as `claude` (section 7), plus the manifest `env`.
- `consumers[].manifest` is optional; without it a consumer has no `converse` mode.
- `resolve_runner` `tools` are applied in `converse` only. `talk-through` uses the runner command, env and
  `profile_used`, with no tools (design section 3: talk-through uses no plugin tools). `dictate` calls no plugin tool.
- `final` consumes the draft: the next utterance starts a new one. It is not "sent", so the unsent retention applies.
- A reply that arrives while the session is in `dictate` is stored and pushed with `spoken: null` (no LLM, no TTS).

## 10. As built on the typ-fleet side (VCE-1), where it differs from section 8

- With auth on, the `fleet ui` voice routes also require the token's `client_id` to be
  `TYP_AUTH_CONSOLE_CLIENT_ID` (403 otherwise).
- The Stop hook shipd installs posts to its own route, `/v1/crew/{name}/voice-stop`:
  loopback only, and with auth on the caller must be that crew's process.
- The console sets no `mode` attribute on the widget; the user picks the mode in the widget.
- `getToken()` in the console returns `{token, session_id}`.
- A profile that exists but is not `claude-code` also falls back to `default_profile`.

## 11. Headless widget API (VCE-1 v3, slice 3)

The host (the Console) draws the voice UI itself; the widget keeps the WebSocket, the mic, the VAD
and the player and reports what they do. Product decisions: clara's v3 design, approved by Mild
(the Console draws the UI; no transcript box in the widget; interrupt-by-speaking off by default).
Additive: without `headless` the old UI keeps working.

### 11.1 Element

`<my-voice-widget headless endpoint session-id token>`. With `headless` the element shows nothing
(`display: none`) and has no controls; everything goes through the methods and events below. The
other attributes, `getToken()` and reconnection are as in sections 8 and 9. The events in 11.3 are
also raised without `headless`.

### 11.2 Methods

All return at once (`voices()` returns a promise). A refused call raises `voice-error` and changes nothing.

| method | what it does |
|---|---|
| `setMode(mode)` | `set_mode`; the session remembers it (per crew). |
| `talk()` | Push-to-talk toggle: first call opens the mic and starts an utterance, the second ends it. Allowed while `waiting` (an explicit act leaves waiting). Refused (`not-owner`) on an observer. |
| `setHandsfree(on)` | Opens / closes the mic under VAD control. Does not save the preference (use `setVoice({handsfree})`). |
| `stopSpeaking()` | State F "Stop": stops playback; the rest of that text is not played. Raises `not-spoken` reason `interrupted`. The server keeps synthesizing it, so the cache can complete. |
| `readInstead()` | State E "Read it instead": as `stopSpeaking`, and sends `speech_cancel {id}` so the server stops synthesizing that text. Reason `read-instead`. |
| `stopWaiting()` | State D "Stop waiting": the widget leaves `waiting` and listens again. The server is not told; the reply, when it comes, is still shown and spoken. |
| `cancelAutosend()` | Sends `autosend_cancel`; `voice-autosend-cancel` follows if a countdown was running. |
| `send()` / `final()` | `POST .../send` / `.../final`, as the old buttons. |
| `replay({id?, text})` | Plays the cached audio of `id` if all its chunks are cached, else synthesizes `text` with `POST /v1/tts` using the session's voice and speed. Plays even with read-aloud off (an explicit act). Refused (`not-owner`) on an observer. |
| `takeover()` | "Use it here": sends `claim`. |
| `setVoice(partial)` | Any of `voice, speed, tts_enabled, pause_ms, barge, handsfree, autosend, autosend_ms`. Sent as `set_voice`; `voice-settings` with `saved: true` follows only when the server confirms. |
| `voices()` | `GET /v1/voices` -> `{default, voices}`. |

### 11.3 Events

`CustomEvent`, `bubbles: true, composed: true`, data in `detail`.

| event | detail | when |
|---|---|---|
| `voice-status` | `{state, ...}` (11.4) | every change of status |
| `voice-partial` | `{text}` | live STT words |
| `voice-user-final` | `{text}` | the utterance's final text |
| `voice-draft` | `{version, text}` | the draft changed, and again when the mode becomes `converse` (also on a new connection) with a draft open, so that nothing is sent that the host has not shown |
| `draft-final` | `{text}` | unchanged (section 8) |
| `voice-autosend` | `{in_ms, draft_version}` | a countdown to sending the draft started (11.5) |
| `voice-autosend-cancel` | `{reason}` | it stopped without sending: `speech`, `draft`, `tap` |
| `voice-sent` | `{ref, draft_version}` | the draft was delivered |
| `voice-reply` | `{ref, raw, spoken, id?}` | a crew reply; `id` is the speech id of `spoken` (for `replay`), absent when nothing is spoken |
| `voice-mode` | `{mode, profile_used}` | once after the first server `state` of each connection, then whenever a `state` carries a different `mode` or `profile_used` (`null` until the assistant has run). The session's remembered mode, known while idle |
| `voice-settings` | `{settings, saved}` | `saved: false` once after connecting (what the session has); `saved: true` only after the server confirmed a `set_voice`. `settings` is the effective set: `{voice, speed, tts_enabled, pause_ms, barge, handsfree, autosend, autosend_ms}` |
| `voice-error` | `{code, message}` | codes below; `message` is human-readable |

`voice-error` codes: `mic-blocked` (permission denied), `mic-unavailable` (no device or other mic
failure), `disconnected` (lost the connection after retries), `unreachable` (never connected),
`token-expired` (4401 and no fresh token), `tts-failed`, `not-owner`, `setting-rejected` (the server
refused a `set_voice` value; nothing was saved), `origin-refused` (4403), `server` (any other server
`error`).

### 11.4 Status

One status at a time; `n` and `total` count chunks, `n` is 1-based.

| state | extra fields | meaning |
|---|---|---|
| `idle` | | connected, nothing happening, mic off |
| `listening` | `mode, handsfree` | mic on: the user is talking (push-to-talk or VAD heard speech) or hands-free is waiting for speech |
| `waiting` | | an utterance or a send is being handled, or a sent message awaits the crew's reply (server `awaiting_reply`), and `stopWaiting()` was not called. Hands-free ignores mic frames completely while waiting |
| `preparing` | `id, n, total, kind, ref?` | `speech` arrived and its chunk `n` has not started playing yet |
| `speaking` | `id, n, total, kind, ref?` | chunk `n` of `total` is playing (also during the pause after it) |
| `not-spoken` | `id, kind, reason, ref?` | audio of text `id` was set aside; `reason`: `interrupted`, `read-instead`, `tts-off`, `failed`, `other-tab`. Stays until anything else happens; if something else is already going on, the next status follows at once |
| `other-tab` | | another connection of this session is the voice owner (11.5) |
| `error` | `code, message` | voice cannot work: `disconnected` (also while reconnecting), `unreachable`, `token-expired`, `origin-refused`, `mic-blocked`, `mic-unavailable` |

Precedence when several hold: `error` > `other-tab` > `listening` (the user is talking) > `speaking`
> `preparing` > `waiting` > `not-spoken` > `listening` (hands-free, nobody talking) > `idle`.

For a reply that is not spoken because read-aloud is off or this tab is not the owner, `not-spoken`
is raised with the reply's `id` and reason `tts-off` / `other-tab`. `failed`: the server reported
`tts-failed` for that text, or a chunk could not be played.

Kept audio: every text's chunks are kept in memory keyed by `id`, last 10 texts, oldest evicted
first; the cache is lost on page reload. `replay` of a text with all chunks cached plays them
without a request.

### 11.5 Server additions (WebSocket, section 6)

Client -> server:
- `set_voice` also takes `barge` (bool, default false) and `handsfree` (bool, default false), stored
  in the session's voice settings (one session = owner+consumer+target, so per crew). A value of the
  wrong type or out of range: `error {code: "setting-rejected", message}` and nothing of that message
  is saved. `tts_enabled` must be a bool.
- `speech_cancel {id}`: stop synthesizing the remaining chunks of that text, and only that text.
  An unknown or finished `id` is ignored.
- `claim`: this connection becomes the voice owner.
- `set_voice` also takes `autosend` (bool, default false) and `autosend_ms` (whole number 500..5000,
  default 1500), stored like `barge`.
- `autosend_cancel`: stop the countdown that is running, if any.

Server -> client:
- `voice_settings {voice_settings, saved}`: the effective settings (stored values over the defaults:
  `voice` = `[tts] default_voice`, `speed` 1.0, `tts_enabled` true, `pause_ms` from config, `barge`
  false, `handsfree` false). Sent with `saved: false` after `ready` and its `state`, and to every connection
  of the session with `saved: true` after a `set_voice` was stored. `ready.session.voice_settings`
  is unchanged (only what was set).
- `speech` also carries `text`, the whole text being spoken.
- `reply` also carries `id` when `spoken` is not null: the id its `speech` will use.
- `autosend {in_ms, draft_version}`: `converse` with `autosend` on: the draft will be sent in `in_ms`,
  which is what is left of the read-back plus `autosend_ms`. When it ends, the server sends the draft
  as for a spoken "send" (`sent`, notice, `state`).
- `autosend_cancel {reason}`: the countdown stopped and nothing was sent. `reason`: `speech` (the user
  started to speak), `draft` (the draft changed or was sent another way), `tap` (the client asked,
  `autosend` or `converse` was turned off, or the voice owner left or changed).
- `voice_owner {owner}`: sent to each connection after that first `voice_settings`, and again whenever it changes.
- `error` may carry `code`: `not-owner`, `tts-failed` (also carries the speech `id`), `setting-rejected`.
  Without `code` it is as before.

Voice owner, one per session: the first connection is the owner. Later connections are observers:
they receive every text message (`draft`, `say`, `reply`, `state`, `sent`, `final`, ...) but no
`speech` / `audio`, and their `utterance_start` gets `error {code: "not-owner"}` (their binary frames
are ignored). `claim` makes the caller the owner; the previous owner gets `voice_owner {owner:false}`
and drops any utterance in progress; the widget stops its mic and player. When the owner
disconnects, the oldest remaining connection becomes the owner and is told `voice_owner {owner:true}`.
A text being spoken when ownership moves: its remaining chunks go to the new owner.

Auto-send. A countdown starts after a user turn that leaves a non-empty draft and whose answer says
`"autosend": "arm"` (section 7), unless the user has already started another utterance, the turn
sent, or the user's utterance holds back (below). Words can only stop a countdown, never start one:
the hold-back rule wins over `"arm"`. A reply never starts one.

Each delivered send is logged as one line, `sent ref=<ref> cause=<cause>`, where the cause is
`model`, `button` or `countdown`. The line has no text, draft or target.

A crew reply never stops a countdown, and the draft is never sent over a reply. When a countdown
ends while a reply is still being rewritten, or while the server's estimate says the reply (or any
other speech) is still being read aloud, nothing is sent: once the reply is handled, a new
`autosend {in_ms, draft_version}` starts again from what is left of the read-back plus the full
`autosend_ms`. This repeats for each reply that overlaps a countdown's end, and the draft is sent
once, when a countdown ends with no reply in the way. The new countdown is cancelled like any
other (speech, a cancel word or hold-back, a tap, Send, a draft change, leaving `converse`).

After the user speaks over a countdown, an utterance that is only a cancel word ("ยกเลิก", "เดี๋ยว",
"cancel", "wait") or only a hold-back ("อย่าเพิ่งส่ง", "ยังไม่ส่ง", "ไม่ต้องส่ง", "อย่าเพิ่ง", "ยังก่อน",
"don't send it yet", "not yet", "not now", "hold on"; with politeness particles, เลย/ก่อน, and a
leading เดี๋ยว/ยัง/wait/no/please) is left out of the draft, is not given to the assistant and starts
no countdown. Any other utterance is processed as usual.

An utterance holds back when it says not to send anywhere in it: a Thai อย่า/ยัง/ไม่/ห้าม, optionally
with เพิ่ง/พึ่ง/ต้อง/ได้/ไม่, right before ส่ง; English don't/do not/never/not + send; or "not yet".
The assistant may still change the draft, but no countdown starts after that turn. "อย่าลืมส่ง"
(don't forget to send) does not hold back. A hold-back never sends; the cancel `reason` stays
`speech`.
