import test from 'node:test';
import assert from 'node:assert/strict';
import { VoiceActivityGate, isVoiceEcho, outputDevice, outputRoute, voiceAddress, voiceEchoOf, speakableText, speechReplyLanguage, splitVoiceSendCommand, splitVoiceWakePhrase, takeSpeechSentences, voiceControl } from '../myai/web/js/myaiVoiceFlow.js';
import { initMyaiVoice, microphoneProblem, SEND_PAUSE_MS, TIMING_KEY } from '../myai/web/js/myaiVoice.js';

test('local VAD adapts to a quiet floor and waits through a speech pause', () => {
  const gate = new VoiceActivityGate({minimumSpeechMs: 150, endSilenceMs: 700});
  for (let t = 0; t < 2000; t += 100) gate.update(0.002, t);
  assert.ok(gate.threshold() < 0.02);
  let started = false;
  for (let t = 2100; t <= 2300; t += 100) { const state = gate.update(0.12, t); started = started || state.started; }
  assert.equal(started, true);
  for (let t = 2400; t < 3000; t += 100) assert.equal(gate.update(0.001, t).ended, false);
  const ended = gate.update(0.001, 3000);
  assert.equal(ended.ended, true);
  assert.ok(ended.duration >= 150);
});

test('spoken send accepts the persona name and leaves ordinary uses of los in the message', () => {
  assert.deepEqual(splitVoiceSendCommand('Was ist heute los? Jarvis, senden.', 'Jarvis'),
    {text: 'Was ist heute los?', send: true});
  assert.deepEqual(splitVoiceSendCommand('Was ist heute los?', 'Jarvis', true),
    {text: 'Was ist heute los?', send: false});
  assert.deepEqual(splitVoiceSendCommand('Das möchte ich an Jarvis senden.', 'Jarvis', true),
    {text: 'Das möchte ich an Jarvis senden.', send: false});
  assert.deepEqual(splitVoiceSendCommand('Los.', 'Jarvis'), {text: 'Los.', send: false});
  assert.deepEqual(splitVoiceSendCommand('Los.', 'Jarvis', true), {text: '', send: true});
  assert.deepEqual(splitVoiceSendCommand('Orion Plus, send it!', 'Orion Plus'), {text: '', send: true});
  assert.deepEqual(splitVoiceSendCommand('A.I. senden', 'A.I.'), {text: '', send: true});
  assert.deepEqual(splitVoiceSendCommand('My AI, los.', 'Jarvis'), {text: '', send: true});
  assert.deepEqual(splitVoiceSendCommand('Alfred, senden.', 'Jarvis'), {text: 'Alfred, senden.', send: false});
  assert.deepEqual(splitVoiceSendCommand('Öffne meinen Kalender. Senden.', 'Thorsten', true),
    {text: 'Öffne meinen Kalender.', send: true});
  assert.deepEqual(splitVoiceSendCommand('Torsten, senden.', 'Thorsten', true), {text: '', send: true});
});

test('wake phrase uses the selected name only as the initial address', () => {
  assert.equal(splitVoiceWakePhrase('Jarvis.', 'Jarvis'), '');
  assert.equal(splitVoiceWakePhrase('Torsten.', 'Thorsten'), '');
  assert.equal(splitVoiceWakePhrase('Hei Thorsten.', 'Thorsten'), '');
  assert.equal(splitVoiceWakePhrase('Thorsten, zeig meinen Kalender.', 'Torsten'), 'zeig meinen Kalender.');
  assert.equal(splitVoiceWakePhrase('Ich frage Torsten.', 'Thorsten'), null);
  assert.equal(splitVoiceWakePhrase('Torstens Kalender', 'Thorsten'), null);
  assert.equal(splitVoiceWakePhrase('Kosten.', 'Thorsten'), null);
  assert.equal(splitVoiceWakePhrase('Hey, JARVIS, zeig meinen Kalender.', 'Jarvis'), 'zeig meinen Kalender.');
  assert.equal(splitVoiceWakePhrase('Hallo Orion Plus! Was steht heute an?', 'Orion Plus'), 'Was steht heute an?');
  assert.equal(splitVoiceWakePhrase('My AI, kalender öffnen.', 'MyAI'), 'kalender öffnen.');
  assert.equal(splitVoiceWakePhrase('My AI, kalender öffnen.', 'Jarvis'), null);
  assert.equal(splitVoiceWakePhrase('Frag doch Jarvis.', 'Jarvis'), null);
  assert.equal(splitVoiceWakePhrase('Jarvison, zeig die Termine.', 'Jarvis'), null);
  assert.equal(splitVoiceWakePhrase("Jarvis' Termine", 'Jarvis'), null);
});

test('spoken controls require an isolated command and accept an optional address', () => {
  assert.equal(voiceControl('Torsten, stopp.', 'Thorsten'), 'stop');
  assert.equal(voiceControl('Stay awake!', 'Thorsten'), 'keep-awake');
  assert.equal(voiceControl('Bleib bitte wach.', 'Thorsten'), 'keep-awake');
  assert.equal(voiceControl('Keep listening.', 'Jarvis'), 'keep-awake');
  assert.equal(voiceControl('Gespräch beenden.', 'Thorsten'), 'end');
  assert.equal(voiceControl('Was heißt Gespräch beenden?', 'Thorsten'), null);
  assert.equal(voiceControl('Bleib Bach!', 'Thorsten'), null);
  // Assistants review no. 8: the briefing is read aloud without the model.
  assert.equal(voiceControl('Lies mir mein Briefing vor.', 'Thorsten'), 'briefing');
  assert.equal(voiceControl('Thorsten, lies mir bitte mein Morgenbriefing vor!', 'Thorsten'), 'briefing');
  assert.equal(voiceControl('Lies das Briefing für morgen vor', 'Thorsten'), 'briefing');
  assert.equal(voiceControl('Read me my briefing.', 'Jarvis'), 'briefing');
  assert.equal(voiceControl('Lies mir die Mail von Anna vor.', 'Thorsten'), null);
  assert.equal(voiceControl('Was steht in meinem Briefing?', 'Thorsten'), null);
});

test('automatic reply language requires five consecutive words and keeps mixed phrases stable', () => {
  assert.equal(speechReplyLanguage('Show me my appointments.', 'de'), 'de');
  assert.equal(speechReplyLanguage('Please show me my appointments.', 'de'), 'en');
  assert.equal(speechReplyLanguage('Zeige mir meine Termine.', 'en'), 'en');
  assert.equal(speechReplyLanguage('Zeige mir bitte meine Termine.', 'en'), 'de');
  assert.equal(speechReplyLanguage('Mach mir bitte ein Morning Briefing.', 'de'), 'de');
  assert.equal(speechReplyLanguage('Please show me my appointments, aber nur morgen.', 'de'), 'de');
  assert.equal(speechReplyLanguage('Alex Sarah David Taylor Morgan.', 'de'), 'de');
});

test('a link line inside MyAI is not read aloud, a link in a sentence keeps its words', () => {
  // Funktionsprüfung 3.12.: „Dokument öffnen“ and event links were read aloud with the answer.
  assert.deepEqual(takeSpeechSentences('Ich habe den Abschnitt ergänzt.\n\n[Dokument öffnen](#document-4b8e)\n', {final: true}).sentences,
    ['Ich habe den Abschnitt ergänzt.']);
  assert.deepEqual(takeSpeechSentences('Ich habe [Jonas anrufen](#event-76) eingetragen.', {final: true}).sentences,
    ['Ich habe Jonas anrufen eingetragen.']);
});

test('streaming speech waits for sentence boundaries and excludes private/code text', () => {
  assert.deepEqual(takeSpeechSentences('Der erste Satz ist da. ').sentences, ['Der erste Satz ist da.']);
  assert.deepEqual(takeSpeechSentences('Der erste Satz ist da.').sentences, []);
  assert.deepEqual(takeSpeechSentences('Treffen am 17. ').sentences, []);
  assert.deepEqual(takeSpeechSentences('Hallo, Jonas. Das ist').sentences, ['Hallo, Jonas.']);
  assert.deepEqual(takeSpeechSentences('Hallo. <think>intern', {final: true}).sentences, ['Hallo.']);
  assert.deepEqual(takeSpeechSentences('Antwort. ```js\nsecret()\n``` Ende!', {final: true}).sentences, ['Antwort.', 'Ende!']);
  assert.deepEqual(takeSpeechSentences('<tool_call>action</tool_call>Fertig.', {final: true}).sentences, ['Fertig.']);
  const splitThink = '<thi';
  assert.deepEqual(takeSpeechSentences(splitThink).sentences, []);
  assert.deepEqual(takeSpeechSentences(splitThink + 'nk>verborgener Satz. </think> Sichtbar.', {final: true}).sentences, ['Sichtbar.']);
  const splitFence = 'Antwort. ```ja';
  const beforeFenceClose = takeSpeechSentences(splitFence);
  assert.deepEqual(beforeFenceClose.sentences, []);
  assert.deepEqual(takeSpeechSentences(splitFence + 'vascript\nsecret()\n``` Weiter.', {final: true, from: beforeFenceClose.consumed}).sentences, ['Antwort.', 'Weiter.']);
});

test('German abbreviations, numbers and domains survive arbitrary delta boundaries', () => {
  const text = 'Dr. Meier nennt z. B. den 17.11.2026 um 10.30 Uhr. Version 1.8.0 kostet 3.14 Euro. Siehe example.org. 1. Tee 2. Kaffee. Ja!';
  const expected = takeSpeechSentences(text, {final: true}).sentences;
  assert.deepEqual(expected, ['Dr. Meier nennt z. B. den 17.11.2026 um 10.30 Uhr.', 'Version 1.8.0 kostet 3.14 Euro.', 'Siehe example.org.', '1. Tee 2. Kaffee.', 'Ja!']);
  for (let step = 1; step <= text.length; step++) {
    let raw = '', consumed = 0, result = [];
    for (let i = 0; i < text.length; i += step) {
      raw += text.slice(i, i + step);
      const parsed = takeSpeechSentences(raw, {from: consumed});
      consumed = parsed.consumed; result.push(...parsed.sentences);
    }
    result.push(...takeSpeechSentences(raw, {from: consumed, final: true}).sentences);
    assert.deepEqual(result, expected, `delta size ${step}`);
  }
  assert.deepEqual(takeSpeechSentences('Ja', {final: true}).sentences, ['Ja']);
});

test('Markdown labels and inline code retain whole words across deltas', () => {
  const texts = [
    'Siehe [Seite. Weiter](https://beispiel.de)',
    'Hier. [Dr. Weber und 3.14 Euro](https://beispiel.de). Fertig!',
    'Siehe [Seite. Weiter] ohne Link.',
    'Siehe `Seite. Weiter`',
    'Hier. `Dr. Weber und 3.14 Euro`. Fertig!',
    'Siehe `Seite. Weiter',
  ];
  for (const text of texts) {
    const expected = takeSpeechSentences(text, {final: true}).sentences.join(' ');
    const partitions = Array.from({length: text.length + 1}, (_, i) => [text.slice(0, i), text.slice(i)]);
    partitions.push([...text]);
    for (const chunks of partitions) {
      let raw = '', consumed = 0;
      const spoken = [];
      for (const chunk of chunks) {
        raw += chunk;
        const parsed = takeSpeechSentences(raw, {from: consumed});
        consumed = parsed.consumed;
        spoken.push(...parsed.sentences);
      }
      spoken.push(...takeSpeechSentences(raw, {from: consumed, final: true}).sentences);
      assert.equal(spoken.join(' '), expected, JSON.stringify(chunks));
    }
  }
});

function byId(root, id) { return root?.id === id ? root : root?.children?.map(child => byId(child, id)).find(Boolean); }

class MockElement {
  constructor(tag = 'div') { this.tagName = tag; this.children = []; this.listeners = {}; this.options = this.children; this.value = ''; this.hidden = false; this.checked = false; this.classList = {toggle() {}, add() {}, remove() {}}; this.style = {}; }
  append(...items) { this.children.push(...items); }
  after(item) { this.sibling = item; }
  before(item) { this.previous = item; }
  closest() { return this.parent; }
  setAttribute() {}
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  dispatch(name, extra = {}) { for (const fn of this.listeners[name] || []) fn({preventDefault() {}, stopImmediatePropagation() {}, ...extra}); }
  replaceChildren(...items) { this.children.splice(0, this.children.length, ...items); }
  removeAttribute() {}
}

class MockAudioContext {
  static instances = [];
  constructor() { this.sampleRate = 16000; this.closed = false; MockAudioContext.instances.push(this); }
  async resume() {}
  async close() { this.closed = true; }
  createMediaStreamSource() { return {connect() {}, disconnect() {}}; }
  createScriptProcessor() { this.processor = {connect() {}, disconnect() {}, onaudioprocess: null}; return this.processor; }
}

class MockAudio {
  static instances = [];
  static hold = false;
  static failure = '';
  constructor(src) { this.src = src; this.listeners = {}; this.ended = false; this.playbackRate = 1; MockAudio.instances.push(this); }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  async play() { this.started = true; if (MockAudio.failure === 'play') throw new Error('play rejected'); if (MockAudio.failure === 'error') queueMicrotask(() => { for (const fn of this.listeners.error || []) fn(); }); else if (!MockAudio.hold) this.end(); }
  end() { queueMicrotask(() => { this.ended = true; for (const fn of this.listeners.ended || []) fn(); }); }
  pause() { this.paused = true; }
}

function mockBrowser() {
  MockAudioContext.prototype.resume = async function() {};
  const button = new MockElement('button');
  const parent = new MockElement();
  button.parent = parent; button.parentElement = parent;
  const documentListeners = {};
  globalThis.document = {
    hidden: false,
    querySelector: selector => selector === '#voice-mode-btn' ? button : null,
    createElement: tag => new MockElement(tag),
    createTextNode: text => ({textContent: text}),
    addEventListener(name, callback) { (documentListeners[name] ||= []).push(callback); },
    dispatch(name, event) { for (const fn of documentListeners[name] || []) fn(event); },
  };
  const windowListeners = {};
  globalThis.window = {
    AudioContext: MockAudioContext,
    addEventListener(name, callback) { (windowListeners[name] ||= []).push(callback); },
    dispatch(name, detail) { for (const fn of windowListeners[name] || []) fn({detail}); },
    dispatchEvent() {},
  };
  globalThis.CustomEvent = class { constructor(type, options = {}) { this.type = type; this.detail = options.detail; } };
  Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {mediaDevices: {
    async getUserMedia() {
      const track = {stopped: false, stop() { this.stopped = true; }};
      const stream = {track, getTracks: () => [track]};
      mockBrowser.lastStream = stream;
      return stream;
    },
    async enumerateDevices() { return []; },
  }}});
  globalThis.Audio = MockAudio;
  globalThis.URL = {createObjectURL: () => 'blob:mock', revokeObjectURL() {}};
  MockAudioContext.instances = []; MockAudio.instances = []; MockAudio.hold = false; MockAudio.failure = '';
  return {button, document: globalThis.document};
}

function emit(context, value, count = 4) {
  const processor = context.processor;
  for (let n = 0; n < count; n++) {
    const samples = new Float32Array(2048).fill(value);
    processor.onaudioprocess({inputBuffer: {getChannelData: () => samples}});
  }
}

async function emitTimed(context, value, count) {
  const processor = context.processor;
  for (let n = 0; n < count; n++) {
    const samples = new Float32Array(2048).fill(value);
    processor.onaudioprocess({inputBuffer: {getChannelData: () => samples}});
    await new Promise(resolve => setTimeout(resolve, 130));
  }
}

async function until(predicate, message) {
  for (let i = 0; i < 100; i++) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 5));
  }
  assert.fail(message);
}

test('Android backgrounding stops audio without waiting for visibilitychange and requires a new tap', async () => {
  const {button, document} = mockBrowser();
  const originalFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ok:true, async json() {return {stt:true,tts:true};}});
  try {
    window.__myaiAndroidAudioForeground = true;
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft(){}});
    button.dispatch('click');
    await until(() => MockAudioContext.instances.length === 1, 'chat microphone did not start');
    const track = mockBrowser.lastStream.track;
    // Android may pause while the system microphone permission dialog is visible.
    window.__myaiAndroidForeground = false;
    window.dispatch('myai:android-foreground');
    assert.equal(track.stopped, false);
    window.__myaiAndroidAudioForeground = false;
    window.dispatch('myai:android-foreground');
    assert.equal(document.hidden, false);
    await until(() => track.stopped, 'native foreground signal did not stop the microphone');
    button.dispatch('click');
    window.__myaiAndroidAudioForeground = true;
    window.dispatch('myai:android-foreground');
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(MockAudioContext.instances.length, 1);
    button.dispatch('click');
    await until(() => MockAudioContext.instances.length === 2, 'new user tap did not restart capture');
  } finally {
    window.dispatch('myai:voice-stop');
    globalThis.fetch = originalFetch;
  }
});

test('foreground standby ignores unrelated audio, wakes by name, and re-arms after dialogue silence', async () => {
  const originalPerformance = globalThis.performance;
  const originalSetTimeout = globalThis.setTimeout, originalClearTimeout = globalThis.clearTimeout;
  let now = 1000, idleExpired;
  globalThis.performance = {now: () => now};
  globalThis.setTimeout = (fn, delay, ...args) => {
    if (delay === 60000) { idleExpired = fn; return fn; }
    return originalSetTimeout(fn, delay, ...args);
  };
  globalThis.clearTimeout = id => {
    if (id === idleExpired) idleExpired = null;
    else originalClearTimeout(id);
  };
  const {button} = mockBrowser();
  const requests = [], sent = [], spoken = [];
  let name = 'Jarvis';
  globalThis.fetch = async (url, options = {}) => {
    if (url.includes('/transcribe')) return new Promise(resolve => requests.push({url, options,
      reply: text => resolve({ok: true, async json() { return {text}; }})}));
    if (url.includes('/synthesize')) spoken.push(JSON.parse(options.body).text);
    return {ok: true, async blob() { return {}; }};
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, getAssistantName: () => name,
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const control = id => find(button.parent.sibling, 'myai-voice-' + id);
    assert.equal(control('wake').checked, false);
    assert.equal(MockAudioContext.instances.length, 0);
    control('wake').checked = true; control('wake').dispatch('change');
    await until(() => control('status').textContent.includes('„Jarvis“'), 'standby did not start');
    name = 'Orion'; window.dispatch('myai:persona-changed');
    assert.ok(control('status').textContent.includes('„Orion“'));
    name = 'Jarvis'; window.dispatch('myai:persona-changed');
    const context = MockAudioContext.instances[0];
    function frame(context, volume, delay = 128) { now += delay; emit(context, volume, 1); }
    function phrase(context) {
      for (let i = 0; i < 4; i++) frame(context, 0.15);
      frame(context, 0.001, 750);
    }
    frame(context, 0.001, 240000);
    assert.equal(requests.length, 0);
    for (let i = 0; i < 72; i++) frame(context, 0.15);
    frame(context, 0.001, 750);
    assert.equal(requests.length, 0, 'continuous audio must not queue truncated wake requests');
    phrase(context);
    await until(() => requests.length === 1, 'standby phrase not checked');
    assert.equal(requests[0].url, '/api/myai/voice/transcribe?language=de&standby=true');
    assert.ok(requests[0].options.body.byteLength < 32000, 'unrelated long or quiet audio was included');
    requests[0].reply('Ich habe mit Jarvis gesprochen.');
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(control('dialog').checked, false);
    assert.deepEqual(sent, []);
    phrase(context);
    await until(() => requests.length === 2, 'name not checked');
    requests[1].reply('Jarvis.');
    await until(() => MockAudioContext.instances.length === 2 && idleExpired, 'name did not open dialogue');
    assert.deepEqual(spoken, [], 'wake must not block the microphone with playback');
    assert.equal(control('dialog').checked, true);
    assert.deepEqual(sent, [], 'name alone must not send a message');
    idleExpired();
    await until(() => MockAudioContext.instances.length === 3, 'dialogue did not go back to standby');
    phrase(MockAudioContext.instances[2]);
    await until(() => requests.length === 3, 'same breath request not checked');
    requests[2].reply('Hey Jarvis, zeig mir meine Termine.');
    await until(() => MockAudioContext.instances.length === 4, 'dialogue did not resume after wake turn');
    assert.deepEqual(sent, ['zeig mir meine Termine.']);
    idleExpired();
    await until(() => MockAudioContext.instances.length === 5, 'standby did not resume');
    phrase(MockAudioContext.instances[4]);
    await until(() => requests.length === 4, 'expected a pending standby request');
    control('wake').checked = false; control('wake').dispatch('change');
    assert.equal(requests[3].options.signal.aborted, true);
    assert.equal(MockAudioContext.instances[4].closed, true);
    requests[3].reply('Jarvis, lösche alle Termine.');
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.deepEqual(sent, ['zeig mir meine Termine.']);
    control('wake').checked = true; control('wake').dispatch('change');
    await until(() => MockAudioContext.instances.length === 6, 'standby did not restart');
    phrase(MockAudioContext.instances[5]);
    await until(() => requests.length === 5, 'name not checked after standby resumed');
    requests[4].reply('Jarvis.');
    await until(() => MockAudioContext.instances.length === 7 && idleExpired, 'dialogue did not resume after waking again');
    document.hidden = true; document.dispatch('visibilitychange');
    assert.equal(control('wake').checked, false);
    assert.equal(MockAudioContext.instances[5].closed, true);
    assert.equal(MockAudioContext.instances[6].closed, true);
    await new Promise(resolve => setTimeout(resolve, 0));
    assert.equal(MockAudioContext.instances.length, 7, 'hidden app reopened the microphone');
  } finally {
    window.dispatch('myai:voice-stop');
    globalThis.performance = originalPerformance;
    globalThis.setTimeout = originalSetTimeout;
    globalThis.clearTimeout = originalClearTimeout;
  }
});

