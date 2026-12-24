// Der Katalog „Datenquellen“ (myai/web/js/myaiDataSources.js): was ein Eintrag zeigt, je nach Art und Stand. Das Zeichnen selbst
// prüft der Browserlauf (tools/browser/datenquellen.mjs) im echten Build.

import assert from 'node:assert/strict';
import test from 'node:test';

const {stateOf} = await import('../myai/web/js/myaiDataSources.js');

const DATEI = {id: 'analytics', art: 'datei'};
const SCHLUESSEL = {id: 'tempodienst', art: 'schluessel', dienst: 'tempodienst'};
const EINSTELLUNG = {id: 'websuche', art: 'einstellung', dienst: 'suche'};

test('a file entry is just a file, whatever the services say', () => {
  assert.deepEqual(stateOf(DATEI, null, {}), {label: 'Als Datei', kind: 'file', text: ''});
});

test('a key entry: not readable, missing, saved but unchecked, checked, check failed', () => {
  assert.equal(stateOf(SCHLUESSEL, null, {}).kind, 'unknown');
  assert.equal(stateOf(SCHLUESSEL, {}, {}).kind, 'unknown');
  assert.deepEqual(stateOf(SCHLUESSEL, {tempodienst: {configured: false}}, {}), {label: 'Zugang nötig', kind: 'need', text: ''});
  assert.deepEqual(stateOf(SCHLUESSEL, {tempodienst: {configured: true}}, {}),
    {label: 'Verbunden', kind: 'ok', text: 'Gespeichert, noch nicht geprüft'});
  const geprueft = stateOf(SCHLUESSEL, {tempodienst: {configured: true, verification: {ok: true, checked_at: '2026-12-15T10:00:00Z'}}}, {});
  assert.equal(geprueft.kind, 'ok');
  assert.match(geprueft.text, /^Geprüft am 15\. Dezember 2026$/u);
  const falsch = stateOf(SCHLUESSEL, {tempodienst: {configured: true, verification: {ok: false, message: 'Der Schlüssel passt nicht.'}}}, {});
  assert.deepEqual(falsch, {label: 'Zugang prüfen', kind: 'error', text: 'Der Schlüssel passt nicht.'});
});

test('a settings entry shows what the normal settings say and never holds a key', () => {
  assert.equal(stateOf(EINSTELLUNG, null, {}).kind, 'unknown');
  assert.equal(stateOf(EINSTELLUNG, null, {suche: {state: 'none', text: 'Nicht eingerichtet'}}).label, 'Zugang nötig');
  assert.equal(stateOf(EINSTELLUNG, null, {suche: {state: 'ok', text: 'Brave'}}).label, 'Verbunden');
  assert.deepEqual(stateOf(EINSTELLUNG, null, {suche: {state: 'off', text: 'Verbunden, Webzugriff ist aus'}}),
    {label: 'Webzugriff aus', kind: 'off', text: 'Verbunden, Webzugriff ist aus'});
  assert.equal(stateOf(EINSTELLUNG, null, {suche: {state: 'error', text: 'Prüfen'}}).kind, 'error');
});
