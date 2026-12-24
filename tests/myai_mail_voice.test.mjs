import test from 'node:test';
import assert from 'node:assert/strict';
import { createMailVoiceCapture } from '../myai/web/js/myaiMailVoice.js';

class FakeProcessor {
  connect() {}
  disconnect() {}
  emit() {
    const input = new Float32Array(6000).fill(0.2);
    this.onaudioprocess({inputBuffer:{getChannelData:() => input}, outputBuffer:{getChannelData:() => new Float32Array(10)}});
  }
}
class FakeContext {
  constructor() { FakeContext.last = this; }
  sampleRate = 16000;
  destination = {};
  async resume() { await (FakeContext.resumeHook?.() || Promise.resolve()); }
  createMediaStreamSource() { return {connect:processor => { this.processor = processor; }, disconnect() {}}; }
  createScriptProcessor() { this.processor = new FakeProcessor(); return this.processor; }
  async close() {}
}

function fixture(transcribe, getUserMedia = async () => ({getTracks:() => [{stop(){}}]})) {
  const previous = {window:globalThis.window, navigator:globalThis.navigator, document:globalThis.document};
  const window = new EventTarget();
  Object.assign(window, {AudioContext:FakeContext, dispatchEvent:EventTarget.prototype.dispatchEvent});
  Object.defineProperty(globalThis, 'window', {configurable:true, value:window});
  Object.defineProperty(globalThis, 'document', {configurable:true, value:Object.assign(new EventTarget(), {hidden:false})});
  FakeContext.resumeHook = null;
  Object.defineProperty(globalThis, 'navigator', {configurable:true, value:{mediaDevices:{getUserMedia}}});
  let scope = {accountId:'mailbox-a', sourceId:'message-a', sessionId:'session-a', revision:1};
  const transcripts = [], states = [];
  const capture = createMailVoiceCapture({getScope:() => scope, isCurrent:value => JSON.stringify(value) === JSON.stringify(scope),
    onTranscript:text => transcripts.push(text), onState:text => states.push(text), transcribe});
  return {capture, transcripts, states, setScope:value => { scope = value; }, restore:() => {
    if (previous.window === undefined) delete globalThis.window; else Object.defineProperty(globalThis, 'window', {configurable:true, value:previous.window});
    if (previous.navigator === undefined) delete globalThis.navigator; else Object.defineProperty(globalThis, 'navigator', {configurable:true, value:previous.navigator});
    if (previous.document === undefined) delete globalThis.document; else Object.defineProperty(globalThis, 'document', {configurable:true, value:previous.document});
  }, setResumeHook:fn => { FakeContext.resumeHook = fn; }};
}

test('private mail dictation fills only its caller after a valid local transcription', async () => {
  const f = fixture(async audio => {
    assert.equal(new DataView(audio).getUint32(24, true), 16000);
    return 'Wann kommt das Paket?';
  });
  try {
    await f.capture.start();
    window.dispatchEvent(new Event('myai:mail-voice-capture-start'));
    // The fake microphone processor is exposed through the fake context factory.
    const ctx = FakeContext.last;
    ctx?.processor?.emit();
    await f.capture.start();
    assert.deepEqual(f.transcripts, ['Wann kommt das Paket?']);
    assert.match(f.states.at(-1), /prüfe den Text/);
  } finally { f.capture.cancel(); f.restore(); }
});

test('mail context change during recognition discards the transcript', async () => {
  let resolve;
  const f = fixture(() => new Promise(done => { resolve = done; }));
  try {
    await f.capture.start();
    const ctx = FakeContext.last;
    ctx.processor.emit();
    const pending = f.capture.start();
    f.setScope({accountId:'mailbox-b', sourceId:null, sessionId:'session-b', revision:2});
    resolve('private text');
    await pending;
    assert.deepEqual(f.transcripts, []);
    assert.equal(f.states.at(-1), 'Sprache wird lokal erkannt …');
    assert.equal(f.capture.busy(), false);
  } finally { f.capture.cancel(); f.restore(); }
});

