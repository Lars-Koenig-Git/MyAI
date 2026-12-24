// Sicherung (D1 Paket 3b): what is saved, in everyday words with numbers; two equal ways to keep it
// (a file in Downloads, a hidden area of Google Drive); restoring from either into an empty MyAI.
// Both ways seal the same password envelope on the server. Nothing runs in the background, the
// password is never kept, never put into an address and cleared from the fields after each step.
import { downloadName, saveFile, savedText, saveInAndroidDownloads } from './myaiDownload.js?v=20261223v51';
import { assistantName } from './myaiName.js?v=20261223v51';
import { SECRET_FIELD } from './myaiSecretField.js?v=20261223v52';

const API = '/api/myai/assistant/backup/';
// The largest file the server takes (64 MiB archive plus the envelope's head); larger is refused here already.
const MAX_FILE = 64 * 1024 * 1024 + 53;
const COUNTED = [['sessions', 'Chats'], ['documents', 'Dokumente'], ['memories', 'Erinnerungen'],
  ['notes', 'Notizen und Aufgaben'], ['calendar_events', 'Termine'], ['projects', 'Projekte'], ['contacts', 'Kontakte']];

// „Chats 12 · Dokumente 30 · Erinnerungen 8“: the first three always, the rest when there are any. Before a
// backup (`all`) every kind is named, also with 0, so nobody wonders whether Termine or Kontakte are in it (SI1).
export function countsText(records = {}, files = null, {all = false} = {}) {
  const number = value => Number(value || 0).toLocaleString('de-DE');
  const parts = COUNTED.filter(([key], index) => all || index < 3 || records[key] > 0)
    .map(([key, word]) => `${word} ${number(records[key])}`);
  const albums = Number(records.photo_albums || 0) + Number(records.gallery_albums || 0);
  if (albums) parts.push(`Alben ${number(albums)}`);
  if (files) parts.push(`Dateien ${number(files)}`);
  return parts.join(' · ');
}

// What a backup holds of add-ons (packages): their Vorhaben and other projects with their values, both
// already counted under „Projekte“. The add-ons themselves are installed separately. Empty without any.
export function addOnText(addOns) {
  const vorhaben = Number(addOns?.vorhaben || 0), projects = Number(addOns?.projects || 0);
  const number = value => value.toLocaleString('de-DE');
  const parts = [];
  if (vorhaben) parts.push(`${number(vorhaben)} Vorhaben`);
  if (projects) parts.push(`${number(projects)} ${projects === 1 ? 'Projekt' : 'Projekte'} mit Daten aus Erweiterungen`);
  if (!parts.length) return '';
  return `Darunter ${parts.join(' und ')}. Die Erweiterungen selbst installierst du separat.`;
}

// 14a A3: table files a backup leaves out, named in one sentence each: large ones (over 4 MB) stay on the PC, a
// normal one whose file is no longer on this device cannot go in. ``count`` is how many there are in all (the
// download names only the first three); the ones not named are counted with the last kind named.
function named(items = [], count = items.length) {
  const names = items.slice(0, 3).map(item => `„${item.name}“`);
  const more = count - names.length;
  if (more > 0) names.push(`${more.toLocaleString('de-DE')} weitere`);
  return names.length > 1 ? `${names.slice(0, -1).join(', ')} und ${names.at(-1)}` : names[0] || '';
}

const isLarge = item => (item.reason || 'large') === 'large';

export function omittedText(items = [], count = items.length) {
  if (!count) return '';
  const large = items.filter(isLarge);
  const gone = items.filter(item => !isLarge(item));
  const rest = count - items.length;
  return [
    large.length ? `Große Tabellen über 4 MB bleiben auf diesem PC und kommen nicht in die Sicherung: ${named(large, large.length + (gone.length ? 0 : rest))}.` : '',
    gone.length ? `Diese Tabellen-Dateien liegen nicht mehr auf diesem Gerät und kommen nicht in die Sicherung: ${named(gone, gone.length + rest)}.` : '',
  ].filter(Boolean).join(' ');
}

export function restoredOmittedText(items = [], count = items.length) {
  if (!count) return '';
  const kind = items.every(isLarge) ? (count === 1 ? ' (große Tabelle)' : ' (große Tabellen)') : '';
  return count === 1
    ? `Nicht in der Sicherung: ${named(items, count)}${kind}. Im Vorhaben lässt sie sich mit „Datei zuordnen“ wieder auswählen.`
    : `Nicht in der Sicherung: ${named(items, count)}${kind}. Im Vorhaben lassen sie sich mit „Datei zuordnen“ wieder auswählen.`;
}

