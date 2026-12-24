// Paket 14b, Schritt 1: das Modell der Tabelle ohne DOM (myai/web/js/myaiTablesModel.js).
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  ALLE_ZEILEN, MAX_GELADEN, anfuegen, auswahl, fehlerArt, fusszeile, gleicheOrdnung, nachladen, neuesteGewinnt,
  passt, sortierSatz, sortierTeil, sortierWahl, sortiert, sortierung, umschalten, vorrat, weiterAb,
} from '../myai/web/js/myaiTablesModel.js?v=20261219v4';

const betrag = {nr: 7, name: 'Betrag', art: 'money'};
const artikel = {nr: 6, name: 'Artikel', art: 'text'};
const datum = {nr: 2, name: 'Datum', art: 'date'};
const zeit = {nr: 4, name: 'Zeit', art: 'time'};

test('each kind of column sorts by its own words, the chosen column first, at most two', () => {
  assert.deepEqual([betrag, artikel, datum, zeit, {nr: 9, art: 'instant'}, {nr: 3, art: 'duration'}].map(sortierTeil),
    ['wert', 'text', 'tag', 'minute', 'tag', 'wert']);
  assert.deepEqual(sortierWahl(artikel, []).map(item => item.label), ['A bis Z', 'Z bis A']);
  assert.deepEqual(sortierWahl(datum, []).map(item => item.label), ['Älteste zuerst', 'Neueste zuerst']);
  assert.deepEqual(sortierWahl(zeit, []).map(item => item.label), ['Früheste zuerst', 'Späteste zuerst']);
  const wahl = sortierWahl(betrag, []);
  assert.deepEqual(wahl.map(item => item.label), ['Kleinste zuerst', 'Größte zuerst']);
  assert.deepEqual(wahl[1].ordnung, [{col: 7, teil: 'wert', ab: true}]);
  // Danach nach Datum: Datum zuerst, Betrag bleibt zweite Sortierung (wie stabiles Sortieren); höchstens zwei.
  let ordnung = sortiert(wahl[1].ordnung, 2, 'tag', false);
  assert.deepEqual(ordnung, [{col: 2, teil: 'tag', ab: false}, {col: 7, teil: 'wert', ab: true}]);
  ordnung = sortiert(ordnung, 6, 'text', false);
  assert.deepEqual(ordnung.map(item => item.col), [6, 2]);
  assert.deepEqual(sortiert(ordnung, 2, 'tag', true).map(item => [item.col, item.ab]), [[2, true], [6, false]]);
  // ✓ und aria-sort nur an der ersten Sortierung.
  assert.deepEqual(sortierWahl(artikel, ordnung).map(item => item.label), ['A bis Z ✓', 'Z bis A']);
  assert.deepEqual(sortierWahl(datum, ordnung).map(item => item.aktiv), [false, false]);
  assert.equal(sortierung(ordnung, 6), 'ascending');
  assert.equal(sortierung(ordnung, 2), 'none');
  assert.equal(sortierung([{col: 7, teil: 'wert', ab: true}], 7), 'descending');
  assert.equal(sortierSatz(betrag, [{col: 7, teil: 'wert', ab: true}]), 'Sortiert nach „Betrag“, größte zuerst.');
  assert.equal(sortierSatz(artikel, []), 'Wieder in der Reihenfolge der Datei.');
  assert.ok(gleicheOrdnung([{teil: 'wert', ab: true, col: 7}], [{ab: true, col: 7, teil: 'wert'}]));
  assert.ok(!gleicheOrdnung([{col: 7, teil: 'wert', ab: true}], [{col: 7, teil: 'wert', ab: false}]));
});

test('the selection and the footer use the words and numbers of the core', () => {
  assert.deepEqual(auswahl(null), {v: 1, zeilen: ALLE_ZEILEN});
  assert.ok(!ALLE_ZEILEN.includes('header'), 'die Kopfzeile steht als Überschrift über den Spalten');
  assert.deepEqual(auswahl(['open', 'check']), {v: 1, zeilen: ['check', 'open']});
  assert.equal(fusszeile(1, 131, 200000), 'Zeilen 1–131 von 200.000');
  assert.equal(fusszeile(199870, 200000, 200000), 'Zeilen 199.870–200.000 von 200.000');
  assert.equal(fusszeile(0, 0, 0), 'Keine Zeilen');
  const ansicht = {lesart: 'a'.repeat(64), nur: null, ordnung: [{col: 7, teil: 'wert', ab: true}]};
  const antwort = {lesart: 'a'.repeat(64), auswahl: {v: 1, zeilen: ALLE_ZEILEN}, ordnung: [{ab: true, col: 7, teil: 'wert'}]};
  assert.ok(passt(ansicht, antwort));
  assert.ok(!passt({...ansicht, ordnung: []}, antwort), 'eine andere Ordnung gilt nicht');
  assert.ok(!passt({...ansicht, nur: ['check']}, antwort), 'eine andere Auswahl gilt nicht');
  assert.ok(!passt(ansicht, {...antwort, lesart: 'b'.repeat(64)}), 'eine andere Lesart gilt nicht');
});

const fenster = (platz, anzahl, treffer, {weiter = 'w', zurueck = 'z'} = {}) => ({
  platz, treffer, weiter, zurueck,
  zeilen: Array.from({length: anzahl}, (_, index) => ({nr: platz + index + 1, zellen: [String(platz + index)]})),
});

