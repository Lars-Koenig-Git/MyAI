// „Aussehen von Word und PDF“ eines Projekts: Logo, Kopfzeile, Fußzeile und Schrift, gespeichert im Projekt
// (myai/project_look.py, GET und PUT /api/projects/<id>/look) und von jedem Dokument darin beim Herunterladen als
// Word oder PDF getragen (myaiDownload.js, myaiPdfExport.js). Hier steht das Formular und der Weg zum Server.
//
//  - ``readLook(projectId)`` liest das gespeicherte Aussehen: {kopf, fuss, schrift, logo: {id, upload, name, mime} | null, at}.
//  - ``openLookSheet({projectId, opener})`` zeigt das Blatt (am Handy von unten); eine Hauptaktion „Speichern“, danach die
//    kurze Meldung mit „Rückgängig“ (das frühere Aussehen wird noch einmal gespeichert, das Logo ist dann wieder da; ein abgelöstes Logo bleibt immer unter „Dateien“).
//  - Das Logo geht den Weg jedes Bildes, das MyAI behält: geprüft nach seinem Inhalt (PNG oder JPEG, höchstens 1 MB) und
//    gesäubert, dann eine Datei des Projekts. Die Schrift gilt nur in Word.

import { prepareImage, sniffType, uploadPrepared } from './myaiDocumentImages.js?v=20261205v1';

export const FONTS = ['Calibri', 'Arial', 'Times New Roman', 'Cambria', 'Verdana'];
export const MAX_LINE = 120;
export const LOGO_BYTES = 1024 * 1024;
const LOGO_TYPES = new Set(['image/png', 'image/jpeg']);
const HEADERS = { 'Content-Type': 'application/json' };
const path = projectId => `/api/projects/${encodeURIComponent(projectId)}/look`;
const sentence = (data, fallback) => (typeof data?.detail === 'string' ? data.detail : fallback);

export async function readLook(projectId) {
  const response = await fetch(path(projectId), { credentials: 'same-origin', cache: 'no-store' });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(sentence(data, 'Das Aussehen ließ sich nicht laden.'));
  return data;
}

