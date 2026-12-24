import test from 'node:test';
import assert from 'node:assert/strict';
import {collectable, literatureCollector, takenText} from '../myai/web/js/myaiChatLiteratureCollect.js';
import {mountLiteratureCards} from '../myai/web/js/myaiChatLiteratureCards.js';
import {mountLiteratureReview} from '../myai/web/js/myaiChatLiteratureReview.js';
import {
  TOOLS_FROM, authorsText, citedText, fitText, filterWorks, literatureSection, sortWorks,
} from '../myai/web/js/myaiProjectLiterature.js';
import {FakeElement, allTexts, findByText, tick} from './support/fakeDom.mjs';

// The page stand-in of the other card tests, with the attribute queries the collection uses (``[data-x]``,
// ``[data-x="value"]``) on top.
class Element extends FakeElement {
  focus() { Element.focused = this; }
  querySelectorAll(selector) {
    const match = /^\[data-([a-z-]+)(?:="([^"]*)")?\]$/.exec(selector);
    if (!match) return super.querySelectorAll(selector);
    const key = match[1].replace(/-([a-z])/g, (_, letter) => letter.toUpperCase());
    const found = [];
    const walk = node => {
      for (const child of node.children) {
        if (key in child.dataset && (match[2] === undefined || child.dataset[key] === match[2])) found.push(child);
        walk(child);
      }
    };
    walk(this);
    return found;
  }
  querySelector(selector) { return this.querySelectorAll(selector)[0] || null; }
}

// ``routes``: [method, path start, answer or (body, url) => answer]; an answer {status, detail} is a refusal.
async function withPage(routes, run) {
  const old = {document: globalThis.document, fetch: globalThis.fetch, window: globalThis.window};
  const calls = [];
  globalThis.document = {createElement: tag => new Element(tag)};
  globalThis.window = {setTimeout: () => 0, dispatchEvent: event => { calls.push(['event', event.type, event.detail]); }};
  globalThis.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    const body = options.body ? JSON.parse(options.body) : null;
    calls.push([method, url, body]);
    const route = routes.find(([verb, start]) => verb === method && url.startsWith(start));
    const answer = typeof route?.[2] === 'function' ? route[2](body, url) : route?.[2];
    const status = answer?.status || (route ? 200 : 404);
    return {ok: status < 400, status, json: async () => (status < 400 ? answer : {detail: answer?.detail})};
  };
  try { return await run(calls); } finally { Object.assign(globalThis, old); }
}

const sent = calls => calls.filter(([method]) => method !== 'GET' && method !== 'event');
const work = (n, extra = {}) => ({
  id: `W${n}`, title: `Synthetic work ${n}`, authors: 'Beispiel et al.', year: 2020 + n, journal: 'Journal of Synthetic Studies',
  cited_by: 10 * n, doi: `https://doi.org/10.5555/synthetic.${n}`, url: `https://doi.org/10.5555/synthetic.${n}`,
  free_url: null, preprint: false, note: 3, ...extra,
});
const chatState = (project, ids = []) => ['GET', '/api/projects/literature/chat', {project, ids}];
const added = (name, ids, extra = {}) => ({project: {id: 'p1', name}, added: ids.length, already: 0, without_abstract: 0,
  total: ids.length, ids, ...extra});
const FASTEN = {id: 'p1', name: 'Fasten'};

test('the sentence after taking works in says how many, which were there already and what is missing', () => {
  const project = {id: 'p1', name: 'Fasten'};
  assert.equal(takenText({project, added: 3, already: 1, without_abstract: 0}),
    '3 Arbeiten in „Fasten“ aufgenommen, 1 war schon da. Du findest sie im Reiter „Projekt“ unter „Literatur“.');
  assert.equal(takenText({project, added: 1, already: 2, without_abstract: 1}, {where: false}),
    '1 Arbeit in „Fasten“ aufgenommen, 2 waren schon da. Die Zusammenfassung fehlt.');
  assert.match(takenText({project, added: 5, already: 0, without_abstract: 2}), /^5 Arbeiten in „Fasten“ aufgenommen\. Bei 2 fehlt die Zusammenfassung\./);
  assert.match(takenText({project, added: 5, already: 0, without_abstract: 1}), /Bei einer fehlt die Zusammenfassung\./);
  assert.equal(takenText({project, added: 0, already: 1}), 'Diese Arbeit ist schon in der Sammlung von „Fasten“.');
  assert.equal(takenText({project, added: 0, already: 4}), 'Alle 4 Arbeiten sind schon in der Sammlung von „Fasten“.');
  assert.match(takenText({project, added: 1, already: 0}, {moved: true}), /Dieser Chat liegt jetzt in dem Projekt\.$/);
  assert.match(takenText({project, added: 1, already: 0}, {moved: false}), /Der Chat ließ sich nicht in das Projekt legen\./);
});

