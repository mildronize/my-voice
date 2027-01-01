// <my-voice-widget [headless] endpoint session-id token mode>
// Headless: no UI; the host drives it with the methods below and draws from its events
// (contract section 11). Without `headless` the old UI is shown and uses the same methods.
import { createPlayer, openMic, toPcm16, type Chunk, type Mic, type Player } from "./audio";
import { Client, type ConnectionError, type TokenSource } from "./client";
import { template } from "./template";
import { Vad, type VadEvent } from "./vad";

const SETTINGS = "my-voice-settings";
const STATES: Record<string, string> = { idle: "ready", drafting: "drafting", awaiting_reply: "waiting for the reply" };
const KEEP = 10; // texts whose audio is kept for replay

export type Settings = {
  voice?: string; speed?: number; tts_enabled?: boolean; pause_ms?: number; barge?: boolean; handsfree?: boolean;
  autosend?: boolean; autosend_ms?: number;
};
export type ErrorCode = ConnectionError | "mic-blocked" | "mic-unavailable" | "tts-failed" | "not-owner"
  | "setting-rejected" | "server";
export type Reason = "interrupted" | "read-instead" | "tts-off" | "failed" | "other-tab";
type About = { id: string; kind: string; ref?: string };
export type Status =
  | { state: "idle" }
  | { state: "listening"; mode: string; handsfree: boolean }
  | { state: "waiting" }
  | ({ state: "preparing" | "speaking"; n: number; total: number } & About)
  | ({ state: "not-spoken"; reason: Reason } & About)
  | { state: "other-tab" }
  | { state: "error"; code: ErrorCode; message: string };

/** One spoken text, kept in memory for replay. */
interface Kept extends About {
  text: string;
  total: number;
  pause: number;
  chunks: (string | undefined)[];
  started: number; // the last chunk that started playing, -1 for none
}

// Errors that stop voice from working until they are resolved: they are the status.
const BLOCKING = new Set<ErrorCode>(["origin-refused", "token-expired", "disconnected", "unreachable",
                                     "mic-blocked", "mic-unavailable"]);
const CONNECTION = new Set<ErrorCode>(["origin-refused", "token-expired", "disconnected", "unreachable"]);

export class MyVoiceWidget extends HTMLElement {
  static observedAttributes = ["endpoint", "session-id", "token", "mode"];
  // Replaceable in tests.
  static openMic = openMic;
  static createPlayer = createPlayer;

  getToken?: TokenSource;

  private root = this.attachShadow({ mode: "open" });
  private ui = document.createElement("div"); // the old UI; only attached without `headless`
  private client: Client | null = null;
  private player!: Player;
  private mic: Mic | null = null;
  private vad = new Vad();
  private handsfree = false;
  private talking = false;
  private mode = "dictate";
  private waiting = false; // an utterance was sent and its turn has not ended
  private heard = false; // ...and its user_final has arrived
  private awaiting = false; // the server says a sent message awaits the crew's reply
  private waitDismissed = false; // ...and the user chose to stop waiting for it
  private owner = true; // this connection is the session's voice owner
  private ttsOn = true;
  private heardIds = new Set<string>(); // texts with a chunk received and not finished playing
  private interrupted = new Set<string>(); // texts cut off: their later chunks are not played
  private kept = new Map<string, Kept>(); // the last KEEP texts, oldest first
  private pending: string[] = []; // texts announced to this tab and not yet finished, in order
  private playingNow: (Chunk & { id: string }) | null = null;
  private notSpoken: Status | null = null;
  private blocked: { code: ErrorCode; message: string } | null = null;
  private lastStatus = "";
  private replays = 0;
  private queued = false;
  private settings: Settings = {}; // what the user chose in this browser (old UI only)
  private stored: Settings = {}; // what the session has stored, from ready
  private effective: Settings = {}; // what the session will do, from voice_settings
  private picked: string | null = null; // the mode the user chose here, over the attribute
  private micGeneration = 0;
  private reportedMode: string | null = null; // the last voice-mode raised, reset on each ready
  private reportedFor: string | null = null;  // ...and its mode
  private draft: { version: number; text: string } | null = null; // the open draft, if the server has one

