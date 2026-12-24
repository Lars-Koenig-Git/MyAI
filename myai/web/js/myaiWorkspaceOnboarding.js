// Friendly first-run and multi-account entry points for MyAI workspaces.
// The mature mail/calendar clients remain the implementation; this layer
// keeps provider concepts and protocol fields away from everyday users.

import { mailSendReturnAccount, startAndroidMailChecks } from './myaiAndroidMail.js';
import {
  PENDING_MAIL_KNOWN, PENDING_MAIL_READ, PENDING_MAIL_RIGHTS, PENDING_MAIL_SEND,
} from './myaiMailRights.js?v=20261209v6';
import { byId, readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import {
  calendarDialog, closeCalendarDialog, openCalendarDialog, refreshCalendarWorkspace,
} from './myaiCalendarConnector.js?v=20261224v56';
import { abortAndroidWorkflowCheck, checkMailWorkflows } from './myaiMailWorkflowRules.js?v=20261224v56';
import {
  applyChosenReadRight, closeConnectorDialog, connectAndroidMailProvider, connectorDialog, MAIL, managedMailPlatform,
  openConnectorDialog, ownPasswordAction, setConnectorStatus, showDesktopMailRegistration,
} from './myaiMailConnector.js?v=20261224v56';
import { areaMailWindow, openAreaMailWindow, takeMailReturn } from './myaiMailAreaCompose.js?v=20261224v56';
import { renderManagedMail } from './myaiMailReader.js?v=20261224v56';
export {
  allowMailSend, canRenewMailSend, openAreaMailWindow, renewMailSend,
} from './myaiMailAreaCompose.js?v=20261224v56';

let mailRequest = 0;
let mailRefreshPromise = null;
let lastMailRefreshAt = 0;

function mailShown() {
  const data = document.body.dataset;
  return data.myaiWorkspace === 'mail'
    || data.myaiEmbedded === 'mail'
    || (data.myaiPane || '').split(' ').includes('mail');
}

async function runMailWorkspaceRefresh() {
  const seq = ++mailRequest;
  let modal = byId('email-lib-modal');
  for (let attempt = 0; !modal && attempt < 30; attempt += 1) {
    await new Promise(resolve => window.setTimeout(resolve, 20));
    modal = byId('email-lib-modal');
  }
  if (!modal || !mailShown()) return;
  if (seq === mailRequest) await renderManagedMail(modal);
}

// Settings opens the existing account controls in the Mail workspace.
export function openMailConnectionSettings() {
  document.querySelector('#myai-primary-nav [data-myai-workspace="mail"]')?.click();
}

// AB1 (Automationen): Mail with the account window, for an automation that needs a mailbox first.
export function connectMailbox() {
  openMailConnectionSettings();
  void openConnectorDialog();
}

export function openCalendarConnectionSettings() {
  return openCalendarDialog();
}

export function openManagedMail() {
  const existing = byId('email-lib-modal');
  if (existing?.dataset.myaiManaged === 'true') {
    existing.classList.remove('hidden');
    existing.style.display = 'block';
    return;
  }
  existing?.remove();
  const modal = document.createElement('div');
  modal.id = 'email-lib-modal';
  modal.className = 'modal';
  modal.style.display = 'block';
  modal.dataset.myaiManaged = 'true';
  modal.innerHTML = `<div class="modal-content doclib-modal-content" role="dialog" aria-labelledby="myai-mail-title">
    <div class="modal-header"><h4 id="myai-mail-title">Mail</h4>
    <div class="email-lib-header-actions"><button id="email-lib-close" class="close-btn" type="button" aria-label="Schließen">✕</button></div></div></div>`;
  document.body.append(modal);
  modal.querySelector('#email-lib-close').addEventListener('click', () => {
    mailRequest++;
    areaMailWindow?.close();
    window.myaiContacts?.close?.();
    modal.querySelector('.myai-mail-reader')?.dispatchEvent(new Event('myai:mail-dispose'));
    modal.remove();
  });
  void renderManagedMail(modal);
}

export function openManagedMailSource(accountId, messageId, draft = '') {
  document.querySelector('#myai-primary-nav [data-myai-workspace="mail"]')?.click();
  const reader = document.querySelector('#email-lib-modal .myai-mail-reader');
  if (!reader) return false;
  reader.dispatchEvent(new CustomEvent('myai:mail-source', {detail:{accountId, messageId, draft}}));
  return true;
}

function refreshMailWorkspace(options = {}) {
  const force = Boolean(options?.force);
  if (!mailShown()) return Promise.resolve();
  if (mailRefreshPromise) return mailRefreshPromise;
  if (!force && Date.now() - lastMailRefreshAt < 1000) return Promise.resolve();
  lastMailRefreshAt = Date.now();
  mailRefreshPromise = runMailWorkspaceRefresh()
    .finally(() => { mailRefreshPromise = null; });
  return mailRefreshPromise;
}

export async function handleMailOauthRedirect(openMail) {
  const params = new URLSearchParams(window.location.search);
  if (!params.has('mail_connected') && !params.has('mail_send_connected') && !params.has('mail_modify_connected')
      && !params.has('mail_error') && !params.has('mail_services_unavailable')) return;
  const failed = params.has('mail_error');
  const partial = params.has('mail_partial');
  const failureReason = params.get('mail_reason');
  const failureProvider = params.get('mail_provider');
  const failureCode = params.get('mail_code') || '';
  const readConnected = params.has('mail_connected');
  const modifyConnected = params.has('mail_modify_connected');
  const sendGranted = params.has('mail_send_connected');
  const sendConnected = sendGranted || modifyConnected;
  const servicesUnavailable = params.has('mail_services_unavailable');
  let pendingSendAccount = '';
  let pendingReadAccount = '';
  let known = null;
  let rights = null;
  try {
    rights = JSON.parse(window.sessionStorage.getItem(PENDING_MAIL_RIGHTS) || 'null');
    window.sessionStorage.removeItem(PENDING_MAIL_RIGHTS);
    pendingSendAccount = window.sessionStorage.getItem(PENDING_MAIL_SEND) || '';
    window.sessionStorage.removeItem(PENDING_MAIL_SEND);
    pendingReadAccount = window.sessionStorage.getItem(PENDING_MAIL_READ) || '';
    window.sessionStorage.removeItem(PENDING_MAIL_READ);
    known = JSON.parse(window.sessionStorage.getItem(PENDING_MAIL_KNOWN) || 'null');
    window.sessionStorage.removeItem(PENDING_MAIL_KNOWN);
  } catch (_) {}
  const newMailbox = readConnected && !pendingReadAccount && Array.isArray(known);
  ['mail_connected', 'mail_send_connected', 'mail_modify_connected', 'mail_partial', 'mail_error', 'mail_reason', 'mail_provider', 'mail_code',
    'mail_services_unavailable', 'myai_workspace'].forEach(key => params.delete(key));
  // U5 E: the reading switch ticked in the account window counts once the mailbox is connected.
  if (readConnected && rights && typeof rights.read === 'boolean') await applyChosenReadRight(rights);
  window.history.replaceState(null, '', window.location.pathname + (params.size ? `?${params}` : '') + window.location.hash);
  await openMail();
  const returningSend = (sendConnected || failed) && pendingSendAccount;
  if (returningSend || ((readConnected || failed) && pendingReadAccount) || newMailbox) {
    for (let attempt = 0; attempt < 50; attempt += 1) {
      const select = byId('email-lib-modal')?.querySelector('select[name="account"]');
      if (select?.options.length) {
        try {
          const data = await readCalendarResponse(await fetch(`${MAIL}/accounts`, {credentials:'same-origin'}));
          const account = returningSend
            ? mailSendReturnAccount(data.accounts, returningSend)
            : pendingReadAccount ? data.accounts.find(item => item.id === pendingReadAccount)
              : data.accounts.find(item => !known.includes(item.id));
          if (account && [...select.options].some(option => option.value === account.id)) {
            if (select.value !== account.id) {
              select.value = account.id;
              select.dispatchEvent(new Event('change'));
            }
            if (readConnected && account.id === pendingReadAccount) return;
          }
        } catch (_) {}
        break;
      }
      await new Promise(resolve => window.setTimeout(resolve, 100));
    }
  }
  if (!failed && !servicesUnavailable) {
    // Success: stay in the mailbox and say it there; the account window stays closed.
    const allowed = [sendGranted && 'Senden', modifyConnected && 'Aufräumen'].filter(Boolean).join(' und ');
    let notice = readConnected ? 'Postfach verbunden.'
      : `${allowed} ${allowed.includes(' und ') ? 'sind' : 'ist'} für dieses Postfach jetzt erlaubt.`
        + (sendGranted ? ' Gesendet wird nur nach deinem Klick.' : '');
    if (partial) notice += ' Der Anbieter hat nicht alles erlaubt, was du angehakt hast. Unter ⋯ → „Was darf MyAI?“ kannst du es erneut versuchen.';
    // Android signs in for one right at a time: the ticked rest waits under „Was darf MyAI?“.
    // After each Android sign-in the next ticked right is offered, until all are there.
    const pendingAndroid = (readConnected || sendConnected) && rights && (rights.send || rights.modify);
    const back = sendConnected ? takeMailReturn() : null;
    for (let attempt = 0; attempt < 50; attempt += 1) {
      const reader = byId('email-lib-modal')?.querySelector('.myai-mail-reader');
      if (reader) {
        if (back?.messageId) {
          // The mail that was open opens again first, then the notice, then the reply window with its draft.
          reader.dispatchEvent(new CustomEvent('myai:mail-source', {detail:{accountId:back.accountId, messageId:back.messageId}}));
          for (let wait = 0; wait < 50 && reader.dataset.openMessage !== back.messageId; wait += 1) {
            await new Promise(resolve => window.setTimeout(resolve, 100));
          }
        }
        reader.dispatchEvent(new CustomEvent('myai:mail-notice', {detail:notice}));
        if (pendingAndroid) reader.dispatchEvent(new CustomEvent('myai:mail-rights', {detail:rights}));
        if (back) void openAreaMailWindow({accountId:back.accountId});
        // AB1: an automation that sent the person here takes over again (myaiAssistant.js).
        window.dispatchEvent(new CustomEvent('myai:mail-connected', {detail:{send:sendGranted}}));
        break;
      }
      await new Promise(resolve => window.setTimeout(resolve, 100));
    }
    return;
  }
  takeMailReturn();
  await openConnectorDialog();
  if (servicesUnavailable) {
    setConnectorStatus('Google Play-Dienste fehlen oder sind veraltet. Aktualisiere sie im Play Store und versuche Gmail erneut.',
      'error', [{label:'Gmail erneut verbinden', onClick:() => connectAndroidMailProvider('google')}, ownPasswordAction()]);
  } else if (failed) {
    if (failureReason === 'registration' && ['google', 'microsoft'].includes(failureProvider)
        && managedMailPlatform === 'desktop') {
      showDesktopMailRegistration(failureProvider, true);
      return;
    }
    const messages = new Map([
      ['denied', 'Die Freigabe wurde beim Anbieter abgelehnt. Du kannst die Anmeldung erneut starten.'],
      ['permission', failureProvider === 'google'
        ? 'Bei Google fehlte ein Häkchen. Verbinde Gmail noch einmal und hake auf der Seite von Google alle Kästchen an, bevor du auf „Weiter“ klickst.'
        : 'Die benötigte Mailfreigabe fehlt. Prüfe beim Anbieter, ob du den Zugriff erteilen kannst.'],
      ['different_mailbox', 'Wähle beim Anbieter dasselbe Postfach, das du in MyAI ausgewählt hast.'],
      ['expired', 'Die Anmeldung ist abgelaufen oder deine MyAI-Sitzung hat sich geändert. Starte die Verbindung erneut.'],
      ['configuration_changed', 'Die Anmeldeeinstellungen von MyAI haben sich geändert. Starte die Verbindung erneut.'],
      ['unavailable', 'Der Mailanbieter war nicht erreichbar. Versuche es erneut, sobald die Verbindung wieder da ist.'],
    ]);
    setConnectorStatus((messages.get(failureReason) || 'Die Mailanmeldung konnte nicht abgeschlossen werden. Starte die Verbindung erneut.'
      + (/^[A-Za-z0-9_-]{1,60}$/.test(failureCode) ? ` (Fehlercode für die Suche nach der Ursache: ${failureCode})` : '')),
    'error', failureProvider === 'google' ? ownPasswordAction() : null);
  }
}

window.addEventListener('myai:workspace-changed', event => {
  if (event.detail?.workspace === 'calendar') refreshCalendarWorkspace();
});
window.addEventListener('odysseus:modal-opened', event => {
  if (event.detail?.id === 'calendar-modal') refreshCalendarWorkspace();
});
window.addEventListener('myai:email-accounts-changed', () => refreshMailWorkspace({ force: true }));
window.addEventListener('keydown', event => {
  if (event.key === 'Escape' && connectorDialog && !connectorDialog.classList.contains('hidden')) {
    event.stopPropagation();
    closeConnectorDialog();
  }
  if (event.key === 'Escape' && calendarDialog && !calendarDialog.classList.contains('hidden')) {
    event.stopPropagation();
    closeCalendarDialog();
  }
}, true);

if (navigator.userAgent.includes('Android')) {
  startAndroidMailChecks(window, document,
    () => { void checkMailWorkflows('', {abortOnHide:true, foreground:true}).catch(() => {}); }, abortAndroidWorkflowCheck);
} else {
  window.setInterval(() => { void checkMailWorkflows('', {foreground:true}).catch(() => {}); }, 60_000);
}