test('windows join behind and before the rows held, anything else replaces them', () => {
  let stand = vorrat(fenster(1, 131, 1000, {zurueck: ''}));
  assert.deepEqual([stand.platz, stand.zeilen.length, stand.zeilen[130].platz], [1, 131, 131]);
  assert.equal(nachladen(stand, 'zurueck'), null, 'am Anfang gibt es nichts davor');
  assert.equal(nachladen(stand, 'vor'), 'vor');
  let schritt = anfuegen(stand, fenster(132, 131, 1000, {weiter: 'w2'}));
  assert.equal(schritt.wo, 'hinten');
  stand = schritt.vorrat;
  assert.deepEqual([stand.platz, stand.zeilen.length, stand.weiter, stand.zurueck], [1, 262, 'w2', '']);
  // „Ende“ ersetzt den Vorrat; danach lädt Scrollen nach oben davor.
  schritt = anfuegen(stand, fenster(870, 131, 1000, {weiter: ''}));
  assert.equal(schritt.wo, 'ersetzt');
  stand = schritt.vorrat;
  assert.equal(nachladen(stand, 'vor'), null, 'am Ende gibt es nichts danach');
  schritt = anfuegen(stand, fenster(739, 131, 1000, {zurueck: 'z2'}));
  assert.equal(schritt.wo, 'vorn');
  assert.deepEqual([schritt.vorrat.platz, schritt.vorrat.zeilen.length, schritt.vorrat.zurueck, schritt.vorrat.weiter],
    [739, 262, 'z2', '']);
  assert.deepEqual(schritt.vorrat.zeilen.map(zeile => zeile.platz), Array.from({length: 262}, (_, i) => 739 + i));
  // Voll: kein weiteres Nachladen, sondern „Weiter ab Zeile …“.
  const voll = vorrat(fenster(1, MAX_GELADEN, 200000));
  assert.equal(nachladen(voll, 'vor'), 'voll');
  assert.equal(weiterAb(voll), 'Weiter ab Zeile 10.001');
});

test('a refusal says what it means by its status, not by its words', () => {
  assert.equal(fehlerArt(Object.assign(new Error('x'), {status: 409, preparing: {job: 'j'}})), 'aufbau');
  assert.equal(fehlerArt(Object.assign(new Error('x'), {status: 404})), 'weg');
  assert.equal(fehlerArt(Object.assign(new Error('x'), {status: 409})), 'neu');
  assert.equal(fehlerArt(Object.assign(new Error('x'), {status: 502})), 'fehler');
  assert.equal(fehlerArt(new Error('offline')), 'fehler');
});

test('F14: five quick changes, the first answer late: only the newest counts, at most two requests on the way', async () => {
  const gesendet = [];
  let hoechstens = 0;
  let unterwegs = 0;
  const offen = [];
  const senden = anfrage => {
    gesendet.push(anfrage);
    unterwegs += 1;
    hoechstens = Math.max(hoechstens, unterwegs);
    return new Promise(fertig => offen.push(() => { unterwegs -= 1; fertig({antwort: anfrage}); }));
  };
  const schlange = neuesteGewinnt(senden);
  const ergebnisse = [1, 2, 3, 4, 5].map(nummer => schlange.stellen(nummer));
  assert.equal(schlange.unterwegs, 2, 'eine läuft, eine wartet');
  assert.deepEqual(gesendet, [1], 'nur die erste ist schon unterwegs');
  offen.shift()();  // die erste kommt spät an
  await new Promise(fertig => setTimeout(fertig, 0));
  assert.deepEqual(gesendet, [1, 5], 'die Wechsel 2 bis 4 werden nie gesendet');
  offen.shift()();
  assert.deepEqual(await Promise.all(ergebnisse), [null, null, null, null, {antwort: 5}]);
  assert.equal(hoechstens, 1);
  assert.equal(schlange.unterwegs, 0);
  // Ein Fehler der neuesten Anfrage kommt an, der einer überholten nicht.
  const fehler = neuesteGewinnt(async anfrage => { throw Object.assign(new Error(`kaputt ${anfrage}`), {status: 502}); });
  const alt = fehler.stellen('a');
  const neu = fehler.stellen('b');
  assert.equal(await alt, null);
  await assert.rejects(neu, /kaputt b/);
});

test('the sort button in a head sorts ascending first and then flips, keeping the previous column second', () => {
  let ordnung = umschalten([], betrag);
  assert.deepEqual(ordnung, [{col: 7, teil: 'wert', ab: false}]);
  ordnung = umschalten(ordnung, betrag);
  assert.deepEqual(ordnung, [{col: 7, teil: 'wert', ab: true}]);
  assert.deepEqual(umschalten(ordnung, betrag), [{col: 7, teil: 'wert', ab: false}]);
  ordnung = umschalten(ordnung, datum);
  assert.deepEqual(ordnung, [{col: 2, teil: 'tag', ab: false}, {col: 7, teil: 'wert', ab: true}]);
  // Die zweite Spalte wird beim Tippen wieder erste, aufsteigend.
  assert.deepEqual(umschalten(ordnung, betrag), [{col: 7, teil: 'wert', ab: false}, {col: 2, teil: 'tag', ab: false}]);
});