  constructor() {
    super();
    this.ui.innerHTML = template;
    try {
      this.settings = JSON.parse(localStorage.getItem(SETTINGS) ?? "{}");
    } catch {
      this.settings = {};
    }
    this.vad.bargeIn = this.settings.barge ?? false;
    this.el<HTMLInputElement>(".barge").checked = this.vad.bargeIn;
    this.el<HTMLInputElement>(".speed").value = String(this.settings.speed ?? 1);

    this.el(".talk").addEventListener("click", () => this.talk());
    this.el(".handsfree").addEventListener("click", () => this.setHandsfree(!this.handsfree));
    this.el(".send").addEventListener("click", () => this.send());
    this.el(".done").addEventListener("click", () => this.final());
    this.el<HTMLSelectElement>(".mode").addEventListener("change", (e) =>
      this.setMode((e.target as HTMLSelectElement).value));
    this.el<HTMLInputElement>(".tts").addEventListener("change", (e) => {
      const on = (e.target as HTMLInputElement).checked;
      this.remember({ tts_enabled: on });
      this.setVoice({ tts_enabled: on });
      this.setTts(on);
    });
    this.el<HTMLSelectElement>(".voice").addEventListener("change", (e) => {
      const voice = (e.target as HTMLSelectElement).value;
      this.remember({ voice });
      this.setVoice({ voice });
    });
    this.el<HTMLInputElement>(".speed").addEventListener("change", (e) => {
      const speed = Number((e.target as HTMLInputElement).value);
      this.remember({ speed });
      this.setVoice({ speed });
    });
    this.el<HTMLInputElement>(".barge").addEventListener("change", (e) => {
      this.vad.bargeIn = (e.target as HTMLInputElement).checked;
      this.remember({ barge: this.vad.bargeIn });
    });
  }

  private get headless() {
    return this.hasAttribute("headless");
  }

  connectedCallback() {
    // A host may have set getToken before the element was upgraded.
    if (Object.prototype.hasOwnProperty.call(this, "getToken")) {
      const own = this.getToken;
      delete this.getToken;
      this.getToken = own;
    }
    if (!this.headless && !this.ui.isConnected) this.root.append(this.ui);
    this.player = MyVoiceWidget.createPlayer(() => this.onIdle(), (chunk) => this.onStart(chunk));
    this.scheduleConnect();
  }

  disconnectedCallback() {
    this.client?.close();
    this.client = null;
    this.stopMic();
    this.player.stop();
  }

  attributeChangedCallback(name: string, old: string | null, value: string | null) {
    if (!this.client || old === value) return;
    if (name === "mode") {
      this.picked = null;
      if (value) this.client.send({ type: "set_mode", mode: value });
    } else this.scheduleConnect();
  }

  // ---- the host's API (contract 11.2)
  setMode(mode: string) {
    this.picked = mode;
    this.notSpoken = null;
    this.client?.send({ type: "set_mode", mode });
    this.refresh();
  }

  /** Push-to-talk: the first call starts an utterance, the second ends it. */
  talk() {
    void this.toggleTalk();
  }

  setHandsfree(on: boolean) {
    if (on !== this.handsfree) void this.toggleHandsfree();
  }

  /** F "Stop": the rest of what is being said is not played (it is kept for replay). */
  stopSpeaking() {
    this.interruptSpeech("interrupted");
    this.resume();
    this.refresh();
  }

  /** E "Read it instead": as stopSpeaking, and the server stops making the rest of that text. */
  readInstead() {
    const id = this.playingNow?.id ?? this.pending[0];
    if (!id) return;
    this.client?.send({ type: "speech_cancel", id });
    this.heardIds.add(id); // so it is cut off and reported even if no chunk has come yet
    this.interruptSpeech("read-instead");
    this.resume();
    this.refresh();
  }

  /** D "Stop waiting": listen again; the server is not told and the reply still comes. */
  stopWaiting() {
    this.waiting = false;
    if (this.awaiting) this.waitDismissed = true;
    this.resume();
    this.refresh();
  }

  /** Stops a running auto-send countdown; `voice-autosend-cancel` follows. */
  cancelAutosend() {
    this.client?.send({ type: "autosend_cancel" });
  }

  send() {
    this.notSpoken = null;
    void this.action("send");
  }

  final() {
    this.notSpoken = null;
    void this.action("final");
  }

