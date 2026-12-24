// Sprachmodus E1: a clear spoken „Ja“ answers the card MyAI just read aloud.
import test from 'node:test';
import assert from 'node:assert/strict';
import { SPOKEN_GUARD_MS, SPOKEN_WINDOW_MS, spokenAnswer, spokenDecision } from '../myai/web/js/myaiVoiceFlow.js';

test('only fixed short answers count as yes or no, the rest is asked again or a new request', () => {
  for (const said of ['Ja.', 'Ja!', 'ja', 'Ja, mach das.', 'Ja bitte.', 'Ja, gerne.', 'Jawohl.', 'Mach das.', 'Yes, please.'])
    assert.equal(spokenDecision(said), 'yes', said);
  for (const said of ['Nein.', 'Nein, danke.', 'Nee.', 'Abbrechen.', 'Lieber nicht.', 'No.', 'Cancel.'])
    assert.equal(spokenDecision(said), 'no', said);
  for (const said of ['Ja, aber um elf.', 'Ja nein.', 'Ja, ja.', 'Okay.', 'Hm.', 'Vielleicht.', 'Ja, und lösch den anderen.'])
    assert.equal(spokenDecision(said), 'unclear', said);
  for (const said of ['Was steht morgen in meinem Kalender?', 'Erinnere mich an den Müll.', '', '   '])
    assert.equal(spokenDecision(said), null, said);
});

test('„Nur dieses Mal“ is a yes; only an explicit „künftig“ or „immer“ is the lasting one', () => {
  for (const said of ['Nur dieses Mal.', 'Ja, nur dieses Mal.', 'Nur diesmal', 'Einmal bitte'.replace(' bitte', '')])
    assert.equal(spokenDecision(said), 'yes', said);
  for (const said of ['Ja, künftig ohne Fragen.', 'Ja, künftig.', 'Ja, immer.', 'Immer.', 'Ja, dauerhaft.', 'Ja bitte künftig'])
    assert.equal(spokenDecision(said), 'always', said);
  for (const said of ['Ja.', 'Ja, mach das.', 'Ja, aber nicht immer.', 'Nein, nie wieder.', 'Ab jetzt.', 'Nicht immer.'])
    assert.notEqual(spokenDecision(said), 'always', said);
});

test('an open card has no window; only a whole clear answer counts, anything else is a new request', () => {
  const heard = {byModel: true, speechMs: 600, open: true};
  assert.deepEqual(spokenAnswer({text: 'Ja.', startedAt: 99999999, promptEndedAt: null, ...heard}), {decision: 'yes', reason: 'heard'});
  assert.deepEqual(spokenAnswer({text: 'Ja, künftig.', ...heard}), {decision: 'always', reason: 'heard'});
  assert.deepEqual(spokenAnswer({text: 'Nein.', ...heard}), {decision: 'no', reason: 'heard'});
  for (const text of ['Okay.', 'Hm.', 'Ja, aber um elf.', 'Was steht morgen an?', 'Danke'])
    assert.deepEqual(spokenAnswer({text, ...heard}), {decision: null, reason: 'other'}, text);
  assert.deepEqual(spokenAnswer({text: 'Ja.', ...heard, byModel: false}), {decision: 'unclear', reason: 'no-vad'});
  assert.deepEqual(spokenAnswer({text: 'Ja.', ...heard, speechMs: 100}), {decision: 'unclear', reason: 'short'});
});

