// @vitest-environment jsdom
// The headless widget API (contract section 11): methods, events and voice-status.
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
  json() { return this.sent.filter((m) => !(m instanceof ArrayBuffer)); }
}

const SETTINGS = { voice: "a", speed: 1.0, tts_enabled: true, pause_ms: 0, barge: false, handsfree: false };
const tick = () => new Promise((r) => setTimeout(r, 0));
const fetched: { url: string; body: any }[] = [];
let events: [string, any][] = [];
let started: string[] = [];
let audios: { src: string; onended: (() => void) | null }[] = [];
let onFrame: (f: Float32Array) => void;
let micOpen = 0;

const NAMES = ["voice-status", "voice-partial", "voice-user-final", "voice-draft", "draft-final", "voice-sent",
               "voice-reply", "voice-settings", "voice-error", "voice-mode", "voice-autosend", "voice-autosend-cancel"];
const statuses = () => events.filter(([n]) => n === "voice-status").map(([, d]) => d);
const lastStatus = () => statuses().at(-1);
const of = (name: string) => events.filter(([n]) => n === name).map(([, d]) => d);

function mount(setup?: (w: MyVoiceWidget) => void) {
  const w = document.createElement("my-voice-widget") as MyVoiceWidget;
  w.setAttribute("headless", "");
  w.setAttribute("endpoint", "https://voice.example");
  w.setAttribute("session-id", "s1");
  w.setAttribute("token", "t1");
  setup?.(w);
  document.body.append(w);
  return w;
}

function ready(ws: FakeSocket, { mode = "converse", settings = {}, owner = true } = {}) {
  ws.open();
  ws.push({ type: "ready", session: { id: "s1", mode, voice_settings: {} }, draft: null, turns: [] });
  ws.push({ type: "state", state: "idle", mode, profile_used: null });
  ws.push({ type: "voice_settings", voice_settings: { ...SETTINGS, ...settings }, saved: false });
  ws.push({ type: "voice_owner", owner });
}

const wav = (s: string) => btoa(s);
const speech = (id: string, total: number, extra: object = {}) =>
  ({ type: "speech", id, kind: "reply", total, pause_ms: 0, text: `text of ${id}`, ...extra });
const audio = (id: string, seq: number, total: number, extra: object = {}) =>
  ({ type: "audio", id, kind: "reply", total, pause_ms: 0, seq, last: seq === total - 1,
     wav_b64: wav(`${id}${seq}`), sample_rate: 24000, ...extra });
const loud = () => new Float32Array(1600).fill(0.3);
const voiced = () => new Float32Array(1600).fill(0.05);
const quiet = () => new Float32Array(1600);
const end = (i: number) => audios[i].onended!();

beforeEach(() => {
  FakeSocket.all = [];
  fetched.length = 0;
  events = [];
  started = [];
  audios = [];
  micOpen = 0;
  vi.stubGlobal("WebSocket", FakeSocket);
  vi.stubGlobal("fetch", async (url: string, init: any) => {
    fetched.push({ url, body: init?.body ? JSON.parse(init.body) : undefined });
    if (url.endsWith("/v1/tts")) return new Response(new TextEncoder().encode("synth"), { status: 200 });
    if (url.endsWith("/v1/voices")) return new Response(JSON.stringify({ default: "a", voices: [{ id: "a" }] }));
    return new Response("{}", { status: 200 });
  });
  vi.stubGlobal("Audio", class {
    onended: (() => void) | null = null; onerror: (() => void) | null = null;
    constructor(public src: string) {}
    play() { started.push(this.src); audios.push(this); return Promise.resolve(); }
    pause() {}
  });
  vi.stubGlobal("URL", { createObjectURL: (b: any) => b.name, revokeObjectURL() {} });
  vi.stubGlobal("Blob", class { name: string; constructor(p: Uint8Array[]) { this.name = String.fromCharCode(...p[0]); } });
  MyVoiceWidget.createPlayer = createPlayer;
  MyVoiceWidget.openMic = async (cb) => { onFrame = cb; micOpen++; return { close() { micOpen--; } }; };
  for (const n of NAMES) document.addEventListener(n, record);
  localStorage.clear();
});
const record = (e: Event) => events.push([e.type, (e as CustomEvent).detail]);
afterEach(() => {
  for (const n of NAMES) document.removeEventListener(n, record);
  document.body.innerHTML = "";
  vi.unstubAllGlobals();
});