  /** Plays the kept audio of `id` if all of it is kept, else synthesizes `text`. */
  async replay({ id, text }: { id?: string; text: string }) {
    if (!this.owner) return this.fail("not-owner", "another tab has the voice");
    this.interruptSpeech("interrupted");
    this.notSpoken = null;
    const k = id ? this.kept.get(id) : undefined;
    if (k && k.chunks.every((c) => c !== undefined)) {
      this.startText(k);
      k.chunks.forEach((wav, seq) => this.player.play(wav!, { id: k.id, seq, pause: k.pause, last: seq === k.total - 1 }));
      return this.refresh();
    }
    const entry = this.keep({ id: id ?? `replay-${++this.replays}`, text, kind: k?.kind ?? "reply", ref: k?.ref,
                              total: 1, pause: 0 });
    this.startText(entry);
    this.refresh();
    try {
      const wav = await this.client!.tts(text, this.effective.voice, this.effective.speed);
      entry.chunks[0] = wav;
      if (this.pending.includes(entry.id)) this.player.play(wav, { id: entry.id, seq: 0, last: true });
    } catch (e) {
      this.pending = this.pending.filter((x) => x !== entry.id);
      this.heardIds.delete(entry.id);
      this.noteNotSpoken(entry, "failed");
      this.fail("tts-failed", (e as Error).message);
    }
    this.refresh();
  }

  /** H "Use it here". */
  takeover() {
    this.client?.send({ type: "claim" });
  }

  /** Saved per crew; `voice-settings` with `saved: true` follows when the server has stored it. */
  setVoice(change: Settings) {
    if (!this.client?.send({ type: "set_voice", ...change })) this.fail("disconnected", "not connected to the voice server");
  }

  voices(): Promise<{ default: string; voices: any[] }> {
    if (!this.client) return Promise.reject(new Error("not connected to the voice server"));
    return this.client.rest("GET", "/v1/voices");
  }

  // Hosts set several attributes in a row: connect once, with all of them.
  private scheduleConnect() {
    if (this.queued) return;
    this.queued = true;
    const run = () => {
      this.queued = false;
      if (this.isConnected) this.connect();
    };
    if (this.client) queueMicrotask(run);
    else run();
  }

  private connect() {
    this.client?.close();
    this.client = null;
    const endpoint = this.getAttribute("endpoint");
    const sessionId = this.getAttribute("session-id");
    const token = this.getAttribute("token");
    if (!endpoint || !sessionId || !token) return;
    this.client = new Client({ endpoint, sessionId, token }, this.getToken && (() => this.getToken!()), {
      message: (m) => this.receive(m),
      error: (code, message) => this.fail(code, message),
      closed: () => {
        this.endTalk();
        this.waiting = false;
        this.text(".status", "connecting…");
        this.blocked = { code: "disconnected", message: "reconnecting…" };
        this.refresh();
      },
    });
    this.client.connect();
  }

