import test from 'node:test';
import assert from 'node:assert/strict';
import { computeLineDiff, ladeDokumentText, vergleichsBloecke } from '../myai/web/js/documentCompare.js';

const ALT = 'Plan Plakate\n\nBudget: 500 €\nOrt: Markt';
const NEU = 'Plan Plakate\n\nBudget: 1.000 €\nOrt: Markt';

test('Vergleich zeigt nur die geänderten Zeilen, je Seite in einem Block', () => {
  const bloecke = vergleichsBloecke(computeLineDiff(ALT, NEU));
  assert.deepEqual(bloecke, [{ alt: ['Budget: 500 €'], neu: ['Budget: 1.000 €'] }]);
});

test('gleiche Dokumente haben keinen Block', () => {
  assert.deepEqual(vergleichsBloecke(computeLineDiff(ALT, ALT)), []);
});

test('Laden für den Vergleich ist nur GET, ohne Körper und ohne Schreibaufruf', async () => {
  const calls = [];
  const fake = async (url, init = {}) => {
    calls.push({ url, init });
    return { ok: true, json: async () => ({ title: 'Plan Plakate', current_content: ALT }) };
  };
  const alt = await ladeDokumentText('http://x', 'doc-1', fake);
  assert.deepEqual(alt, { title: 'Plan Plakate', text: ALT });
  assert.equal(calls.length, 1);
  assert.equal(calls[0].url, 'http://x/api/document/doc-1');
  assert.ok(!calls[0].init.method || calls[0].init.method === 'GET');
  assert.equal(calls[0].init.body, undefined);
});

test('ein fehlgeschlagenes Laden wirft, statt einen leeren Text zu vergleichen', async () => {
  const fake = async () => ({ ok: false, json: async () => ({}) });
  await assert.rejects(ladeDokumentText('http://x', 'doc-2', fake));
});