test('microphone capture starts a bodyless warmup and Stop aborts it', async () => {
  const {button} = mockBrowser();
  let warmup;
  globalThis.fetch = async (url, options) => {
    assert.equal(url, '/api/myai/voice/warmup');
    warmup = options;
    return new Promise(resolve => options.signal.addEventListener('abort', resolve, {once: true}));
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    sendMessage: async () => assert.fail('unexpected model request')});
  button.dispatch('click');
  await until(() => warmup, 'warmup missing');
  assert.equal(warmup.method, 'POST');
  assert.equal(warmup.body, undefined);
  assert.equal(warmup.signal.aborted, false);
  window.dispatch('myai:voice-stop');
  assert.equal(warmup.signal.aborted, true);
});

test('English transcription keeps its reply language and warms Windows Piper before the model reply', async () => {
  const {button} = mockBrowser();
  window.sessionStorage = new Map();
  const seen = [];
  window.sessionStorage.getItem = key => window.sessionStorage.get(key);
  window.sessionStorage.setItem = (key, value) => window.sessionStorage.set(key, value);
  navigator.userAgent = 'Windows NT';
  let language, warmup, finishRecognition;
  globalThis.fetch = async (url, options) => {
    if (url.endsWith('/transcribe?language=en')) {
      return new Promise(resolve => { finishRecognition = () => resolve({
        ok: true, async json() { return {text: 'What is on my calendar?'}; },
      }); });
    }
    if (url.endsWith('warmup?target=tts')) {
      warmup = options.signal;
      return new Promise(resolve => warmup.addEventListener('abort', resolve, {once: true}));
    }
    return {ok: true};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    sendMessage: async (text, options) => {
      assert.ok(warmup && !warmup.aborted);
      seen.push([text, options.responseLanguage]);
      return '';
    }});
  language = byId(button.parent.sibling, 'myai-voice-language');
  assert.deepEqual(language.options.map(option => option.value), ['de', 'en', 'auto']);
  language.value = 'en'; language.dispatch('change');
  assert.equal(window.sessionStorage.get('myai-voice-language'), 'en');
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor?.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15);
  button.dispatch('click');
  await until(() => finishRecognition, 'English recognition not requested');
  language.value = 'auto'; language.dispatch('change');
  finishRecognition();
  await until(() => seen.length, 'English answer not requested');
  assert.deepEqual(seen, [['What is on my calendar?', 'en']]);
  await until(() => warmup.aborted, 'voice preloading continued after the empty reply');
});

test('automatic recognition keeps one local request per turn while switching the reply in both directions', async () => {
  const {button} = mockBrowser();
  const phrases = ['Show me my appointments.', 'Please show me my appointments.',
    'Zeige mir meine Termine.', 'Zeige mir bitte meine Termine.'];
  const sent = [];
  let requests = 0;
  globalThis.fetch = async url => {
    if (url.includes('/transcribe')) {
      assert.ok(url.endsWith('language=auto'));
      const text = phrases[requests++];
      return {ok: true, async json() { return {text}; }};
    }
    return {ok: true};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    sendMessage: async (_, options) => {
      sent.push(options.responseLanguage);
      return '';
    },
  });
  const language = byId(button.parent.sibling, 'myai-voice-language');
  language.value = 'auto'; language.dispatch('change');
  for (let turn = 0; turn < phrases.length; turn++) {
    button.dispatch('click');
    await until(() => MockAudioContext.instances[turn]?.processor?.onaudioprocess, 'recording did not start');
    emit(MockAudioContext.instances[turn], 0.15);
    button.dispatch('click');
    await until(() => sent.length === turn + 1, 'spoken message not sent');
  }
  assert.equal(requests, 4);
  assert.deepEqual(sent, ['de', 'en', 'en', 'de']);
});

test('mock browser keeps push-to-talk local, speaks streamed sentence once, and supports rate', async () => {
  const {button} = mockBrowser();
  const sent = [], syntheses = [];
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Hallo MyAI'}; }};
    if (String(url).includes('/synthesize')) { syntheses.push(JSON.parse(options.body).text); return {ok: true, async blob() { return {}; }}; }
    throw new Error('unexpected request');
  };
  initMyaiVoice({
    prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Guten Tag. '); return 'Guten Tag.'; },
  });
  button.dispatch('click');
  await until(() => MockAudioContext.instances.length === 1 && MockAudioContext.instances[0].processor.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15);
  button.dispatch('click');
  await until(() => MockAudio.instances.length === 1 && syntheses.length === 1, 'local reply was not spoken');
  assert.deepEqual(sent, ['Hallo MyAI']);
  assert.deepEqual(syntheses, ['Guten Tag.']);
  assert.equal(MockAudio.instances[0].playbackRate, 1);
});

test('interrupting first streamed sentence prevents later sentences from playing', async () => {
  const {button} = mockBrowser();
  const syntheses = []; let stopped = 0;
  MockAudio.hold = true;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Unterbreche jetzt'}; }};
    if (String(url).includes('/synthesize')) { syntheses.push(JSON.parse(options.body).text); return {ok: true, async blob() { return {}; }}; }
    throw new Error('unexpected request');
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => { stopped++; },
    sendMessage: async (_text, {onDelta}) => { onDelta('Erster Satz. Zweiter Satz.'); return 'Erster Satz. Zweiter Satz.'; }});
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15);
  button.dispatch('click');
  await until(() => MockAudio.instances[0]?.started, 'first sentence did not start');
  button.dispatch('click');
  await until(() => stopped === 1 && MockAudioContext.instances.length === 2, 'interrupt did not stop reply and start recording');
  assert.deepEqual(syntheses, ['Erster Satz.', 'Zweiter Satz.']);
  assert.equal(MockAudio.instances.length, 1);
  window.dispatch('myai:voice-stop');
  await until(() => mockBrowser.lastStream.track.stopped, 'test microphone was not released');
});

test('visible dialogue option auto-sends after pause and stops on hidden tab', async () => {
  const {button, document} = mockBrowser();
  const sent = [];
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Ein synthetischer Satz.'}; }}
    : {ok: true, async blob() { return {}; }};
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true,
    sendMessage: async text => { sent.push(text); return 'Bestätigt.'; }, saveDraft() {}, stopReply: async () => {}});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling);
  assert.ok(checkbox);
  checkbox.checked = true; checkbox.dispatch('change');
  await until(() => MockAudioContext.instances.length === 1 && MockAudioContext.instances[0].processor.onaudioprocess, 'dialog capture did not start');
  const context = MockAudioContext.instances[0];
  await emitTimed(context, 0.15, 4);
  await emitTimed(context, 0.001, 7);
  await until(() => sent.length === 1 && MockAudio.instances.length >= 1, 'silence did not finish the voice turn');
  assert.deepEqual(sent, ['Ein synthetischer Satz.']);
  await until(() => MockAudioContext.instances.length >= 2, 'dialog did not resume after local speech');
  document.hidden = true; document.dispatch('visibilitychange');
  await until(() => mockBrowser.lastStream.track.stopped, 'hidden tab did not stop the microphone track');
});

test('continuation during pending recognition invalidates the partial transcript and retains both phrases', async () => {
  const {button} = mockBrowser();
  const requests = [], sent = [];
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return await new Promise(resolve => requests.push({options, resolve}));
    return {ok: true, async blob() { return {}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
  const context = MockAudioContext.instances[0];
  await emitTimed(context, 0.15, 4);
  await emitTimed(context, 0.001, 7);
  await until(() => requests.length === 1, 'first recognition missing');
  await emitTimed(context, 0.3, 4);
  assert.equal(requests[0].options.signal.aborted, true);
  requests[0].resolve({ok: true, async json() { return {text: 'Alter Teil'}; }});
  await emitTimed(context, 0.001, 7);
  await until(() => requests.length === 2, 'combined recognition missing');
  assert.deepEqual(sent, []);
  const pcm = new DataView(requests[1].options.body);
  const values = [];
  for (let i = 44; i < pcm.byteLength; i += 2) values.push(pcm.getInt16(i, true));
  assert.ok(values.some(value => value > 4000 && value < 6000), 'first phrase missing');
  assert.ok(values.some(value => value > 9000), 'continuation missing');
  requests[1].resolve({ok: true, async json() { return {text: 'Beide Teile'}; }});
  await until(() => sent.length === 1, 'combined transcript not sent');
  assert.deepEqual(sent, ['Beide Teile']);
  window.dispatch('myai:voice-stop');
});

test('stop during dialogue recognition discards even a late successful response', async () => {
  const {button} = mockBrowser();
  let request, resolveRequest; const sent = [];
  globalThis.fetch = async (_url, options) => await new Promise(resolve => { request = options; resolveRequest = resolve; });
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
  const context = MockAudioContext.instances[0];
  await emitTimed(context, 0.15, 4); await emitTimed(context, 0.001, 7);
  await until(() => request, 'recognition missing');
  window.dispatch('myai:voice-stop');
  assert.equal(request.signal.aborted, true);
  assert.equal(context.closed, true);
  resolveRequest({ok: true, async json() { return {text: 'Zu spät'}; }});
  await new Promise(resolve => setTimeout(resolve, 20));
  assert.deepEqual(sent, []);
});

test('dialogue recognition failure closes the retained microphone and sends nothing', async () => {
  const originalPerformance = globalThis.performance; let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser(); const sent = [];
    globalThis.fetch = async () => ({ok: false, async json() { return {detail: 'Erkennung fehlgeschlagen'}; }});
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const checkbox = find(button.parent.sibling, 'myai-voice-dialog'); checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const context = MockAudioContext.instances[0];
    for (const [value, time] of [[0.15, 1100], [0.15, 1250], [0.15, 1500], [0.001, 2250]]) { now = time; emit(context, value, 1); }
    const status = find(button.parent.sibling, 'myai-voice-status');
    await until(() => status.textContent?.includes('Erkennung fehlgeschlagen'), 'error was not shown');
    assert.equal(context.closed, true);
    assert.equal(mockBrowser.lastStream.track.stopped, true);
    assert.equal(checkbox.checked, false);
    assert.deepEqual(sent, []);
  } finally { globalThis.performance = originalPerformance; }
});

test('a headset can be selected for standby and unplugging stops the microphone', async () => {
  const {button} = mockBrowser();
  const media = navigator.mediaDevices;
  let devices = [];
  let change;
  media.addEventListener = (name, callback) => { if (name === 'devicechange') change = callback; };
  media.enumerateDevices = async () => devices;
  const getUserMedia = media.getUserMedia;
  let requested;
  media.getUserMedia = options => { requested = options; return getUserMedia(); };
  globalThis.fetch = async () => ({ok: true});
  initMyaiVoice({prepareRecording: async () => '', sendMessage: () => assert.fail('unexpected send'), canSend: () => true});
  const panel = button.parent.sibling;
  const microphone = panel.children.flatMap(node => node.children || []).find(node => node.id === 'myai-voice-input');
  const wake = panel.children.flatMap(node => node.children || []).find(node => node.id === 'myai-voice-wake');
  const status = panel.children.find(node => node.id === 'myai-voice-status');
  devices = [{kind: 'audioinput', deviceId: 'bluetooth-fixture', label: 'Test headset'}];
  await change();
  assert.equal(microphone.options[1].textContent, 'Test headset');
  microphone.value = 'bluetooth-fixture';
  wake.checked = true;
  wake.dispatch('change');
  await until(() => status.textContent.startsWith('Namensmodus aktiv.'), 'headset standby did not start');
  assert.deepEqual(requested.audio.deviceId, {exact: 'bluetooth-fixture'});
  const {track} = mockBrowser.lastStream;
  devices = [];
  await change();
  assert.equal(microphone.value, '');
  assert.equal(wake.checked, false);
  assert.equal(track.stopped, true);
  assert.match(status.textContent, /Gewähltes Mikrofon getrennt/);
});

test('microphone change aborts old recognition and serializes the next session', async () => {
  const originalPerformance = globalThis.performance; let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser(); const requests = [], sent = [];
    navigator.mediaDevices.enumerateDevices = async () => [
      {kind: 'audioinput', deviceId: 'second-device', label: 'Second microphone'},
    ];
    globalThis.fetch = async (url, options = {}) => {
      if (String(url).includes('/transcribe')) return await new Promise(resolve => requests.push({options, resolve}));
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const checkbox = find(button.parent.sibling, 'myai-voice-dialog');
    const microphone = find(button.parent.sibling, 'myai-voice-input');
    const phrase = context => { for (const [value, offset] of [[0.15, 100], [0.15, 250], [0.15, 500], [0.001, 1250]]) { now += offset; emit(context, value, 1); } };
    checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'first capture missing');
    phrase(MockAudioContext.instances[0]);
    await until(() => requests.length === 1, 'first recognition missing');
    microphone.value = 'second-device'; microphone.dispatch('change');
    assert.equal(requests[0].options.signal.aborted, true);
    checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[1]?.processor, 'second capture missing');
    phrase(MockAudioContext.instances[1]);
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(requests.length, 1, 'old recognition has not settled');
    requests[0].resolve({ok: true, async json() { return {text: 'Veraltet'}; }});
    await until(() => requests.length === 2, 'second recognition missing');
    assert.deepEqual(sent, []);
    requests[1].resolve({ok: true, async json() { return {text: 'Neuer Satz'}; }});
    await until(() => sent.length === 1, 'second sentence not sent');
    assert.deepEqual(sent, ['Neuer Satz']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = originalPerformance; }
});

test('continuation invalidates a recognition still queued behind an old session', async () => {
  const originalPerformance = globalThis.performance; let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser(); const requests = [], sent = [];
    globalThis.fetch = async (url, options = {}) => {
      if (String(url).includes('/transcribe')) return await new Promise(resolve => requests.push({options, resolve}));
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const checkbox = find(button.parent.sibling, 'myai-voice-dialog');
    const microphone = find(button.parent.sibling, 'myai-voice-input');
    const frame = (context, value, delay) => { now += delay; emit(context, value, 1); };
    const phrase = context => { frame(context, 0.15, 100); frame(context, 0.15, 150); frame(context, 0.15, 250); frame(context, 0.001, 750); };
    checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'first capture missing');
    phrase(MockAudioContext.instances[0]);
    await until(() => requests.length === 1, 'first recognition missing');
    microphone.dispatch('change'); checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[1]?.processor, 'second capture missing');
    const context = MockAudioContext.instances[1]; phrase(context);
    frame(context, 0.3, 100); frame(context, 0.3, 150);
    requests[0].resolve({ok: true, async json() { return {text: 'Veraltet'}; }});
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(requests.length, 1, 'invalidated queued transcript must not start');
    assert.deepEqual(sent, []);
    frame(context, 0.3, 150); frame(context, 0.001, 750);
    await until(() => requests.length === 2, 'combined recognition missing');
    const pcm = new DataView(requests[1].options.body); let first = false, continuation = false;
    for (let i = 44; i < pcm.byteLength; i += 2) {
      const value = pcm.getInt16(i, true); first ||= value > 4000 && value < 6000; continuation ||= value > 9000;
    }
    assert.ok(first && continuation, 'combined request must retain both phrases');
    requests[1].resolve({ok: true, async json() { return {text: 'Beide Teile'}; }});
    await until(() => sent.length === 1, 'combined text not sent');
    assert.deepEqual(sent, ['Beide Teile']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = originalPerformance; }
});

test('dialogue listens inside the one-minute idle limit and then stops', async () => {
  const originalPerformance = globalThis.performance;
  const originalSetTimeout = globalThis.setTimeout;
  const originalClearTimeout = globalThis.clearTimeout;
  let now = 1000;
  const idleTimers = new Map();
  globalThis.performance = {now: () => now};
  globalThis.setTimeout = (callback, delay, ...args) => {
    if (delay !== 60000) return originalSetTimeout(callback, delay, ...args);
    const key = Symbol('dialog idle timeout');
    idleTimers.set(key, callback);
    return key;
  };
  globalThis.clearTimeout = id => typeof id === 'symbol' ? idleTimers.delete(id) : originalClearTimeout(id);
  try {
    const {button} = mockBrowser();
    const requests = [], sent = [];
    let warmups = 0;
    globalThis.fetch = async (url, options) => {
      if (url.endsWith('/warmup')) warmups++;
      if (url.includes('/transcribe')) {
        requests.push(options.body);
        return {ok: true, async json() { return {text: 'Wo waren wir?'}; }};
      }
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
      sendMessage: async text => { sent.push(text); return 'Beim Kalender.'; }});
    const checkbox = button.parent.sibling.children.find(label => label.children[0]?.id === 'myai-voice-dialog').children[0];
    checkbox.checked = true; checkbox.dispatch('change');
    await until(() => idleTimers.size === 1, 'dialog idle timer missing');
    const context = MockAudioContext.instances[0];
    now += 50000; emit(context, 0.001, 1);
    assert.equal(context.closed, false);
    assert.equal(requests.length, 0);
    for (const [volume, delay] of [[0.15, 100], [0.15, 150], [0.15, 250], [0.001, 750]]) {
      now += delay; emit(context, volume, 1);
    }
    await until(() => MockAudioContext.instances.length === 2 && idleTimers.size === 1, 'dialogue did not resume');
    assert.deepEqual(sent, ['Wo waren wir?']);
    assert.equal(requests.length, 1);
    assert.ok(requests[0].byteLength < 32000, 'waiting silence must stay out of the WAV');
    assert.equal(warmups, 2, 'warm on open and on the next capture');
    [...idleTimers.values()][0]();
    assert.equal(MockAudioContext.instances[1].closed, true);
    assert.equal(checkbox.checked, false);
    assert.equal(requests.length, 1, 'quiet idle expiry must not send a chat');
  } finally {
    window.dispatch('myai:voice-stop');
    globalThis.performance = originalPerformance;
    globalThis.setTimeout = originalSetTimeout;
    globalThis.clearTimeout = originalClearTimeout;
  }
});

