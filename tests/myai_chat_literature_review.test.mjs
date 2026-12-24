import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isLiteratureReport, literatureCard, mountLiteratureReview, openLiteratureQuestion, refreshLiteraturePlans,
} from '../myai/web/js/myaiChatLiteratureReview.js';
import {mountLiteratureCards} from '../myai/web/js/myaiChatLiteratureCards.js';
import {FakeElement, allTexts, findByText, tick} from './support/fakeDom.mjs';

class Element extends FakeElement { focus() {} }

function withDocument(run) {
  const old = globalThis.document;
  globalThis.document = {createElement: tag => new Element(tag)};
  const done = () => { globalThis.document = old; };
  let result;
  try { result = run(); } catch (error) { done(); throw error; }
  if (result?.then) return result.finally(done);
  done();
  return result;
}

const event = card => ({tool: 'search_literature', exit_code: 0, chat_cards: card});
const plan = (extra = {}) => ({kind: 'literature_plan', id: 'plan-1', state: 'ready', question: 'Hilft Intervallfasten dem Gedächtnis?', ...extra});
const answer = (id, card) => ({id, role: 'assistant', metadata: {tool_events: [event(card)]}});

// The chat box as the two helpers read it: answers with their message id, plan cards by class.
function chat(...wraps) {
  return {querySelectorAll: selector => {
    if (selector === '[data-myai-message-id]') return wraps.filter(wrap => wrap.dataset.myaiMessageId);
    if (selector === '[data-myai-literature-ask]') return wraps.filter(wrap => wrap.dataset.myaiLiteratureAsk);
    return wraps.flatMap(wrap => wrap.querySelectorAll(selector));
  }};
}

function mounted(id, card, options = {}) {
  const wrap = new FakeElement('div');
  wrap.dataset.myaiMessageId = id;
  const sent = [];
  const result = mountLiteratureReview(wrap, answer(id, card), {
    start: async (cardId, confirmed, searches) => {
      sent.push(searches ? [cardId, confirmed, searches] : [cardId, confirmed]);
      return options.stored ?? true;
    },
    isActive: () => options.active ?? true,
  });
  return {wrap, sent, result};
}

function buttons(node, out = []) {
  if (node.tag === 'button') out.push(node);
  for (const child of node.children) buttons(child, out);
  return out;
}

test('a ready plan gets „Starten“ and sends only the id of its stored card', async () => {
  await withDocument(async () => {
    const {wrap, sent, result} = mounted('m1', plan());
    assert.equal(result, true);
    const [go] = buttons(wrap);
    assert.equal(go.textContent, 'Starten');
    go.click();
    await tick();
    assert.deepEqual(sent, [['plan-1', false]], 'question and period stay on the server');
    assert.equal(go.disabled, true, 'no second start while the turn runs');
  });
});

test('the search strings show before „Starten“ and go along only when the person changed them', async () => {
  await withDocument(async () => {
    const searches = [{kind: 'core', query: 'fasting AND memory'}, {kind: 'german', query: 'Fasten Gedächtnis'}];
    const same = mounted('m1', plan({searches}));
    assert.ok(findByText(same.wrap, 'fasting AND memory') && findByText(same.wrap, 'Fasten Gedächtnis'));
    const change = node => buttons(node).find(button => button.textContent === 'Suchwörter ändern');
    const go = node => buttons(node).find(button => button.textContent === 'Starten');
    change(same.wrap).click();
    go(same.wrap).click();
    await tick();
    assert.deepEqual(same.sent, [['plan-1', false]], 'opened but not changed: the planned ones');
    const other = mounted('m1', plan({searches}));
    change(other.wrap).click();
    const field = other.wrap.querySelector('.myai-literature-terms-field');
    assert.equal(field.value, 'fasting AND memory\nFasten Gedächtnis');
    field.value = '  ';
    go(other.wrap).click();
    assert.deepEqual(other.sent, [], 'nothing to search for');
    field.value = 'fasting AND sleep\n\n';
    go(other.wrap).click();
    await tick();
    assert.deepEqual(other.sent, [['plan-1', false, ['fasting AND sleep']]]);
    // „Vorschlag nehmen“ goes back to the planned strings.
    const back = mounted('m1', plan({searches}));
    change(back.wrap).click();
    back.wrap.querySelector('.myai-literature-terms-field').value = 'something else';
    buttons(back.wrap).find(button => button.textContent === 'Vorschlag nehmen').click();
    go(back.wrap).click();
    await tick();
    assert.deepEqual(back.sent, [['plan-1', false]]);
  });
});

