import test from 'node:test';
import assert from 'node:assert/strict';
import {mountCalendarCards} from '../myai/web/js/myaiChatCalendarCards.js';
import {FakeElement, allTexts, findByText} from './support/fakeDom.mjs';

const Element = FakeElement;
const find = findByText;
// The week strip under the rows reads the live calendar; these tests look at the rows only, so it never answers.
globalThis.fetch = () => new Promise(() => {});

test('calendar cards render bounded rows as text and cap a tool result', () => {
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new Element(tag)};
  try {
    const rows = Array.from({length: 12}, (_, index) => ({
      uid: `event-${index}`, summary: index === 0 ? '<script>bad</script>' : `Event ${index}`,
      dtstart: '2026-11-18T10:00:00Z', dtend: '2026-11-18T11:00:00Z',
      calendar: 'Personal', location: 'Room', action: 'list', status: 'found',
    }));
    const wrap = new Element('div');
    assert.equal(mountCalendarCards(wrap, [{exit_code: 0, chat_cards: {kind: 'calendar', rows}}]), true);
    assert.equal(wrap.children.length, 1);
    const list = wrap.children[0].children[1];
    assert.equal(list.children.length, 8);
    assert.ok(find(wrap, '<script>bad</script>'));
    assert.ok(!find(wrap, 'Gefunden') && !find(wrap, 'found'), 'a found event carries no status word (O1, CH6)');
    // Funktionsprüfung 3.12.: three found events are seen at first, the others open with „N weitere anzeigen“.
    assert.deepEqual(list.children.map(item => Boolean(item.hidden)), [false, false, false, true, true, true, true, true]);
    const more = find(wrap, '5 weitere anzeigen');
    assert.ok(more, 'a button counts the hidden events');
    more.listeners.click();
    assert.ok(list.children.every(item => !item.hidden), 'all are shown after the click');
    assert.equal(more.textContent, 'Weniger anzeigen');
    more.listeners.click();
    assert.equal(list.children.filter(item => item.hidden).length, 5);
    assert.equal(more.textContent, '5 weitere anzeigen');
  } finally { globalThis.document = old; }
});

test('calendar cards do not invoke an inactive external review', async () => {
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new Element(tag)};
  try {
    const wrap = new Element('div');
    let active = false;
    mountCalendarCards(wrap, [{chat_cards: {kind: 'calendar', rows: [{
      uid: 'event-1', summary: 'Synthetic', dtstart: '2026-11-18T10:00:00Z',
      dtend: '2026-11-18T11:00:00Z', action: 'create',
      review: {id: '1'.repeat(32)},
    }]}}], {isActive: () => active});
    const review = find(wrap, 'Terminvorschau prüfen');
    assert.ok(review);
    await review.listeners.click();
    assert.equal(review.disabled, undefined);
  } finally { globalThis.document = old; }
});

const texts = allTexts;

test('calendar cards show readable German times and „Rückgängig“ only at the changed row', () => {
  // Funktionsprüfung 3.12.: local times showed as „2026-12-03T17:00:00 → …“, the undo sat at the found row.
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new Element(tag)};
  try {
    const wrap = new Element('div');
    mountCalendarCards(wrap, [{exit_code: 0, chat_cards: {kind: 'calendar', rows: [
      {uid: 'zahnarzt', summary: 'Zahnarzt', dtstart: '2026-12-07T08:30:00', dtend: '2026-12-07T09:15:00',
        action: 'list', status: 'found'},
      {uid: 'zahnarzt', summary: 'Zahnarzt', dtstart: '2026-12-08T08:30:00', dtend: '2026-12-08T09:15:00',
        action: 'update', status: 'updated'},
      // Found once more after the change: the event still shows once, as changed.
      {uid: 'zahnarzt', summary: 'Zahnarzt', dtstart: '2026-12-08T08:30:00', dtend: '2026-12-08T09:15:00',
        action: 'list', status: 'found'},
      {uid: 'nacht', summary: 'Nachtzug', dtstart: '2026-12-04T22:00:00', dtend: '2026-12-05T06:30:00', action: 'create'},
      {uid: 'urlaub', summary: 'Urlaub', dtstart: '2026-12-21', dtend: '2026-12-24', all_day: true, action: 'create'},
      {uid: 'feier', summary: 'Feier', dtstart: '2026-12-12', dtend: '2026-12-13', all_day: true, action: 'create'},
    ]}}]);
    const shown = texts(wrap);
    // Funktionsprüfung 3.12.: the same event stood there up to three times.
    assert.ok(!shown.some(text => text.startsWith('Mo., 7. Dez.')), 'the old state is not shown again');
    assert.equal(shown.filter(text => text === 'Zahnarzt').length, 1);
    // Times as common calendars show them; the year only for another year.
    const year = new Date().getFullYear() === 2026 ? '' : ' 2026';
    for (const line of [`Di., 8. Dez.${year}, 08:30–09:15`,
      `Fr., 4. Dez.${year}, 22:00 – Sa., 5. Dez.${year}, 06:30`, `Mo., 21. Dez.${year} – Mi., 23. Dez.${year}`,
      `Sa., 12. Dez.${year}`]) {
      assert.ok(shown.some(text => text.startsWith(line)), `${line} in ${shown.join(' | ')}`);
    }
    assert.ok(!shown.some(text => /\d{4}-\d{2}-\d{2}/.test(text)), 'no raw ISO time');
    const rows = wrap.children[0].children[1].children;
    assert.deepEqual(rows.map(row => row['data-myai-item']), ['zahnarzt', 'nacht', 'urlaub', 'feier']);
    assert.ok(shown.includes('Aktualisiert'));
  } finally { globalThis.document = old; }
});

test('„Rückgängig“ goes to the last row of the changed item', async () => {
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new Element(tag)};
  try {
    const {mountUndo} = await import('../myai/web/js/myaiChatConfirmations.js');
    const found = new Element('li'); found.dataset = {myaiItem: 'zahnarzt'};
    const changed = new Element('li'); changed.dataset = {myaiItem: 'zahnarzt'};
    const wrap = new Element('div');
    wrap.querySelectorAll = () => [found, changed];
    const id = 'c'.repeat(32);
    const fetchImpl = async () => ({ok: true, status: 200, json: async () => ({entries: [{id, can_undo: true}]})});
    mountUndo(wrap, [{id, summary: 'Termin verschoben', item: 'zahnarzt'}], {fetchImpl});
    await new Promise(resolve => setTimeout(resolve, 5));
    assert.equal(found.children.length, 0);
    assert.equal(changed.children.length, 1);
  } finally { globalThis.document = old; }
});
