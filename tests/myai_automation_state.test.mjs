import { readFileSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {
  blocked, cityOf, datesLabel, deviceLine, filterChoices, groupOf, historyLine, lastRun, mailKey, nextDates, noticeWords, pageParts,
  pauseWords, siteChoice, siteLabel, siteScopeWords, solutionOf, stillChosen,
} from '../myai/web/js/myaiAutomationState.js';
import { budgetWords, quietWords, typedAmount } from '../myai/web/js/myaiAutomationsLimits.js';
import { checkRows, modelLine, monthLine, planOf, sentence, suggestions, watchPlan } from '../myai/web/js/myaiAutomationsPlan.js';

test('the card says how the last run ended, from its state and not from its text', () => {
  const words = {
    succeeded: 'Erledigt', partial: 'Teilweise erledigt', failed: 'Fehlgeschlagen', skipped: 'Ausgelassen',
    needs_user: 'Braucht dich', cancelled: 'Abgebrochen', interrupted: 'Unterbrochen', outcome_unclear: 'Ergebnis unklar',
  };
  for (const [state, word] of Object.entries(words)) assert.equal(lastRun({last_state: state, last_result: 'Erledigt'}).word, word);
  // Every end the server knows has its word.
  const states = readFileSync(new URL('../myai/run_states.py', import.meta.url), 'utf8');
  const ended = states.match(/^ENDED = \(([^)]+)\)/m)[1].split(',').map(name => name.trim());
  for (const name of ended) assert.ok(words[states.match(new RegExp(`^${name} = '(\\w+)'`, 'm'))[1]], name);
  assert.deepEqual(lastRun({last_state: 'failed', last_result: 'Fehler: Bitte zuerst ein Chatmodell einrichten.'}),
    {word: 'Fehlgeschlagen', why: 'Bitte zuerst ein Chatmodell einrichten.', tone: 'trouble'});
  assert.equal(lastRun({last_state: 'skipped', last_result: 'Ausgelassen: Alle Automationen waren angehalten.'}).why, 'Alle Automationen waren angehalten.');
  assert.equal(lastRun({last_state: 'succeeded', last_result: 'Erledigt'}).why, '');
  assert.equal(lastRun({last_state: 'succeeded', last_result: 'Nichts Neues'}).why, 'Nichts Neues');
  assert.equal(lastRun({last_state: 'partial', last_result: '3 von 4 Quellen geprüft.'}).tone, 'look');
  assert.equal(lastRun({last_state: null, last_result: 'Fehler: alt'}), null);
});

test('the pause claims only what is so on this device', () => {
  assert.equal(pauseWords(false)[0], 'Alles ist angehalten.');
  const [here, others] = pauseWords(true);
  assert.match(here, /^Hier /);
  assert.match(others, /folgen beim nächsten Verbinden/);
});

test('a time zone reads as its city', () => {
  assert.equal(cityOf('America/New_York'), 'New York');
  assert.equal(cityOf('UTC'), 'UTC');
});

test('a part that fails keeps its last known state and is named; what is not offered is no failure', async () => {
  const answers = {};
  const parts = pageParts(async url => {
    if (answers[url] === 'offline') throw new TypeError('offline');
    return typeof answers[url] === 'number' ? new Response('', {status: answers[url]}) : new Response(JSON.stringify(answers[url]));
  });
  const read = async () => {
    parts.begin();
    return Promise.all([parts.read('Mailregeln', '/rules', {rules: []}), parts.read('Abwesenheit', '/away', {away: []})]);
  };
  Object.assign(answers, {'/rules': {rules: [1]}, '/away': 404});
  assert.deepEqual(await read(), [{rules: [1]}, {away: []}]);
  assert.equal(parts.missing(), '');
  Object.assign(answers, {'/rules': 500, '/away': 'offline'});
  assert.deepEqual(await read(), [{rules: [1]}, {away: []}]);
  assert.equal(parts.missing(), 'Mailregeln und Abwesenheit konnten nicht geladen werden. Du siehst den letzten bekannten Stand.');
  Object.assign(answers, {'/rules': {rules: []}, '/away': 'offline'});
  assert.deepEqual((await read())[0], {rules: []});
  assert.equal(parts.missing(), 'Abwesenheit konnte nicht geladen werden.');
});

