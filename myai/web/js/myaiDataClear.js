// Bereich leeren (B2): one place to clear an area. Memories, documents, attachments and a few more go
// through MyAI's own routes (myai/data_clear.py); the other areas use the same single delete routes as
// everywhere else, so paired devices get each deletion through the sync and nothing comes back.
// Before each clear the question says how many entries it takes.
//
// „Alle meine Daten auf diesem Gerät löschen“ (Paket 3c) sits at the bottom of the same settings page:
// the device becomes as new; the other devices keep everything (myai/app/device_wipe.py).
import uiModule from './ui.js?v=20261223v51';

const AREAS = {
  memories: 'Alle Erinnerungen und „Über dich“',
  chats: 'Alle Chats (mit Stern markierte bleiben)',
  documents: 'Alle Dokumente',
  projects: 'Alle Projekte',
  attachments: 'Alle Anhänge (Dateien in Chats und Projekten)',
  skills: 'Alle Arbeitsweisen',
  notes: 'Alle Aufgaben und Notizen',
  gallery: 'Alle Bilder der Galerie',
  literature: 'Alle Literatur in allen Projekten',
  signatures: 'Alle gespeicherten Unterschriften',
  usage: 'Alle Verbrauchszahlen (Kosten auf diesem Gerät)',
};

// One and many, for „32 Dokumente löschen?“.
const NOUNS = {
  memories: ['Erinnerung', 'Erinnerungen'],
  chats: ['Chat', 'Chats'],
  documents: ['Dokument', 'Dokumente'],
  projects: ['Projekt', 'Projekte'],
  attachments: ['Anhang', 'Anhänge'],
  skills: ['Arbeitsweise', 'Arbeitsweisen'],
  notes: ['Aufgabe oder Notiz', 'Aufgaben und Notizen'],
  gallery: ['Bild', 'Bilder'],
  literature: ['Literaturangabe', 'Literaturangaben'],
  signatures: ['Unterschrift', 'Unterschriften'],
  usage: ['Verbrauchseintrag', 'Verbrauchseinträge'],
};

const TRASHED_CHATS = 'Die Chats kommen in den Papierkorb und verschwinden nach 30 Tagen.';
const TRASHED_DOCUMENTS = 'Die Dokumente kommen in den Papierkorb und verschwinden nach 30 Tagen.';
const FINAL = 'Das lässt sich nicht rückgängig machen; eine Sicherung bleibt, wie sie ist.';
const HINTS = {
  chats: TRASHED_CHATS,
  documents: TRASHED_DOCUMENTS,
  projects: 'Chats, Dokumente und To-dos darin bleiben und liegen danach ohne Projekt. Literatur und Dateien der Projekte gehen mit. '
    + 'Vorhaben aus Erweiterungen bleiben; die löschst du im Bereich der Erweiterung.',
  attachments: 'In den Chats steht dann „Anhang gelöscht“. Was MyAI noch braucht, bleibt. '
    + 'Wie Tabellen in deinen Vorhaben zu lesen waren, wird auf allen Geräten gelöscht. '
    + 'Das lässt sich nicht rückgängig machen; eine Sicherung bleibt, wie sie ist.',
};
// These go into the Papierkorb; the rest is gone at once.
const TRASH_AREAS = new Set(['chats', 'documents']);

function counted(area, count) {
  const [one, many] = NOUNS[area];
  return `${count} ${count === 1 ? one : many}`;
}

async function json(url, options) {
  const response = await fetch(url, {credentials: 'same-origin', ...options});
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Das ging nicht.');
  return body;
}

const confirmed = route => json(route, {method: 'POST', headers: {'Content-Type': 'application/json'},
  body: JSON.stringify({confirm: 'LEEREN'})});

async function each(items, remove, progress) {
  let done = 0;
  let kept = 0;
  for (const item of items) {
    try {
      await remove(item);
      done++;
    } catch {
      kept++;
    }
    progress(done, items.length);
  }
  return {done, kept};
}

