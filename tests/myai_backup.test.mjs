import test from 'node:test';
import assert from 'node:assert/strict';
import { addOnText, backupFileName, countsText, fileBody, folderText, leftOutText, omittedText, restoredLeftOutText, restoredOmittedText, sizeText } from '../myai/web/js/myaiBackup.js';

test('what is saved reads in everyday words with numbers', () => {
  assert.equal(countsText({sessions: 12, documents: 30, memories: 8}), 'Chats 12 · Dokumente 30 · Erinnerungen 8');
  assert.equal(countsText({sessions: 0, documents: 1, memories: 0, notes: 4, calendar_events: 2, projects: 1, photo_albums: 2, gallery_albums: 1}, 3),
    'Chats 0 · Dokumente 1 · Erinnerungen 0 · Notizen und Aufgaben 4 · Termine 2 · Projekte 1 · Alben 3 · Dateien 3');
  assert.equal(countsText({sessions: 1200}), 'Chats 1.200 · Dokumente 0 · Erinnerungen 0');
  assert.equal(countsText(undefined), 'Chats 0 · Dokumente 0 · Erinnerungen 0');
  // SI1: before a backup every kind is named, also with 0.
  assert.equal(countsText({sessions: 2, contacts: 1}, null, {all: true}),
    'Chats 2 · Dokumente 0 · Erinnerungen 0 · Notizen und Aufgaben 0 · Termine 0 · Projekte 0 · Kontakte 1');
  assert.equal(countsText({sessions: 1, contacts: 3}), 'Chats 1 · Dokumente 0 · Erinnerungen 0 · Kontakte 3');
});

test('add-on contents are named as part of the projects, with the add-ons installed separately', () => {
  assert.equal(addOnText({vorhaben: 2, projects: 1}),
    'Darunter 2 Vorhaben und 1 Projekt mit Daten aus Erweiterungen. '
    + 'Die Erweiterungen selbst installierst du separat.');
  assert(addOnText({vorhaben: 0, projects: 3}).startsWith('Darunter 3 Projekte mit Daten aus Erweiterungen.'));
  assert(addOnText({vorhaben: 1, projects: 0}).startsWith('Darunter 1 Vorhaben.'));
  assert.equal(addOnText({vorhaben: 0, projects: 0}), '');
  assert.equal(addOnText(undefined), '');
});

test('14a A3: large tables left out are named in one sentence, never a complete backup', () => {
  assert.equal(omittedText([]), '');
  assert.equal(omittedText([{name: 'gross.csv', size: 40e6}]),
    'Große Tabellen über 4 MB bleiben auf diesem PC und kommen nicht in die Sicherung: „gross.csv“.');
  const four = ['a.csv', 'b.csv', 'c.csv', 'd.csv'].map(name => ({name}));
  assert.equal(omittedText(four.slice(0, 3), 5),
    'Große Tabellen über 4 MB bleiben auf diesem PC und kommen nicht in die Sicherung: „a.csv“, „b.csv“, „c.csv“ und 2 weitere.');
  assert.equal(restoredOmittedText([{name: 'gross.csv'}]),
    'Nicht in der Sicherung: „gross.csv“ (große Tabelle). Im Vorhaben lässt sie sich mit „Datei zuordnen“ wieder auswählen.');
  assert.match(restoredOmittedText(four.slice(0, 2)), /„a\.csv“ und „b\.csv“ \(große Tabellen\)\. Im Vorhaben lassen sie sich/u);
  assert.equal(restoredOmittedText(undefined), '');
  // Prüfbefund 3: a normal file whose bytes are gone is named too, never „nothing is missing“.
  const gone = {name: 'kasse.csv', size: 40, reason: 'missing'};
  assert.equal(omittedText([gone]),
    'Diese Tabellen-Dateien liegen nicht mehr auf diesem Gerät und kommen nicht in die Sicherung: „kasse.csv“.');
  assert.equal(omittedText([{name: 'gross.csv', reason: 'large'}, gone]),
    'Große Tabellen über 4 MB bleiben auf diesem PC und kommen nicht in die Sicherung: „gross.csv“. '
    + 'Diese Tabellen-Dateien liegen nicht mehr auf diesem Gerät und kommen nicht in die Sicherung: „kasse.csv“.');
  assert.equal(restoredOmittedText([gone]),
    'Nicht in der Sicherung: „kasse.csv“. Im Vorhaben lässt sie sich mit „Datei zuordnen“ wieder auswählen.');
});

test('sizes are KB and MB, never bytes', () => {
  assert.equal(sizeText('20895'), '20 KB');
  assert.equal(sizeText(300), '1 KB');
  assert.equal(sizeText(5.3 * 1024 * 1024), '5,3 MB');
  assert.equal(sizeText(undefined), '');
});

test('the file is named with this device\'s date and time and ends in .myai', () => {
  assert.equal(backupFileName(new Date(2026, 11, 7, 14, 30), 'MyAI'), 'MyAI-Sicherung 2026-12-07 14-30.myai');
  assert.equal(backupFileName(new Date(2026, 0, 2, 3, 4), 'Jarvis/2'), 'Jarvis_2-Sicherung 2026-01-02 03-04.myai');
});

test('the upload carries the fields before the file, the password never in an address', async () => {
  const body = fileBody({password: 'synthetic passwört 2026'}, new Blob([new Uint8Array([77, 89, 65, 73])]));
  const bytes = new Uint8Array(await body.arrayBuffer());
  const length = new DataView(bytes.buffer).getUint32(0);
  assert.deepEqual(JSON.parse(new TextDecoder().decode(bytes.slice(4, 4 + length))), {password: 'synthetic passwört 2026'});
  assert.deepEqual([...bytes.slice(4 + length)], [77, 89, 65, 73]);
  assert.equal(body.type, 'application/octet-stream');
});

test('Ablage F: the MyAI-Ordner is named, large files left out say where they lie, others why', () => {
  assert.equal(folderText(null), '');
  assert.equal(folderText({display: 'Dokumente\\MyAI', files: 1200}),
    'In deinem MyAI-Ordner (Dokumente\\MyAI) liegen 1.200 Dateien.');
  assert.equal(leftOutText([]), '');
  const items = [
    {name: 'Urlaub.mp4', reason: 'groß'}, {name: 'Scan.pdf', reason: 'voll'},
    {name: 'kasse.csv', reason: 'geändert'}, {name: 'Brief.txt', reason: 'fehlt'},
  ];
  assert.equal(leftOutText(items, 4, {folder: true}),
    'Nicht in der Sicherung: eine große Datei („Urlaub.mp4“). Sie liegt in deinem MyAI-Ordner. '
    + 'Nicht in der Sicherung (passen nicht mehr hinein, Dateien zusammen höchstens 48 MB): „Scan.pdf“. '
    + 'Nicht in der Sicherung (außerhalb von MyAI geändert): „kasse.csv“. '
    + 'Nicht in der Sicherung (fehlt im MyAI-Ordner): „Brief.txt“.');
  // „Nur in MyAI“, and the download header that names only the first three.
  assert.equal(leftOutText([{name: 'a.jpg', reason: 'groß'}], 5),
    'Nicht in der Sicherung: 5 große Dateien („a.jpg“ und 4 weitere). Sie bleiben auf diesem Gerät.');
  assert.match(restoredLeftOutText([{name: 'a.jpg', reason: 'groß'}]), /^Nicht in der Sicherung waren: „a\.jpg“\. Liegt dein alter MyAI-Ordner noch da/);
  assert.equal(restoredLeftOutText([], {pc: false}), '');
});