test('sent mails that load late do not bring back a mail the person took out', () => {
  const kept = {account: 'a', id: '1', subject: 'Angebot'}, other = {account: 'a', id: '2', subject: 'Frage'};
  assert.equal(stillChosen('', [other, kept]), null);
  assert.equal(stillChosen(mailKey(other), [other, kept]), other);
  // Too old for the list: the follow-up still waits for it as long as nobody chose otherwise.
  assert.equal(stillChosen(mailKey(kept), [other, kept]), kept);
  assert.equal(stillChosen(mailKey(kept), [other, null]), null);
});

test('every card is in one group, by its typed state', () => {
  assert.equal(groupOf({on: true}), 'active');
  assert.equal(groupOf({on: true, lastState: 'partial'}), 'active');
  assert.equal(groupOf({on: true, lastState: 'skipped'}), 'active');
  for (const lastState of ['needs_user', 'failed', 'outcome_unclear']) {
    assert.equal(groupOf({on: true, lastState}), 'needs');
    // A one-time task that failed must not look done; one that is switched off does not call.
    assert.equal(groupOf({over: true, lastState}), 'needs');
    assert.equal(groupOf({on: false, lastState}), 'paused');
    assert.equal(groupOf({on: true, lastState, running: true}), 'active');
  }
  assert.equal(groupOf({on: true, blocked: true}), 'needs');
  assert.equal(groupOf({over: true, blocked: true, lastState: 'succeeded'}), 'done');
  assert.equal(blocked({problems: [{blocks: false}]}), false);
  assert.equal(blocked({problems: [{blocks: false}, {blocks: true}]}), true);
  assert.equal(blocked({}), false);
});

test('the choices above the list name only groups with cards and count each card once', () => {
  assert.deepEqual(filterChoices(['active', 'active'], 'active'), {chosen: 'all', choices: []});
  assert.deepEqual(filterChoices([], 'all'), {chosen: 'all', choices: []});
  const {chosen, choices} = filterChoices(['active', 'paused', 'active', 'needs'], 'paused');
  assert.equal(chosen, 'paused');
  assert.deepEqual(choices.map(({label, count}) => `${label} ${count}`), ['Alle 4', 'Braucht dich 1', 'Aktiv 2', 'Angehalten 1']);
  assert.equal(filterChoices(['active', 'needs'], 'paused').chosen, 'all', 'an emptied group leads back to all');
});

test('the next times read as the automation clock shows them, wherever this device is', () => {
  const runs = ['2026-12-22T08:00:00+01:00', '2026-12-31T08:00:00-05:00', '2027-01-01T08:00:00+09:00'];
  assert.equal(nextDates(runs, 2026), 'Di 22.12., 08:00 · Do 31.12., 08:00 · Fr 01.01.2027, 08:00');
  assert.equal(nextDates([]), '');
  assert.equal(datesLabel(runs), 'Nächste Termine');
  assert.equal(datesLabel(runs.slice(1, 2)), 'Nächster Termin');
});

test('the end of the month and the working days read plainly', () => {
  const plan = {kind: 'task', repeat: 'monthly', time: '08:00', research: 'off'};
  assert.match(sentence({...plan, month_rule: 'last', month_day: 0}, 'MyAI'), /^Jeden Monat am letzten Tag um 08:00: /);
  assert.match(sentence({...plan, month_rule: 'last_workday'}, 'MyAI'), /^Jeden Monat am letzten Arbeitstag um 08:00: /);
  assert.match(sentence({...plan, month_rule: '', month_day: 5}, 'MyAI'), /^Jeden Monat am 5\. um 08:00: /);
});

