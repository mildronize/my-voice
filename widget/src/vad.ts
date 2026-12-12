// Energy VAD over 100 ms frames: ends an utterance on silence, and lets the user interrupt
// the spoken reply. Ported from the voice-prompt spike, with the settings Mild tuned.

export type Phase = "idle" | "listening" | "speech" | "thinking" | "speaking";

export type VadEvent =
  | { type: "start" | "barge"; frames: Float32Array[] }
  | { type: "audio"; frames: Float32Array[] }
  | { type: "end"; frames: Float32Array[] }
  | null;

const FRAME_MS = 100;
// Frames sent from before the run of loud frames that started the utterance. They are counted
// back from the run's first frame: counting from its last frame (as before) left only 100 ms
// before a barge-in and 200 ms before a start, and the first syllable was cut off.
const PREROLL = 3;
const START_FRAMES = 2;
const BARGE_FRAMES = 3;
const MAX_UTTERANCE_MS = 60_000;

export class Vad {
  phase: Phase = "idle";
  bargeIn = true;
  bargeMul = 5;
  hangMs = 1100;
  private floor = 0.005;
  private loudFrames = 0;
  private bargeFrames = 0;
  private silentMs = 0;
  private spokenMs = 0;
  private preroll: Float32Array[] = [];

  static rms(frame: Float32Array): number {
    let e = 0;
    for (const x of frame) e += x * x;
    return Math.sqrt(e / frame.length);
  }

  /** Forget any half-heard speech, e.g. when listening resumes. */
  reset(phase: Phase) {
    this.phase = phase;
    this.loudFrames = this.bargeFrames = this.silentMs = this.spokenMs = 0;
    this.preroll = [];
  }

  frame(f: Float32Array): VadEvent {
    const rms = Vad.rms(f);
    const threshold = Math.max(this.floor * 3, 0.012);
    const loud = rms > threshold;
    switch (this.phase) {
      case "speaking": {
        if (!this.bargeIn) return null;
        this.remember(f);
        // Louder and longer than normal speech, so the reply does not interrupt itself.
        this.bargeFrames = rms > threshold * this.bargeMul ? this.bargeFrames + 1 : 0;
        return this.bargeFrames >= BARGE_FRAMES ? this.begin("barge") : null;
      }
      case "listening": {
        if (!loud) this.floor = 0.95 * this.floor + 0.05 * rms;
        this.remember(f);
        this.loudFrames = loud ? this.loudFrames + 1 : 0;
        return this.loudFrames >= START_FRAMES ? this.begin("start") : null;
      }
      case "speech": {
        this.silentMs = loud ? 0 : this.silentMs + FRAME_MS;
        this.spokenMs += FRAME_MS;
        if (this.silentMs >= this.hangMs || this.spokenMs >= MAX_UTTERANCE_MS) {
          this.reset("thinking");
          return { type: "end", frames: [f] };
        }
        return { type: "audio", frames: [f] };
      }
      default:
        return null;
    }
  }

  private remember(f: Float32Array) {
    this.preroll.push(f);
    if (this.preroll.length > PREROLL + BARGE_FRAMES) this.preroll.shift();
  }

  private begin(type: "start" | "barge"): VadEvent {
    const run = type === "barge" ? BARGE_FRAMES : START_FRAMES;
    const frames = this.preroll.slice(-(run + PREROLL));
    this.reset("speech");
    return { type, frames };
  }
}
