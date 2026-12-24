// MyAI Contacts: the owner-scoped address book. It is its own area (side menu, „+“ in the tabs of a chat, „Mehr“ on
// the phone) and opens from Mail too, then with „Zurück zur Mail“.
// Contacts remain separate from Brain and enter chat context only after an
// explicit item handoff through the contextual assistant.

import { emptyHtml } from './myaiEmpty.js?v=20261223v51';
import { styledConfirm, showError } from './ui.js?v=20261223v51';
import Modals from './modalManager.js?v=20261210v10';
import { saveUrl } from './myaiDownload.js?v=20261223v51';

const API = '/api/myai/contacts';
const byId = id => document.getElementById(id);

let contacts = [];
let selectedId = '';
let creating = false;
let searchTimer = null;

function escapeHtml(value) {
  const node = document.createElement('div');
  node.textContent = String(value || '');
  return node.innerHTML;
}

function first(values) {
  return Array.isArray(values) ? String(values[0] || '') : '';
}

async function responseJson(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || data.error || `Anfrage fehlgeschlagen (${response.status})`);
  return data;
}

function ensureModal() {
  let modal = byId('myai-contacts-modal');
  if (modal) return modal;

  modal = document.createElement('div');
  modal.id = 'myai-contacts-modal';
  modal.className = 'modal hidden';
  modal.setAttribute('aria-hidden', 'true');
  modal.innerHTML = `
    <div class="modal-content myai-contacts-content" role="dialog" aria-modal="true" aria-label="Kontakte">
      <div class="modal-header">
        <h4>Kontakte</h4>
        <button type="button" id="myai-contacts-close" class="myai-contact-back" aria-label="Zurück zur Mail">
          <span aria-hidden="true">←</span><span>Zurück zur Mail</span>
        </button>
      </div>
      <div class="modal-body myai-contacts-body">
        <section class="myai-contacts-intro myai-area-hint" data-myai-hint="contacts" aria-label="Über die Kontakte" hidden>
          <div>
            <strong>Menschen, denen du schreibst</strong>
            <span>Beim Schreiben einer Mail schlägt MyAI Adressen von hier vor. Im Chat nutzt MyAI einen Kontakt nur, wenn du nach ihm fragst; zur Erinnerung wird nichts davon. Die Kontakte gehören nur zu deinem Konto.</span>
          </div>
          <button type="button" class="myai-area-hint-done" data-myai-hint-done>Verstanden</button>
        </section>
        <div class="myai-contacts-toolbar">
          <label class="myai-contacts-search">
            <span class="a11y-visually-hidden">Kontakte suchen</span>
            <input id="myai-contacts-search" type="search" autocomplete="off" placeholder="Name, Mail oder Telefon">
          </label>
          <button type="button" class="myai-contact-secondary" id="myai-contacts-import">Importieren</button>
          <button type="button" class="myai-contact-secondary" id="myai-contacts-export">Herunterladen</button>
          <button type="button" class="myai-provider-primary" id="myai-contacts-add">Neuer Kontakt</button>
          <input id="myai-contacts-file" type="file" accept=".vcf,.vcard,.csv,text/vcard,text/csv" hidden>
        </div>
        <div class="myai-contacts-status" id="myai-contacts-status" role="status" aria-live="polite"></div>
        <div class="myai-contacts-layout">
          <section class="myai-contacts-list-pane" aria-label="Kontaktliste">
            <div class="myai-contacts-count" id="myai-contacts-count"></div>
            <div class="myai-contacts-list" id="myai-contacts-list"></div>
          </section>
          <section class="myai-contact-detail" id="myai-contact-detail" aria-label="Kontaktdaten"></section>
        </div>
      </div>
      <button type="button" class="myai-fab" id="myai-contacts-fab" aria-label="Neuer Kontakt" title="Neuer Kontakt">+</button>
    </div>`;
  document.body.appendChild(modal);
  try {
    Modals.register('myai-contacts-modal', { closeFn: close });
  } catch (_) {}

  byId('myai-contacts-close')?.addEventListener('click', close);
  const startContact = () => {
    creating = true;
    selectedId = '';
    render();
    byId('myai-contact-name')?.focus();
  };
  byId('myai-contacts-add')?.addEventListener('click', startContact);
  byId('myai-contacts-fab')?.addEventListener('click', startContact);
  byId('myai-contacts-search')?.addEventListener('input', event => {
    clearTimeout(searchTimer);
    searchTimer = window.setTimeout(() => load(event.target.value), 180);
  });
  byId('myai-contacts-import')?.addEventListener('click', () => byId('myai-contacts-file')?.click());
  byId('myai-contacts-file')?.addEventListener('change', importFile);
  byId('myai-contacts-export')?.addEventListener('click', exportContacts);
  byId('myai-contacts-list')?.addEventListener('click', event => {
    if (event.target.closest('[data-empty-new]')) { startContact(); return; }
    const card = event.target.closest('[data-contact-id]');
    if (!card) return;
    selectedId = card.dataset.contactId || '';
    creating = false;
    render();
    revealDetail();
  });
  byId('myai-contact-detail')?.addEventListener('submit', saveContact);
  byId('myai-contact-detail')?.addEventListener('click', handleDetailAction);
  return modal;
}

