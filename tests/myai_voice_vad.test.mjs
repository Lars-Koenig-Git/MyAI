// Sprachmodus E3: Silero VAD decides speech instead of loudness; without it loudness stays.
import test from 'node:test';
import assert from 'node:assert/strict';
import { existsSync } from 'node:fs';
import { readFile } from 'node:fs/promises';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { PreRoll, VAD_KEEP, VAD_START, VoiceActivityGate } from '../myai/web/js/myaiVoiceFlow.js';
import { VadStream, loadVad, resetVad, vadReady } from '../myai/web/js/myaiVoiceVad.js';

test('with a speech probability loud noise does not start speech and quiet speech does', () => {
  const gate = new VoiceActivityGate();
  let now = 0;
  for (let i = 0; i < 20; i++) assert.equal(gate.update(0.3, now += 50, 0.05).started, false, 'a loud TV or knock is not speech');
  assert.equal(gate.speaking, false);
  let started = false;
  for (let i = 0; i < 4; i++) started ||= gate.update(0.01, now += 50, 0.9).started;
  assert.equal(started, true, 'quiet but clear speech starts');
  // Between the thresholds speech goes on (no flicker), under VAD_KEEP the pause counts.
  for (let i = 0; i < 20; i++) assert.equal(gate.update(0.3, now += 50, (VAD_START + VAD_KEEP) / 2).ended, false);
  let ended = false;
  for (let i = 0; i < 20 && !ended; i++) ended = gate.update(0.3, now += 50, 0.1).ended;
  assert.equal(ended, true, 'loud noise after speech still ends the phrase');
});

test('without a probability the loudness check works as before', () => {
  const gate = new VoiceActivityGate();
  let now = 0, started = false;
  for (let i = 0; i < 4; i++) started ||= gate.update(0.12, now += 50, null).started;
  assert.equal(started, true);
});

test('missing VAD files leave the voice on loudness', async () => {
  resetVad();
  assert.equal(await loadVad({importer: async () => { throw new Error('404'); }}), null);
  resetVad();
});

const workingRuntime = {env: {wasm: {}}, InferenceSession: {create: async () => ({run: async () => ({})})}};

test('a failed load is tried again later, not at once and not never', async () => {
  resetVad();
  let time = 1000;
  const urls = [];
  let online = false;
  const options = {now: () => time, importer: async url => { urls.push(url); if (!online) throw new Error('offline'); return workingRuntime; }};
  const settle = () => new Promise(resolve => setTimeout(resolve, 0));
  assert.equal(vadReady(options), null);
  vadReady(options);
  assert.equal(urls.length, 1, 'one load at a time');
  await settle();
  for (let i = 0; i < 50; i++) vadReady(options);
  assert.equal(urls.length, 1, 'no storm of requests while the files are missing');
  time += 2000; vadReady(options); await settle();
  assert.equal(urls.length, 2);
  time += 2000; vadReady(options); await settle();
  assert.equal(urls.length, 2, 'the second wait is longer');
  time += 3600000; online = true;
  vadReady(options); await settle();
  assert.ok(vadReady(options), 'after the trouble the speech model is there');
  assert.equal(new Set(urls).size, 3, 'each try gets a fresh copy of the runtime, which remembers a failed start');
  vadReady(options);
  assert.equal(urls.length, 3, 'loaded once, then kept');
  resetVad();
});

test('a failing model run falls back to loudness for that recording', async () => {
  const broken = {ort: {Tensor: class {}}, session: {run: async () => { throw new Error('kaputt'); }}};
  const stream = new VadStream(broken, 16000);
  stream.push(new Float32Array(2048));
  while (stream.running) await new Promise(resolve => setTimeout(resolve, 1));
  assert.equal(stream.failed, true);
  assert.equal(stream.speech, null);
});

// With the pinned files prepared (tools/prepare_vad_runtime.py) the real model rejects
// noise, a knock, silence and a hum; speech was measured separately (see the report).
const root = fileURLToPath(new URL('../runtime-assets/vad/', import.meta.url));
test('the real Silero model calls noise, knock, silence and hum no speech', {skip: !existsSync(root + 'silero_vad.onnx')}, async () => {
  const ort = await import(pathToFileURL(root + 'ort.wasm.min.mjs').href);
  ort.env.wasm.wasmPaths = pathToFileURL(root).href;
  ort.env.wasm.numThreads = 1;
  const session = await ort.InferenceSession.create(await readFile(root + 'silero_vad.onnx'));
  const rate = 48000, length = rate * 2;
  const signals = {
    noise: new Float32Array(length).map(() => (Math.random() * 2 - 1) * 0.2),
    silence: new Float32Array(length),
    hum: new Float32Array(length).map((_, i) => 0.3 * Math.sin(2 * Math.PI * 220 * i / rate)),
    knock: new Float32Array(length).map((_, i) => i > rate / 2 && i < rate / 2 + 6000 ? (Math.random() * 2 - 1) * Math.exp(-(i - rate / 2) / 900) : 0),
  };
  for (const [name, samples] of Object.entries(signals)) {
    const stream = new VadStream({ort, session}, rate);
    let voiced = 0, frames = 0;
    for (let i = 0; i < samples.length; i += 4096) {
      stream.push(samples.subarray(i, i + 4096));
      while (stream.running) await new Promise(resolve => setTimeout(resolve, 1));
      frames++; if ((stream.speech ?? 0) >= VAD_START) voiced++;
    }
    assert.equal(stream.failed, false, name);
    assert.ok(voiced / frames < 0.2, `${name}: ${voiced}/${frames} frames counted as speech`);
  }
});

test('the pre-roll counts back from the first detection and stays small in a long sentence', () => {
  const ring = new PreRoll(16000, 500);               // 500 ms before, 1.5 s kept
  const frame = index => new Float32Array(512).fill(index);
  for (let i = 0; i < 40; i++) ring.push(frame(i));
  ring.candidate(false);
  ring.push(frame(40)); ring.candidate(true);          // the detector is sure at frame 40
  ring.push(frame(41)); ring.candidate(true);
  const taken = ring.take();
  assert.equal(taken[0][0], 40 - 16, 'half a second (16 frames) before the first detection');
  assert.equal(taken.at(-1)[0], 41);
  assert.equal(ring.takenSize, taken.length * 512);
  for (let i = 42; i < 500; i++) { ring.push(frame(i)); ring.candidate(true); }
  assert.ok(ring.chunks.length <= 16 + 32 + 2, 'a long sentence does not grow the ring');
  ring.clear();
  assert.deepEqual(ring.take(), []);
});
