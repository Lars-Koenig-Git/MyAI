import test from 'node:test';
import assert from 'node:assert/strict';
import { MAIL_GUIDES, mailGuide, stepTitle } from '../myai/web/js/myaiMailGuide.js';

test('every mailbox is at most three steps away, the last one takes the password', () => {
  for (const [name, {steps}] of Object.entries(MAIL_GUIDES)) {
    assert.ok(steps.length >= 1 && steps.length <= 3, name);
    const last = steps.at(-1);
    if (last.end) {
      assert.ok(last.link && !last.password && !last.signIn && steps.length === 1, name);
      continue;
    }
    assert.ok(['google', 'microsoft'].includes(name) ? last.signIn && last.provider === name && !last.password : last.password, name);
    for (const step of steps.slice(0, -1)) assert.ok(step.link && !step.password, name);
    for (const step of steps) if (step.link) assert.equal(new URL(step.link.href).protocol, 'https:', name);
  }
});

test('Gmail without Google’s sign-in goes through two-step sign-in and the app password page of Google', () => {
  const guide = mailGuide('gmail');
  assert.deepEqual(guide.steps.map(step => step.link?.href),
    ['https://myaccount.google.com/signinoptions/twosv', 'https://myaccount.google.com/apppasswords', undefined]);
  assert.equal(stepTitle(guide, 2), 'Schritt 3 von 3: Füge sie hier ein.');
  assert.equal(guide.own, false);
});

test('a single step carries no number, and an unknown address asks for the settings', () => {
  assert.equal(stepTitle(mailGuide('other'), 0), 'Gib hier dein Mail-Passwort ein.');
  const unknown = mailGuide('other', false);
  assert.match(stepTitle(unknown, 0), /Rechenzentrum/);
  assert.ok(unknown.own && unknown.steps[0].password);
  assert.equal(mailGuide('etwas-neues').steps, MAIL_GUIDES.other.steps);
});

test('Outlook without a sign-in at Microsoft says so in one sentence and points to the forwarding page', () => {
  const guide = mailGuide('microsoftNone');
  assert.equal(guide.steps.length, 1);
  assert.match(stepTitle(guide, 0), /kein Passwort für andere Programme/);
  assert.match(stepTitle(guide, 0), /an ein anderes Postfach weiter/);
  assert.equal(new URL(guide.steps[0].link.href).hostname, 'support.microsoft.com');
  assert.ok(!guide.steps[0].password && !guide.steps[0].signIn);
});
