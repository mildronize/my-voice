# my-voice

An embeddable voice service. A web page drops in a widget; speech becomes a **draft**. With a
consumer plugin it also holds a spoken conversation with an agent behind the page: say "send",
and the draft goes to the agent; its reply is rewritten for the ear and read back.

| mode | what happens | needs |
|---|---|---|
| `dictate` | speech is appended to the draft | speech models |
| `talk-through` | `claude` tidies the draft and reads it back | + `claude` CLI |
| `converse` | as above, plus sending to a target and speaking its replies | + a consumer plugin |

The wire contract (config, plugin tools, webhook, REST, WebSocket, widget) is
[docs/contract.md](docs/contract.md).

## Requirements

- Python 3.12 or newer, [uv](https://docs.astral.sh/uv/), Node 22 to build the widget.
- About 2 GB of RAM for the two models. No ffmpeg.
- For `talk-through` and `converse`: a logged-in `claude` CLI.

## Install

```bash
uv sync --extra speech            # CPU torch and the two engines; plain `uv sync` runs the tests
(cd widget && npm ci && npm run build)   # writes src/my_voice/static/my-voice.js
```

### Models

Models are not part of this repository and keep their own licences.

| engine | model | licence |
|---|---|---|
| `poopeyasr` | [paxalabs/paxa-poopeyasr-50m](https://huggingface.co/paxalabs/paxa-poopeyasr-50m) (gated: accept the terms, then `hf auth login`) | CC BY-SA |
| `wayu` | [wayu-ai/wayu-paxa-tts-edge](https://huggingface.co/wayu-ai/wayu-paxa-tts-edge) | CC BY-NC (**non-commercial**) |

`model` in the config is a local folder or a Hugging Face id. The first run with TTS may also
fetch language data through `kokoro`/`pythainlp`, so it needs network access once.

## Configure and run

```bash
cp config.example.toml my-voice.toml     # edit it
(umask 077; python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > typ-fleet.key)
uv run my-voice --config my-voice.toml
curl -s http://127.0.0.1:8765/v1/health  # {"ok":true,...,"engines_loaded":{"stt":"poopeyasr","tts":"wayu"}}
```

Run exactly one process: sessions are ordered by in-process locks, and each process holds the models.

### Memory

With no setting, the server's memory grows as it speaks. In one run it was still rising at 4.1 GiB after
about 260 rounds (one round is one spoken sentence and one transcription). Give its container or service a
**memory limit and a restart policy**.

An optional setting, **off by default**, asks glibc for fewer memory arenas. Set it in the environment the
server starts with (`docker run -e`, or `Environment=` in a systemd unit):

```bash
MALLOC_ARENA_MAX=2
```

It saves some memory and is not a limit. Measured on CPU with 3 cores, 100 rounds, **one run** each:

| | memory after 100 rounds | text to speech, median per sentence |
|---|---|---|
| no setting | 2.29 GiB | 3.09 s |
| `MALLOC_ARENA_MAX=2` | 2.09 GiB | 2.96 s |

Memory differs a lot between runs: other runs with no setting were at 2.6 to 3.7 GiB after 100 rounds, so
the saving in this one pair says little about its size.

## Embed

Your backend (which holds the API key; the browser never sees it) opens a session:

```bash
curl -s https://voice.example/v1/sessions -H "Authorization: Bearer $KEY" \
  -H 'Content-Type: application/json' \
  -d '{"owner":"alice","target":"ship:crew","mode":"dictate"}'
```

Your page gives the widget the session id and the 15-minute token:

```html
<script type="module" src="https://voice.example/widget/my-voice.js"></script>
<my-voice-widget endpoint="https://voice.example" session-id="…" token="…" mode="dictate"></my-voice-widget>
<script>
  const w = document.querySelector("my-voice-widget");
  w.getToken = async () => (await fetch("/my/new-voice-token", { method: "POST" })).text();
  w.addEventListener("draft-final", (e) => (textarea.value = e.detail.text));
  w.addEventListener("voice-error", (e) => console.warn(e.detail.message));
</script>
```

The page's origin must be in `cors_origins`. A page with a Content-Security-Policy needs the
voice server in `script-src` and `connect-src`, `blob:` for the audio worklet (`script-src` or
`worker-src`) and `media-src blob:`, and must allow inline styles in the widget's shadow root.

## Security notes

- A plugin decides which tools `claude` gets in `converse` mode (nothing by default, never in
  the other modes). A target's reply is untrusted text that the same `claude` conversation reads.
  my-voice only ever takes words from that turn: it cannot send or change a draft. It cannot
  stop a model from using a tool the plugin granted, so grant read-only tools.
- `claude` and plugin processes run without any `TYP_*`, `CLAUDECODE`, `CLAUDE_CODE_*` or
  `CLAUDE_CONFIG_DIR` variable from the server's environment.
- Retention purges my-voice's database. The `claude` CLI keeps its own transcripts of the
  conversations (under its config directory) on its own schedule.
- Audio is never stored.

## Develop

```bash
uv run pytest                      # fake engines, fake claude, fake plugin: no models, no tokens
(cd widget && npm test && npm run build)
```

## Licence

MIT, for the code. See above for the models.
