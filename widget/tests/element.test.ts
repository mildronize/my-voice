// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { MyVoiceWidget } from "../src/index";
import { createPlayer } from "../src/audio";

class FakeSocket {
  static all: FakeSocket[] = [];
  readyState = 0;
  sent: any[] = [];
  onopen?: () => void;
  onmessage?: (e: { data: string }) => void;
  onclose?: (e: { code: number }) => void;
  constructor(public url: string) { FakeSocket.all.push(this); }
  send(data: any) { this.sent.push(typeof data === "string" ? JSON.parse(data) : data); }
  close() { this.readyState = 3; }
  open() { this.readyState = 1; this.onopen!(); }
  push(message: object) { this.onmessage!({ data: JSON.stringify(message) }); }
  drop(code: number) { this.readyState = 3; this.onclose!({ code }); }
}

const session = { id: "s1", mode: "converse" };
const tick = () => new Promise((r) => setTimeout(r, 0));
const fetched: { url: string; auth: string }[] = [];
let status: number[] = [];

function mount(mode = "converse", setup?: (w: MyVoiceWidget) => void) {
  const w = document.createElement("my-voice-widget") as MyVoiceWidget;
  w.setAttribute("endpoint", "https://voice.example");
  w.setAttribute("session-id", "s1");
  w.setAttribute("token", "t1");
  w.setAttribute("mode", mode);
  setup?.(w);
  document.body.append(w);
  return w;
}

function ready(ws: FakeSocket, mode = "converse") {
  ws.open();
  ws.push({ type: "ready", session: { ...session, mode }, draft: null, turns: [] });
  ws.push({ type: "state", state: "idle", mode, profile_used: mode === "dictate" ? null : "claude-auto" });
}

const $ = (w: MyVoiceWidget, s: string) => w.shadowRoot!.querySelector(s) as HTMLElement;

beforeEach(() => {
  FakeSocket.all = [];
  fetched.length = 0;
  status = [];
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("fetch", async (url: string, init: any) => {
    fetched.push({ url, auth: init?.headers?.Authorization });
    const code = url.endsWith("/v1/voices") ? 200 : status.shift() ?? 200;
    return new Response(JSON.stringify(url.endsWith("/v1/voices")
      ? { default: "a", voices: [{ id: "a", label: "A" }, { id: "b", label: "B" }] }
      : { detail: "nope" }), { status: code });
  });
  localStorage.clear();
});
afterEach(() => { document.body.innerHTML = ""; vi.unstubAllGlobals(); });

