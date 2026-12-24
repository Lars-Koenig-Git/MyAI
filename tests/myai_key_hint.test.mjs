import assert from 'node:assert/strict';
import test from 'node:test';
import {hasAccountDevices, missingKeyHint} from '../myai/web/js/myaiDevicePreview.js';

test('only devices of the same account are promised the key on their own', () => {
  const joined = missingKeyHint('Together AI', true);
  assert.equal(joined, 'Together AI ist eingerichtet, der Schlüssel für Together AI fehlt noch. Gib ihn hier unter „KI verbinden“ ein. '
    + 'Deine anderen Geräte mit demselben Konto bekommen ihn dann von selbst.');
  for (const hint of [missingKeyHint('DeepSeek', false), missingKeyHint('DeepSeek')]) {
    assert.equal(hint, 'DeepSeek ist eingerichtet, der DeepSeek-Schlüssel fehlt noch. Gib ihn hier unter „KI verbinden“ ein. '
      + 'Deine anderen Geräte bekommen ihn, sobald du sie über „Gerät hinzufügen“ mit diesem Konto verbindest.');
    assert(!hint.includes('Für Entwickler'));
  }
});

test('account devices come from the account status; anything unclear counts as none', async t => {
  const answers = [
    [{ok: true, json: async () => ({account_devices: [{pin: 'ab', name: 'Handy'}]})}, true],
    [{ok: true, json: async () => ({account_devices: []})}, false],
    [{ok: true, json: async () => ({})}, false],
    [{ok: false, json: async () => ({account_devices: [{pin: 'ab'}]})}, false],
    [new Error('offline'), false],
  ];
  const urls = [];
  t.after(() => { delete globalThis.fetch; });
  for (const [answer, expected] of answers) {
    globalThis.fetch = async url => { urls.push(url); if (answer instanceof Error) throw answer; return answer; };
    assert.equal(await hasAccountDevices(), expected);
  }
  assert(urls.every(url => url === '/api/myai/assistant/devices/account'));
});
