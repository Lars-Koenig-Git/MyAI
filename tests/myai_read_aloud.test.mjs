import test from 'node:test';
import assert from 'node:assert/strict';

// A small page: the answer element with its footer, a fake local voice and a fake audio player.
const listeners = {};
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.listeners = {}; this.classes = new Set(); this.textContent = ''; }
  get classList() {
    const classes = this.classes;
    return {add: name => classes.add(name), remove: name => classes.delete(name), contains: name => classes.has(name)};
  }
  prepend(item) { item.parent = this; this.children.unshift(item); }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  click() { this.listeners.click?.({stopPropagation() {}}); }
  querySelector(selector) { return selector === '.msg-footer .msg-actions' ? this.actions : null; }
}
globalThis.document = {
  createElement: tag => new Element(tag),
  querySelector: () => null,
  addEventListener: (name, callback) => { listeners[name] = callback; },
};
globalThis.window = {addEventListener: (name, callback) => { listeners[name] = callback; }, dispatchEvent() {},
  localStorage: {getItem: () => '1.2', setItem() {}}};
globalThis.CustomEvent = class { constructor(type, init) { this.type = type; this.detail = init?.detail; } };
globalThis.URL.createObjectURL = () => 'blob:voice';
globalThis.URL.revokeObjectURL = () => {};

const spoken = [], warmed = [];
let voiceReady = true;
const played = [];
globalThis.fetch = async (url, options = {}) => {
  if (url === '/api/myai/voice/status') return {ok: true, json: async () => ({stt: true, tts: voiceReady})};
  if (url.startsWith('/api/myai/voice/warmup')) { warmed.push(url); return {ok: true}; }
  if (url === '/api/myai/voice/synthesize') {
    if (!voiceReady) return {ok: false};
    spoken.push(JSON.parse(options.body));
    return {ok: true, blob: async () => ({size: 1})};
  }
  throw new Error('unexpected ' + url);
};
globalThis.Audio = class {
  constructor() { this.handlers = {}; played.push(this); }
  addEventListener(name, callback) { (this.handlers[name] ||= []).push(callback); }
  fire(name) { for (const callback of this.handlers[name] || []) callback(); }
  play() { setTimeout(() => this.fire('ended'), 0); return Promise.resolve(); }
  pause() { this.fire('pause'); }
};

const {isReading, readAloudSentences, stopReadAloud, toggleReadAloud} =
  await import('../myai/web/js/myaiReadAloud.js');

function answer() {
  const element = new Element('div');
  element.actions = new Element('span');
  return element;
}

test('the answer is read sentence by sentence the way people say it', async () => {
  spoken.length = 0; played.length = 0;
  const element = answer();
  const reading = toggleReadAloud(element, 'Dein Termin ist am 2026-11-17 bei Dr. Weber. Er kostet 12,50 €.');
  assert.equal(isReading(element), true);
  assert.equal(element.actions.children[0].textContent, '■ Stimme wird vorbereitet …', 'a visible stop, and why there is nothing to hear yet');
  const stop = element.actions.children[0];
  await reading;
  assert.equal(stop.textContent, '■ Vorlesen beenden', 'once it reads');
  assert.deepEqual(spoken.map(item => item.text), ['Dein Termin ist am siebzehnten November 2026 bei Doktor Weber.', 'Er kostet 12 Euro 50.']);
  assert(spoken.every(item => item.voice === 'thorsten'), 'the chosen local voice (Thorsten by default)');
  assert.equal(played[0].playbackRate, 1.2, 'the reading speed of the voice settings');
  assert.equal(isReading(element), false);
  assert.equal(element.actions.children.length, 0, 'the stop goes away afterwards');
});

test('the same entry or the stop button ends the reading at once', async () => {
  spoken.length = 0;
  globalThis.Audio.prototype.play = function () { return Promise.resolve(); };  // a long sentence
  const element = answer();
  const reading = toggleReadAloud(element, 'Erster Satz. Zweiter Satz. Dritter Satz.');
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.equal(isReading(element), true);
  element.actions.children[0].click();
  await reading;
  assert.equal(isReading(element), false);
  assert(spoken.length <= 2, 'nothing more is prepared after the stop');
  // Starting another answer stops the first one.
  const first = answer(), second = answer();
  const one = toggleReadAloud(first, 'Eins. Zwei.');
  await new Promise(resolve => setTimeout(resolve, 5));
  const two = toggleReadAloud(second, 'Drei. Vier.');
  await one;
  assert.equal(isReading(first), false);
  assert.equal(isReading(second), true);
  stopReadAloud();
  await two;
});

test('without a local voice the entry stays and a click says why', async () => {
  voiceReady = false;
  const messages = [];
  await toggleReadAloud(answer(), 'Hallo.', {notify: message => messages.push(message)});
  assert.deepEqual(messages, ['Die Stimme zum Vorlesen ist auf diesem Gerät nicht eingerichtet.']);
  await new Promise(resolve => setTimeout(resolve, 5));
  const empty = [];
  await toggleReadAloud(answer(), '```\ncode\n```', {notify: message => empty.push(message)});
  assert.deepEqual(empty, ['In dieser Antwort gibt es nichts zum Vorlesen.']);
  assert.deepEqual(readAloudSentences('Nur Text. [Link](https://example.org/x)'), ['Nur Text.', 'Link']);
});

test('a long first sentence starts with its first clause', () => {
  const parts = readAloudSentences('Wenn du morgen früh losfährst und vorher noch einkaufen willst, solltest du ungefähr eine Stunde mehr Zeit einplanen als sonst. Gute Fahrt.');
  assert.equal(parts.length, 3);
  assert.match(parts[0], /einkaufen willst$/);
  assert.match(parts[1], /^solltest du .* sonst\.$/);
  assert.equal(readAloudSentences('Ja, gern. Bis morgen.').length, 2);
});

test('reaching for „Vorlesen“ loads the voice, once', async () => {
  warmed.length = 0; voiceReady = true;
  const real = Date.now;
  Date.now = () => real() + 60 * 60 * 1000;
  const speak = {target: {closest: selector => selector === '.myai-read-aloud-btn'}};
  listeners.pointerover({target: {closest: () => null}});
  assert.equal(warmed.length, 0);
  listeners.pointerover(speak); listeners.pointerdown(speak);
  Date.now = real;
  await new Promise(resolve => setTimeout(resolve, 5));
  assert.deepEqual(warmed, ['/api/myai/voice/warmup?target=tts&voice=thorsten']);
});