test('fail closed: no answer before the voice ended, after the window or repeating the read card', () => {
  const prompt = 'Soll ich das machen: Erinnerung „ja mach das bitte“ speichern? Sag Ja oder Nein.';
  const end = 10000;
  const at = (offset, text = 'Ja.', heard = {byModel: true, speechMs: 600}) =>
    spokenAnswer({text, startedAt: end + offset, promptEndedAt: end, prompt, ...heard});
  // Only Silero-confirmed speech of at least 0.4 s can decide (review 3.12.).
  assert.deepEqual(at(1000, 'Ja.', {byModel: false, speechMs: 900}), {decision: 'unclear', reason: 'no-vad'});
  assert.deepEqual(at(1000, 'Ja.', {byModel: true, speechMs: 399}), {decision: 'unclear', reason: 'short'});
  assert.deepEqual(at(SPOKEN_GUARD_MS + 50), {decision: 'yes', reason: 'heard'});
  assert.deepEqual(at(SPOKEN_GUARD_MS + 50, 'Nein.'), {decision: 'no', reason: 'heard'});
  // Speech that starts while MyAI's own voice may still sound is its echo: ask again, never decide.
  assert.deepEqual(at(SPOKEN_GUARD_MS - 1), {decision: 'unclear', reason: 'echo'});
  assert.deepEqual(at(-500), {decision: 'unclear', reason: 'echo'});
  assert.deepEqual(at(SPOKEN_GUARD_MS - 1, 'Was steht morgen an und wann?'), {decision: null, reason: 'echo'});
  // Words that repeat the read card are its content, not the person's answer.
  assert.deepEqual(at(1000, 'Ja, mach das bitte.'), {decision: 'unclear', reason: 'echo'});
  // Only right after the reading.
  assert.deepEqual(at(SPOKEN_WINDOW_MS + 1), {decision: null, reason: 'late'});
  assert.deepEqual(spokenAnswer({text: 'Ja.', startedAt: 5, promptEndedAt: undefined}), {decision: null, reason: 'not-armed'});
});

// --- The card offers --------------------------------------------------------------------

class Element {
  constructor(tag) {
    this.tag = tag; this.children = []; this.listeners = {}; this.textContent = ''; this.dataset = {};
    this.parent = null; this.disabled = false; this.className = '';
  }
  append(...items) { for (const item of items) { item.parent = this; this.children.push(item); } }
  remove() { if (this.parent) this.parent.children = this.parent.children.filter(item => item !== this); this.parent = null; }
  replaceChildren(...items) { this.children = []; this.append(...items); }
  get isConnected() { let node = this; while (node.parent) node = node.parent; return node.root === true; }
  addEventListener(name, callback) { this.listeners[name] = callback; }
  dispatchEvent() { return true; }
  setAttribute(name, value) { this[name] = value; }
  querySelectorAll() { return all(this).filter(node => String(node.className).split(' ').includes('myai-chat-card')); }
  click() { return this.listeners.click?.(); }
}
function all(node, out = []) { out.push(node); for (const child of node.children) all(child, out); return out; }
const tick = (ms = 0) => new Promise(resolve => setTimeout(resolve, ms));

async function cards(confirmations, entries, posted = {}) {
  globalThis.document = {createElement: tag => new Element(tag)};
  globalThis.CustomEvent = class { constructor(name, init) { this.name = name; this.detail = init?.detail; } };
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push({url, options});
    if (options.method === 'POST') return {ok: true, status: 200, json: async () => posted};
    const own = entries.find(entry => url === `/api/myai/assistant/protocol/${entry.id}`);
    if (own) return {ok: true, status: 200, json: async () => ({entry: own})};
    return {ok: false, status: 404, json: async () => ({})};
  };
  const module = await import('../myai/web/js/myaiChatConfirmations.js');
  const wrap = new Element('div'); wrap.root = true;
  module.mountConfirmations(wrap, confirmations.map(confirmation => ({confirmation})), {isActive: () => true, fetchImpl});
  return {wrap, calls, module};
}

const ask = 'a'.repeat(32), change = 'c'.repeat(32), gone = 'd'.repeat(32);

test('a loaded first-time card is read with its whole wording and a spoken yes is „Nur dieses Mal“', async () => {
  const {wrap, calls, module} = await cards(
    [{id: ask, kind: 'ask', summary: 'Darf ich Termine in deinem Kalender künftig direkt eintragen, ändern und löschen?',
      action: 'Termin „Zahnarzt“ eintragen: 04.12.2026, 10:00 Uhr'}],
    [{id: ask, can_answer: true, voice: true, question: 'Darf ich Termine …?', summary: 'Termin „Zahnarzt“ eintragen: 04.12.2026, 10:00 Uhr'}],
    {status: 'nur dieses Mal erlaubt', message: 'Nur dieses Mal erlaubt.', results: [], cards: []});
  const [offer] = await module.spokenOffers(wrap, [{confirmation: {id: ask}}], 1000);
  assert.equal(offer.voice, true);
  assert.equal(offer.prompt, 'Soll ich das machen: Termin „Zahnarzt“ eintragen: 04.12.2026, 10:00 Uhr?');
  assert.equal(offer.isReady(), true);
  assert.deepEqual(await offer.decide(true), {ok: true, text: 'Erledigt.'});
  const answered = calls.find(call => call.url.endsWith('/answer'));
  assert.deepEqual(JSON.parse(answered.options.body), {choice: 'once', via: 'voice'}, 'the same route as the button');
  assert.ok(all(wrap).some(node => node.textContent === 'Nur dieses Mal erlaubt. (per Sprache bestätigt)'));
  assert.equal(offer.isReady(), false, 'once decided the voice cannot answer again');
});

