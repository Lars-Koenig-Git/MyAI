// Sprachmodus E3: Silero VAD in the browser tells speech from noise for
// speaking pauses, interrupting and the name mode. The pinned files come from this MyAI
// (/api/myai/voice/vad/, checked by SHA-256 there). If they are missing or the model
// fails, the voice keeps its loudness check (VoiceActivityGate without a probability).
const BASE = '/api/myai/voice/vad/';
const RATE = 16000;
const CHUNK = 512; // 32 ms at 16 kHz, the size Silero v5 expects
const CONTEXT = 64;
const BACKLOG = 8; // never fall behind real time by more than about a quarter second

// After a failed load the next try waits this long (the last value from then on): a short
// network trouble heals by itself, missing files are not asked for again and again.
const RETRY_AFTER_MS = [2000, 10000, 60000, 300000];

let engine = null;
let loaded = null;
let failures = 0;
let retryAt = 0;

// Loads once per page; resolves to the engine or null (then loudness stays, until a later try).
export function loadVad({importer = url => import(url), now = Date.now} = {}) {
  if (engine) return engine;
  const attempt = (async () => {
    try {
      // The runtime remembers a failed start, so a new try needs a fresh copy of it.
      const ort = await importer(BASE + 'ort.wasm.min.mjs' + (failures ? '?retry=' + failures : ''));
      ort.env.wasm.wasmPaths = BASE;
      ort.env.wasm.numThreads = 1; // no cross-origin isolation needed
      const session = await ort.InferenceSession.create(BASE + 'silero_vad.onnx', {executionProviders: ['wasm']});
      const ready = {ort, session};
      if (engine === attempt) loaded = ready;
      return ready;
    } catch {
      if (engine === attempt) {
        engine = null;
        retryAt = now() + RETRY_AFTER_MS[Math.min(failures, RETRY_AFTER_MS.length - 1)];
        failures++;
      }
      return null;
    }
  })();
  engine = attempt;
  return attempt;
}

// The engine if it is already there; otherwise starts loading it (after a failure not before its waiting time).
export function vadReady({now = Date.now, ...options} = {}) {
  if (!engine && now() >= retryAt) void loadVad({now, ...options});
  return loaded;
}

export function resetVad() { engine = null; loaded = null; failures = 0; retryAt = 0; }

// One stream per recording: its own model state, fed with the microphone's frames.
export class VadStream {
  constructor(vad, sourceRate) {
    this.vad = vad;
    this.ratio = sourceRate / RATE;
    this.input = new Float32Array(0);
    this.queue = [];
    this.pending = new Float32Array(0);
    this.state = new Float32Array(2 * 128);
    this.context = new Float32Array(CONTEXT);
    this.probability = null;
    this.failed = false;
    this.running = false;
  }

  // The latest speech probability, or null while unknown (then loudness decides).
  get speech() { return this.failed ? null : this.probability; }

  push(samples) {
    if (this.failed) return;
    const joined = new Float32Array(this.input.length + samples.length);
    joined.set(this.input); joined.set(samples, this.input.length);
    const count = Math.floor(joined.length / this.ratio);
    const out = new Float32Array(count);
    for (let i = 0; i < count; i++) {
      const start = Math.floor(i * this.ratio), end = Math.max(start + 1, Math.floor((i + 1) * this.ratio));
      let sum = 0;
      for (let j = start; j < end; j++) sum += joined[j];
      out[i] = sum / (end - start);
    }
    this.input = joined.slice(Math.floor(count * this.ratio));
    const all = new Float32Array(this.pending.length + out.length);
    all.set(this.pending); all.set(out, this.pending.length);
    let offset = 0;
    for (; offset + CHUNK <= all.length; offset += CHUNK) this.queue.push(all.slice(offset, offset + CHUNK));
    this.pending = all.slice(offset);
    if (this.queue.length > BACKLOG) this.queue.splice(0, this.queue.length - BACKLOG);
    if (!this.running) void this.drain();
  }

  async drain() {
    this.running = true;
    try {
      while (this.queue.length && !this.failed) {
        const chunk = this.queue.shift();
        const {ort, session} = this.vad;
        const input = new Float32Array(CONTEXT + CHUNK);
        input.set(this.context); input.set(chunk, CONTEXT);
        const result = await session.run({
          input: new ort.Tensor('float32', input, [1, CONTEXT + CHUNK]),
          state: new ort.Tensor('float32', this.state, [2, 1, 128]),
          sr: new ort.Tensor('int64', BigInt64Array.from([BigInt(RATE)]), []),
        });
        this.state = Float32Array.from(result.stateN.data);
        this.context = input.slice(-CONTEXT);
        const value = Number(result.output.data[0]);
        if (!Number.isFinite(value)) throw new Error('Ungültige Ausgabe');
        this.probability = value;
      }
    } catch {
      this.failed = true; // loudness decides from here on
    } finally {
      this.running = false;
    }
  }
}