// What the form (or „Rückgängig“) saves: the texts, the font, the logo's upload (null: none), the time it was read at.
async function saveLook(projectId, values, expected) {
  const response = await fetch(path(projectId), {
    method: 'PUT', credentials: 'same-origin', headers: HEADERS, body: JSON.stringify({ ...values, expected }),
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(sentence(data, 'Das Aussehen ließ sich nicht speichern.'));
  return data;
}

const valuesOf = look => ({ kopf: look.kopf, fuss: look.fuss, schrift: look.schrift, upload: look.logo?.upload || null });
const sameValues = (a, b) => ['kopf', 'fuss', 'schrift', 'upload'].every(key => a[key] === b[key]);
const oneLine = text => String(text || '').replace(/\s+/g, ' ').trim();

/** Ein Logo für den Server vorbereiten: PNG oder JPEG nach dem Inhalt, höchstens 1 MB. Gibt die Upload-Kennung. */
async function uploadLogo(file) {
  const type = sniffType(new Uint8Array(await file.slice(0, 16).arrayBuffer()));
  if (!LOGO_TYPES.has(type)) throw new Error('Ein Logo ist ein PNG oder JPEG.');
  const ready = await prepareImage(file);
  if (ready.size > LOGO_BYTES) throw new Error('Das Logo ist größer als 1 MB.');
  const stored = await uploadPrepared(ready, String(file.name || 'Logo').replace(/\.[A-Za-z0-9]{2,5}$/, '').slice(0, 120) || 'Logo');
  return String(stored.url).slice('/api/upload/'.length);
}

const element = (tag, className, text) => {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
};

function field(label, input, note = null) {
  const box = element('label', 'doc-look-field');
  box.append(element('span', 'doc-look-label', label), input);
  if (note) box.append(note);
  return box;
}

export function openLookSheet({ projectId, opener = null }) {
  document.querySelector('[data-doc-look-sheet]')?.remove();
  const wrap = element('div', 'doc-form-sheet-wrap');
  wrap.dataset.docLookSheet = '1';
  const backdrop = element('div', 'doc-form-backdrop');
  const sheet = element('section', 'doc-form-sheet doc-look-sheet');
  sheet.setAttribute('role', 'dialog');
  sheet.setAttribute('aria-modal', 'true');
  sheet.setAttribute('aria-label', 'Aussehen von Word und PDF');
  wrap.append(backdrop, sheet);
  let busy = false;

  const close = () => {
    wrap.remove();
    document.removeEventListener('keydown', onKey, true);
    if (opener?.isConnected) opener.focus({ preventScroll: true });
  };
  const onKey = event => {
    if (event.key === 'Tab') {  // the keyboard stays in the sheet while it is open
      const items = [...sheet.querySelectorAll('button, input, select')].filter(item => !item.disabled);
      const edge = event.shiftKey ? items[0] : items.at(-1);
      if (items.length && (document.activeElement === edge || !sheet.contains(document.activeElement))) {
        event.preventDefault();
        (event.shiftKey ? items.at(-1) : items[0]).focus();
      }
      return;
    }
    if (event.key !== 'Escape') return;
    event.preventDefault();
    event.stopPropagation();
    close();
  };
  backdrop.addEventListener('click', close);
  document.addEventListener('keydown', onKey, true);

  const head = element('header', 'doc-form-sheet-head');
  head.append(element('span', 'doc-form-grip'), element('h3', '', 'Aussehen von Word und PDF'));
  const closeButton = element('button', 'doc-form-close', 'Schließen');
  closeButton.type = 'button';
  closeButton.addEventListener('click', close);
  head.append(closeButton);
  sheet.append(head, element('p', 'doc-form-note', 'Lädt …'));
  document.body.append(wrap);

  const fail = async error => (await import('./ui.js?v=20261223v51')).showError(error.message || 'Das ließ sich nicht speichern.');

  readLook(projectId).then(look => draw(look), async error => { await fail(error); close(); });

  function draw(look) {
    const before = valuesOf(look);
    const now = { ...before };
    sheet.replaceChildren(head);

    const preview = element('div', 'doc-look-logo');
    const picture = element('img', 'doc-look-logo-img');
    picture.alt = 'Logo';
    const none = element('span', 'doc-look-logo-none', 'Noch kein Logo');
    const choose = element('button', 'doc-look-btn', 'Logo wählen');
    choose.type = 'button';
    const remove = element('button', 'doc-look-btn', 'Entfernen');
    remove.type = 'button';
    const file = element('input');
    file.type = 'file';
    file.accept = 'image/png,image/jpeg';
    file.hidden = true;
    file.dataset.look = 'logo-file';
    choose.dataset.look = 'choose';
    remove.dataset.look = 'remove';
    const showLogo = () => {
      picture.hidden = !now.upload;
      none.hidden = !!now.upload;
      remove.hidden = !now.upload;
      choose.textContent = now.upload ? 'Logo ändern' : 'Logo wählen';
      if (now.upload) picture.src = `/api/upload/${encodeURIComponent(now.upload)}`;
    };
    preview.append(picture, none, choose, remove, file);
    showLogo();
    choose.addEventListener('click', () => file.click());
    remove.addEventListener('click', () => { now.upload = null; showLogo(); });
    file.addEventListener('change', async () => {
      const chosen = file.files?.[0];
      file.value = '';
      if (!chosen) return;
      busy = true;
      sheet.setAttribute('aria-busy', 'true');
      try {
        now.upload = await uploadLogo(chosen);
        showLogo();
      } catch (error) {
        await fail(error);
      }
      busy = false;
      sheet.removeAttribute('aria-busy');
    });

    const top = element('input', 'doc-look-input');
    top.type = 'text';
    top.maxLength = MAX_LINE;
    top.value = look.kopf;
    top.placeholder = 'Zum Beispiel dein Name oder Firmenname';
    top.autocomplete = 'off';
    top.dataset.look = 'kopf';
    const foot = element('input', 'doc-look-input');
    foot.type = 'text';
    foot.maxLength = MAX_LINE;
    foot.value = look.fuss;
    foot.placeholder = 'Zum Beispiel Adresse oder Telefon';
    foot.autocomplete = 'off';
    foot.dataset.look = 'fuss';
    const font = element('select', 'doc-look-input');
    for (const name of ['', ...FONTS]) {
      const option = element('option', '', name || 'Standard');
      option.value = name;
      font.append(option);
    }
    font.value = look.schrift;
    font.dataset.look = 'schrift';
    const fontNote = element('span', 'doc-form-note', 'Gilt nur in Word, wo die Schrift auf dem Rechner da ist. Im PDF bleibt die Schrift, wie sie ist.');
    fontNote.hidden = !look.schrift;
    fontNote.dataset.look = 'schrift-note';
    font.addEventListener('change', () => { fontNote.hidden = !font.value; });

    const logoField = element('div', 'doc-look-field');
    logoField.append(element('span', 'doc-look-label', 'Logo'), preview);
    const save = element('button', 'doc-look-save', 'Speichern');
    save.type = 'button';
    save.dataset.look = 'save';
    save.addEventListener('click', async () => {
      if (busy) return;
      now.kopf = oneLine(top.value);
      now.fuss = oneLine(foot.value);
      now.schrift = font.value;
      const ui = await import('./ui.js?v=20261223v51');
      if (sameValues(before, now)) { close(); ui.showToast('Nichts geändert.'); return; }
      busy = true;
      sheet.setAttribute('aria-busy', 'true');
      try {
        const saved = await saveLook(projectId, now, look.at);
        close();
        ui.showUndoToast('Aussehen gespeichert.', async () => {
          try {
            await saveLook(projectId, before, saved.at);
            ui.showToast('Rückgängig gemacht.');
          } catch (error) {
            ui.showError(error.message);
          }
        });
        return;
      } catch (error) {
        await fail(error);
      }
      busy = false;
      sheet.removeAttribute('aria-busy');
    });

    sheet.append(
      logoField,
      field('Kopfzeile', top),
      field('Fußzeile', foot, element('span', 'doc-form-note', 'Die Seitenzahl steht immer dabei.')),
      field('Schrift', font, fontNote),
      save,
    );
    closeButton.focus({ preventScroll: true });
  }
  return close;
}