test('a change card reads old and new text; deleting and unloaded cards are only for the button', async () => {
  const {wrap, calls, module} = await cards([
    {id: change, summary: 'Diese Erinnerung ändern?', label: 'Ändern'},
    {id: gone, summary: 'Diese Erinnerung löschen?', label: 'Löschen'},
    {id: 'e'.repeat(32), summary: 'Diese Erinnerung ändern?', label: 'Ändern'},
  ], [
    {id: change, can_confirm: true, voice: true, details: {old: 'Ich mag Tee.', new: 'Ich mag grünen Tee.'}},
    {id: gone, can_confirm: true, voice: false, details: {old: 'Ich wohne im Testweg.'}},
  ], {status: 'ausgeführt'});
  const offers = await module.spokenOffers(wrap, [change, gone, 'e'.repeat(32)].map(id => ({confirmation: {id}})), 900);
  assert.equal(offers.length, 3);
  assert.deepEqual(offers.map(offer => [offer.voice, offer.prompt, offer.hint]), [
    [true, 'Diese Erinnerung ändern? Bisher: Ich mag Tee. Neu: Ich mag grünen Tee.', ''],
    [false, 'Diese Erinnerung löschen? Ich wohne im Testweg.', 'Zum Löschen tippe bitte auf „Löschen“.'],
    [false, '', 'Im Chat wartet eine Karte auf deine Entscheidung. Bitte tippe dort auf den Knopf.'],
  ]);
  assert.equal(offers[1].decide, undefined, 'a delete card offers the voice nothing to decide');
  await offers[0].decide(true);
  const confirm = calls.find(call => call.url.endsWith('/confirm'));
  assert.deepEqual(JSON.parse(confirm.options.body), {via: 'voice'});
  await tick();
});

test('too long a wording is not read; the person reads it and taps', async () => {
  const {module} = await cards([], []);
  const long = module.spokenOffer({voice: true, can_confirm: true, summary: 'Erinnerung ändern',
    details: {old: 'x'.repeat(300), new: 'y'.repeat(300)}}, {question: 'Diese Erinnerung ändern?'});
  assert.equal(long.voice, false);
  assert.equal(long.hint, 'Der Text ist zu lang zum Vorlesen. Bitte lies ihn im Chat und tippe dort auf den Knopf.');
  assert.ok(!long.prompt.includes('xxx'));
});

test('open cards of the whole chat: only those the voice may answer, and only while they wait', async () => {
  const todo = '2'.repeat(32), del = '3'.repeat(32);
  const entries = [
    {id: ask, can_answer: true, voice: true, question: 'Darf ich …?', summary: 'Termin „Zahnarzt“ eintragen'},
    {id: del, can_confirm: true, voice: false, details: {old: 'Ich wohne im Testweg.'}},
    {id: todo, can_answer: false, status: 'nur dieses Mal erlaubt'},
  ];
  const {wrap, calls, module} = await cards([
    {id: ask, kind: 'ask', summary: 'Darf ich Termine künftig direkt eintragen und ändern?', action: 'Termin „Zahnarzt“ eintragen'},
    {id: del, summary: 'Diese Erinnerung löschen?', label: 'Löschen'},
    {id: todo, kind: 'ask', summary: 'Darf ich To-dos …?'},
  ], entries, {status: 'erlaubt', message: 'Erlaubt.', results: [], cards: []});
  const open = await module.openOffers(wrap, 500);
  assert.deepEqual(open.map(offer => offer.id), [ask], 'a delete card and an already answered card are not offered');
  assert.equal(open[0].asksRight, true, 'a first-time question knows the lasting wish');
  // Even „Ja, künftig“ is only „Nur dieses Mal“ by voice; the card shows the words heard and where to set the right.
  assert.deepEqual(await open[0].decide(true, {lasting: true, heard: 'Ja, künftig ohne Fragen.'}), {ok: true, text: 'Erledigt.'});
  assert.deepEqual(JSON.parse(calls.find(call => call.url.endsWith('/answer')).options.body), {choice: 'once', via: 'voice'});
  assert.ok(all(wrap).some(node => node.textContent === 'Erlaubt. (per Sprache bestätigt: „Ja, künftig ohne Fragen.“) Dauerhaft erlauben geht nur von Hand: Einstellungen → Protokoll und Rechte.'));
  assert.deepEqual(await module.openOffers(wrap, 500), [], 'once answered it no longer waits');
});