describe("<my-voice-widget>", () => {
  it("authenticates with the first message, never in the URL", () => {
    mount();
    const ws = FakeSocket.all[0];
    expect(ws.url).toBe("wss://voice.example/v1/sessions/s1/stream");
    ws.open();
    expect(ws.sent[0]).toEqual({ type: "auth", token: "t1" });
  });

  it("shows draft, state and the profile actually used", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push({ type: "draft", version: 1, text: "restart the service" });
    expect($(w, ".draft").textContent).toBe("restart the service");
    expect($(w, ".profile").textContent).toContain("claude-auto");
    expect($(w, ".send").hidden).toBe(false);
    expect($(w, ".done").hidden).toBe(true);
    ws.push({ type: "sent", ref: "mv-1", draft_version: 1 });
    expect($(w, ".draft").textContent).toBe("");
  });

  it("asks for the mode the host wants", () => {
    mount("dictate");
    const ws = FakeSocket.all[0];
    ready(ws, "converse");
    expect(ws.sent).toContainEqual({ type: "set_mode", mode: "dictate" });
  });

  it("raises draft-final and voice-error", () => {
    const w = mount("dictate");
    const got: any[] = [];
    document.body.addEventListener("draft-final", (e: any) => got.push(["final", e.detail.text]));
    document.body.addEventListener("voice-error", (e: any) => got.push(["error", e.detail.message]));
    const ws = FakeSocket.all[0];
    ready(ws, "dictate");
    expect($(w, ".done").hidden).toBe(false);
    expect($(w, ".send").hidden).toBe(true);
    ws.push({ type: "final", text: "hello" });
    ws.push({ type: "error", message: "boom" });
    expect(got).toEqual([["final", "hello"], ["error", "boom"]]);
  });

  it("renders a crew reply as text, never as HTML", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    const raw = '<img src=x onerror="window.pwned=1">';
    ws.push({ type: "reply", ref: "mv-1", raw, spoken: "<b>ok</b>", source: "hook" });
    expect(w.shadowRoot!.querySelector("img, .log b")).toBeNull();
    expect($(w, ".log").textContent).toContain(raw);
  });

  it("lists a reply with no text once, from its notice", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push({ type: "say", text: "stopped without a reply", kind: "notice" });
    ws.push({ type: "reply", ref: "mv-1", raw: null, spoken: "stopped without a reply", source: "status" });
    expect($(w, ".log").children).toHaveLength(1);
  });

  it("keeps the mode the user picked across a reconnect", async () => {
    const w = mount("converse", (el) => { el.getToken = async () => "t2"; });
    ready(FakeSocket.all[0]);
    const mode = $(w, ".mode") as HTMLSelectElement;
    mode.value = "dictate";
    mode.dispatchEvent(new Event("change"));
    FakeSocket.all[0].drop(4401);
    await tick();
    ready(FakeSocket.all[1], "dictate");
    expect(FakeSocket.all[1].sent.filter((m) => m.type === "set_mode")).toEqual([]);
  });

  it("releases a mic that finished opening after it was switched off", async () => {
    let grant!: () => void;
    let closed = 0;
    MyVoiceWidget.openMic = () => new Promise((r) => { grant = () => r({ close() { closed++; } }); });
    MyVoiceWidget.createPlayer = () => ({ playing: false, held: false, play() {}, stop() {}, hold() {}, release() {} });
    const w = mount();
    ready(FakeSocket.all[0]);
    for (const button of [".handsfree", ".talk"]) {
      $(w, button).click();
      $(w, button).click();
      grant();
      await tick();
      expect($(w, button).classList.contains("on")).toBe(false);
    }
    expect(closed).toBe(2);
  });

  it("refreshes an expired token through getToken and reconnects", async () => {
    mount("converse", (w) => { w.getToken = async () => "t2"; });
    FakeSocket.all[0].open();
    FakeSocket.all[0].drop(4401);
    await tick();
    FakeSocket.all[1].open();
    expect(FakeSocket.all[1].sent[0]).toEqual({ type: "auth", token: "t2" });
    FakeSocket.all[1].drop(4401);        // refused again: report, do not loop
    await tick();
    expect(FakeSocket.all).toHaveLength(2);
  });

  it("retries Send once with a fresh token after 401", async () => {
    const w = mount("converse", (el) => { el.getToken = async () => "t2"; });
    ready(FakeSocket.all[0]);
    status = [401, 200];
    $(w, ".send").click();
    await tick(); await tick(); await tick();
    expect(fetched.filter((f) => f.url.endsWith("/send")).map((f) => f.auth)).toEqual(["Bearer t1", "Bearer t2"]);
  });

  it("sends voice, speed and TTS settings", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    await tick(); await tick();
    const tts = $(w, ".tts") as HTMLInputElement;
    tts.checked = false;
    tts.dispatchEvent(new Event("change"));
    expect(ws.sent.at(-1)).toMatchObject({ type: "set_voice", tts_enabled: false });
    const voice = $(w, ".voice") as HTMLSelectElement;
    voice.value = "b";
    voice.dispatchEvent(new Event("change"));
    expect(ws.sent.at(-1)).toMatchObject({ type: "set_voice", voice: "b" });
  });

  it("shows the session's stored voice settings in a browser that has none of its own", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ws.open();
    ws.push({ type: "ready", draft: null, turns: [],
              session: { ...session, voice_settings: { voice: "b", speed: 0.8, tts_enabled: false } } });
    await tick(); await tick();
    expect(($(w, ".tts") as HTMLInputElement).checked).toBe(false);
    expect(($(w, ".voice") as HTMLSelectElement).value).toBe("b");
    expect(($(w, ".speed") as HTMLInputElement).value).toBe("0.8");
    // showing them is not choosing them: nothing is saved or sent back
    expect(localStorage.length).toBe(0);
    expect(ws.sent.some((m) => m.type === "set_voice")).toBe(false);
  });

  it("has interrupt-by-speaking off unless this browser chose it", () => {
    const w = mount();
    ready(FakeSocket.all[0]);
    expect(($(w, ".barge") as HTMLInputElement).checked).toBe(false);
  });

  it("keeps this browser's own voice settings over the session's", async () => {
    localStorage.setItem("my-voice-settings", JSON.stringify({ voice: "a", speed: 1.2, tts_enabled: true }));
    const w = mount();
    const ws = FakeSocket.all[0];
    ws.open();
    ws.push({ type: "ready", draft: null, turns: [],
              session: { ...session, voice_settings: { voice: "b", speed: 0.8, tts_enabled: false } } });
    await tick(); await tick();
    expect(($(w, ".tts") as HTMLInputElement).checked).toBe(true);
    expect(($(w, ".voice") as HTMLSelectElement).value).toBe("a");
    expect(($(w, ".speed") as HTMLInputElement).value).toBe("1.2");
  });

  it("streams the mic, stops listening while the AI thinks, and resumes", async () => {
    let onFrame!: (f: Float32Array) => void;
    const played: string[] = [];
    let idle!: () => void;
    MyVoiceWidget.openMic = async (cb) => { onFrame = cb; return { close() {} }; };
    MyVoiceWidget.createPlayer = (onIdle) => {
      idle = onIdle;
      let playing = false;
      return { get playing() { return playing; }, held: false, play(b: string) { playing = true; played.push(b); },
               stop() { playing = false; }, hold() {}, release() {} };
    };
    localStorage.setItem("my-voice-settings", JSON.stringify({ barge: true })); // off by default
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    $(w, ".handsfree").click();
    await tick();
    const speech = new Float32Array(1600).fill(0.05), quiet = new Float32Array(1600);
    onFrame(speech); onFrame(speech);
    expect(ws.sent.some((m) => m.type === "utterance_start")).toBe(true);
    for (let i = 0; i < 11; i++) onFrame(quiet);
    expect(ws.sent.at(-1)).toEqual({ type: "utterance_end" });
    const before = ws.sent.length;
    onFrame(speech); onFrame(speech);
    expect(ws.sent.length).toBe(before);
    ws.push({ type: "user_final", text: "hi" });
    ws.push({ type: "audio", kind: "voice", id: "v1", seq: 0, total: 2, wav_b64: "QQ==", sample_rate: 24000 });
    ws.push({ type: "state", state: "drafting", mode: "converse", profile_used: null });
    expect(played).toEqual(["QQ=="]);
    for (let i = 0; i < 3; i++) onFrame(new Float32Array(1600).fill(0.3));   // barge in
    expect(ws.sent.slice(before).map((m) => m.type ?? "audio")[0]).toBe("utterance_start");
    ws.push({ type: "audio", kind: "voice", id: "v1", seq: 1, total: 2, wav_b64: "Qg==", sample_rate: 24000 });  // stale audio
    expect(played).toEqual(["QQ=="]);
    idle();
  });
});

