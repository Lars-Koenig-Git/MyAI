import test from 'node:test';
import assert from 'node:assert/strict';

process.env.TZ = 'Europe/Berlin';
globalThis.localStorage = {
  getItem() { throw new Error('storage unavailable'); },
  setItem() { throw new Error('storage unavailable'); },
};
globalThis.window = {};
globalThis.document = {};

const { dueDateInputValue, dueDateForSave, stepsForSave, doneLast } = await import('../myai/web/js/myaiOrganizer.js');

test('aware due dates display in local time across winter and summer offsets', () => {
  assert.equal(dueDateInputValue('2026-01-15T10:00:00+00:00'), '2026-01-15T11:00');
  assert.equal(dueDateInputValue('2026-07-15T08:00:00+00:00'), '2026-07-15T10:00');
  assert.equal(dueDateInputValue('2026-07-15T10:00:00+02:00'), '2026-07-15T10:00');
});

test('legacy naive values retain their wall clock, including a DST gap value', () => {
  assert.equal(dueDateInputValue('2026-03-29T02:30:00'), '2026-03-29T02:30');
});

test('both repeated DST-fold instants remain unchanged if the date field is untouched', () => {
  const first = '2026-10-25T02:30:00+02:00';
  const second = '2026-10-25T02:30:00+01:00';
  const initial = '2026-10-25T02:30';
  assert.equal(dueDateInputValue(first), initial);
  assert.equal(dueDateInputValue(second), initial);
  assert.equal(dueDateForSave({due_date: first}, initial, initial), first);
  assert.equal(dueDateForSave({due_date: second}, initial, initial), second);
});

test('changed local due dates are stored as instants and can be cleared', () => {
  const note = {due_date: '2026-01-15T10:00:00+00:00'};
  assert.equal(dueDateForSave(note, '2026-01-15T11:00', '2026-01-15T12:00'), '2026-01-15T11:00:00.000Z');
  assert.equal(dueDateForSave(null, '', '2026-07-15T12:00'), '2026-07-15T10:00:00.000Z');
  assert.equal(dueDateForSave(note, '2026-01-15T11:00', ''), '');
  assert.throws(() => dueDateForSave(null, '', '2026-03-29T02:30'), RangeError);
});

test('steps keep their tick by position even when the text repeats', () => {
  const old = [{text: 'Anrufen', done: true}, {text: 'Anrufen', done: false}, {text: 'Packen', checked: true}];
  assert.deepEqual(stepsForSave(old, ['Anrufen', 'Anrufen', 'Packen']).map(i => i.done), [true, false, true]);
  assert.deepEqual(stepsForSave(old, ['Anrufen', 'Packen']).map(i => [i.text, i.done]), [['Anrufen', true], ['Packen', true]]);
  assert.deepEqual(stepsForSave(old.slice(1), ['Anrufen']).map(i => i.done), [false]);
});

test('steps keep stored fields, take new lines open and may be removed altogether', () => {
  const kept = stepsForSave([{id: 'a1', text: 'Eins', done: true}], ['Neu', 'Eins']);
  assert.deepEqual(kept, [{text: 'Neu', done: false}, {id: 'a1', text: 'Eins', done: true}]);
  assert.deepEqual(stepsForSave([{text: 'Eins', done: true}], []), []);
  assert.deepEqual(stepsForSave(null, ['Eins']), [{text: 'Eins', done: false}]);
});

test('steps are matched in one pass, even for a very long list', () => {
  const lines = Array.from({ length: 20000 }, (_, index) => `Schritt ${index % 50}`);
  const old = lines.map((text, index) => ({ text, done: index % 2 === 0 }));
  const started = Date.now();
  const saved = stepsForSave(old, lines);
  assert(Date.now() - started < 1000);
  assert.deepEqual(saved.map(item => item.done), old.map(item => item.done));
  assert.deepEqual(stepsForSave(old, lines.slice().reverse()).slice(0, 3).map(item => item.text), ['Schritt 49', 'Schritt 48', 'Schritt 47']);
});

test('a due day without time stays a day when edited', () => {
  assert.equal(dueDateInputValue('2026-12-04'), '2026-12-04');
  assert.equal(dueDateForSave({due_date: '2026-12-04'}, '2026-12-04', '2026-12-04'), '2026-12-04');
  assert.equal(dueDateForSave({due_date: '2026-12-04'}, '2026-12-04', '2026-12-09'), '2026-12-09');
  assert.equal(dueDateForSave({due_date: '2026-12-04'}, '2026-12-04', ''), '');
});

test('done to-dos go to the end, everything else keeps its order', () => {
  const notes = [{id: 'a', board_status: 'done'}, {id: 'b'}, {id: 'c', board_status: 'doing'}, {id: 'd', board_status: 'done'}, {id: 'e', board_status: 'todo'}];
  assert.deepEqual(doneLast(notes).map(note => note.id), ['b', 'c', 'e', 'a', 'd']);
});