// --- The voice flow -----------------------------------------------------------------------

class MockElement {
  constructor(tag = 'div') { this.tagName = tag; this.children = []; this.listeners = {}; this.options = this.children; this.value = ''; this.hidden = false; this.checked = false; this.classList = {toggle() {}, add() {}, remove() {}}; this.style = {}; }
  append(...items) { this.children.push(...items); }
  prepend(...items) { this.children.unshift(...items); }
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
  constructor() { this.listeners = {}; this.ended = false; }
  addEventListener(name, callback) { (this.listeners[name] ||= []).push(callback); }
  async play() { queueMicrotask(() => { this.ended = true; for (const fn of this.listeners.ended || []) fn(); }); }
  pause() {}
}

let now = 1000;
function voiceBrowser() {
  const button = new MockElement('button');
  const parent = new MockElement();
  button.parent = parent; button.parentElement = parent;
  globalThis.document = {hidden: false, querySelector: selector => selector === '#voice-mode-btn' ? button : null,
    createElement: tag => new MockElement(tag), createTextNode: text => ({textContent: text}), addEventListener() {}};
  const windowListeners = {};
  globalThis.window = {AudioContext: MockAudioContext,
    addEventListener(name, callback) { (windowListeners[name] ||= []).push(callback); },
    dispatch(name, detail) { for (const fn of windowListeners[name] || []) fn({detail}); }, dispatchEvent(event) { if (event.type === 'myai:voice-status') (globalThis.statusLog ||= []).push(event.detail.text); }};
  globalThis.CustomEvent = class { constructor(type, options = {}) { this.type = type; this.detail = options.detail; } };
  Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {mediaDevices: {
    async getUserMedia() { const track = {stop() {}}; return {getTracks: () => [track]}; },
    async enumerateDevices() { return []; }}}});
  globalThis.Audio = MockAudio;
  globalThis.URL = {createObjectURL: () => 'blob:mock', revokeObjectURL() {}};
  globalThis.performance = {now: () => now};
  MockAudioContext.instances = [];
  globalThis.statusLog = [];
  return button;
}

// Frames reach the (fake) Silero model asynchronously, like in the browser.
async function speak(context, {frames = 5, quietAfter = 750} = {}) {
  for (let i = 0; i < frames; i++) {
    now += 128; context.processor.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array(2048).fill(0.15)}});
    await tick(0);
  }
  // The model's answer lags one frame: keep the quiet going a little longer than the pause.
  for (let quiet = 0; quiet < quietAfter + 250; quiet += 250) {
    now += 250; context.processor.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array(2048).fill(0.001)}});
    await tick(0);
  }
}

// A stand-in for the Silero model: loud frames are speech (the real model is checked in myai_voice_vad).
const fakeOrt = {
  env: {wasm: {}},
  Tensor: class { constructor(type, data, dims) { Object.assign(this, {type, data, dims}); } },
  InferenceSession: {async create() { return {async run(feeds) {
    const x = feeds.input.data; let energy = 0;
    for (let i = 64; i < x.length; i++) energy += x[i] * x[i];
    return {output: {data: [Math.sqrt(energy / (x.length - 64)) > 0.02 ? 0.95 : 0.02]}, stateN: {data: feeds.state.data}};
  }}; }},
};