test('the 30 second capture limit seals continuation and waits for one replacement recognition', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser(); const requests = [], sent = [];
    globalThis.fetch = async (url, options = {}) => {
      if (String(url).includes('/transcribe')) return await new Promise(resolve => requests.push({options, resolve}));
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
    const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const context = MockAudioContext.instances[0];
    const frame = (value, time) => { now = time; emit(context, value, 1); };
    frame(0.15, 1100); frame(0.15, 1250); frame(0.15, 1500); frame(0.001, 2250);
    await until(() => requests.length === 1, 'recognition missing');
    frame(0.3, 2400); frame(0.3, 2600);
    emit(context, 0.3, 240);
    assert.equal(context.closed, true);
    assert.equal(requests[0].options.signal.aborted, true);
    assert.equal(requests.length, 1, 'replacement must wait for the previous request to settle');
    requests[0].resolve({ok: true, async json() { return {text: 'Veraltet'}; }});
    await until(() => requests.length === 2, 'replacement recognition missing');
    assert.equal(requests[1].options.body.byteLength, 44 + 30 * 16000 * 2);
    assert.deepEqual(sent, []);
    requests[1].resolve({ok: true, async json() { return {text: 'Vollständig'}; }});
    await until(() => sent.length === 1, 'sealed phrase not sent');
    assert.deepEqual(sent, ['Vollständig']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = originalPerformance; }
});

test('the capture limit closes the microphone without restarting recognition after silence', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser(); const requests = [], sent = [];
    globalThis.fetch = async (url, options = {}) => {
      if (String(url).includes('/transcribe')) return await new Promise(resolve => requests.push({options, resolve}));
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
    const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const context = MockAudioContext.instances[0];
    const frame = (value, time) => { now = time; emit(context, value, 1); };
    frame(0.15, 1100); frame(0.15, 1250); frame(0.15, 1500); frame(0.001, 2250);
    await until(() => requests.length === 1, 'recognition missing');
    frame(0.001, 31110);
    assert.equal(context.closed, true);
    assert.equal(requests[0].options.signal.aborted, false);
    requests[0].resolve({ok: true, async json() { return {text: 'Vollständig'}; }});
    await until(() => sent.length === 1, 'existing transcript not sent');
    assert.equal(requests.length, 1);
    assert.deepEqual(sent, ['Vollständig']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = originalPerformance; }
});

test('command-only dialogue keeps dictation local until the named send command', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser();
    const transcripts = ['Was ist morgen los?', 'Jarvis, senden.', 'Was steht heute an?'];
    const sent = [], drafts = [];
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? {ok: true, async json() { return {text: transcripts.shift()}; }}
      : {ok: true, async blob() { return {}; }};
    initMyaiVoice({prepareRecording: async () => '', getAssistantName: () => 'Jarvis',
      canSend: () => true, saveDraft: text => drafts.push(text), stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Fertig.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const panel = button.parent.sibling;
    const dialog = find(panel, 'myai-voice-dialog');
    const commandMode = find(panel, 'myai-voice-command-only');
    commandMode.checked = true; commandMode.dispatch('change');
    dialog.checked = true; dialog.dispatch('change');
    const speak = async () => {
      await until(() => {
        const context = MockAudioContext.instances.at(-1);
        return !context?.closed && context?.processor;
      }, 'microphone did not resume');
      const context = MockAudioContext.instances.at(-1);
      for (const [elapsed, volume] of [[100, .15], [250, .15], [500, .15], [750, .001]]) {
        now += elapsed; emit(context, volume, 1);
      }
      await until(() => context.closed, 'phrase not recognized');
    };
    await speak();
    assert.deepEqual(sent, []);
    now += 125000;
    await speak();
    await until(() => sent.length === 1, 'named command did not send');
    assert.deepEqual(sent, ['Was ist morgen los?']);
    await speak();
    find(panel, 'myai-voice-stop').dispatch('click');
    assert.deepEqual(sent, ['Was ist morgen los?']);
    assert.deepEqual(drafts, ['Was steht heute an?']);
  } finally { globalThis.performance = originalPerformance; }
});

test('Voice starts hands-free commands, stops a reply, stays awake and ends the session', async () => {
  const originalPerformance = globalThis.performance;
  const originalSetTimeout = globalThis.setTimeout, originalClearTimeout = globalThis.clearTimeout;
  const idleTimers = new Map();
  let now = 1000, stops = 0;
  globalThis.performance = {now: () => now};
  globalThis.setTimeout = (fn, delay, ...args) => {
    if (delay !== 60000) return originalSetTimeout(fn, delay, ...args);
    const id = Symbol('idle');
    idleTimers.set(id, fn);
    return id;
  };
  globalThis.clearTimeout = id => typeof id === 'symbol' ? idleTimers.delete(id) : originalClearTimeout(id);
  try {
    const {button} = mockBrowser();
    MockAudio.hold = true;
    const transcripts = ['Zeig meine Termine.', 'Los.', 'Stopp.', 'Bleib wach.', 'Gespräch beenden.'];
    const sent = [];
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? {ok: true, async json() { return {text: transcripts.shift()}; }}
      : {ok: true, async blob() { return {}; }};
    initMyaiVoice({commandDialogue: true, prepareRecording: async () => '', getAssistantName: () => 'Thorsten',
      canSend: () => true, saveDraft() {}, stopReply: async () => { stops++; },
      sendMessage: async text => { sent.push(text); return 'Morgen ist ein Termin.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    const control = id => find(button.parent.sibling, 'myai-voice-' + id);
    async function speak(number) {
      await until(() => MockAudioContext.instances[number]?.processor, 'microphone missing for phrase ' + number);
      const context = MockAudioContext.instances[number];
      for (const [elapsed, volume] of [[130, .15], [130, .15], [130, .15], [130, .15], [750, .001]]) {
        now += elapsed; emit(context, volume, 1);
      }
      await until(() => context.closed, 'phrase not handled ' + number);
    }
    button.dispatch('click');
    await speak(0);
    assert.deepEqual(sent, []);
    assert.equal(control('wake').checked, true);
    await speak(1);
    await until(() => MockAudio.instances[0]?.started, 'reply not playing');
    assert.deepEqual(sent, ['Zeig meine Termine.']);
    assert.equal(idleTimers.size, 0, 'do not sleep while a reply is underway');
    await speak(2);
    assert.equal(stops, 1);
    await speak(3);
    await until(() => control('status').textContent.includes('Ich bleibe wach'), 'keep-awake not visible');
    assert.equal(idleTimers.size, 0);
    await speak(4);
    assert.equal(control('wake').checked, false);
    assert.equal(control('dialog').checked, false);
    assert.equal(MockAudioContext.instances.length, 5);
    assert.deepEqual(sent, ['Zeig meine Termine.']);
  } finally {
    window.dispatch('myai:voice-stop');
    globalThis.performance = originalPerformance;
    globalThis.setTimeout = originalSetTimeout;
    globalThis.clearTimeout = originalClearTimeout;
  }
});

test('command dictation edits the shared draft and uses the normal send path', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser();
    const transcripts = ['mein Termin.', 'Senden.'];
    const sent = [];
    let draft = 'Getippt:';
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? {ok: true, async json() { return {text: transcripts.shift()}; }}
      : {ok: true, async blob() { return {}; }};
    initMyaiVoice({commandDialogue: true, prepareRecording: async () => '', canSend: () => true,
      composerDraft: {append: text => { draft += ' ' + text; }, read: () => draft},
      saveDraft: () => assert.fail('The already visible draft must not be appended twice'),
      sendMessage: async text => {
        assert.equal(text, undefined);
        sent.push(draft);
        draft = '';
        return 'Fertig.';
      }});
    const speak = async index => {
      await until(() => MockAudioContext.instances[index]?.processor, 'recording did not start');
      const context = MockAudioContext.instances[index];
      for (const [elapsed, level] of [[120, .15], [120, .15], [300, .15], [750, .001]]) {
        now += elapsed; emit(context, level, 1);
      }
      await until(() => context.closed, 'transcribed phrase was not applied');
    };
    button.dispatch('click');
    await speak(0);
    assert.equal(draft, 'Getippt: mein Termin.');
    assert.deepEqual(sent, []);
    draft = 'Getippt und korrigiert: mein späterer Termin.';
    await speak(1);
    await until(() => sent.length === 1, 'send command did not submit the edited draft');
    assert.deepEqual(sent, ['Getippt und korrigiert: mein späterer Termin.']);
    assert.equal(draft, '');
  } finally {
    window.dispatch('myai:voice-stop');
    globalThis.performance = originalPerformance;
  }
});

test('command-only draft survives recording failures, hiding, mail dictation and microphone switches', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    for (const failure of ['recognition', 'microphone', 'preparation', 'hidden', 'pagehide', 'hidden-pagehide', 'mail', 'device', 'session']) {
      const {button, document} = mockBrowser();
      const drafts = []; let transcriptions = 0, preparations = 0;
      const originalMic = navigator.mediaDevices.getUserMedia;
      navigator.mediaDevices.getUserMedia = async (...args) => {
        if (failure === 'microphone' && preparations > 1) throw new Error('Mikrofonfehler');
        return originalMic(...args);
      };
      globalThis.fetch = async url => {
        if (String(url).includes('/transcribe')) {
          transcriptions++;
          if (failure === 'recognition' && transcriptions === 2)
            return {ok: false, async json() { return {detail: 'Erkennungsfehler'}; }};
          return {ok: true, async json() { return {text: 'Erster Diktatteil'}; }};
        }
        return {ok: true, async blob() { return {}; }};
      };
      initMyaiVoice({prepareRecording: async () => {
        preparations++;
        return failure === 'preparation' && preparations > 1 ? 'Vorbereitung fehlgeschlagen' : '';
      }, canSend: () => true, saveDraft: text => drafts.push(text), stopReply: async () => {},
      sendMessage: async () => assert.fail('unexpected send')});
      const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
      const panel = button.parent.sibling;
      const mode = find(panel, 'myai-voice-command-only'); mode.checked = true; mode.dispatch('change');
      const dialog = find(panel, 'myai-voice-dialog'); dialog.checked = true; dialog.dispatch('change');
      await until(() => MockAudioContext.instances[0]?.processor, 'initial capture missing');
      const phrase = context => {
        for (const [elapsed, volume] of [[100, .15], [250, .15], [500, .15], [750, .001]]) {
          now += elapsed; emit(context, volume, 1);
        }
      };
      phrase(MockAudioContext.instances[0]);
      if (['recognition', 'hidden', 'pagehide', 'hidden-pagehide', 'mail', 'device', 'session'].includes(failure)) {
        await until(() => MockAudioContext.instances.length === 2 && MockAudioContext.instances[1].processor, 'second capture missing');
        if (failure === 'recognition') phrase(MockAudioContext.instances[1]);
        else if (failure === 'hidden') { document.hidden = true; document.dispatch('visibilitychange'); }
        else if (failure === 'pagehide') window.dispatch('pagehide');
        else if (failure === 'hidden-pagehide') { document.hidden = true; document.dispatch('visibilitychange'); window.dispatch('pagehide'); }
        else if (failure === 'mail') window.dispatch('myai:mail-voice-capture-start');
        else if (failure === 'device') find(panel, 'myai-voice-input').dispatch('change');
        else { window.dispatch('myai:session-changed'); window.dispatch('pagehide'); }
      }
      if (failure === 'session') {
        assert.deepEqual(drafts, [], 'old conversation draft must not enter the new one');
      } else {
        await until(() => drafts.length === 1, `${failure}: draft missing`);
        assert.deepEqual(drafts, ['Erster Diktatteil']);
        const status = find(panel, 'myai-voice-status');
        if (failure !== 'hidden-pagehide') assert.match(status.textContent, /Diktat steht im Eingabefeld/);
        if (failure === 'recognition') assert.match(status.textContent, /Erkennungsfehler/);
        if (failure === 'microphone') assert.match(status.textContent, /Mikrofonfehler/);
        if (failure === 'preparation') assert.match(status.textContent, /Vorbereitung fehlgeschlagen/);
        if (failure === 'mail') {
          assert.match(status.textContent, /Mailaufnahme gestartet/);
          assert.equal(MockAudioContext.instances[1].closed, true);
        }
        if (failure === 'device') {
          assert.match(status.textContent, /Mikrofon gewechselt/);
          assert.equal(MockAudioContext.instances[1].closed, true);
        }
      }
      window.dispatch('myai:voice-stop');
    }
  } finally { globalThis.performance = originalPerformance; }
});

test('manual recording honors spoken-send mode and preserves an existing draft', async () => {
  for (const [transcript, enabled, existing, expectedSent, expectedDraft] of [
    ['Meine Frage', true, '', [], ['Meine Frage']],
    ['Meine Frage. MyAI, senden', true, '', ['Meine Frage.'], []],
    ['Senden', true, '', [], []],
    ['Meine Frage', false, '', ['Meine Frage'], []],
    ['Neue Frage. MyAI, senden', true, 'Vorhanden', [], ['Neue Frage.']],
  ]) {
    const {button} = mockBrowser(); const sent = [], drafts = [];
    const query = document.querySelector;
    document.querySelector = selector => selector === '#message' ? {value: existing} : query(selector);
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? {ok:true, async json() { return {text: transcript}; }}
      : {ok:true, async blob() { return {}; }};
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true,
      saveDraft: text => drafts.push(text), stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return 'Antwort.'; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    find(button.parent.sibling, 'myai-voice-command-only').checked = enabled;
    button.dispatch('click');
    await until(() => MockAudioContext.instances[0]?.processor, 'manual capture missing');
    emit(MockAudioContext.instances[0], .15, 3); button.dispatch('click');
    await until(() => sent.length || drafts.length || find(button.parent.sibling, 'myai-voice-status').textContent === 'Diktiere zuerst eine Nachricht.', 'transcription did not finish');
    assert.deepEqual(sent, expectedSent, transcript);
    assert.deepEqual(drafts, expectedDraft, transcript);
    window.dispatch('myai:voice-stop');
  }
});

test('cancel or session change prevents a late manual transcription from sending', async () => {
  for (const event of ['myai:voice-stop', 'myai:session-changed']) {
    const {button} = mockBrowser(); const sent = [], drafts = []; let finish;
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? await new Promise(resolve => { finish = () => resolve({ok:true, async json() { return {text:'Frage. MyAI, senden'}; }}); })
      : {ok:true, async blob() { return {}; }};
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true,
      saveDraft: text => drafts.push(text), stopReply: async () => {},
      sendMessage: async text => { sent.push(text); return ''; }});
    const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
    find(button.parent.sibling, 'myai-voice-command-only').checked = true;
    button.dispatch('click'); await until(() => MockAudioContext.instances[0]?.processor, 'capture missing');
    emit(MockAudioContext.instances[0], .15, 3); button.dispatch('click');
    await until(() => finish, 'transcription missing');
    window.dispatch(event); finish();
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(sent, []); assert.deepEqual(drafts, []);
  }
});

test('enabling dialogue during push recording resumes listening after its reply', async () => {
  const {button} = mockBrowser(); const sent = [];
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Meine Frage'}; }}
    : {ok: true, async blob() { return {}; }};
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async text => { sent.push(text); return 'Antwort.'; }});
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor, 'push capture missing');
  const dialog = find(button.parent.sibling, 'myai-voice-dialog');
  dialog.checked = true; dialog.dispatch('change');
  emit(MockAudioContext.instances[0], .15, 3);
  button.dispatch('click');
  await until(() => MockAudioContext.instances.length === 2 && MockAudioContext.instances[1].processor, 'dialogue did not resume');
  assert.deepEqual(sent, ['Meine Frage']);
  assert.equal(dialog.checked, true);
  window.dispatch('myai:voice-stop');
});

test('turning dialogue off during microphone permission cannot open a stale stream', async () => {
  const {button} = mockBrowser();
  let resolveMic, requested = 0;
  globalThis.fetch = async () => { throw new Error('no request expected'); };
  navigator.mediaDevices.getUserMedia = () => { requested++; return new Promise(resolve => { resolveMic = resolve; }); };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling);
  checkbox.checked = true; checkbox.dispatch('change');
  await until(() => requested === 1, 'microphone permission was not requested');
  checkbox.checked = false; checkbox.dispatch('change');
  const track = {stopped: false, stop() { this.stopped = true; }};
  resolveMic({getTracks: () => [track]});
  await until(() => track.stopped, 'late microphone permission result was not released');
  assert.equal(MockAudioContext.instances.length, 0);
});

test('a second Voice click cancels a pending microphone request without starting another', async () => {
  const {button} = mockBrowser();
  let resolveMic, requested = 0;
  navigator.mediaDevices.getUserMedia = () => {
    requested++;
    return new Promise(resolve => { resolveMic = resolve; });
  };
  initMyaiVoice({commandDialogue: true, prepareRecording: async () => '', canSend: () => true,
    saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  button.dispatch('click');
  await until(() => requested === 1, 'microphone permission was not requested');
  assert.equal(button.title, 'Gesprächsmodus beenden');
  button.dispatch('click');
  assert.equal(button.title, 'Gesprächsmodus starten');
  const track = {stopped: false, stop() { this.stopped = true; }};
  resolveMic({getTracks: () => [track]});
  await until(() => track.stopped, 'cancelled microphone request left its stream open');
  assert.equal(requested, 1);
  assert.equal(MockAudioContext.instances.length, 0);
});

test('stale microphone failures and context resume cannot cancel a newly selected session', async () => {
  const {button} = mockBrowser();
  globalThis.fetch = async () => { throw new Error('no request expected'); };
  const requests = [];
  navigator.mediaDevices.getUserMedia = () => new Promise((resolve, reject) => requests.push({resolve, reject}));
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling);
  checkbox.checked = true; checkbox.dispatch('change');
  await until(() => requests.length === 1, 'first microphone request did not start');
  checkbox.checked = false; checkbox.dispatch('change');
  checkbox.checked = true; checkbox.dispatch('change');
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(requests.length, 1);
  let resume;
  MockAudioContext.prototype.resume = function() { return new Promise(resolve => { resume = resolve; }); };
  requests[0].reject(new Error('late permission error'));
  await until(() => requests.length === 2, 'replacement microphone request did not start');
  const track = {stopped: false, stop() { this.stopped = true; }};
  requests[1].resolve({getTracks: () => [track]});
  await until(() => MockAudioContext.instances.length === 1 && resume, 'replacement audio context did not reach resume');
  checkbox.checked = false; checkbox.dispatch('change');
  resume();
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(checkbox.checked, false);
  assert.equal(track.stopped, true);
  assert.equal(MockAudioContext.instances[0].processor, undefined);
});

test('stopping a streamed turn wakes its waiting sentence worker', async () => {
  const {button} = mockBrowser();
  let finishChat;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Abbruchtest'}; }};
    if (String(url).includes('/synthesize')) return {ok: true, async blob() { return {}; }};
    throw new Error('unexpected request');
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    sendMessage: async (_text, {onDelta}) => { onDelta('Ein Satz. Weiter'); return new Promise(resolve => { finishChat = () => resolve(false); }); },
    stopReply: async () => { finishChat?.(); }});
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15);
  button.dispatch('click');
  await until(() => MockAudio.instances[0]?.started && finishChat, 'streaming turn did not start');
  const stop = button.parent.sibling.children.find(item => item.id === 'myai-voice-stop');
  stop.dispatch('click');
  await until(() => button.parent.sibling.children.find(item => item.id === 'myai-voice-status')?.textContent === 'Gestoppt.', 'turn did not stop cleanly');
});

