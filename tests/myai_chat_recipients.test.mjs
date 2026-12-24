import test from 'node:test';
import assert from 'node:assert/strict';
import {mountMailDrafts} from '../myai/web/js/myaiChatMailDraft.js';
import {FakeElement, allTexts, findByText, tick} from './support/fakeDom.mjs';

const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };

async function draftCard(draft, found) {
  const asked = [], opened = [], notes = [];
  globalThis.document = {createElement: tag => new FakeElement(tag)};
  globalThis.fetch = async (url, options) => { asked.push([url, JSON.parse(options.body)]); return found ? {ok: true, json: async () => found} : {ok: false}; };
  const wrap = new FakeElement('div');
  mountMailDrafts(wrap, [{tool: 'manage_mail', exit_code: 0, mail_draft: {mailbox_name: 'Privat', subject: 'Später', body: 'Hallo', to: '', ...draft}}],
    {open: async value => { opened.push(value.to); notes.push(value.note); }});
  await settle();
  return {wrap, asked, opened, notes, open: () => findByText(wrap, 'Im Mailfenster öffnen').click()};
}

test('one Anna: her address is shown and goes into the mail window', async () => {
  const {wrap, asked, opened, open} = await draftCard({to_names: ['Anna'], to_keys: ['k1']}, {state: 'one', name: 'Anna Müller', address: 'anna@example.org'});
  assert.deepEqual(asked, [['/api/myai/assistant/contacts/match', {name: 'Anna', key: 'k1'}]]);
  assert(allTexts(wrap).includes('An: Anna Müller <anna@example.org>'));
  await open();
  assert.deepEqual(opened, ['anna@example.org']);
});

test('several: nothing is taken before the person chooses, and she can choose again', async () => {
  const people = [{name: 'Anna Müller', address: 'am@example.org'}, {name: 'Anna Weber', address: 'aw@example.org'}, {name: 'x', address: 'a, b@c'}];
  const {wrap, opened, open} = await draftCard({to: 'ben@example.org', to_names: ['Anna']}, {state: 'choice', similar: false, people, more: 2});
  assert(allTexts(wrap).some(text => text === 'Welche Adresse für „Anna“?'));
  await open();
  const choices = wrap.querySelectorAll('.myai-draft-choice');
  assert.equal(choices.length, 2, 'an unusable address is no choice');
  choices[0].click(); choices[1].click();
  await open();
  assert.deepEqual(opened, ['ben@example.org', 'ben@example.org, aw@example.org']);
});

test('nobody, no address, no right, no answer: one sentence and an empty recipient', async () => {
  for (const [found, words] of [[{state: 'none'}, 'steht nicht in deinen Kontakten'], [{state: 'no_address', name: 'Anna'}, 'keine Mailadresse'],
    [{state: 'off'}, 'nicht nachschlagen'], [null, 'gerade nicht'], [{state: 'one', name: 'A', address: 'kaputt'}, '']]) {
    const {wrap, opened, open} = await draftCard({to_names: ['Anna']}, found);
    assert(allTexts(wrap).some(text => text.includes(words)), words);
    await open();
    assert.deepEqual(opened, ['']);
  }
});

test('a draft with addresses only asks nothing', async () => {
  const {wrap, asked, opened, open} = await draftCard({to: 'ben@example.org'}, null);
  assert(allTexts(wrap).includes('An: ben@example.org') && !asked.length);
  await open();
  assert.deepEqual(opened, ['ben@example.org']);
});

test('„An Bernd und Anna“ without a choice: the window opens and says who is missing', async () => {
  const people = [{name: 'Anna Müller', address: 'am@example.org'}, {name: 'Anna Weber', address: 'aw@example.org'}];
  const {wrap, opened, notes, open} = await draftCard({to: 'bernd@example.org', to_names: ['Anna']}, {state: 'choice', changed: true, people, more: 0});
  assert(allTexts(wrap).includes('Deine Kontakte haben sich geändert. Welche Adresse für „Anna“?'));
  await open();
  assert.deepEqual([opened, notes], [['bernd@example.org'], ['„Anna“ fehlt noch als Empfänger.']]);
  assert(allTexts(wrap).includes('„Anna“ fehlt noch als Empfänger.'), 'the card says it too');
  wrap.querySelectorAll('.myai-draft-choice')[1].click();
  assert(!allTexts(wrap).includes('„Anna“ fehlt noch als Empfänger.'));
  await open();
  assert.deepEqual([opened[1], notes[1]], ['bernd@example.org, aw@example.org', '']);
  const two = await draftCard({to_names: ['Anna', 'Otto']}, {state: 'none'});
  await two.open();
  assert.deepEqual(two.notes, ['„Anna“, „Otto“ fehlen noch als Empfänger.']);
});
