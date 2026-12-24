import { readFileSync } from 'node:fs';
import test from 'node:test';
import assert from 'node:assert/strict';
import {FakeElement, allTexts, findByText, tick} from './support/fakeDom.mjs';

// The cards import the shared module with a cache tag (?v=…); the test must use that same module instance.
const liveTag = readFileSync(new URL('../myai/web/js/myaiChatTodoCards.js', import.meta.url), 'utf8').match(/myaiMiniLive\.js(\?v=\w+)?'/)?.[1] || '';
const live = await import('../myai/web/js/myaiMiniLive.js' + liveTag);
const {mailCards, listUrls, mergeMessages, bigView} = await import('../myai/web/js/myaiMiniMail.js');
const {weekDays, eventDayKeys, eventsOnDay, mountWeekStrip} = await import('../myai/web/js/myaiMiniCalendar.js');

const ACCOUNT = 'mail-' + 'a'.repeat(64);
const OTHER = 'mail-' + 'b'.repeat(64);
const search = {exit_code: 0, chat_cards: {kind: 'mail', accounts: [{id: ACCOUNT, name: 'Privat'}, {id: OTHER, name: 'Arbeit'}],
  filters: {query: 'Klara', sender: '', folder: 'all', unread: true, since: '2026-11-30'}, limit: 5}};

test('mail cards keep only valid searches and valid opened mails, at most three', () => {
  const cards = mailCards([
    search,
    {exit_code: 0, chat_cards: {kind: 'mail', open: {account_id: ACCOUNT, message_id: 'm1'}}},
    {exit_code: 0, chat_cards: {kind: 'mail', open: {account_id: 'mail-x', message_id: 'm1'}}},
    {exit_code: 1, chat_cards: search.chat_cards},
    {exit_code: 0, chat_cards: {kind: 'mail', accounts: [{id: '../etc', name: 'x'}], filters: {}}},
    {exit_code: 0, chat_cards: {kind: 'todo', ids: ['a']}},
  ]);
  assert.equal(cards.length, 2);
  assert.deepEqual(cards[1], {open: {account_id: ACCOUNT, message_id: 'm1'}});
  assert.deepEqual(cards[0].filters, {query: 'Klara', sender: '', folder: 'all', unread: true, since: '2026-11-30'});
  const many = Array.from({length: 6}, () => search);
  assert.equal(mailCards(many).length, 3);
  assert.deepEqual(mailCards(null), []);
});

test('the list asks every mailbox live with the search of the card', () => {
  const [card] = mailCards([search]);
  const urls = listUrls(card, 'Europe/Berlin');
  assert.equal(urls.length, 2);
  assert.equal(urls[0].url, `/api/myai/mail/accounts/${ACCOUNT}/messages?limit=5&folder=all&tz=Europe%2FBerlin&query=Klara&since=2026-11-30&unread=true`);
  assert.equal(urls[1].account.name, 'Arbeit');
});

test('mails of all mailboxes come newest first and are cut to the limit', () => {
  const a = {id: ACCOUNT, name: 'Privat'}, b = {id: OTHER, name: 'Arbeit'};
  const merged = mergeMessages([
    {account: a, messages: [{id: '1', date: 'Tue, 01 Dec 2026 09:00:00 +0000'}, {id: '2', received: '2026-11-20T09:00:00Z'}]},
    {account: b, messages: [{id: '3', received: '2026-12-02T09:00:00Z'}]},
    {account: b, messages: undefined},
  ], 2);
  assert.deepEqual(merged.map(message => [message.id, message.accountId]), [['3', OTHER], ['1', ACCOUNT]]);
});

test('„Vergrößern“ carries the same search into the mail area, in the mailbox of the hits', () => {
  const [card, opened] = mailCards([search, {exit_code: 0, chat_cards: {kind: 'mail', open: {account_id: OTHER, message_id: 'm9'}}}]);
  assert.deepEqual(bigView(card, {accountId: OTHER}), {account: OTHER, folder: 'all', query: 'Klara', sender: '', since: '2026-11-30', unread: true});
  assert.deepEqual(bigView(card, {accountId: OTHER, messageId: 'x'}).open, {account: OTHER, id: 'x'});
  assert.deepEqual(bigView(opened), {account: OTHER, folder: 'all', open: {account: OTHER, id: 'm9'}});
});

test('the week runs Monday to Sunday and covers multi-day and all-day appointments', () => {
  assert.deepEqual(weekDays('2026-12-05'), ['2026-11-30', '2026-12-01', '2026-12-02', '2026-12-03', '2026-12-04', '2026-12-05', '2026-12-06']);
  assert.equal(weekDays('2026-12-07')[0], '2026-12-07');
  assert.deepEqual(eventDayKeys({all_day: true, dtstart: '2026-12-21', dtend: '2026-12-24'}), ['2026-12-21', '2026-12-22', '2026-12-23']);
  assert.deepEqual(eventDayKeys({all_day: false, dtstart: '2026-12-04T22:00:00', dtend: '2026-12-05T06:30:00'}), ['2026-12-04', '2026-12-05']);
  assert.deepEqual(eventDayKeys({all_day: false, dtstart: 'kaputt'}), []);
  const events = [{summary: 'b', dtstart: '2026-12-07T10:00:00', dtend: '2026-12-07T11:00:00'}, {summary: 'a', dtstart: '2026-12-07', dtend: '2026-12-08', all_day: true},
    {summary: 'c', dtstart: '2026-12-08T10:00:00', dtend: '2026-12-08T11:00:00'}];
  assert.deepEqual(eventsOnDay(events, '2026-12-07').map(event => event.summary), ['a', 'b'], 'all-day first');
});

test('registered small views reload on a change; one that left the page is dropped', async () => {
  const kept = {isConnected: true}, gone = {isConnected: false};
  const seen = [];
  live.registerMini(kept, () => seen.push('kept'), 'tasks');
  live.registerMini(gone, () => seen.push('gone'), 'tasks');
  live.registerMini(kept, () => seen.push('mail'), 'mail');
  live.refreshMinis('tasks', {force: true});
  await tick();
  assert.deepEqual(seen, ['kept']);
  seen.length = 0;
  live.refreshMinis();
  await tick();
  assert.deepEqual(seen, [], 'without a real change a view that just loaded does not load again');
  live.refreshMinis('', {force: true});
  await tick();
  assert.deepEqual(seen.sort(), ['kept', 'mail']);
});

test('the week strip shows the live calendar, a tapped day and an expanded appointment as text', async () => {
  const old = {document: globalThis.document, fetch: globalThis.fetch};
  globalThis.document = {createElement: tag => new FakeElement(tag)};
  const calls = [];
  globalThis.fetch = async url => {
    calls.push(url);
    return {ok: true, json: async () => ({events: [
      {uid: 'z', summary: '<b>Zahnarzt</b>', dtstart: '2026-12-07T08:30:00', dtend: '2026-12-07T09:15:00', location: 'Testpraxis', calendar: 'Personal', color: '#ff0000'},
      {uid: 'u', summary: 'Urlaub', dtstart: '2026-12-08', dtend: '2026-12-10', all_day: true},
    ]})};
  };
  try {
    const card = new FakeElement('section');
    const head = new FakeElement('div');
    mountWeekStrip(card, '2026-12-07', {head});
    await tick(); await tick();
    assert.equal(calls[0], '/api/calendar/events?start=2026-12-07&end=2026-12-14');
    const [root] = card.children;
    const bar = root.children[0];
    assert.equal(bar.children.length, 7);
    assert.match(bar.children[0].className, /is-anchor/);
    assert.match(bar.children[0].className, /is-selected/);
    assert.ok(allTexts(root).includes('<b>Zahnarzt</b>'), 'an appointment title is only text');
    assert.ok(findByText(head, 'Vergrößern'), 'the card head got „Vergrößern“');
    // Tapping Tuesday lists its appointment (all-day Urlaub); tapping the line opens its details.
    bar.children[1].click(); await tick();
    const line = root.children[2].children[0].children[0];
    assert.ok(allTexts(line).includes('Urlaub') && allTexts(line).includes('Ganztägig'));
    bar.children[0].click();
    const zahn = root.children[2].children[0];
    assert.equal(zahn.children[1].hidden, true);
    zahn.children[0].click();
    assert.equal(zahn.children[1].hidden, false);
    assert.ok(allTexts(zahn.children[1]).includes('Testpraxis') && allTexts(zahn.children[1]).includes('Privat'));
  } finally { Object.assign(globalThis, old); }
});

test('„Vergrößern“ opens the tab with the view of the card and the wording of the offer', () => {
  const old = {document: globalThis.document, window: globalThis.window};
  globalThis.document = {createElement: tag => new FakeElement(tag)};
  const opened = [];
  globalThis.window = {myaiTabs: {open: (...args) => opened.push(args)}};
  try {
    let active = true;
    const button = live.enlargeButton('mail', () => ({query: 'Klara'}), {offerLabel: () => 'Suche auf „Klara“ setzen', isActive: () => active});
    assert.equal(button.textContent, 'Vergrößern');
    button.click();
    assert.deepEqual(opened, [['mail', {query: 'Klara'}, {offerLabel: 'Suche auf „Klara“ setzen'}]]);
    active = false;
    button.click();
    assert.equal(opened.length, 1, 'an old chat view opens nothing');
  } finally { Object.assign(globalThis, old); }
});

test('the small task list follows the tasks window and ticking a task tells the window', async () => {
  const old = {document: globalThis.document, window: globalThis.window, fetch: globalThis.fetch};
  const events = [];
  globalThis.window = {dispatchEvent: event => events.push([event.type, event.detail])};
  globalThis.document = {createElement: tag => new FakeElement(tag), querySelectorAll: () => []};
  let status = 'todo';
  const puts = [];
  globalThis.fetch = async (url, options = {}) => {
    if (options.method === 'PUT') { puts.push(JSON.parse(options.body)); status = JSON.parse(options.body).board_status; }
    return {ok: true, json: async () => ({id: 'task-1', title: 'Zahnarzt anrufen', board_status: status, items: []})};
  };
  try {
    const {mountTodoCards} = await import('../myai/web/js/myaiChatTodoCards.js');
    const wrap = new FakeElement('div');
    mountTodoCards(wrap, [{exit_code: 0, chat_cards: {kind: 'todo', ids: ['task-1']}}], {isActive: () => true});
    await tick(); await tick();
    const [card] = wrap.children;
    assert.ok(findByText(card, 'Vergrößern'), 'the task card can be enlarged');
    const row = () => card.children[1].children[0];
    const box = () => row().children[0].children[0].children[0];
    assert.equal(box().checked, false);
    // The person ticks the task in the tasks window: the card shows it without reloading the page.
    status = 'done';
    live.refreshMinis('tasks', {force: true});
    await tick(); await tick();
    assert.equal(box().checked, true, 'the card follows the change made elsewhere');
    // Ticking in the card saves it and announces the change, so an open tasks window reloads.
    box().checked = false;
    await box().listeners.change();
    assert.deepEqual(puts, [{board_status: 'todo'}]);
    assert.deepEqual(events.at(-1), ['myai:data-changed', {app: 'tasks'}]);
  } finally { Object.assign(globalThis, old); }
});
