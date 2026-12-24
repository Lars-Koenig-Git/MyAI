import test from 'node:test';
import assert from 'node:assert/strict';

const {about, answerCost, automationCost, costSentences, costWords, deviceSplit, estimateOf, money} = await import('../myai/web/js/myaiCosts.js');

test('amounts are cents and German dollars, and broken numbers stay empty', () => {
  assert.equal(money(7.2), '7,20 $');
  assert.equal(money(0), '0 Cent');
  assert.equal(money(0.001), 'unter 1 Cent');
  assert.equal(money(0.02), '2 Cent');
  assert.equal(money(0.994), '99 Cent');
  assert.equal(money(0.999), '1,00 $');
  assert.equal(money(1234.5), '1.234,50 $');
  for (const broken of [NaN, Infinity, '7.20', null, undefined, true]) assert.equal(money(broken), '');
  assert.equal(about(0.02), 'etwa 2 Cent');
  assert.equal(about(0.001), 'unter 1 Cent');
  assert.equal(about(null), '');
});

test('what an answer cost in a few words: known, partly known, unknown, free, nothing counted', () => {
  assert.equal(costWords({usd: 0.02, requests: 3}), 'etwa 2 Cent');
  assert.equal(costWords({usd: 0.02, requests: 3, unknown: 1}), 'etwa 2 Cent, Rest unbekannt');
  assert.equal(costWords({usd: 0, requests: 2, unknown: 2}), '');  // nothing known: nothing said
  assert.equal(costWords({usd: 0, requests: 0}), 'kostenlos');
  for (const nothing of [undefined, null, 'x', {}, {usd: NaN, requests: 1}]) {
    assert.equal(costWords(nothing), '');
    assert.equal(answerCost(nothing), null);
  }
});

test('the sentences behind it: estimate beside the real cost, calculated prices, unknown ones', () => {
  assert.deepEqual(costSentences({usd: 0.02, requests: 3, estimated: 3, expected: 0.05}), ['Diese Antwort: etwa 2 Cent',
    'Geschätzt waren etwa 5 Cent.', 'Zusammen 3 Anfragen: Antwort, Suche und Zwischenschritte.',
    'Berechnet aus der Textmenge und dem Listenpreis des Anbieters.']);
  assert.deepEqual(costSentences({usd: 0, requests: 1, unknown: 1}, {input_tokens: 5300, output_tokens: 420}), []);
  assert.deepEqual(costSentences({usd: 0, requests: 0}), ['Diese Antwort: kostenlos', 'Das Modell läuft bei dir.']);
  assert.match(costSentences({usd: 0.1, requests: 3, estimated: 1, unknown: 1}).join(' '), /Zum Teil berechnet .*Bei 1 von 3 Anfragen/);
});

test('an estimate says that it is one; a free or an unknown price is said as such', async () => {
  const before = globalThis.fetch;
  let answer = null, asked = '';
  globalThis.fetch = async path => { asked = path; return {ok: answer !== null, json: async () => answer}; };
  try {
    answer = {usd: 0.12, free: false};
    assert.equal(await estimateOf('Eine Recherche', {kind: 'research', model: 'a/b'}),
      'Eine Recherche kostet etwa 12 Cent (Schätzung, kann deutlich abweichen).');
    assert.equal(asked, '/api/myai/assistant/costs/estimate?kind=research&model=a%2Fb');
    answer = {usd: 0, free: true};
    assert.equal(await estimateOf('Jeder Lauf', {}), 'Jeder Lauf kostet nichts: Das Modell läuft bei dir.');
    answer = {usd: null, free: false};
    assert.equal(await estimateOf('Jeder Lauf', {}), 'Was das kostet, ist vorher nicht bekannt.');
    answer = null;
    assert.equal(await estimateOf('Jeder Lauf', {}), '');
  } finally {
    globalThis.fetch = before;
  }
});

test('an automation says what it cost this month, or that the price is unknown', () => {
  assert.equal(automationCost({usd: 0.4, answers: 3, unknown: 0}), 'Hat diesen Monat etwa 40 Cent gekostet.');
  assert.equal(automationCost({usd: 0, answers: 2, unknown: 0}), 'Hat diesen Monat nichts gekostet.');
  assert.equal(automationCost({usd: 0, answers: 2, unknown: 2}), 'Kosten diesen Monat: unbekannt – der Anbieter nennt keinen Preis.');
  assert.equal(automationCost({usd: 0.4, answers: 3, unknown: 1}),
    'Hat diesen Monat etwa 40 Cent gekostet; bei 1 von 3 Anfragen ist der Preis unbekannt.');
  for (const empty of [null, undefined, {}, {usd: NaN, answers: 1, unknown: 0}, {usd: 1, answers: 0, unknown: 0}]) {
    assert.equal(automationCost(empty), '');
  }
});

test('the split names learning and mail rules inside the automations (KS2)', () => {
  const sum = usd => ({usd, answers: 1, unknown: 0, estimated: 0});
  const device = {all: sum(1.5), chats: sum(1), automations: sum(0.5), learn: sum(0.2), mail: sum(0.1)};
  const text = deviceSplit(device);
  assert.match(text, /Chats .*, Automationen .* \(davon Automatisch lernen .*, Mailregeln .*\)\.$/);
  assert.doesNotMatch(deviceSplit({...device, learn: sum(0), mail: undefined}), /davon/);
});