test('only works the server can find again by their id are offered, each once', () => {
  assert.deepEqual(collectable([work(1), work(1), {title: 'ohne Kennung'}, {id: 'W2'}, {id: '../x', title: 'x'}, null, work(3)])
    .map(item => item.id), ['W1', 'W3']);
  assert.deepEqual(collectable('kaputt'), []);
});

test('„Ins Projekt übernehmen“ sends only which works of which answer and says what happened', async () => {
  await withPage([chatState(FASTEN, ['W2']), ['POST', '/api/projects/p1/literature', added('Fasten', ['W1', 'W2', 'W3'], {added: 2, already: 1})]],
    async calls => {
      const wrap = new Element('div');
      const collect = literatureCollector({sessionId: 'chat-all', messageId: 'answer-1', isActive: () => true});
      mountLiteratureReview(wrap, {id: 'answer-1', metadata: {tool_events: [{chat_cards: {
        kind: 'literature_review', id: 'r1', state: 'done', works: [work(1), work(2), work(3)]}}]}},
      {start: async () => true, isActive: () => true, collect});
      const [box] = wrap.children;
      assert.equal(box.hidden, true, 'nothing is offered before the server said what the project holds');
      await tick();
      assert.equal(box.hidden, false);
      assert.ok(findByText(box, '1 von 3 ist schon in der Sammlung von „Fasten“.'));
      await findByText(box, 'Ins Projekt übernehmen').click();
      assert.deepEqual(sent(calls), [['POST', '/api/projects/p1/literature', {session_id: 'chat-all', message_id: 'answer-1', works: 'all'}]]);
      assert.ok(findByText(box, '2 Arbeiten in „Fasten“ aufgenommen, 1 war schon da. Du findest sie im Reiter „Projekt“ unter „Literatur“.'));
      assert.ok(findByText(box, '✓ Alle 3 Arbeiten sind in der Sammlung von „Fasten“.'));
      assert.equal(box.querySelector('.myai-chat-card-actions').hidden, true, 'nothing left to take in');
      assert.ok(calls.some(([kind, name]) => kind === 'event' && name === 'myai:literature-changed'), 'an open tab „Projekt“ hears of it');
    });
});

test('a chat without a project asks for one first; the chat moves only after the works are in', async () => {
  await withPage([chatState(null), ['POST', '/api/projects/p9/literature', {...added('Neu', ['W1']), project: {id: 'p9', name: 'Neu'}}]],
    async calls => {
      const steps = [];
      let answer = null;
      const collect = literatureCollector({sessionId: 'chat-loose', messageId: 'answer-2', isActive: () => true,
        pick: async () => { steps.push('pick'); return answer; },
        move: async (session, name) => { steps.push(['move', session, name, sent(calls).length]); return true; }});
      const box = collect.section([work(1)]);
      await tick();
      await findByText(box, 'Ins Projekt übernehmen').click();
      assert.deepEqual(steps, ['pick']);
      assert.deepEqual(sent(calls), [], 'closing the question takes nothing in and moves nothing');
      answer = 'p9';
      await findByText(box, 'Ins Projekt übernehmen').click();
      assert.deepEqual(steps.at(-1), ['move', 'chat-loose', 'Neu', 1], 'moved after the works were stored');
      // The chat is drawn anew after the move: the sentence waits for the new block of this answer.
      const again = literatureCollector({sessionId: 'chat-loose', messageId: 'answer-2', isActive: () => true}).section([work(1)]);
      assert.ok(findByText(again, '1 Arbeit in „Neu“ aufgenommen. Du findest sie im Reiter „Projekt“ unter „Literatur“. Dieser Chat liegt jetzt in dem Projekt.'));
      const third = literatureCollector({sessionId: 'chat-loose', messageId: 'answer-2', isActive: () => true}).section([work(1)]);
      assert.equal(allTexts(third).some(text => text.includes('aufgenommen')), false, 'said once');
    });
});

