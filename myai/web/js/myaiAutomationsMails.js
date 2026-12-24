// Automationen: Nachfassen, the mails sent to an address; one of them makes the difference between
// „eine Mail“ and „die Antwort“.
import { API, options, when } from './myaiAutomationsBasics.js?v=20261223v51';
import { mailKey, stillChosen } from './myaiAutomationState.js?v=20261222v1';

export function createMails(form, {field, quietJson, changed}) {
  let sentMails = [];  // the mails to choose from for a follow-up, as {account, id, subject, date}
  let keptMail = null;  // the mail the opened follow-up already waits for
  let mailsFor = '';
  let mailLoad = 0;

  function fill(chosen) {
    const day = mail => mail.date ? ` · ${when(mail.date)}` : '';
    const known = chosen && !sentMails.some(mail => mailKey(mail) === mailKey(chosen)) ? [chosen] : [];
    options(field('mail'), [['', 'Egal – jede Mail von dieser Adresse zählt'],
      ...[...known, ...sentMails].map(mail => [mailKey(mail), `${mail.subject}${day(mail)}`])], mailKey(chosen));
  }

  async function load(chosen = null) {
    const address = field('sender').value.trim().toLowerCase();
    if (mailsFor === address && !chosen) return;
    mailsFor = address;
    // Only the newest look fills the list: an older one that comes back late changes nothing.
    const turn = ++mailLoad;
    sentMails = [];
    fill(chosen);
    const hint = form.querySelector('[data-mail-hint]');
    hint.textContent = '';
    if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(address)) return;
    hint.textContent = 'Deine gesendeten Mails werden gesucht …';
    const found = await quietJson(`${API}/sent-mails?${new URLSearchParams({address})}`, null);
    if (turn !== mailLoad) return;
    const failed = !found || found.unread?.length;
    hint.textContent = failed ? 'Nicht alle gesendeten Mails ließen sich laden.' : '';
    sentMails = found?.mails || [];
    fill(stillChosen(field('mail').value, [...sentMails, chosen]));
    changed();
  }
  field('sender').addEventListener('change', () => void load());

  return {
    // The mail the opened follow-up already waits for.
    keep(mail) {
      keptMail = mail;
    },
    // A freshly opened form starts without a list; a follow-up with an address looks again.
    reset(isReply, sender) {
      mailsFor = '';
      mailLoad += 1;
      sentMails = [];
      fill(keptMail);
      if (isReply && sender) void load(keptMail);
    },
    chosen() {
      const key = field('mail').value;
      return key ? [keptMail, ...sentMails].find(mail => mail && mailKey(mail) === key) || null : null;
    },
  };
}
