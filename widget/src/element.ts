// <my-voice-widget endpoint session-id token mode>
import { createPlayer, openMic, toPcm16, type Mic, type Player } from "./audio";
import { Client, type TokenSource } from "./client";
import { template } from "./template";
import { Vad, type VadEvent } from "./vad";

const SETTINGS = "my-voice-settings";
const STATES: Record<string, string> = { idle: "ready", drafting: "drafting", awaiting_reply: "waiting for the reply" };

type Settings = { voice?: string; speed?: number; tts_enabled?: boolean; barge?: boolean };

export class MyVoiceWidget extends HTMLElement {
  static observedAttributes = ["endpoint", "session-id", "token", "mode"];
  // Replaceable in tests.
  static openMic = openMic;
  static createPlayer = createPlayer;

  getToken?: TokenSource;

  private root = this.attachShadow({ mode: "open" });
  private client: Client | null = null;
  private player!: Player;
  private mic: Mic | null = null;
  private vad = new Vad();
  private handsfree = false;
  private talking = false;
  private mode = "dictate";
  private waiting = false; // an utterance was sent and its turn has not ended
  private heard = false; // ...and its user_final has arrived
  private hushed = false; // the user is talking (or barged in) and their user_final has not come yet
  private heardIds = new Set<string>(); // texts with a chunk received since the last interruption
  private interrupted = new Set<string>(); // texts cut off by the user: their later chunks are dropped
  private queued = false;
  private settings: Settings = {}; // what the user chose in this browser
  private stored: Settings = {}; // what the session has, possibly chosen in another one
  private picked: string | null = null; // the mode the user chose here, over the attribute
  private micGeneration = 0;

  constructor() {
    super();
    this.root.innerHTML = template;
    try {
      this.settings = JSON.parse(localStorage.getItem(SETTINGS) ?? "{}");
    } catch {
      this.settings = {};
    }
    this.vad.bargeIn = this.settings.barge ?? true;
    this.el<HTMLInputElement>(".barge").checked = this.vad.bargeIn;
    this.el<HTMLInputElement>(".speed").value = String(this.settings.speed ?? 1);

    this.el(".talk").addEventListener("click", () => void this.toggleTalk());
    this.el(".handsfree").addEventListener("click", () => void this.toggleHandsfree());
    this.el(".send").addEventListener("click", () => void this.action("send"));
    this.el(".done").addEventListener("click", () => void this.action("final"));
    this.el<HTMLSelectElement>(".mode").addEventListener("change", (e) => {
      this.picked = (e.target as HTMLSelectElement).value;
      this.client?.send({ type: "set_mode", mode: this.picked });
    });
    this.el<HTMLInputElement>(".tts").addEventListener("change", (e) => {
      const on = (e.target as HTMLInputElement).checked;
      if (!on) {
        this.player.stop();
        this.interruptSpeech();
      }
      this.voiceSetting({ tts_enabled: on });
    });
    this.el<HTMLSelectElement>(".voice").addEventListener("change", (e) =>
      this.voiceSetting({ voice: (e.target as HTMLSelectElement).value }));
    this.el<HTMLInputElement>(".speed").addEventListener("change", (e) =>
      this.voiceSetting({ speed: Number((e.target as HTMLInputElement).value) }));
    this.el<HTMLInputElement>(".barge").addEventListener("change", (e) => {
      this.vad.bargeIn = (e.target as HTMLInputElement).checked;
      this.remember({ barge: this.vad.bargeIn });
    });
  }

