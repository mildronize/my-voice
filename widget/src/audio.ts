// Microphone -> AudioWorklet -> 100 ms frames of 16 kHz mono, and reply playback.

export function downsample(buf: Float32Array, from: number): Float32Array {
  if (from === 16000) return buf;
  const ratio = from / 16000;
  const out = new Float32Array(Math.floor(buf.length / ratio));
  for (let i = 0; i < out.length; i++) {
    const a = Math.floor(i * ratio);
    const b = Math.min(buf.length, Math.floor((i + 1) * ratio));
    let sum = 0;
    for (let j = a; j < b; j++) sum += buf[j];
    out[i] = sum / Math.max(1, b - a);
  }
  return out;
}

export function toPcm16(frame: Float32Array): ArrayBuffer {
  const out = new DataView(new ArrayBuffer(frame.length * 2));
  frame.forEach((x, i) => out.setInt16(i * 2, Math.round(Math.max(-1, Math.min(1, x)) * 32767), true));
  return out.buffer;
}

export interface Mic {
  close(): void;
}

const WORKLET = `class Tap extends AudioWorkletProcessor {
  process(inputs) { const ch = inputs[0][0]; if (ch) this.port.postMessage(ch.slice(0)); return true; } }
registerProcessor('my-voice-tap', Tap);`;

export async function openMic(onFrame: (frame: Float32Array) => void): Promise<Mic> {
  const stream = await navigator.mediaDevices.getUserMedia({
    audio: { channelCount: 1, echoCancellation: true, noiseSuppression: true, autoGainControl: true },
  });
  const ctx = new AudioContext();
  const url = URL.createObjectURL(new Blob([WORKLET], { type: "application/javascript" }));
  try {
    await ctx.audioWorklet.addModule(url);
  } catch (e) {
    stream.getTracks().forEach((t) => t.stop());
    void ctx.close();
    throw e;
  } finally {
    URL.revokeObjectURL(url);
  }
  const tap = new AudioWorkletNode(ctx, "my-voice-tap");
  let pending: Float32Array[] = [];
  let length = 0;
  tap.port.onmessage = (e: MessageEvent<Float32Array>) => {
    pending.push(e.data);
    length += e.data.length;
    if (length < ctx.sampleRate / 10) return;
    const all = new Float32Array(length);
    let offset = 0;
    for (const p of pending) {
      all.set(p, offset);
      offset += p.length;
    }
    pending = [];
    length = 0;
    onFrame(downsample(all, ctx.sampleRate));
  };
  ctx.createMediaStreamSource(stream).connect(tap);
  void ctx.resume();
  return {
    close() {
      tap.port.onmessage = null;
      stream.getTracks().forEach((t) => t.stop());
      void ctx.close();
    },
  };
}

export interface Chunk {
  /** The spoken text this chunk belongs to. */
  id?: string;
  /** Silence to keep after this chunk, before the next chunk of the same text. */
  pause?: number;
  /** The final chunk of its text: no pause after it. */
  last?: boolean;
  /** Which chunk of its text this is, from 0. */
  seq?: number;
  /** Silence the voice already leaves at a join (end of a chunk + start of the next): part of the pause. */
  joinSilence?: number;
}

export interface Player {
  readonly playing: boolean;
  held: boolean;
  play(wavBase64: string, chunk?: Chunk): void;
  stop(): void;
  /** Queue without playing (the user is talking), until release(). */
  hold(): void;
  release(): void;
}

/** Plays in arrival order. Between two chunks of one text it keeps `pause` ms of silence, of which
 * `joinSilence` is already in the audio, so it waits `pause - joinSilence` (at least 0) from the
 * end of the first: the next chunk starts when that wait is over AND it has arrived,
 * so a chunk that is still being synthesized is not delayed further. A different text does not
 * wait. No onIdle during a pause: the text is not over. */
export function createPlayer(onIdle: () => void, onStart?: (chunk: Chunk) => void): Player {
  const queue: { wav: string; chunk: Chunk }[] = [];
  let current: HTMLAudioElement | null = null;
  let url = "";
  let pausing: { id: string; timer: ReturnType<typeof setTimeout> } | null = null;
  const clear = () => {
    if (current) {
      current.onended = current.onerror = null;
      current.pause();
      current = null;
      URL.revokeObjectURL(url);
    }
  };
  const endPause = () => {
    if (pausing) clearTimeout(pausing.timer);
    pausing = null;
  };
  const next = () => {
    if (current || player.held) return;
    if (pausing) {
      if (queue.length === 0 || queue[0].chunk.id === pausing.id) return; // wait for the pause
      endPause(); // a new text does not wait
    }
    const item = queue.shift();
    if (item === undefined) return;
    const bytes = Uint8Array.from(atob(item.wav), (c) => c.charCodeAt(0));
    url = URL.createObjectURL(new Blob([bytes], { type: "audio/wav" }));
    current = new Audio(url);
    const done = () => {
      clear();
      const { id, pause = 0, last, joinSilence = 0 } = item.chunk;
      const wait = pause - joinSilence;
      if (id && wait > 0 && !last) {
        pausing = {
          id,
          timer: setTimeout(() => {
            pausing = null;
            next();
            if (!current) onIdle();
          }, wait),
        };
        next(); // only a different text can start now
        return;
      }
      next();
      if (!current) onIdle();
    };
    current.onended = current.onerror = done;
    onStart?.(item.chunk);
    current.play().catch(done);
  };
  const player: Player = {
    held: false,
    get playing() {
      return current !== null;
    },
    play(wav, chunk = {}) {
      queue.push({ wav, chunk });
      next();
    },
    stop() {
      queue.length = 0;
      endPause();
      clear();
    },
    hold() {
      player.held = true;
    },
    release() {
      player.held = false;
      next();
    },
  };
  return player;
}