test('a plan that came from another device shows without „Starten“ and says where it starts', () => {
  withDocument(() => {
    const wrap = new FakeElement('div');
    wrap.dataset.myaiMessageId = 'm1';
    const message = {id: 'm1', role: 'assistant', metadata: {tool_events: [{...event(plan()), elsewhere: true}]}};
    assert.equal(mountLiteratureReview(wrap, message, {start: async () => true, isActive: () => true}), true);
    assert.deepEqual(buttons(wrap), []);
    assert.ok(allTexts(wrap).some(text => text.includes('auf dem Gerät, auf dem du sie geplant hast')));
  });
});

test('from about 1 $ „Starten“ asks once more before anything is sent', async () => {
  await withDocument(async () => {
    const {wrap, sent} = mounted('m1', plan({confirm: true, euros: 1.35}));
    buttons(wrap)[0].click();
    assert.deepEqual(sent, []);
    assert.ok(findByText(wrap, 'Diese Recherche kostet etwa 1,50 $. Wirklich starten?'));
    assert.deepEqual(buttons(wrap).map(button => button.textContent), ['Ja, starten', 'Abbrechen']);
    buttons(wrap)[1].click();
    assert.deepEqual(buttons(wrap).map(button => button.textContent), ['Starten'], '„Abbrechen“ brings the button back');
    assert.deepEqual(sent, []);
    buttons(wrap)[0].click();
    buttons(wrap)[0].click();
    await tick();
    assert.deepEqual(sent, [['plan-1', true]]);
  });
});

test('a start that stored nothing gives the button back; another chat in front sends nothing', async () => {
  await withDocument(async () => {
    const failed = mounted('m1', plan(), {stored: false});
    buttons(failed.wrap)[0].click();
    await tick();
    assert.equal(buttons(failed.wrap)[0].disabled, false);
    const other = mounted('m1', plan(), {active: false});
    buttons(other.wrap)[0].click();
    await tick();
    assert.deepEqual(other.sent, []);
  });
});

test('„Starten“ stays only at the plan the chat ends with', () => {
  withDocument(() => {
    const old = mounted('m1', plan({id: 'plan-old'}));
    const later = new FakeElement('div');
    later.dataset.myaiMessageId = 'm2';
    const last = mounted('m3', plan({id: 'plan-new'}));
    refreshLiteraturePlans(chat(old.wrap, later, last.wrap));
    assert.equal(old.wrap.querySelector('.myai-literature-plan').hidden, true);
    assert.equal(last.wrap.querySelector('.myai-literature-plan').hidden, false);
    refreshLiteraturePlans(chat(old.wrap));
    assert.equal(old.wrap.querySelector('.myai-literature-plan').hidden, false, 'again the last message');
  });
});

test('questions back are answered by the next message only while their card ends the chat', () => {
  withDocument(() => {
    const asked = mounted('m1', plan({id: 'ask-1', state: 'ask'}));
    assert.equal(buttons(asked.wrap).length, 0, 'nothing to start yet');
    assert.equal(openLiteratureQuestion(chat(asked.wrap)), 'ask-1');
    const later = new FakeElement('div');
    later.dataset.myaiMessageId = 'm2';
    assert.equal(openLiteratureQuestion(chat(asked.wrap, later)), '', 'something else came after: it has lapsed');
    assert.equal(openLiteratureQuestion(chat()), '');
    assert.equal(openLiteratureQuestion(null), '');
  });
});

