import test from 'node:test';
import assert from 'node:assert/strict';
import { rightRows, rightsSummary, savePersonaRight } from '../myai/web/js/myaiPersonaRights.js';
import { stepProblem } from '../myai/web/js/myaiToolSteps.js';

const data = {
  areas: [
    {area: 'calendar', label: 'Termine im lokalen Kalender anlegen, ändern und löschen', choices: ['same', 'read', 'no'], myai: 'yes'},
    {area: 'web', label: 'Im Web suchen und Seiten lesen', choices: ['same', 'no'], myai: 'no'},
    {area: 'mail', label: 'Mails und Kontakte lesen, Antworten vorbereiten, Kontakte anlegen', choices: ['same', 'read', 'no'], myai: 'yes'},
  ],
  choices: {same: 'Wie MyAI', read: 'Nur lesen', no: 'Gar nicht'},
  rights: {'user-pruefer': {mail: 'no'}},
};

test('each area shows its own choices in the words of the settings; unset means wie MyAI', () => {
  const rows = rightRows(data, 'user-pruefer');
  assert.deepEqual(rows.map(row => [row.area, row.value, row.myaiCannot]),
    [['calendar', 'same', false], ['web', 'same', true], ['mail', 'no', false]]);
  assert.deepEqual(rows[1].choices, [{value: 'same', label: 'Wie MyAI'}, {value: 'no', label: 'Gar nicht'}]);
  assert.equal(rightRows(data, 'user-neu').every(row => row.value === 'same'), true);
});

test('the summary says how many areas are restricted', () => {
  assert.equal(rightsSummary(data, 'user-pruefer'), '1 Bereich eingeschränkt');
  assert.equal(rightsSummary({rights: {x: {mail: 'no', web: 'no'}}}, 'x'), '2 Bereiche eingeschränkt');
  assert.equal(rightsSummary(data, 'user-neu'), 'Wie MyAI');
});

test('saving sends one area and reports the server reason', async () => {
  const calls = [];
  const ok = async (url, options) => { calls.push([url, options.method, options.body]); return {ok: true, json: async () => ({rights: {mail: 'no'}})}; };
  assert.deepEqual(await savePersonaRight('user-pruefer', 'mail', 'no', ok), {mail: 'no'});
  assert.deepEqual(calls, [['/api/myai/assistant/persona/rights', 'PUT', '{"template_id":"user-pruefer","area":"mail","value":"no"}']]);
  const gone = async () => ({ok: false, json: async () => ({detail: 'Diese Persönlichkeit gibt es nicht mehr.'})});
  await assert.rejects(savePersonaRight('user-x', 'mail', 'no', gone), /gibt es nicht mehr/);
});

test('a refused step shows the sentence of the personality, not the instruction to the model', () => {
  const said = 'Prüfer darf keine Termine lesen oder ändern. Ändern unter Wissen und Verhalten → Persönlichkeit.';
  const problem = stepProblem({tool: 'manage_calendar', exit_code: 1, output: `${said} Nichts ausgeführt. Sag der Person genau diesen Satz.`});
  assert.equal(problem.reason, said);
  assert.deepEqual(problem.setting, {target: 'personas', label: 'Persönlichkeiten öffnen'});
  assert.equal(stepProblem({tool: 'manage_calendar', exit_code: 1, output: 'Kalender nicht erreichbar.'}).setting, null);
});
