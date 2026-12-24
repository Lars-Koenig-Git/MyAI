// Schrägstrich-Befehle im Chat (CA2a): wenige, die vorhandene Funktionen aufrufen. Die meisten laufen hier im
// Gerät; /entwurf und /überarbeiten lassen MyAI schreiben, /termin lässt das Modell den Satz lesen
// (model: true) und sie prüfen darum vorher auf Schlüssel. Ein unbekannter „/befehl“ geht nicht still als Text hinaus (erst nach „Trotzdem senden“). Ein
// Text, der mit „/“ beginnt und wie ein Zugangsschlüssel aussieht, geht nie hinaus und wird nicht als Entwurf
// gespeichert (slashKey, myaiAssistant.js). Wege, Brüche und Sätze, die nicht wie ein Befehl aussehen
// („/home/…“, „/2 Tassen“, „/ hallo“), gehen wie bisher an MyAI.

export const COMMANDS = [
  {name: 'neu', aliases: ['new'], what: 'Neuen Chat beginnen'},
  {name: 'suche', what: 'In Chats, Dokumenten, To-dos, Terminen, Mail, Kontakten und Erinnerungen suchen', text: 'optional', example: 'Rechnung'},
  {name: 'fotos', aliases: ['foto'], what: 'Eigene Fotos am PC suchen; die Bilder bleiben dort', text: 'required', example: 'Urlaub am See'},
  {name: 'notiz', what: 'Notiz festhalten (steht unter Dokumente)', text: 'required', example: 'Fotobuch für Oma'},
  {name: 'aufgabe', what: 'Aufgabe anlegen', text: 'required', example: 'Milch kaufen'},
  {name: 'termin', what: 'Termin eintragen', text: 'required', example: 'Zahnarzt morgen 14 Uhr', model: true},
  {name: 'dokument', what: 'Neues leeres Dokument beginnen'},
  {name: 'entwurf', what: 'MyAI schreibt ein neues Dokument', text: 'required', example: 'Einladung zum Sommerfest', model: true},
  {name: 'überarbeiten', aliases: ['ueberarbeiten'], what: 'MyAI überarbeitet die markierte Stelle im offenen Dokument', text: 'optional',
    example: 'kürzer und freundlicher', model: true},
  {name: 'hilfe', aliases: ['help'], what: 'Alle Befehle zeigen'},
];

// A word right after the slash, then the end or a space: „/neu“, „/aufgabe Milch kaufen“, „/setup …“.
const COMMAND_LIKE = /^\/(\p{L}[\p{L}-]*)(?:\s+([\s\S]*))?$/u;
const TYPING = /^\/\p{L}*$/u;

/** What a typed text asks for: null (ordinary text), {command, text} or {unknown: '/name'}. */
export function readCommand(value) {
  // A decomposed „ü“ (u + two dots, as some devices and pasted file names write it) is the same letter.
  const match = COMMAND_LIKE.exec(String(value ?? '').normalize('NFC').trim());
  if (!match) return null;
  const name = match[1].toLowerCase();
  const command = COMMANDS.find(item => item.name === name || item.aliases?.includes(name));
  return command ? {command, text: (match[2] || '').trim()} : {unknown: '/' + match[1]};
}

// PE3: „@“ am Anfang zeigt die eigenen Persönlichkeiten; „@Ko“ nur die passenden. Nach dem vollen Namen und einem
// Leerzeichen ist die Liste weg.
const MENTION_TYPING = /^@([^\n@]*)$/u;

/** The own personalities that fit „@…“ at the start of the input; null when no „@“ is being typed. */
export function matchingMentions(value, names) {
  const match = MENTION_TYPING.exec(String(value ?? '').normalize('NFC'));
  if (!match) return null;
  const start = match[1].toLowerCase();
  return (names || []).filter(name => typeof name === 'string' && name.trim())
    .filter(name => name.trim().toLowerCase().startsWith(start));
}

/** The commands that fit what is being typed („/“, „/au“), German names first; none for anything else. */
export function matchingCommands(value) {
  const typed = String(value ?? '').normalize('NFC');
  if (!TYPING.test(typed)) return [];
  const start = typed.slice(1).toLowerCase();
  return COMMANDS.filter(item => [item.name, ...(item.aliases || [])].some(name => name.startsWith(start)));
}

