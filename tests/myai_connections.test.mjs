import test from 'node:test';
import assert from 'node:assert/strict';
import { READERS, initConnections, serviceSummary } from '../myai/web/js/myaiConnections.js';

test('mail: no mailbox is not set up, a mailbox that needs a new sign-in is an error', () => {
  assert.deepEqual(READERS.mail({accounts: []}), {state: 'none', text: 'Nicht verbunden'});
  const good = READERS.mail({accounts: [{label: 'anna@example.org', read_reconnect: false}]});
  assert.equal(good.state, 'ok');
  assert.equal(good.text, '1 Postfach verbunden');
  assert.deepEqual(good.items, [{label: 'anna@example.org', state: 'ok', text: 'Verbunden'}]);
  const mixed = READERS.mail({accounts: [{label: 'a@example.org'}, {label: 'b@example.org', read_reconnect: true}]});
  assert.equal(mixed.state, 'error');
  assert.equal(mixed.text, '1 Postfach braucht eine neue Anmeldung');
  assert.deepEqual(mixed.items.map(item => item.state), ['ok', 'error']);
});

test('calendar: a switched-off account does not count, a sync error is shown', () => {
  assert.equal(READERS.calendar({accounts: [{label: 'Alt', enabled: false}]}).state, 'none');
  const ok = READERS.calendar({accounts: [{label: 'Privat', enabled: true, last_sync_error: ''}, {account_email: 'x@example.org'}]});
  assert.equal(ok.state, 'ok');
  assert.equal(ok.text, '2 Kalender verbunden');
  assert.equal(ok.items[1].label, 'x@example.org');
  const bad = READERS.calendar({accounts: [{label: 'Privat', last_sync_error: 'abgelaufen'}]});
  assert.equal(bad.state, 'error');
  assert.equal(bad.items[0].text, 'Abgleich hat nicht geklappt');
});

test('Google Drive: not set up, set up but not connected, connected', () => {
  assert.deepEqual(READERS.drive({configured: false, connected: false}), {state: 'none', text: 'Nicht verbunden'});
  assert.deepEqual(READERS.drive({configured: true, connected: false}), {state: 'none', text: 'Nicht verbunden'});
  assert.deepEqual(READERS.drive({configured: true, connected: true, account_email: 'a@example.org'}),
    {state: 'ok', text: 'Verbunden (a@example.org)'});
});

test('web search and Fachliteratur follow the web switch and a failed check', () => {
  assert.equal(READERS.search({active: null, web_enabled: true}).state, 'none');
  assert.equal(READERS.search({active: 'brave', web_enabled: true}).state, 'ok');
  assert.deepEqual(READERS.search({active: 'brave', web_enabled: false}), {state: 'off', text: 'Verbunden, Webzugriff ist aus'});
  assert.equal(READERS.search({active: 'brave', web_enabled: true, verification: {ok: false}}).state, 'error');
  assert.equal(READERS.literature({configured: false}).state, 'none');
  assert.equal(READERS.literature({configured: true, web_enabled: true, verification: {ok: true}}).state, 'ok');
  assert.equal(READERS.literature({configured: true, web_enabled: true, verification: {ok: false}}).state, 'error');
  assert.equal(READERS.literature({configured: true, web_enabled: false}).state, 'off');
});

function stubRow(service) {
  const nodes = {
    '[data-connection-state]': {dataset: {}, textContent: ''},
    '[data-connection-accounts]': {hidden: true, children: [], replaceChildren(...items) { this.children = items; }},
    '[data-connection-action]': {textContent: 'Verbinden', listener: null, addEventListener(type, fn) { this.listener = fn; }},
  };
  return {dataset: {connection: service}, nodes, querySelector: selector => nodes[selector] || null};
}

test('opening the page loads each state, names the button and leads to the existing place', async () => {
  globalThis.document = {createElement: () => ({dataset: {}, append() {}, set textContent(value) { this.text = value; }})};
  const rows = ['mail', 'drive', 'search'].map(stubRow);
  const attributes = {};
  const panel = {querySelectorAll: () => rows, setAttribute: (name, value) => { attributes[name] = value; },
    removeAttribute: name => { delete attributes[name]; }};
  const listeners = {};
  const modal = {addEventListener: (type, fn) => { listeners[type] = fn; }};
  const answers = {
    '/api/myai/mail/accounts': {accounts: [{label: 'anna@example.org'}]},
    '/api/myai/assistant/backup/google': {configured: true, connected: false},
  };
  const fetched = [];
  const fetchImpl = async url => {
    fetched.push(url);
    return url in answers ? {ok: true, json: async () => answers[url]} : {ok: false, json: async () => ({})};
  };
  const went = [];
  const connections = initConnections(panel, {mail: () => went.push('mail'), drive: () => went.push('drive'),
    search: () => went.push('search')}, {fetchImpl, modal});
  listeners['myai:settings-tab']({detail: 'ai'});
  assert.deepEqual(fetched, [], 'nothing loads while another page is open');
  listeners['myai:settings-tab']({detail: 'connections'});
  const loading = connections.load();
  assert.equal(attributes['aria-busy'], 'true', 'the page says it is checking');
  await loading;
  assert.equal(attributes['aria-busy'], undefined, 'and says when it is done');
  const [mail, drive, search] = rows;
  assert.equal(mail.nodes['[data-connection-state]'].textContent, '1 Postfach verbunden');
  assert.equal(mail.nodes['[data-connection-action]'].textContent, 'Ändern');
  assert.equal(drive.nodes['[data-connection-state]'].textContent, 'Nicht verbunden');
  assert.equal(drive.nodes['[data-connection-action]'].textContent, 'Verbinden');
  assert.equal(search.nodes['[data-connection-state]'].dataset.state, 'unknown');
  assert.equal(search.nodes['[data-connection-state]'].textContent, 'Gerade nicht abrufbar');
  for (const row of [mail, drive, search]) row.nodes['[data-connection-action]'].listener();
  assert.deepEqual(went, ['mail', 'drive', 'search']);
});

test('data service states cover missing key, missing limit, web off and failed check', () => {
  assert.deepEqual(serviceSummary({configured: false}), {state: 'none', text: 'Nicht verbunden'});
  assert.deepEqual(serviceSummary({configured: true, limit: true, month: {limit: null}}), {state: 'none', text: 'Monatsgrenze fehlt'});
  assert.deepEqual(serviceSummary({configured: true, web_enabled: false}), {state: 'off', text: 'Verbunden, Webzugriff aus'});
  assert.deepEqual(serviceSummary({configured: true, verification: {ok: false, message: 'Key falsch'}}), {state: 'error', text: 'Key falsch'});
  assert.deepEqual(serviceSummary({configured: true, limit: true, month: {limit: '5 $'}, web_enabled: true}), {state: 'ok', text: 'Verbunden'});
});
