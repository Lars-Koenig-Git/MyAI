import test from 'node:test';
import assert from 'node:assert/strict';
import { emptyText, esc, filtersFrom, labelKey, looksAgain, plural, searchCount, similarNote, statusText } from '../myai/web/js/photoSearch.js';

test('the filter selects become the search filters the server checks', () => {
  assert.deepEqual(filtersFrom('', '', ''), {});
  assert.deepEqual(filtersFrom('2024', 'p:München', 'photo'), { from: '2024-01-01', to: '2024-12-31', place: 'München', kind: 'photo' });
  assert.deepEqual(filtersFrom('', 'c:AT', 'screenshot'), { country: 'AT', kind: 'screenshot' });
  assert.deepEqual(filtersFrom('20x4', 'x', 'video'), {});
});

test('the status line counts in plain German and never shows unreadable files as an error', () => {
  const base = { ready: true, photos: 10, paused: false, scanning: false, waiting: 0, not_yet: 0 };
  assert.equal(statusText(base), '');
  assert.equal(statusText({ ...base, waiting: 1 }), '1 Foto wird vorbereitet.');
  assert.equal(statusText({ ...base, waiting: 30 }), '30 Fotos werden vorbereitet – sie erscheinen nach und nach in der Suche.');
  assert.equal(statusText({ ...base, waiting: 1200, paused: true }), 'Vorbereitung pausiert – 1.200 Fotos warten.');
  assert.equal(statusText({ ...base, not_yet: 12 }), '12 Dateien kann MyAI noch nicht lesen (zum Beispiel Videos oder HEIC).');
  assert.match(statusText({ ...base, ready: false }), /noch nicht eingerichtet/);
  assert.equal(plural(1, 'Foto', 'Fotos'), '1 Foto');
  assert.equal(searchCount({ photos: 25 }), '25 Fotos in der Suche');
  assert.equal(statusText({ ...base, paused: true, folders: [{}] }), 'Vorbereitung pausiert.');
});

test('names from folders and photos are escaped before they reach the page', () => {
  assert.equal(esc('<img src=x onerror="a">\'&'), '&lt;img src=x onerror=&quot;a&quot;&gt;&#39;&amp;');
});

test('an empty result never says „nichts gefunden“ while photos are still being prepared', () => {
  const ready = { ready: true, photos: 11, paused: false, scanning: false, waiting: 0, folders: [] };
  const nothing = 'Dazu habe ich kein passendes Foto gefunden.';
  const moment = 'Einen Moment noch: Passende Fotos erscheinen hier von selbst.';
  assert.equal(emptyText(ready), nothing);
  assert.equal(emptyText({ ...ready, waiting: 11 }), moment);
  assert.equal(emptyText({ ...ready, scanning: true }), moment);
  // The status was asked a moment earlier than the search, or only the colours of old photos are still missing.
  assert.equal(emptyText(ready, { waiting: 3 }), moment);
  assert.equal(emptyText({ ...ready, waiting: 11 }, { album: true }), moment);
  assert.equal(emptyText({ ...ready, waiting: 11, paused: true }), 'Die Vorbereitung deiner Fotos ist pausiert.');
  assert.equal(emptyText({ ...ready, photos: 0, paused: true, folders: [{}] }), 'Die Vorbereitung deiner Fotos ist pausiert.');
  assert.equal(emptyText({ ...ready, paused: true }), nothing);
  assert.equal(emptyText(ready, { album: true }), 'In diesem Album ist gerade kein Foto.');
  assert.equal(emptyText(ready, { searching: false }), 'Hier sind noch keine Fotos.');
  assert.equal(emptyText(ready, { searching: true, exactOnly: true }), 'Dazu habe ich kein Foto mit genau diesem Text oder Stichwort gefunden.');
});

test('the page looks again as long as a search still waits for photos, but not while paused', () => {
  const ready = { ready: true, paused: false, scanning: false, waiting: 0 };
  assert.equal(looksAgain(ready, 0), false);
  assert.equal(looksAgain(ready, 1), true); // only the search itself knows of it
  assert.equal(looksAgain({ ...ready, waiting: 2 }, 0), true);
  assert.equal(looksAgain({ ...ready, scanning: true }, 0), true);
  assert.equal(looksAgain({ ...ready, paused: true, waiting: 2 }, 2), false);
  assert.equal(looksAgain({ ...ready, ready: false }, 2), false);
  assert.equal(looksAgain(null, 1), true); // the status could not be asked just now
});

test('own words are cleaned like the server keeps them, and „Ähnliche Bilder“ says plainly when there is nothing', () => {
  assert.equal(labelKey('  #Hund   am  Strand '), 'hund am strand');
  assert.equal(labelKey('###'), '');
  assert.equal(labelKey(null), '');
  assert.equal(similarNote({ items: [{}] }), '');
  assert.equal(similarNote({ items: [] }), 'Dazu habe ich keine ähnlichen Fotos gefunden.');
  assert.match(similarNote({ items: [], waiting: 1 }), /wird noch vorbereitet/);
});
