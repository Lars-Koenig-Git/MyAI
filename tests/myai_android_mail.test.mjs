import test from 'node:test';
import assert from 'node:assert/strict';
import {
  androidMailForeground,
  androidMailReadPath,
  androidMailSendHandoff,
  mailSendReturnAccount,
  startAndroidMailChecks,
} from '../myai/web/js/myaiAndroidMail.js';

const google = {id:`mail-${'a'.repeat(64)}`, provider:'google'};
const outlook = {id:`mail-${'b'.repeat(64)}`, provider:'microsoft'};

test('Android mail read handoff is provider-specific and rejects unsupported providers', () => {
  assert.equal(androidMailReadPath('google'), '/myai/android/mail-google');
  assert.equal(androidMailReadPath('microsoft'), '/myai/android/mail-microsoft');
  assert.equal(androidMailReadPath('other'), null);
});

test('send handoff binds the route to the selected Gmail or Outlook account', () => {
  assert.deepEqual(androidMailSendHandoff(google), {
    accountId:google.id,
    path:`/myai/android/mail-google-send/${google.id}`,
  });
  assert.deepEqual(androidMailSendHandoff(outlook), {
    accountId:outlook.id,
    path:`/myai/android/mail-microsoft-send/${outlook.id}`,
  });
  assert.equal(androidMailSendHandoff({...google, id:'new'}), null);
  assert.equal(androidMailSendHandoff({...google, provider:'other'}), null);
});

test('send return restores only the account that started the grant when several exist', () => {
  const accounts = [google, outlook, {...google, id:`mail-${'c'.repeat(64)}`}];
  assert.equal(mailSendReturnAccount(accounts, outlook.id), outlook);
  assert.equal(mailSendReturnAccount(accounts, google.id), google);
  assert.equal(mailSendReturnAccount(accounts, `mail-${'d'.repeat(64)}`), null);
  assert.equal(mailSendReturnAccount(accounts, 'invalid'), null);
});

test('Android mail rules run independently of the open workspace and stop on Activity pause or page hide', () => {
  const window = new EventTarget();
  const document = new EventTarget();
  document.visibilityState = 'visible';
  let timer = null;
  window.setInterval = (fn, delay) => {
    assert.equal(delay, 60_000);
    assert.equal(timer, null);
    timer = fn;
    return 1;
  };
  window.clearInterval = () => { timer = null; };
  let checks = 0;
  let aborted = false;
  startAndroidMailChecks(window, document, () => { checks++; aborted = false; }, () => { aborted = true; });
  assert.equal(checks, 0);
  assert.equal(androidMailForeground(window, document), false);
  window.__myaiAndroidForeground = true;
  window.dispatchEvent(new Event('myai:android-foreground'));
  window.dispatchEvent(new Event('myai:android-foreground'));
  assert.equal(checks, 1);
  timer();
  assert.equal(checks, 2);
  window.__myaiAndroidForeground = false;
  window.dispatchEvent(new Event('myai:android-foreground'));
  assert.equal(timer, null);
  assert.equal(aborted, true);
  window.__myaiAndroidForeground = true;
  document.visibilityState = 'hidden';
  window.dispatchEvent(new Event('myai:android-foreground'));
  assert.equal(checks, 2);
  document.visibilityState = 'visible';
  document.dispatchEvent(new Event('visibilitychange'));
  assert.equal(checks, 3);
  window.dispatchEvent(new Event('pagehide'));
  window.dispatchEvent(new Event('myai:android-foreground'));
  assert.equal(timer, null);
  assert.equal(aborted, true);
  window.dispatchEvent(new Event('pageshow'));
  assert.equal(checks, 4);
});