// Ablage F: files of uploads and the gallery a backup leaves out. Too large ones (over 16 MB) in one sentence with
// where they are; the others (past 48 MB together, changed, missing …) one sentence per reason. ``count`` as above.
const TOO_LARGE = new Set(['groß']);
const WHY = {
  'voll': 'passen nicht mehr hinein, Dateien zusammen höchstens 48 MB',
  'geändert': 'außerhalb von MyAI geändert',
  'fehlt': 'fehlt im MyAI-Ordner',
  'nicht erreichbar': 'dein MyAI-Ordner ist gerade nicht erreichbar',
  'nur in der Cloud': 'liegt gerade nur in der Cloud',
};

export function leftOutText(items = [], count = items.length, {folder = false} = {}) {
  if (!count) return '';
  const groups = [];
  const large = items.filter(item => TOO_LARGE.has(item.reason));
  if (large.length) groups.push(['large', large]);
  for (const reason of Object.keys(WHY)) {
    const found = items.filter(item => item.reason === reason);
    if (found.length) groups.push([reason, found]);
  }
  const rest = count - items.length;
  return groups.map(([reason, found], index) => {
    const all = found.length + (index === groups.length - 1 ? rest : 0);
    if (reason !== 'large') return `Nicht in der Sicherung (${WHY[reason]}): ${named(found, all)}.`;
    const what = all === 1 ? 'eine große Datei' : `${all.toLocaleString('de-DE')} große Dateien`;
    const where = folder ? (all === 1 ? 'Sie liegt in deinem MyAI-Ordner.' : 'Sie liegen in deinem MyAI-Ordner.')
      : (all === 1 ? 'Sie bleibt auf diesem Gerät.' : 'Sie bleiben auf diesem Gerät.');
    return `Nicht in der Sicherung: ${what} (${named(found, all)}). ${where}`;
  }).join(' ');
}

// After a restore: what the backup did not hold, and how the old MyAI-Ordner brings files back (on a PC).
export function restoredLeftOutText(items = [], {pc = true} = {}) {
  const missing = items.length ? `Nicht in der Sicherung waren: ${named(items)}.` : '';
  const folder = pc ? 'Liegt dein alter MyAI-Ordner noch da, wähle ihn nach dem Neustart unter Einstellungen → Daten → „Deine Dateien“: MyAI erkennt deine Dateien dort am Inhalt.' : '';
  return [missing, folder].filter(Boolean).join(' ');
}

// „In deinem MyAI-Ordner (Dokumente\MyAI) liegen 42 Dateien.“; empty with „Nur in MyAI“.
export function folderText(folder) {
  if (!folder) return '';
  const files = Number(folder.files || 0);
  const many = files === 1 ? 'liegt eine Datei' : `liegen ${files.toLocaleString('de-DE')} Dateien`;
  return `In deinem MyAI-Ordner (${folder.display}) ${many}.`;
}

export function sizeText(bytes) {
  const value = Number(bytes);
  if (!Number.isFinite(value) || value <= 0) return '';
  if (value < 1024 * 1024) return `${Math.max(1, Math.round(value / 1024))} KB`;
  return `${(value / 1024 / 1024).toLocaleString('de-DE', {maximumFractionDigits: 1})} MB`;
}

// „MyAI-Sicherung 2026-12-07 14-30.myai“, in this device's time.
export function backupFileName(now = new Date(), name = assistantName()) {
  const two = value => String(value).padStart(2, '0');
  const day = `${now.getFullYear()}-${two(now.getMonth() + 1)}-${two(now.getDate())}`;
  return `${downloadName(name, 'MyAI')}-Sicherung ${day} ${two(now.getHours())}-${two(now.getMinutes())}.myai`;
}

// „Datei prüfen“/„Aus Datei wiederherstellen“: 4 bytes length, the fields (password …), the file. No address carries the password.
export function fileBody(fields, file) {
  const head = new TextEncoder().encode(JSON.stringify(fields));
  const length = new Uint8Array(4);
  new DataView(length.buffer).setUint32(0, head.length);
  return new Blob([length, head, file], {type: 'application/octet-stream'});
}

