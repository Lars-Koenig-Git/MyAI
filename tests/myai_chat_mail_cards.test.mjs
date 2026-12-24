import test from 'node:test';
import assert from 'node:assert/strict';
import {mountMailCards} from '../myai/web/js/myaiChatMailCards.js';
import {FakeElement, findByText} from './support/fakeDom.mjs';

class Element {
  constructor(tag) { this.tag = tag; this.children = []; this.listeners = {}; this.value = ''; this.textContent = ''; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  add(item) { this.children.push(item); }
  setAttribute() {}
  addEventListener(name, callback) { this.listeners[name] = callback; }
  click() { return this.listeners.click?.(); }
}
function find(node, text) {
  if (node.textContent === text) return node;
  for (const child of node.children) { const result = find(child, text); if (result) return result; }
}
const tick = () => new Promise(resolve => setImmediate(resolve));

test('mail search waits for user selection and keeps message contents as text', async () => {
  const old = {document:globalThis.document, Option:globalThis.Option, fetch:globalThis.fetch};
  globalThis.document = {createElement:tag => new Element(tag)};
  globalThis.Option = class extends Element { constructor(label, value) { super('option'); this.textContent = label; this.value = value; } };
  const calls = [], drafts = [];
  globalThis.fetch = async (url, options) => {
    calls.push({url, options});
    if (url.endsWith('/accounts')) return {ok:true, json:async () => ({accounts:[{id:'mail-test', label:'Test'}]})};
    if (calls.length === 2) return {ok:true, json:async () => ({kind:'choose', purpose:'draft', sources:[{id:'one', subject:'<script>bad</script>', from:'A <a@example.test>'}]})};
    return {ok:true, json:async () => ({kind:'draft', text:'Hallo!', sources:[{from:'A <a@example.test>'}]})};
  };
  try {
    const wrap = new Element('div');
    assert.equal(mountMailCards(wrap, {role:'assistant', metadata:{mail_query:{question:'Antworte auf die Mail von A'}}}, {editDraft:d => drafts.push(d)}), true);
    assert.equal(calls.length, 1);
    await tick();
    await find(wrap, 'Mails suchen').click(); await tick();
    assert.equal(JSON.parse(calls[1].options.body).account_id, 'mail-test');
    assert.ok(find(wrap, '<script>bad</script>'));
    await find(wrap, 'Antwort entwerfen').click(); await tick();
    assert.equal(JSON.parse(calls[2].options.body).message_id, 'one');
    find(wrap, 'Entwurf bearbeiten').click();
    assert.deepEqual(drafts, [{text:'Hallo!', recipient:'a@example.test'}]);
  } finally { Object.assign(globalThis, old); }
});

test('existing draft requires an active chat before opening composer', () => {
  const old = globalThis.document;
  globalThis.document = {createElement:tag => new Element(tag)};
  try {
    const wrap = new Element('div'), drafts = [];
    let active = false;
    mountMailCards(wrap, {role:'assistant', content:'Guten Tag'}, {mailRequest:'Schreibe eine Mail an a@example.test', isActive:() => active, editDraft:d => drafts.push(d)});
    find(wrap, 'Als Mailentwurf verwenden').click();
    assert.equal(drafts.length, 0);
    active = true; find(wrap, 'Als Mailentwurf verwenden').click();
    assert.deepEqual(drafts, [{text:'Guten Tag', recipient:'a@example.test'}]);
  } finally { globalThis.document = old; }
});

test('a plain search shows the small live mail list: all mailboxes, no model, reply only through the mail window', async () => {
  const old = {document:globalThis.document, fetch:globalThis.fetch};
  globalThis.document = {createElement:tag => new FakeElement(tag)};
  const calls = [], replies = [];
  const id = 'mail-' + 'a'.repeat(64);
  globalThis.fetch = async url => {
    calls.push(url);
    if (url.endsWith('/accounts')) return {ok:true, json:async () => ({accounts:[{id, label:'Test'}]})};
    if (url.includes('/messages/read')) return {ok:true, json:async () => ({subject:'Rechnung', from:'A', body:'Persönlicher Text <b>nur Text</b>'})};
    return {ok:true, json:async () => ({messages:[{id:'one', subject:'Rechnung', from:'A', unread:true}]})};
  };
  try {
    const wrap = new FakeElement('div');
    assert.equal(mountMailCards(wrap, {role:'assistant', metadata:{mail_query:{question:'Suche Rechnung', query:'Rechnung'}}},
      {replyMail:async value => { replies.push(value); }}), true);
    await tick(); await tick();
    assert.match(calls[1], new RegExp(`/accounts/${id}/messages\\?limit=10&folder=all&tz=[^&]+&query=Rechnung$`));
    assert.ok(findByText(wrap, 'Mails: „Rechnung“'), 'the card says what was searched');
    const row = wrap.children[0].children[2].children[0];
    assert.match(row.className, /myai-mail-row unread/, 'the row of the mail area, unread is bold');
    await row.click(); await tick();
    assert.ok(findByText(wrap, 'Persönlicher Text <b>nur Text</b>'), 'mail text is only text');
    await findByText(wrap, 'Antworten').click(); await tick();
    assert.deepEqual(replies, [{accountId:id, messageId:'one', subject:'Rechnung'}]);
    assert.equal(wrap.children.length, 1, 'no second card: the old „Postfächer laden“ card is gone for a plain search');
    assert.equal(findByText(wrap, 'Postfächer laden'), null);
  } finally { Object.assign(globalThis, old); }
});

test('account load errors can be retried and language is passed to local analysis', async () => {
  const old = {document:globalThis.document, Option:globalThis.Option, fetch:globalThis.fetch};
  globalThis.document = {createElement:tag => new Element(tag)};
  globalThis.Option = class extends Element { constructor(label, value) { super('option'); this.textContent = label; this.value = value; } };
  const calls = [];
  globalThis.fetch = async (url, options) => {
    calls.push({url, options});
    if (calls.length === 1) return {ok:false, json:async () => ({detail:'Vorübergehend nicht erreichbar'})};
    if (url.endsWith('/accounts')) return {ok:true, json:async () => ({accounts:[{id:'mail-test', label:'Test'}]})};
    return {ok:true, json:async () => ({kind:'clarify', text:'Bitte genauer angeben.'})};
  };
  try {
    const wrap = new Element('div');
    mountMailCards(wrap, {role:'assistant', metadata:{mail_query:{question:'Summarize my mail', language:'en'}}});
    await tick();
    assert.ok(find(wrap, 'Vorübergehend nicht erreichbar'));
    await find(wrap, 'Postfächer laden').click();
    await find(wrap, 'Mails suchen').click(); await tick();
    assert.equal(JSON.parse(calls[2].options.body).language, 'en');
  } finally { Object.assign(globalThis, old); }
});