describe("headless element", () => {
  it("renders nothing", () => {
    const w = mount();
    ready(FakeSocket.all[0]);
    expect(w.shadowRoot!.childNodes).toHaveLength(0);
    expect(lastStatus()).toEqual({ state: "idle" });
  });

  it("does not push this browser's stored settings onto the session", () => {
    localStorage.setItem("my-voice-settings", JSON.stringify({ voice: "b", speed: 1.2 }));
    mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    expect(ws.json().some((m) => m.type === "set_voice")).toBe(false);
  });
});

describe("events", () => {
  it("raises the conversation as events", () => {
    mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push({ type: "partial", text: "rest" });
    ws.push({ type: "user_final", text: "restart it" });
    ws.push({ type: "draft", version: 2, text: "restart it" });
    ws.push({ type: "sent", ref: "mv-1", draft_version: 2 });
    ws.push({ type: "reply", ref: "mv-1", raw: "done", spoken: "done!", source: "hook", id: "r1" });
    expect(of("voice-partial")).toEqual([{ text: "rest" }]);
    expect(of("voice-user-final")).toEqual([{ text: "restart it" }]);
    expect(of("voice-draft")).toEqual([{ version: 2, text: "restart it" }]);
    expect(of("voice-sent")).toEqual([{ ref: "mv-1", draft_version: 2 }]);
    expect(of("voice-reply")).toEqual([{ ref: "mv-1", raw: "done", spoken: "done!", id: "r1" }]);
  });

  it("reports settings as saved only when the server confirms", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    expect(of("voice-settings")).toEqual([{ settings: SETTINGS, saved: false }]);
    w.setVoice({ voice: "b", barge: true });
    expect(ws.json().at(-1)).toEqual({ type: "set_voice", voice: "b", barge: true });
    expect(of("voice-settings")).toHaveLength(1);                      // not yet
    ws.push({ type: "error", message: "unknown voice", code: "setting-rejected" });
    expect(of("voice-settings")).toHaveLength(1);
    expect(of("voice-error").at(-1)).toEqual({ code: "setting-rejected", message: "unknown voice" });
    ws.push({ type: "voice_settings", voice_settings: { ...SETTINGS, voice: "b", barge: true }, saved: true });
    expect(of("voice-settings").at(-1)).toEqual({ settings: { ...SETTINGS, voice: "b", barge: true }, saved: true });
  });

  it("gives every error a code", async () => {
    MyVoiceWidget.openMic = async () => { throw Object.assign(new Error("denied"), { name: "NotAllowedError" }); };
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.setHandsfree(true);
    await tick();
    expect(of("voice-error").at(-1)).toMatchObject({ code: "mic-blocked" });
    expect(lastStatus()).toMatchObject({ state: "error", code: "mic-blocked" });
    ws.push({ type: "error", message: "boom" });
    expect(of("voice-error").at(-1)).toEqual({ code: "server", message: "boom" });
    ws.drop(4401);                                                     // no getToken
    await tick();
    expect(of("voice-error").at(-1)).toMatchObject({ code: "token-expired" });
    expect(lastStatus()).toMatchObject({ state: "error", code: "token-expired" });
  });

  it("says unreachable when it never connected, and shows reconnecting as disconnected", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      mount();
      FakeSocket.all[0].drop(1006);
      expect(lastStatus()).toMatchObject({ state: "error", code: "disconnected" });
      for (let i = 1; i <= 5; i++) {
        await vi.advanceTimersByTimeAsync(1000 * 2 ** (i - 1));
        FakeSocket.all[i].drop(1006);
      }
      expect(of("voice-error").at(-1)).toMatchObject({ code: "unreachable" });
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("voice-mode", () => {
  it("reports the session's mode and profile once after the first state, then only when they change", () => {
    mount();
    const ws = FakeSocket.all[0];
    ready(ws, { mode: "dictate" });
    expect(of("voice-mode")).toEqual([{ mode: "dictate", profile_used: null }]);
    ws.push({ type: "state", state: "drafting", mode: "dictate", profile_used: null });
    expect(of("voice-mode")).toHaveLength(1);
    ws.push({ type: "state", state: "idle", mode: "converse", profile_used: null });
    ws.push({ type: "state", state: "drafting", mode: "converse", profile_used: "claude-auto" });
    ws.push({ type: "state", state: "idle", mode: "converse", profile_used: "claude-auto" });
    expect(of("voice-mode")).toEqual([
      { mode: "dictate", profile_used: null },
      { mode: "converse", profile_used: null },
      { mode: "converse", profile_used: "claude-auto" },
    ]);
  });

  it("is raised again after a reconnect", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    try {
      mount();
      ready(FakeSocket.all[0], { mode: "converse" });
      FakeSocket.all[0].drop(1006);
      await vi.advanceTimersByTimeAsync(1000);
      expect(FakeSocket.all).toHaveLength(2);
      ready(FakeSocket.all[1], { mode: "converse" });
      expect(of("voice-mode")).toEqual([
        { mode: "converse", profile_used: null },
        { mode: "converse", profile_used: null },
      ]);
    } finally {
      vi.useRealTimers();
    }
  });
});

describe("status follows the player", () => {
  it("preparing until a chunk plays, speaking n of N per chunk, idle after", async () => {
    mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    events = [];
    ws.push(speech("a", 2, { ref: "mv-1" }));
    expect(lastStatus()).toEqual({ state: "preparing", id: "a", n: 1, total: 2, kind: "reply", ref: "mv-1" });
    ws.push(audio("a", 0, 2, { ref: "mv-1" }));
    expect(started).toEqual(["a0"]);
    expect(lastStatus()).toEqual({ state: "speaking", id: "a", n: 1, total: 2, kind: "reply", ref: "mv-1" });
    end(0);                                                            // chunk 2 is still being made
    expect(lastStatus()).toEqual({ state: "preparing", id: "a", n: 2, total: 2, kind: "reply", ref: "mv-1" });
    ws.push(audio("a", 1, 2, { ref: "mv-1" }));
    expect(lastStatus()).toEqual({ state: "speaking", id: "a", n: 2, total: 2, kind: "reply", ref: "mv-1" });
    end(1);
    expect(lastStatus()).toEqual({ state: "idle" });
    expect(statuses().map((s) => s.state)).toEqual(["preparing", "speaking", "preparing", "speaking", "idle"]);
  });

  it("listening while the user talks, with mode and hands-free", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.talk();
    await tick();
    expect(ws.json().some((m) => m.type === "utterance_start")).toBe(true);
    expect(lastStatus()).toEqual({ state: "listening", mode: "converse", handsfree: false });
    w.talk();
    expect(ws.json().at(-1)).toEqual({ type: "utterance_end" });
    expect(lastStatus()).toEqual({ state: "waiting" });
  });
});

