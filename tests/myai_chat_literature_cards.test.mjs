import test from 'node:test';
import assert from 'node:assert/strict';
import {mountLiteratureCards} from '../myai/web/js/myaiChatLiteratureCards.js';
import {stepProblem, stepSummary} from '../myai/web/js/myaiToolSteps.js';
import {FakeElement, allTexts, findByText} from './support/fakeDom.mjs';

function withDocument(run) {
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new FakeElement(tag)};
  try { return run(); } finally { globalThis.document = old; }
}

const work = (n, extra = {}) => ({
  title: `Synthetic work ${n}`, authors: 'Beispiel et al.', year: 2020 + n, journal: 'Journal of Synthetic Studies',
  cited_by: 1200 + n, doi: `https://doi.org/10.5555/synthetic.${n}`, free_url: `https://repository.example.org/${n}.pdf`,
  url: `https://doi.org/10.5555/synthetic.${n}`, preprint: false, ...extra,
});

function links(node, out = []) {
  if (node.tag === 'a') out.push([node.textContent, node.attributes.href, node.attributes.rel]);
  for (const child of node.children) links(child, out);
  return out;
}

test('a literature card shows each work with authors, year, journal, citations, DOI and the free version', () => {
  withDocument(() => {
    const wrap = new FakeElement('div');
    const works = [work(1), work(2, {preprint: true, free_url: null}), ...[3, 4, 5, 6].map(n => work(n))];
    assert.equal(mountLiteratureCards(wrap, [{exit_code: 0, chat_cards: {kind: 'literature', works, total: 17}}]), true);
    const [card] = wrap.children;
    assert.ok(findByText(card, 'Fachliteratur'));
    const list = card.children[1];
    assert.equal(list.children.length, 5, 'at most five works, like the web search');
    assert.ok(findByText(card, 'Beispiel et al. · 2021 · Journal of Synthetic Studies'));
    assert.ok(findByText(card, '1.201-mal zitiert'));
    assert.ok(findByText(card, '⚠ Preprint, nicht begutachtet'));
    assert.equal(allTexts(card).filter(text => text.includes('Preprint')).length, 1, 'only the preprint is marked');
    assert.ok(findByText(card, '12 weitere Treffer'));
    const first = links(list.children[0]);
    assert.deepEqual(first.map(([text, href]) => [text, href]), [
      ['Synthetic work 1', 'https://doi.org/10.5555/synthetic.1'],
      ['DOI', 'https://doi.org/10.5555/synthetic.1'],
      ['frei lesbar', 'https://repository.example.org/1.pdf'],
    ]);
    assert.ok(first.every(([, , rel]) => rel === 'noopener noreferrer'));
    assert.equal(links(list.children[1]).some(([text]) => text === 'frei lesbar'), false);
  });
});

test('foreign text stays text and only https links are made', () => {
  withDocument(() => {
    const wrap = new FakeElement('div');
    mountLiteratureCards(wrap, [{exit_code: 0, chat_cards: {kind: 'literature', total: 1, works: [
      work(1, {title: '<img src=x onerror=alert(1)>', url: 'javascript:alert(1)', doi: 'http://doi.example/x',
        free_url: 'https://user:pw@example.org/x'}),
    ]}}]);
    assert.ok(findByText(wrap, '<img src=x onerror=alert(1)>'), 'the title is shown as plain text');
    assert.deepEqual(links(wrap), [], 'no javascript:, http: or credentialled link');
    assert.equal(findByText(wrap, '1 weiterer Treffer'), null);
  });
});

test('no results say how to search better; failed or other events draw nothing', () => {
  withDocument(() => {
    const wrap = new FakeElement('div');
    const note = 'Keine Treffer. Fachliteratur ist meist englisch – nenn mir die englischen Fachbegriffe in deiner Frage, dann suche ich damit.';
    mountLiteratureCards(wrap, [{exit_code: 0, chat_cards: {kind: 'literature', works: [], total: 0, note}}]);
    assert.ok(findByText(wrap, note));
    const empty = new FakeElement('div');
    assert.equal(mountLiteratureCards(empty, [{exit_code: 1, chat_cards: {kind: 'literature', works: [work(1)]}},
      {exit_code: 0, chat_cards: {kind: 'todo', ids: ['a']}}]), false);
    assert.equal(empty.children.length, 0);
  });
});

test('a literature step reads plainly and only the missing key opens „Fachliteratur“', () => {
  assert.equal(stepSummary({tool: 'search_literature', command: '{"query":"intermittent fasting"}'}),
    'Fachliteratur gesucht: „intermittent fasting“');
  const setup = 'Für die Suche nach Fachliteratur fehlt noch der kostenlose OpenAlex-Schlüssel. '
    + 'Du kannst ihn unter „Websuche“ → „Fachliteratur“ eintragen.';
  const button = {target: 'literature', label: 'Fachliteratur einrichten'};
  const live = stepProblem({tool: 'search_literature', exit_code: 1, code: 'OPENALEX_KEY_REQUIRED', output: setup});
  assert.deepEqual(live.setting, button);
  assert.equal(live.label, 'Fachliteratur');
  assert.deepEqual(stepProblem({tool: 'search_literature', exit_code: 1, output: setup}).setting, button, 'saved step');
  for (const output of [
    'Das kostenlose Tagesguthaben des OpenAlex-Schlüssels ist aufgebraucht. Es wird um Mitternacht (UTC) erneuert.',
    'Der OpenAlex-Schlüssel wurde gerade geändert. Bitte erneut fragen.',
    'Der Schlüssel ist noch nicht freigeschaltet. Klick den Link in der E-Mail von OpenAlex, dann funktioniert er.',
  ]) assert.equal(stepProblem({tool: 'search_literature', exit_code: 1, output}).setting, null, output);
});