test('the check says what would be read, with what and when', () => {
  const found = {next_runs: ['2026-12-22T08:00:00+01:00'], places: [{name: 'heise.de', open: true}, {name: 'Mails', open: false}],
    personal: ['deine Erinnerungen'], model: {label: 'OpenAI', model: 'gpt-4o'}, persona: 'Kurz und knapp', problems: []};
  const rows = Object.fromEntries(checkRows(found));
  assert.equal(rows['Sieht nach'], 'heise.de · Mails – geht gerade nicht');
  assert.equal(rows['Nutzt auch'], 'deine Erinnerungen');
  assert.ok(rows['Nächster Termin'] && rows.Modell.startsWith('OpenAI · ') && rows['Persönlichkeit'] === 'Kurz und knapp');
  const bare = Object.fromEntries(checkRows({next_runs: [], places: [], personal: [], model: null, persona: '', problems: []}));
  assert.deepEqual(bare, {'Nächste Termine': 'Keiner mehr', 'Sieht nach': 'Nirgends, antwortet aus eigenem Wissen'});
  assert.equal(modelLine({error: 'Bitte zuerst ein Chatmodell einrichten.'}), '');
});

test('„Verlauf“ says in plain words what each run brought', () => {
  const run = {started_at: '2026-12-21T07:00:00+00:00', state: 'succeeded', outcome: 'result', result: 'Erledigt', trigger: 'due', checked: 0, planned: 0};
  const line = values => historyLine({...run, ...values}, 'Europe/Berlin');
  assert.match(line({}).when, /^Mo.*21\.12\..*08:00$/);
  assert.deepEqual([line({}).word, line({}).why], ['Erledigt', '']);
  assert.equal(line({checked: 2, planned: 2, trigger: 'manual'}).why, '2 Quellen geprüft · von dir gestartet');
  assert.equal(line({state: 'failed', result: 'Fehler: Zu lange gelaufen.', trigger: 'manual'}).why, 'Zu lange gelaufen · von dir gestartet');
  assert.equal(line({result: 'Erledigt, im Dokument „Preise“'}).why, 'im Dokument „Preise“');
  assert.deepEqual([line({outcome: 'nothing', result: 'Nichts Neues'}).word, line({outcome: 'nothing', result: 'Nichts Neues'}).why], ['Nichts Neues', '']);
  const gap = line({state: 'partial', result: '1 von 2 Quellen geprüft. Nicht geprüft: Mails.', checked: 1, planned: 2});
  assert.deepEqual([gap.word, gap.why, gap.tone], ['Teilweise erledigt', '1 von 2 Quellen geprüft. Nicht geprüft: Mails.', 'look']);
  assert.deepEqual([line({state: 'running', step: 'asking'}).word, line({state: 'running', step: 'asking'}).why], ['Läuft gerade', 'arbeitet am Ergebnis']);
  assert.equal(line({state: 'queued', started_at: null, created_at: run.started_at}).word, 'Wartet');
  // No word of the code reaches the person.
  for (const state of ['succeeded', 'partial', 'failed', 'skipped', 'needs_user', 'cancelled', 'interrupted', 'outcome_unclear', 'running', 'queued']) {
    assert.doesNotMatch(Object.values(line({state, step: 'delivering'})).slice(1, 3).join(' '), /[a-z]_|succeed|failed|deliver/);
  }
});