describe("D: waiting", () => {
  async function handsfreeWaiting(settings = {}) {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws, { settings });
    w.setHandsfree(true);
    await tick();
    onFrame(voiced()); onFrame(voiced());
    for (let i = 0; i < 11; i++) onFrame(quiet());
    expect(ws.json().at(-1)).toEqual({ type: "utterance_end" });
    ws.push({ type: "user_final", text: "send it" });
    ws.push({ type: "sent", ref: "mv-1", draft_version: 1 });
    ws.push({ type: "state", state: "awaiting_reply", mode: "converse", profile_used: null });
    return { w, ws };
  }

  it("ignores the mic completely while the crew works, even with barge on and speech playing", async () => {
    const { ws } = await handsfreeWaiting({ barge: true });
    expect(lastStatus()).toEqual({ state: "waiting" });
    ws.push(speech("n", 1, { kind: "notice" }));
    ws.push(audio("n", 0, 1, { kind: "notice" }));                     // "sent" notice plays
    const before = ws.sent.length;
    for (let i = 0; i < 10; i++) onFrame(loud());
    end(0);
    for (let i = 0; i < 10; i++) onFrame(loud());
    expect(ws.sent.length).toBe(before);
    expect(lastStatus()).toEqual({ state: "waiting" });
  });

  it("ignores the mic while a message sent with send() awaits its reply, though hands-free was listening", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.setHandsfree(true);
    await tick();
    w.send();                                                          // the Send button, mid-listening
    ws.push({ type: "sent", ref: "mv-1", draft_version: 1 });
    ws.push({ type: "state", state: "awaiting_reply", mode: "converse", profile_used: null });
    expect(lastStatus()).toEqual({ state: "waiting" });
    for (let i = 0; i < 10; i++) onFrame(voiced());
    expect(ws.json().some((m) => m.type === "utterance_start")).toBe(false);
  });

  it("stopWaiting listens again; the reply still comes", async () => {
    const { w, ws } = await handsfreeWaiting();
    w.stopWaiting();
    expect(lastStatus()).toEqual({ state: "listening", mode: "converse", handsfree: true });
    onFrame(voiced()); onFrame(voiced());
    expect(ws.json().at(-1)).toEqual({ type: "utterance_start" });
  });

  it("listens again when the reply has come", async () => {
    const { ws } = await handsfreeWaiting();
    ws.push({ type: "state", state: "idle", mode: "converse", profile_used: null });
    expect(lastStatus()).toEqual({ state: "listening", mode: "converse", handsfree: true });
    onFrame(voiced()); onFrame(voiced());
    expect(ws.json().at(-1)).toEqual({ type: "utterance_start" });
  });
});