// An area cleared by one route of myai/data_clear.py (or usage_costs.py): it counts itself.
function onServer(area) {
  return {
    async collect() {
      return {count: (await json(`/api/myai/assistant/data/clear/${area}`)).count};
    },
    async run() {
      const result = await confirmed(`/api/myai/assistant/data/clear/${area}`);
      return {done: result.removed, kept: result.kept || 0, busy: result.busy || 0};
    },
  };
}

const CLEAR = {
  // Only the counts on this device; OpenRouter's own figures stay at OpenRouter.
  usage: onServer('usage'),
  // Saved signatures lie on this device only: nothing to carry to other devices.
  signatures: onServer('signatures'),
  // Each work goes as „entfernt“, so paired devices take it out, too.
  literature: onServer('literature'),
  memories: onServer('memories'),
  // Like „Löschen“ of one document: into the Papierkorb, and the sync carries it.
  documents: onServer('documents'),
  // Chats and projects stop naming their files; the files go unless something still needs them.
  attachments: onServer('attachments'),
  chats: {
    async collect() {
      const list = value => (Array.isArray(value) ? value : value.sessions || []);
      const active = list(await json('/api/sessions'));
      // Archived chats come in pages: collect all before deleting.
      const archived = [];
      for (let offset = 0; offset < 100000; offset += 100) {
        const page = await json(`/api/sessions/archived?limit=100&offset=${offset}`);
        archived.push(...list(page));
        if (list(page).length < 100) break;
      }
      const all = [...active, ...archived].filter(item => item?.id);
      const items = all.filter(item => !item.is_important);
      return {count: items.length, items, starred: all.length - items.length};
    },
    async run(found, progress) {
      const result = await each(found.items,
        item => json(`/api/session/${encodeURIComponent(item.id)}`, {method: 'DELETE'}), progress);
      return {done: result.done, kept: result.kept + found.starred};
    },
  },
  projects: {
    async collect() {
      const items = (await json('/api/projects')).filter(item => item?.name);
      return {count: items.length, items};
    },
    // The same way as „Projekt löschen“ in the project dialog.
    run: (found, progress) => each(found.items,
      item => json(`/api/projects/by-name/${encodeURIComponent(item.name)}`, {method: 'DELETE'}), progress),
  },
  skills: {
    async collect() {
      const items = ((await json('/api/skills')).skills || []).filter(item => item?.name);
      return {count: items.length, items};
    },
    run: (found, progress) => each(found.items,
      item => json(`/api/skills/${encodeURIComponent(item.name)}`, {method: 'DELETE'}), progress),
  },
  notes: {
    async collect() {
      const [open, archived] = await Promise.all([json('/api/notes?archived=false'), json('/api/notes?archived=true')]);
      const list = value => (Array.isArray(value) ? value : value.notes || value.items || []);
      const items = [...list(open), ...list(archived)].filter(item => item?.id);
      return {count: items.length, items};
    },
    run: (found, progress) => each(found.items,
      item => json(`/api/notes/${encodeURIComponent(item.id)}`, {method: 'DELETE'}), progress),
  },
  gallery: {
    async collect() {
      const items = [];
      for (let offset = 0; offset < 10000; offset += 100) {
        const page = (await json(`/api/gallery/library?limit=100&offset=${offset}`)).items || [];
        items.push(...page);
        if (page.length < 100) break;
      }
      const usable = items.filter(item => item?.id);
      return {count: usable.length, items: usable};
    },
    run: (found, progress) => each(found.items,
      item => json(`/api/gallery/${encodeURIComponent(item.id)}`, {method: 'DELETE'}), progress),
  },
};

// The Papierkorb lies in Dokumente (chats and documents, 30 days).
async function openTrash() {
  document.querySelector('#settings-modal:not(.hidden) .close-btn')?.click();
  document.querySelector('[data-myai-workspace="documents"]')?.click();
  const button = '#doclib-modal [data-doclib-panel="documents"] [data-doclib-open="trash"]';
  for (let wait = 0; wait < 50 && !document.querySelector(button); wait++) {
    await new Promise(resolve => setTimeout(resolve, 100));
  }
  document.querySelector(button)?.click();
}

