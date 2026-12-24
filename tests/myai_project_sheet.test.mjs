import test from 'node:test';
import assert from 'node:assert/strict';
import { ago, changeText } from '../myai/web/js/myaiProjectSheet.js';

test('when MyAI last looked, in everyday words', () => {
  const now = Date.parse('2026-12-07T12:00:00Z');
  assert.equal(ago('2026-12-07T11:59:50Z', now), 'gerade eben');
  assert.equal(ago('2026-12-07T11:55:00Z', now), 'vor 5 Min.');
  assert.equal(ago('2026-12-07T10:00:00Z', now), 'vor 2 Std.');
  assert.equal(ago('2026-12-06T08:00:00Z', now), 'gestern');
  assert.match(ago('2026-12-03T08:00:00Z', now), /^am 3\.12\.$/);
  assert.equal(ago('kein Datum', now), '');
});

test('what the last look changed, one line each', () => {
  assert.equal(changeText({name: 'Mietvertrag.pdf', before: null, after: 'Einzug 1.3.'}), 'Neu: Mietvertrag.pdf – Einzug 1.3.');
  assert.equal(changeText({name: 'Themen', before: 'A', after: 'A, B'}), 'Geändert: Themen – A, B');
  assert.equal(changeText({name: 'Kisten', before: 'Alt', after: null}), 'Entfernt: Kisten – Alt');
});
