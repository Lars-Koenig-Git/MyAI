// MyAI settings reuse the local account, appearance and window controls.
import uiModule from './ui.js?v=20261223v51';
import { makeWindowDraggable } from './windowDrag.js?v=20261223v51';
import { initPackageActions, loadPackages, openPackages } from './myaiPackages.js';

let modalEl;
let dragHandle = null;
let authPolicy = { password_min_length:8 };

const el = id => document.getElementById(id);
const esc = value => uiModule.esc(value);

function safeRasterDataUrl(raw) {
  const value = String(raw || '').trim();
  return /^data:image\/(?:png|jpeg);base64,[a-z0-9+/=\s]+$/i.test(value) ? value : '';
}

function notifySearchSettings(tab) {
  modalEl.querySelector('[data-settings-panel="search"]').dispatchEvent(
    new CustomEvent('myai:search-settings', {detail:tab === 'search'}));
}

// EI9: on the phone the sections are a list first (like the phone's own settings); a section
// opens on its own with „‹ Alle Einstellungen“ above it. No row that only scrolls sideways.
const phoneWidth = () => window.matchMedia('(max-width: 768px)').matches;
function showPhoneList(list) {
  modalEl.dataset.phoneView = list ? 'list' : 'panel';
  if (list) modalEl.querySelector('.settings-panels')?.scrollTo?.(0, 0);
}

function activateSettingsTab(requested) {
  showPhoneList(false);
  const buttons = [...modalEl.querySelectorAll('[data-settings-tab]')];
  // Old caller names take users to the corresponding MyAI settings.
  const target = {services:'ai', 'added-models':'ai', email:'integrations'}[requested] || requested;
  const tab = buttons.find(button => button.dataset.settingsTab === target && !button.hidden)?.dataset.settingsTab || 'ai';
  buttons.forEach(button => button.classList.toggle('active', button.dataset.settingsTab === tab));
  modalEl.querySelectorAll('[data-settings-panel]').forEach(panel =>
    panel.classList.toggle('hidden', panel.dataset.settingsPanel !== tab));
  document.body.classList.toggle('settings-appearance-open', tab === 'appearance');
  if (tab === 'users') window.adminModule?._initData();
  if (tab === 'packages') void openPackages();
  notifySearchSettings(tab);
  modalEl.dispatchEvent(new CustomEvent('myai:settings-tab', {detail:tab}));
}

function initNavigation() {
  const buttons = [...modalEl.querySelectorAll('[data-settings-tab]')];
  for (const button of buttons) {
    button.addEventListener('click', () => activateSettingsTab(button.dataset.settingsTab));
  }
  el('settings-filter-input').addEventListener('input', event => {
    const needle = event.target.value.trim().toLowerCase();
    let first;
    let named;
    for (const button of buttons) {
      const panel = modalEl.querySelector(`[data-settings-panel="${button.dataset.settingsTab}"]`);
      // KS1: words people search with that need not stand on the page („Kosten“ finds Modelle).
      const keywords = (button.dataset.keywords || '').toLowerCase().split(/\s+/);
      const word = needle.length > 2 && needle.split(/[\s-]+/).every(part => keywords.some(keyword => keyword.startsWith(part)));
      const match = word || (button.textContent + ' ' + panel.textContent).toLowerCase().includes(needle);
      button.classList.toggle('settings-filter-hidden', !match);
      if (match && !button.hidden && !first) first = button;
      if (word && !button.hidden && !named) named = button;
    }
    first = named || first;
    // On the phone the list stays in sight while typing; tapping a section opens it.
    if (needle && first && !phoneWidth()) {
      first.click();
      const shown = named?.dataset.keywordsShow;
      if (shown) modalEl.querySelector(shown)?.scrollIntoView({block: 'start'});
    }
  });
  modalEl.querySelector('[data-settings-back]')?.addEventListener('click', () => showPhoneList(true));
}

function initClose() {
  modalEl.querySelector('.close-btn').addEventListener('click', close);
  modalEl.addEventListener('mousedown', event => {
    if (event.target === modalEl && !uiModule.isTouchInsideModal()) close();
  });
  document.addEventListener('keydown', event => {
    if (event.key !== 'Escape' || modalEl.classList.contains('hidden') || document.querySelector('dialog[open]')) return;
    event.preventDefault();
    event.stopPropagation();
    close();
  });
}

function initAll() {
  modalEl = el('settings-modal');
  el('settings-add-person')?.addEventListener('click', showUsersTab);
  initNavigation();
  initDrag();
  initClose();
  initPackageActions(modalEl);
  initAppearance();
  initAccount();
}

