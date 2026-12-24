import assert from 'node:assert/strict';
import test from 'node:test';
import {syncSummary} from '../myai/web/js/myaiDevicePreview.js';

test('a chat too large for the sync is named in the device view', () => {
  const base = {added: 0, updated: 1, removed: 0, conflicts: 0, excluded: 1};
  assert.equal(syncSummary({...base, too_large: ['Umzug']}),
    '0 neu, 1 aktualisiert, 0 gelöscht. 1 Einträge konnten in dieser Fassung nicht abgeglichen werden.'
    + ' Der Chat „Umzug“ ist zu groß für den Abgleich und bleibt nur auf diesem Gerät.');
  assert.match(syncSummary({...base, excluded: 2, too_large: ['Umzug', 'Reise']}),
    / Die Chats „Umzug“, „Reise“ sind zu groß für den Abgleich und bleiben nur auf diesem Gerät\.$/);
  assert.equal(syncSummary(base), '0 neu, 1 aktualisiert, 0 gelöscht. 1 Einträge konnten in dieser Fassung nicht abgeglichen werden.');
});

test('site lists too long together ask to shorten them on one device', () => {
  const base = {added: 0, updated: 0, removed: 0, conflicts: 1, excluded: 0};
  assert.equal(syncSummary({...base, sites_too_long: ['Nie besuchen']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. Konflikte: 1. Die Liste „Nie besuchen“ der Websuche ist auf beiden Geräten'
    + ' zusammen zu lang. Bitte auf einem Gerät kürzen.');
  assert.match(syncSummary({...base, sites_too_long: ['Nie besuchen', 'Erlaubte Seiten']}),
    / Die Listen „Nie besuchen“ und „Erlaubte Seiten“ der Websuche sind auf beiden Geräten zusammen zu lang\. Bitte auf einem Gerät kürzen\.$/);
});

test('add-on data that did not travel or does not fit together is named with its project', () => {
  const base = {added: 0, updated: 0, removed: 0, conflicts: 0, excluded: 0};
  assert.equal(syncSummary({...base, packages_waiting: ['Café am Markt']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. Die Paketdaten in „Café am Markt“ konnten diesmal nicht übertragen werden.');
  assert.equal(syncSummary({...base, packages_crowded: ['Café am Markt', 'Beet']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. In „Café am Markt“, „Beet“ sind es auf beiden Geräten zusammen zu viele'
    + ' Einträge. Die Paketdaten bleiben auf beiden Geräten getrennt erhalten.');
});

test('readings of tables that did not travel or do not fit together are named with their project', () => {
  const base = {added: 0, updated: 0, removed: 0, conflicts: 0, excluded: 0};
  assert.equal(syncSummary({...base, tables_waiting: ['Café am Markt']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. Wie die Tabellen in „Café am Markt“ gelesen werden, konnte diesmal nicht'
    + ' übertragen werden.');
  assert.equal(syncSummary({...base, tables_dropped: ['kasse.csv']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. Zu viele Tabellen in einem Vorhaben: Wie „kasse.csv“ gelesen werden,'
    + ' wurde nicht behalten.');
  assert.equal(syncSummary({...base, tables_refused: ['Café am Markt']}),
    '0 neu, 0 aktualisiert, 0 gelöscht. Wie die Tabellen in „Café am Markt“ gelesen werden, kam unbrauchbar an'
    + ' und wurde nicht übernommen.');
});