  // ---- messages from the server
  private receive(m: any) {
    switch (m.type) {
      case "ready": {
        if (this.blocked && CONNECTION.has(this.blocked.code)) this.blocked = null;
        this.reportedMode = this.reportedFor = null; // the first state after this one is reported
        this.showMode(m.session.mode);
        this.stored = m.session.voice_settings ?? {};
        this.text(".draft", m.draft?.text ?? "");
        this.draft = m.draft?.text ? { version: m.draft.version, text: m.draft.text } : null;
        this.el(".log").replaceChildren();
        for (const t of m.turns ?? []) this.history(t);
        const wanted = this.picked ?? this.getAttribute("mode");
        if (wanted && wanted !== m.session.mode) this.client!.send({ type: "set_mode", mode: wanted });
        if (!this.headless) {
          // The old UI keeps this browser's own choices over the session's.
          const { voice, speed, tts_enabled } = this.settings;
          if (voice ?? speed ?? tts_enabled !== undefined) this.client!.send({ type: "set_voice", voice, speed, tts_enabled });
          void this.loadVoices();
        }
        this.applySettings();
        break;
      }
      case "partial":
        this.text(".live", m.text);
        this.emit("voice-partial", { text: m.text });
        break;
      case "user_final":
        this.text(".live", "");
        this.heard = true;
        if (m.text) this.line("you", m.text);
        this.emit("voice-user-final", { text: m.text });
        break;
      case "draft":
        this.text(".draft", m.text);
        this.draft = m.text ? { version: m.version, text: m.text } : null;
        this.emit("voice-draft", { version: m.version, text: m.text });
        break;
      case "say":
        if (m.kind !== "reply") this.line(m.kind === "notice" ? "notice" : "voice", m.text);
        break;
      case "speech": {
        const k = this.keep({ id: m.id, text: m.text ?? "", kind: m.kind, ref: m.ref, total: m.total, pause: m.pause_ms ?? 0 });
        if (this.owner && this.ttsOn && !this.interrupted.has(k.id) && !this.pending.includes(k.id)) {
          this.pending.push(k.id);
          this.notSpoken = null;
        }
        break;
      }
      case "audio":
        if (m.id) this.keepChunk(m);
        if (this.dropAudio(m)) break;
        if (m.id) {
          this.heardIds.add(m.id);
          if (!this.pending.includes(m.id)) this.pending.push(m.id);
        }
        this.player.play(m.wav_b64, { id: m.id, pause: m.pause_ms, last: m.last, seq: m.seq,
                                        joinSilence: m.join_silence_ms });
        if (this.player.playing && this.vad.phase !== "speech" && this.handsfree && !this.isWaiting()) {
          this.vad.reset("speaking");
        }
        break;
      case "state": {
        this.showMode(m.mode);
        const reported = { mode: m.mode, profile_used: m.profile_used ?? null };
        if (JSON.stringify(reported) !== this.reportedMode) {
          this.reportedMode = JSON.stringify(reported);
          const entered = m.mode === "converse" && this.reportedFor !== "converse";
          this.reportedFor = m.mode;
          this.emit("voice-mode", reported);
          // A draft from before would be sent with the next sentence: the host has to show it.
          if (entered && this.draft) this.emit("voice-draft", { ...this.draft });
        }
        this.text(".status", STATES[m.state] ?? m.state);
        this.text(".profile", m.profile_used ? `profile: ${m.profile_used}` : "");
        this.awaiting = m.state === "awaiting_reply";
        if (!this.awaiting) this.waitDismissed = false;
        if (this.waiting && this.heard) this.waiting = false;
        // A turn ends after all of its speech was sent: a text still short of chunks gets no more.
        this.pending = this.pending.filter((id) => id === this.playingNow?.id || this.complete(id));
        this.resume();
        break;
      }
      case "autosend":
        this.emit("voice-autosend", { in_ms: m.in_ms, draft_version: m.draft_version });
        break;
      case "autosend_cancel":
        this.emit("voice-autosend-cancel", { reason: m.reason });
        break;
      case "sent":
        this.draft = null;
        this.text(".draft", "");
        this.line("notice", "✓ sent");
        this.waitDismissed = false;
        this.notSpoken = null;
        this.emit("voice-sent", { ref: m.ref, draft_version: m.draft_version });
        break;
      case "final":
        this.draft = null;
        this.text(".draft", "");
        this.emit("draft-final", { text: m.text });
        break;
      case "reply":
        // With no text, the "say" notice before this already told the user.
        if (m.raw) this.reply(m.spoken, m.raw);
        this.emit("voice-reply", { ref: m.ref, raw: m.raw, spoken: m.spoken, ...(m.id ? { id: m.id } : {}) });
        if (m.spoken && m.id && (!this.owner || !this.ttsOn)) {
          const about = { id: m.id, kind: m.raw ? "reply" : "notice", ref: m.ref };
          this.noteNotSpoken(about, this.owner ? "tts-off" : "other-tab");
        }
        break;
      case "voice_settings":
        this.effective = m.voice_settings ?? {};
        this.applySettings();
        this.emit("voice-settings", { settings: m.voice_settings, saved: m.saved === true });
        break;
      case "voice_owner":
        this.owner = m.owner === true;
        if (!this.owner) {
          this.stopMic();
          this.interruptSpeech("other-tab");
          this.pending = [];
        } else this.notSpoken = null;
        break;
      case "error": {
        this.el<HTMLSelectElement>(".mode").value = this.mode; // a refused mode change
        const code: ErrorCode = m.code ?? "server";
        if (code === "tts-failed" && m.id) {
          this.pending = this.pending.filter((x) => x !== m.id);
          this.heardIds.delete(m.id);
          this.noteNotSpoken(this.kept.get(m.id) ?? { id: m.id, kind: "reply" }, "failed");
        }
        this.fail(code, m.message);
        break;
      }
    }
    this.refresh();
  }