test('leaving the window or the voice mode keeps the running answer, only the stop button ends it', async () => {
  for (const leave of ['hidden', 'myai:session-changed', 'myai:voice-stop', 'stop']) {
    const {button, document} = mockBrowser();
    let stops = 0, finishChat;
    globalThis.fetch = async url => String(url).includes('/transcribe')
      ? {ok: true, async json() { return {text: 'Wie wird das Wetter?'}; }}
      : {ok: true, async blob() { return {}; }};
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
      stopReply: async () => { stops++; }, sendMessage: async () => new Promise(resolve => { finishChat = () => resolve('Sonnig.'); })});
    button.dispatch('click');
    await until(() => MockAudioContext.instances[0]?.processor?.onaudioprocess, 'recording did not start');
    emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
    await until(() => finishChat, 'chat did not start');
    const child = id => button.parent.sibling.children.find(item => item.id === id);
    if (leave === 'hidden') { document.hidden = true; document.dispatch('visibilitychange'); }
    else if (leave === 'stop') child('myai-voice-stop').dispatch('click');
    else window.dispatch(leave);
    await new Promise(resolve => setTimeout(resolve, 5));
    assert.equal(stops, leave === 'stop' ? 1 : 0, leave);
    assert.equal(child('myai-voice-status').textContent.includes('Die Antwort läuft weiter.'), leave !== 'stop', leave);
    const spoken = MockAudio.instances.length;
    finishChat();
    await new Promise(resolve => setTimeout(resolve, 5));
    assert.equal(MockAudio.instances.length, spoken, 'the late answer is not read aloud');
  }
});

test('late completion from an old chat cannot clear the newer in-flight marker', async () => {
  const {button} = mockBrowser();
  let chatCalls = 0, stopCalls = 0, finishFirst, finishSecond;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Neue Anfrage'}; }}
    : {ok: true, async blob() { return {}; }};
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    stopReply: async () => { stopCalls++; },
    sendMessage: async () => {
      chatCalls++;
      return new Promise(resolve => { if (chatCalls === 1) finishFirst = () => resolve(false); else finishSecond = () => resolve(false); });
    },
  });
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor.onaudioprocess, 'first recording did not start');
  emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
  await until(() => finishFirst, 'first chat did not start');
  button.dispatch('click');
  await until(() => MockAudioContext.instances.length === 2, 'interrupt did not open the next recording');
  emit(MockAudioContext.instances[1], 0.15); button.dispatch('click');
  await until(() => finishSecond, 'second chat did not start');
  finishFirst();
  await new Promise(resolve => setTimeout(resolve, 0));
  const stop = button.parent.sibling.children.find(item => item.id === 'myai-voice-stop');
  stop.dispatch('click');
  await until(() => stopCalls >= 2, 'new in-flight chat was not stopped after old chat completed');
  finishSecond();
});

test('failed stop does not open a new microphone turn', async () => {
  const {button} = mockBrowser();
  let finishChat;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Bitte stoppen'}; }}
    : {ok: true, async blob() { return {}; }};
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    sendMessage: async () => new Promise(resolve => { finishChat = () => resolve(false); }),
    stopReply: async () => { throw new Error('Auftrag läuft noch.'); },
  });
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
  await until(() => finishChat, 'chat did not start');
  button.dispatch('click');
  await until(() => button.parent.sibling.children.find(item => item.id === 'myai-voice-status')?.textContent === 'Auftrag läuft noch.', 'stop failure was not shown');
  assert.equal(MockAudioContext.instances.length, 1);
  finishChat();
});

test('read-aloud filtered to nothing clears its state', async () => {
  const {button, document} = mockBrowser();
  globalThis.fetch = async () => { throw new Error('no synthesis expected'); };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  window.dispatch('myai:read-aloud', {text: '<think>private only</think> ```code```'});
  await until(() => button.parent.sibling.children.find(item => item.id === 'myai-voice-status')?.textContent === '', 'empty read-aloud did not return to idle');
});

for (const failure of ['play', 'error', 'tts']) {
  test(`${failure} failure stays visible and does not restart dialog recording`, async () => {
    const {button} = mockBrowser();
    MockAudio.failure = failure;
    globalThis.fetch = async () => failure === 'tts'
      ? {ok: false} : {ok: true, async blob() { return {}; }};
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
    const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
    const checkbox = find(button.parent.sibling);
    checkbox.checked = true; checkbox.dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog did not start');
    window.dispatch('myai:read-aloud', {text: 'Ein Satz. Noch ein Satz.'});
    const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
    await until(() => status.textContent.includes('Vorlesen fehlgeschlagen'), 'failure was not shown');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(MockAudioContext.instances.length, 1);
    button.dispatch('click');
    await until(() => MockAudioContext.instances.length === 2, 'explicit restart failed');
    window.dispatch('myai:voice-stop');
  });
}

test('read-aloud says and shows the response limit without silently dropping the rest', async () => {
  const {button} = mockBrowser();
  const spoken = [];
  globalThis.fetch = async (_url, options) => {
    spoken.push(JSON.parse(options.body).text);
    return {ok: true, async blob() { return {}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  window.dispatch('myai:read-aloud', {text: 'a'.repeat(4001)});
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  await until(() => status.textContent === 'Die Antwort ist sehr lang. Den Rest findest du im Chat.', 'limit was not shown');
  assert.equal(spoken.slice(0, -1).join('').length, 4000);
  assert.equal(spoken.at(-1), 'Die Antwort ist sehr lang. Den Rest findest du im Chat.');
  assert.ok(!status.textContent.includes('Rohzeichen'));
});

test('streamed response reports truncation and keeps the last permitted text', async () => {
  const {button} = mockBrowser();
  const spoken = [], reply = 'x'.repeat(4001);
  globalThis.fetch = async (url, options) => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Test'}; }}
    : (spoken.push(JSON.parse(options.body).text), {ok: true, async blob() { return {}; }});
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async (_text, {onDelta}) => { onDelta(reply.slice(0, 2000)); onDelta(reply.slice(2000)); return reply; }});
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  await until(() => status.textContent === 'Die Antwort ist sehr lang. Den Rest findest du im Chat.', 'stream limit was not shown');
  assert.equal(spoken.slice(0, -1).join('').length, 4000);
  assert.equal(spoken.at(-1), 'Die Antwort ist sehr lang. Den Rest findest du im Chat.');
});

test('restart after a playback error stops the still running chat', async () => {
  const {button} = mockBrowser();
  let stopCalls = 0, finishChat;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Test'}; }} : {ok: false};
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
    stopReply: async () => { stopCalls++; finishChat(false); },
    sendMessage: async (_text, {onDelta}) => { onDelta('Ein Satz. Weiter'); return new Promise(resolve => { finishChat = resolve; }); }});
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  await until(() => status.textContent.includes('Vorlesen fehlgeschlagen'), 'failure was not shown');
  button.dispatch('click');
  await until(() => stopCalls === 1 && MockAudioContext.instances.length === 2, 'chat was not stopped before restart');
  window.dispatch('myai:voice-stop');
});

test('late stop completion cannot end a newly started dialogue capture', async () => {
  const {button, document} = mockBrowser();
  let finishChat, releaseStop;
  let stops = 0;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok:true, async json(){return {text:'Ein alter Auftrag'};}}
    : {ok:true, async blob(){return {};}};
  initMyaiVoice({prepareRecording:async()=>'',canSend:()=>true,saveDraft(){},
    sendMessage:async()=>new Promise(resolve=>{finishChat=()=>resolve(false);}),
    stopReply:async()=>{if (++stops===1) await new Promise(resolve=>{releaseStop=resolve;});}});
  button.dispatch('click');
  await until(()=>MockAudioContext.instances[0]?.processor.onaudioprocess,'first recording missing');
  emit(MockAudioContext.instances[0],.15);button.dispatch('click');
  await until(()=>finishChat,'chat missing');
  const stop=button.parent.sibling.children.find(e=>e.id==='myai-voice-stop');
  stop.dispatch('click');
  await until(()=>releaseStop,'delayed stop missing');
  finishChat();await new Promise(resolve=>setTimeout(resolve,0));
  const find=root=>root?.id==='myai-voice-dialog'?root:root?.children?.map(find).find(Boolean);
  const checkbox=find(button.parent.sibling);checkbox.checked=true;checkbox.dispatch('change');
  await until(()=>MockAudioContext.instances[1]?.processor.onaudioprocess,'new dialogue did not start');
  const newer=mockBrowser.lastStream;
  releaseStop();await new Promise(resolve=>setTimeout(resolve,0));
  assert.equal(checkbox.checked,true);assert.equal(newer.track.stopped,false);
  document.hidden=true;document.dispatch('visibilitychange');
});


test('prefetches one sentence during playback and preserves playback order', async () => {
  mockBrowser(); MockAudio.hold = true;
  const requests = [], urls = [];
  globalThis.URL = {createObjectURL(blob) { urls.push(blob.text); return `blob:${blob.text}`; }, revokeObjectURL() {}};
  globalThis.fetch = async (_url, options) => {
    const text = JSON.parse(options.body).text; requests.push(text);
    return {ok: true, async blob() { return {text}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  window.dispatch('myai:read-aloud', {text: 'Erster Satz. Zweiter Satz. Dritter Satz.'});
  await until(() => MockAudio.instances[0]?.started && requests.length === 2, 'second synthesis did not overlap first audio');
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(requests, ['Erster Satz.', 'Zweiter Satz.']);
  assert.deepEqual(urls, ['Erster Satz.']);
  MockAudio.instances[0].end();
  await until(() => MockAudio.instances[1]?.started && requests.length === 3, 'third synthesis did not follow transition');
  assert.deepEqual(urls, ['Erster Satz.', 'Zweiter Satz.']);
  MockAudio.instances[1].end();
  await until(() => MockAudio.instances[2]?.started, 'third audio did not start');
  MockAudio.instances[2].end();
});

test('new streamed sentences are prefetched while audio is playing', async () => {
  const {button} = mockBrowser(); MockAudio.hold = true;
  let delta, finishChat; const requests = [];
  globalThis.fetch = async (url, options = {}) => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Test'}; }}
    : (requests.push(JSON.parse(options.body).text), {ok: true, async blob() { return {}; }});
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async (_text, {onDelta}) => { delta = onDelta; onDelta('Erster Satz. Weiter'); return new Promise(resolve => { finishChat = resolve; }); }});
  button.dispatch('click'); await until(() => MockAudioContext.instances[0]?.processor, 'recording missing');
  emit(MockAudioContext.instances[0], .15); button.dispatch('click');
  await until(() => MockAudio.instances[0]?.started, 'first audio missing');
  delta(' geht es. Noch');
  await until(() => requests.length === 2, 'new delta was not prefetched');
  assert.deepEqual(requests, ['Erster Satz.', 'Weiter geht es.']);
  window.dispatch('myai:voice-stop'); finishChat(false);
});

test('stop during blob read aborts and a late blob cannot affect the new turn', async () => {
  mockBrowser(); MockAudio.hold = true;
  let releaseBlob, signal; const urls = [], revoked = [];
  globalThis.URL = {createObjectURL(blob) { urls.push(blob.text); return `blob:${blob.text}`; }, revokeObjectURL(url) { revoked.push(url); }};
  globalThis.fetch = async (_url, options) => {
    const text = JSON.parse(options.body).text;
    if (text === 'Alter Satz.') { signal = options.signal; return {ok: true, blob: () => new Promise(resolve => { releaseBlob = () => resolve({text}); })}; }
    return {ok: true, async blob() { return {text}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  window.dispatch('myai:read-aloud', {text: 'Alter Satz.'});
  await until(() => releaseBlob, 'old blob read missing');
  window.dispatch('myai:voice-stop');
  assert.equal(signal.aborted, true);
  window.dispatch('myai:read-aloud', {text: 'Neuer Satz.'});
  await until(() => MockAudio.instances[0]?.started, 'new audio missing');
  releaseBlob(); await new Promise(resolve => setTimeout(resolve, 10));
  assert.deepEqual(urls, ['Neuer Satz.']);
  assert.equal(MockAudio.instances.length, 1);
  MockAudio.instances[0].end();
  await until(() => revoked.length === 1, 'new URL not revoked');
});

test('audio failure aborts an in-flight prefetch and stays paused', async () => {
  const {button} = mockBrowser(); MockAudio.hold = true;
  let signal, release; const requests = [];
  globalThis.fetch = async (_url, options) => {
    requests.push(JSON.parse(options.body).text);
    if (requests.length === 2) { signal = options.signal; return {ok: true, blob: () => new Promise(resolve => { release = resolve; })}; }
    return {ok: true, async blob() { return {}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  window.dispatch('myai:read-aloud', {text: 'Erster Satz. Zweiter Satz.'});
  await until(() => release && MockAudio.instances[0]?.started, 'prefetch missing');
  for (const fn of MockAudio.instances[0].listeners.error) fn();
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  await until(() => status.textContent.includes('Vorlesen fehlgeschlagen'), 'error missing');
  assert.equal(signal.aborted, true); release({});
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(MockAudio.instances.length, 1);
});

test('prefetch synthesis failure is observed and does not restart dialogue', async () => {
  const {button} = mockBrowser(); MockAudio.hold = true;
  let rejectPrefetch, count = 0;
  globalThis.fetch = async url => {
    if (!String(url).endsWith('/synthesize')) return {ok: true};
    if (++count === 2) return new Promise((_resolve, reject) => { rejectPrefetch = reject; });
    return {ok: true, async blob() { return {}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor, 'dialog missing');
  window.dispatch('myai:read-aloud', {text: 'Erster Satz. Zweiter Satz.'});
  await until(() => rejectPrefetch && MockAudio.instances[0]?.started, 'prefetch missing');
  rejectPrefetch(new Error('prefetch failed'));
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  await until(() => status.textContent.includes('Vorlesen fehlgeschlagen'), 'prefetch error missing');
  await new Promise(resolve => setTimeout(resolve, 10));
  assert.equal(MockAudioContext.instances.length, 1);
  assert.equal(MockAudio.instances.length, 1);
});

test('dialogue microphone resumes only after the final prefetched audio ends', async () => {
  const {button} = mockBrowser(); MockAudio.hold = true;
  globalThis.fetch = async () => ({ok: true, async blob() { return {}; }});
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const checkbox = find(button.parent.sibling); checkbox.checked = true; checkbox.dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor, 'dialog missing');
  window.dispatch('myai:read-aloud', {text: 'Erster Satz. Zweiter Satz.'});
  await until(() => MockAudio.instances[0]?.started, 'first audio missing');
  MockAudio.instances[0].end();
  await until(() => MockAudio.instances[1]?.started, 'second audio missing');
  assert.equal(MockAudioContext.instances.length, 1);
  MockAudio.instances[1].end();
  await until(() => MockAudioContext.instances.length === 2, 'dialogue did not resume after final audio');
  window.dispatch('myai:voice-stop');
});

test('pending playback does not prefetch, including after stop and late play resolution', async () => {
  mockBrowser();
  const originalPlay = MockAudio.prototype.play;
  let resolvePlay; const requests = [];
  MockAudio.prototype.play = function() {
    this.started = true;
    return new Promise(resolve => { resolvePlay = resolve; });
  };
  try {
    globalThis.fetch = async (_url, options) => {
      requests.push(JSON.parse(options.body).text);
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, sendMessage: async () => '', stopReply: async () => {}});
    window.dispatch('myai:read-aloud', {text: 'Erster Satz. Zweiter Satz.'});
    await until(() => resolvePlay, 'play did not start');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(requests, ['Erster Satz.']);
    window.dispatch('myai:voice-stop');
    resolvePlay();
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(requests, ['Erster Satz.']);
    assert.equal(MockAudio.instances.length, 1);
  } finally { MockAudio.prototype.play = originalPlay; }
});

for (const mode of ['normal', 'stop', 'toggle', 'disconnect']) test(`interruption microphone lifecycle: ${mode}`, async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  const events = [], streams = [];
  window.dispatchEvent = event => events.push(event);
  let calls = 0, release, stops = 0;
  navigator.mediaDevices.getUserMedia = async () => {
    const track = {stopped: false, stop() { this.stopped = true; }, addEventListener(_name, callback) { this.ended = callback; }};
    const stream = {track, getTracks: () => [track]}; streams.push(stream);
    if (++calls === 2) await new Promise(resolve => { release = resolve; });
    return stream;
  };
  MockAudio.hold = true;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok: true, async json() { return {text: 'Frage'}; }}
    : {ok: true, async blob() { return {}; }};
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => { stops++; },
      sendMessage: async (_text, {onDelta}) => { onDelta('Erster Satz. Zweiter Satz. '); return 'Erster Satz. Zweiter Satz.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change');
    control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(MockAudioContext.instances[0], value, 1); } };
    step(0.15, 4); step(0.001, 7);
    await until(() => calls === 2 && MockAudio.instances[0]?.started, 'first monitor request missing');
    MockAudio.instances[0].end();
    await until(() => MockAudio.instances[1]?.started, 'second sentence missing');
    assert.equal(calls, 2, 'monitor requests must be serialized');
    if (mode === 'stop') window.dispatch('myai:voice-stop');
    if (mode === 'toggle') {
      control('interrupt-mode').value = 'off'; control('interrupt-mode').dispatch('change');
      control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change');
      await new Promise(resolve => setTimeout(resolve, 10));
      assert.equal(calls, 2, 'The previous permission request must settle first');
    }
    release();
    if (mode === 'stop') {
      await until(() => streams[1].track.stopped, 'stale microphone was not stopped');
      assert.equal(calls, 2);
      return;
    }
    await until(() => MockAudioContext.instances[1]?.processor, 'monitor did not open for the still-active answer');
    assert.equal(calls, mode === 'toggle' ? 3 : 2);
    assert.equal(streams[1].track.stopped, mode === 'toggle');
    assert.equal(events.some(event => event.type === 'myai:voice-heard'), false);
    if (mode === 'disconnect') {
      const second = MockAudio.instances[1];
      const src = second.src;
      // Over a loudspeaker the voice stops after about 0.3 s of speech (E2).
      for (let i = 0; i < 3; i++) { now += 130; emit(MockAudioContext.instances[1], 0.15, 1); }
      assert.equal(second.paused, true);
      streams.at(-1).track.ended();
      assert.equal(second.src, src, 'Losing the optional monitor must preserve the answer');
      assert.equal(control('dialog').checked, true);
      assert.equal(control('interrupt-mode').value, 'every', 'the choice stays; only this answer is no longer watched');
      assert.equal(stops, 0);
    } else {
      control('interrupt-mode').value = 'off'; control('interrupt-mode').dispatch('change');
    }
    assert.equal(streams.at(-1).track.stopped, true);
  } finally { window.dispatch('myai:voice-stop'); globalThis.performance = oldPerformance; }
});

for (const duringPlayback of [false, true]) test(`named correction survives ${duringPlayback ? 'an audio end event' : 'the wait for the first reply'}`, async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  const sent = [];
  let transcriptions = 0, oldestReply, recognition, stop;
  MockAudio.hold = true;
  globalThis.fetch = async url => {
    if (!String(url).includes('/transcribe')) return {ok: true, async blob() { return {}; }};
    if (++transcriptions === 1) return {ok: true, async json() { return {text: 'Mach einen Termin um zehn'}; }};
    return new Promise(resolve => { recognition = () => resolve({ok: true, async json() { return {text: 'Thorsten, lieber um elf'}; }}); });
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
      getAssistantName: () => 'Thorsten',
      stopReply: () => new Promise(resolve => { stop = resolve; }),
      sendMessage: async (text, {onDelta}) => {
        sent.push(text);
        if (sent.length !== 1) return 'Elf Uhr.';
        if (duringPlayback) onDelta('Der erste Satz. Ein zweiter Satz. ');
        return new Promise(resolve => { oldestReply = resolve; });
      }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change');
    control('dialog').checked = true;
    control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog recording missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4);
    step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => oldestReply && MockAudioContext.instances[1]?.processor &&
      (!duringPlayback || MockAudio.instances[0]?.started), 'answer monitor missing');
    const monitor = MockAudioContext.instances[1];
    step(monitor, 0.12, 6);
    if (duringPlayback) {
      assert.equal(MockAudio.instances[0].paused, true);
      MockAudio.instances[0].end();
    }
    step(monitor, 0.001, 7);
    await until(() => recognition, 'correction did not reach recognition');
    assert.equal(MockAudio.instances.length, Number(duringPlayback));
    assert.equal(monitor.closed, false);
    recognition();
    await until(() => stop, 'old answer was not stopped');
    assert.equal(monitor.closed, true);
    assert.deepEqual(sent, ['Mach einen Termin um zehn']);
    oldestReply('Zu spät.');
    stop();
    await until(() => sent.length === 2, 'correction was not sent after stopping');
    assert.deepEqual(sent, ['Mach einen Termin um zehn', 'lieber um elf']);
  } finally { window.dispatch('myai:voice-stop'); globalThis.performance = oldPerformance; }
});

