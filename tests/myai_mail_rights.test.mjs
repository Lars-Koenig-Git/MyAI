import test from 'node:test';
import assert from 'node:assert/strict';
import { applyMailRights, currentMailRights } from '../myai/web/js/myaiMailRights.js';

const id = `mail-${'a'.repeat(64)}`;
const path = `/api/myai/mail/accounts/${id}`;

function fake(replies = {}) {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push([options.method || 'GET', url, options.body]);
    const body = replies[`${options.method || 'GET'} ${url}`] ?? {};
    return {ok:true, json:async () => body};
  };
  return {calls, fetchImpl};
}

test('two missing rights go into one sign-in; nothing else is touched', async () => {
  const account = {id, provider:'google', send_enabled:false, modify_enabled:false};
  const {calls, fetchImpl} = fake({[`POST ${path}/send-access?also=modify`]: {authorization_url:'https://accounts.google.com/x'}});
  const next = await applyMailRights(account, {read:true, send:true, modify:true}, {read:true, fetchImpl});
  assert.deepEqual(next, {signIn:'https://accounts.google.com/x', provider:'Google'});
  assert.deepEqual(calls.map(([method, url]) => `${method} ${url}`), [`POST ${path}/send-access?also=modify`]);
});

test('unticking takes back only that right and the reading switch is saved once', async () => {
  const account = {id, provider:'microsoft', send_enabled:true, modify_enabled:true};
  const {calls, fetchImpl} = fake();
  // MyAI stops at once; the answer names the provider where the access can be removed for good.
  assert.deepEqual(await applyMailRights(account, {read:false, send:false, modify:true}, {read:true, fetchImpl}),
    {revoked:['send'], provider:'Microsoft'});
  assert.deepEqual(calls.map(([method, url, body]) => [method, url, body]), [
    ['PUT', '/api/myai/assistant/context/preferences/myai_allow_mail', '{"value":false}'],
    ['DELETE', `${path}/send-access`, undefined],
  ]);
  assert.deepEqual(currentMailRights(account, false), {read:false, send:false, modify:true});
});

test('an IMAP mailbox needs no sign-in, also not on a phone', async () => {
  const account = {id, provider:'imap', send_enabled:true, modify_enabled:false};
  const {fetchImpl} = fake({[`POST ${path}/modify-access`]: {modify_enabled:true}});
  assert.deepEqual(await applyMailRights(account, {read:true, send:true, modify:true}, {read:true, platform:'android', fetchImpl}), {});
  assert.equal(account.modify_enabled, true);
});

test('Android asks for one right at a time from a tap; an expired grant counts as missing', async () => {
  const account = {id, provider:'google', send_enabled:true, send_reconnect:true, modify_enabled:false};
  const {calls, fetchImpl} = fake();
  const next = await applyMailRights(account, {read:true, send:true, modify:true}, {read:true, platform:'android', fetchImpl});
  assert.deepEqual(next, {android:`/myai/android/mail-google-send/${id}`, provider:'Google'});
  assert.deepEqual(calls, []);
  await assert.rejects(applyMailRights({...account, id:'new'}, {read:true, send:true, modify:false},
    {read:true, platform:'android', fetchImpl}));
});

test('the question before sending own mails is on unless the person switched it off', async () => {
  const {readSendQuestion, saveSendQuestion} = await import('../myai/web/js/myaiMailRights.js');
  const url = '/api/myai/mail/send-question';
  assert.equal(await readSendQuestion(fake({[`GET ${url}`]: {ask:false}}).fetchImpl), false);
  // Anything but a clear „aus“ asks.
  for (const answer of [{ask:true}, {}, {ask:null}, {ask:'false'}]) {
    assert.equal(await readSendQuestion(fake({[`GET ${url}`]: answer}).fetchImpl), true);
  }
  const {calls, fetchImpl} = fake();
  await saveSendQuestion(false, fetchImpl);
  await saveSendQuestion(true, fetchImpl);
  assert.deepEqual(calls, [['PUT', url, '{"ask":false}'], ['PUT', url, '{"ask":true}']]);
  // A failed save is an error, so the switch can go back to what is stored.
  await assert.rejects(saveSendQuestion(false, async () => ({ok:false, json:async () => ({})})));
});
