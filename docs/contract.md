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
| `deliver` | `target, text, owner, session_id, ref` | `{ref}` (echoes the given ref) |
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
- `dictate`: each utterance's text is appended to the draft. No LLM, no TTS, no plugin.
- `talk-through`: operator-voice refines the draft and reads it back; TTS on by default, can be turned off; the user saying "done/send it" yields `final`.
- `converse`: as above, and the user saying "send" (or pressing Send) calls `deliver`. TTS on by default (D19).

## 7. operator-voice protocol (claude-code driver)

One persistent `claude -p --input-format stream-json --output-format stream-json
--include-partial-messages --verbose --strict-mcp-config --setting-sources ""
--system-prompt <base + plugin fragment>` per session; `--session-id` first,
`--resume` after a restart. `--tools ""` always (no built-ins unless the plugin's
`allowed_tools` names them), plus `--mcp-config` / `--allowedTools` /
`--disallowedTools` from `tools`. Environment: my-voice's own minus every `TYP_*`,
`CLAUDECODE`, `CLAUDE_CODE_*`, `CLAUDE_CONFIG_DIR`, then plus the runner `env`.

Reply JSON: `{"say": "...", "draft": "...", "send": false, "final": false}`.
- `say` first, so TTS can start before the draft finishes.
- `send` is honoured only on a turn whose input is the user's own speech, in
  `converse`. On a reply-rewrite turn `send`, `final` and `draft` are ignored:
  a crew reply is untrusted text and must not be able to send or edit a draft.
- A reply-rewrite turn is given the raw reply marked as data and returns `say` only.

A reply that arrives while the user is drafting is appended as turns and never
changes the draft (D12). State: `awaiting_reply` while any sent ref has no reply.
A `reply_done` with no text produces a spoken notice that the crew stopped or
went idle without a readable reply.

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