async function until(predicate, message) {
  for (let i = 0; i < 200; i++) { if (predicate()) return; await tick(5); }
  assert.fail(message);
}

// One spoken question whose answer carries `offers`; later phrases are recognized as `heard`.
async function conversation(offers, heard, {vad = true, typed = false} = {}) {
  const button = voiceBrowser();
  const vadModule = await import('../myai/web/js/myaiVoiceVad.js');
  vadModule.resetVad();
  if (vad) await vadModule.loadVad({importer: async () => fakeOrt});
  else await vadModule.loadVad({importer: async () => { throw new Error('404'); }});
  const sent = [], spoken = [], decided = [];
  const transcripts = ['Trag Zahnarzt Freitag um zehn ein.', ...heard];
  globalThis.fetch = async (url, options = {}) => {
    if (url.includes('/transcribe')) { const text = transcripts.shift() ?? ''; return {ok: true, async json() { return {text}; }}; }
    if (url.includes('/synthesize')) spoken.push(JSON.parse(options.body).text);
    return {ok: true, async blob() { return {}; }};
  };
  for (const offer of offers) {
    if (offer.voice) offer.decide = async (yes, how = {}) => {
      decided.push(how.lasting ? 'lasting-wish' : yes); (offer.heard ||= []).push(how.heard); offer.done = true;
      return {ok: true, text: yes ? 'Erledigt.' : 'In Ordnung, nichts geändert.'};
    };
    offer.isReady ||= () => !offer.done;
  }
  const { initMyaiVoice } = await import('../myai/web/js/myaiVoice.js');
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, commandDialogue: true, sendByCommand: false,
    sendMessage: async (text, {onToolEvents}) => {
      sent.push(text);
      onToolEvents?.(sent.length === 1 ? offers.map((_, index) => ({confirmation: {id: String(index)}})) : []);
      return sent.length === 1 ? 'Gern.' : 'Weiter.';
    },
    // `typed`: the card came from a typed question; the voice did not read it, it only waits in the chat.
    spokenOffers: async events => events.length && !typed ? offers : [],
    openOffers: async () => offers.filter(offer => offer.voice && offer.isReady())});
  globalThis.listened = 0;
  button.dispatch('click');
  await listensAgain('the conversation did not start');
  await speak(latest());
  return {sent, spoken, decided};
}

// MyAI listens again (after its reading) and the newest microphone hears the next phrase.
async function listensAgain(label, count = 1) {
  const listening = () => globalThis.statusLog.filter(text => text.startsWith('Gesprächsmodus aktiv.')).length;
  const before = globalThis.listened || 0;
  await until(() => listening() >= before + count, label);
  globalThis.listened = listening();
}
const latest = () => MockAudioContext.instances.at(-1);

const zahnarzt = () => ({voice: true, prompt: 'Soll ich das machen: Termin „Zahnarzt“ eintragen: 04.12.2026, 10:00 Uhr?', hint: ''});

test('Ja right after the read card answers it once through the card, nothing goes to the chat', async () => {
  const {sent, spoken, decided} = await conversation([zahnarzt()], ['Ja, mach das.']);
  try {
    await listensAgain('MyAI did not listen after reading the card');
    assert.deepEqual(spoken, ['Gern.', 'Soll ich das machen: Termin „Zahnarzt“ eintragen: vierter Dezember 2026, 10 Uhr?', 'Sag Ja oder Nein.'],
      'the card is read with its whole wording, the way people say it');
    now += 400;
    await speak(latest());
    await until(() => decided.length === 1 && spoken.includes('Erledigt.'), 'the spoken yes did not answer the card');
    assert.deepEqual(decided, [true]);
    assert.deepEqual(sent, ['Trag Zahnarzt Freitag um zehn ein.'], 'the yes is not sent to the model');
    await listensAgain('the conversation did not go on');
  } finally { window.dispatch('myai:voice-stop'); }
});

