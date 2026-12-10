export const template = `
<style>
  :host { display: block; font: 14px/1.5 system-ui, sans-serif; }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin: 6px 0; }
  button, select { font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid #8886; background: none; color: inherit; }
  button { cursor: pointer; min-width: 44px; }
  button, select { min-height: 44px; }
  button.on { background: #2a7; border-color: #2a7; color: #fff; }
  .muted, .status, .profile, .you, .notice { opacity: .7; font-size: 12px; }
  .draft, .live { white-space: pre-wrap; overflow-wrap: anywhere; }
  .draft { min-height: 3em; border: 1px solid #8886; border-radius: 8px; padding: 8px; }
  .live { min-height: 1.5em; opacity: .65; }
  .meter { height: 4px; background: #8883; border-radius: 2px; overflow: hidden; }
  .meter > div { height: 100%; width: 0; background: #2a7; }
  .log { max-height: 16em; overflow-y: auto; }
  .log > div { margin: 4px 0; overflow-wrap: anywhere; }
  .reply { border-left: 3px solid #2a7; padding-left: 8px; }
  .error { color: #d33; }
  pre { white-space: pre-wrap; overflow-wrap: anywhere; margin: 4px 0; }
  [hidden] { display: none !important; }
</style>
<div class="row">
  <select class="mode" aria-label="mode">
    <option value="dictate">Dictate</option>
    <option value="talk-through">Talk-through</option>
    <option value="converse">Converse</option>
  </select>
  <span class="status">connecting…</span>
  <span class="profile"></span>
</div>
<div class="draft" aria-label="draft"></div>
<div class="live" aria-live="polite"></div>
<div class="row">
  <button type="button" class="talk">Talk</button>
  <button type="button" class="handsfree">Hands-free</button>
  <button type="button" class="send" hidden>Send</button>
  <button type="button" class="done">Done</button>
</div>
<div class="meter"><div></div></div>
<div class="row muted">
  <label><input type="checkbox" class="barge"> interrupt by speaking</label>
  <span class="speech-out row">
    <label><input type="checkbox" class="tts" checked> read aloud</label>
    <label>voice <select class="voice"></select></label>
    <label>speed <input type="range" class="speed" min="0.6" max="1.4" step="0.05"></label>
  </span>
</div>
<div class="log"></div>
`;