  connectedCallback() {
    // A host may have set getToken before the element was upgraded.
    if (Object.prototype.hasOwnProperty.call(this, "getToken")) {
      const own = this.getToken;
      delete this.getToken;
      this.getToken = own;
    }
    this.player = MyVoiceWidget.createPlayer(() => this.resume());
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
      error: (message) => this.fail(message),
      closed: () => {
        this.endTalk();
        this.waiting = false;
        this.text(".status", "connecting…");
      },
    });
    this.client.connect();
  }

  // ---- messages from the server
  private receive(m: any) {
    switch (m.type) {
      case "ready": {
        this.showMode(m.session.mode);
        this.stored = m.session.voice_settings ?? {};
        this.text(".draft", m.draft?.text ?? "");
        this.el(".log").replaceChildren();
        for (const t of m.turns ?? []) this.history(t);
        const wanted = this.picked ?? this.getAttribute("mode");
        if (wanted && wanted !== m.session.mode) this.client!.send({ type: "set_mode", mode: wanted });
        const { voice, speed, tts_enabled } = this.settings;
        if (voice ?? speed ?? tts_enabled !== undefined) this.client!.send({ type: "set_voice", voice, speed, tts_enabled });
        void this.loadVoices();
        break;
      }
      case "partial":
        this.text(".live", m.text);
        break;
      case "user_final":
        this.text(".live", "");
        this.hushed = false;
        this.heard = true;
        if (m.text) this.line("you", m.text);
        break;
      case "draft":
        this.text(".draft", m.text);
        break;
      case "say":
        if (m.kind !== "reply") this.line(m.kind === "notice" ? "notice" : "voice", m.text);
        break;
      case "audio":
        if (this.dropAudio(m)) break;
        if (m.id) this.heardIds.add(m.id);
        this.player.play(m.wav_b64, { id: m.id, pause: m.pause_ms, last: m.last,
                                        joinSilence: m.join_silence_ms });
        if (this.player.playing && this.vad.phase !== "speech" && this.handsfree) this.vad.reset("speaking");
        break;
      case "state":
        this.showMode(m.mode);
        this.text(".status", STATES[m.state] ?? m.state);
        this.text(".profile", m.profile_used ? `profile: ${m.profile_used}` : "");
        if (this.waiting && this.heard) {
          this.waiting = false;
          if (!this.player.playing) this.resume();
        }
        break;
      case "sent":
        this.text(".draft", "");
        this.line("notice", "✓ sent");
        break;
      case "final":
        this.text(".draft", "");
        this.emit("draft-final", { text: m.text });
        break;
      case "reply":
        // With no text, the "say" notice before this already told the user.
        if (m.raw) this.reply(m.spoken, m.raw);
        break;
      case "error":
        this.el<HTMLSelectElement>(".mode").value = this.mode; // a refused mode change
        this.fail(m.message);
        break;
    }
  }

  // ---- which speech is no longer wanted. One place, so what happens to it can change here.
  /** The user cut off what was being said: no later chunk of those texts may play. */
  private interruptSpeech() {
    this.player.stop(); // what is queued or waiting out a pause was received before: it is cut off too
    for (const id of this.heardIds) this.interrupted.add(id);
    this.heardIds.clear();
    for (const id of this.interrupted) {
      if (this.interrupted.size <= 200) break;
      this.interrupted.delete(id); // oldest first; a text that old has long finished
    }
  }

  /** While the user talks, only the texts they interrupted are dropped; a new one is held by the
   * player until they finish. Audio with no id (an older server) cannot tell, so it is dropped. */
  private dropAudio(m: { id?: string }): boolean {
    if (!this.el<HTMLInputElement>(".tts").checked) return true;
    if (m.id) return this.interrupted.has(m.id);
    return this.hushed;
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
    return this.root.querySelector(selector) as T;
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

  private fail(message: string) {
    this.line("error", message);
    this.emit("voice-error", { message });
  }

  // ---- actions
  private async action(name: "send" | "final") {
    try {
      // The result also arrives over the socket, which is what updates the view.
      await this.client?.rest("POST", `/v1/sessions/{id}/${name}`);
    } catch (e) {
      this.fail((e as Error).message);
    }
  }

  private async loadVoices() {
    try {
      const v = await this.client!.rest("GET", "/v1/voices");
      const select = this.el<HTMLSelectElement>(".voice");
      select.replaceChildren(...v.voices.map((x: any) => new Option(x.label, x.id)));
      const shown = { ...this.stored, ...this.settings };
      select.value = v.voices.some((x: any) => x.id === shown.voice) ? shown.voice! : v.default;
      this.el<HTMLInputElement>(".speed").value = String(shown.speed ?? 1);
      this.el<HTMLInputElement>(".tts").checked = shown.tts_enabled ?? true;
    } catch (e) {
      this.fail((e as Error).message);
    }
  }

  private voiceSetting(change: Settings) {
    this.remember(change);
    this.client?.send({ type: "set_voice", ...change });
  }

  private remember(change: Settings) {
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
    try {
      const mic = await MyVoiceWidget.openMic((f) => this.onFrame(f));
      if (generation !== this.micGeneration) {
        mic.close();
        return false;
      }
      this.mic = mic;
      return true;
    } catch (e) {
      this.fail(`microphone unavailable: ${(e as Error).message}`);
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
    if (this.handsfree || this.mic) return;
    this.player.stop();
    this.talking = true;
    if (!this.startUtterance([]) || !(await this.openMicrophone())) {
      if (!this.mic) this.talking = false;
      return;
    }
    this.el(".talk").classList.add("on");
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
      return;
    }
    if (this.mic) return;
    this.handsfree = true;
    if (!(await this.openMicrophone())) {
      if (!this.mic) this.handsfree = false;
      return;
    }
    this.vad.reset("listening");
    this.el(".handsfree").classList.add("on");
  }

  private onFrame(frame: Float32Array) {
    this.meter(Vad.rms(frame));
    if (this.talking) {
      this.client?.send(toPcm16(frame));
      return;
    }
    if (!this.handsfree) return;
    const event: VadEvent = this.vad.frame(frame);
    if (!event) return;
    if (event.type === "barge") this.player.stop();
    if (event.type === "start" || event.type === "barge") this.startUtterance(event.frames);
    else {
      for (const f of event.frames) this.client?.send(toPcm16(f));
      if (event.type === "end") this.endUtterance();
    }
  }

  private startUtterance(preroll: Float32Array[]): boolean {
    if (!this.client?.send({ type: "utterance_start" })) {
      if (this.handsfree) this.vad.reset("listening");
      else this.fail("not connected to the voice server");
      return false;
    }
    this.hushed = true;
    this.interruptSpeech();
    this.player.hold(); // a reply that arrives now waits until the user has finished
    for (const f of preroll) this.client.send(toPcm16(f));
    return true;
  }

  private endUtterance() {
    this.waiting = this.client?.send({ type: "utterance_end" }) ?? false;
    this.heard = false;
    if (this.mode === "dictate" && this.handsfree) this.vad.reset("listening"); // no AI to wait for
    this.player.release();
    if (!this.waiting && this.handsfree) this.vad.reset("listening");
  }

  private resume() {
    if (this.handsfree && this.vad.phase !== "speech" && !(this.waiting && this.mode !== "dictate")) {
      this.vad.reset("listening");
    }
  }

  private meter(rms: number) {
    this.el(".meter > div").style.width = `${Math.min(100, (rms / 0.08) * 100)}%`;
  }
}