test('a run that did not finish shows what was found so far, foreign text only as text', () => {
  withDocument(() => {
    const works = Array.from({length: 12}, (_, n) => ({
      id: `W${n}`, title: `Synthetic work ${n}`, authors: 'Beispiel et al.', year: 2021, journal: 'Journal of Synthetic Studies',
      note: 3, url: `https://doi.org/10.5555/synthetic.${n}`, preprint: n === 1, ...(n === 2 ? {snowball: true} : {}),
      reliability: {level: 'hoch', reasons: ['Art der Studie (MyAI schätzt das): Meta-Analyse']}, fit: 'gut',
    }));
    works[0] = {...works[0], title: '<img src=x onerror=alert(1)>', url: 'javascript:alert(1)', doi: 'http://doi.example/x'};
    const {wrap} = mounted('m1', {kind: 'literature_review', id: 'run-1', state: 'running',
      searches: [{query: 'a'}, {query: 'b'}, {query: 'c'}], counts: {found: 1234, merged: 310, rated: 20}, works});
    assert.ok(findByText(wrap, 'Zwischenstand der Literaturrecherche'));
    assert.ok(findByText(wrap, '3 Suchen · 1.234 gefunden · 310 verschiedene Arbeiten · 20 bewertet'));
    assert.ok(findByText(wrap, 'Beispiel et al. · 2021 · Journal of Synthetic Studies'));
    assert.ok(findByText(wrap, 'Beispiel et al. · 2021 · Journal of Synthetic Studies · über Zitate gefunden'));
    assert.ok(findByText(wrap, 'Wie belastbar: hoch') && findByText(wrap, 'Passt zu deiner Frage: gut (MyAI schätzt)'));
    assert.equal(allTexts(wrap).filter(text => text.includes('über Zitate gefunden')).length, 1);
    assert.ok(findByText(wrap, '2 weitere Arbeiten'));
    assert.ok(findByText(wrap, 'Die Recherche wurde nicht beendet. Stell die Frage noch einmal, um sie neu zu starten.'));
    assert.equal(allTexts(wrap).filter(text => text.includes('Preprint')).length, 1);
    const first = wrap.querySelector('.myai-chat-card-item');
    assert.equal(first.children[0].tag, 'strong', 'no javascript: or http: link');
    assert.equal(first.children[0].textContent, '<img src=x onerror=alert(1)>');
    assert.equal(wrap.querySelectorAll('.myai-chat-card-item').length, 10);

    const early = mounted('m2', {kind: 'literature_review', id: 'run-2', state: 'running', searches: [{query: 'a'}], counts: {found: 7}});
    assert.ok(findByText(early.wrap, '1 Suche · 7 gefunden'));
  });
});

test('a finished report draws no card and gets „Als Dokument speichern“; other answers are left alone', () => {
  withDocument(() => {
    const done = {kind: 'literature_review', id: 'run-1', state: 'done', works: []};
    const {wrap, result} = mounted('m1', done);
    assert.equal(result, true);
    assert.equal(wrap.children.length, 0);
    assert.equal(isLiteratureReport({tool_events: [event(done)]}), true);
    assert.equal(isLiteratureReport({tool_events: [event({...done, state: 'running'})]}), false);
    assert.equal(isLiteratureReport({tool_events: [event(plan())]}), false);
    assert.equal(isLiteratureReport(null), false);
    assert.equal(literatureCard([event({kind: 'literature', works: []}), {tool: 'web_search'}]), null);
    assert.equal(literatureCard([event(plan()), event(done)]).kind, 'literature_review', 'the last card counts');
    const plainAnswer = new FakeElement('div');
    assert.equal(mountLiteratureReview(plainAnswer, {id: 'm9', metadata: {tool_events: []}}, {}), false);
    assert.equal(mountLiteratureReview(plainAnswer, {id: 'm9', metadata: {tool_events: [event({kind: 'literature_plan', state: 'ready'})]}}, {}), false,
      'a card without id cannot be started');
    assert.equal(plainAnswer.children.length, 0);
  });
});

test('the card of „Fachliteratur suchen“ says which words MyAI searched with', () => {
  withDocument(() => {
    const wrap = new FakeElement('div');
    const works = [{title: 'Synthetic work', authors: 'Beispiel et al.', year: 2021, url: 'https://doi.org/10.5555/synthetic.1'}];
    mountLiteratureCards(wrap, [{exit_code: 0, chat_cards: {kind: 'literature', works, total: 1, query: 'intermittent fasting memory'}}]);
    assert.ok(findByText(wrap, 'Gesucht mit: intermittent fasting memory'));
    const own = new FakeElement('div');
    mountLiteratureCards(own, [{exit_code: 0, chat_cards: {kind: 'literature', works, total: 1}}]);
    assert.equal(allTexts(own).some(text => text.startsWith('Gesucht mit')), false);
  });
});