test('spoken interruption preserves onset and waits for confirmed stop before sending', async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  let transcriptions = 0, stopResolve, stops = 0;
  const sent = [], bodies = [];
  MockAudio.hold = true;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) {
      bodies.push(options.body);
      return {ok: true, async json() { return {text: ++transcriptions === 1 ? 'Erste Frage' : 'MyAI bitte ändere den Termin'}; }};
    }
    return {ok: true, async blob() { return {}; }};
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {},
      stopReply: () => { stops++; return new Promise(resolve => { stopResolve = resolve; }); },
      sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Bitte ändere den Termin. '); return 'Bitte ändere den Termin.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change');
    control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => MockAudio.instances[0]?.started && MockAudioContext.instances[1]?.processor, 'interrupt monitor missing');
    const monitor = MockAudioContext.instances[1];
    step(monitor, 0.08, 1);
    // E2: over a loudspeaker the voice keeps talking through a first sound ...
    assert.notEqual(MockAudio.instances[0].paused, true);
    step(monitor, 0.15, 2);
    // ... and stops once about 0.3 s of speech is heard.
    assert.equal(MockAudio.instances[0].paused, true);
    step(monitor, 0.15, 3); step(monitor, 0.001, 7);
    await until(() => stops === 1, 'speech did not request stop');
    assert.deepEqual(sent, ['Erste Frage']);
    const pcm = new DataView(bodies[1]);
    assert.ok([...Array((pcm.byteLength - 44) / 2)].some((_, i) => pcm.getInt16(44 + i * 2, true) > 2000 && pcm.getInt16(44 + i * 2, true) < 3000), 'onset missing');
    stopResolve();
    await until(() => sent.length === 2, 'correction did not follow confirmed stop');
    assert.equal(sent[1], 'bitte ändere den Termin');
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = oldPerformance; }
});

test('echo and brief disturbance pause and resume without sending another turn', async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  let transcripts = 0, stops = 0;
  const sent = [];
  MockAudio.hold = true;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    // The echo repeats words of the sentence playing (a sentence that starts with the name would be the person's).
    ? {ok: true, async json() { return {text: ++transcripts === 1 ? 'Frage' : 'ändere den Termin'}; }}
    : {ok: true, async blob() { return {}; }};
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => { stops++; },
      sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Beispiel: MyAI ändere den Termin. '); return 'Beispiel: MyAI ändere den Termin.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change'); control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => MockAudioContext.instances[1]?.processor, 'monitor missing');
    const monitor = MockAudioContext.instances[1];
    step(monitor, 0.15, 1); step(monitor, 0.001, 7);
    assert.equal(transcripts, 1);
    step(monitor, 0.15, 6); step(monitor, 0.001, 7);
    await until(() => transcripts === 2, 'echo was not transcribed');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(sent, ['Frage']); assert.equal(stops, 0);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = oldPerformance; }
});

test('unaddressed background speech and a late transcript after Stop never reach the model', async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  let count = 0, resolveLate, stops = 0;
  const sent = [];
  MockAudio.hold = true;
  globalThis.fetch = async url => {
    if (String(url).includes('/transcribe')) {
      count++;
      if (count === 3) return await new Promise(resolve => { resolveLate = () => resolve({ok:true, async json() { return {text:'MyAI bitte korrigieren'}; }}); });
      return {ok:true, async json() { return {text:count === 1 ? 'Frage' : 'Ein fremdes Gespräch im Raum'}; }};
    }
    return {ok:true, async blob() { return {}; }};
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => { stops++; },
      sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Antwort. '); return 'Antwort.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change'); control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => MockAudioContext.instances[1]?.processor, 'monitor missing');
    const monitor = MockAudioContext.instances[1];
    step(monitor, 0.15, 6); step(monitor, 0.001, 7);
    await until(() => count === 2, 'background was not checked');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.deepEqual(sent, ['Frage']); assert.equal(stops, 0);
    step(monitor, 0.15, 6); step(monitor, 0.001, 7);
    await until(() => resolveLate, 'delayed recognition missing');
    window.dispatch('myai:voice-stop'); resolveLate();
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.deepEqual(sent, ['Frage']); assert.equal(stops, 0);
  } finally { globalThis.performance = oldPerformance; }
});

test('failed spoken interruption stop keeps the correction as a draft', async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  let count = 0, draft = '', stops = 0;
  const sent = [];
  MockAudio.hold = true;
  globalThis.fetch = async url => String(url).includes('/transcribe')
    ? {ok:true, async json() { return {text:++count === 1 ? 'Frage' : 'MyAI bitte korrigieren'}; }}
    : {ok:true, async blob() { return {}; }};
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft: text => { draft = text; },
      stopReply: async () => { stops++; throw new Error('Stopp fehlgeschlagen'); },
      sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Antwort. '); return 'Antwort.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change'); control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => MockAudioContext.instances[1]?.processor, 'monitor missing');
    step(MockAudioContext.instances[1], 0.15, 6); step(MockAudioContext.instances[1], 0.001, 7);
    await until(() => draft, 'correction draft missing');
    assert.equal(draft, 'bitte korrigieren'); assert.equal(stops, 1); assert.deepEqual(sent, ['Frage']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = oldPerformance; }
});

test('continued interruption replaces pending transcription and keeps both audio segments', async () => {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  const requests = [], sent = [];
  let first = true;
  MockAudio.hold = true;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) {
      if (first) { first = false; return {ok:true, async json() { return {text:'Frage'}; }}; }
      return await new Promise(resolve => requests.push({options, reply: text => resolve({ok:true, async json() { return {text}; }})}));
    }
    return {ok:true, async blob() { return {}; }};
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
      sendMessage: async (text, {onDelta}) => { sent.push(text); onDelta('Antwort. '); return 'Antwort.'; }});
    control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change'); control('dialog').checked = true; control('dialog').dispatch('change');
    await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
    const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
    step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
    await until(() => MockAudioContext.instances[1]?.processor, 'monitor missing');
    const monitor = MockAudioContext.instances[1];
    step(monitor, 0.15, 6); step(monitor, 0.001, 7);
    await until(() => requests.length === 1, 'first recognition missing');
    step(monitor, 0.3, 5);
    assert.equal(requests[0].options.signal.aborted, true);
    requests[0].reply('MyAI alter Teil');
    step(monitor, 0.001, 7);
    await until(() => requests.length === 2, 'combined recognition missing');
    const pcm = new DataView(requests[1].options.body);
    const values = [];
    for (let i = 44; i < pcm.byteLength; i += 2) values.push(pcm.getInt16(i, true));
    assert.ok(values.some(value => value > 4000 && value < 6000));
    assert.ok(values.some(value => value > 9000));
    requests[1].reply('MyAI bitte ändere den Termin');
    await until(() => sent.length === 2, 'combined correction missing');
    assert.equal(sent[1], 'bitte ändere den Termin');
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = oldPerformance; }
});

test('a speaking pause sends by default; a stored command choice is kept', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    for (const stored of [null, '1']) {
      const {button} = mockBrowser();
      window.localStorage = {getItem: key => key === 'myai-voice-send-by-command' ? stored : null, setItem() {}};
      const sent = [];
      globalThis.fetch = async url => String(url).includes('/transcribe')
        ? {ok: true, async json() { return {text: 'Wie wird das Wetter?'}; }}
        : {ok: true, async blob() { return {}; }};
      initMyaiVoice({commandDialogue: true, sendByCommand: false, sendPauseMs: SEND_PAUSE_MS,
        prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
        sendMessage: async text => { sent.push(text); return 'Sonnig.'; }});
      const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
      const panel = button.parent.sibling;
      const live = find(button.parent.previous, 'myai-voice-live');
      assert.equal(find(panel, 'myai-voice-command-only').checked, stored === '1');
      button.dispatch('click');
      await until(() => MockAudioContext.instances[0]?.processor, 'capture missing');
      const hint = stored ? 'Ich höre zu …' : 'Ich höre zu … (sende nach einer kurzen Pause)';
      await until(() => live.children[1].children[0].textContent === hint, 'listening line missing');
      assert.equal(live.hidden, false);
      if (stored) assert.match(live.children[1].children[1].textContent, /Sag „senden“, wenn du fertig bist/);
      const context = MockAudioContext.instances[0];
      for (const [elapsed, volume] of [[100, .15], [250, .15], [500, .15], [750, .001]]) { now += elapsed; emit(context, volume, 1); }
      await new Promise(resolve => setTimeout(resolve, 30));
      if (!stored) {
        // 0.75 s is a pause inside a sentence, not the end of the message.
        assert.equal(context.closed, false);
        now += 500; emit(context, .001, 1);
        await until(() => sent.length === 1, 'pause did not send');
        assert.deepEqual(sent, ['Wie wird das Wetter?']);
      } else {
        await until(() => context.closed, 'phrase not recognized');
        assert.deepEqual(sent, [], 'command mode waits for "senden"');
      }
      window.dispatch('myai:voice-stop');
      delete window.localStorage;
    }
  } finally { globalThis.performance = originalPerformance; }
});

test('a blocked microphone is explained in plain German at the composer', async () => {
  const {button} = mockBrowser();
  navigator.mediaDevices.getUserMedia = async () => {
    const error = new Error('Permission denied'); error.name = 'NotAllowedError'; throw error;
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async () => assert.fail('unexpected send')});
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const live = find(button.parent.previous, 'myai-voice-live');
  button.dispatch('click');
  await until(() => live.children[1].children[0].textContent === 'Mikrofon ist gesperrt. So erlaubst du es:', 'no plain explanation');
  assert.equal(live.hidden, false);
  assert.ok(live.children[1].children.find(node => node.className === 'myai-voice-live-steps').children.length >= 2, 'steps missing');
  assert.doesNotMatch(find(button.parent.sibling, 'myai-voice-status').textContent, /Permission denied/);
  assert.match(microphoneProblem({name: 'NotAllowedError'}, true).steps[0], /Android-Einstellungen/);
  assert.match(microphoneProblem({name: 'NotFoundError'}).text, /Kein Mikrofon gefunden/);
  assert.equal(microphoneProblem(new Error('anders')), null);
});

test('the voice says dates, times, money, abbreviations and numbers the German way (B2)', () => {
  const cases = [
    // The measured table B2 of the voice review.
    ['Am 17.11.2026 hast du einen Termin.', 'Am siebzehnten November 2026 hast du einen Termin.'],
    ['17.11.2026', 'siebzehnter November 2026'],
    ['Um 14:30 Uhr.', 'Um 14 Uhr 30.'],
    ['Das kostet 12,50 €.', 'Das kostet 12 Euro 50.'],
    ['Das ist bzw. war z. B. gut.', 'Das ist beziehungsweise war zum Beispiel gut.'],
    ['Dr. Weber kommt.', 'Doktor Weber kommt.'],
    ['Der 3. Termin ist morgen.', 'Der dritte Termin ist morgen.'],
    ['Von 9–11 Uhr.', 'Von 9 bis 11 Uhr.'],
    ['Ruf 0171 2345678 an.', 'Ruf 0 1 7 1, 2 3 4 5 6 7 8 an.'],
    ['Super 😊', 'Super'],
    ['Siehe https://example.org/pfad?x=1.', 'Siehe example.org.'],
    // More of the same kind.
    ['Am 3. Dezember um 9.30 Uhr.', 'Am dritten Dezember um 9 Uhr 30.'],
    ['Fr., 17.11., 14:00–15:30 Uhr', 'Freitag, siebzehnter November, 14 Uhr bis 15 Uhr 30'],
    ['Seit dem 31.12.2025.', 'Seit dem einunddreißigsten Dezember 2025.'],
    ['Termin am 2026-11-17.', 'Termin am siebzehnten November 2026.'],
    ['Am 3.10.1990 war das.', 'Am dritten Oktober neunzehnhundertneunzig war das.'],
    ['Um 08:05 Uhr und um 12:00.', 'Um 8 Uhr 5 und um 12 Uhr.'],
    ['Nur 0,99 €.', 'Nur 99 Cent.'], ['1.234,00 EUR', '1234 Euro'], ['€ 5,99', '5 Euro 99'],
    ['Das dauert 5-10 Minuten.', 'Das dauert 5 bis 10 Minuten.'], ['Mo–Fr geöffnet.', 'Montag bis Freitag geöffnet.'],
    ['15 % Rabatt, ca. 3 Std.', '15 Prozent Rabatt, zirka 3 Stunden'], ['Nr. 5 und Tel. 030 1234567', 'Nummer 5 und Telefon 0 3 0, 1 2 3 4 5 6 7'],
    ['+49 171 2345678', 'plus 4 9, 1 7 1, 2 3 4 5 6 7 8'], ['Fr. Müller kommt.', 'Frau Müller kommt.'],
    ['Zum 2. Mal.', 'Zum zweiten Mal.'], ['Am 1. Mai ist frei.', 'Am ersten Mai ist frei.'],
    ['| Name | Zeit |', 'Name, Zeit'], ['- Milch', 'Milch'], ['2. Brot', 'Brot'], ['Hallo → Welt', 'Hallo, Welt'],
    // Left alone: version numbers, an ordinary count, plain words.
    ['Version 1.8.0 ist da.', 'Version 1.8.0 ist da.'], ['Tee 2. Kaffee.', 'Tee 2. Kaffee.'], ['Ja, gern.', 'Ja, gern.'],
  ];
  for (const [text, spoken] of cases) assert.equal(speakableText(text), spoken, text);
  // Nothing left to say: no request to the voice at all.
  for (const text of ['👍', '|---|---|', '🎉✨', ' - ']) assert.equal(speakableText(text), '', text);
  // Independent review: versions, chapters, ratios, verse numbers and invoice numbers stay as written.
  for (const [text, spoken] of [
    ['Version 3.5. Das ist neu.', 'Version 3.5. Das ist neu.'], ['Kapitel 2.1. Einleitung', 'Kapitel 2.1. Einleitung'],
    ['Android 14.1. ist da', 'Android 14.1. ist da'], ['Siehe v2.3.txt', 'Siehe v2.3.txt'],
    ['Das Spiel endete 21:19.', 'Das Spiel endete 21:19.'], ['Verhältnis 3:10', 'Verhältnis 3:10'], ['Joh 3:16', 'Joh 3:16'],
    ['Rechnung 2026-0012345', 'Rechnung 2026-0012345'],
    ['IBAN DE89 3704 0044 0532 0130 00', 'IBAN D E 8 9, 3 7 0 4, 0 0 4 4, 0 5 3 2, 0 1 3 0, 0 0'],
    ['Wir sehen uns am Fr. Abend.', 'Wir sehen uns am Freitag Abend.'], ['Min. 8 Zeichen', 'mindestens 8 Zeichen'],
    ['Nach 5 Min. ist es fertig.', 'Nach 5 Minuten ist es fertig.'], ['1. FC Köln spielt.', 'erster FC Köln spielt.'],
    ['Urlaub vom 1.–3. Mai.', 'Urlaub vom ersten bis dritten Mai.'], ['Am Fr. 5.12. passt es.', 'Am Freitag, fünfter Dezember passt es.'],
    ['Am 5.12. um 9 Uhr', 'Am fünften Dezember um 9 Uhr'], ['Bis 7.1., dann frei.', 'Bis siebten Januar, dann frei.'],
    ['Treffen von 14:00–15:30.', 'Treffen von 14 Uhr bis 15 Uhr 30.'],
  ]) assert.equal(speakableText(text), spoken, text);
  // English answers lose only emojis, links and marks; German number rules stay out.
  assert.equal(speakableText('Meet at 14:30 😊 on https://example.org/a', 'en'), 'Meet at 14:30 on example.org');
});

test('a line break ends a spoken piece while the answer is still streaming', () => {
  const streamed = takeSpeechSentences('Deine Einkäufe:\n- Milch\n- Brot');
  assert.deepEqual(streamed.sentences, ['Deine Einkäufe:', '- Milch']);
  assert.equal(streamed.remainder, '- Brot');
  assert.deepEqual(takeSpeechSentences('Deine Einkäufe:\n- Milch\n- Brot\n').sentences, ['Deine Einkäufe:', '- Milch', '- Brot']);
  assert.deepEqual(takeSpeechSentences('Treffen am 17.\nNovember').sentences, ['Treffen am 17.']);
  assert.deepEqual(takeSpeechSentences('Erster Absatz.\n\nZweiter Absatz ohne Punkt\nDritter', {final: true}).sentences,
    ['Erster Absatz.', 'Zweiter Absatz ohne Punkt', 'Dritter']);
  const text = 'Heute:\n1. Zahnarzt um 9:30 Uhr\n2. Einkauf bei Dr. Weber\n**Danach** frei. Ende!';
  const expected = takeSpeechSentences(text, {final: true}).sentences;
  assert.deepEqual(expected, ['Heute:', '1. Zahnarzt um 9:30 Uhr', '2. Einkauf bei Dr. Weber', 'Danach frei.', 'Ende!']);
  for (let step = 1; step <= text.length; step++) {
    let raw = '', consumed = 0;
    const result = [];
    for (let i = 0; i < text.length; i += step) {
      raw += text.slice(i, i + step);
      const parsed = takeSpeechSentences(raw, {from: consumed});
      consumed = parsed.consumed; result.push(...parsed.sentences);
    }
    result.push(...takeSpeechSentences(raw, {from: consumed, final: true}).sentences);
    assert.deepEqual(result, expected, `delta size ${step}`);
  }
});