// Stacked (narrow window, phone): the contact stands below the list, so bring it into view after choosing one.
function revealDetail() {
  const detail = byId('myai-contact-detail');
  const pane = document.querySelector('.myai-contacts-list-pane');
  if (!detail || !pane) return;
  if (detail.getBoundingClientRect().top >= pane.getBoundingClientRect().bottom - 1) detail.scrollIntoView({ block: 'nearest' });
}

function setStatus(message = '', kind = '') {
  const status = byId('myai-contacts-status');
  if (!status) return;
  status.textContent = message;
  status.dataset.kind = kind;
}

function renderList() {
  const list = byId('myai-contacts-list');
  const count = byId('myai-contacts-count');
  if (!list || !count) return;
  count.textContent = `${contacts.length} ${contacts.length === 1 ? 'Kontakt' : 'Kontakte'}`;
  if (!contacts.length) {
    list.innerHTML = byId('myai-contacts-search')?.value.trim()
      ? emptyHtml({ icon: '◎', title: 'Nichts gefunden' })
      : emptyHtml({ icon: '◎', title: 'Noch keine Kontakte', action: 'Neuer Kontakt', attrs: 'data-empty-new',
        text: 'Füge jemanden hinzu oder importiere ein Adressbuch. MyAI schlägt die Adressen beim Schreiben vor.' });
    return;
  }
  list.innerHTML = contacts.map(contact => {
    const selected = contact.id === selectedId;
    const initial = String(contact.name || first(contact.emails) || '?').trim().charAt(0).toUpperCase();
    const detail = first(contact.emails) || first(contact.phones) || contact.address || 'Keine Mailadresse';
    return `
      <button type="button" class="myai-contact-card${selected ? ' selected' : ''}" data-contact-id="${escapeHtml(contact.id)}" aria-pressed="${selected}">
        <span class="myai-contact-avatar" aria-hidden="true">${escapeHtml(initial)}</span>
        <span><strong>${escapeHtml(contact.name || 'Kontakt')}</strong><small>${escapeHtml(detail)}</small></span>
      </button>`;
  }).join('');
}