test('„Einzelne auswählen“ takes exactly the ticked works; what is in the collection already cannot be ticked', async () => {
  await withPage([chatState(FASTEN, ['W2']), ['POST', '/api/projects/p1/literature', body => added('Fasten', ['W2', ...body.works])]],
    async calls => {
      const box = literatureCollector({sessionId: 'chat-some', messageId: 'answer-3', isActive: () => true})
        .section([work(1), work(2), work(3, {title: '<b>Fett</b>'})]);
      await tick();
      findByText(box, 'Einzelne auswählen').click();
      const rows = box.querySelectorAll('.myai-literature-pick-row');
      assert.equal(rows.length, 3);
      const checks = rows.map(row => row.children[0]);
      assert.deepEqual(checks.map(check => [check.checked, check.disabled]), [[false, false], [true, true], [false, false]]);
      assert.ok(findByText(rows[1], 'schon in der Sammlung'));
      assert.ok(findByText(rows[2], '<b>Fett</b>'), 'a title is only ever text');
      const go = findByText(box, 'Ausgewählte übernehmen');
      assert.equal(go.disabled, true, 'nothing ticked, nothing to take');
      checks[2].checked = true;
      checks[2].listeners.change();
      assert.equal(go.disabled, false);
      await go.click();
      assert.deepEqual(sent(calls)[0][2], {session_id: 'chat-some', message_id: 'answer-3', works: ['W3']});
      assert.equal(box.querySelector('.myai-literature-pick').hidden, true);
      assert.ok(findByText(box, '2 von 3 sind schon in der Sammlung von „Fasten“.'));
    });
});

test('„Zur Sammlung“ at a found work turns into „✓ In der Sammlung“; a full collection says so and takes nothing', async () => {
  const full = 'In der Literatursammlung dieses Projekts ist nur noch Platz für 0 von höchstens 1000 Arbeiten. Es wurde nichts aufgenommen.';
  let refuse = true;
  await withPage([chatState(FASTEN, ['W2']),
    ['POST', '/api/projects/p1/literature', () => (refuse ? {status: 409, detail: full} : {...added('Fasten', ['W1', 'W2']), added: 1})]],
  async calls => {
    const wrap = new Element('div');
    const collect = literatureCollector({sessionId: 'chat-card', messageId: 'answer-4', isActive: () => true});
    mountLiteratureCards(wrap, [{exit_code: 0, chat_cards: {kind: 'literature', total: 3, works: [work(1), work(2), {...work(3), id: undefined}]}}],
      {collect});
    await tick();
    const items = wrap.children[0].querySelector('.myai-chat-card-list').children;
    const buttons = items.map(item => item.querySelector('.myai-literature-add'));
    assert.deepEqual(buttons.map(button => button && [button.textContent, button.disabled]),
      [['Zur Sammlung', false], ['✓ In der Sammlung', true], null], 'a work without an id cannot be taken in');
    await buttons[0].click();
    assert.ok(findByText(items[0], full));
    assert.equal(buttons[0].textContent, 'Zur Sammlung');
    assert.equal(buttons[0].disabled, false);
    refuse = false;
    await buttons[0].click();
    assert.deepEqual(sent(calls).at(-1)[2], {session_id: 'chat-card', message_id: 'answer-4', works: ['W1']});
    assert.deepEqual([buttons[0].textContent, buttons[0].disabled], ['✓ In der Sammlung', true]);
    assert.ok(findByText(items[0], '1 Arbeit in „Fasten“ aufgenommen.'), 'short here: the long way stands under a report');
  });
});

test('without an answer from the server (no account, no connection) nothing is offered', async () => {
  await withPage([['GET', '/api/projects/literature/chat', {status: 401, detail: 'Nicht angemeldet.'}]], async () => {
    const collect = literatureCollector({sessionId: 'chat-none', messageId: 'answer-5', isActive: () => true});
    const box = collect.section([work(1)]);
    const holder = collect.workButton(work(1));
    await tick();
    assert.equal(box.hidden, true);
    assert.equal(holder.hidden, true);
  });
});