test('a long first sentence may start the voice at its first comma after about 40 characters', () => {
  const text = 'Ich habe in deinem Kalender für morgen nachgesehen, und du hast zwei Termine';
  assert.deepEqual(takeSpeechSentences(text).sentences, []);
  assert.deepEqual(takeSpeechSentences(text, {early: true}).sentences, ['Ich habe in deinem Kalender für morgen nachgesehen,']);
  // Only the very first piece, and never inside "9 – 11 Uhr" or "12,50 €".
  assert.deepEqual(takeSpeechSentences('Kurz. ' + text, {early: true}).sentences, ['Kurz.']);
  assert.deepEqual(takeSpeechSentences(text, {early: true, from: 10}).sentences, []);
  assert.deepEqual(takeSpeechSentences('Dein Termin beim Zahnarzt morgen früh dauert 9 – 11 Uhr und kostet', {early: true}).sentences, []);
  assert.deepEqual(takeSpeechSentences('Die Rechnung für den Einkauf von gestern beträgt 12,50 € und', {early: true}).sentences, []);
  assert.deepEqual(takeSpeechSentences('Hallo, das ist ein Satz mit einer Länge über vierzig – und danach weiter', {early: true}).sentences,
    ['Hallo, das ist ein Satz mit einer Länge über vierzig –']);
});

function voiceHarness({reply, name = 'MyAI', transcript = 'Was steht morgen an?', toolPhraseDelayMs = 0} = {}) {
  const {button} = mockBrowser();
  const stored = new Map();
  window.localStorage = {getItem: key => stored.get(key) ?? null, setItem: (key, value) => stored.set(key, String(value))};
  const syntheses = [], sent = [], states = [], timings = [];
  let cues = 0;
  window.dispatchEvent = event => {
    if (event.type === 'myai:voice-status' && states.at(-1) !== event.detail.text) states.push(event.detail.text);
    if (event.type === 'myai:voice-timing') timings.push(event.detail);
  };
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: transcript}; }};
    if (String(url).includes('/synthesize')) { syntheses.push(JSON.parse(options.body).text); return {ok: true, async blob() { return {}; }}; }
    return {ok: true};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    getAssistantName: () => name, cue: () => { cues++; }, toolPhraseDelayMs,
    sendMessage: async (text, options) => { sent.push([text, options]); return reply(options); }});
  const status = button.parent.sibling.children.find(item => item.id === 'myai-voice-status');
  async function speak() {
    const before = MockAudioContext.instances.length;
    button.dispatch('click');
    await until(() => MockAudioContext.instances.length > before && MockAudioContext.instances.at(-1).processor?.onaudioprocess,
      'recording did not start');
    emit(MockAudioContext.instances.at(-1), 0.15);
    button.dispatch('click');
  }
  const done = () => { delete window.localStorage; window.dispatch('myai:voice-stop'); };
  return {button, status, stored, syntheses, sent, states, timings, speak, done, cues: () => cues};
}

test('a spoken message is marked as spoken and only the voice gets the prepared wording', async () => {
  const answer = 'Am 17.11.2026 um 14:30 Uhr 😊\n- Raum 3\n- Kosten: 12,50 €';
  let streamed;
  const voice = voiceHarness({name: 'Jarvis', reply: async ({onDelta}) => {
    onDelta(answer.slice(0, 31));
    await until(() => voice.syntheses.length === 1, 'the first line was not spoken while the answer streamed');
    streamed = voice.syntheses.slice();
    onDelta(answer.slice(31));
    return answer;
  }});
  try {
    await voice.speak();
    await until(() => voice.syntheses.length === 3 && MockAudio.instances.length === 3, 'answer not spoken');
    assert.equal(voice.sent[0][0], 'Was steht morgen an?');
    assert.equal(voice.sent[0][1].spoken, true);
    assert.equal(voice.sent[0][1].responseLanguage, 'de');
    assert.deepEqual(streamed, ['Am siebzehnten November 2026 um 14 Uhr 30']);
    assert.deepEqual(voice.syntheses, ['Am siebzehnten November 2026 um 14 Uhr 30', 'Raum 3', 'Kosten: 12 Euro 50']);
    assert.equal(voice.cues(), 1, 'one soft tone when the request goes out');
    assert.ok(voice.states.includes('Jarvis antwortet …') && voice.states.includes('Jarvis spricht …'), voice.states.join(' | '));
    assert.ok(!voice.states.some(text => /MyAI (spricht|antwortet)/.test(text)));
  } finally { voice.done(); }
});

test('a tool start says one fixed short sentence, only while nothing else was said', async () => {
  const voice = voiceHarness({reply: async ({onDelta, onTool}) => {
    onTool('manage_calendar');
    onTool('manage_calendar');
    onTool('web_search');
    await until(() => MockAudio.instances.length === 1, 'the wait sentence did not sound');
    onDelta('Morgen ist frei. ');
    return 'Morgen ist frei.';
  }});
  try {
    await voice.speak();
    await until(() => voice.syntheses.length === 2 && MockAudio.instances.length === 2, 'tool sentence and answer missing');
    assert.deepEqual(voice.syntheses, ['Moment, ich kümmere mich um den Kalender.', 'Morgen ist frei.']);
  } finally { voice.done(); }

  // The model announced the tool itself: its sentence is said at once, no second one.
  const own = voiceHarness({reply: async ({onDelta, onTool}) => {
    onDelta('Moment, ich schaue nach.');
    onTool('web_search');
    await until(() => own.syntheses.length === 1, 'the text before the tool waited for the final answer');
    onDelta('Es regnet.');
    return 'Moment, ich schaue nach.Es regnet.';
  }});
  try {
    await own.speak();
    await until(() => own.syntheses.length === 2 && MockAudio.instances.length === 2, 'answer missing');
    assert.deepEqual(own.syntheses, ['Moment, ich schaue nach.', 'Es regnet.']);
  } finally { own.done(); }
});

test('a failed or empty answer is said, and the conversation keeps listening', async () => {
  for (const [reply, said, shown] of [
    [async ({onSent}) => { onSent(); return false; }, 'Das hat gerade nicht geklappt. Details stehen im Chat.', 'Das hat gerade nicht geklappt. Details stehen im Chat.'],
    [async ({onSent}) => { onSent(); throw new Error('Verbindung unterbrochen.'); }, 'Das hat gerade nicht geklappt. Details stehen im Chat.', 'Verbindung unterbrochen.'],
    [async ({onSent}) => { onSent(); return ''; }, 'Die Antwort steht im Chat. Bitte schau dort nach.', 'Die Antwort steht im Chat. Bitte schau dort nach.'],
  ]) {
    const voice = voiceHarness({reply});
    try {
      await voice.speak();
      await until(() => voice.syntheses.length === 1 && MockAudio.instances.length === 1, 'note not spoken');
      assert.deepEqual(voice.syntheses, [said]);
      await until(() => voice.status.textContent === shown, 'note not shown: ' + voice.status.textContent);
    } finally { voice.done(); }
  }

  // Dialogue: after the spoken failure the microphone opens again.
  const {button} = mockBrowser();
  const syntheses = [];
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Wie wird das Wetter?'}; }};
    if (String(url).includes('/synthesize')) { syntheses.push(JSON.parse(options.body).text); return {ok: true, async blob() { return {}; }}; }
    return {ok: true};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async (_text, {onSent}) => { onSent(); return false; }});
  const find = root => root?.id === 'myai-voice-dialog' ? root : root?.children?.map(find).find(Boolean);
  const dialog = find(button.parent.sibling);
  dialog.checked = true; dialog.dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor?.onaudioprocess, 'dialog capture did not start');
  await emitTimed(MockAudioContext.instances[0], 0.15, 4);
  await emitTimed(MockAudioContext.instances[0], 0.001, 7);
  await until(() => syntheses.length === 1 && MockAudioContext.instances.length === 2, 'dialogue did not go on after the failure');
  assert.deepEqual(syntheses, ['Das hat gerade nicht geklappt. Details stehen im Chat.']);
  assert.equal(dialog.checked, true);
  window.dispatch('myai:voice-stop');

  // Not sent at all (no model chosen): the dictation stays, nothing is played.
  const quiet = voiceHarness({reply: async () => false});
  try {
    await quiet.speak();
    await until(() => quiet.status.textContent === 'Nicht gesendet. Details stehen im Chat.', 'not-sent hint missing');
    assert.deepEqual(quiet.syntheses, []);
    assert.equal(MockAudio.instances.length, 0);
  } finally { quiet.done(); }
});

test('short noises and an invented "Vielen Dank." after a short sound never become a message', async () => {
  const originalPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  try {
    const {button} = mockBrowser();
    const sent = [], recognitions = [];
    globalThis.fetch = async url => {
      if (String(url).includes('/transcribe')) { recognitions.push(url); return {ok: true, async json() { return {text: 'Vielen Dank.'}; }}; }
      return {ok: true, async blob() { return {}; }};
    };
    initMyaiVoice({commandDialogue: true, sendByCommand: false, prepareRecording: async () => '', canSend: () => true, saveDraft() {},
      stopReply: async () => {}, sendMessage: async text => { sent.push(text); return 'Gern.'; }});
    button.dispatch('click');
    await until(() => MockAudioContext.instances[0]?.processor, 'capture missing');
    const phrase = async (context, loudMs) => {
      for (let at = 0; at <= loudMs; at += 100) { now += 100; emit(context, 0.15, 1); }
      now += 800; emit(context, 0.001, 1);
      await new Promise(resolve => setTimeout(resolve, 20));
    };
    // About 0.2 s of sound: a knock, discarded before recognition.
    await phrase(MockAudioContext.instances[0], 100);
    await until(() => MockAudioContext.instances.length === 2, 'listening did not go on after the noise');
    assert.equal(recognitions.length, 0);
    // About 0.4 s: recognized, but "Vielen Dank." that short is a Whisper invention.
    await phrase(MockAudioContext.instances[1], 300);
    await until(() => recognitions.length === 1 && MockAudioContext.instances.length === 3, 'short thanks not checked');
    assert.deepEqual(sent, []);
    // Said for real it takes longer and is sent.
    await phrase(MockAudioContext.instances[2], 700);
    await until(() => sent.length === 1, 'real thanks was not sent');
    assert.deepEqual(sent, ['Vielen Dank.']);
    window.dispatch('myai:voice-stop');
  } finally { globalThis.performance = originalPerformance; }
});

test('a wait sentence before the first model text does not leave a gap in the times', async () => {
  const voice = voiceHarness({reply: async ({onDelta, onTool}) => {
    onTool('manage_calendar');
    // The short sentence sounds while the model has not written anything yet.
    await until(() => voice.timings.length === 1, 'the wait sentence did not sound first');
    assert.equal(voice.timings[0].firstText, null, 'no text yet at the first sound');
    onDelta('Morgen ist frei. ');
    return 'Morgen ist frei.';
  }});
  // Real audio resolves play() when the sound starts, long before it ends.
  MockAudio.hold = true;
  try {
    await voice.speak();
    await until(() => voice.timings.length === 2, 'the record was not completed when the text arrived');
    const saved = JSON.parse(voice.stored.get(TIMING_KEY));
    assert.equal(saved.length, 1, 'the same turn is one row');
    for (const key of ['recognized', 'firstText', 'firstSound']) assert.ok(Number.isInteger(saved[0][key]), key);
    assert.equal(saved[0].at, voice.timings[0].at);
    assert.ok(!voice.stored.get(TIMING_KEY).includes('Morgen'));
    assert.equal(saved[0].fillerSound, saved[0].firstSound);
    assert.equal(saved[0].contentSound, null, 'the wait sentence is not the answer');
    MockAudio.instances[0].end();
    await until(() => voice.timings.length === 3, 'the first words of the answer were not timed');
    const [full] = JSON.parse(voice.stored.get(TIMING_KEY));
    assert.ok(Number.isInteger(full.contentSound) && full.contentSound >= full.fillerSound);
  } finally { voice.done(); }
});

test('the developer view gets the times of a voice turn, never its words', async () => {
  const voice = voiceHarness({reply: async ({onDelta}) => { onDelta('Guten Tag. '); return 'Guten Tag.'; }});
  const seen = voice.timings;
  // Real audio resolves play() when the sound starts, long before it ends.
  MockAudio.hold = true;
  const finishSound = async count => {
    await until(() => MockAudio.instances.length === count && MockAudio.instances.at(-1).started, 'sound did not start');
    await new Promise(resolve => setTimeout(resolve, 0));
    MockAudio.instances.at(-1).end();
    await until(() => voice.status.textContent === '', 'turn did not finish');
  };
  try {
    await voice.speak();
    await finishSound(1);
    await until(() => voice.stored.has(TIMING_KEY), 'times not stored');
    const [record] = JSON.parse(voice.stored.get(TIMING_KEY));
    assert.deepEqual(Object.keys(record).sort(), ['at', 'contentSound', 'fillerSound', 'firstSound', 'firstText', 'recognized']);
    assert.equal(record.fillerSound, null);
    assert.equal(record.contentSound, record.firstSound, 'the first sound was the answer itself');
    for (const key of ['recognized', 'firstText', 'firstSound']) assert.ok(Number.isInteger(record[key]) && record[key] >= 0, key);
    assert.ok(record.recognized <= record.firstText && record.firstText <= record.firstSound);
    assert.ok(!voice.stored.get(TIMING_KEY).includes('Guten') && !voice.stored.get(TIMING_KEY).includes('morgen'));
    assert.equal(seen.length, 1);
    for (let turn = 0; turn < 6; turn++) {
      await voice.speak();
      await finishSound(turn + 2);
      await until(() => seen.length === turn + 2, 'next turn missing');
    }
    assert.equal(JSON.parse(voice.stored.get(TIMING_KEY)).length, 5, 'only the last five turns are kept');
  } finally { voice.done(); }
});

test('"Automatisch" keeps German number rules away from an English answer', async () => {
  const {button} = mockBrowser();
  const syntheses = [];
  window.sessionStorage = new Map();
  window.sessionStorage.getItem = key => window.sessionStorage.get(key);
  window.sessionStorage.setItem = (key, value) => window.sessionStorage.set(key, value);
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Wann ist der Termin heute?'}; }};
    if (String(url).includes('/synthesize')) { syntheses.push(JSON.parse(options.body).text); return {ok: true, async blob() { return {}; }}; }
    return {ok: true};
  };
  const answer = 'Sure, your meeting with the team is at 14:30 today. It costs 12,50 € in total.';
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {},
    sendMessage: async () => answer});
  const language = byId(button.parent.sibling, 'myai-voice-language');
  language.value = 'auto'; language.dispatch('change');
  button.dispatch('click');
  await until(() => MockAudioContext.instances[0]?.processor?.onaudioprocess, 'recording did not start');
  emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
  await until(() => syntheses.length === 2, 'answer not spoken');
  assert.deepEqual(syntheses, ['Sure, your meeting with the team is at 14:30 today.', 'It costs 12,50 € in total.']);
  delete window.sessionStorage;
  window.dispatch('myai:voice-stop');
});

test('echo during an interruption is recognized in the shown and in the spoken wording', () => {
  const echo = 'Am siebzehnten November um 14 Uhr 30\nAm 17.11. um 14:30 Uhr';
  assert.equal(isVoiceEcho('am siebzehnten November', echo), true);
  assert.equal(isVoiceEcho('Am 17.11. um 14:30', echo), true);
  assert.equal(isVoiceEcho('Nein, ich meinte morgen', echo), false);
});


// Sprachmodus E2: headphones let any sentence interrupt; a loudspeaker keeps
// talking through short noises and still needs „Stopp“ or the name. No switch; unsure = loudspeaker.
test('the output device decides; unsure is the loudspeaker', () => {
  const out = (label, deviceId = 'default') => ({kind: 'audiooutput', deviceId, label});
  // Review 3.12.: only unambiguous headsets and Bluetooth/USB headphones count.
  assert.equal(outputRoute([out('Standard – Kopfhörer (Realtek(R) Audio)')]), 'speaker', 'a built-in jack may be a speaker box');
  assert.equal(outputRoute([out('Standard – Kopfhörer (Frontbuchse)')]), 'speaker');
  assert.equal(outputRoute([out('Default - Headphones')]), 'speaker');
  assert.equal(outputRoute([out('Default - AirPods Pro (Bluetooth)')]), 'headphones');
  assert.equal(outputRoute([out('Standard – Kopfhörer (WH-1000XM4) (Bluetooth)')]), 'headphones');
  assert.equal(outputRoute([out('Standard – Headset (Jabra Evolve 65, USB)')]), 'headphones');
  assert.equal(outputRoute([out('Standard – Lautsprecher (JBL Flip, Bluetooth)')]), 'speaker');
  assert.equal(outputRoute([out('Standard – Lautsprecher (Realtek(R) Audio)'), out('Kopfhörer', 'abc')]), 'speaker',
    'a headphone that is not the one playing does not count');
  assert.equal(outputRoute([out('Built-in Audio Analog Stereo')]), 'speaker');
  assert.equal(outputRoute([out('')]), 'speaker', 'no name before the microphone was allowed');
  assert.equal(outputRoute([]), 'speaker');
  assert.equal(outputRoute([{kind: 'audioinput', deviceId: 'default', label: 'Headset-Mikrofon (Jabra, Bluetooth)'}]), 'headphones');
  assert.equal(outputRoute([{kind: 'audioinput', deviceId: 'default', label: 'Headset Microphone (Realtek)'}]), 'speaker');
  assert.equal(outputRoute([{kind: 'audioinput', deviceId: 'default', label: 'Freisprecheinrichtung (Auto)'}]), 'speaker');
  assert.equal(outputRoute([out('AirPods (Bluetooth)')], 'speaker'), 'speaker', 'Android knows best');
  assert.equal(outputRoute([], 'headphones'), 'headphones');
  assert.equal(outputRoute([], 'car'), 'speaker');
});

// A stand-in for Silero: loud frames are speech (the real model is checked in myai_voice_vad).
const fakeOrt = {
  env: {wasm: {}},
  Tensor: class { constructor(type, data, dims) { Object.assign(this, {type, data, dims}); } },
  InferenceSession: {async create() { return {async run(feeds) {
    const x = feeds.input.data; let energy = 0;
    for (let i = 64; i < x.length; i++) energy += x[i] * x[i];
    return {output: {data: [Math.sqrt(energy / (x.length - 64)) > 0.02 ? 0.95 : 0.02]}, stateN: {data: feeds.state.data}};
  }}; }},
};

async function replyWithMonitor(route, transcript, {vad = false, mode = null, answer = 'Der Termin ist am Freitag um zehn.', reply = null, stopReply = null,
  name = 'MyAI', offers = null} = {}) {
  const oldPerformance = globalThis.performance;
  let now = 1000;
  globalThis.performance = {now: () => now};
  const {button} = mockBrowser();
  window.__myaiAndroidAudioRoute = route;
  const vadModule = await import('../myai/web/js/myaiVoiceVad.js');
  vadModule.resetVad();
  await vadModule.loadVad({importer: async () => { if (vad) return fakeOrt; throw new Error('404'); }});
  const find = (root, id) => root?.id === id ? root : root?.children?.map(child => find(child, id)).find(Boolean);
  const control = id => find(button.parent.sibling, 'myai-voice-' + id);
  let transcriptions = 0, stops = 0;
  const sent = [], spoken = [], drafts = [];
  const heard = Array.isArray(transcript) ? transcript.slice() : null;
  MockAudio.hold = true;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) {
      const text = ++transcriptions === 1 ? 'Wann ist der Termin?' : heard ? heard.shift() ?? '' : transcript;
      return {ok: true, async json() { return {text}; }};
    }
    if (String(url).includes('/synthesize')) spoken.push(JSON.parse(options.body).text);
    return {ok: true, async blob() { return {}; }};
  };
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft: text => { drafts.push(text); },
    getAssistantName: () => name, spokenOffers: offers, toolPhraseDelayMs: 0,
    stopReply: async () => { stops++; return stopReply?.(); },
    sendMessage: async (text, options) => {
      sent.push(text);
      if (sent.length === 1 && reply) return reply(options);
      if (sent.length === 1) options.onDelta(answer + ' ');
      return answer;
    }});
  control('interrupt-mode').value = 'every'; control('interrupt-mode').dispatch('change');
  if (mode) { control('interrupt-mode').value = mode; control('interrupt-mode').dispatch('change'); }
  control('dialog').checked = true; control('dialog').dispatch('change');
  await until(() => MockAudioContext.instances[0]?.processor, 'dialog capture missing');
  const step = (context, value, count) => { for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); } };
  // With the model, frames reach it asynchronously, like in the browser.
  const talk = async (context, value, count) => {
    for (let i = 0; i < count; i++) { now += 130; emit(context, value, 1); await new Promise(resolve => setTimeout(resolve, 0)); }
  };
  step(MockAudioContext.instances[0], 0.15, 4); step(MockAudioContext.instances[0], 0.001, 7);
  await until(() => MockAudio.instances[0]?.started && MockAudioContext.instances[1]?.processor, 'interrupt monitor missing');
  const done = () => { window.dispatch('myai:voice-stop'); delete window.__myaiAndroidAudioRoute; globalThis.performance = oldPerformance; };
  const live = byId(button.parent.previous, 'myai-voice-live');
  return {monitor: MockAudioContext.instances[1], step, talk, sent, spoken, drafts, control, live, stops: () => stops, transcriptions: () => transcriptions, done};
}