test('a card offers the one button that solves its problem', () => {
  const web = {about: 'web', solution: 'search', blocks: false};
  const mail = {about: 'mail', solution: 'rights', blocks: true};
  assert.deepEqual(solutionOf({problems: [web, mail]}), ['rights', 'Rechte prüfen']);
  assert.deepEqual(solutionOf({problems: [web]}), ['search', 'Websuche einrichten']);
  assert.equal(solutionOf({problems: [{about: 'documents', solution: null, blocks: true}]}), null);
  assert.equal(solutionOf({problems: [mail], running: true}), null);
  // A question asked in the middle of the work waits in the chat; a run that never began has none there.
  const asked = {problems: [], session_id: 'chat', last_state: 'needs_user', last_outcome: 'result'};
  assert.deepEqual(solutionOf(asked), ['chat', 'Im Chat antworten']);
  assert.equal(solutionOf({...asked, last_outcome: ''}), null);
  assert.deepEqual(solutionOf({...asked, last_state: 'outcome_unclear'}), ['chat', 'Im Chat nachsehen']);
  // Stopped by the cap: a one-time task is over, so only its end can say it; otherwise the problem itself does.
  assert.deepEqual(solutionOf({...asked, last_outcome: 'budget', done: true}), ['budget', 'Grenze anpassen']);
  assert.equal(solutionOf({...asked, last_outcome: 'budget', done: false}), null);
  // Every word the server may send has its button.
  const server = readFileSync(new URL('../myai/schedules.py', import.meta.url), 'utf8').match(/def _solution\([\s\S]*?\ndef /)[0];
  for (const word of ['edit_model', 'model', 'budget', 'rights', 'search', 'persona', 'mail']) {
    assert.ok(server.includes(word) && solutionOf({problems: [{solution: word}]}), word);
  }
});

test('a month: how often, what it will probably cost, and what it has cost so far', () => {
  assert.equal(monthLine({kind: 'task', month_runs: 30, cost_month: null}), 'Läuft etwa 30-mal im Monat, bisher diesen Monat ohne Kosten.');
  assert.equal(monthLine({kind: 'task', month_runs: 1, cost_month: {answers: 2}}), 'Läuft einmal im Monat.');
  assert.equal(monthLine({kind: 'task', month_runs: null}), '');
  assert.equal(monthLine({kind: 'reply_check', month_runs: null}), '');
  const rows = month => Object.fromEntries(checkRows({next_runs: [], places: [], personal: [], model: null, persona: '', problems: [], month}));
  const month = {runs: 30, free: false, least: 1.2, most: 1.2, spent: null};
  assert.equal(rows(month)['Im Monat'], 'etwa 30-mal, zusammen etwa 1,20 $ (Schätzung)');
  assert.equal(rows({...month, least: 0})['Im Monat'], 'etwa 30-mal, zusammen von nichts bis etwa 1,20 $ (Schätzung)');
  assert.equal(rows({...month, least: null, most: null})['Im Monat'], 'etwa 30-mal, Kosten vorher nicht bekannt');
  assert.equal(rows({...month, runs: null, free: true})['Kosten'], 'kostenlos');
  assert.equal(rows({...month, spent: {answers: 4, unknown: 1, usd: 0.12}})['Bisher diesen Monat'], 'etwa 12 Cent; bei 1 von 4 Anfragen: Anbieter nennt keinen Preis');
  assert.equal(rows({...month, spent: {answers: 4, unknown: 4, usd: 0}})['Bisher diesen Monat'], 'Anbieter nennt keinen Preis');
});

test('one click makes a result shorter or a run rarer, and nothing else', () => {
  const item = {id: 'x', active: true, title: 'Preise', kind: 'task', request: 'Neues?', repeat: 'daily', weekdays: [], date: null,
    time: '08:00', timezone: 'Europe/Berlin', style: '', every_hours: 0, end_time: '', month_day: 0, month_rule: ''};
  const offered = values => suggestions({...item, ...values}).map(change => change.label);
  assert.deepEqual(offered({}), ['Kürzer fassen', 'Weniger häufig: einmal in der Woche']);
  assert.deepEqual(offered({repeat: 'monthly', style: 'short'}), []);
  assert.deepEqual(offered({repeat: 'weekly', weekdays: ['di'], style: 'headlines'}), []);
  assert.deepEqual(offered({kind: 'reply_check'}), []);
  assert.deepEqual(offered({repeat: 'once', style: 'table'}), ['Kürzer fassen']);
  const [short, weekly] = suggestions(item);
  assert.deepEqual(short.plan, {...planOf(item), style: 'short'});
  assert.deepEqual(weekly.plan, {...planOf(item), repeat: 'weekly', weekdays: ['mo']});
  assert.equal(weekly.said, 'Läuft ab jetzt jeden Montag um 08:00.');
  const hourly = {...item, repeat: 'hourly', every_hours: 2, end_time: '20:00', weekdays: ['mo', 'di']};
  const daily = suggestions(hourly)[1].plan;
  assert.deepEqual([daily.repeat, daily.weekdays, daily.every_hours, daily.end_time], ['weekly', ['mo', 'di'], 0, '']);
  assert.equal(suggestions({...hourly, weekdays: []})[1].plan.repeat, 'daily');
  assert.equal('id' in planOf(item) || 'active' in planOf(item), false);
});

test('the cap and the quiet hours in plain words', () => {
  assert.deepEqual(['5', '2,50', ' 3.5 $ ', ''].map(typedAmount), [5, 2.5, 3.5, null]);
  for (const bad of ['-1', 'viel', '1.000,50', '1,234']) assert.ok(Number.isNaN(typedAmount(bad)), bad);
  assert.equal(budgetWords({limit: null}), 'keine');
  assert.equal(budgetWords({limit: 5, spent: 1.2, unknown: 0, reached: false}), 'höchstens 5,00 $ im Monat, bisher etwa 1,20 $.');
  assert.match(budgetWords({limit: 0, spent: 0, unknown: 2, reached: true}), /^höchstens 0 Cent im Monat, bisher nichts ausgegeben\. Die Grenze ist erreicht\. Bei 2 Anfragen nennt/);
  assert.equal(quietWords({start: null}), 'aus');
  assert.equal(quietWords({start: '22:00', end: '07:00', timezone: 'Europe/Berlin'}, 'Europe/Berlin'), '22:00 bis 07:00 Uhr');
  assert.equal(quietWords({start: '22:00', end: '07:00', timezone: 'Europe/Berlin'}, 'America/New_York'), '22:00 bis 07:00 Uhr (Zeit in Berlin)');
});

test('one sentence says where automations run and what happens while that device is off', () => {
  assert.match(deviceLine(null, 'MyAI'), /^Läuft auf diesem Computer, solange MyAI offen ist, auch bei gesperrtem Bildschirm\. Ist MyAI zu oder der Computer aus, kommt der Lauf beim nächsten Start einmal\.$/);
  assert.match(deviceLine({enabled: true}, 'MyAI'), /auch ohne offenes Fenster.*Ist der Computer aus/);
  assert.match(deviceLine({enabled: true, protected: true}, 'Mia'), /solange Mia geöffnet und entsperrt ist/);
  assert.match(deviceLine(null, 'MyAI', true), /^Läuft auf diesem Handy/);
});

test('„Mitteilung testen“ says what came of it, and how to let notices through', () => {
  assert.match(noticeWords({shown: true, quiet: false}, 'MyAI'), /^Mitteilung geschickt\. Nicht gesehen\? Dann erlaube Mitteilungen für MyAI/);
  assert.match(noticeWords({shown: null, quiet: true}, 'MyAI'), /unklar.*Gerade ist Ruhezeit/);
  assert.match(noticeWords({shown: false}, 'MyAI'), /kann MyAI keine Mitteilungen zeigen/);
  assert.match(noticeWords(null, 'MyAI'), /Bitte noch einmal/);
});

test('only when important, one mailbox and a look back over the weekend read plainly', () => {
  const base = {kind: 'task', repeat: 'weekly', weekdays: ['mo', 'di', 'mi', 'do', 'fr'], time: '07:30', research: 'off', sources: ['mail']};
  const said = sentence({...base, notify: 'important', important: 'eine Frist', mailbox_label: 'Arbeit'}, 'MyAI');
  assert.match(said, /liest deine Mails im Postfach „Arbeit“/);
  assert.match(said, /Montags schaut es bis Freitag zurück\./);
  assert.match(said, /nur eine Mitteilung, wenn etwas Wichtiges dabei ist \(eine Frist\)\.$/);
  assert.doesNotMatch(sentence({...base, repeat: 'daily', weekdays: []}, 'MyAI'), /zurück/);
  assert.match(sentence({kind: 'reply_check', sender: 'a@b.de', date: '2026-12-24', mailbox_label: 'Privat'}, 'MyAI'), /prüft MyAI im Postfach „Privat“, ob/);
  assert.equal(historyLine({state: 'succeeded', outcome: 'nothing', result: 'Nichts Wichtiges', created_at: '2026-12-21T07:30:00Z'}).word, 'Nichts Wichtiges');
  assert.deepEqual(solutionOf({problems: [{solution: 'edit_document', blocks: false}]}), ['edit_document', 'Dokument wählen']);
});

test('an undo sends the automation back with its document and the mail it waits for', () => {
  const plan = planOf({kind: 'task', output: 'append', document_id: 'd1', mailbox_id: 'mail-1', important: '', title: 'x'});
  assert.equal(plan.document, 'd1');
  assert.equal(plan.mailbox_id, 'mail-1');
  assert.equal(planOf({kind: 'task', output: 'chat', document_id: 'd1'}).document, '');
  assert.equal(planOf({kind: 'task', output: 'replace'}).document, 'new');
  const reply = planOf({kind: 'reply_check', sender: 'a@b.de', mail: {account: 'mail-1', id: 's1', subject: 'Angebot'}});
  assert.deepEqual([reply.sender, reply.mail_account, reply.mail_id], ['a@b.de', 'mail-1', 's1']);
});

test('an address offers the one page or the whole website and says what is really enforced (B16)', () => {
  const choice = siteChoice('https://www.Example.org/preise');
  assert.deepEqual(choice, {page: 'https://www.example.org/preise', site: 'example.org', shown: 'www.example.org/preise', root: false});
  assert.deepEqual(siteChoice('example.org/preise/'), {page: 'https://example.org/preise/', site: 'example.org', shown: 'example.org/preise', root: false});
  assert.equal(siteChoice('http://shop.de:8080/a?b=1').site, 'shop.de');
  // A root address with „https://“ is read as the start page only, so it is a choice too; without it, it is the website.
  assert.deepEqual(siteChoice('https://example.org/'), {page: 'https://example.org/', site: 'example.org', shown: 'example.org', root: true});
  assert.equal(siteChoice('https://example.org').root, true);
  for (const value of ['example.org', 'example.org/', 'preise', '', null, 'a b/c']) assert.equal(siteChoice(value), null, String(value));
  // A page entry still lets MyAI open everything below it and subdomains; the line must not claim „nur diese Seite“.
  assert.equal(siteScopeWords(choice, false),
    'Geprüft wird die Seite www.example.org/preise; MyAI darf auch alles darunter und Unteradressen wie shop.example.org öffnen');
  assert.equal(siteScopeWords(choice, true), 'Geprüft werden alle Seiten auf example.org und seinen Unteradressen, nicht nur www.example.org/preise');
  const root = siteChoice('https://example.org/');
  assert.equal(siteScopeWords(root, false),
    'Geprüft wird die Startseite example.org; MyAI darf auch die ganze Website und Unteradressen wie shop.example.org öffnen');
  assert.equal(siteScopeWords(root, true), 'Geprüft werden alle Seiten auf example.org und seinen Unteradressen');
  assert.equal(siteScopeWords(null, true), '');
  assert.deepEqual(siteLabel('https://example.org/preise'), {shown: 'example.org/preise', scope: 'Seite geprüft, darunter erlaubt'});
  assert.deepEqual(siteLabel('https://example.org/'), {shown: 'example.org', scope: 'Startseite geprüft, ganze Website erlaubt'});
  assert.deepEqual(siteLabel('example.org/preise'), {shown: 'example.org/preise', scope: 'diese Seite und darunter'});
  assert.deepEqual(siteLabel('example.org'), {shown: 'example.org', scope: 'ganze Website'});
});

test('„Auf Änderungen achten“ fills the form from a title and a wish, never more (B20)', () => {
  const plan = watchPlan({kind: 'document', title: 'Angebot\n„Müller“', instruction: 'Achte auf Preise.', text: 'Geheim'});
  assert.equal(plan.title, '„Angebot Müller“ prüfen');
  assert.equal(plan.request, 'Was ist im Dokument „Angebot Müller“ neu oder hat sich geändert? Nenne nur Neues.');
  assert.deepEqual([plan.sources, plan.research, plan.sites, plan.instruction], [['documents'], 'off', [], 'Achte auf Preise.']);
  assert.ok(!JSON.stringify(plan).includes('Geheim') && !('id' in plan) && plan.only_new && plan.notify === 'new');
  assert.deepEqual(watchPlan({kind: 'project', title: 'Umzug'}).sources, ['documents', 'calendar']);
  const site = watchPlan({kind: 'site', title: 'Preise', sites: ['example.org/preise', 'kein text', 5]});
  assert.deepEqual([site.sites, site.research, site.scope], [['example.org/preise'], 'web', 'sites']);
  assert.equal(watchPlan({kind: 'mail', title: 'Rechnung', mailbox_id: 'mail-1'}).mailbox_id, 'mail-1');
  for (const detail of [null, {}, {kind: 'toString'}, {kind: 'site', sites: []}]) assert.equal(watchPlan(detail), null);
});