// Reiter „Projekt“ ---------------------------------------------------------------------------------------------

const stored = (n, extra = {}) => ({
  id: `row-${n}`, openalex_id: `W${n}`, title: `Stored work ${n}`, authors: ['Mara Beispiel', 'Jon Probe'], more_authors: false,
  year: 2010 + n, journal: 'Journal of Synthetic Studies', type: 'article', cited_by: 100 - n, has_abstract: true,
  doi: `https://doi.org/10.5555/stored.${n}`, free_url: '', license: '', preprint: false, retracted: false,
  model: {note: null, reason: '', study: ''}, source: {kind: 'search', label: 'fasting'}, added_at: `2026-12-0${n}T10:00:00`,
  thumb: 0, note: '', ...extra,
});

test('authors, citations and the fit read plainly', () => {
  assert.equal(authorsText({authors: ['A', 'B']}), 'A, B');
  assert.equal(authorsText({authors: ['A', 'B', 'C', 'D']}), 'A, B, C u. a.');
  assert.equal(authorsText({authors: ['A'], more_authors: true}), 'A u. a.');
  assert.equal(authorsText({authors: null}), '');
  assert.equal(citedText(1), '1-mal zitiert');
  assert.equal(citedText(1234), '1.234-mal zitiert');
  assert.equal(citedText(-5), '0-mal zitiert');
  assert.equal(fitText({thumb: 0, fit: 'gut'}), 'Passt zu deiner Frage: gut (MyAI schätzt)');
  assert.equal(fitText({thumb: 1, fit: 'kaum'}), 'Passt zu deiner Frage: du hast „Passt“ gewählt · MyAI schätzt: kaum', 'the own thumb goes first');
  assert.equal(fitText({thumb: -1, fit: ''}), 'Passt zu deiner Frage: du hast „Passt nicht“ gewählt');
  assert.equal(fitText({thumb: 0, fit: ''}), '', 'nothing said, nothing shown');
});

test('searching looks in title, authors, journal, year and the own note; sorting keeps the list whole', () => {
  const works = [stored(1, {note: 'Für Kapitel 2'}), stored(2, {title: 'Schlaf und Lernen', cited_by: 500}), stored(3, {year: null})];
  assert.deepEqual(filterWorks(works, 'schlaf').map(item => item.id), ['row-2']);
  assert.deepEqual(filterWorks(works, 'KAPITEL beispiel').map(item => item.id), ['row-1']);
  assert.deepEqual(filterWorks(works, '2012').map(item => item.id), ['row-2']);
  assert.equal(filterWorks(works, '   '), works);
  assert.deepEqual(sortWorks(works, 'new').map(item => item.id), ['row-1', 'row-2', 'row-3']);
  assert.deepEqual(sortWorks(works, 'year').map(item => item.id), ['row-2', 'row-1', 'row-3']);
  assert.deepEqual(sortWorks(works, 'cited').map(item => item.id), ['row-2', 'row-1', 'row-3']);
  assert.equal(works[0].id, 'row-1', 'the list itself stays as it came');
});

function tab(project, works) {
  const notes = [];
  const undos = [];
  const given = {note: (text, failed = false) => notes.push([text, failed]), off: false, lock() {}, unlock() {},
    changed() { notes.push('changed'); }, undo: (text, run) => undos.push([text, run])};
  const data = {project, literature: works.length};
  return {notes, undos, given, data, draw: () => literatureSection(data, given)};
}

