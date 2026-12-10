import { describe, expect, it } from "vitest";
import { downsample, toPcm16 } from "../src/audio";
import { Vad } from "../src/vad";

const frame = (level: number) => new Float32Array(1600).fill(level);
const quiet = frame(0.001), speech = frame(0.05), loud = frame(0.2);
const feed = (v: Vad, f: Float32Array, n: number) => Array.from({ length: n }, () => v.frame(f));

describe("hands-free VAD", () => {
  it("starts after 200 ms of voice, with the preroll, and ends after 1.1 s of silence", () => {
    const v = new Vad();
    v.phase = "listening";
    expect(feed(v, quiet, 10).every((e) => e === null)).toBe(true);
    expect(v.frame(speech)).toBeNull();
    const start = v.frame(speech)!;
    expect(start.type).toBe("start");
    expect(start.type === "start" && start.frames.length).toBe(4);
    expect(v.phase).toBe("speech");
    expect(feed(v, quiet, 10).every((e) => e!.type === "audio")).toBe(true);
    expect(v.frame(quiet)!.type).toBe("end");
    expect(v.phase).toBe("thinking");
  });

  it("ignores the mic while the AI is thinking", () => {
    const v = new Vad();
    v.phase = "thinking";
    expect(feed(v, loud, 20).every((e) => e === null)).toBe(true);
  });

  it("barges in only on louder, longer speech while the AI is speaking", () => {
    const v = new Vad();
    v.phase = "speaking";
    expect(feed(v, speech, 20).every((e) => e === null)).toBe(true);
    expect(feed(v, loud, 2).every((e) => e === null)).toBe(true);
    expect(v.frame(loud)!.type).toBe("barge");
    expect(v.phase).toBe("speech");
  });

  it("does not barge in when barge-in is off", () => {
    const v = new Vad();
    v.bargeIn = false;
    v.phase = "speaking";
    expect(feed(v, loud, 20).every((e) => e === null)).toBe(true);
  });

  it("ends an utterance that never falls silent", () => {
    const v = new Vad();
    v.phase = "listening";
    const events = feed(v, speech, 700);
    expect(events.filter((e) => e?.type === "end")).toHaveLength(1);
  });
});

describe("audio conversion", () => {
  it("downsamples 48 kHz to 16 kHz and packs s16le with clipping", () => {
    expect(downsample(new Float32Array(4800), 48000)).toHaveLength(1600);
    const pcm = new DataView(toPcm16(new Float32Array([0, 1, -1, 2])));
    expect([0, 2, 4, 6].map((o) => pcm.getInt16(o, true))).toEqual([0, 32767, -32767, 32767]);
  });
});