test('stopping while microphone permission is pending cancels safely and allows a fresh recording', async () => {
  let resolvePermission, calls = 0, stopped = 0;
  const f = fixture(async () => 'fresh transcript', () => {
    calls++;
    if (calls === 1) return new Promise(resolve => { resolvePermission = resolve; });
    return Promise.resolve({getTracks:() => [{stop(){}}]});
  });
  try {
    const opening = f.capture.start();
    await Promise.resolve();
    await f.capture.stop();
    assert.equal(f.capture.busy(), false);
    resolvePermission({getTracks:() => [{stop(){stopped++;}}]});
    await opening;
    assert.equal(stopped, 1);
    await f.capture.start();
    FakeContext.last.processor.emit();
    await f.capture.stop();
    assert.deepEqual(f.transcripts, ['fresh transcript']);
  } finally { f.capture.cancel(); f.restore(); }
});

test('backgrounded mail dictation releases audio and ignores a late transcription', async () => {
  let stopped = 0, signal, resolve;
  const f = fixture((audio, abortSignal) => new Promise(done => { signal = abortSignal; resolve = done; }),
    async () => ({getTracks:() => [{stop(){stopped++;}}]}));
  try {
    await f.capture.start();
    window.__myaiAndroidAudioForeground = false;
    window.dispatchEvent(new Event('myai:android-foreground'));
    assert.equal(document.hidden, false);
    assert.equal(stopped, 1);
    assert.equal(f.capture.busy(), false);
    await f.capture.start();
    assert.equal(f.capture.busy(), false);
    window.__myaiAndroidAudioForeground = true;
    window.dispatchEvent(new Event('myai:android-foreground'));
    assert.equal(f.capture.busy(), false);
    await f.capture.start();
    FakeContext.last.processor.emit();
    const pending = f.capture.stop();
    document.hidden = true;
    document.dispatchEvent(new Event('visibilitychange'));
    assert.equal(signal.aborted, true);
    resolve('late background text');
    await pending;
    assert.deepEqual(f.transcripts, []);
    assert.equal(f.capture.busy(), false);
    assert.equal(stopped, 2);
  } finally { f.capture.cancel(); f.restore(); }
});

test('cancel during delayed AudioContext resume cleans once and permits restart', async () => {
  let resumeResolve, stopped = 0, closes = 0;
  FakeContext.prototype.close = async function() { closes++; };
  const f = fixture(async () => 'after restart', async () => ({getTracks:() => [{stop(){stopped++;}}]}));
  f.setResumeHook(() => new Promise(resolve => { resumeResolve = resolve; }));
  try {
    const opening = f.capture.start();
    await Promise.resolve(); await Promise.resolve();
    await f.capture.stop();
    resumeResolve();
    await opening;
    assert.equal(f.capture.busy(), false);
    assert.equal(stopped, 1);
    assert.equal(closes, 1);
    f.setResumeHook(null);
    await f.capture.start();
    FakeContext.last.processor.emit();
    await f.capture.stop();
    assert.deepEqual(f.transcripts, ['after restart']);
  } finally { f.capture.cancel(); f.restore(); FakeContext.prototype.close = async function() {}; }
});

test('a late transcript cannot overwrite the status of a newer capture', async () => {
  let resolveOld;
  const f = fixture(() => new Promise(resolve => { resolveOld = resolve; }));
  try {
    await f.capture.start();
    FakeContext.last.processor.emit();
    const oldRecognition = f.capture.stop();
    f.capture.cancel('old capture cancelled');
    await f.capture.start();
    const newerStatus = f.states.at(-1);
    resolveOld('stale');
    await oldRecognition;
    assert.equal(f.states.at(-1), newerStatus);
    assert.deepEqual(f.transcripts, []);
    assert.equal(f.capture.busy(), true);
  } finally { f.capture.cancel(); f.restore(); }
});
