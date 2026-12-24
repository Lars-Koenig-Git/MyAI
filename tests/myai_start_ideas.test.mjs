import test from 'node:test';
import assert from 'node:assert/strict';

// A small DOM: enough to render the idea cards and fill the message box.
class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.dataset = {}; this.textContent = ''; this.className = ''; }
  setAttribute(name, value) { this[name] = value; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = [...items]; }
}
globalThis.document = {createElement: tag => new Element(tag), createTextNode: text => ({textContent: text})};
globalThis.Event = class { constructor(type, init) { this.type = type; this.bubbles = init?.bubbles; } };

const {IDEAS, NO_PROVIDER, SETUP, composerText, fillComposer, ideaAction, missingStep, renderIdeas} =
  await import('../myai/web/js/myaiStartIdeas.js');

const everything = {provider: true, mailbox: true, mail_read: true, web: true, search: true};
const text = node => [node.textContent, ...node.children.map(text)].join(' ');

test('six to eight ideas, each starting a real function', () => {
  assert.ok(IDEAS.length >= 6 && IDEAS.length <= 8);
  for (const idea of IDEAS) {
    assert.ok(idea.text || idea.automation, idea.key);
    assert.ok(idea.needs.includes('provider'), `${idea.key} needs a chat model`);
    for (const need of idea.needs) assert.ok(SETUP[need], `${need} has a setup hint`);
  }
  assert.deepEqual(IDEAS.map(idea => idea.key),
    ['today', 'remind', 'inbox', 'watch', 'week', 'letter', 'done', 'access']);
});

test('the placeholder goes away and the cursor goes where it stood', () => {
  assert.deepEqual(composerText({text: 'Erinnere mich morgen um 9 Uhr an …'}),
    {value: 'Erinnere mich morgen um 9 Uhr an ', cursor: 33});
  assert.deepEqual(composerText({text: 'Schreib an … wegen der Miete.'}),
    {value: 'Schreib an  wegen der Miete.', cursor: 11});
  assert.deepEqual(composerText({text: 'Was steht heute an?'}), {value: 'Was steht heute an?', cursor: 19});
  const input = {events: [], focus() { this.focused = true; }, dispatchEvent(event) { this.events.push(event.type); },
    setSelectionRange(start, end) { this.selection = [start, end]; }};
  fillComposer(input, IDEAS.find(idea => idea.key === 'remind'));
  assert.equal(input.value, 'Erinnere mich morgen um 9 Uhr an ');
  assert.deepEqual(input.selection, [33, 33]);
  assert.ok(input.focused && input.events.includes('input'));
});

test('only what is set up starts; the rest leads to its first missing step', () => {
  assert.deepEqual(ideaAction('today', everything), {fill: IDEAS[0]});
  assert.deepEqual(ideaAction('watch', everything), {automation: 'watch'});
  assert.deepEqual(ideaAction('today', {}), {setup: 'provider'});
  assert.deepEqual(ideaAction('inbox', {...everything, mailbox: false}), {setup: 'mailbox'});
  assert.deepEqual(ideaAction('inbox', {...everything, mail_read: false}), {setup: 'mail_read'});
  assert.deepEqual(ideaAction('watch', {...everything, web: false}), {setup: 'web'});
  // MyAI's own rights need no model: without one the overview opens as a window.
  assert.deepEqual(ideaAction('access', {}), {access: true});
  assert.equal(ideaAction('unknown', everything), null);
  // Anything not clearly true counts as missing.
  assert.equal(missingStep(IDEAS[2], {provider: true, mailbox: 'yes', mail_read: true}), 'mailbox');
});

test('cards say plainly what is missing and carry their text for the help window', () => {
  const list = new Element('div');
  renderIdeas(list, {...everything, mailbox: false, web: false});
  const cards = () => list.children.filter(node => node.dataset.myaiIdea);
  assert.equal(cards().length, IDEAS.length);
  assert.equal(list.children[0].hidden, true, 'no general note while a model is set up');
  const card = key => cards().find(button => button.dataset.myaiIdea === key);
  assert.equal(card('today').dataset.state, 'ready');
  assert.equal(card('today').type, 'button');
  assert.equal(card('remind').dataset.myaiExample, 'Erinnere mich morgen um 9 Uhr an ');
  assert.equal(card('inbox').dataset.state, 'setup');
  assert.match(text(card('inbox')), /Erst Postfach verbinden/);
  assert.match(text(card('watch')), /Webzugriff ist aus/);
  // Without a model: one quiet note instead of the same hint on every card.
  renderIdeas(list, {});
  assert.equal(list.dataset.noProvider, 'true');
  assert.equal(list.children[0].hidden, false);
  assert.equal(list.children[0].textContent, NO_PROVIDER);
  assert.ok(cards().filter(button => button.dataset.myaiIdea !== 'access')
    .every(button => button.dataset.state === 'setup' && button.dataset.missing === 'provider'
      && !/KI verbinden/.test(text(button))));
  assert.equal(card('access').dataset.state, 'ready');
  // While loading, nothing claims a missing step.
  renderIdeas(list, null);
  assert.ok(cards().every(button => button.dataset.state === 'ready'));
  assert.equal(list.children[0].hidden, true);
});