test('a late answer to a card that was read goes on answering it while it is still open', async () => {
  const {sent, decided} = await conversation([zahnarzt()], ['Ja.']);
  try {
    await listensAgain('MyAI did not listen after reading the card');
    now += SPOKEN_WINDOW_MS + 1000;
    await speak(latest());
    await until(() => decided.length === 1, 'the late Ja did not answer the open card');
    assert.deepEqual(decided, [true]);
    assert.deepEqual(sent, ['Trag Zahnarzt Freitag um zehn ein.'], 'and it is not sent to the model');
  } finally { window.dispatch('myai:voice-stop'); }
});

test('a card that is already decided leaves a late Ja to the chat', async () => {
  const done = {...zahnarzt(), isReady: () => false};
  const {sent, decided} = await conversation([done], ['Ja.'], {typed: true});
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => sent.length === 2, 'the Ja was not sent as a message');
    assert.deepEqual(decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});

// Runde 2 (S03): the card was typed for, so the voice never read it; a spoken answer must still reach it.
test('a spoken Ja answers an open card the voice did not read: once, never lasting, shown to the person', async () => {
  const card = zahnarzt(); card.asksRight = true;
  const {sent, spoken, decided} = await conversation([card], ['Ja.'], {typed: true});
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => decided.length === 1 && spoken.includes('Nur dieses Mal.'), 'the spoken Ja did not answer the card');
    assert.deepEqual(decided, [true], 'a plain Ja is „Nur dieses Mal“: no lasting right');
    assert.deepEqual(card.heard, ['Ja.'], 'the card gets the words the voice heard');
    assert.deepEqual(sent, ['Trag Zahnarzt Freitag um zehn ein.'], 'the Ja is not a new chat message');
    assert.ok(globalThis.statusLog.some(text => text.includes('„Ja.“ verstanden: Nur dieses Mal')), 'the status says what the voice did');
  } finally { window.dispatch('myai:voice-stop'); }
});

test('„Ja, künftig ohne Fragen“ by voice is only „Nur dieses Mal“ and says so; „Nein“ and „Nur dieses Mal“ work too', async () => {
  for (const [said, expected] of [['Ja, künftig ohne Fragen.', ['lasting-wish']], ['Nur dieses Mal.', [true]], ['Nein.', [false]],
    ['Ja, aber nicht immer.', []]]) {
    const card = zahnarzt(); card.asksRight = true;
    const {sent, spoken, decided} = await conversation([card], [said], {typed: true});
    try {
      await listensAgain('MyAI did not listen');
      now += 400; await speak(latest());
      if (expected.length) await until(() => decided.length === 1, `„${said}“ did not answer the card`);
      else await until(() => sent.length === 2, `„${said}“ should have gone to the chat`);
      assert.deepEqual(decided, expected, said);
      if (expected[0] === 'lasting-wish') {
        await until(() => spoken.includes('Dauerhaft erlauben geht nur von Hand, in den Einstellungen unter Protokoll und Rechte.'), 'MyAI did not say where the lasting right is given');
        assert.ok(spoken.includes('Erledigt, nur dieses Mal.'));
      }
    } finally { window.dispatch('myai:voice-stop'); }
  }
});

test('a spoken „Ja, künftig“ on an ordinary confirmation card does not decide it', async () => {
  const {decided, sent} = await conversation([zahnarzt()], ['Ja, künftig ohne Fragen.'], {typed: true});
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => sent.length === 2, 'the sentence was not sent as a message');
    assert.deepEqual(decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});

test('two open cards are not guessed: the voice says where to tap; cards the voice may not answer never count', async () => {
  const two = await conversation([zahnarzt(), zahnarzt()], ['Ja.'], {typed: true});
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => two.spoken.includes('Bitte tippe dort auf die Knöpfe.'), 'the voice did not say where to tap');
    assert.deepEqual(two.decided, []);
    assert.equal(two.sent.length, 1, 'and nothing went to the model');
  } finally { window.dispatch('myai:voice-stop'); }
  // A new automation (the server never allows a spoken answer: voice false) is ignored; „Ja“ goes on to the chat.
  const automation = {voice: false, prompt: '', hint: 'Dafür tippe bitte auf den Knopf auf der Karte.', isReady: () => true};
  const one = await conversation([automation], ['Ja.'], {typed: true});
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => one.sent.length === 2, 'the Ja was not sent as a message');
    assert.deepEqual(one.decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});

