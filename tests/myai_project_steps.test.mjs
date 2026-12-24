import test from 'node:test';
import assert from 'node:assert/strict';
import { PROJECT_TOOL, liveLine, openLines, stepTitle } from '../myai/web/js/myaiProjectSteps.js';
import { projectHeaderHtml, stepProblemsElement, stepSummary } from '../myai/web/js/myaiToolSteps.js';

// Ein Dokument aus Textknoten: genug, um zu lesen, was unter der Antwort steht.
function withDocument(run) {
  const before = globalThis.document, window = globalThis.window;
  const node = () => ({dataset: {}, children: [], append(...items) { this.children.push(...items); }, setAttribute() {},
    addEventListener() {}, get text() { return [this.textContent || '', ...this.children.map(child => child.text)].join('|'); }});
  globalThis.document = {createElement: node};
  globalThis.window = {};
  try { return run(); } finally { globalThis.document = before; globalThis.window = window; }
}

const TARGET = 'beispiel:vergleich-aendern';
const command = input => JSON.stringify({target: TARGET, input});
const ok = (ergebnis, meldung = 'Fertig.') => ({tool: PROJECT_TOOL, command: command({}), exit_code: 0,
  output: JSON.stringify({[TARGET]: {meldung, ergebnis}})});
const refused = (id, feld, grund = 'Die Textstelle steht so nicht auf der Seite.') => ({id, feld, art: 'nein', grund});
const done = (id, feld, art = 'vergleichen') => ({id, feld, art});
const failed = reason => ({tool: PROJECT_TOOL, command: command({}), exit_code: 1, output: reason});

test('the line of running project commands counts along from the second command', () => {
  assert.equal(liveLine('Ich aktualisiere das Projekt …', 1), 'Ich aktualisiere das Projekt …');
  assert.equal(liveLine('Ich aktualisiere das Projekt …', 5), 'Ich aktualisiere das Projekt … (5)');
});

test('two refused tries that the model fixed afterwards leave nothing to show', () => {
  const events = [
    failed('Der Betrieb „X“ gibt es im Vergleich nicht (mehr).'),
    ok([done('z-aaaaa-bbbbb', 'Grundkurs'), refused('z-aaaaa-ccccc', 'Adresse'), refused('z-aaaaa-ddddd', 'Standort')]),
    ok([done('z-aaaaa-ccccc', 'Adresse', 'geprueft')]),
    ok([done('z-aaaaa-ddddd', 'Standort')]),
  ];
  assert.deepEqual(openLines(events), []);
  assert.equal(withDocument(() => stepProblemsElement(events)), null);
});

test('what stays open at the end is named once with its reason, counted', () => {
  const events = [
    ok([refused('z-aaaaa-ccccc', 'Adresse'), refused('z-aaaaa-ddddd', 'Standort'), done('z-aaaaa-bbbbb', 'Grundkurs')]),
    ok([done('z-aaaaa-bbbbb', 'Grundkurs', 'geprueft')]),
  ];
  assert.deepEqual(openLines(events), ['2 Werte nicht eingetragen: Die Textstelle steht so nicht auf der Seite.']);
  const box = withDocument(() => stepProblemsElement(events));
  assert.equal(box.children.length, 1);
  assert.match(box.text, /2 Werte nicht eingetragen: Die Textstelle steht so nicht auf der Seite\./);
  // Verschiedene Gründe: je Grund eine Zeile; eine Spalte heißt Eintrag.
  assert.deepEqual(openLines([ok([refused('a', 'A', 'Der Wert steht nicht in der Textstelle.'), refused('b', 'B'),
    {...refused('', 'C', 'Diese Spalte gibt es schon.'), was: 'spalte'}])]), [
    '1 Wert nicht eingetragen: Der Wert steht nicht in der Textstelle.',
    '1 Wert nicht eingetragen: Die Textstelle steht so nicht auf der Seite.',
    '1 Eintrag nicht eingetragen: Diese Spalte gibt es schon.']);
});

test('a refused whole command names its own reason and is open until the same command works again', () => {
  const grund = 'Die Angaben passen nicht zu diesem Befehl: Es fehlt die Angabe „felder[2].wert“.';
  assert.deepEqual(openLines([failed(grund)]), [grund]);
  assert.deepEqual(openLines([failed(grund), ok([done('z-aaaaa-bbbbb', 'Grundkurs')])]), []);
  // Ein anderer Befehl behebt es nicht.
  const other = {...ok([]), command: JSON.stringify({target: 'beispiel:ansicht', input: {}})};
  assert.deepEqual(openLines([failed(grund), other]), [grund]);
  // Ein Schritt, der noch läuft oder dessen Ausgabe abgeschnitten ist, bricht nichts.
  assert.deepEqual(openLines([{tool: PROJECT_TOOL, command: command({}), status: 'started'}, {...ok([]), output: '{"beispiel:'}]), []);
});

test('other tools never appear in the project note and their failures are unchanged', () => {
  const box = withDocument(() => stepProblemsElement(
    [{tool: 'manage_calendar', exit_code: 1, output: 'Verbinde zuerst einen Kalender.'}, failed('Der Betrieb fehlt.')]));
  // One note with both reasons and one next step, never two cards.
  assert.equal(box.children.length, 1);
  const [project, calendar] = box.children[0].children;
  assert.match(project.text, /Nicht alles ist eingetragen.*Der Betrieb fehlt\./);
  assert.match(calendar.text, /Kalender/);
  assert.equal(box.children[0].children.filter(child => /myai-step-problem-next/.test(child.className || '')).length, 1);
});

test('a saved project step says what the command said, a group counts its steps', () => {
  assert.equal(stepSummary(ok([], '„Werkstatt“: 5 Werte eingetragen, 5 davon bitte vergleichen.')),
    '„Werkstatt“: 5 Werte eingetragen, 5 davon bitte vergleichen.');
  assert.equal(stepSummary(failed('Grund')), 'Projekt aktualisiert');
  assert.equal(stepTitle([ok([]), ok([]), failed('x')]), 'Projekt aktualisiert (3 Schritte)');
  assert.match(projectHeaderHtml([failed('a'), failed('b')], {pending: false}), /hat nicht geklappt/);
  assert.match(projectHeaderHtml([failed('a'), ok([])], {pending: false}), /Projekt aktualisiert \(2 Schritte\)/);
});