  // ---- status (contract 11.4): computed from what the mic, the player and the server do
  private status(): Status {
    if (this.blocked) return { state: "error", ...this.blocked };
    if (!this.owner) return { state: "other-tab" };
    if (this.talking || this.vad.phase === "speech") return this.listening();
    const playing = this.playingNow && this.kept.get(this.playingNow.id);
    if (playing) return { state: "speaking", ...this.about(playing), n: (this.playingNow!.seq ?? 0) + 1, total: playing.total };
    const next = this.pending.map((id) => this.kept.get(id)).find((k) => k);
    if (next) return { state: "preparing", ...this.about(next), n: next.started + 2, total: next.total };
    if (this.isWaiting()) return { state: "waiting" };
    if (this.notSpoken) return this.notSpoken;
    if (this.handsfree) return this.listening();
    return { state: "idle" };
  }

  private listening(): Status {
    return { state: "listening", mode: this.mode, handsfree: this.handsfree };
  }

  private about(k: About): About {
    return { id: k.id, kind: k.kind, ...(k.ref ? { ref: k.ref } : {}) };
  }

  private refresh() {
    this.report(this.status());
  }

  private report(status: Status) {
    const key = JSON.stringify(status);
    if (key === this.lastStatus) return;
    this.lastStatus = key;
    this.emit("voice-status", status);
  }

  /** Raised at once, even if something else is the status right after. */
  private noteNotSpoken(k: About, reason: Reason) {
    this.notSpoken = { state: "not-spoken", ...this.about(k), reason };
    this.report(this.notSpoken);
  }

  private isWaiting(): boolean {
    return (this.waiting && this.mode !== "dictate") || (this.awaiting && !this.waitDismissed);
  }

  // ---- the player
  private onStart(chunk: Chunk) {
    if (!chunk.id) return;
    const before = this.playingNow;
    if (before && before.id !== chunk.id && before.last) this.finished(before.id);
    this.playingNow = { ...chunk, id: chunk.id };
    const k = this.kept.get(chunk.id);
    if (k) k.started = chunk.seq ?? k.started + 1;
    if (!this.pending.includes(chunk.id)) this.pending.unshift(chunk.id);
    this.refresh();
  }

  private onIdle() {
    const was = this.playingNow;
    this.playingNow = null;
    if (was?.last) this.finished(was.id);
    this.resume();
    this.refresh();
  }

  private finished(id: string) {
    this.heardIds.delete(id);
    this.pending = this.pending.filter((x) => x !== id);
  }

  // ---- kept audio (G)
  private keep(k: Omit<Kept, "chunks" | "started">): Kept {
    const old = this.kept.get(k.id);
    if (old && old.total === k.total) {
      Object.assign(old, { text: k.text || old.text, kind: k.kind, ref: k.ref ?? old.ref, pause: k.pause });
      return old;
    }
    const entry: Kept = { ...k, chunks: new Array(k.total).fill(undefined), started: -1 };
    this.kept.delete(k.id);
    this.kept.set(k.id, entry);
    for (const id of this.kept.keys()) {
      if (this.kept.size <= KEEP) break;
      this.kept.delete(id); // oldest first
    }
    return entry;
  }

  private keepChunk(m: { id: string; seq?: number; total?: number; kind: string; ref?: string; pause_ms?: number; wav_b64: string }) {
    const k = this.kept.get(m.id) ??
      this.keep({ id: m.id, text: "", kind: m.kind, ref: m.ref, total: m.total ?? 1, pause: m.pause_ms ?? 0 });
    const seq = m.seq ?? 0;
    if (seq < k.total) k.chunks[seq] = m.wav_b64;
  }

  private complete(id: string): boolean {
    const k = this.kept.get(id);
    return !!k && k.chunks.every((c) => c !== undefined);
  }

  private startText(k: Kept) {
    k.started = -1;
    this.interrupted.delete(k.id);
    this.heardIds.add(k.id);
    this.pending = [k.id, ...this.pending.filter((x) => x !== k.id)];
  }

  // ---- which speech is no longer wanted. One place, so what happens to it can change here.
  /** What was being said is cut off: no later chunk of those texts may play. They stay kept. */
  private interruptSpeech(reason: Reason) {
    this.player.stop(); // what is queued or waiting out a pause was received before: it is cut off too
    this.playingNow = null;
    const cut = [...this.heardIds];
    for (const id of cut) this.interrupted.add(id);
    this.heardIds.clear();
    this.pending = this.pending.filter((id) => !cut.includes(id));
    for (const id of cut) this.noteNotSpoken(this.kept.get(id) ?? { id, kind: "reply" }, reason);
    for (const id of this.interrupted) {
      if (this.interrupted.size <= 200) break;
      this.interrupted.delete(id); // oldest first; a text that old has long finished
    }
  }

