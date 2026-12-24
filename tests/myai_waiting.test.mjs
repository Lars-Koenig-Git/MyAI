// „Wartet auf dich“ on the start page (myai/web/js/myaiWaiting.js): nothing to see without anything waiting, foreign
// words only ever as text, and every item leads to its own place.
import test from 'node:test';
import assert from 'node:assert/strict';

class Node {
  constructor(tag) { this.tagName = tag; this.children = []; this.listeners = {}; this.textContent = ''; this.hidden = true; }
  append(...nodes) { this.children.push(...nodes); }
  addEventListener(name, run) { this.listeners[name] = run; }
  set innerHTML(value) { throw new Error(`written as HTML: ${value}`); }
}
globalThis.document = {createElement: tag => new Node(tag), getElementById: () => null, querySelector: () => null, addEventListener() {}};
globalThis.window = {addEventListener() {}};
globalThis.CSS = {escape: text => text.replace(/[^\w-]/g, sign => `\\${sign}`)};
const {placeOf, runningGroups, showPill, waitingList} = await import('../myai/web/js/myaiWaiting.js');

const all = node => [node, ...node.children.flatMap(all)];
const work = {type: 'chat', session_id: 'chat-1', work_id: 'w1'};

test('the pill is there only while something waits', () => {
  const pill = new Node('button');
  showPill(pill, 0);
  assert.deepEqual([pill.hidden, pill.textContent], [true, '']);
  showPill(pill, 3);
  assert.deepEqual([pill.hidden, pill.textContent], [false, 'Wartet auf dich · 3']);
  showPill(pill, 0);
  assert.deepEqual([pill.hidden, pill.textContent], [true, '']);
});

test('an item shows its kind, since when, its name and why, as text, and opens its own place', () => {
  const bad = '<img src=x onerror=alert(1)>';
  const opened = [];
  const list = waitingList([
    {kind: 'work', title: bad, reason: `${bad} Welches Hotel?`, at: new Date(Date.now() - 5 * 60000).toISOString(), target: work},
    {kind: 'permission', title: 'Aufgabe „Zahnarzt“ anlegen', reason: 'Darf ich Aufgaben künftig direkt anlegen?', at: null,
      target: {type: 'chat', session_id: 'chat-1', entry_id: 'e1'}},
    {kind: 'automation', title: 'Preise', reason: 'Mails lesen ist aus.', at: null, target: {type: 'automation'}},
    {kind: 'learning', title: 'Über dich: Beruf', reason: '', at: null, target: {type: 'about_me'}},
  ], target => opened.push(target));
  const buttons = all(list).filter(node => node.tagName === 'button');
  assert.deepEqual(buttons.map(button => button.children.map(part => part.textContent)), [
    ['Auftrag · vor 5 Min.', bad, `${bad} Welches Hotel?`],
    ['Erlaubnis', 'Aufgabe „Zahnarzt“ anlegen', 'Darf ich Aufgaben künftig direkt anlegen?'],
    ['Automation', 'Preise', 'Mails lesen ist aus.'],
    ['Merken?', 'Über dich: Beruf'],
  ]);
  buttons[0].listeners.click();
  assert.deepEqual(opened, [work]);
});

test('each kind leads to the chat, the automation or the question itself', () => {
  assert.deepEqual(placeOf(work), {chat: 'chat-1', find: '#chat-history [data-work-id="w1"]'});
  assert.deepEqual(placeOf({type: 'chat', session_id: 'chat-1', entry_id: 'e1'}),
    {chat: 'chat-1', find: '#chat-history [data-entry-id="e1"]'});
  assert.deepEqual(placeOf({type: 'automation', schedule_id: 's1', session_id: 'chat-2'}), {chat: 'chat-2', find: ''});
  assert.deepEqual(placeOf({type: 'automation', schedule_id: 's1', session_id: null}),
    {area: 'automations', find: '#myai-schedule-list [data-schedule-id="s1"]'});
  assert.deepEqual(placeOf({type: 'about_me', key: 'beruf'}), {area: 'memory', find: '#myai-about-asked [data-asked-key="beruf"]'});
  assert.equal(placeOf({type: 'about_me', key: 'a"]'}).find, '#myai-about-asked [data-asked-key="a\\"\\]"]');
  assert.equal(placeOf({type: 'etwas Neues'}), null);
});

test('what is set aside stands apart from what works right now', () => {
  const running = [{id: 'a', aside: false}, {id: 'b', aside: true}];
  assert.deepEqual(runningGroups(running), {going: [running[0]], aside: [running[1]]});
  assert.deepEqual(runningGroups(undefined), {going: [], aside: []});
});