export function initMyaiBackup(nav) {
  if (!nav) return;
  const button = document.createElement('button');
  button.id = 'myai-backup-open'; button.type = 'button'; button.className = 'myai-nav-item';
  button.textContent = 'Sicherung und Wiederherstellung'; nav.append(button);
  const dialog = document.createElement('dialog'); dialog.id = 'myai-backup-dialog';
  // The provider class forces display:flex even on a closed native dialog; this one keeps normal flow.
  dialog.className = 'myai-backup-dialog myai-backup';
  dialog.setAttribute('aria-labelledby', 'myai-backup-title');
  dialog.innerHTML = `
    <div class="myai-dialog-head"><h2 id="myai-backup-title">Sicherung</h2><button type="button" class="close-btn" id="myai-backup-x" aria-label="Schließen">✖</button></div>
    <div class="myai-backup-tabs" role="tablist" id="myai-backup-tabs">
      <button type="button" role="tab" id="myai-backup-tab-save" aria-selected="true" aria-controls="myai-backup-create-form">Sichern</button>
      <button type="button" role="tab" id="myai-backup-tab-restore" aria-selected="false" aria-controls="myai-backup-restore-form">Wiederherstellen</button>
    </div>
    <section id="myai-backup-what">
      <p>Eine Sicherung enthält deine Daten auf diesem Gerät, verschlüsselt mit deinem Passwort:</p>
      <p id="myai-backup-counts" class="myai-backup-counts">Chats · Dokumente · Erinnerungen · Notizen und Aufgaben · Termine · Projekte · Kontakte · Fotos: nur deine Alben</p>
      <p id="myai-backup-add-ons" hidden></p>
      <p id="myai-backup-tables" hidden></p>
      <p id="myai-backup-folder" class="myai-backup-folder" hidden><span id="myai-backup-folder-text"></span>
        <button type="button" id="myai-backup-folder-help" class="myai-backup-help" aria-expanded="false" aria-controls="myai-backup-folder-hint" aria-label="Kurz erklärt: dein MyAI-Ordner">?</button></p>
      <p id="myai-backup-folder-hint" class="myai-backup-note" hidden>Dein MyAI-Ordner ist ein normaler Ordner. Sichere ihn wie deine anderen Dateien.</p>
      <p id="myai-backup-left-out" hidden></p>
    </section>
    <form id="myai-backup-create-form" role="tabpanel" autocomplete="on">
      <input name="username" class="myai-backup-username" autocomplete="username" value="MyAI-Sicherung" readonly tabindex="-1" aria-label="Passwortbezeichnung">
      <label>Passwort für die Sicherung, mindestens 12 Zeichen <input type="password" id="myai-backup-new-password" name="password" autocomplete="new-password" minlength="12" maxlength="1024" required></label>
      <label>Passwort wiederholen <input type="password" id="myai-backup-confirm-password" autocomplete="new-password" minlength="12" maxlength="1024" required></label>
      <p class="myai-backup-note">Schreib es auf oder speichere es in deinem Passwortmanager. MyAI merkt es sich nicht; ohne dieses Passwort lässt sich die Sicherung nicht öffnen.</p>
      <div class="myai-backup-ways">
        <div class="myai-backup-way" id="myai-backup-way-file">
          <button type="submit" id="myai-backup-save-file" class="myai-backup-primary" value="file">Auf diesem PC speichern</button>
          <small>Als Datei in deinem Download-Ordner.</small>
        </div>
        <div class="myai-backup-way" id="myai-backup-way-drive">
          <button type="submit" id="myai-backup-create" class="myai-backup-primary" value="drive">In Google Drive speichern</button>
          <button type="button" id="myai-backup-connect">Mit Google Drive verbinden</button>
          <a id="myai-backup-connect-android" class="myai-backup-link" href="/myai/android/backup-google" hidden>Mit Google Drive verbinden</a>
          <small>In einem versteckten Bereich deines Google Drive, den nur MyAI sieht.</small>
          <small id="myai-backup-connection" role="status"></small>
        </div>
      </div>
    </form>
    <form id="myai-backup-restore-form" role="tabpanel" autocomplete="on" hidden>
      <input name="username" class="myai-backup-username" autocomplete="username" value="MyAI-Sicherung" readonly tabindex="-1" aria-label="Passwortbezeichnung">
      <p>Holt eine Sicherung zurück, nur in ein leeres MyAI, zum Beispiel auf einem neuen PC. Vorhandene Daten werden nie überschrieben.</p>
      <fieldset class="myai-backup-source" id="myai-backup-source">
        <legend>Woher?</legend>
        <label><input type="radio" name="myai-backup-source" value="file" id="myai-backup-source-file" checked> <span id="myai-backup-file-source-label">Datei auf diesem PC</span></label>
        <label><input type="radio" name="myai-backup-source" value="drive" id="myai-backup-source-drive"> Google Drive</label>
      </fieldset>
      <div class="myai-backup-pick" id="myai-backup-from-file">
        <input type="file" id="myai-backup-file-input" accept=".myai" hidden>
        <button type="button" id="myai-backup-choose">Datei wählen …</button>
        <span id="myai-backup-chosen">Noch keine Datei gewählt</span>
      </div>
      <div id="myai-backup-from-drive" hidden>
        <button type="button" id="myai-backup-list">Sicherungen in Google Drive anzeigen</button>
        <label>Sicherung <select id="myai-backup-file"><option value="">Zuerst Sicherungen anzeigen</option></select></label>
        <small id="myai-backup-drive-hint">Verbinde dazu zuerst unter „Sichern“ Google Drive.</small>
      </div>
      <label>Passwort der Sicherung <input type="password" id="myai-backup-password" name="password" autocomplete="current-password" minlength="12" maxlength="1024" required></label>
      <label class="myai-backup-check"><input type="checkbox" id="myai-backup-confirm-restore"> Ich möchte diese Sicherung in dieses leere MyAI zurückholen.</label>
      <div class="myai-backup-actions">
        <button type="button" id="myai-backup-verify">Prüfen</button>
        <button type="submit" id="myai-backup-restore" class="myai-backup-primary">Wiederherstellen</button>
      </div>
    </form>
    <p id="myai-backup-status" class="myai-backup-status" role="status"></p>
    <details id="myai-backup-details" class="myai-backup-details">
      <summary>Details</summary>
      <p>Nicht in der Sicherung: Passwörter und Zugänge (Modelle, Mail, Google), Mail-Konten und Google-Kalender, deine Fotos selbst (nur die Alben) und Einstellungen wie das gewählte Chatmodell. Nach dem Wiederherstellen richtest du sie neu ein.</p>
      <p>Eine Sicherung darf höchstens 64 MB groß sein. Dateien kommen bis 16 MB mit, zusammen bis 48 MB; größere werden genannt und bleiben, wo sie sind. Ist die Sicherung trotzdem zu groß, wird nichts gespeichert, nie nur ein Teil.</p>
      <div id="myai-backup-google">
        <p><strong>Google Drive</strong> <span id="myai-backup-google-state"></span></p>
        <button type="button" id="myai-backup-refresh">Verbindung prüfen</button>
        <button type="button" id="myai-backup-disconnect">Google Drive trennen</button>
        <details id="myai-backup-desktop-setup"><summary>Google-Zugang für diesen PC einrichten</summary>
          <p>Dafür braucht es eine eigene Google-App mit Drive-Zugriff und einem Desktop-Zugang. Nach einem Geräteverlust wieder dieselbe Google-App verwenden.</p>
          <p><a href="https://developers.google.com/identity/protocols/oauth2/native-app" target="_blank" rel="noopener noreferrer">Anleitung bei Google</a></p>
          <form id="myai-backup-config">
            <label>Client-ID <input id="myai-backup-client-id" required autocomplete="off"></label>
            <label>Client-Secret, falls Google eines ausgibt <input id="myai-backup-client-secret" ${SECRET_FIELD}></label>
            <button type="submit">Auf diesem PC einrichten</button>
          </form>
        </details>
      </div>
    </details>
    <div class="myai-backup-actions">
      <a id="myai-backup-reopen" class="myai-backup-link" href="/myai/android/backup-close" hidden>MyAI schließen</a>
      <button type="button" id="myai-backup-close">Schließen</button>
    </div>`;
  document.body.append(dialog);
  const $ = id => dialog.querySelector('#' + id);
  let busy = false, configured = false, connected = false, offered = true;
  let android = false, androidDriveAvailable = false, previousConnection = null;
  let restartRequired = false, chosenFile = null, folder = null;
  const driveWay = () => !android || androidDriveAvailable;
  const source = () => (!driveWay() || $('myai-backup-source-file').checked ? 'file' : 'drive');
  const message = text => { $('myai-backup-status').textContent = text; };
  async function failure(response) {
    const data = await response.json().catch(() => null);
    return new Error(typeof data?.detail === 'string' ? data.detail : 'Das hat nicht geklappt. Versuch es noch einmal.');
  }
  async function api(path, body, method) {
    const response = await fetch(API + path, {
      method: method || (body === undefined ? 'GET' : 'POST'), credentials: 'same-origin', cache: 'no-store',
      headers: body === undefined ? {} : {'Content-Type': 'application/json'},
      ...(body === undefined ? {} : {body: JSON.stringify(body)})});
    if (!response.ok) throw await failure(response);
    return response.json();
  }
  async function sendFile(path, fields) {
    const response = await fetch(API + path, {method: 'POST', credentials: 'same-origin', cache: 'no-store',
      headers: {'Content-Type': 'application/octet-stream'}, body: fileBody(fields, chosenFile)});
    if (!response.ok) throw await failure(response);
    return response.json();
  }
  function controls() {
    for (const control of dialog.querySelectorAll('button, input, select')) control.disabled = busy;
    $('myai-backup-create').disabled = busy || !connected || restartRequired;
    $('myai-backup-create').hidden = !connected;
    $('myai-backup-connect').hidden = connected || android;
    $('myai-backup-connect').disabled = busy || !configured || restartRequired;
    $('myai-backup-connect-android').hidden = !android || !androidDriveAvailable || connected || !offered;
    $('myai-backup-connect-android').setAttribute('aria-disabled', String(busy || restartRequired));
    $('myai-backup-save-file').disabled = busy || restartRequired;
    $('myai-backup-drive-hint').hidden = connected;
    for (const id of ['myai-backup-list', 'myai-backup-file']) $(id).disabled = busy || !connected || restartRequired;
    const ready = source() === 'file' ? !!chosenFile : !!$('myai-backup-file').value;
    for (const id of ['myai-backup-verify', 'myai-backup-restore']) $(id).disabled = busy || restartRequired || !ready;
    $('myai-backup-refresh').disabled = busy || restartRequired;
    $('myai-backup-disconnect').disabled = busy || !configured || restartRequired;
    $('myai-backup-disconnect').hidden = android;
    $('myai-backup-reopen').hidden = !android || !restartRequired;
  }
  function showTab(name) {
    const save = name === 'save';
    $('myai-backup-tab-save').setAttribute('aria-selected', String(save));
    $('myai-backup-tab-restore').setAttribute('aria-selected', String(!save));
    $('myai-backup-what').hidden = !save;
    $('myai-backup-create-form').hidden = !save;
    $('myai-backup-restore-form').hidden = save;
    message('');
  }
  function showSource() {
    $('myai-backup-source').hidden = !driveWay();
    $('myai-backup-from-file').hidden = source() !== 'file';
    $('myai-backup-from-drive').hidden = source() !== 'drive';
    controls();
  }
  function setPlatform(profile) {
    android = profile.runtime?.platform === 'android';
    androidDriveAvailable = android && profile.runtime?.google_drive_backup === true;
    $('myai-backup-save-file').textContent = android ? 'Auf diesem Handy speichern' : 'Auf diesem PC speichern';
    $('myai-backup-file-source-label').textContent = android ? 'Datei auf diesem Handy' : 'Datei auf diesem PC';
    $('myai-backup-way-drive').hidden = !driveWay();
    $('myai-backup-google').hidden = !driveWay();
    $('myai-backup-desktop-setup').hidden = android;
    if (!driveWay()) $('myai-backup-source-file').checked = true;
    showSource();
  }
  function clearArchiveSelection() {
    const option = document.createElement('option');
    option.value = '';
    option.textContent = 'Zuerst Sicherungen anzeigen';
    $('myai-backup-file').replaceChildren(option);
    $('myai-backup-password').value = '';
    $('myai-backup-confirm-restore').checked = false;
  }
  function clearFile() {
    chosenFile = null;
    $('myai-backup-file-input').value = '';
    $('myai-backup-chosen').textContent = 'Noch keine Datei gewählt';
  }
  function showAddOns(text) {
    $('myai-backup-add-ons').textContent = text;
    $('myai-backup-add-ons').hidden = !text;
  }
  function showTables(text) {
    $('myai-backup-tables').textContent = text;
    $('myai-backup-tables').hidden = !text;
  }
  function showFiles(where, leftOut) {
    folder = where || null;
    $('myai-backup-folder-text').textContent = folderText(folder);
    $('myai-backup-folder').hidden = !folder;
    const text = leftOutText(leftOut, leftOut?.length, {folder: Boolean(folder)});
    $('myai-backup-left-out').textContent = text;
    $('myai-backup-left-out').hidden = !text;
  }
  async function loadCounts() {
    showAddOns('');
    showTables('');
    showFiles(null, []);
    try {
      const {records, add_ons, omitted, left_out, folder: where} = await api('overview');
      showAddOns(addOnText(add_ons));
      showTables(omittedText(omitted));
      showFiles(where, left_out);
      const albums = Number(records.photo_albums || 0) + Number(records.gallery_albums || 0);
      $('myai-backup-counts').textContent = countsText({...records, photo_albums: 0, gallery_albums: 0}, null, {all: true})
        + ` · Fotos: nur deine Alben${albums ? ` (${albums.toLocaleString('de-DE')})` : ''}`;
    } catch (_) {
      $('myai-backup-counts').textContent = 'Chats · Dokumente · Erinnerungen · Notizen und Aufgaben · Termine · Projekte · Kontakte · Fotos: nur deine Alben';
    }
  }
  async function load() {
    const state = await api('status');
    if (state.restart_required) {
      markRestartRequired(state.android_host);
      return;
    }
    const google = driveWay() ? await api('google') : {};
    const connection = JSON.stringify([!!google.configured, !!google.connected, google.account_email || '']);
    if (previousConnection !== null && connection !== previousConnection) clearArchiveSelection();
    previousConnection = connection;
    configured = google.configured; connected = google.connected;
    offered = google.offered !== false;
    if (!android) $('myai-backup-client-id').value = google.client_id || '';
    const account = google.account_email ? ' (' + google.account_email + ')' : '';
    const line = connected ? `Verbunden${account}.`
      : android && !offered ? 'Google Drive gibt es hier noch nicht. Speichere vorerst auf diesem Handy.'
      : configured || android ? 'Noch nicht verbunden.' : 'Auf diesem PC noch nicht eingerichtet (unter „Details“).';
    $('myai-backup-connection').textContent = line;
    $('myai-backup-google-state').textContent = !connected ? line : android
      ? `${line} Die Freigabe kann nach einiger Zeit ablaufen; verbinde dann neu.` : `${line} MyAI sichert nur, wenn du es hier sagst.`;
    controls();
  }
  function markRestartRequired(isAndroid) {
    restartRequired = true;
    android = isAndroid;
    clearArchiveSelection();
    clearFile();
    showBackupForms(false);
    message(android ? 'Schließe MyAI und öffne die App erneut, damit die Wiederherstellung geladen wird.'
      : 'Schließe MyAI ganz und starte es neu, damit die Wiederherstellung geladen wird.');
    controls();
  }
  async function run(operation) {
    if (busy) return;
    busy = true; controls(); message('Bitte warten …');
    try { await operation(); }
    catch (error) { message(error.message || 'Das hat nicht geklappt. Versuch es noch einmal.'); }
    finally { busy = false; controls(); }
  }
  function clearPasswords() {
    for (const id of ['myai-backup-new-password', 'myai-backup-confirm-password', 'myai-backup-password', 'myai-backup-client-secret']) $(id).value = '';
  }
  function showBackupForms(available) {
    for (const child of dialog.children) {
      child.hidden = !available && child.tagName !== 'H2' && child.id !== 'myai-backup-status'
        && !child.classList.contains('myai-backup-actions');
    }
    // Each opening starts with „Sichern“.
    if (available) showTab('save');
  }
  async function prepareDialog(resultMessage = '') {
    let profile;
    // Loaded here: the provider setup touches the page when it loads (and the helpers above stay testable).
    try { profile = await (await import('./myaiProviderSetup.js?v=20261223v52')).getMyAIProfile(); }
    catch (error) {
      const state = await api('status');
      if (!state.restart_required) throw error;
      markRestartRequired(state.android_host);
      return;
    }
    showBackupForms(true);
    setPlatform(profile);
    await load();
    if (!restartRequired) await loadCounts();
    message(restartRequired ? $('myai-backup-status').textContent : resultMessage);
  }
  button.addEventListener('click', () => {
    showBackupForms(false); message('Einen Moment …'); dialog.showModal(); run(() => prepareDialog());
  });
  $('myai-backup-tab-save').addEventListener('click', () => { if (!busy) showTab('save'); });
  $('myai-backup-tab-restore').addEventListener('click', () => { if (!busy) showTab('restore'); });
  for (const radio of dialog.querySelectorAll('[name="myai-backup-source"]')) radio.addEventListener('change', showSource);
  $('myai-backup-close').addEventListener('click', () => { if (!busy) { clearPasswords(); dialog.close(); } });
  $('myai-backup-x').addEventListener('click', () => $('myai-backup-close').click());
  $('myai-backup-connect-android').addEventListener('click', event => {
    if (busy || restartRequired) event.preventDefault();
  });
  dialog.addEventListener('cancel', event => { if (busy) event.preventDefault(); else clearPasswords(); });
  $('myai-backup-config').addEventListener('submit', event => { event.preventDefault(); run(async () => {
    const secret = $('myai-backup-client-secret').value;
    await api('google', {client_id: $('myai-backup-client-id').value.trim(), client_secret: secret});
    $('myai-backup-client-secret').value = ''; await load();
    message('Auf diesem PC eingerichtet. Google hat noch nichts bekommen; verbinde jetzt Google Drive.');
  }); });
  $('myai-backup-connect').addEventListener('click', () => {
    if (busy || android) return;
    const popup = window.open('about:blank', 'myai-google-backup');
    if (!popup) { message('Bitte das Anmeldefenster im Browser erlauben.'); return; }
    popup.opener = null;
    run(async () => {
      try {
        const result = await api('google/login', {}); const url = new URL(result.authorization_url);
        if (url.protocol !== 'https:' || url.hostname !== 'accounts.google.com') throw new Error('Ungültiges Anmeldeziel.');
        popup.location.href = url.href; message('Bitte im Google-Fenster anmelden und danach unter „Details“ „Verbindung prüfen“ wählen.');
      } catch (error) { popup.close(); throw error; }
    });
  });
  $('myai-backup-refresh').addEventListener('click', () => run(load));
  $('myai-backup-disconnect').addEventListener('click', () => run(async () => {
    await api('google', undefined, 'DELETE'); await load();
    message('Google Drive getrennt. Sicherungen dort bleiben erhalten. Die Freigabe kannst du zusätzlich in deinem Google-Konto entfernen.');
  }));
  $('myai-backup-create-form').addEventListener('submit', event => { event.preventDefault(); run(async () => {
    const password = $('myai-backup-new-password').value, confirm = $('myai-backup-confirm-password').value;
    const where = event.submitter?.value === 'drive' ? 'drive' : 'file';
    try {
      if (password !== confirm) throw new Error('Die beiden Passwörter stimmen nicht überein.');
      if (where === 'drive') {
        const data = await api('create', {password, confirm_password: confirm});
        message([`Gesichert: ${countsText(data.summary.records, data.summary.files)}.`, omittedText(data.summary.omitted),
          leftOutText(data.summary.left_out, data.summary.left_out?.length, {folder: Boolean(folder)}),
          'Die Sicherung liegt im versteckten Bereich deines Google Drive.'].filter(Boolean).join(' '));
        return;
      }
      const response = await fetch(API + 'file', {method: 'POST', credentials: 'same-origin', cache: 'no-store',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({password, confirm_password: confirm})});
      if (!response.ok) throw await failure(response);
      let summary = {};
      try { summary = JSON.parse(response.headers.get('x-myai-backup-summary') || '{}'); } catch (_) { summary = {}; }
      const archive = await response.blob();
      const name = backupFileName();
      if (android) {
        await saveInAndroidDownloads(archive, name);
        message([`Sicherung erstellt: ${countsText(summary.records, summary.files)}.`,
          omittedText(summary.omitted, summary.omitted_count), leftOutText(summary.left_out, summary.left_out_count),
          'Dein Handy meldet, sobald die Datei gespeichert ist.']
          .filter(Boolean).join(' '));
      } else {
        saveFile(archive, name, {quiet: true});
        message([`Gesichert: ${countsText(summary.records, summary.files)}.`,
          omittedText(summary.omitted, summary.omitted_count),
          leftOutText(summary.left_out, summary.left_out_count, {folder: Boolean(folder)}), savedText(name)]
          .filter(Boolean).join(' '));
      }
    } finally { $('myai-backup-new-password').value = ''; $('myai-backup-confirm-password').value = ''; }
  }); });
  $('myai-backup-list').addEventListener('click', () => run(async () => {
    const data = await api('google/files'); $('myai-backup-file').replaceChildren();
    for (const file of data.backups) {
      const option = document.createElement('option'); option.value = file.id;
      const when = file.created_time ? new Date(file.created_time).toLocaleString('de-DE', {dateStyle: 'medium', timeStyle: 'short'}) : 'Sicherung';
      option.textContent = [when, sizeText(file.size)].filter(Boolean).join(' · ');
      $('myai-backup-file').append(option);
    }
    message(data.backups.length === 1 ? 'Eine Sicherung gefunden.' : data.backups.length ? `${data.backups.length} Sicherungen gefunden.`
      : 'In Google Drive liegt noch keine Sicherung von MyAI.');
  }));
  $('myai-backup-file').addEventListener('change', controls);
  $('myai-backup-folder-help').addEventListener('click', () => {
    const open = $('myai-backup-folder-hint').hidden;
    $('myai-backup-folder-hint').hidden = !open;
    $('myai-backup-folder-help').setAttribute('aria-expanded', String(open));
  });
  $('myai-backup-choose').addEventListener('click', () => { if (!busy) $('myai-backup-file-input').click(); });
  $('myai-backup-file-input').addEventListener('change', () => {
    const file = $('myai-backup-file-input').files?.[0] || null;
    clearFile();
    if (file && file.size > MAX_FILE) {
      message('Die Datei ist zu groß für eine MyAI-Sicherung (höchstens 64 MB).');
    } else if (file) {
      chosenFile = file;
      $('myai-backup-chosen').textContent = `${file.name} · ${sizeText(file.size)}`;
      message('');
    }
    controls();
  });
  async function fromSource(action, fields) {
    if (source() === 'file') {
      if (!chosenFile) throw new Error('Bitte zuerst die Sicherungsdatei wählen.');
      return sendFile('file/' + action, fields);
    }
    const id = $('myai-backup-file').value;
    if (!id) throw new Error('Bitte eine Sicherung auswählen.');
    return api(action, {file_id: id, ...fields});
  }
  $('myai-backup-verify').addEventListener('click', () => run(async () => {
    try {
      const data = await fromSource('verify', {password: $('myai-backup-password').value});
      message([`${data.note} Darin: ${countsText(data.summary.records, data.summary.files)}.`,
        addOnText(data.summary.add_ons), restoredOmittedText(data.summary.omitted),
        data.summary.left_out?.length ? `Nicht in der Sicherung: ${named(data.summary.left_out)}.` : '']
        .filter(Boolean).join(' '));
    } finally { $('myai-backup-password').value = ''; }
  }));
  $('myai-backup-restore-form').addEventListener('submit', event => { event.preventDefault(); run(async () => {
    if (!$('myai-backup-confirm-restore').checked) throw new Error('Bitte das Häkchen setzen, dass du diese Sicherung zurückholen möchtest.');
    try {
      const data = await fromSource('restore', {password: $('myai-backup-password').value, confirmed: true});
      if (data.restart_required) markRestartRequired(android);
      message([data.note, restoredOmittedText(data.summary?.omitted),
        restoredLeftOutText(data.summary?.left_out || [], {pc: !android})].filter(Boolean).join(' '));
    } finally { $('myai-backup-password').value = ''; $('myai-backup-confirm-restore').checked = false; }
  }); });
  window.addEventListener('pagehide', clearPasswords);
  const returnUrl = new URL(location.href);
  const returnedConnected = returnUrl.searchParams.get('myai_backup_connected') === '1';
  const returnedError = returnUrl.searchParams.get('myai_backup_error');
  const hasBackupReturn = returnUrl.searchParams.has('myai_backup_connected') || returnUrl.searchParams.has('myai_backup_error');
  if (hasBackupReturn) {
    for (const key of [...returnUrl.searchParams.keys()]) {
      if (key.startsWith('myai_backup_')) returnUrl.searchParams.delete(key);
    }
    history.replaceState(history.state, '', returnUrl.pathname + returnUrl.search + returnUrl.hash);
    const resultMessage = returnedConnected ? 'Google Drive ist verbunden.' : ({
      services_unavailable: 'Google Drive benötigt aktuelle Google Play-Dienste auf diesem Gerät.',
      access_denied: 'Die Google-Freigabe wurde abgelehnt. Du kannst die Anmeldung erneut starten.',
      invalid_state: 'Die Google-Anmeldung ist abgelaufen oder ungültig. Bitte erneut verbinden.',
      provider_error: 'Google konnte die Anmeldung nicht abschließen. Bitte erneut verbinden.'
    }[returnedError] || (returnedError ? 'Die Google-Anmeldung ist fehlgeschlagen (' + returnedError + ').' : ''));
    showBackupForms(false); message('Google-Anmeldung wird geprüft …'); dialog.showModal(); run(() => prepareDialog(resultMessage));
  }
}