// Access keys come in a few common shapes, whoever issues them: a short prefix and a long random part
// („ab-…“, „abc_…“, „Ab1-…“), one long random run of letters and digits (also hex or Base64 with „/“),
// a signed token („eyJ…“), or „key=…“/„token=…“/„passwort …“ with a value. Quotes, brackets and
// punctuation at the edges, and upper or lower case, change nothing.
// Invisible format and control characters (not line breaks or tabs) go before the check, also inside a word.
const INVISIBLE = /[\p{Cf}\u0000-\u0008\u000b\u000c\u000e-\u001f\u007f-\u009f]/gu;
// „Schlüssel“ is also the key to a door: it counts only with „:“ or „=“ („Schlüssel Wohnung12“ is no access key).
const NAMED = new RegExp('(?:^|[^\\p{L}\\p{N}])(?:(?:api[-_ ]?)?(?:key|token|secret|passwor[dt]|password|kennwort|pin)\\s*[=:\\s]'
  + '|(?:(?:zugangs)?schl(?:ü|ue)ssel|zugangscode)\\s*[=:])\\s*["\'„“‚‘»«]?([^\\s"\'„“‚‘»«]{6,})', 'iu');

function mixed(text) {
  return /\p{L}/u.test(text) && /\p{N}/u.test(text);
}

// How often a run switches between capital letters, small letters and digits: high for random text.
function switches(text) {
  let count = 0;
  let last = '';
  for (const char of text) {
    const kind = /\p{Lu}/u.test(char) ? 'A' : /\p{Ll}/u.test(char) ? 'a' : /\p{N}/u.test(char) ? '0' : '';
    if (!kind) continue;
    if (last && kind !== last) count++;
    last = kind;
  }
  return count;
}

function keyLike(part) {
  // Prefix and random part: „sk-abc123def456“, „sk_live_abc123“, „AAH-abc…12345“ (a part of at least 6 with letters and digits).
  // The prefix has a letter: a file or order number („12-AB3456“, „304-1234567-AB12345“) starts with digits.
  if (/^(?=[0-9]*[A-Za-z])[A-Za-z0-9]{1,12}(?:[-_][A-Za-z0-9]+)+$/.test(part)) {
    if (part.split(/[-_]/).slice(1).some(piece => piece.length >= 6 && mixed(piece))) return true;
  }
  // A signed token, or a key in parts with dots („SG.abc….xyz…“): random parts after a short name.
  if (/^eyJ[\w-]{4,}\.[\w-]{4,}/.test(part)) return true;
  const dotted = part.split('.');
  if (dotted.length >= 2 && /^[A-Za-z0-9]{1,6}$/.test(dotted[0]) && dotted.slice(1).every(piece => /^[\w-]{8,}$/.test(piece))
      && dotted.slice(1).some(piece => mixed(piece) && switches(piece) >= 3)) return true;
  if (!/^[A-Za-z0-9+/=_-]{16,}$/.test(part)) return false;
  // Capitals and digits only, as many issuers write their key names („AKIA…“).
  if (part.length >= 16 && /^[A-Z0-9]+$/.test(part) && /\d/.test(part) && (part.match(/[A-Z]/g) || []).length >= 8) return true;
  // One long random run: hex, Base64 and the like switch often between capitals, small letters and digits.
  return part.length >= 20 && switches(part) >= 6;
}

// A path („/home/anna/Scan01“, „~/Bilder“, „C:\\Users\\…“) is checked folder by folder. Only what itself begins
// like a path: in „/setup=wJalr…/K7…“ the part after „=“ is one run and may be a key.
const PATH = /^(?:\/|~\/)/;
const DRIVE = /^[A-Za-z]:[\\/]/;

