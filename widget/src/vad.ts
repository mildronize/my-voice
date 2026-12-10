// Energy VAD over 100 ms frames: ends an utterance on silence, and lets the user interrupt
// the spoken reply. Ported from the voice-prompt spike, with the settings Mild tuned.

export type Phase = "idle" | "listening" | "speech" | "thinking" | "speaking";

export type VadEvent =
  | { type: "start" | "barge"; frames: Float32Array[] }
  | { type: "audio"; frames: Float32Array[] }
  | { type: "end"; frames: Float32Array[] }
  | null;

const FRAME_MS = 100;
const PREROLL = 4;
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
        return this.bargeFrames >= 3 ? this.begin("barge") : null;
      }
      case "listening": {
        if (!loud) this.floor = 0.95 * this.floor + 0.05 * rms;
        this.remember(f);
        this.loudFrames = loud ? this.loudFrames + 1 : 0;
        return this.loudFrames >= 2 ? this.begin("start") : null;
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
    if (this.preroll.length > PREROLL) this.preroll.shift();
  }

  private begin(type: "start" | "barge"): VadEvent {
    const frames = this.preroll;
    this.reset("speech");
    return { type, frames };
  }
}