function question(area, found) {
  const kept = area === 'chats' && found.starred
    ? ` ${found.starred === 1 ? 'Ein Chat mit Stern bleibt' : `${found.starred} Chats mit Stern bleiben`}.` : '';
  const where = area === 'chats'
    ? ' Den Stern setzt du links in der Chatliste: Pfeil neben dem Chat → „Mit Stern markieren“.' : '';
  return `${counted(area, found.count)} löschen? ${HINTS[area] || FINAL}${kept}${where}`;
}

function outcome(area, result) {
  const verb = TRASH_AREAS.has(area) ? 'in den Papierkorb gelegt' : 'gelöscht';
  let text = `${counted(area, result.done)} ${verb}`;
  if (result.kept) {
    text += area === 'attachments'
      ? `. ${result.kept === 1 ? 'Eine Datei bleibt' : `${result.kept} Dateien bleiben`}, weil MyAI sie noch braucht`
      : `, ${result.kept} behalten`;
  }
  if (result.busy) {
    text += `. ${result.busy === 1 ? 'Ein Chat antwortet' : `${result.busy} Chats antworten`} gerade; dort bleiben die Anhänge`;
  }
  return `${text}.`;
}

export function initMyaiDataClear(container) {
  if (!container) return;
  const card = document.createElement('div');
  card.className = 'admin-card myai-data-clear';
  card.innerHTML = `<h2>Bereich leeren</h2>
    <p class="small">Löscht einen ganzen Bereich auf diesem Gerät und – über den Abgleich – auf verbundenen Geräten.
      <span id="myai-data-clear-hint"></span>
      <button type="button" class="myai-link-button" id="myai-data-clear-trash" hidden>Papierkorb öffnen</button></p>
    <div class="myai-data-clear-row"><select id="myai-data-clear-area" aria-label="Bereich"></select>
      <button type="button" id="myai-data-clear-run" class="danger">Leeren …</button></div>
    <p id="myai-data-clear-status" class="small" role="status"></p>`;
  container.after(card);
  const select = card.querySelector('#myai-data-clear-area');
  select.replaceChildren(...Object.entries(AREAS).map(([value, label]) => new Option(label, value)));
  const hint = card.querySelector('#myai-data-clear-hint');
  const trash = card.querySelector('#myai-data-clear-trash');
  trash.addEventListener('click', () => void openTrash());
  const showHint = () => {
    hint.textContent = HINTS[select.value] || FINAL;
    trash.hidden = !TRASH_AREAS.has(select.value);
  };
  const status = card.querySelector('#myai-data-clear-status');
  // Another area: the outcome of the one before no longer applies.
  select.addEventListener('change', () => { showHint(); status.textContent = ''; });
  showHint();
  const run = card.querySelector('#myai-data-clear-run');
  run.addEventListener('click', async () => {
    const area = select.value;
    run.disabled = select.disabled = true;
    status.textContent = 'Wird gezählt …';
    let found;
    try {
      found = await CLEAR[area].collect();
    } catch (error) {
      status.textContent = error.message;
      run.disabled = select.disabled = false;
      return;
    }
    status.textContent = '';
    run.disabled = select.disabled = false;
    if (!found.count) {
      status.textContent = 'Hier gibt es nichts zu leeren.';
      return;
    }
    const answer = await uiModule.styledPrompt(`${question(area, found)} Zur Bestätigung „leeren“ eingeben.`, {
      title: 'Bereich leeren', placeholder: 'leeren', confirmText: 'Leeren', cancelText: 'Abbrechen', maxLength: 20});
    if (answer?.trim().toLowerCase() !== 'leeren') {
      status.textContent = 'Nichts gelöscht.';
      return;
    }
    run.disabled = select.disabled = true;
    status.textContent = 'Wird geleert …';
    try {
      const verb = TRASH_AREAS.has(area) ? 'in den Papierkorb gelegt' : 'gelöscht';
      const result = await CLEAR[area].run(found, (done, total) => { status.textContent = `${done} von ${total} ${verb} …`; });
      status.textContent = outcome(area, result);
      window.dispatchEvent(new CustomEvent('myai:data-cleared', {detail: {area}}));
      if (area === 'chats' || area === 'projects' || area === 'attachments') void window.sessionModule?.loadSessions?.();
    } catch (error) {
      status.textContent = error.message;
    } finally {
      run.disabled = select.disabled = false;
    }
  });
}