/** Whether a text holds something that looks like an access key. */
export function looksLikeSecret(value) {
  // A key split over a line break after its prefix („sk-\nabc…“) is still one key.
  const text = String(value ?? '').replace(INVISIBLE, '').replace(/([A-Za-z0-9][-_])\s+(?=[A-Za-z0-9])/g, '$1');
  const named = NAMED.exec(text);
  if (named && mixed(named[1])) return true;
  return text.split(/\s+/).some(word => word.split(/[=:,;()[\]{}<>"'„“‚‘»«]+/)
    .flatMap(part => (PATH.test(part) || DRIVE.test(word) ? part.split(/[\\/]+/) : [part]))
    .map(part => part.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ''))
    .some(part => part && keyLike(part)));
}

/** A text that begins with „/“ (even after spaces or invisible characters) and holds something like a key. */
export function slashKey(value) {
  const text = String(value ?? '').replace(/^[\s\p{Cf}\p{Cc}]+/u, '');
  return text.startsWith('/') && looksLikeSecret(text);
}

const TASK_TITLE_CHARS = 200;
export const KEY_REFUSED = 'Das sieht aus wie ein Zugangsschlüssel. Es wurde nicht gesendet. '
  + 'Schlüssel gibst du unter „KI verbinden“ ein, nie im Chat. '
  + 'Ist es kein Schlüssel, schreib den Satz ohne „/“ am Anfang.';

const sleep = ms => new Promise(resolve => setTimeout(resolve, ms));

async function notify(message, options) {
  const ui = (await import('./ui.js?v=20261223v51')).default;
  if (options === 'error') ui.showError(message);
  else ui.showToast(message, options);
}

function openWorkspace(name) {
  document.querySelector(`#myai-primary-nav [data-myai-workspace="${name}"]`)?.click();
}

/**
 * The command list above the input (while typing „/“, for /hilfe and for an unknown command) and the
 * commands themselves. ``documentsAllowed()`` says whether this account may use documents;
 * ``sendAsText(text)`` sends a text as an ordinary message („Trotzdem senden“).
 */
export function initChatCommands({input, notices, documentsAllowed = () => true, sendAsText, write = () => false,
  personas = null, newPersona = null, findPhotos = null}) {
  const panel = document.createElement('div');
  panel.id = 'myai-commands';
  panel.className = 'myai-commands';
  panel.hidden = true;
  notices?.append(panel);
  let shown = [];
  let chosen = 0;
  let mentioning = false;

  function clearInput() {
    input.value = '';
    input.dispatchEvent(new Event('input', {bubbles: true}));
  }

  function hide() {
    panel.hidden = true;
    panel.replaceChildren();
    shown = [];
    mentioning = false;
  }

  function fillMention(name) {
    hide();
    input.value = `@${name} `;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }

  // PE3: one line per own personality; a tap writes „@Name “ into the input.
  function showMentions(names) {
    panel.replaceChildren();
    shown = names;
    chosen = 0;
    mentioning = true;
    const list = document.createElement('div');
    list.className = 'myai-commands-list';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Persönlichkeiten');
    names.forEach((personaName, index) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'myai-commands-item';
      row.dataset.persona = personaName;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(index === chosen));
      const name = document.createElement('strong');
      name.textContent = '@' + personaName;
      const what = document.createElement('span');
      what.textContent = 'Diese Persönlichkeit antwortet';
      row.append(name, what);
      row.addEventListener('pointerdown', event => event.preventDefault());
      row.addEventListener('click', () => fillMention(personaName));
      list.append(row);
    });
    panel.append(list);
    panel.hidden = false;
  }

  function noPersonas() {
    const box = document.createElement('div');
    box.className = 'myai-commands-actions';
    if (newPersona) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn-secondary';
      button.textContent = 'Persönlichkeit anlegen';
      button.addEventListener('click', () => { hide(); newPersona(); });
      box.append(button);
    }
    show([], {title: 'Mit @Name fragst du eine eigene Persönlichkeit. Du hast noch keine.', extra: newPersona ? box : null});
    mentioning = true;
  }

  function fill(command) {
    hide();
    input.value = `/${command.name}${command.text ? ' ' : ''}`;
    input.dispatchEvent(new Event('input', {bubbles: true}));
    input.focus();
    input.setSelectionRange(input.value.length, input.value.length);
  }

  // One line per command: name, what it does, an example. A tap puts the command into the input.
  function show(commands, {title = '', note = '', extra = null} = {}) {
    panel.replaceChildren();
    shown = commands;
    chosen = 0;
    if (title) {
      const head = document.createElement('p');
      head.className = 'myai-commands-title';
      head.textContent = title;
      panel.append(head);
    }
    if (note) {
      const text = document.createElement('p');
      text.className = 'myai-commands-note';
      text.textContent = note;
      panel.append(text);
    }
    const list = document.createElement('div');
    list.className = 'myai-commands-list';
    list.setAttribute('role', 'listbox');
    list.setAttribute('aria-label', 'Befehle');
    commands.forEach((command, index) => {
      const row = document.createElement('button');
      row.type = 'button';
      row.className = 'myai-commands-item';
      row.dataset.command = command.name;
      row.setAttribute('role', 'option');
      row.setAttribute('aria-selected', String(index === chosen));
      const name = document.createElement('strong');
      name.textContent = '/' + command.name;
      const what = document.createElement('span');
      what.textContent = command.what;
      row.append(name, what);
      if (command.example) {
        const example = document.createElement('small');
        example.textContent = `/${command.name} ${command.example}`;
        row.append(example);
      }
      row.addEventListener('pointerdown', event => event.preventDefault());
      row.addEventListener('click', () => fill(command));
      list.append(row);
    });
    panel.append(list);
    if (extra) panel.append(extra);
    panel.hidden = false;
  }

  function mark(index) {
    chosen = (index + shown.length) % shown.length;
    panel.querySelectorAll('.myai-commands-item').forEach((row, at) => row.setAttribute('aria-selected', String(at === chosen)));
  }

  function warn(message, action) {
    const box = document.createElement('div');
    box.className = 'myai-commands-actions';
    if (action) {
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn-secondary';
      button.textContent = action.label;
      button.addEventListener('click', () => { hide(); action.run(); });
      box.append(button);
    }
    show([], {title: message, extra: action ? box : null});
  }

  input?.addEventListener('input', () => {
    const commands = matchingCommands(input.value);
    const names = personas ? personas() : [];
    const mentions = personas ? matchingMentions(input.value, names) : null;
    if (commands.length) show(commands);
    else if (mentions?.length) showMentions(mentions);
    else if (mentions && input.value === '@' && !names.length) noPersonas();
    else if (!panel.hidden) hide();
  });
  input?.addEventListener('keydown', event => {
    if (panel.hidden) return;
    if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); hide(); return; }
    if (!shown.length || !(mentioning ? MENTION_TYPING : TYPING).test(input.value)) return;
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') { event.preventDefault(); mark(chosen + (event.key === 'ArrowDown' ? 1 : -1)); }
    else if (event.key === 'Tab') { event.preventDefault(); if (mentioning) fillMention(shown[chosen]); else fill(shown[chosen]); }
  });

  const run = {
    neu() { document.querySelector('#sidebar-new-chat-btn')?.click(); },
    async suche(text) { (await import('./search-chat.js?v=20261224v56')).openSearch(text); },
    // Only on this device: the words go to no model. Without a photo search here: one sentence and the way to it.
    async fotos(text) {
      const missing = await findPhotos?.(text);
      if (missing) warn(missing.text, {label: missing.label, run: missing.open});
    },
    async aufgabe(text) {
      if (Array.from(text).length > TASK_TITLE_CHARS) {
        throw new Error(`Eine Aufgabe darf höchstens ${TASK_TITLE_CHARS} Zeichen haben. Bitte kürze den Text.`);
      }
      const response = await fetch('/api/notes', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({title: text, note_type: 'todo', board_status: 'todo'})});
      const saved = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof saved.detail === 'string' ? saved.detail : 'Die Aufgabe ließ sich nicht anlegen.');
      await notify(`Aufgabe „${saved.title || text}“ angelegt.`, {leadingIcon: 'check', duration: 8000, action: 'Öffnen', onAction: () => openWorkspace('tasks')});
    },
    // A note is a short document (as everywhere in MyAI): title from its first line, the whole text inside.
    async notiz(text) {
      if (!documentsAllowed()) throw new Error('Notizen sind für dein Konto nicht freigegeben.');
      const line = text.split('\n')[0].trim();
      const title = Array.from(line).length <= 80 ? line : Array.from(line).slice(0, 80).join('').replace(/\s+\S*$/, '') + ' …';
      const response = await fetch('/api/notes', {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({title, content: text, note_type: 'note'})});
      const saved = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof saved.detail === 'string' ? saved.detail : 'Die Notiz ließ sich nicht speichern.');
      await notify(`Notiz „${saved.title || title}“ gespeichert.`, {leadingIcon: 'check', duration: 8000, action: 'Öffnen',
        // notes.js loads on first use (as from a note link in the chat).
        onAction: () => import('./notes.js?v=20261223v51').then(mod => mod.openNote(saved.id))});
    },
    async dokument() {
      if (!documentsAllowed()) throw new Error('Dokumente sind für dein Konto nicht freigegeben.');
      for (let tries = 0; !window.documentModule?.newDocument && tries < 20; tries++) await sleep(100);
      if (!window.documentModule?.newDocument) throw new Error('Dokumente lassen sich gerade nicht öffnen. Bitte lade die Seite neu.');
      await window.documentModule.newDocument();
    },
    // The calendar's own „Schnell eintragen“: the form opens filled in, nothing is saved before „Speichern“.
    async termin(text) {
      openWorkspace('calendar');
      await (await import('./calendar.js?v=20261224v56')).quickAdd(text);
    },
    hilfe() { show(COMMANDS, {title: 'Befehle', note: 'Tippe einen Befehl ins Eingabefeld und sende ihn.'}); },
  };

  /** Handles a typed text before it would be sent; true when it was a command (nothing goes to MyAI). */
  function handle(text) {
    // „@Ko“ + Enter while the list is open takes the marked personality, as with the commands.
    if (mentioning && !panel.hidden && shown.length && MENTION_TYPING.test(text)) {
      fillMention(shown[chosen]);
      return true;
    }
    if (mentioning) hide();
    const asked = readCommand(text);
    if (!asked) { hide(); return false; }
    void act(asked, text);
    return true;
  }

  // A key after „/“: nothing goes out and there is no „Trotzdem senden“; the text stays in the input, so a
  // false alarm costs nothing (it is not stored as a draft either).
  function refuseKey() {
    warn(KEY_REFUSED, {label: 'KI verbinden', async run() {
      (await import('./myaiProviderSetup.js?v=20261223v52')).openProviderSetup();
    }});
  }

  async function act(asked, text) {
    // Still typing a command („/au“): Enter takes the marked line, as in common chat programs.
    if (asked.unknown && TYPING.test(text) && shown.length && !panel.hidden) { fill(shown[chosen]); return; }
    // The known commands work here on this device (task, search, …): no key check, nothing goes to a model.
    if (asked.unknown && looksLikeSecret(text)) { refuseKey(); return; }
    if (asked.unknown) {
      const send = document.createElement('div');
      send.className = 'myai-commands-actions';
      const button = document.createElement('button');
      button.type = 'button';
      button.className = 'btn-secondary';
      button.textContent = 'Trotzdem als Nachricht senden';
      button.addEventListener('click', () => { hide(); void sendAsText(text); });
      send.append(button);
      show(COMMANDS, {title: `Den Befehl „${asked.unknown}“ gibt es nicht.`, note: 'Diese Befehle gibt es:', extra: send});
      return;
    }
    const {command} = asked;
    // A command that lets MyAI write goes to a model: a key never goes with it.
    if (command.model && looksLikeSecret(text)) { refuseKey(); return; }
    if (command.text === 'required' && !asked.text) {
      show([command], {title: `Schreib hinter „/${command.name}“, was gemeint ist, zum Beispiel: /${command.name} ${command.example}`});
      return;
    }
    if (!command.text && asked.text) {
      show([command], {title: `„/${command.name}“ steht allein, ohne Text dahinter.`});
      return;
    }
    hide();
    if (!run[command.name]) {
      // „/entwurf“, „/überarbeiten“: the writing keeps the command in the input until the document is there
      // (myaiChatDocuments.js).
      if (!write(command.name, asked.text)) {
        await notify('Das geht gerade nicht. Warte, bis MyAI fertig ist; in Deep Research und in einem gespeicherten '
          + 'Auftrag gibt es diesen Befehl nicht.', 'error');
      }
      return;
    }
    clearInput();
    try {
      await run[command.name](asked.text);
    } catch (error) {
      input.value = text;
      input.dispatchEvent(new Event('input', {bubbles: true}));
      await notify(error.message || 'Das hat nicht geklappt. Bitte versuche es noch einmal.', 'error');
    }
  }

  return {handle, hide, refuseKey};
}