test('the section shows each work with its warning signs, MyAI\'s estimate marked as such, and foreign text as text', async () => {
  const works = [
    stored(1, {retracted: true, preprint: true, title: '<img src=x onerror=alert(1)>', doi: 'javascript:alert(1)',
      free_url: 'http://plain.example/x', model: {note: 2, reason: 'Kleine Stichprobe.', study: 'Studie mit Zufallsgruppen'},
      reliability: {level: 'niedrig', reasons: ['Art der Studie (MyAI schätzt das): Studie mit Zufallsgruppen',
        'zurückgezogen, die Ergebnisse gelten nicht mehr als verlässlich', 'Preprint, noch nicht begutachtet']}, fit: 'teilweise'}),
    stored(2, {free_url: 'https://repository.example.org/2.pdf', note: 'Für Kapitel 2', has_abstract: false, thumb: 1,
      reliability: {level: 'unklar', reasons: ['Art der Studie unbekannt oder nicht eindeutig', 'nur der Titel bekannt, der Inhalt wurde nicht gelesen']}}),
  ];
  await withPage([['GET', '/api/projects/p-show/literature', {works, limit: 1000}]], async () => {
    const box = tab({id: 'p-show', name: 'Fasten'}, works).draw();
    assert.ok(findByText(box, 'Die Literatur wird geladen …'));
    await tick();
    assert.ok(findByText(box, 'Literatur (2)'));
    const [first, second] = box.querySelectorAll('[data-project-work]');
    assert.ok(findByText(first, '<img src=x onerror=alert(1)>'), 'the title is plain text');
    assert.equal(first.querySelectorAll('.myai-project-work-title')[0].tag, 'strong', 'no javascript: or http: link');
    assert.ok(first.classList.contains('is-retracted'));
    assert.ok(allTexts(first).some(text => text.startsWith('⚠ Zurückgezogen: Diese Arbeit wurde zurückgenommen.')));
    assert.ok(findByText(first, '⚠ Preprint, nicht begutachtet'));
    assert.equal(findByText(first, 'Wie belastbar: niedrig').tag, 'p', 'the level is a line of its own');
    assert.ok(findByText(first, 'zurückgezogen, die Ergebnisse gelten nicht mehr als verlässlich'), 'each reason is a list item');
    assert.ok(findByText(first, 'Passt zu deiner Frage: teilweise (MyAI schätzt)'));
    assert.ok(findByText(first, 'Grund von MyAI: Kleine Stichprobe.'));
    assert.ok(findByText(first, 'Mara Beispiel, Jon Probe · 2011 · Journal of Synthetic Studies'));
    assert.ok(findByText(first, '99-mal zitiert'));
    assert.ok(findByText(first, 'Zusammenfassung zeigen'));
    const title = second.querySelectorAll('.myai-project-work-title')[0];
    assert.deepEqual([title.tag, title.attributes.href, title.attributes.rel], ['a', 'https://doi.org/10.5555/stored.2', 'noopener noreferrer']);
    assert.equal(findByText(second, 'frei lesbar').attributes.href, 'https://repository.example.org/2.pdf');
    assert.ok(findByText(second, 'Wie belastbar: unklar') && findByText(second, 'Passt zu deiner Frage: du hast „Passt“ gewählt'));
    assert.equal(allTexts(second).some(text => text.includes('Grund von MyAI') || text.includes('⚠')), false);
    assert.ok(findByText(second, 'Für Kapitel 2') && findByText(second, 'Notiz ändern') && findByText(second, 'Zusammenfassung fehlt'));
    assert.deepEqual(second.querySelectorAll('[data-project-thumb]').map(node => node.attributes['aria-pressed']), ['true', 'false']);
    assert.equal(box.querySelector('[data-project-literature-search]'), null, `no search field below ${TOOLS_FROM} works`);
  });
});