// ---------------------------------------------------------------- Alle meine Daten auf diesem Gerät löschen

const WIPE = '/api/myai/assistant/data/device-wipe';
const WIPE_WORD = 'LÖSCHEN';

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// After the confirmation MyAI ends; the launcher deletes and starts it again as the first time.
function showRestart() {
  const screen = element('div', '', 'myai-device-wiped');
  screen.id = 'myai-device-wiped';
  screen.setAttribute('role', 'alert');
  const box = element('div', '', 'myai-device-wiped-box');
  const heading = element('h2', 'Deine Daten auf diesem Gerät werden gelöscht');
  const next = element('p', 'MyAI startet danach wie beim ersten Mal. Erscheint ein Fenster zum Einrichten, folge ihm. '
    + 'Öffnet sich MyAI nicht von selbst, starte es wieder.');
  const status = element('p', 'MyAI wird beendet …');
  status.id = 'myai-device-wiped-status';
  const start = element('a', 'MyAI einrichten', 'myai-backup-primary');
  start.id = 'myai-device-wiped-start';
  start.href = '/';
  start.hidden = true;
  box.append(heading, next, status, start);
  screen.append(box);
  document.body.append(screen);
  // First the old MyAI ends, then a new one answers.
  let stopped = false;
  const look = async () => {
    try {
      const response = await fetch('/api/health', {cache: 'no-store'});
      if (stopped && response.ok) {
        heading.textContent = 'Deine Daten auf diesem Gerät sind gelöscht';
        next.hidden = true;
        status.textContent = 'MyAI ist wieder bereit.';
        start.hidden = false;
        return;
      }
    } catch {
      if (!stopped) status.textContent = 'Die Daten werden gelöscht …';
      stopped = true;
    }
    setTimeout(look, 1000);
  };
  setTimeout(look, 1000);
}

