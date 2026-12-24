// „Postfach verbinden“: the account window, the sign-in at the provider and the rights chosen
// with it.

import { androidMailReadPath, androidMailSendHandoff } from './myaiAndroidMail.js';
import {
  chosenMailRights, mailRightsFieldset, PENDING_MAIL_KNOWN, PENDING_MAIL_READ, PENDING_MAIL_RIGHTS,
  PENDING_MAIL_SEND, readMailRight, saveReadMailRight,
} from './myaiMailRights.js?v=20261209v6';
import { byId, providerIcon, readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import { mailGuide, stepTitle } from './myaiMailGuide.js?v=20261222v15';
import { renderManagedMail } from './myaiMailReader.js?v=20261224v56';
import { SECRET_FIELD } from './myaiSecretField.js?v=20261223v52';

export const MAIL = '/api/myai/mail';
let mailConnectorGeneration = 0;
// PENDING_MAIL_KNOWN: mailboxes known before a new sign-in, so the new one can be shown afterwards.
let knownMailAccounts = null;
export let connectorDialog = null;
// offered: MyAI has a registration and the sign-in may be shown (approved, or the device's own).
let oauthConfig = { google: { offered: false }, microsoft: { offered: false } };
export let managedMailPlatform = 'desktop';

const CONNECT_FAILED = 'Das hat gerade nicht geklappt. Bitte versuche es gleich noch einmal.';

function ensureConnectorDialog() {
  if (connectorDialog?.isConnected) return connectorDialog;
  connectorDialog = document.createElement('div');
  connectorDialog.id = 'myai-account-connector';
  connectorDialog.className = 'modal myai-connector-modal hidden';
  connectorDialog.setAttribute('aria-hidden', 'true');
  connectorDialog.innerHTML = `
    <div class="modal-content myai-connector-dialog" role="dialog" aria-modal="true" aria-labelledby="myai-connector-title">
      <div class="modal-header myai-connector-header">
        <div>
          <span class="myai-brain-eyebrow">Mailkonto</span>
          <h4 id="myai-connector-title">Postfach verbinden</h4>
        </div>
        <button type="button" class="close-btn" data-myai-connector-close aria-label="Schließen">✕</button>
      </div>
      <div class="modal-body myai-connector-body">
        <div class="myai-mail-providers" data-mail-start-only>
          <div data-mail-rights-choice></div>
          <h3 data-mail-choose>Wo liegen deine Mails?</h3>
          <div class="myai-connector-grid" data-mail-choose>
            <button type="button" class="myai-connector-card" data-mail-provider="google">
              ${providerIcon('google')}
              <span><strong>Mit Google anmelden</strong><small>Gmail</small></span>
              <span class="myai-connector-arrow">→</span>
            </button>
            <button type="button" class="myai-connector-card" data-mail-provider="microsoft">
              ${providerIcon('microsoft')}
              <span><strong>Mit Microsoft anmelden</strong><small>Outlook, Hotmail und Microsoft 365</small></span>
              <span class="myai-connector-arrow">→</span>
            </button>
            <button type="button" class="myai-connector-card" data-mail-other>
              <span class="myai-connector-mark" aria-hidden="true">✉</span>
              <span><strong>Andere Mailadresse</strong><small>GMX, WEB.DE, iCloud, Uni und alle mit IMAP</small></span>
              <span class="myai-connector-arrow">→</span>
            </button>
          </div>
        </div>
        <form class="myai-mail-ask" data-mail-ask-address hidden>
          <label>Wie lautet deine Mailadresse? <input type="email" name="address" required maxlength="254" autocomplete="email" placeholder="name@gmail.com"></label>
          <button type="submit" class="myai-provider-primary">Weiter</button>
        </form>
        <form class="myai-mail-ask" data-mail-steps hidden>
          <div class="myai-mail-steps-top"><button type="button" class="myai-provider-secondary" data-steps-back>Zurück</button>
            <span data-steps-address></span></div>
          <h3 tabindex="-1" data-steps-title></h3>
          <label data-steps-password hidden><span></span> <input name="password" maxlength="500" ${SECRET_FIELD}></label>
          <details data-imap-servers hidden><summary>Server selbst eingeben</summary>
            <label>Benutzername, falls anders als die Adresse <input name="user" maxlength="254" autocomplete="off"></label>
            <div class="myai-imap-server"><label>IMAP-Server <input name="imap_host" maxlength="253" placeholder="imap.example.org"></label>
              <label>Port <input name="imap_port" type="number" min="1" max="65535" value="993"></label>
              <label>Verschlüsselung <select name="imap_tls"><option value="ssl">SSL/TLS</option><option value="starttls">STARTTLS</option></select></label></div>
            <div class="myai-imap-server"><label>SMTP-Server <input name="smtp_host" maxlength="253" placeholder="smtp.example.org"></label>
              <label>Port <input name="smtp_port" type="number" min="1" max="65535" value="465"></label>
              <label>Verschlüsselung <select name="smtp_tls"><option value="ssl">SSL/TLS</option><option value="starttls">STARTTLS</option></select></label></div>
          </details>
          <div class="myai-mail-steps-buttons"><a target="_blank" rel="noopener noreferrer" data-steps-link></a>
            <button type="submit" data-steps-next></button></div>
          <p class="myai-mail-steps-hint" data-steps-hint></p>
          <p class="myai-mail-steps-hint" data-steps-own>Liegt dein Postfach bei <button type="button" data-steps-at="gmail">Google</button>
            oder <button type="button" data-steps-at="microsoft">Microsoft</button>?</p>
          <p class="myai-mail-steps-hint" data-steps-own-password>Klappt das nicht? <button type="button">Mit eigenem Passwort verbinden</button></p>
        </form>
        <div class="myai-connector-status" id="myai-connector-status" aria-live="polite"></div>
        <div class="myai-connector-trust">
          <strong>Dein Konto bleibt deins.</strong>
          <span>MyAI speichert Zugangsdaten verschlüsselt auf diesem Gerät. Mails werden dadurch nicht zu Erinnerungen.</span>
        </div>
      </div>
    </div>`;
  document.body.appendChild(connectorDialog);
  // U5 E: what MyAI may do is ticked first (filled in openConnectorDialog); changeable later
  // under ⋯ → „Was darf MyAI?“.
  connectorDialog.querySelector('[data-myai-connector-close]')?.addEventListener('click', closeConnectorDialog);
  const ask = connectorDialog.querySelector('[data-mail-ask-address]');
  const form = stepsForm();
  ask.addEventListener('submit', event => {
    event.preventDefault();
    void lookUpMailbox(ask);
  });
  form.querySelector('[data-steps-back]').addEventListener('click', () => {
    setConnectorStatus('');
    if (steps.index) showStep(steps.index - 1);
    else showAddress();
  });
  // Once the page is open, „Weiter“ is what comes next.
  form.querySelector('[data-steps-link]').addEventListener('click', () => markMainButton(form, true));
  form.querySelector('[data-steps-own-password] button').addEventListener('click', () => {
    steps.ownPassword = true;
    startSteps('gmail');
  });
  connectorDialog.querySelector('[data-mail-other]').addEventListener('click', () => {
    setConnectorStatus('');
    steps.ownPassword = false;
    showAddress();
  });
  for (const button of form.querySelectorAll('[data-steps-at]'))
    button.addEventListener('click', () => startSteps(button.dataset.stepsAt));
  form.addEventListener('submit', event => {
    event.preventDefault();
    const step = steps.guide.steps[steps.index];
    // Android accepts its own sign-in only straight from this tap.
    if (step.signIn) startProviderSignIn(step.provider);
    else if (step.password) void connectWithPassword(form);
    else {
      setConnectorStatus('');
      showStep(steps.index + 1);
    }
  });
  connectorDialog.addEventListener('click', event => {
    if (event.target === connectorDialog) closeConnectorDialog();
    const button = event.target.closest('[data-mail-provider]');
    if (!button || button.disabled) return;
    startProviderSignIn(button.dataset.mailProvider);
  });
  return connectorDialog;
}

function startProviderSignIn(provider) {
  // Keep the native route in the original tap callback. Android's host
  // accepts this navigation only while the WebView still has user gesture.
  if (managedMailPlatform === 'android') connectAndroidMailProvider(provider);
  else void connectMailProvider(provider);
}

// ── The steps to one mailbox (myaiMailGuide.js) ──
// ownPassword: Gmail without Google's sign-in, where that one fails.
let steps = {address:'', guide:null, index:0, ownPassword:false};
const stepsForm = () => connectorDialog.querySelector('[data-mail-steps]');

// The first page: the providers, and once asked for the field for the address. Else the steps.
function showPage(start, ask = start) {
  connectorDialog.querySelector('[data-mail-ask-address]').hidden = !ask;
  for (const part of connectorDialog.querySelectorAll('[data-mail-start-only]')) part.hidden = !start;
  stepsForm().hidden = start;
}

function showAddress() {
  stepsForm().reset();
  showPage(true);
  const ask = connectorDialog.querySelector('[data-mail-ask-address]');
  ask.querySelector('input').focus({preventScroll:true});
  ask.scrollIntoView({block:'nearest'});
}

// Where Google's own sign-in fails: the address, then an app password.
export const ownPasswordAction = () => ({label:'Mit eigenem Passwort verbinden', onClick:() => {
  steps.ownPassword = true;
  showAddress();
  setConnectorStatus('Gib deine Gmail-Adresse ein. Danach zeigt dir MyAI, wie du bei Google das Passwort bekommst.');
}});

async function lookUpMailbox(ask) {
  const address = ask.elements.address.value.trim();
  const generation = mailConnectorGeneration;
  const button = ask.querySelector('[type="submit"]');
  button.disabled = true;
  setConnectorStatus('Einen Moment …', 'loading');
  try {
    const found = await readCalendarResponse(await fetch(`${MAIL}/imap/lookup`, {method:'POST',
      headers:{'Content-Type':'application/json'}, body:JSON.stringify({address})}));
    if (generation !== mailConnectorGeneration) return;
    steps.address = address;
    startSteps(found.provider, found.servers_known);
  } catch (error) {
    if (generation === mailConnectorGeneration) setConnectorStatus(plainError(error), 'error');
  } finally {
    button.disabled = false;
  }
}

// Server sentences are German; anything else (no connection, „HTTP 500“) gets the general one.
const plainError = error => (error?.status && !/^HTTP /.test(error.message) ? error.message : CONNECT_FAILED);

function startSteps(provider, serversKnown = true) {
  const form = stepsForm();
  form.reset();
  // Gmail signs in at Google where that is offered; everywhere else (and for its own password) the app password steps.
  const google = Boolean(oauthConfig?.google?.offered);
  if (provider === 'gmail' && !steps.ownPassword && google) provider = 'google';
  if (provider === 'google' && !google) provider = 'gmail';
  if (provider === 'microsoft' && !oauthConfig?.microsoft?.offered) provider = 'microsoftNone';
  steps.guide = mailGuide(provider, serversKnown);
  form.querySelector('[data-steps-address]').textContent = steps.address;
  form.querySelector('[data-imap-servers]').open = !serversKnown;
  showPage(false);
  setConnectorStatus('');
  showStep(0);
}

function markMainButton(form, next) {
  const link = form.querySelector('[data-steps-link]'), button = form.querySelector('[data-steps-next]');
  link.className = next ? 'myai-provider-secondary' : 'myai-provider-primary';
  button.className = next ? 'myai-provider-primary' : 'myai-provider-secondary';
}

function showStep(index) {
  const form = stepsForm();
  const {guide} = steps;
  const step = guide.steps[steps.index = index];
  const title = form.querySelector('[data-steps-title]');
  title.textContent = stepTitle(guide, index);
  const link = form.querySelector('[data-steps-link]');
  link.hidden = !step.link;
  link.textContent = step.link?.label || '';
  if (step.link) link.href = step.link.href;
  else link.removeAttribute('href');
  form.querySelector('[data-steps-next]').textContent = step.signIn || (step.password ? 'Verbinden' : 'Weiter');
  markMainButton(form, !step.link);
  // The last step of a way without sign-in or password only sends the person to the provider's page.
  form.querySelector('[data-steps-next]').hidden = Boolean(step.end || (step.signIn && !oauthConfig?.[step.provider]?.offered));
  const password = form.querySelector('[data-steps-password]');
  password.hidden = !step.password;
  password.querySelector('span').textContent = step.password || '';
  const hint = form.querySelector('[data-steps-hint]');
  hint.textContent = step.hint || '';
  hint.hidden = !step.hint;
  form.querySelector('[data-imap-servers]').hidden = !guide.own;
  form.querySelector('[data-steps-own]').hidden = !guide.own;
  form.querySelector('[data-steps-own-password]').hidden = step.provider !== 'google';
  (step.password ? form.elements.password : title).focus({preventScroll:true});
}

// The body for /imap/connect; an address of one's own may bring its servers.
function connectBody(form) {
  const fields = form.elements;
  const rights = connectorRights() || {read:true, send:false, modify:false, prefilled:''};
  const body = {address:steps.address, password:fields.password.value, send:rights.send, modify:rights.modify};
  if (steps.guide.servers && !/@(gmail|googlemail)\.com$/i.test(steps.address)) Object.assign(body, steps.guide.servers);
  if (!steps.guide.own || !form.querySelector('[data-imap-servers]').open) return {body, rights};
  if (fields.user.value.trim()) body.user = fields.user.value.trim();
  if (fields.imap_host.value.trim() && fields.smtp_host.value.trim()) {
    body.imap = {host:fields.imap_host.value.trim(), port:Number(fields.imap_port.value), tls:fields.imap_tls.value};
    body.smtp = {host:fields.smtp_host.value.trim(), port:Number(fields.smtp_port.value), tls:fields.smtp_tls.value};
  }
  return {body, rights};
}

// Rules and Abwesenheit of the same mailbox under Google's sign-in go on in the new connection.
function movedSentences({rules = 0, away = null} = {}) {
  const moved = [rules && 'deine Mailregeln', away === 'moved' && 'deine Abwesenheit'].filter(Boolean).join(' und ');
  return [
    moved && `${moved[0].toUpperCase()}${moved.slice(1)} ${moved === 'deine Abwesenheit' ? 'läuft' : 'laufen'} jetzt über das neue Postfach.`,
    away === 'confirm' && 'Deine Abwesenheit wartet: Bestätige sie unter Automationen → ⋯ → „Bearbeiten“ noch einmal.',
    away === 'stays' && 'Deine Abwesenheit bleibt beim alten Konto, weil MyAI aus dem neuen nicht senden darf.',
  ].filter(Boolean);
}

async function connectWithPassword(form) {
  const fields = form.elements;
  const step = steps.guide.steps[steps.index];
  if (!fields.password.value) {
    setConnectorStatus(`Hier fehlt noch etwas: ${step.password}.`, 'error');
    fields.password.focus();
    return;
  }
  const {body, rights} = connectBody(form);
  const generation = mailConnectorGeneration;
  const current = () => generation === mailConnectorGeneration;
  const submit = form.querySelector('[data-steps-next]');
  submit.disabled = true;
  setConnectorStatus('MyAI meldet sich bei deinem Postfach an …', 'loading');
  try {
    const response = await fetch(`${MAIL}/imap/connect`, {method:'POST', headers:{'Content-Type':'application/json'},
      body:JSON.stringify(body)});
    const data = await response.json().catch(() => ({}));
    if (!response.ok) {
      if (!current()) return;
      const {detail} = data;
      if (detail?.code === 'servers_needed') form.querySelector('[data-imap-servers]').open = true;
      setConnectorStatus(typeof detail === 'string' ? detail : detail?.message || CONNECT_FAILED, 'error');
      return;
    }
    rememberTidyHint(data.id);  // a new mailbox chose its ticks just now
    if (!data.rights_kept) await applyChosenReadRight(rights);
    if (current()) closeConnectorDialog();
    const modal = document.querySelector('#email-lib-modal');
    if (modal) await renderManagedMail(modal, {show:data.id});
    modal?.querySelector('.myai-mail-reader')?.dispatchEvent(new CustomEvent('myai:mail-notice', {detail:[data.rights_kept
      ? 'Fertig. Dein Postfach ist wieder verbunden. Was MyAI darf, bleibt wie bisher.'
      : 'Fertig. Dein Postfach ist verbunden.', ...movedSentences(data.moved)].join(' ')}));
    // AB1: an automation that sent the person here takes over again (myaiAssistant.js).
    window.dispatchEvent(new CustomEvent('myai:mail-connected', {detail:{id:data.id}}));
  } catch {
    if (current()) setConnectorStatus(CONNECT_FAILED, 'error');
  } finally {
    submit.disabled = false;
  }
}

// "Lesen und zusammenfassen" is one switch for all mailboxes: the tick starts from its current value,
// only for the very first mailbox it starts on. Unknown (not loadable): the switch is left alone.
async function prefillReadRight(dialog, first) {
  const box = dialog.querySelector('[data-mail-rights-choice] input[name="read"]');
  if (!box) return;
  let read = first ? true : null;
  if (!first) {
    try { read = await readMailRight(); } catch (_) {}
  }
  if (read !== null) box.checked = read;
  box.dataset.prefilled = read === null ? '' : String(read);
  box.dataset.first = String(first);
}

// The ticks in the open account window; null when it is not showing them.
function connectorRights() {
  const choice = connectorDialog?.querySelector('[data-mail-rights-choice]');
  if (!choice || choice.hidden || connectorDialog.classList.contains('hidden')) return null;
  const box = choice.querySelector('input[name="read"]');
  return {...chosenMailRights(choice.querySelector('fieldset')), prefilled:box?.dataset.prefilled ?? '',
    first:box?.dataset.first === 'true'};
}

// Set once the mailbox is connected, and only what the person changed (or chose for the first mailbox).
export async function applyChosenReadRight(rights) {
  if (rights.prefilled === '' || (!rights.first && String(rights.read) === rights.prefilled)) return;
  try {
    if (await readMailRight() !== rights.read) await saveReadMailRight(rights.read);
  } catch (_) {}
}

// Per-viewer convenience only: the IMAP tidy-up note is shown once per mailbox.
const TIDY_HINT = 'myai.mail.tidy-hint.';
export function tidyHintShown(id) {
  try { return window.localStorage.getItem(TIDY_HINT + id) === '1'; } catch (_) { return true; }
}
export function rememberTidyHint(id) {
  try { if (id) window.localStorage.setItem(TIDY_HINT + id, '1'); } catch (_) {}
}

export function setConnectorStatus(message, kind = '', action = null) {
  const status = byId('myai-connector-status');
  if (!status) return;
  status.replaceChildren();
  if (message) {
    const copy = document.createElement('div');
    copy.textContent = message;
    status.appendChild(copy);
  }
  for (const {label, onClick} of [action].flat().filter(Boolean)) {
    const button = document.createElement('button');
    button.type = 'button';
    button.textContent = label;
    button.addEventListener('click', onClick);
    status.appendChild(button);
  }
  status.dataset.kind = kind;
  if (message) status.scrollIntoView({block:'nearest'});
  return status;
}

export function showDesktopMailRegistration(provider, rejected = false) {
  const google = provider === 'google';
  const name = google ? 'Gmail' : 'Microsoft';
  const status = setConnectorStatus(rejected
    ? `${name} hat den Schlüssel abgelehnt, mit dem sich MyAI ausweist: Er ist ungültig oder unvollständig. An deinem Passwort liegt es nicht.`
    : `Die ${name}-Anmeldung muss für diese MyAI-Installation eingerichtet werden.`, 'error', google ? ownPasswordAction() : null);
  if (!status) return;
  status.scrollIntoView({block:'nearest'});
  const details = document.createElement('details');
  details.className = 'myai-mail-registration';
  const title = document.createElement('summary');
  title.textContent = 'Einrichtung für Bereitsteller';
  const setup = document.createElement('p');
  setup.textContent = google
    ? 'In Google Cloud die Gmail API aktivieren, eine Desktopanwendung registrieren und im Testbetrieb das Google-Konto als Testnutzer eintragen.'
    : 'In Microsoft Entra eine öffentliche Desktop-App registrieren. Für private Outlook-Konten und Microsoft 365 beide Kontotypen erlauben. Delegierte Rechte User.Read und Mail.Read hinzufügen.';
  const settings = document.createElement('p');
  settings.textContent = google
    ? 'In der installierten App den Google-Client in mail-oauth.json neben dem MyAI-Starter hinterlegen. Beim Start aus dem Quellordner MYAI_MAIL_GOOGLE_CLIENT_ID und bei Bedarf MYAI_MAIL_GOOGLE_CLIENT_SECRET setzen.'
    : 'In der installierten App den Microsoft-Client in mail-oauth.json neben dem MyAI-Starter hinterlegen. Beim Start aus dem Quellordner MYAI_MAIL_MICROSOFT_CLIENT_ID setzen. Die folgende Rückrufadresse im App-Manifest als publicClient.redirectUris eintragen.';
  details.append(title, setup, settings);
  if (!google) {
    const callback = document.createElement('code');
    callback.textContent = `http://127.0.0.1:${window.location.port || '80'}${MAIL}/oauth/microsoft/callback`;
    details.appendChild(callback);
  }
  const restart = document.createElement('p');
  restart.textContent = `Danach MyAI neu starten und ${name} verbinden.`;
  const help = document.createElement('a');
  help.href = google ? 'https://developers.google.com/workspace/gmail/api/quickstart/python#authorize_credentials_for_a_desktop_application'
    : 'https://learn.microsoft.com/en-us/entra/identity-platform/reply-url#localhost-exceptions';
  help.target = '_blank';
  help.rel = 'noopener noreferrer';
  help.textContent = `Offizielle Anleitung für ${name}`;
  details.append(restart, help);
  status.firstElementChild.appendChild(details);
}

// address, provider: straight to the steps of this mailbox, e.g. one whose password is refused. Without the
// provider MyAI finds it out. ownPassword: Gmail with an app password.
export async function openConnectorDialog({address = '', provider = '', ownPassword = false} = {}) {
  const generation = ++mailConnectorGeneration;
  managedMailPlatform = 'desktop';
  oauthConfig = null;
  const dialog = ensureConnectorDialog();
  const providerButtons = [...dialog.querySelectorAll('[data-mail-provider]')];
  // Every new mailbox starts from the same ticks.
  dialog.querySelector('[data-mail-rights-choice]').replaceChildren(mailRightsFieldset());
  dialog.querySelector('[data-mail-rights-choice]').hidden = false;
  for (const button of providerButtons) button.disabled = true;
  dialog.querySelector('[data-mail-ask-address]').reset();
  steps.ownPassword = ownPassword;
  showPage(true, Boolean(address));
  setConnectorStatus('Mailanbieter werden geladen …', 'loading');
  dialog.classList.remove('hidden');
  dialog.setAttribute('aria-hidden', 'false');
  document.body.classList.add('myai-connector-open');
  try {
    const data = await readCalendarResponse(await fetch(`${MAIL}/accounts`));
    if (generation !== mailConnectorGeneration) return;
    managedMailPlatform = data.platform === 'android' ? 'android' : 'desktop';
    knownMailAccounts = (data.accounts || []).map(account => account.id);
    await prefillReadRight(dialog, knownMailAccounts.length === 0);
    if (generation !== mailConnectorGeneration) return;
    const offered = data.sign_in || {};
    oauthConfig = Object.fromEntries(Object.keys(data.providers || {}).map(provider => [
      provider, {offered: Boolean(offered[provider])},
    ]));
    // A sign-in that would not work for this person is not shown at all.
    for (const button of providerButtons) {
      const provider = button.dataset.mailProvider;
      button.hidden = !oauthConfig[provider]?.offered;
      button.disabled = button.hidden;
      button.lastElementChild.textContent = 'Anmelden';
    }
    setConnectorStatus('');
    const field = dialog.querySelector('[data-mail-ask-address] input');
    if (address) field.value = steps.address = address;
    if (address && provider) startSteps(provider);
    else if (address) await lookUpMailbox(dialog.querySelector('[data-mail-ask-address]'));
    // Nothing to choose from: ask for the address at once, and the steps of that mailbox follow.
    const alone = providerButtons.every(button => button.hidden);
    for (const part of dialog.querySelectorAll('[data-mail-choose]')) part.hidden = alone;
    if (alone && !address) showAddress();
  } catch (_) {
    if (generation === mailConnectorGeneration)
      setConnectorStatus('Mailanbieter konnten nicht geladen werden.', 'error',
        {label:'Erneut laden', onClick:() => openConnectorDialog({address, provider, ownPassword})});
  }
}

export function connectAndroidMailProvider(provider) {
  if (!oauthConfig?.[provider]?.offered) {
    setConnectorStatus('Diese Anmeldung gibt es hier noch nicht. Verbinde das Postfach über seine Adresse.', 'error');
    return;
  }
  if (provider !== 'google' && provider !== 'microsoft') {
    setConnectorStatus('Dieser Mailanbieter ist auf Android nicht verfügbar.', 'error');
    return;
  }
  const path = androidMailReadPath(provider);
  if (!path) {
    setConnectorStatus('Dieser Mailanbieter ist auf Android nicht verfügbar.', 'error');
    return;
  }
  // Android signs in for one right at a time; the others follow under „Was darf MyAI?“.
  rememberMailLogin({rights:connectorRights()});
  window.location.assign(path);
}

export function rememberMailLogin({read = '', send = '', rights = null} = {}) {
  try {
    if (rights) window.sessionStorage.setItem(PENDING_MAIL_RIGHTS, JSON.stringify(rights));
    else window.sessionStorage.removeItem(PENDING_MAIL_RIGHTS);
    // Only a new sign-in looks for the new mailbox afterwards.
    if (!read && !send && knownMailAccounts) window.sessionStorage.setItem(PENDING_MAIL_KNOWN, JSON.stringify(knownMailAccounts));
    else window.sessionStorage.removeItem(PENDING_MAIL_KNOWN);
    if (read) window.sessionStorage.setItem(PENDING_MAIL_READ, read);
    else window.sessionStorage.removeItem(PENDING_MAIL_READ);
    if (send) window.sessionStorage.setItem(PENDING_MAIL_SEND, send);
    else window.sessionStorage.removeItem(PENDING_MAIL_SEND);
  } catch (_) {}
}

export function connectAndroidMailSend(account) {
  const handoff = androidMailSendHandoff(account);
  if (!handoff) return false;
  // Store the account before the native handoff. The return URL intentionally
  // contains no account identifier, and the user may have several mailboxes.
  rememberMailLogin({send:handoff.accountId});
  window.location.assign(handoff.path);
  return true;
}

export function closeConnectorDialog() {
  if (!connectorDialog) return;
  ++mailConnectorGeneration;
  stepsForm().reset();  // a typed password does not stay behind
  connectorDialog.classList.add('hidden');
  connectorDialog.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('myai-connector-open');
}

export async function prepareDesktopMailRead(provider, accountId = '', rights = null) {
  const params = new URLSearchParams(accountId ? {account_id:accountId} : {});
  // The ticked rights join this one sign-in, so the provider asks only once (U5 E).
  for (const grant of ['send', 'modify']) if (rights?.[grant]) params.append('also', grant);
  const selector = params.size ? `?${params}` : '';
  const data = await readCalendarResponse(await fetch(`${MAIL}/oauth/${provider}/start${selector}`, {method:'POST'}));
  if (!data.authorization_url) throw new Error('Die Anmeldung konnte nicht vorbereitet werden.');
  return data.authorization_url;
}

async function connectMailProvider(provider) {
  if (!oauthConfig?.[provider]?.offered) {
    showAddress();
    return;
  }
  const generation = mailConnectorGeneration;
  const buttons = [...connectorDialog.querySelectorAll('[data-mail-provider]')];
  const name = provider === 'microsoft' ? 'Microsoft' : 'Gmail';
  buttons.forEach(button => { button.disabled = true; });
  setConnectorStatus(`Anmeldung für ${name} wird vorbereitet …`
    + (provider === 'google' ? ' Hake gleich auf der Seite von Google alle Kästchen an.' : ''), 'loading');
  try {
    const rights = connectorRights();
    const url = await prepareDesktopMailRead(provider, '', rights);
    if (generation !== mailConnectorGeneration) return;
    rememberMailLogin({rights});
    window.location.assign(url);
  } catch (error) {
    if (generation !== mailConnectorGeneration) return;
    buttons.forEach(button => { button.disabled = false; });
    if (error.status === 409) showDesktopMailRegistration(provider);
    else setConnectorStatus(`Die Anmeldung für ${name} konnte nicht gestartet werden. Versuche es erneut.`, 'error',
      provider === 'google' ? ownPasswordAction() : null);
  }
}

// The mail area learns the platform from its own mailbox list as well.
export function setManagedMailPlatform(platform) {
  managedMailPlatform = platform;
}
