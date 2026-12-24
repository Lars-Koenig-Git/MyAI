// Verbindungen: what a row says, which sign-in pages may be opened, and the way back from them.
import assert from 'node:assert/strict';
import test from 'node:test';
import {handleServiceReturn, safeSignInUrl, serviceState} from '../myai/web/js/myaiServices.js';

test('a row says in everyday words what the connection needs', () => {
  assert.equal(serviceState(null).text, 'Nicht verbunden');
  assert.equal(serviceState({state: 'ok', resting: 0}).text, 'Verbunden');
  assert.equal(serviceState({state: 'reconnect', resting: 0}).text, 'Bitte neu verbinden');
  assert.equal(serviceState({state: 'ok', resting: 2}).text, '2 Neuerungen warten auf dich');
});

test('only a safe sign-in page is opened', () => {
  assert.equal(safeSignInUrl('https://dienst.example/anmelden?x=1'), 'https://dienst.example/anmelden?x=1');
  assert.equal(safeSignInUrl('http://127.0.0.1:9000/a'), 'http://127.0.0.1:9000/a');
  for (const value of ['javascript:alert(1)', 'http://dienst.example/', 'data:text/html,x', '', undefined]) {
    assert.equal(safeSignInUrl(value), '', String(value));
  }
});

test('the way back from the sign-in opens Verbindungen and clears the address', () => {
  const opened = [], said = [], replaced = [];
  const history = {replaceState: (_state, _title, url) => replaced.push(url)};
  const at = search => ({search, pathname: '/', hash: ''});
  assert.equal(handleServiceReturn(tab => opened.push(tab), text => said.push(text), at('?x=1'), history), false);
  assert.equal(handleServiceReturn(tab => opened.push(tab), text => said.push(text), at('?service_connected=1&x=1'), history), true);
  handleServiceReturn(tab => opened.push(tab), text => said.push(text), at('?service_error=1'), history);
  assert.deepEqual(opened, ['connections', 'connections']);
  assert.deepEqual(replaced, ['/?x=1', '/']);
  assert.equal(said[0], 'Verbunden.');
  assert.match(said[1], /nicht geklappt/);
});