  /** Only the texts that were cut off are dropped; a new one is held by the player while the user talks. */
  private dropAudio(m: { id?: string }): boolean {
    if (!this.ttsOn || !this.owner) return true;
    return !!m.id && this.interrupted.has(m.id);
  }

  private setTts(on: boolean) {
    if (on === this.ttsOn) return;
    this.ttsOn = on;
    if (!on) {
      this.interruptSpeech("tts-off");
      this.pending = [];
    }
  }

  /** What the session will do, with the old UI's own browser choices on top. */
  private applySettings() {
    const shown: Settings = { ...this.stored, ...this.effective, ...(this.headless ? {} : this.settings) };
    this.setTts(shown.tts_enabled ?? true);
    this.vad.bargeIn = shown.barge ?? false;
    this.el<HTMLInputElement>(".tts").checked = this.ttsOn;
    this.el<HTMLInputElement>(".barge").checked = this.vad.bargeIn;
    this.el<HTMLInputElement>(".speed").value = String(shown.speed ?? 1);
    const select = this.el<HTMLSelectElement>(".voice");
    if (shown.voice && [...select.options].some((o) => o.value === shown.voice)) select.value = shown.voice;
  }

  private history(turn: { kind: string; text: string }) {
    if (turn.kind === "user_speech") this.line("you", turn.text);
    else if (turn.kind === "voice") this.line("voice", turn.text);
    else if (turn.kind === "sent") this.line("notice", `✓ sent: ${turn.text}`);
    else if (turn.kind === "reply_spoken") this.line("reply", turn.text);
    else if (turn.kind === "reply_raw") this.reply(null, turn.text);
  }

  // ---- rendering. Everything from the server goes in as text, never as HTML.
  private el<T extends HTMLElement = HTMLElement>(selector: string): T {
    return this.ui.querySelector(selector) as T;
  }

  private text(selector: string, value: string) {
    this.el(selector).textContent = value;
  }

  private line(kind: string, value: string): HTMLElement {
    const div = document.createElement("div");
    div.className = kind;
    div.textContent = value;
    this.el(".log").prepend(div);
    return div;
  }

  private reply(spoken: string | null, raw: string | null) {
    if (!spoken && !raw) return;
    const div = this.line("reply", spoken ?? "");
    if (!raw) return;
    const details = document.createElement("details");
    const summary = document.createElement("summary");
    summary.textContent = "full reply";
    const pre = document.createElement("pre");
    pre.textContent = raw;
    details.append(summary, pre);
    div.append(details);
  }

  private showMode(mode: string) {
    this.mode = mode;
    this.el<HTMLSelectElement>(".mode").value = mode;
    this.el(".send").hidden = mode !== "converse";
    this.el(".done").hidden = mode === "converse";
    this.el(".speech-out").hidden = mode === "dictate";
  }

  private emit(name: string, detail: object) {
    this.dispatchEvent(new CustomEvent(name, { detail, bubbles: true, composed: true }));
  }

  private fail(code: ErrorCode, message: string) {
    this.line("error", message);
    if (BLOCKING.has(code)) {
      this.blocked = { code, message };
      this.refresh();
    }
    this.emit("voice-error", { code, message });
  }

  // ---- actions
  private async action(name: "send" | "final") {
    try {
      // The result also arrives over the socket, which is what updates the view.
      await this.client?.rest("POST", `/v1/sessions/{id}/${name}`);
    } catch (e) {
      this.fail("server", (e as Error).message);
    }
  }

  private async loadVoices() {
    try {
      const v = await this.client!.rest("GET", "/v1/voices");
      const select = this.el<HTMLSelectElement>(".voice");
      select.replaceChildren(...v.voices.map((x: any) => new Option(x.label, x.id)));
      const shown = { ...this.stored, ...this.effective, ...this.settings };
      select.value = v.voices.some((x: any) => x.id === shown.voice) ? shown.voice! : v.default;
      this.applySettings();
    } catch (e) {
      this.fail("server", (e as Error).message);
    }
  }

  private remember(change: Settings) {
    if (this.headless) return; // the session keeps the settings; the browser does not
    Object.assign(this.settings, change);
    try {
      localStorage.setItem(SETTINGS, JSON.stringify(this.settings));
    } catch {
      /* private browsing: settings just do not persist */
    }
  }