// "Benutzer" only shows once there is a second person; until then the
// account page offers "Weitere Person anlegen" to reach it.
let showUsers = false;
function syncAdminVisibility() {
  const tab = modalEl.querySelector('[data-settings-tab="users"]');
  const addPerson = el('settings-add-person');
  const apply = count => {
    const visible = !!window._isAdmin && (showUsers || count > 1);
    tab.hidden = !visible;
    if (addPerson) addPerson.hidden = !window._isAdmin || visible;
  };
  apply(showUsers ? 2 : 1);
  if (!window._isAdmin || showUsers) return;
  fetch('/api/auth/users', { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : null)
    .then(data => { if (data) apply((data.users || []).length); })
    .catch(() => {});
}

function showUsersTab() {
  showUsers = true;
  syncAdminVisibility();
  activateSettingsTab('users');
}

function initDrag() {
  const header = modalEl.querySelector('.modal-header');
  const content = modalEl.querySelector('.settings-modal-content');
  if (!header || !content) return;
  // Skip interactive controls in the header (e.g. the opacity slider) so
  // grabbing them doesn't start a window-drag.
  dragHandle = makeWindowDraggable(modalEl, {
    content,
    header,
    skipSelector: 'button, input, select, .theme-opacity-wrap',
    snap: 'dock',
  });
}

function resetWindowPlacement() {
  dragHandle?.reset();
}

function initAppearance() {
  syncAppearanceCheckboxes();

  modalEl.querySelectorAll('[data-ui-key]').forEach(function(chk) {
    chk.addEventListener('change', async function() {
      var key = chk.dataset.uiKey;

      var s = window.loadUIVis();
      s[key] = chk.checked;
      window.saveUIVis(s);
      window.applyUIVis(s);
    });
  });


  // Per-section reset buttons (arrow-circle-back icon in each card's h2).
  // Removes only the keys belonging to this section from the persisted
  // visibility map so other sections keep their user settings.
  modalEl.querySelectorAll('[data-vis-reset]').forEach(function(btn) {
    btn.addEventListener('click', function() {
      var card = btn.closest('.admin-card');
      if (!card) return;
      var keys = Array.from(card.querySelectorAll('[data-ui-key]'))
        .map(function(c) { return c.dataset.uiKey; })
        .filter(Boolean);
      if (!keys.length) return;
      var s = window.loadUIVis ? window.loadUIVis() : {};
      keys.forEach(function(k) { delete s[k]; });
      if (window.saveUIVis) window.saveUIVis(s);
      syncAppearanceCheckboxes();
      if (window.applyUIVis) window.applyUIVis(s);
    });
  });
}

function syncAppearanceCheckboxes() {
  var s = window.loadUIVis ? window.loadUIVis() : {};
  var defaultOff = window.UI_VIS_DEFAULT_OFF || new Set();
  modalEl.querySelectorAll('[data-ui-key]').forEach(function(chk) {
    var key = chk.dataset.uiKey;
    chk.checked = key in s ? s[key] !== false : !defaultOff.has(key);
  });
}

function initAccount() {
  // Populate user info
  fetch('/api/auth/status', { credentials: 'same-origin' })
    .then(r => r.json())
    .then(d => {
      const nameEl = el('settings-account-username');
      const roleEl = el('settings-account-role');
      const avatarEl = el('settings-account-avatar');
      if (d.stay_signed_in) el('settings-stay-signed-in').hidden = false;
      // EI4: the name as in the sidebar („Petra“), not the lower-case sign-in key.
      const name = d.display_name || d.username;
      if (nameEl) nameEl.textContent = name || 'Unbekannt';
      if (roleEl) roleEl.textContent = d.is_admin ? 'Verwaltet MyAI auf diesem Gerät' : 'Weitere Person auf diesem Gerät';
      if (avatarEl) {
        const initial = (name || '?')[0].toUpperCase();
        avatarEl.textContent = initial;
      }
    }).catch(() => {});

  // Update password placeholder and policy from server
  fetch('/api/auth/policy', { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : null)
    .then(policy => {
      if (!policy) return;
      authPolicy = policy;
      const pwNew = el('settings-pw-new');
      if (pwNew) pwNew.placeholder = `Neues Passwort (mindestens ${policy.password_min_length} Zeichen)`;
    }).catch(() => {});

  // Change password
  const saveBtn = el('settings-pw-save');
  const msgEl = el('settings-pw-msg');
  if (saveBtn) {
    saveBtn.addEventListener('click', async () => {
      const cur = el('settings-pw-current').value;
      const nw = el('settings-pw-new').value;
      const conf = el('settings-pw-confirm').value;
      msgEl.style.color = '';
      if (!cur || !nw) { msgEl.textContent = 'Bitte alle Felder ausfüllen'; msgEl.style.color = 'var(--red)'; return; }
      if (nw.length < authPolicy.password_min_length) { msgEl.textContent = `Mindestens ${authPolicy.password_min_length} Zeichen`; msgEl.style.color = 'var(--red)'; return; }
      if (nw !== conf) { msgEl.textContent = 'Die beiden neuen Passwörter sind nicht gleich'; msgEl.style.color = 'var(--red)'; return; }
      saveBtn.disabled = true;
      try {
        const res = await fetch('/api/auth/change-password', {
          method: 'POST', credentials: 'same-origin',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ current_password: cur, new_password: nw })
        });
        if (!res.ok) { const d = await res.json(); throw new Error(d.detail || 'Hat nicht geklappt'); }
        const { notice } = await res.json();
        msgEl.style.color = notice ? 'var(--red)' : 'var(--green)';
        msgEl.textContent = notice || 'Passwort geändert';
        el('settings-pw-current').value = '';
        el('settings-pw-new').value = '';
        el('settings-pw-confirm').value = '';
      } catch (e) {
        msgEl.style.color = 'var(--red)';
        msgEl.textContent = e.message;
      } finally {
        saveBtn.disabled = false;
      }
    });
  }

  // ── Two-Factor Authentication ──
  const tfaContent = el('settings-2fa-content');
  if (tfaContent) {
    async function render2FA() {
      try {
        const res = await fetch('/api/auth/2fa/status', { credentials: 'same-origin' });
        const data = await res.json();
        if (data.enabled) {
          // 2FA is ON — show disable option
          tfaContent.innerHTML = `
            <div style="display:flex;align-items:center;gap:8px;margin-bottom:10px;">
              <span style="color:var(--color-save-green, #4caf50);font-size:12px;font-weight:600;">&#x2713; An</span>
              <span style="font-size:11px;opacity:0.5;">Beim Anmelden brauchst du den Code aus deiner Code-App</span>
            </div>
            <input id="tfa-disable-pw" type="password" placeholder="Passwort eingeben zum Ausschalten" autocomplete="current-password" style="padding:6px 8px;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius-s);color:var(--fg);font-family:inherit;font-size:12px;width:100%;box-sizing:border-box;margin-bottom:6px;">
            <div class="settings-row" style="justify-content:flex-end;">
              <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
              <button class="admin-btn-add" id="tfa-disable-btn" style="opacity:0.7;">Ausschalten</button>
            </div>`;
          el('tfa-disable-btn').addEventListener('click', async () => {
            const pw = el('tfa-disable-pw').value;
            const msg = el('tfa-msg');
            if (!pw) { msg.textContent = 'Bitte dein Passwort eingeben'; msg.style.color = 'var(--red)'; return; }
            try {
              const r = await fetch('/api/auth/2fa/disable', {
                method: 'POST', credentials: 'same-origin',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ password: pw })
              });
              if (!r.ok) { const d = await r.json(); throw new Error(d.detail || 'Hat nicht geklappt'); }
              render2FA();
            } catch (e) { msg.textContent = e.message; msg.style.color = 'var(--red)'; }
          });
        } else {
          // 2FA is OFF — show setup button
          tfaContent.innerHTML = `
            <div style="font-size:12px;opacity:0.6;margin-bottom:8px;">Mehr Schutz: Beim Anmelden gibst du zusätzlich einen Code aus einer Code-App auf deinem Handy ein (z. B. Google Authenticator oder Aegis).</div>
            <div class="settings-row" style="justify-content:flex-end;">
              <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
              <button class="admin-btn-add" id="tfa-setup-btn">Einrichten</button>
            </div>`;
          el('tfa-setup-btn').addEventListener('click', async () => {
            const msg = el('tfa-msg');
            try {
              const r = await fetch('/api/auth/2fa/setup', { method: 'POST', credentials: 'same-origin' });
              if (!r.ok) { const d = await r.json(); throw new Error(d.detail || 'Hat nicht geklappt'); }
              const setup = await r.json();
              const qrCode = safeRasterDataUrl(setup.qr_code);
              // Show QR code + manual secret + verify input
              tfaContent.innerHTML = `
                <div style="text-align:center;margin-bottom:12px;">
                  ${qrCode ? `<img src="${esc(qrCode)}" alt="QR-Code" style="border-radius:var(--radius-m);max-width:200px;">` : ''}
                </div>
                <div style="font-size:11px;opacity:0.5;text-align:center;margin-bottom:8px;">
                  Scanne den Code mit deiner Code-App oder tippe diesen Schlüssel ein:
                </div>
                <div style="font-family:var(--font-mono);font-size:12px;text-align:center;padding:6px;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius-s);margin-bottom:12px;word-break:break-all;user-select:all;cursor:text;">${esc(setup.secret)}</div>
                <input id="tfa-verify-code" type="text" placeholder="6-stelligen Code zur Prüfung eingeben" autocomplete="one-time-code" inputmode="numeric" maxlength="8" style="width:100%;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius-s);color:var(--fg);font-family:inherit;font-size:13px;box-sizing:border-box;text-align:center;letter-spacing:3px;margin-bottom:6px;">
                <div class="settings-row" style="justify-content:flex-end;">
                  <span id="tfa-msg" style="font-size:11px;margin-right:auto;"></span>
                  <button class="admin-btn-add" id="tfa-cancel-btn" style="opacity:0.5;">Abbrechen</button>
                  <button class="admin-btn-add" id="tfa-verify-btn">Prüfen und einschalten</button>
                </div>`;
              el('tfa-verify-code').focus();
              el('tfa-cancel-btn').addEventListener('click', () => render2FA());
              el('tfa-verify-btn').addEventListener('click', async () => {
                const code = el('tfa-verify-code').value.trim();
                const vmsg = el('tfa-msg');
                if (!code) { vmsg.textContent = 'Bitte den Code eingeben'; vmsg.style.color = 'var(--red)'; return; }
                try {
                  const vr = await fetch('/api/auth/2fa/confirm', {
                    method: 'POST', credentials: 'same-origin',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ code })
                  });
                  if (!vr.ok) { const d = await vr.json(); throw new Error(d.detail || 'Der Code stimmt nicht'); }
                  const result = await vr.json();
                  // Show backup codes
                  const codes = result.backup_codes || [];
                  tfaContent.innerHTML = `
                    <div style="color:var(--color-save-green, #4caf50);font-size:13px;font-weight:600;margin-bottom:8px;">&#x2713; Eingeschaltet</div>
                    <div style="font-size:12px;opacity:0.7;margin-bottom:8px;">Bewahre diese Ersatzcodes sicher auf. Wenn du dein Handy verlierst, kannst du jeden Code einmal statt der Code-App nutzen:</div>
                    <div style="font-family:var(--font-mono);font-size:12px;padding:8px;background:var(--bg);border:1px solid var(--border);border-radius:var(--radius-s);columns:2;column-gap:16px;margin-bottom:8px;">${codes.map(c => '<div style="margin-bottom:2px;">' + c + '</div>').join('')}</div>
                    <button class="admin-btn-add" id="tfa-done-btn">Fertig</button>`;
                  el('tfa-done-btn').addEventListener('click', () => render2FA());
                } catch (e) { vmsg.textContent = e.message; vmsg.style.color = 'var(--red)'; }
              });
            } catch (e) { msg.textContent = e.message; msg.style.color = 'var(--red)'; }
          });
        }
      } catch (_) {
        tfaContent.innerHTML = '<div style="font-size:11px;opacity:0.4;">Status konnte nicht geladen werden</div>';
      }
    }
    render2FA();
  }

  // „Auf diesem PC angemeldet bleiben“: here only switched off; it is switched on in the password window of the start.
  el('settings-stay-signed-in-toggle')?.addEventListener('change', async ({ target }) => {
    target.disabled = true;
    const response = await fetch('/api/auth/stay-signed-in', { method: 'DELETE', credentials: 'same-origin' }).catch(() => null);
    el('settings-stay-signed-in-status').textContent = response?.ok
      ? 'Beim nächsten Start fragt MyAI nach deinem Passwort. Dort kannst du es wieder anhaken.'
      : 'Das ging gerade nicht. Versuch es noch einmal.';
    if (!response?.ok) {
      target.checked = true;
      target.disabled = false;
    }
  });

  // „MyAI beenden“: without a terminal window the only way to end the installed MyAI on this PC.
  fetch('/api/myai/assistant/background', { credentials: 'same-origin' })
    .then(r => r.ok ? r.json() : null)
    .then(state => { el('settings-quit').hidden = !state?.available; }).catch(() => {});
  el('settings-quit-btn').addEventListener('click', quit);

  // Logout
  const logoutBtn = el('settings-logout-btn');
  if (logoutBtn) {
    logoutBtn.addEventListener('mouseenter', () => { logoutBtn.style.opacity = '1'; logoutBtn.style.borderColor = 'var(--red)'; logoutBtn.style.color = 'var(--red)'; });
    logoutBtn.addEventListener('mouseleave', () => { logoutBtn.style.opacity = ''; logoutBtn.style.borderColor = ''; logoutBtn.style.color = ''; });
    logoutBtn.addEventListener('click', async () => {
      let notice = '';
      try { ({ notice = '' } = await (await fetch('/api/auth/logout', { method: 'POST' })).json()); } catch (_) {}
      // SECURITY: wipe all client-side state on logout so the next user that
      // signs in on this browser doesn't inherit the previous account's
      // session id, last-used model, draft chat input, or any cached lists.
      // Keep "odysseus-last-user" so the login form remembers the username
      // (if "Remember me" was on). Without this the chat composer pre-loaded
      // the previous user's last model into a fresh session, which read as
      // cross-account leakage.
      try {
        const _keepKeys = new Set(['odysseus-last-user']);
        const _toRemove = [];
        for (let i = 0; i < localStorage.length; i++) {
          const k = localStorage.key(i);
          if (k && !_keepKeys.has(k)) _toRemove.push(k);
        }
        _toRemove.forEach(k => localStorage.removeItem(k));
        sessionStorage.clear();
        if (notice) sessionStorage.setItem('myai-logout-notice', notice);
      } catch (_) {}
      window.location.href = '/login';
    });
  }
}