function renderDetail() {
  const panel = byId('myai-contact-detail');
  if (!panel) return;
  const contact = contacts.find(item => item.id === selectedId);
  panel.hidden = !creating && !contacts.length;
  if (!creating && !contact) {
    panel.innerHTML = `
      <div class="myai-contact-placeholder">
        <span aria-hidden="true">✦</span>
        <strong>Kontakt auswählen</strong>
        <p>Adresse ansehen, eine Mail beginnen oder den Kontakt bearbeiten.</p>
      </div>`;
    return;
  }
  const value = contact || { name: '', emails: [], phones: [], address: '' };
  panel.dataset.contactId = contact?.id || '';
  panel.innerHTML = `
    <form class="myai-contact-form">
      <div class="myai-contact-form-title">
        <div><span class="myai-brain-eyebrow">${creating ? 'Neuer Kontakt' : 'Kontaktdaten'}</span><h3>${escapeHtml(value.name || 'Neuer Kontakt')}</h3></div>
        ${contact ? '<span class="myai-contact-source">MyAI-Adressbuch</span>' : ''}
      </div>
      <label><span>Name</span><input id="myai-contact-name" name="name" maxlength="300" value="${escapeHtml(value.name)}" placeholder="Vor- und Nachname"></label>
      <label><span>Mailadressen</span><textarea id="myai-contact-emails" name="emails" rows="3" placeholder="Eine Mailadresse pro Zeile">${escapeHtml((value.emails || []).join('\n'))}</textarea></label>
      <label><span>Telefonnummern</span><textarea id="myai-contact-phones" name="phones" rows="2" placeholder="Eine Nummer pro Zeile">${escapeHtml((value.phones || []).join('\n'))}</textarea></label>
      <label><span>Anschrift</span><textarea id="myai-contact-address" name="address" rows="3" maxlength="3000" placeholder="Postanschrift">${escapeHtml(value.address || '')}</textarea></label>
      <div class="myai-contact-form-actions">
        ${contact && first(contact.emails) ? '<button type="button" class="myai-contact-secondary" data-contact-action="email">Mail schreiben</button>' : ''}
        ${contact ? '<button type="button" class="myai-contact-secondary" data-contact-action="ask">MyAI fragen</button>' : ''}
        ${contact ? '<button type="button" class="myai-contact-danger" data-contact-action="delete">Löschen</button>' : '<button type="button" class="myai-contact-secondary" data-contact-action="cancel">Abbrechen</button>'}
        <button type="submit" class="myai-provider-primary">Speichern</button>
      </div>
    </form>`;
}

function render() {
  renderList();
  renderDetail();
  window.__myaiRefreshContext?.();
}

async function load(query = '') {
  ensureModal();
  setStatus('Kontakte werden geladen …');
  try {
    const data = await responseJson(await fetch(`${API}?q=${encodeURIComponent(query)}`, { credentials: 'same-origin' }));
    contacts = Array.isArray(data.contacts) ? data.contacts : [];
    if (selectedId && !contacts.some(item => item.id === selectedId)) selectedId = '';
    setStatus('');
    render();
  } catch (error) {
    setStatus(error.message || 'Die Kontakte konnten nicht geladen werden.', 'error');
  }
}

function lines(value) {
  return String(value || '').split(/\r?\n|;/).map(item => item.trim()).filter(Boolean);
}

