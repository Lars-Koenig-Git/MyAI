// Was darf MyAI mit deinen Mails? (U5 E): the same three ticks when a mailbox is connected,
// in the mail window under ⋯ and in Einstellungen → Protokoll. They set the existing rights:
// the switch "Mails lesen" for MyAI's model (all mailboxes) and, per mailbox, the permission
// to send and the permission to tidy up. Only the person's ticks change them, never mail text.

const MAIL = '/api/myai/mail';
const READ = '/api/myai/assistant/context/preferences/myai_allow_mail';
// After a provider sign-in the mail window selects this mailbox again.
export const PENDING_MAIL_SEND = 'myai.android.mail.send.account';
export const PENDING_MAIL_READ = 'myai.mail.read.account';
export const PENDING_MAIL_KNOWN = 'myai.mail.known.accounts';
// The ticks chosen while connecting, applied once the sign-in came back.
export const PENDING_MAIL_RIGHTS = 'myai.mail.rights';

export const MAIL_RIGHTS = [
  {name:'read', label:'Lesen und zusammenfassen',
    hint:'Im Chat, in Automationen und im Mailfenster. Gilt für alle Postfächer.'},
  {name:'send', label:'Antworten vorbereiten – senden nur nach deinem Klick',
    hint:'Vor dem Senden siehst du immer die fertige Mail. Einzige Ausnahme: eine Abwesenheit, die du in Automationen einrichtest.'},
  {name:'modify', label:'Aufräumen (archivieren, löschen, als gelesen markieren)',
    hint:'Nur wenn du im Mailfenster darauf klickst. Gelöschtes landet im Papierkorb.'},
];
export const DEFAULT_MAIL_RIGHTS = {read:true, send:true, modify:false};
const GRANTS = ['send', 'modify'];
const PROVIDERS = {google:'Google', microsoft:'Microsoft'};
// Where a person removes MyAI's access at the provider itself (MyAI does not revoke there).
const PROVIDER_PAGES = {
  google:[['Google-Konto: Verbindungen', 'https://myaccount.google.com/connections']],
  microsoft:[['Microsoft-Konto (privat)', 'https://account.live.com/consent/Manage'],
    ['Arbeits- oder Schulkonto', 'https://myapps.microsoft.com']],
};

export function mailRightsFieldset(values = DEFAULT_MAIL_RIGHTS, {legend = 'Was darf MyAI mit deinen Mails?', only = null} = {}) {
  const fieldset = document.createElement('fieldset');
  fieldset.className = 'myai-mail-rights';
  fieldset.dataset.mailRights = '';
  const title = document.createElement('legend');
  title.textContent = legend;
  fieldset.append(title);
  for (const right of MAIL_RIGHTS) {
    if (only && !only.includes(right.name)) continue;
    const row = document.createElement('label');
    row.className = 'myai-mail-right';
    const box = document.createElement('input');
    box.type = 'checkbox';
    box.name = right.name;
    box.checked = Boolean(values[right.name]);
    const text = document.createElement('span');
    const label = document.createElement('strong');
    label.textContent = right.label;
    const hint = document.createElement('small');
    hint.textContent = right.hint;
    text.append(label, hint);
    row.append(box, text);
    fieldset.append(row);
  }
  return fieldset;
}

export function chosenMailRights(fieldset) {
  const ticked = name => Boolean(fieldset.querySelector(`input[name="${name}"]`)?.checked);
  return {read:ticked('read'), send:ticked('send'), modify:ticked('modify')};
}