async function quit() {
  if (!await uiModule.styledConfirm('MyAI ganz beenden? Automationen und der Abgleich laufen erst nach dem nächsten Start wieder.',
    { title: 'MyAI beenden', confirmText: 'Beenden', danger: true })) return;
  const response = await fetch('/api/myai/assistant/background/stop', { method: 'POST', credentials: 'same-origin' }).catch(() => null);
  if (!response?.ok) { el('settings-quit-status').textContent = 'Das ging gerade nicht. Versuch es noch einmal.'; return; }
  // The page is of no use any more: it says so instead of looking alive.
  const end = document.createElement('main');
  end.id = 'myai-ended';
  const title = document.createElement('h1');
  title.textContent = 'MyAI ist beendet';
  const how = document.createElement('p');
  how.textContent = 'Wieder öffnen: im Startmenü „MyAI“ eintippen und „MyAI (installiert)“ anklicken. Dieses Fenster kannst du schließen.';
  end.append(title, how);
  document.body.replaceChildren(end);
  document.title = 'MyAI ist beendet';
}

export function open(tab) {
  if (!modalEl) initAll();
  syncAppearanceCheckboxes();
  if (modalEl.classList.contains('hidden')) resetWindowPlacement();
  modalEl.querySelector('.settings-modal-content')?.classList.remove('modal-closing');
  modalEl.classList.remove('hidden');
  syncAdminVisibility();
  loadPackages();
  const current = modalEl.querySelector('[data-settings-tab].active')?.dataset.settingsTab;
  activateSettingsTab(tab || current || 'ai');
  // Opened without a section (the gear), the phone shows the list of sections.
  if (!tab && phoneWidth()) showPhoneList(true);
}

export function close({immediate = false} = {}) {
  if (!modalEl) return;
  notifySearchSettings(null);
  // Always clear the appearance-tab body class so the rest of the app
  // doesn't keep its dimmed state if the modal got closed mid-tab.
  document.body.classList.remove('settings-appearance-open');
  const content = modalEl.querySelector('.settings-modal-content');
  // Closing an already hidden window must not leave the exit animation on it for the next opening.
  if (immediate || modalEl.classList.contains('hidden')) {
    modalEl.classList.add('hidden');
    content?.classList.remove('modal-closing');
    return;
  }
  if (content && !content.classList.contains('modal-closing')) {
    content.classList.add('modal-closing');
    // Finish this closing once, by animation or timer; a window opened again in the meantime stays open.
    const finish = () => {
      content.removeEventListener('animationend', finish);
      if (!content.classList.contains('modal-closing')) return;
      modalEl.classList.add('hidden');
      content.classList.remove('modal-closing');
    };
    content.addEventListener('animationend', finish);
    setTimeout(finish, 250);
  } else {
    modalEl.classList.add('hidden');
  }
}

export default { open, close };
