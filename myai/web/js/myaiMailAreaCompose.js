// Writing in the mail area and „Senden erlauben“, with the way back after a provider sign-in.

import { createMailWindow } from './myaiMailWindow.js?v=20261223v51';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { byId, readCalendarResponse } from './myaiConnectorShared.js?v=20261208v13';
import {
  connectAndroidMailSend, MAIL, managedMailPlatform, openConnectorDialog, rememberMailLogin,
} from './myaiMailConnector.js?v=20261224v56';

// MA1: „Senden erlauben“ leaves the page for the provider's sign-in. The open mail and the reply
// window come back afterwards (the window's draft is saved on this device before leaving).
const PENDING_MAIL_RETURN = 'myai.mail.send.return';
function rememberMailReturn(account) {
  try {
    const reader = byId('email-lib-modal')?.querySelector('.myai-mail-reader');
    const messageId = reader?.dataset.openAccount === account.id ? reader.dataset.openMessage || '' : '';
    window.sessionStorage.setItem(PENDING_MAIL_RETURN, JSON.stringify({accountId:account.id, messageId}));
  } catch (_) {}
}
export function takeMailReturn() {
  try {
    const value = JSON.parse(window.sessionStorage.getItem(PENDING_MAIL_RETURN) || 'null');
    window.sessionStorage.removeItem(PENDING_MAIL_RETURN);
    return value && typeof value.accountId === 'string' ? value : null;
  } catch (_) { return null; }
}

// „Senden erlauben“ in the mail window (chat and mail area): an IMAP mailbox is allowed at once,
// Gmail and Outlook continue at the provider. Sending still needs the preview and the click.
// Android: the app's own sign-in starts only as a direct result of the tap, before any await.
export async function allowMailSend(account, platform = managedMailPlatform, isCurrent = () => true, {area = false} = {}) {
  if (!account || account.send_enabled) return {send_enabled:Boolean(account?.send_enabled)};
  if (platform === 'android' && account.provider !== 'imap') {
    if (area) rememberMailReturn(account);
    if (!['google', 'microsoft'].includes(account.provider) || !/^mail-[a-f0-9]{64}$/.test(account.id || '')
        || !connectAndroidMailSend(account)) {
      throw new Error('Für dieses Postfach ist Senden auf dem Handy nicht verfügbar.');
    }
    return {};
  }
  const data = await readCalendarResponse(await fetch(`${MAIL}/accounts/${encodeURIComponent(account.id)}/send-access`, {method:'POST'}));
  if (data.send_enabled) return {send_enabled:true};
  if (!isCurrent() || typeof data.authorization_url !== 'string') return {};
  rememberMailLogin({send:account.id});
  if (area) rememberMailReturn(account);
  window.location.assign(data.authorization_url);
  return {};
}

// Android: a Google send permission can be renewed from the mail window.
export function canRenewMailSend(account, platform = managedMailPlatform) {
  return platform === 'android' && Boolean(account?.send_reconnect || (account?.provider === 'google' && account?.send_enabled));
}

export function renewMailSend(account) {
  return managedMailPlatform === 'android' && connectAndroidMailSend(account);
}

// The mail area opens the same mail window as the chat (U5 Nr. 36); its draft is kept on this device.
// On desktop inside the mail view it opens docked in the large right pane by default, with a „Klein / Groß“ toggle.
export let areaMailWindow = null;
let areaDocked = true;
function mailBodyHost() {
  const sheet = byId('email-lib-modal');
  if (!sheet || sheet.classList.contains('hidden') || getComputedStyle(sheet).display === 'none') return null;
  return sheet.querySelector('.myai-mail-body');
}
function placeAreaMailWindow() {
  if (!areaMailWindow) return;
  const host = areaDocked ? mailBodyHost() : null;
  const docked = Boolean(host);
  const target = host || document.body;
  if (areaMailWindow.element.parentElement !== target) target.append(areaMailWindow.element);
  areaMailWindow.setDocked(docked);
  areaMailWindow.element.style.zIndex = docked ? '' : String(topPortalZ());
}
export function openAreaMailWindow(values = {}) {
  if (!areaMailWindow) {
    areaMailWindow = createMailWindow(document.body, {
      id:'myai-mail-window', className:'myai-mail-window-sheet', draftKind:'mailbox',
      getModel: () => typeof window.__myaiDocumentModel === 'function' ? window.__myaiDocumentModel()
        : Promise.reject(new Error('Kein Modell eingerichtet.')),
      getLanguage: () => document.querySelector('#myai-voice-language')?.value,
      allowSend:(account, platform, isCurrent) => allowMailSend(account, platform, isCurrent, {area:true}),
      renewSend:renewMailSend, canRenewSend:canRenewMailSend,
      openAccounts: () => { areaMailWindow.close(); void openConnectorDialog(); },
      toggleDock: () => { areaDocked = !areaDocked; placeAreaMailWindow(); },
      onClose: () => {
        if (areaMailWindow.element.parentElement !== document.body) document.body.append(areaMailWindow.element);
        areaMailWindow.setDocked(false);
        window.dispatchEvent(new CustomEvent('myai:mail-draft-changed'));
      },
    });
    // Leaving Mail closes the window (the draft stays); a passing workspace check while Mail is still shown does not.
    window.addEventListener('myai:workspace-changed', event => {
      const sheet = byId('email-lib-modal');
      if (event.detail?.workspace !== 'mail' && (!sheet || sheet.classList.contains('hidden') || getComputedStyle(sheet).display === 'none')) {
        areaMailWindow.close();
        if (areaMailWindow.element.parentElement !== document.body) document.body.append(areaMailWindow.element);
        areaMailWindow.setDocked(false);
      }
    });
  }
  placeAreaMailWindow();
  areaMailWindow.setVisible(true, {voice:window.__myaiLocalVoice !== false});
  return areaMailWindow.open(values);
}