function wipeDialog(state) {
  const dialog = element('dialog', '', 'myai-backup-dialog myai-backup myai-device-wipe-dialog');
  dialog.id = 'myai-device-wipe-dialog';
  dialog.setAttribute('aria-labelledby', 'myai-device-wipe-title');
  const title = element('h2', 'Alle meine Daten auf diesem Gerät löschen');
  title.id = 'myai-device-wipe-title';
  const gone = element('ul', '', 'myai-device-wipe-list');
  for (const item of ['Chats, Dokumente und Anhänge', 'Erinnerungen, Aufgaben, Termine und Projekte',
    'die Fotosuche (welche Fotos MyAI kennt) und die Galerie', 'Einstellungen, Konto und Schlüssel auf diesem Gerät, '
    + 'zum Beispiel für Mail und KI-Anbieter']) gone.append(element('li', item));
  const stays = element('p', 'Deine Originalfotos im Fotoordner bleiben. Deine anderen Geräte behalten alles; '
    + 'dieses Gerät ist danach nicht mehr mit ihnen verbunden. Auf den anderen Geräten steht es noch in der Liste; '
    + 'dort entfernst du es unter Einstellungen → Daten und Sicherung → „Geräte“ → „Kopplung aufheben“.');
  const backup = element('div', '', 'myai-device-wipe-backup');
  const backupButton = element('button', 'Vorher eine Sicherung speichern');
  backupButton.type = 'button';
  backupButton.id = 'myai-device-wipe-backup';
  backup.append(element('span', 'Willst du etwas behalten?'), backupButton);
  const honest = element('p', 'MyAI überschreibt zuerst die Schlüssel und die Datenbank und löscht dann alles, ohne '
    + 'Papierkorb. Was das Betriebssystem selbst aufbewahrt, zum Beispiel eine Systemsicherung, kann MyAI nicht löschen.',
  'small');
  dialog.append(title, element('p', 'MyAI wird auf diesem Gerät wie neu. Weg ist:'), gone, stays, backup, honest);
  if (state.previous?.length) {
    dialog.append(element('p', `Frühere Daten aus einem Kontowechsel im Ordner „${state.previous.join('“, „')}“ `
      + 'bleiben liegen; die löscht MyAI nicht.', 'small'));
  }
  const message = element('p', '', 'myai-backup-status');
  message.id = 'myai-device-wipe-message';
  message.setAttribute('role', 'status');
  const actions = element('div', '', 'myai-backup-actions');
  const cancel = element('button', 'Abbrechen');
  cancel.type = 'button';
  cancel.id = 'myai-device-wipe-cancel';
  if (state.others?.length) {
    dialog.append(element('p', `Auf diesem Gerät gibt es noch weitere Personen (${state.others.join(', ')}). `
      + 'Ihre Daten würden mit gelöscht. Entferne sie zuerst unter Einstellungen → Benutzer.', 'myai-device-wipe-others'));
    actions.append(cancel);
    dialog.append(message, actions);
  } else {
    const form = element('form', '', 'myai-device-wipe-form');
    form.id = 'myai-device-wipe-form';
    const wordLabel = element('label', `Zur Bestätigung ${WIPE_WORD} eintippen`);
    const word = element('input');
    word.id = 'myai-device-wipe-word';
    word.autocomplete = 'off';
    word.maxLength = 20;
    wordLabel.append(word);
    const passwordLabel = element('label', 'Dein MyAI-Passwort');
    const password = element('input');
    password.id = 'myai-device-wipe-password';
    password.type = 'password';
    password.autocomplete = 'current-password';
    password.maxLength = 1024;
    passwordLabel.append(password);
    const submit = element('button', 'Alles löschen', 'danger');
    submit.type = 'submit';
    submit.id = 'myai-device-wipe-submit';
    submit.disabled = true;
    actions.append(cancel, submit);
    form.append(wordLabel, passwordLabel, message, actions);
    dialog.append(form);
    const ready = () => {
      submit.disabled = word.value.trim().toUpperCase() !== WIPE_WORD || !password.value;
    };
    word.addEventListener('input', ready);
    password.addEventListener('input', ready);
    form.addEventListener('submit', async event => {
      event.preventDefault();
      if (submit.disabled) return;
      submit.disabled = cancel.disabled = true;
      message.textContent = 'Einen Moment …';
      try {
        await json(WIPE, {method: 'POST', headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({confirm: word.value.trim(), password: password.value})});
        password.value = '';
        dialog.close();
        showRestart();
      } catch (error) {
        message.textContent = error.message;
        message.scrollIntoView({block: 'nearest'});
        password.value = '';
        cancel.disabled = false;
        ready();
      }
    });
  }
  cancel.addEventListener('click', () => dialog.close());
  backupButton.addEventListener('click', () => {
    dialog.close();
    document.querySelector('#myai-backup-open')?.click();
  });
  dialog.addEventListener('close', () => dialog.remove());
  return dialog;
}

export async function initMyaiDeviceWipe(panel) {
  if (!panel) return;
  const card = element('div', '', 'admin-card myai-device-wipe');
  card.hidden = true;
  const button = element('button', 'Alle meine Daten löschen …', 'danger');
  button.type = 'button';
  button.id = 'myai-device-wipe-open';
  card.append(
    element('h2', 'Alle meine Daten auf diesem Gerät löschen'),
    element('p', 'MyAI wird auf diesem Gerät wie neu. Deine anderen Geräte behalten ihre Daten.', 'small'),
    button,
  );
  panel.append(card);
  const load = async () => {
    try {
      return await json(WIPE);
    } catch {
      return {offered: false};
    }
  };
  // Only where it works as safely as here (not in the phone app yet) and only for the device's administrator.
  const show = async () => { card.hidden = !(await load()).offered; };
  button.addEventListener('click', async () => {
    const state = await load();
    if (!state.offered) { card.hidden = true; return; }
    const dialog = wipeDialog(state);
    document.body.append(dialog);
    dialog.showModal();
  });
  document.querySelector('#settings-modal [data-settings-tab="data"]')?.addEventListener('click', () => void show());
  await show();
}