describe("speech in chunks", () => {
  // A player that holds like the real one: queued while held, played on release, dropped on stop.
  let played: string[];
  let onFrame: (f: Float32Array) => void;
  const speech = () => new Float32Array(1600).fill(0.05);
  const loud = () => new Float32Array(1600).fill(0.3);
  const quiet = () => new Float32Array(1600);
  const chunk = (id: string, seq: number, last = false) =>
    ({ type: "audio", kind: "voice", id, seq, total: 3, last, wav_b64: `${id}${seq}`, sample_rate: 24000 });

  beforeEach(() => {
    played = [];
    MyVoiceWidget.openMic = async (cb) => { onFrame = cb; return { close() {} }; };
    MyVoiceWidget.createPlayer = () => {
      const queue: string[] = [];
      let playing = false;
      const p = {
        held: false,
        get playing() { return playing; },
        play(b: string) { if (p.held) queue.push(b); else { playing = true; played.push(b); } },
        stop() { queue.length = 0; playing = false; },
        hold() { p.held = true; },
        release() { p.held = false; played.push(...queue.splice(0)); },
      };
      return p;
    };
  });

  async function handsfree() {
    localStorage.setItem("my-voice-settings", JSON.stringify({ barge: true })); // off by default
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    $(w, ".handsfree").click();
    await tick();
    return { w, ws };
  }

  it("drops the rest of a text the user barged in on, even after the turn moves on", async () => {
    const { ws } = await handsfree();
    ws.push({ type: "speech", id: "a", kind: "voice", total: 3 });
    ws.push(chunk("a", 0));
    expect(played).toEqual(["a0"]);
    for (let i = 0; i < 3; i++) onFrame(loud());              // barge in
    expect(ws.sent.some((m) => m.type === "utterance_start")).toBe(true);
    ws.push(chunk("a", 1));                                   // synthesized before the server heard
    for (let i = 0; i < 11; i++) onFrame(quiet());
    ws.push({ type: "user_final", text: "wait" });
    ws.push(chunk("a", 2, true));                             // still the interrupted text
    ws.push(chunk("b", 0));                                   // the answer to the barge-in
    expect(played).toEqual(["a0", "b0"]);
  });

  it("drops the rest of a text when read-aloud is switched off, and plays new ones after", async () => {
    const { w, ws } = await handsfree();
    ws.push(chunk("a", 0));
    const tts = $(w, ".tts") as HTMLInputElement;
    tts.checked = false;
    tts.dispatchEvent(new Event("change"));
    ws.push(chunk("a", 1));
    tts.checked = true;
    tts.dispatchEvent(new Event("change"));
    ws.push(chunk("a", 2, true));
    ws.push(chunk("b", 0));
    expect(played).toEqual(["a0", "b0"]);
  });

  it("keeps a new text that arrives while the user is talking, and plays it when they finish", async () => {
    const { ws } = await handsfree();
    onFrame(speech()); onFrame(speech());                     // the user starts talking, nothing playing
    expect(ws.sent.some((m) => m.type === "utterance_start")).toBe(true);
    ws.push({ type: "speech", id: "r", kind: "reply", total: 1, ref: "mv-1" });
    ws.push({ ...chunk("r", 0, true), kind: "reply", ref: "mv-1" });   // a crew reply, made before they spoke
    expect(played).toEqual([]);                               // held while they talk
    for (let i = 0; i < 11; i++) onFrame(quiet());
    expect(played).toEqual(["r0"]);
  });

  it("while the user barges in, drops the interrupted text but keeps a new one", async () => {
    const { ws } = await handsfree();
    ws.push(chunk("a", 0));
    for (let i = 0; i < 3; i++) onFrame(loud());              // barge in
    ws.push(chunk("a", 1));                                   // seen before: dropped
    ws.push(chunk("n", 0, true));                             // new: held
    expect(played).toEqual(["a0"]);
    for (let i = 0; i < 11; i++) onFrame(quiet());
    expect(played).toEqual(["a0", "n0"]);
  });
});

