// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { createPlayer } from "../src/audio";

// Each `new Audio()` is one chunk starting to play; `end()` is the browser saying it finished.
class FakeAudio {
  static started: FakeAudio[] = [];
  onended: (() => void) | null = null;
  onerror: (() => void) | null = null;
  constructor(public src: string) {}
  play() { FakeAudio.started.push(this); return Promise.resolve(); }
  pause() {}
}
const names = new Map<string, string>();
const started = () => FakeAudio.started.map((a) => names.get(a.src));
const end = () => FakeAudio.started.at(-1)!.onended!();
let n = 0;

beforeEach(() => {
  vi.useFakeTimers();
  FakeAudio.started = [];
  names.clear();
  vi.stubGlobal("Audio", FakeAudio);
  vi.stubGlobal("URL", { createObjectURL: (b: Blob) => { const u = `blob:${n++}`; names.set(u, (b as any).name); return u; },
                         revokeObjectURL() {} });
  // name each blob after the base64 it came from, so a test can tell which chunk started
  vi.stubGlobal("Blob", class { name: string; constructor(parts: Uint8Array[]) { this.name = btoa(String.fromCharCode(...parts[0])); } });
});
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

const A0 = btoa("a0"), A1 = btoa("a1"), A2 = btoa("a2"), B0 = btoa("b0");

describe("pause between the chunks of one text", () => {
  it("waits the pause after a chunk ends when the next one is already there", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    p.play(A1, { id: "a", pause: 2000, last: true });
    end();
    vi.advanceTimersByTime(1999);
    expect(started()).toEqual([A0]);
    vi.advanceTimersByTime(1);
    expect(started()).toEqual([A0, A1]);
  });

  it("does not add the pause to a chunk that arrives after it is over", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    end();
    vi.advanceTimersByTime(3000);                 // synthesis took 3 s, longer than the pause
    p.play(A1, { id: "a", pause: 2000 });
    expect(started()).toEqual([A0, A1]);          // plays at 3 s, not 3 s + 2 s
  });

  it("plays a chunk that arrives mid-pause when the pause is over", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    end();
    vi.advanceTimersByTime(500);
    p.play(A1, { id: "a", pause: 2000 });
    vi.advanceTimersByTime(1499);
    expect(started()).toEqual([A0]);
    vi.advanceTimersByTime(1);
    expect(started()).toEqual([A0, A1]);
  });

  it("never pauses before a different text or after the last chunk", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    p.play(B0, { id: "b", pause: 2000 });
    end();
    expect(started()).toEqual([A0, B0]);
    end();
    vi.advanceTimersByTime(100);
    p.play(A1, { id: "a", pause: 2000, last: true });   // b's pause does not hold back a
    expect(started()).toEqual([A0, B0, A1]);
    end();
    p.play(A2, { id: "a", pause: 2000 });                // after a last chunk: no pause
    expect(started()).toEqual([A0, B0, A1, A2]);
  });

  it("a pause of 0, or no pause given, plays the next chunk at once", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 0 });
    p.play(A1, { id: "a", pause: 0 });
    end();
    expect(started()).toEqual([A0, A1]);
    p.play(A2);
    end();
    expect(started()).toEqual([A0, A1, A2]);
  });

  it("stop() during a pause cancels it: nothing plays afterwards and a new text starts at once", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    p.play(A1, { id: "a", pause: 2000 });
    end();
    p.stop();
    p.play(A2, { id: "a", pause: 2000 });         // even the same id: the pause is gone
    expect(started()).toEqual([A0, A2]);
    end();
    p.stop();
    vi.advanceTimersByTime(5000);
    expect(started()).toEqual([A0, A2]);          // the dropped a1 never plays
  });

  it("hold() during a pause keeps the next chunk until release()", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000 });
    p.play(A1, { id: "a", pause: 2000 });
    end();
    p.hold();
    vi.advanceTimersByTime(2000);
    expect(started()).toEqual([A0]);
    p.release();
    expect(started()).toEqual([A0, A1]);
  });

  it("is not idle during a pause, only when the text has nothing left to play", () => {
    const idle = vi.fn();
    const p = createPlayer(idle);
    p.play(A0, { id: "a", pause: 2000 });
    end();
    vi.advanceTimersByTime(1999);
    expect(idle).not.toHaveBeenCalled();
    vi.advanceTimersByTime(1);                    // the pause is over and nothing has come
    expect(idle).toHaveBeenCalledTimes(1);
    p.play(A1, { id: "a", pause: 2000, last: true });
    end();
    expect(idle).toHaveBeenCalledTimes(2);        // last chunk: idle at once
  });
});

describe("the voice's own silence at a join is part of the pause", () => {
  it("waits pause minus join silence", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000, joinSilence: 220 });
    p.play(A1, { id: "a", pause: 2000, joinSilence: 220 });
    end();
    vi.advanceTimersByTime(1779);
    expect(started()).toEqual([A0]);
    vi.advanceTimersByTime(1);
    expect(started()).toEqual([A0, A1]);
  });

  it("plays at once when the pause is no longer than the join silence", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 200, joinSilence: 220 });
    p.play(A1, { id: "a", pause: 200, joinSilence: 220 });
    end();
    expect(started()).toEqual([A0, A1]);
  });

  it("a late chunk is still not delayed further", () => {
    const p = createPlayer(() => {});
    p.play(A0, { id: "a", pause: 2000, joinSilence: 220 });
    end();
    vi.advanceTimersByTime(2500);
    p.play(A1, { id: "a", pause: 2000, joinSilence: 220 });
    expect(started()).toEqual([A0, A1]);
  });
});