test('with headphones any sentence interrupts at once and becomes the next message', async () => {
  const run = await replyWithMonitor('headphones', 'Nein, ich meinte morgen.');
  try {
    run.step(run.monitor, 0.15, 1);
    assert.equal(MockAudio.instances[0].paused, true, 'headphones stop the voice at the first sound');
    run.step(run.monitor, 0.15, 4); run.step(run.monitor, 0.001, 7);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'the unaddressed correction did not interrupt');
    assert.deepEqual(run.sent, ['Wann ist der Termin?', 'Nein, ich meinte morgen.']);
  } finally { run.done(); }
});

test('over a loudspeaker a short noise never pauses the voice and an unaddressed sentence does not interrupt', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, ich meinte morgen.');
  try {
    run.step(run.monitor, 0.15, 1); run.step(run.monitor, 0.001, 7);
    assert.notEqual(MockAudio.instances[0].paused, true, 'a knock does not make the voice stutter');
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(run.transcriptions(), 1, 'a short noise is not even recognized');
    run.step(run.monitor, 0.15, 5); run.step(run.monitor, 0.001, 7);
    assert.equal(MockAudio.instances[0].paused, true, 'real speech pauses the voice to listen');
    await until(() => run.transcriptions() === 2, 'the speech was not checked');
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(run.stops(), 0, 'without „Stopp“ or the name the answer goes on');
    assert.deepEqual(run.sent, ['Wann ist der Termin?']);
  } finally { run.done(); }
});


// Every sentence interrupts, also over a loudspeaker.
test('the echo check knows the sentence being read and its neighbours, but never takes a correction', () => {
  const said = ['Der Termin ist am Dienstag um zehn Uhr beim Zahnarzt.', 'Danach hast du frei.', 'Soll ich dich erinnern?'];
  assert.equal(voiceEchoOf('der Termin ist am Dienstag', said), 'run', 'the same words in the same order');
  assert.equal(voiceEchoOf('Dienstag zehn Uhr Zahnarzt frei', said), 'run', '80 % of the words in the same order');
  assert.equal(voiceEchoOf('frei Zahnarzt Dienstag zehn Uhr', said), 'mostly', 'four content words from what was read, out of order');
  assert.equal(voiceEchoOf('', said), null, 'nothing recognised is no echo');
  // Real corrections that reuse MyAI's own words.
  for (const correction of ['Nein, nicht Dienstag', 'Das ist nicht richtig', 'Ist das am Dienstag?', 'Nein, der Termin ist am Mittwoch',
    'Moment, lieber am Freitag']) {
    assert.equal(voiceEchoOf(correction, said, 'Thorsten'), null, correction);
  }
});

test('a distorted echo is still MyAI’s own voice', () => {
  const said = ['Der Termin ist am Dienstag um zehn Uhr beim Zahnarzt.', 'Denk bitte daran, die Karte mitzunehmen.',
    'Nein, das geht leider erst nächste Woche.', 'Moment, ich schaue nach.'];
  assert.equal(voiceEchoOf('Termin am Dienstag um 10 Uhr', said), 'run', 'a digit for the number word');
  assert.equal(voiceEchoOf('denk bitte dran die Karte mitzunehmen', said), 'run', '„dran“ for „daran“');
  assert.equal(voiceEchoOf('der Termine ist am Dinstag um zehn', said), 'run', 'one wrong letter per word');
  assert.equal(voiceEchoOf('Nein, das geht leider erst nächste Woche.', said, 'Thorsten'), 'run', 'MyAI’s own sentence starting with „Nein“');
  assert.equal(voiceEchoOf('Moment ich schaue nach', said), 'run', '… and with „Moment“');
  assert.equal(voiceEchoOf('Thorsten, der Termin ist am Dienstag', said, 'Thorsten'), 'run', 'name plus MyAI’s own words is checked first');
  assert.equal(voiceEchoOf('Zahnarzt Dienstag', said), null, 'not in the order MyAI said them');
  assert.equal(voiceEchoOf('Dienstag', said, '', said[0]), 'near', 'a single word only from the sentence playing');
  assert.equal(voiceEchoOf('Dienstag', said, '', said[1]), null);
  assert.equal(voiceEchoOf('Mittwoch', said, '', said[0]), null);
});

test('over a loudspeaker every sentence interrupts: quieter after 0.4 s of speech, stopped once the words are known', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, ich meinte morgen.', {vad: true});
  try {
    const audio = MockAudio.instances[0];
    await run.talk(run.monitor, 0.15, 1);
    assert.notEqual(audio.paused, true, 'no stutter at the first sound');
    assert.notEqual(audio.volume, 0.3);
    await run.talk(run.monitor, 0.15, 5);
    assert.equal(audio.volume, 0.3, 'after 0.4 s of real speech the voice gets quieter');
    assert.notEqual(audio.paused, true, 'but keeps talking until the words are known');
    await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'the sentence did not interrupt');
    assert.deepEqual(run.sent, ['Wann ist der Termin?', 'Nein, ich meinte morgen.']);
  } finally { run.done(); }
});

test('MyAI’s own voice never interrupts; an empty recognition does not count; twice the same words switch to „Stopp“', async () => {
  const run = await replyWithMonitor('speaker', ['Der Termin ist am Freitag um zehn.', '', '', 'der Termin ist am Freitag'], {vad: true});
  try {
    const audio = MockAudio.instances[0];
    for (const round of [1, 2, 3, 4]) {
      await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
      await until(() => run.transcriptions() === round + 1 && audio.volume === 1, 'echo round ' + round + ' was not ignored');
      assert.equal(run.stops(), 0, 'its own voice does not stop the answer');
      if (round === 3) {
        await new Promise(resolve => setTimeout(resolve, 10));
        assert.equal(run.spoken.filter(text => text.startsWith('Ich höre mich selbst')).length, 0, 'empty recognitions did not count');
      }
    }
    await new Promise(resolve => setTimeout(resolve, 10));
    audio.end();
    await until(() => run.spoken.includes('Ich höre mich selbst. Sag meinen Namen, wenn du mich unterbrechen willst.'), 'the switch was not said');
    assert.equal(run.spoken.filter(text => text.startsWith('Ich höre mich selbst')).length, 1, 'said once');
  } finally { run.done(); }
});

test('the setting „Nur mit Stopp oder meinem Namen“ keeps an unaddressed sentence from interrupting', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, ich meinte morgen.', {vad: true, mode: 'command'});
  try {
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.transcriptions() === 2, 'the speech was not checked');
    await new Promise(resolve => setTimeout(resolve, 20));
    assert.equal(run.stops(), 0);
    assert.deepEqual(run.sent, ['Wann ist der Termin?']);
  } finally { run.done(); }
});


test('a correction in MyAI’s own words interrupts over the loudspeaker', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, der Termin ist am Mittwoch.', {vad: true});
  try {
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'the correction did not interrupt');
    assert.equal(run.sent[1], 'Nein, der Termin ist am Mittwoch.');
  } finally { run.done(); }
});

test('„Stopp“ interrupts even while MyAI itself says „Stopp“', async () => {
  const run = await replyWithMonitor('speaker', 'Stopp.', {vad: true, answer: 'Sag Stopp, wenn ich aufhören soll.'});
  try {
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1, '„Stopp“ did not stop');
    assert.deepEqual(run.sent, ['Wann ist der Termin?'], 'Stopp is not sent as a message');
  } finally { run.done(); }
});

test('speaking across a sentence end keeps the next sentence quiet until the check is done', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, ich meinte morgen.', {vad: true,
    answer: 'Der Termin ist am Freitag um zehn. Danach hast du frei.'});
  try {
    const first = MockAudio.instances[0];
    await run.talk(run.monitor, 0.15, 5);
    assert.equal(first.volume, 0.3);
    first.end();
    await until(() => MockAudio.instances[1]?.started, 'the next sentence did not start');
    await run.talk(run.monitor, 0.15, 1);
    assert.equal(MockAudio.instances[1].volume, 0.3, 'the next sentence starts quiet while the check is open');
    await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1, 'the sentence did not interrupt');
  } finally { run.done(); }
});

test('with headphones a word MyAI just said, repeated as a question, interrupts', async () => {
  const run = await replyWithMonitor('headphones', 'Freitag?', {vad: true});
  try {
    await run.talk(run.monitor, 0.15, 4); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'the question did not interrupt');
    assert.equal(run.sent[1], 'Freitag?');
  } finally { run.done(); }
});


test('a distorted echo heard again and again never loops: MyAI switches to „Stopp“ once', async () => {
  const run = await replyWithMonitor('speaker', ['Termin am Freitag um 10', 'der Termine ist am Freitag', 'Termin Freitag 10'], {vad: true});
  try {
    const audio = MockAudio.instances[0];
    for (const round of [1, 2]) {
      await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
      await until(() => run.transcriptions() === round + 1 && audio.volume === 1, 'distorted echo ' + round + ' was not ignored');
    }
    assert.equal(run.stops(), 0);
    audio.end();
    await until(() => run.spoken.filter(text => text.startsWith('Ich höre mich selbst')).length === 1, 'self-protection did not switch');
  } finally { run.done(); }
});

test('after a trouble the next answer can be interrupted again', async () => {
  const run = await replyWithMonitor('headphones', ['Und übermorgen?', 'Nein, ich meinte morgen.'], {vad: true});
  try {
    // A far too long interruption pauses interrupting for this answer only.
    run.step(run.monitor, 0.15, 240);
    assert.equal(MockAudioContext.instances[1].closed, true, 'the monitor gave up for this answer');
    MockAudio.instances[0].end();
    await until(() => MockAudioContext.instances.length === 3 && MockAudioContext.instances[2].processor, 'the conversation did not listen again');
    run.step(MockAudioContext.instances[2], 0.15, 4); run.step(MockAudioContext.instances[2], 0.001, 7);
    await until(() => run.sent.length === 2 && MockAudioContext.instances[3]?.processor, 'the next answer has no interruption monitor');
    await run.talk(MockAudioContext.instances[3], 0.15, 4); await run.talk(MockAudioContext.instances[3], 0.001, 8);
    await until(() => run.stops() === 1, 'the next answer was not interruptible');
  } finally { run.done(); }
});


test('short real answers are never swallowed as echo', () => {
  // The words appear in what was read, but not side by side.
  const said = ['Ja, das passt. Ich lege den Termin auf Dienstag, damit du genau morgen Bescheid weißt.',
    'Bitte denk am Abend an die Karte für den Zahnarzt.'];
  for (const answer of ['ja genau', 'bitte morgen', 'auf morgen', 'am Dienstag?', 'um zehn Uhr?']) {
    assert.equal(voiceEchoOf(answer, said), null, answer);
  }
  // Two or three words side by side are an echo; two do not count for the self-protection.
  assert.equal(voiceEchoOf('auf Dienstag', said), 'near');
  assert.equal(voiceEchoOf('Termin auf Dienstag', said), 'run');
  assert.equal(voiceEchoOf('Termin auf Dinstag', said), 'run', 'one wrong letter still allowed');
  // With headphones only three or more words can be an echo.
  assert.equal(voiceEchoOf('auf Dienstag', said, '', '', {minWords: 3}), null);
  assert.equal(voiceEchoOf('Termin auf Dienstag', said, '', '', {minWords: 3}), 'run');
});

test('a short answer over the loudspeaker interrupts although MyAI used the same words', async () => {
  const run = await replyWithMonitor('speaker', 'bitte morgen', {vad: true,
    answer: 'Bitte sag mir, ob der Termin morgen oder übermorgen passen soll.'});
  try {
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'the short answer was swallowed as echo');
    assert.equal(run.sent[1], 'bitte morgen');
  } finally { run.done(); }
});

// --- Diktat: Text kommt ins Eingabefeld, gesendet wird nie ----------------------------------------

function byClass(root, name) {
  return String(root?.className || '').split(' ').includes(name) ? root : root?.children?.map(child => byClass(child, name)).find(Boolean);
}

// An input box that behaves like the page's: the voice only ever appends to its end.
function dictationRig({initial = '', texts = []} = {}) {
  const {button} = mockBrowser();
  const clock = {now: 1000};
  const real = globalThis.performance;
  globalThis.performance = {now: () => clock.now};
  const box = {value: initial, focused: 0};
  const sent = [], requests = [], queue = [...texts];
  globalThis.fetch = async url => {
    if (String(url).includes('/transcribe')) {
      return new Promise(resolve => {
        const entry = {resolve: text => resolve({ok: true, async json() { return {text}; }})};
        requests.push(entry);
        if (queue.length) entry.resolve(queue.shift());
      });
    }
    return {ok: true, async json() { return {stt: true, tts: true}; }};
  };
  initMyaiVoice({
    prepareRecording: async () => '', canSend: () => true, stopReply: async () => {},
    saveDraft: () => assert.fail('dictation never goes through the conversation path'),
    sendMessage: async text => { sent.push(text); return ''; },
    composerDraft: {
      append: text => { box.value += (box.value && !/\s$/.test(box.value) ? ' ' : '') + text.trim(); },
      read: () => box.value,
      focus: () => { box.focused++; },
    },
  });
  const panel = button.parent.sibling;
  const context = () => MockAudioContext.instances.at(-1);
  // Speech, then silence long enough to end the piece (a dictation pause is one second).
  const speak = (loud = 8, quiet = 14) => {
    for (let n = 0; n < loud; n++) { clock.now += 100; emit(context(), 0.15, 1); }
    for (let n = 0; n < quiet; n++) { clock.now += 100; emit(context(), 0.001, 1); }
  };
  const live = byId(button.parent.previous, 'myai-voice-live');
  return {button, panel, box, sent, requests, clock, context, speak, live, done: () => { globalThis.performance = real; window.dispatch('myai:voice-stop'); },
    start: async () => {
      byId(panel, 'myai-voice-dictate').dispatch('click');
      await until(() => context()?.processor?.onaudioprocess, 'dictation did not start');
    }};
}

test('dictation writes piece by piece into the input box and never sends, not even on „senden“', async () => {
  const run = dictationRig({texts: ['Schreib an Anna, bitte senden', 'Bis morgen.']});
  try {
    await run.start();
    run.speak();
    await until(() => run.box.value === 'Schreib an Anna, bitte senden', 'first piece missing');
    await until(() => MockAudioContext.instances.length === 2, 'the microphone did not stay open');
    run.speak();
    await until(() => run.box.value === 'Schreib an Anna, bitte senden Bis morgen.', 'second piece missing');
    assert.deepEqual(run.sent, [], 'a spoken „senden“ or a pause never sends');
    assert.equal(run.requests.length, 2);
    await until(() => MockAudioContext.instances.length === 3, 'the microphone did not stay open');
    // „Fertig“ (the Sprechen button) ends it: microphone closed, cursor back in the input box.
    run.button.dispatch('click');
    assert.equal(run.context().closed, true);
    assert.ok(run.box.focused >= 1);
    assert.deepEqual(run.sent, []);
  } finally { run.done(); }
});

test('typing while dictating is kept; Esc keeps everything and drops only the piece still being recognized', async () => {
  const run = dictationRig({initial: 'Hallo Anna.', texts: ['Erster Teil.']});
  try {
    await run.start();
    run.speak();
    await until(() => run.box.value === 'Hallo Anna. Erster Teil.', 'first piece missing');
    await until(() => MockAudioContext.instances.length === 2, 'the microphone did not stay open');
    run.box.value += ' Meine Ergänzung.';           // the person types in between
    run.speak();
    await until(() => run.requests.length === 2, 'second recognition not requested');
    const contexts = MockAudioContext.instances.length;
    document.dispatch('keydown', {key: 'Escape'});
    run.requests[1].resolve('Verlorener Teil.');       // the answer arrives after Esc
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.equal(run.box.value, 'Hallo Anna. Erster Teil. Meine Ergänzung.', 'nothing added, nothing removed');
    assert.equal(MockAudioContext.instances.length, contexts, 'no new capture after Esc');
    assert.equal(MockAudioContext.instances.at(-1).closed, true);
    assert.match(byId(run.panel, 'myai-voice-status').textContent, /Diktat abgebrochen.*bleibt/);
    document.dispatch('keydown', {key: 'Escape'});   // a second Esc outside dictation does nothing
  } finally { run.done(); }
});

test('„Fertig“ in the middle of a sentence still adds that sentence, then stops', async () => {
  const run = dictationRig();
  try {
    await run.start();
    for (let n = 0; n < 8; n++) { run.clock.now += 100; emit(run.context(), 0.15, 1); }   // still speaking
    run.button.dispatch('click');
    await until(() => run.requests.length === 1, 'the last piece was not recognized');
    run.requests[0].resolve('Das war der Rest.');
    await until(() => run.box.value === 'Das war der Rest.', 'the last piece was dropped');
    await until(() => /Diktat steht im Eingabefeld/.test(byId(run.panel, 'myai-voice-status').textContent), 'no closing note');
    assert.equal(MockAudioContext.instances.length, 1, 'no new capture after „Fertig“');
    assert.equal(MockAudioContext.instances[0].closed, true);
    assert.deepEqual(run.sent, []);
  } finally { run.done(); }
});

test('dictation shows its own line with „Fertig“ and the live level, and ends by itself after a quiet minute', async () => {
  const run = dictationRig();
  try {
    await run.start();
    const body = run.live.children[1];
    assert.equal(body.children[0].textContent, 'Ich schreibe mit …');
    assert.match(body.children[1].textContent, /Fertig.*Esc.*Gesendet wird nichts/);
    assert.equal(run.live.children[2].textContent, 'Fertig');
    const bar = byClass(run.live, 'myai-voice-live-level');
    assert.equal(bar.hidden, false);
    run.clock.now += 100; emit(run.context(), 0.05, 1);
    assert.equal(bar.children[0].style.width, '50%');
    assert.ok(Math.abs(byId(run.panel, 'myai-voice-level').value - 0.05) < 1e-6);
    run.clock.now += 100; emit(run.context(), 0, 1);
    assert.equal(bar.children[0].style.width, '0%');
    assert.equal(byId(run.panel, 'myai-voice-dictate').textContent, 'Ins Eingabefeld diktieren');
  } finally { run.done(); }
  // On a phone there is no Esc key: the line names only „Fertig“.
  const phone = dictationRig();
  window.matchMedia = query => ({matches: query === '(pointer: coarse)'});
  try {
    await phone.start();
    assert.equal(phone.live.children[1].children[1].textContent, 'Tippe auf „Fertig“, wenn du fertig bist. Gesendet wird nichts.');
  } finally { phone.done(); }
});

