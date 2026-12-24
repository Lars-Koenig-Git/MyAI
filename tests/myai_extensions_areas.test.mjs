import test from 'node:test';
import assert from 'node:assert/strict';

// Umbaupaket 13: which packages belong in a project is decided in one place (myaiExtensions.js extensionsFor).
const items = [
  {id: 'ideen', contract: 2, area: {name: 'Ideen', icon: '/icon.svg'}, tiles: [], commands: [], connections: [], web: null, granted: true},
  {id: 'andere', contract: 2, area: {name: 'Andere', icon: '/icon.svg'}, tiles: [], commands: [], connections: [], web: null, granted: true},
];
globalThis.document = {getElementById: () => null, querySelectorAll: () => []};
globalThis.window = {dispatchEvent: () => true, addEventListener: () => {}};
globalThis.fetch = async () => ({ok: true, json: async () => ({items})});

const {areaOf, extensionsFor, refreshExtensions} = await import('../myai/web/js/myaiExtensions.js');
const {isTableFile, openTableFile} = await import('../myai/web/js/myaiTables.js?v=20261223v2');
await refreshExtensions();

test('a normal project offers no packages', () => {
  assert.deepEqual(extensionsFor({id: 'p', area: null}).map(item => item.id), []);
  assert.deepEqual(extensionsFor({id: 'p'}).map(item => item.id), []);
  assert.equal(areaOf({id: 'p', area: null}), undefined);
});

test('a Vorhaben offers only its own package', () => {
  assert.deepEqual(extensionsFor({id: 'v', area: 'ideen'}).map(item => item.id), ['ideen']);
  assert.deepEqual(extensionsFor({id: 'w', area: 'andere'}).map(item => item.id), ['andere']);
  assert.equal(areaOf({id: 'v', area: 'ideen'}).id, 'ideen');
});

test('a Vorhaben of a removed package offers nothing and carries no area', () => {
  assert.deepEqual(extensionsFor({id: 'x', area: 'entfernt'}), []);
  assert.equal(areaOf({id: 'x', area: 'entfernt'}), undefined);
});

test('14a: only CSV and Excel files of a project open as a table; every other file keeps its way', async () => {
  assert.deepEqual(['kasse.csv', 'Kasse.XLSX', 'flyer.pdf', 'alt.xls', 'csv', ''].map(isTableFile), [true, true, false, false, false, false]);
  const file = {kind: 'file', title: 'flyer.pdf', upload: 'u1'};
  assert.equal(await openTableFile({id: 'p', area: null}, file), false);
  assert.equal(await openTableFile({id: 'p', area: null}, {kind: 'document', title: 'kasse.csv'}), false);
  assert.equal(await openTableFile(null, {kind: 'table', title: 'gross.csv', upload: 'file:x'}), false);
});