describe("pause between chunks, with the real player", () => {
  const started: string[] = [];
  let audios: { onended: (() => void) | null }[] = [];
  beforeEach(() => {
    started.length = 0;
    audios = [];
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    vi.stubGlobal("Audio", class {
      onended: (() => void) | null = null; onerror: (() => void) | null = null;
      constructor(public src: string) {}
      play() { started.push(this.src); audios.push(this); return Promise.resolve(); }
      pause() {}
    });
    vi.stubGlobal("URL", { createObjectURL: (b: any) => b.name, revokeObjectURL() {} });
    vi.stubGlobal("Blob", class { name: string; constructor(p: Uint8Array[]) { this.name = String.fromCharCode(...p[0]); } });
    MyVoiceWidget.createPlayer = createPlayer;
  });
  afterEach(() => vi.useRealTimers());

  it("takes the join silence the server sends off the pause", () => {
    const ws = (mount(), FakeSocket.all[0]);
    ready(ws);
    const audio = (seq: number) => ({ type: "audio", kind: "reply", id: "a", seq, total: 2, last: seq === 1,
                                      pause_ms: 2000, join_silence_ms: 220, wav_b64: btoa(`a${seq}`), sample_rate: 24000 });
    ws.push(audio(0));
    ws.push(audio(1));
    audios[0].onended!();
    vi.advanceTimersByTime(1779);
    expect(started).toEqual(["a0"]);
    vi.advanceTimersByTime(1);
    expect(started).toEqual(["a0", "a1"]);
  });

  it("a user who starts talking during a pause cuts off the rest of that text", async () => {
    let onFrame!: (f: Float32Array) => void;
    MyVoiceWidget.openMic = async (cb) => { onFrame = cb; return { close() {} }; };
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    const audio = (seq: number) => ({ type: "audio", kind: "reply", id: "a", seq, total: 3, last: seq === 2,
                                      pause_ms: 2000, wav_b64: btoa(`a${seq}`), sample_rate: 24000 });
    ws.push(audio(0));
    expect(started).toEqual(["a0"]);
    audios[0].onended!();                                    // a0 ends: the pause begins
    ws.push(audio(1));                                       // a1 arrives and waits out the pause
    $(w, ".handsfree").click();
    await vi.advanceTimersByTimeAsync(0);
    onFrame(new Float32Array(1600).fill(0.05)); onFrame(new Float32Array(1600).fill(0.05));
    expect(ws.sent.some((m) => m.type === "utterance_start")).toBe(true);
    for (let i = 0; i < 11; i++) onFrame(new Float32Array(1600));
    await vi.advanceTimersByTimeAsync(5000);
    ws.push(audio(2));
    expect(started).toEqual(["a0"]);
  });
});