  // ---- microphone
  /** False if it failed, or was switched off again while the browser was still asking. */
  private async openMicrophone(): Promise<boolean> {
    const generation = ++this.micGeneration;
    if (this.blocked && !CONNECTION.has(this.blocked.code)) this.blocked = null; // trying again
    try {
      const mic = await MyVoiceWidget.openMic((f) => this.onFrame(f));
      if (generation !== this.micGeneration) {
        mic.close();
        return false;
      }
      this.mic = mic;
      return true;
    } catch (e) {
      const denied = ["NotAllowedError", "SecurityError"].includes((e as Error).name);
      this.fail(denied ? "mic-blocked" : "mic-unavailable", `microphone unavailable: ${(e as Error).message}`);
      return false;
    }
  }

  private stopMic() {
    this.micGeneration++;
    this.mic?.close();
    this.mic = null;
    this.handsfree = this.talking = false;
    this.vad.reset("idle");
    this.el(".handsfree").classList.remove("on");
    this.el(".talk").classList.remove("on");
    this.meter(0);
  }

  /** Tap to start, tap to stop. */
  private async toggleTalk() {
    if (this.talking) return this.endTalk();
    if (!this.owner) return this.fail("not-owner", "another tab has the voice");
    if (this.handsfree || this.mic) return;
    this.waiting = false; // an explicit act leaves waiting
    if (this.awaiting) this.waitDismissed = true;
    this.talking = true;
    if (!this.startUtterance([]) || !(await this.openMicrophone())) {
      if (!this.mic) this.talking = false;
      return this.refresh();
    }
    this.el(".talk").classList.add("on");
    this.refresh();
  }

  private endTalk() {
    if (!this.talking) {
      if (this.handsfree) this.vad.reset("listening");
      return;
    }
    this.stopMic();
    this.endUtterance();
  }

  private async toggleHandsfree() {
    if (this.handsfree) {
      const midSentence = this.vad.phase === "speech";
      this.stopMic();
      this.player.release();
      if (midSentence) this.endUtterance();
      return this.refresh();
    }
    if (!this.owner) return this.fail("not-owner", "another tab has the voice");
    if (this.mic) return;
    this.handsfree = true;
    this.notSpoken = null;
    if (!(await this.openMicrophone())) {
      if (!this.mic) this.handsfree = false;
      return this.refresh();
    }
    this.vad.reset("listening");
    this.resume();
    this.el(".handsfree").classList.add("on");
    this.refresh();
  }

  private onFrame(frame: Float32Array) {
    this.meter(Vad.rms(frame));
    if (this.talking) {
      this.client?.send(toPcm16(frame));
      return;
    }
    // D: while waiting for a reply the mic is not listened to at all, so neither a start nor a
    // barge-in can fire on noise or on the speaker.
    if (!this.handsfree || this.isWaiting()) return;
    const event: VadEvent = this.vad.frame(frame);
    if (!event) return;
    if (event.type === "start" || event.type === "barge") this.startUtterance(event.frames);
    else {
      for (const f of event.frames) this.client?.send(toPcm16(f));
      if (event.type === "end") this.endUtterance();
    }
    this.refresh();
  }

  private startUtterance(preroll: Float32Array[]): boolean {
    if (!this.client?.send({ type: "utterance_start" })) {
      if (this.handsfree) this.vad.reset("listening");
      else this.fail("disconnected", "not connected to the voice server");
      return false;
    }
    this.notSpoken = null;
    this.interruptSpeech("interrupted");
    this.player.hold(); // a reply that arrives now waits until the user has finished
    for (const f of preroll) this.client.send(toPcm16(f));
    this.refresh();
    return true;
  }

  private endUtterance() {
    this.waiting = this.client?.send({ type: "utterance_end" }) ?? false;
    this.heard = false;
    if (this.mode === "dictate" && this.handsfree) this.vad.reset("listening"); // no AI to wait for
    this.player.release();
    if (!this.waiting && this.handsfree) this.vad.reset("listening");
    this.refresh();
  }

  /** Listen again in hands-free once nothing is in the way: barge-in only while speech plays. */
  private resume() {
    if (!this.handsfree || this.vad.phase === "speech" || this.isWaiting()) return;
    this.vad.reset(this.player.playing ? "speaking" : "listening");
  }

  private meter(rms: number) {
    this.el(".meter > div").style.width = `${Math.min(100, (rms / 0.08) * 100)}%`;
  }
}