describe("interrupt by speaking", () => {
  it("is off by default", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.setHandsfree(true);
    await tick();
    ws.push(speech("a", 1));
    ws.push(audio("a", 0, 1));
    for (let i = 0; i < 10; i++) onFrame(loud());
    expect(ws.json().some((m) => m.type === "utterance_start")).toBe(false);
  });

  it("follows the session's barge setting", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws, { settings: { barge: true } });
    w.setHandsfree(true);
    await tick();
    ws.push(speech("a", 1));
    ws.push(audio("a", 0, 1));
    for (let i = 0; i < 3; i++) onFrame(loud());
    expect(ws.json().some((m) => m.type === "utterance_start")).toBe(true);
    expect(of("voice-status").some((s) => s.state === "not-spoken" && s.reason === "interrupted" && s.id === "a"))
      .toBe(true);
  });
});

describe("G: kept audio and replay", () => {
  it("stopSpeaking keeps the audio; replay plays it from the cache", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push(speech("a", 2, { ref: "mv-1" }));
    ws.push(audio("a", 0, 2, { ref: "mv-1" }));
    w.stopSpeaking();
    expect(lastStatus()).toEqual({ state: "not-spoken", id: "a", kind: "reply", ref: "mv-1", reason: "interrupted" });
    ws.push(audio("a", 1, 2, { ref: "mv-1" }));                        // arrives after: kept, not played
    expect(started).toEqual(["a0"]);
    w.replay({ id: "a", text: "text of a" });
    await tick();
    expect(started).toEqual(["a0", "a0"]);
    end(1);
    expect(started).toEqual(["a0", "a0", "a1"]);
    expect(fetched.some((f) => f.url.endsWith("/v1/tts"))).toBe(false);
  });

  it("replay of a text not fully cached synthesizes it with the session's voice and speed", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws, { settings: { voice: "b", speed: 1.2 } });
    w.replay({ id: "gone", text: "hello there" });
    await tick(); await tick(); await tick();
    expect(fetched.filter((f) => f.url.endsWith("/v1/tts")).map((f) => f.body))
      .toEqual([{ text: "hello there", voice: "b", speed: 1.2 }]);
    expect(started).toEqual(["synth"]);
    expect(lastStatus()).toMatchObject({ state: "speaking", id: "gone", n: 1, total: 1 });
  });

  it("keeps the last 10 texts, oldest evicted first", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws, { settings: { tts_enabled: false } });                   // nothing plays; all is kept
    for (let i = 0; i < 11; i++) {
      ws.push(speech(`t${i}`, 1));
      ws.push(audio(`t${i}`, 0, 1));
    }
    w.replay({ id: "t1", text: "x" });
    await tick();
    expect(started).toEqual(["t10"]);                                  // t1, chunk 0: from the cache
    w.replay({ id: "t0", text: "first" });
    await tick(); await tick(); await tick();
    expect(fetched.filter((f) => f.url.endsWith("/v1/tts")).map((f) => f.body.text)).toEqual(["first"]);
  });

  it("readInstead drops the text and tells the server to stop making it", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push(speech("a", 3));
    w.readInstead();                                                   // in E: nothing played yet
    expect(ws.json().at(-1)).toEqual({ type: "speech_cancel", id: "a" });
    expect(lastStatus()).toEqual({ state: "not-spoken", id: "a", kind: "reply", reason: "read-instead" });
    ws.push(audio("a", 0, 3));
    expect(started).toEqual([]);
  });

  it("a reply not spoken because read-aloud is off says so, with its id", () => {
    mount();
    const ws = FakeSocket.all[0];
    ready(ws, { settings: { tts_enabled: false } });
    ws.push({ type: "reply", ref: "mv-1", raw: "done", spoken: "done!", source: "hook", id: "r1" });
    expect(lastStatus()).toEqual({ state: "not-spoken", id: "r1", kind: "reply", ref: "mv-1", reason: "tts-off" });
  });

  it("a failed synthesis is not-spoken failed", () => {
    mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    ws.push(speech("a", 2));
    ws.push({ type: "error", message: "text to speech failed", code: "tts-failed", id: "a" });
    expect(of("voice-error").at(-1)).toEqual({ code: "tts-failed", message: "text to speech failed" });
    expect(lastStatus()).toEqual({ state: "not-spoken", id: "a", kind: "reply", reason: "failed" });
  });
});