test('an unclear answer is asked once more, then the card stays open', async () => {
  const {spoken, decided} = await conversation([zahnarzt()], ['Ja, aber um elf.', 'Hm.']);
  try {
    await listensAgain('MyAI did not listen after reading the card');
    now += 400; await speak(latest());
    await until(() => spoken.some(text => text.startsWith('Ich habe dich nicht sicher verstanden.')), 'MyAI did not ask again');
    await listensAgain('MyAI did not listen again');
    now += 400; await speak(latest());
    await until(() => spoken.includes('Dann lasse ich die Karte im Chat offen.'), 'the card was not left open');
    assert.deepEqual(decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});

test('Ja on a mail draft only says where to tap; nothing is decided', async () => {
  const mail = {voice: false, prompt: 'Der Mailentwurf liegt im Chat bereit.', hint: 'Zum Senden öffne den Entwurf und tippe bitte auf „Senden“.'};
  const {spoken, sent} = await conversation([mail], ['Ja.']);
  try {
    await listensAgain('MyAI did not listen after the hint');
    assert.deepEqual(spoken.slice(1), ['Der Mailentwurf liegt im Chat bereit.', 'Zum Senden öffne den Entwurf und tippe bitte auf „Senden“.']);
    now += 400; await speak(latest());
    await until(() => spoken.length === 4, 'the hint was not repeated');
    assert.equal(spoken[3], 'Zum Senden öffne den Entwurf und tippe bitte auf „Senden“.');
    assert.deepEqual(sent, ['Trag Zahnarzt Freitag um zehn ein.'], 'the Ja is neither sent nor decides anything');
  } finally { window.dispatch('myai:voice-stop'); }
});

test('several cards or a card that is not ready are never answered by voice', async () => {
  const {spoken, decided, sent} = await conversation([zahnarzt(), zahnarzt()], ['Ja.']);
  try {
    await listensAgain('MyAI did not listen');
    assert.equal(spoken[1], 'Im Chat warten 2 Karten auf deine Entscheidung.');
    now += 400; await speak(latest());
    await until(() => spoken.length === 5, 'the voice did not say again where to tap');
    assert.deepEqual(spoken.slice(3), ['Im Chat warten 2 Karten auf deine Entscheidung.', 'Bitte tippe dort auf die Knöpfe.']);
    assert.deepEqual(sent, ['Trag Zahnarzt Freitag um zehn ein.'], 'the Ja is not guessed onto one of two cards, nor sent');
    assert.deepEqual(decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
  const unready = {...zahnarzt(), isReady: () => false};
  const second = await conversation([unready], ['Ja.']);
  try {
    await listensAgain('MyAI did not listen');
    now += 400; await speak(latest());
    await until(() => second.sent.length === 2, 'the Ja went on as an ordinary message');
    assert.deepEqual(second.decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});


test('without Silero VAD the card is read and tapped; a spoken Ja decides nothing', async () => {
  const {spoken, decided} = await conversation([zahnarzt()], ['Ja.'], {vad: false});
  try {
    await listensAgain('MyAI did not listen after reading the card');
    assert.deepEqual(spoken.slice(1), ['Soll ich das machen: Termin „Zahnarzt“ eintragen: vierter Dezember 2026, 10 Uhr?',
      'Zum Bestätigen tippe bitte auf den Knopf auf der Karte.']);
    now += 400; await speak(latest());
    await until(() => spoken.length === 4, 'the hint was not repeated');
    assert.deepEqual(decided, []);
  } finally { window.dispatch('myai:voice-stop'); }
});

test('too little speech (a noise Whisper heard as „Ja“) is asked again, never decided', async () => {
  const {spoken, decided} = await conversation([zahnarzt()], ['Ja.', 'Nein.']);
  try {
    await listensAgain('MyAI did not listen after reading the card');
    now += 400; await speak(latest(), {frames: 2});
    await until(() => spoken.includes('Ich habe dich nicht sicher gehört.') &&
      spoken.includes('Sag bitte deutlich Ja oder Nein, oder tippe auf den Knopf.'),
      'a short sound was not asked again');
    assert.deepEqual(decided, []);
    await listensAgain('MyAI did not listen again');
    now += 400; await speak(latest());
    await until(() => decided.length === 1, 'the clear answer did not count');
    assert.deepEqual(decided, [false]);
  } finally { window.dispatch('myai:voice-stop'); }
});

test('only the cards of this turn are read, never an older waiting card', async () => {
  const older = 'f'.repeat(32), fresh = '1'.repeat(32);
  const {wrap, module} = await cards([{id: older, summary: 'Diese Erinnerung ändern?', label: 'Ändern'}],
    [{id: older, can_confirm: true, voice: true, details: {old: 'Ich mag Tee.', new: 'Ich mag Kaffee.'}}]);
  assert.deepEqual(await module.spokenOffers(wrap, [], 200), [], 'a turn without cards reads nothing');
  const offers = await module.spokenOffers(wrap, [{confirmation: {id: fresh}}], 200);
  assert.equal(offers.length, 1);
  assert.equal(offers[0].voice, false, 'the turn’s own card is not there yet: only „tippe dort“');
  assert.equal(offers[0].hint, 'Im Chat wartet eine Karte auf deine Entscheidung. Bitte tippe dort auf den Knopf.');
});

// --- The start of a sentence ----------------------------------------------------------------

// Runde 2: „Was steht morgen an?“ was recognised as „Guten Morgen an.“. Silero is only sure of
// speech some frames after it began and the gate waits 100 ms more; the audio sent for
// recognition must still start before the first word. This stand-in needs six loud 32 ms
// pieces in a row (a real model takes about as long) before it says „speech“.
const slowOrt = {
  ...fakeOrt,
  InferenceSession: {async create() { return {async run(feeds) {
    const x = feeds.input.data; let energy = 0;
    for (let i = 64; i < x.length; i++) energy += x[i] * x[i];
    const loud = Math.sqrt(energy / (x.length - 64)) > 0.02;
    const run = loud ? feeds.state.data[0] + 1 : 0;
    return {output: {data: [run >= 6 ? 0.95 : 0.02]}, stateN: {data: [run]}};
  }}; }},
};

test('the audio sent for recognition starts before the first word, not after Silero was sure', async () => {
  const button = voiceBrowser();
  const vadModule = await import('../myai/web/js/myaiVoiceVad.js');
  vadModule.resetVad();
  await vadModule.loadVad({importer: async () => slowOrt});
  const bodies = [];
  globalThis.fetch = async (url, options = {}) => {
    if (url.includes('/transcribe')) { bodies.push(options.body); return {ok: true, async json() { return {text: 'Was steht morgen an?'}; }}; }
    return {ok: true, async blob() { return {}; }};
  };
  const { initMyaiVoice } = await import('../myai/web/js/myaiVoice.js');
  initMyaiVoice({prepareRecording: async () => '', canSend: () => true, saveDraft() {}, commandDialogue: true, sendByCommand: false,
    sendMessage: async () => 'Gern.', spokenOffers: async () => []});
  globalThis.listened = 0;
  button.dispatch('click');
  await listensAgain('the conversation did not start');
  const context = latest();
  const frame = value => {
    now += 32; context.processor.onaudioprocess({inputBuffer: {getChannelData: () => new Float32Array(512).fill(value)}});
    return tick(0);
  };
  try {
    for (let i = 0; i < 20; i++) await frame(0.001);   // 640 ms of room
    for (let i = 0; i < 40; i++) await frame(0.15);    // 1.28 s sentence
    for (let i = 0; i < 60; i++) await frame(0.001);   // the pause that ends it
    await until(() => bodies.length === 1, 'the sentence was not sent for recognition');
    const pcm = new Int16Array(bodies[0], 44);
    const loud = pcm.reduce((sum, value) => sum + (value > 1000 ? 1 : 0), 0);
    const first = pcm.findIndex(value => value > 1000);
    assert.equal(loud, 40 * 512, 'every sample of the sentence is there, the first word included');
    assert.ok(first >= 3 * 512, `at least a few frames of lead-in came before the first word (first loud sample ${first})`);
    assert.ok(first <= 20 * 512, 'the lead-in is not the whole room');
  } finally { window.dispatch('myai:voice-stop'); }
});