test('a recording that hears nothing says so once; hearing something takes it back', async () => {
  const run = dictationRig();
  try {
    await run.start();
    const hint = () => run.live.children[1].children[1].textContent;
    for (let n = 0; n < 55; n++) { run.clock.now += 100; emit(run.context(), 0.0005, 1); }
    assert.doesNotMatch(hint(), /Ich höre nichts/);
    for (let n = 0; n < 10; n++) { run.clock.now += 100; emit(run.context(), 0.0005, 1); }
    assert.match(hint(), /Ich höre nichts\. Ist das Mikrofon stumm geschaltet oder das falsche ausgewählt\?/);
    run.clock.now += 100; emit(run.context(), 0.1, 1);
    assert.doesNotMatch(hint(), /Ich höre nichts/);
    for (let n = 0; n < 80; n++) { run.clock.now += 100; emit(run.context(), 0.0005, 1); }
    assert.doesNotMatch(hint(), /Ich höre nichts/, 'once heard, it does not nag again');
  } finally { run.done(); }
});

test('the microphone test shares the microphone choice, cannot run during speaking, and closes when speaking starts', async () => {
  const run = dictationRig({texts: ['x']});
  const streams = [];
  const open = navigator.mediaDevices.getUserMedia;
  navigator.mediaDevices.getUserMedia = async constraints => {
    const stream = await open(constraints); streams.push([constraints, stream.track]); return stream;
  };
  try {
    byId(run.panel, 'myai-voice-input').value = 'usb-mic';
    const start = byClass(run.panel, 'myai-voice-test-start'), status = byClass(run.panel, 'myai-voice-test-status');
    start.dispatch('click');
    await until(() => MockAudioContext.instances.length === 1 && MockAudioContext.instances[0].processor?.onaudioprocess, 'test did not start');
    assert.deepEqual(streams[0][0].audio.deviceId, {exact: 'usb-mic'}, 'tests the microphone that is chosen');
    assert.match(status.textContent, /Sprich jetzt einen Satz/);
    // Speaking starts: the test is closed first, so no two microphones are open.
    run.button.dispatch('click');
    await until(() => MockAudioContext.instances.length === 2, 'speaking did not start');
    assert.equal(streams[0][1].stopped, true);
    assert.equal(MockAudioContext.instances[0].closed, true);
    // While speaking runs, a test says why it will not start.
    start.dispatch('click');
    await new Promise(resolve => setTimeout(resolve, 10));
    assert.equal(MockAudioContext.instances.length, 2);
    assert.match(status.textContent, /Beende zuerst das Sprechen/);
  } finally { navigator.mediaDevices.getUserMedia = open; run.done(); }
});

test('a blocked microphone in the test is explained with the steps to allow it', async () => {
  const run = dictationRig();
  navigator.mediaDevices.getUserMedia = async () => { throw Object.assign(new Error('Permission denied'), {name: 'NotAllowedError'}); };
  try {
    byClass(run.panel, 'myai-voice-test-start').dispatch('click');
    const status = byClass(run.panel, 'myai-voice-test-status'), steps = byClass(run.panel, 'myai-voice-test-steps');
    await until(() => status.textContent === 'Mikrofon ist gesperrt. So erlaubst du es:', 'no plain explanation');
    assert.equal(steps.hidden, false);
    assert.ok(steps.children.length >= 2);
    assert.doesNotMatch(status.textContent, /Permission denied/);
  } finally { run.done(); }
});

// --- Ins Wort fallen: kurz, am Satzende, nur mit dem Namen ----------------------------------------

const settled = () => new Promise(resolve => setTimeout(resolve, 20));

test('speaking over the last word is kept: loudspeaker, headphones and „Stopp“ mode', async () => {
  for (const [route, vad, mode] of [['speaker', true, null], ['headphones', true, null], ['speaker', false, null], ['speaker', true, 'command']]) {
    const label = JSON.stringify([route, vad, mode]);
    const run = await replyWithMonitor(route, 'Nein, Donnerstag.', {vad, mode});
    try {
      await run.talk(run.monitor, 0.15, 1);
      MockAudio.instances[0].end();
      await settled();
      assert.equal(run.monitor.closed, false, label + ': the microphone stays open while the person speaks');
      await run.talk(run.monitor, 0.15, 5); await run.talk(run.monitor, 0.001, 8);
      await until(() => run.sent.length === 2, label + ': the sentence over the last word was lost');
      assert.deepEqual(run.sent, ['Wann ist der Termin?', 'Nein, Donnerstag.']);
    } finally { run.done(); }
  }
});

test('a short answer over the last word of a question is kept', async () => {
  const run = await replyWithMonitor('speaker', 'Ja.', {vad: true, answer: 'Soll ich dir mehr dazu erzählen?'});
  try {
    await run.talk(run.monitor, 0.15, 1);
    MockAudio.instances[0].end();
    await run.talk(run.monitor, 0.15, 1); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.sent.length === 2, 'the short answer was lost');
    assert.equal(run.sent[1], 'Ja.');
  } finally { run.done(); }
});

test('a recognition still running when the answer ends is waited for', async () => {
  const run = await replyWithMonitor('speaker', 'Nein, Donnerstag.', {vad: true});
  let answerRecognition, signal;
  const fetchNow = globalThis.fetch;
  globalThis.fetch = async (url, options) => {
    if (!String(url).includes('/transcribe')) return fetchNow(url, options);
    signal = options.signal;
    return new Promise(resolve => { answerRecognition = () => resolve({ok: true, async json() { return {text: 'Nein, Donnerstag.'}; }}); });
  };
  try {
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => answerRecognition, 'recognition missing');
    MockAudio.instances[0].end();
    await settled();
    assert.equal(signal.aborted, false, 'the end of the answer does not abort it');
    answerRecognition();
    await until(() => run.sent.length === 2, 'the recognized sentence was lost');
    assert.equal(run.sent[1], 'Nein, Donnerstag.');
  } finally { run.done(); }
});

test('MyAI’s own last words, heard back after the end, are still an echo; then it listens again', async () => {
  const run = await replyWithMonitor('speaker', 'Freitag um zehn', {vad: true});
  try {
    await run.talk(run.monitor, 0.15, 1);
    MockAudio.instances[0].end();
    await run.talk(run.monitor, 0.15, 4); await run.talk(run.monitor, 0.001, 8);
    await until(() => MockAudioContext.instances[2]?.processor, 'the conversation did not listen again');
    assert.equal(run.transcriptions(), 2);
    assert.deepEqual(run.sent, ['Wann ist der Termin?']);
  } finally { run.done(); }
});

test('a „Ja“ over the last word never answers the card that MyAI has not read yet', async () => {
  let decided = 0;
  const offer = {voice: true, prompt: 'Soll ich den Termin eintragen?', hint: '', isReady: () => true, decide: async () => { decided++; return {ok: true}; }};
  const run = await replyWithMonitor('speaker', 'Ja, mach das.', {vad: true, offers: async () => [offer],
    reply: async ({onDelta, onTextEnd}) => { onDelta('Der Termin ist frei.'); onTextEnd([{confirmation: {id: '1'}}]); return 'Der Termin ist frei.'; }});
  try {
    await run.talk(run.monitor, 0.15, 1);
    MockAudio.instances[0].end();
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.spoken.includes('Soll ich den Termin eintragen?'), 'the card was not read');
    assert.equal(decided, 0);
    assert.deepEqual(run.sent, ['Wann ist der Termin?'], 'and the early „Ja“ does not go to the model');
  } finally { run.done(); }
});

test('a short „Stopp“, „Nein“ or „Warte“ of a quarter second reaches recognition and interrupts', async () => {
  for (const [route, vad, said, message] of [['speaker', true, 'Stopp', null], ['speaker', false, 'Stopp!', null], ['headphones', true, 'Stopp.', null],
    ['headphones', false, 'Nein.', 'Nein.'], ['speaker', true, 'Nein.', 'Nein.'], ['speaker', true, 'Warte!', 'Warte!']]) {
    const label = JSON.stringify([route, vad, said]);
    const run = await replyWithMonitor(route, said, {vad});
    try {
      await run.talk(run.monitor, 0.15, 2);          // 2 frames of 128 ms
      await run.talk(run.monitor, 0.001, 8);
      await until(() => run.stops() === 1, label + ': did not interrupt');
      if (message) await until(() => run.sent.length === 2, label + ': was not sent');
      else await until(() => MockAudioContext.instances[2]?.processor, label + ': MyAI does not listen');
      assert.deepEqual(run.sent.slice(1), message ? [message] : [], label);
    } finally { run.done(); }
  }
});

test('an invented „Vielen Dank.“ for a short noise does not interrupt', async () => {
  const run = await replyWithMonitor('headphones', 'Vielen Dank.', {vad: true});
  try {
    await run.talk(run.monitor, 0.15, 2); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.transcriptions() === 2, 'not recognized');
    await settled();
    assert.equal(run.stops(), 0);
  } finally { run.done(); }
});

test('an address is nothing, only the name, or the name with a request', () => {
  assert.deepEqual(voiceAddress('Wie wird das Wetter?', 'Thorsten'), {kind: 'none', text: ''});
  assert.deepEqual(voiceAddress('', 'Thorsten'), {kind: 'none', text: ''});
  assert.deepEqual(voiceAddress('Thorsten?', 'Thorsten'), {kind: 'name', text: ''});
  assert.deepEqual(voiceAddress('Hey Torsten!', 'Thorsten'), {kind: 'name', text: ''});
  assert.deepEqual(voiceAddress('Thorsten, lieber um elf', 'Thorsten'), {kind: 'command', text: 'lieber um elf'});
});

test('the name alone stops the voice and listens, in both interrupt modes', async () => {
  for (const mode of ['command', 'every']) {
    const run = await replyWithMonitor('speaker', 'Thorsten?', {vad: true, mode, name: 'Thorsten'});
    try {
      await run.talk(run.monitor, 0.15, 4); await run.talk(run.monitor, 0.001, 8);
      await until(() => run.stops() === 1 && MockAudioContext.instances[2]?.processor, mode + ': the name alone did not stop and listen');
      assert.equal(MockAudio.instances[0].paused, true);
      assert.deepEqual(run.sent, ['Wann ist der Termin?'], 'the name is no message');
    } finally { run.done(); }
  }
});

test('the end of the text speaks a short answer at once, dates and abbreviations stay whole', async () => {
  for (const [text, said] of [['Ja.', ['Ja.']], ['Am 17.', ['Am 17.']], ['Bei Dr. Weber am 3. Mai. Ja.', ['Bei Doktor Weber am dritten Mai.', 'Ja.']]]) {
    let loaded;
    const voice = voiceHarness({reply: async ({onDelta, onTextEnd}) => {
      for (const character of text) onDelta(character);
      const before = voice.syntheses.length;
      onTextEnd([]);
      await new Promise(resolve => { loaded = resolve; });    // the saved conversation is still being loaded
      assert.ok(before < said.length, 'the last piece waited for the end of the text');
      return text;
    }});
    try {
      await voice.speak();
      await until(() => MockAudio.instances.length === said.length, text + ': waited for the saved conversation');
      loaded();
      await until(() => voice.status.textContent === '', 'the turn did not end');
      assert.deepEqual(voice.syntheses, said, 'said once, in whole pieces');
    } finally { voice.done(); }
  }
});

test('opening the voice mode or its settings loads the speech model', async () => {
  const vad = await import('../myai/web/js/myaiVoiceVad.js');
  let loads = 0;
  const original = Object.getOwnPropertyDescriptor(Date, 'now');
  // vadReady asks the clock exactly when it may start a load.
  Date.now = () => { loads++; return original.value(); };
  try {
    vad.resetVad();
    const {button} = mockBrowser();
    const settings = new MockElement('details');
    const query = document.querySelector;
    document.querySelector = selector => selector === '#myai-voice-settings' ? settings : query(selector);
    globalThis.fetch = async () => ({ok: true, async json() { return {}; }});
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {}, sendMessage: async () => ''});
    loads = 0;
    settings.open = true; settings.dispatch('toggle');
    assert.equal(loads, 1, 'settings');
    await settled(); vad.resetVad(); loads = 0;
    navigator.mediaDevices.getUserMedia = () => new Promise(() => {});
    button.dispatch('click');
    assert.equal(loads, 1, 'before the microphone is even allowed');
    window.dispatch('myai:voice-stop');
  } finally { Object.defineProperty(Date, 'now', original); await settled(); vad.resetVad(); }
});

test('an uncertain last action is said and keeps the correction; a finished or stopped answer goes on', async () => {
  for (const [outcome, tool, uncertain] of [['unknown', 'manage_calendar', true], ['unknown', 'web_search', false],
    ['finished', 'manage_calendar', false], ['stopped', 'manage_calendar', false]]) {
    const run = await replyWithMonitor('headphones', 'Nein, am Donnerstag.', {vad: true, stopReply: () => outcome,
      reply: async ({onTool, onDelta}) => { onTool(tool); onDelta('Ich trage den Termin ein. '); return new Promise(() => {}); }});
    try {
      await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
      if (uncertain) {
        await until(() => run.spoken.at(-1)?.startsWith('Ich weiß nicht sicher, ob die letzte Aktion'), 'the uncertainty was not said');
        assert.deepEqual(run.drafts, ['Nein, am Donnerstag.'], 'the correction is kept');
        MockAudio.instances.at(-1).end();
        await until(() => run.control('status').textContent.endsWith('Korrektur steht im Eingabefeld.'), 'the note is not shown');
        assert.equal(run.sent.length, 1, 'and is not sent blindly');
      } else {
        await until(() => run.sent.length === 2, outcome + ' ' + tool + ': the correction was not sent');
        assert.deepEqual(run.drafts, []);
      }
    } finally { run.done(); }
  }
});

test('hearing itself counts for one output device only; the voice line says what interrupts now', async () => {
  const run = await replyWithMonitor('speaker', ['der Termin ist am Freitag', 'Termin ist am Freitag', 'Nein, ich meinte morgen.'], {vad: true});
  try {
    const hint = () => byClass(run.live, 'myai-voice-live-hint').textContent;
    assert.equal(hint(), '', 'as chosen: nothing to say');
    for (const round of [1, 2]) {
      await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
      await until(() => run.transcriptions() === round + 1 && MockAudio.instances[0].volume === 1, 'echo not ignored');
      await settled();
    }
    assert.equal(hint(), 'Unterbrechen geht gerade nur mit „Stopp“ oder „MyAI“.');
    // Another loudspeaker: what was learned about the first one no longer counts.
    navigator.mediaDevices.enumerateDevices = async () => [{kind: 'audiooutput', deviceId: 'default', groupId: 'b', label: 'Lautsprecher (USB)'}];
    window.dispatch('myai:android-foreground');
    await until(() => hint() === '', 'the new device kept the old limit');
    await run.talk(run.monitor, 0.15, 6); await run.talk(run.monitor, 0.001, 8);
    await until(() => run.stops() === 1 && run.sent.length === 2, 'on the new device any sentence interrupts again');
  } finally { run.done(); }
});

test('without the speech model the voice line says that only „Stopp“ or the name interrupt', async () => {
  const run = await replyWithMonitor('speaker', '', {name: 'Thorsten'});
  try {
    assert.equal(byClass(run.live, 'myai-voice-live-hint').textContent, 'Unterbrechen geht gerade nur mit „Stopp“ oder „Thorsten“.');
  } finally { run.done(); }
});

test('the output device is compared by route, group and name', () => {
  const out = (label, groupId, deviceId = 'default') => ({kind: 'audiooutput', deviceId, groupId, label});
  assert.equal(outputDevice([out('Lautsprecher', 'a')]), outputDevice([out('Lautsprecher', 'a'), out('Kopfhörer', 'b', 'x')]));
  assert.notEqual(outputDevice([out('Lautsprecher', 'a')]), outputDevice([out('Lautsprecher', 'b')]));
  assert.notEqual(outputDevice([], 'speaker'), outputDevice([], 'headphones'));
});

test('a fast tool answers without the wait sentence, also when that one is already being prepared', async () => {
  const fast = voiceHarness({toolPhraseDelayMs: 60, reply: async ({onDelta, onTool}) => {
    onTool('manage_calendar');
    onDelta('Morgen ist frei. ');
    await new Promise(resolve => setTimeout(resolve, 90));
    return 'Morgen ist frei.';
  }});
  try {
    await fast.speak();
    await until(() => fast.status.textContent === '' && fast.syntheses.length, 'answer missing');
    assert.deepEqual(fast.syntheses, ['Morgen ist frei.']);
  } finally { fast.done(); }

  let finishFiller;
  const late = voiceHarness({reply: async ({onDelta, onTool}) => {
    onTool('manage_calendar');
    await until(() => finishFiller, 'the wait sentence was not prepared');
    onDelta('Morgen ist frei. ');
    finishFiller();
    return 'Morgen ist frei.';
  }});
  const fetchNow = globalThis.fetch, blobs = [];
  globalThis.fetch = async (url, options) => {
    if (!String(url).includes('/synthesize')) return fetchNow(url, options);
    const {text} = JSON.parse(options.body);
    if (text.startsWith('Moment')) await new Promise(resolve => { finishFiller = resolve; });
    return {ok: true, async blob() { return {text}; }};
  };
  URL.createObjectURL = blob => { blobs.push(blob.text); return 'blob:mock'; };
  try {
    await late.speak();
    await until(() => late.status.textContent === '' && blobs.length, 'answer missing');
    assert.deepEqual(blobs, ['Morgen ist frei.'], 'the prepared wait sentence is never played');
  } finally { late.done(); }
});

test('a waiting piece keeps the voice it was given', async () => {
  const choices = await import('../myai/web/js/myaiVoiceChoice.js?v=20261222v13');
  globalThis.Option = class { constructor(text, value) { Object.assign(this, {text, value}); } };
  await choices.refreshVoices(async () => ({ok: true, json: async () => ({voices: ['thorsten', 'kerstin', 'amy'].map(id => ({id, installed: true})),
    choice: {de: 'thorsten', en: 'amy', personas: {anna: 'kerstin'}}})}));
  const {button} = mockBrowser();
  window.sessionStorage = {getItem: () => 'auto', setItem() {}};
  let persona = 'anna';
  const bodies = [];
  MockAudio.hold = true;
  globalThis.fetch = async (url, options = {}) => {
    if (String(url).includes('/transcribe')) return {ok: true, async json() { return {text: 'Was steht heute an?'}; }};
    if (String(url).includes('/synthesize')) bodies.push(JSON.parse(options.body));
    return {ok: String(url).includes('/synthesize'), async blob() { return {}; }};
  };
  try {
    initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, stopReply: async () => {}, getPersonaId: () => persona,
      sendMessage: async (_text, {onDelta}) => {
        onDelta('Erstens ist heute frei. Zweitens ist morgen frei. Drittens ist es warm. Please open your calendar and look at the next appointment. ');
        persona = '';
        return new Promise(() => {});
      }});
    button.dispatch('click');
    await until(() => MockAudioContext.instances[0]?.processor?.onaudioprocess, 'recording did not start');
    emit(MockAudioContext.instances[0], 0.15); button.dispatch('click');
    for (let i = 0; i < 4; i++) { await until(() => MockAudio.instances[i]?.started, 'piece ' + i + ' missing'); await settled(); MockAudio.instances[i].end(); }
    assert.deepEqual(bodies.map(body => body.voice), ['kerstin', 'kerstin', 'kerstin', 'amy']);
  } finally {
    window.dispatch('myai:voice-stop'); delete window.sessionStorage; delete globalThis.Option;
    await choices.refreshVoices(async () => ({ok: true, json: async () => ({voices: [], choice: null})}));
  }
});
