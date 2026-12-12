# Upgrading to the headless widget (VCE-1 v3)

What a running deployment needs when it moves to this version. Paths and hosts are deployment
specific and are not kept here.

## What changes

1. Server: new WebSocket messages `voice_settings`, `voice_owner`, `speech_cancel`, `claim`;
   `speech.text`; `reply.id`; `error.code`; `barge` and `handsfree` voice settings; one voice owner
   per session (contract section 11). Needs a server restart.
2. Widget: the `headless` attribute, methods and events (contract section 11), interrupt-by-speaking
   off by default, the mic ignored while a reply is awaited, pre-roll of at least 300 ms. Needs a
   widget rebuild into `src/my_voice/static/my-voice.js`.
3. Config: nothing must be set. `[tts] options` gains `chunk` (default `"sentence"`), `max_chars`
   (200), `first_chars` (80), `pause_ms` (0) and `join_silence_ms` (220); with `options = {}` the
   defaults apply, so speech is chunked by sentence after the upgrade.
4. Database: no migration. `barge` and `handsfree` live in the existing `sessions.voice_settings`
   JSON column; `{}` reads as the defaults. An older server ignores the extra keys, so a rollback
   needs no database change.
5. Compatibility: deploy the server and the widget together. A new widget against an old server
   never gets `voice_settings` / `voice_owner` (settings never show as saved). An old widget against
   a new server works, except that a second tab of the same session gets no audio (by design).
   Interrupt-by-speaking is off in the old (non-headless) widget too, unless the browser chose it.

## Steps

```sh
git status --short                      # the checkout the server runs from must be clean
cp src/my_voice/static/my-voice.js <backup dir>/my-voice.js.<old commit>   # rollback copy
cp <data_dir>/my-voice.db <backup dir>/my-voice.db.<old commit>
git checkout <new commit>
uv sync --extra speech                  # NOT plain `uv sync`: it removes torch and both engines
(cd widget && npm ci && npm test && npm run build)   # writes src/my_voice/static/my-voice.js
uv run pytest -q
# restart the server the way your deployment starts it
```

Post-check:
```sh
curl -s http://<host:port>/v1/health                              # ok: true, engines loaded
curl -s http://<host:port>/widget/my-voice.js | grep -c speech_cancel   # >= 1: new widget served
```
Then in a browser: choose a voice and speed, reload, and the choice stays (stored per session);
open the same session in a second tab, and only the first tab speaks.

Rollback: check out the old commit, restore the widget copy, restart.