test('thumb, summary and „Entfernen“ go to the server; removing asks nothing and can be undone', async () => {
  const works = [stored(1), stored(2)];
  let listed = works;
  await withPage([
    ['GET', '/api/projects/p-act/literature/row-1', {abstract: 'Fasting improved recall.'}],
    ['GET', '/api/projects/p-act/literature', () => ({works: listed, limit: 1000})],
    ['PATCH', '/api/projects/p-act/literature/row-1', body => ({...works[0], ...body})],
    ['DELETE', '/api/projects/p-act/literature/row-2', {removed: true, undo: 'undo-key'}],
    ['POST', '/api/projects/p-act/literature/restore', {restored: true}],
  ], async calls => {
    const page = tab({id: 'p-act', name: 'Fasten'}, works);
    const box = page.draw();
    await tick();
    const row = number => box.querySelectorAll('[data-project-work]').find(node => node.dataset.projectWork === `W${number}`);
    await row(1).querySelector('[data-project-thumb="1"]').click();
    assert.deepEqual(sent(calls).at(-1), ['PATCH', '/api/projects/p-act/literature/row-1', {thumb: 1}]);
    assert.equal(row(1).querySelector('[data-project-thumb="1"]').attributes['aria-pressed'], 'true');
    assert.deepEqual(page.notes.at(-1), ['Als passend markiert.', false]);
    await row(1).querySelector('[data-project-thumb="1"]').click();
    assert.deepEqual(sent(calls).at(-1)[2], {thumb: 0}, 'the same thumb again takes it back');
    await row(1).querySelector('[data-project-summary]').click();
    assert.equal(row(1).querySelector('[data-project-abstract]').textContent, 'Fasting improved recall.');
    assert.ok(findByText(row(1), 'Zusammenfassung ausblenden'));
    // „Rückgängig statt Rückfrage“: one click removes it.
    await findByText(row(2), 'Entfernen').click();
    assert.deepEqual(sent(calls).at(-1).slice(0, 2), ['DELETE', '/api/projects/p-act/literature/row-2']);
    assert.equal(row(2), undefined);
    assert.ok(findByText(box, 'Literatur (1)'));
    assert.ok(page.notes.includes('changed'), 'the box above counts anew');
    assert.ok(calls.some(([kind, name, detail]) => kind === 'event' && name === 'myai:literature-changed' && detail.source === 'project'));
    // The message offers „Rückgängig“; it asks the server to bring the work back and reads the list anew.
    assert.equal(page.undos.length, 1);
    assert.equal(page.undos[0][0], 'Die Arbeit ist nicht mehr in der Sammlung.');
    listed = works;
    page.undos[0][1]();
    await tick();
    await tick();
    assert.deepEqual(sent(calls).at(-1), ['POST', '/api/projects/p-act/literature/restore', {undo: 'undo-key'}]);
    assert.ok(row(2), 'the work is back in the list');
    assert.ok(findByText(box, 'Literatur (2)'));
    assert.ok(page.notes.some(note => note[0] === 'Die Arbeit ist wieder in der Sammlung.'));
  });
});

test('from six works on there is a search field and an order; „Exportieren“ offers three files', async () => {
  const works = [1, 2, 3, 4, 5, 6].map(n => stored(n, n === 4 ? {title: 'Schlaf und Lernen', cited_by: 900} : {}));
  await withPage([['GET', '/api/projects/p-many/literature', {works, limit: 6}]], async () => {
    const box = tab({id: 'p-many', name: 'Fasten'}, works).draw();
    await tick();
    const shown = () => box.querySelectorAll('[data-project-work]').map(node => node.dataset.projectWork);
    assert.deepEqual(shown(), ['W1', 'W2', 'W3', 'W4', 'W5', 'W6']);
    assert.ok(allTexts(box).some(text => text.startsWith('Die Sammlung ist voll (6 Arbeiten).')));
    const search = box.querySelector('[data-project-literature-search]');
    search.value = 'schlaf';
    search.listeners.input();
    assert.deepEqual(shown(), ['W4']);
    assert.equal(box.querySelector('[data-project-literature-found]').textContent, '1 von 6 passt');
    assert.equal(box.querySelector('[data-project-literature-search]'), search, 'the field stays while typing');
    search.value = 'gibtesnicht';
    search.listeners.input();
    assert.ok(findByText(box, 'Keine Arbeit passt zu dieser Suche.'));
    search.value = '';
    search.listeners.input();
    const sort = box.querySelector('[data-project-literature-sort]');
    sort.value = 'cited';
    sort.listeners.change();
    assert.equal(shown()[0], 'W4');
    assert.equal(box.querySelector('[data-project-export]'), null);
    await box.querySelector('[data-project-export-open]').click();
    const files = box.querySelectorAll('[data-project-export-format]');
    assert.deepEqual(files.map(node => [node.textContent, node.attributes.href]), [
      ['Für Zotero, Citavi oder EndNote', '/api/projects/p-many/literature/export?format=ris'],
      ['Für LaTeX (BibTeX)', '/api/projects/p-many/literature/export?format=bibtex'],
      ['Als Tabelle (CSV)', '/api/projects/p-many/literature/export?format=csv'],
    ]);
  });
});

test('a project without literature says where it comes from and asks the server nothing', async () => {
  await withPage([], async calls => {
    const box = tab({id: 'p-empty', name: 'Leer'}, []).draw();
    assert.ok(allTexts(box).some(text => text.startsWith('Noch keine Literatur.')));
    assert.ok(findByText(box, 'Literatur'));
    assert.deepEqual(calls, []);
  });
});