describe("H: one tab speaks", () => {
  it("an observer shows other-tab, refuses to talk, and can take over", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws, { owner: false });
    expect(lastStatus()).toEqual({ state: "other-tab" });
    w.talk();
    await tick();
    expect(ws.json().some((m) => m.type === "utterance_start")).toBe(false);
    expect(of("voice-error").at(-1)).toMatchObject({ code: "not-owner" });
    ws.push({ type: "reply", ref: "mv-1", raw: "done", spoken: "done!", source: "hook", id: "r1" });
    expect(of("voice-status").some((s) => s.state === "not-spoken" && s.reason === "other-tab")).toBe(true);
    w.takeover();
    expect(ws.json().at(-1)).toEqual({ type: "claim" });
    ws.push({ type: "voice_owner", owner: true });
    expect(lastStatus()).toEqual({ state: "idle" });
  });

  it("losing the voice stops the mic and the player", async () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.setHandsfree(true);
    await tick();
    expect(micOpen).toBe(1);
    ws.push(speech("a", 2));
    ws.push(audio("a", 0, 2));
    ws.push({ type: "voice_owner", owner: false });
    expect(micOpen).toBe(0);
    expect(of("voice-status").some((s) => s.state === "not-spoken" && s.id === "a" && s.reason === "other-tab"))
      .toBe(true);
    expect(lastStatus()).toEqual({ state: "other-tab" });
    ws.push(audio("a", 1, 2));
    expect(started).toEqual(["a0"]);
  });
});

describe("auto-send", () => {
  it("raises the countdown and its end, sends the settings and can cancel", () => {
    const w = mount();
    const ws = FakeSocket.all[0];
    ready(ws);
    w.setVoice({ autosend: true, autosend_ms: 2000 });
    expect(ws.json().at(-1)).toEqual({ type: "set_voice", autosend: true, autosend_ms: 2000 });
    ws.push({ type: "autosend", in_ms: 2400, draft_version: 3 });
    w.cancelAutosend();
    expect(ws.json().at(-1)).toEqual({ type: "autosend_cancel" });
    ws.push({ type: "autosend_cancel", reason: "tap" });
    expect(of("voice-autosend")).toEqual([{ in_ms: 2400, draft_version: 3 }]);
    expect(of("voice-autosend-cancel")).toEqual([{ reason: "tap" }]);
  });
});

describe("a draft from an earlier connection", () => {
  function open(mode: string, draft: string | null = "from before") {
    mount();
    const ws = FakeSocket.all[0];
    ws.open();
    ws.push({ type: "ready", session: { id: "s1", mode, voice_settings: {} },
              draft: draft === null ? null : { version: 3, text: draft }, turns: [] });
    ws.push({ type: "state", state: "drafting", mode, profile_used: null });
    return ws;
  }
  const state = (ws: FakeSocket, mode: string) => ws.push({ type: "state", state: "drafting", mode, profile_used: null });

  it("is shown at once in converse", () => {
    open("converse");
    expect(of("voice-draft")).toEqual([{ version: 3, text: "from before" }]);
  });

  it("is shown after the mode is known, so that a host knows which mode it belongs to", () => {
    open("converse");
    const names = events.map(([n]) => n);
    expect(names.indexOf("voice-mode")).toBeLessThan(names.indexOf("voice-draft"));
  });

  it("is not raised outside converse: dictate's is taken into the box by the host", () => {
    open("talk-through");
    expect(of("voice-draft")).toEqual([]);
  });

  it("is shown when the mode becomes converse", () => {
    const ws = open("dictate");
    state(ws, "converse");
    expect(of("voice-draft")).toEqual([{ version: 3, text: "from before" }]);
  });

  it("is not shown again by later states", () => {
    const ws = open("converse");
    state(ws, "converse");
    expect(of("voice-draft")).toHaveLength(1);
  });

  it.each(["final", "sent"])("is forgotten once it is %s", (type) => {
    const ws = open("dictate");
    ws.push(type === "final" ? { type, text: "from before" } : { type, ref: "r", draft_version: 3 });
    state(ws, "converse");
    expect(of("voice-draft")).toEqual([]);
  });

  it("is not raised when there is none", () => {
    open("converse", null);
    expect(of("voice-draft")).toEqual([]);
  });
});