async function saveContact(event) {
  event.preventDefault();
  const contactId = byId('myai-contact-detail')?.dataset.contactId || '';
  const payload = {
    name: byId('myai-contact-name')?.value || '',
    emails: lines(byId('myai-contact-emails')?.value),
    phones: lines(byId('myai-contact-phones')?.value),
    address: byId('myai-contact-address')?.value || '',
  };
  setStatus(contactId ? 'Änderungen werden gespeichert …' : 'Kontakt wird hinzugefügt …');
  try {
    const response = await fetch(contactId ? `${API}/${encodeURIComponent(contactId)}` : API, {
      method: contactId ? 'PUT' : 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    const data = await responseJson(response);
    selectedId = data.contact?.id || contactId;
    creating = false;
    await load(byId('myai-contacts-search')?.value || '');
    setStatus(data.duplicate ? 'Diese Mailadresse ist schon in deinen Kontakten.' : 'Kontakt gespeichert.', 'success');
  } catch (error) {
    setStatus(error.message || 'Der Kontakt konnte nicht gespeichert werden.', 'error');
  }
}

async function handleDetailAction(event) {
  const action = event.target.closest('[data-contact-action]')?.dataset.contactAction;
  if (!action) return;
  const contact = contacts.find(item => item.id === selectedId);
  if (action === 'cancel') {
    creating = false;
    render();
    return;
  }
  if (!contact) return;
  if (action === 'email') {
    const address = first(contact.emails);
    if (!address) return;
    close();
    const ok = await window.__myaiComposeEmailTo?.(address, contact.name || '');
    if (!ok) showError?.('Die Mail konnte nicht begonnen werden.');
    return;
  }
  if (action === 'ask') {
    window.__myaiOpenWorkspaceAssistant?.('contacts');
    return;
  }
  if (action === 'delete') {
    const ok = await styledConfirm(`${contact.name || 'Diesen Kontakt'} löschen?`, {
      confirmText: 'Löschen', cancelText: 'Abbrechen', danger: true,
    });
    if (!ok) return;
    setStatus('Kontakt wird gelöscht …');
    try {
      await responseJson(await fetch(`${API}/${encodeURIComponent(contact.id)}`, {
        method: 'DELETE', credentials: 'same-origin',
      }));
      selectedId = '';
      await load(byId('myai-contacts-search')?.value || '');
      setStatus('Kontakt gelöscht.', 'success');
    } catch (error) {
      setStatus(error.message || 'Der Kontakt konnte nicht gelöscht werden.', 'error');
    }
  }
}

async function importFile(event) {
  const input = event.target;
  const file = input.files?.[0];
  if (!file) return;
  setStatus(`${file.name} wird importiert …`);
  try {
    if (file.size > 2_000_000) throw new Error('Bitte eine vCard- oder CSV-Datei bis 2 MB wählen.');
    const text = await file.text();
    const data = await responseJson(await fetch(`${API}/import`, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ text }),
    }));
    await load('');
    const search = byId('myai-contacts-search');
    if (search) search.value = '';
    setStatus(`${data.imported || 0} ${data.imported === 1 ? 'Kontakt' : 'Kontakte'} importiert.`, 'success');
  } catch (error) {
    setStatus(error.message || 'Diese Datei konnte nicht importiert werden.', 'error');
  } finally {
    input.value = '';
  }
}

function exportContacts() {
  // Daten verwalten, Paket 2: as a file in the download folder, with the message where it lies.
  saveUrl(`${API}/export?format=vcf`, 'Kontakte.vcf', {tell: (text, failed) => setStatus(text, failed ? 'error' : 'success')}).catch(() => {});
}

// Die Suche oben öffnet einen gefundenen Kontakt direkt (SU1). fromMail: aus der Mail heraus, mit „Zurück zur Mail“.
async function open({ contactId = '', fromMail = false } = {}) {
  const modal = ensureModal();
  document.body.classList.toggle('myai-mail-contacts-open', Boolean(fromMail));
  modal.classList.remove('hidden');
  modal.style.display = '';
  modal.setAttribute('aria-hidden', 'false');
  const search = byId('myai-contacts-search');
  if (contactId) {
    selectedId = String(contactId);
    creating = false;
    if (search) search.value = '';
  }
  await load(search?.value || '');
}

function close() {
  const modal = byId('myai-contacts-modal');
  modal?.classList.add('hidden');
  modal?.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('myai-mail-contacts-open');
}

// Was ein Reiter „Kontakte“ sich merkt: die Suche und den gewählten Kontakt.
function getView() {
  const modal = byId('myai-contacts-modal');
  if (!modal || modal.classList.contains('hidden')) return null;
  const query = byId('myai-contacts-search')?.value || '';
  return { query, selected: creating ? '' : selectedId };
}

async function setView(view = {}) {
  ensureModal();
  const search = byId('myai-contacts-search');
  const query = String(view?.query || '').slice(0, 200);
  if (search) search.value = query;
  selectedId = String(view?.selected || '');
  creating = false;
  await load(query);
}

function activeContactContext() {
  const modal = byId('myai-contacts-modal');
  if (!modal || modal.classList.contains('hidden')) return null;
  const contact = contacts.find(item => item.id === selectedId);
  if (!contact) return null;
  return { kind: 'contact', id: contact.id, label: `Kontakt: ${contact.name || first(contact.emails) || 'ausgewählter Kontakt'}` };
}

window.myaiContacts = { open, close, reload: load, activeContext: activeContactContext, getView, setView };

export { activeContactContext, close, getView, open, setView };