async function request(fetchImpl, url, options) {
  const response = await fetchImpl(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das ging gerade nicht. Bitte erneut versuchen.');
  return data;
}

export async function readMailRight(fetchImpl = fetch) {
  return (await request(fetchImpl, READ)).value === true;  // anything else blocks (U5 B)
}

export async function saveReadMailRight(value, fetchImpl = fetch) {
  await request(fetchImpl, READ, {method:'PUT', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({value:Boolean(value)})});
}

// The question before sending a mail the person wrote alone (myai/mail_compose.py). It is on until
// they tick „Nicht wieder fragen“ in the mail window. Mails MyAI drafted or changed always ask.
const SEND_QUESTION = `${MAIL}/send-question`;
export async function readSendQuestion(fetchImpl = fetch) {
  return (await request(fetchImpl, SEND_QUESTION)).ask !== false;
}

export async function saveSendQuestion(ask, fetchImpl = fetch) {
  await request(fetchImpl, SEND_QUESTION, {method:'PUT', headers:{'Content-Type':'application/json'},
    body:JSON.stringify({ask:Boolean(ask)})});
}

// Einstellungen → Mail und Kalender: the place to switch that question on again (or off).
export function mountSendQuestion(panel, fetchImpl = fetch) {
  const box = panel?.querySelector('[data-mail-send-question]');
  const status = panel?.querySelector('[data-mail-send-question-status]');
  if (!box || !status) return;
  let saved = true, shown = false;
  async function load() {
    box.disabled = true;
    try {
      saved = box.checked = await readSendQuestion(fetchImpl);
      box.disabled = false;
      status.textContent = '';
    } catch { status.textContent = 'Die Einstellung konnte nicht geladen werden.'; }
  }
  box.addEventListener('change', async () => {
    const wanted = box.checked;
    box.disabled = true;
    status.textContent = 'Wird gespeichert …';
    try {
      await saveSendQuestion(wanted, fetchImpl);
      saved = wanted;
      status.textContent = 'Gespeichert.';
    } catch {
      box.checked = saved;
      status.textContent = 'Die Einstellung konnte nicht gespeichert werden.';
    }
    box.disabled = false;
  });
  // Read again each time the panel opens: the tick in the mail window may have changed it.
  const opened = () => {
    const visible = !panel.classList.contains('hidden');
    if (visible && !shown) void load();
    shown = visible;
  };
  new MutationObserver(opened).observe(panel, {attributes:true, attributeFilter:['class']});
  opened();
}
if (typeof document !== 'undefined') mountSendQuestion(document.querySelector('[data-settings-panel="integrations"]'));

export function currentMailRights(account, read) {
  return {
    read:Boolean(read),
    send:Boolean(account?.send_enabled) && !account?.send_reconnect,
    modify:Boolean(account?.modify_enabled) && !account?.modify_reconnect,
  };
}

// Sets the ticks. Returns what is left: nothing, a sign-in page (both rights in one sign-in)
// or, on Android, the app's own sign-in for one right, which it accepts only from a tap.
export async function applyMailRights(account, wanted, {read, platform = 'desktop', fetchImpl = fetch} = {}) {
  if (typeof read === 'boolean' && wanted.read !== read) await saveReadMailRight(wanted.read, fetchImpl);
  if (!account) return {};
  const path = `${MAIL}/accounts/${encodeURIComponent(account.id)}`;
  const have = currentMailRights(account, read);
  const revoked = [];
  for (const grant of GRANTS) {
    if (wanted[grant] || !account[`${grant}_enabled`]) continue;
    await request(fetchImpl, `${path}/${grant}-access`, {method:'DELETE'});
    account[`${grant}_enabled`] = false;
    revoked.push(grant);
  }
  const missing = GRANTS.filter(grant => wanted[grant] && !have[grant]);
  // MyAI stops using a right at once; the provider keeps it until the person removes it there.
  const taken = revoked.length && PROVIDERS[account.provider] ? {revoked, provider:PROVIDERS[account.provider]} : {};
  if (!missing.length) return taken;
  if (platform === 'android' && PROVIDERS[account.provider]) {
    if (!/^mail-[a-f0-9]{64}$/.test(account.id || '')) throw new Error('Dieses Postfach kann hier nichts freigeben.');
    return {android:`/myai/android/mail-${account.provider}-${missing[0]}/${account.id}`, provider:PROVIDERS[account.provider]};
  }
  const also = missing[1] ? `?${new URLSearchParams({also:missing[1]})}` : '';
  const data = await request(fetchImpl, `${path}/${missing[0]}-access${also}`, {method:'POST'});
  if (data.authorization_url) return {signIn:data.authorization_url, provider:PROVIDERS[account.provider] || 'dem Anbieter'};
  for (const grant of missing) if (data[`${grant}_enabled`]) account[`${grant}_enabled`] = true;
  return {};
}

// Says what a saved change means; after taking a right back, where to remove it at the provider too.
export function showSavedRights(status, account, revoked) {
  status.replaceChildren('Gespeichert.');
  const pages = revoked?.length ? PROVIDER_PAGES[account?.provider] : null;
  if (!pages) return;
  status.append(` MyAI nutzt das nicht mehr. Ganz entziehen kannst du es bei ${PROVIDERS[account.provider]}: `);
  pages.forEach(([label, href], index) => {
    const link = document.createElement('a');
    link.href = href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    link.textContent = label;
    status.append(...(index ? [' oder ', link] : [link]));
  });
  status.append('.');
}

// rights: on Android the ticks still to come, offered again after this sign-in.
export function goToMailSignIn(url, accountId, rights = null) {
  try {
    if (rights) window.sessionStorage.setItem(PENDING_MAIL_RIGHTS, JSON.stringify(rights));
    else window.sessionStorage.removeItem(PENDING_MAIL_RIGHTS);
    window.sessionStorage.setItem(PENDING_MAIL_SEND, accountId);
    window.sessionStorage.removeItem(PENDING_MAIL_READ);
    window.sessionStorage.removeItem(PENDING_MAIL_KNOWN);
  } catch (_) {}
  window.location.assign(url);
}

// The ticks for one mailbox with "Speichern"; rights needing the provider open its sign-in.
// values: ticks to show instead of the current rights, e.g. those chosen before an Android sign-in.
export function mountMailRights(container, {account, read, values = null, platform = 'desktop', fetchImpl = fetch, onSaved = () => {}}) {
  const fieldset = mailRightsFieldset(values || currentMailRights(account, read), account ? {} : {only:['read']});
  const save = document.createElement('button');
  save.type = 'button';
  save.className = 'myai-mail-rights-save';
  save.dataset.mailRightsSave = '';
  save.textContent = 'Speichern';
  const status = document.createElement('p');
  status.className = 'myai-mail-rights-status';
  status.setAttribute('role', 'status');
  container.replaceChildren(fieldset, save, status);
  save.addEventListener('click', async () => {
    save.disabled = true;
    status.textContent = 'Wird gespeichert …';
    try {
      const wanted = chosenMailRights(fieldset);
      const next = await applyMailRights(account, wanted, {read, platform, fetchImpl});
      read = wanted.read;
      if (next.signIn) {
        status.textContent = `${next.provider} fragt jetzt einmal nach deiner Erlaubnis.`;
        goToMailSignIn(next.signIn, account.id);
        return;
      }
      if (next.android) {
        status.textContent = `${next.provider} fragt noch einmal nach deiner Erlaubnis.`;
        const go = document.createElement('button');
        go.type = 'button';
        go.textContent = `Weiter zu ${next.provider}`;
        // The app starts its sign-in only straight from this tap.
        go.addEventListener('click', () => goToMailSignIn(next.android, account.id, wanted));
        status.append(' ', go);
        return;
      }
      showSavedRights(status, account, next.revoked);
      onSaved(wanted, next);
    } catch (error) {
      status.textContent = error.message;
    } finally {
      save.disabled = false;
    }
  });
  return {fieldset, save, status};
}

// Einstellungen → Protokoll: the same ticks for each mailbox, from the same source.
// notice: {id, revoked} of the block saved last, shown again after drawing.
export async function renderMailRightsSettings(container, fetchImpl = fetch, notice = null) {
  if (!container) return;
  let accounts, read, platform;
  try {
    const data = await request(fetchImpl, `${MAIL}/accounts`);
    accounts = data.accounts || [];
    platform = data.platform === 'android' ? 'android' : 'desktop';
    read = await readMailRight(fetchImpl);
  } catch {
    container.textContent = 'Die Mail-Rechte konnten nicht geladen werden.';
    return;
  }
  const blocks = (accounts.length ? accounts : [null]).map(account => {
    const block = document.createElement('section');
    block.className = 'myai-mail-rights-account';
    const title = document.createElement('h3');
    title.textContent = account ? `Mail: ${account.label}` : 'Mail (noch kein Postfach verbunden)';
    const body = document.createElement('div');
    block.append(title, body);
    // Reading counts for every mailbox, so all blocks are drawn again after a change.
    const id = account?.id || 'read';
    const shown = mountMailRights(body, {account, read, platform, fetchImpl,
      onSaved: (_, next) => { void renderMailRightsSettings(container, fetchImpl, {id, revoked:next.revoked}); }});
    if (notice?.id === id) showSavedRights(shown.status, account, notice.revoked);
    return block;
  });
  container.replaceChildren(...blocks);
}
