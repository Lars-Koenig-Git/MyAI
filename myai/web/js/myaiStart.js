// Die Startseite (leerer Chat): zuerst drei kurze Schritte zum Einrichten, danach ruhig der Tag (myai/start_page.py).
// Eine Anfrage beim Öffnen; sie liest nur Gespeichertes und schon Geladenes. Alle Texte werden nur als Text eingesetzt.

import { connectMailbox, openCalendarConnectionSettings, openManagedMailSource }
  from './myaiWorkspaceOnboarding.js?v=20261224v56';
import { placeOf } from './myaiWaiting.js?v=20261223v51';

const API = '/api/myai/assistant/start';
export const SHOWN = 5;
const KINDS = {event: 'Termin', mail: 'Antworten', task: 'To-do', found: 'Gefunden'};

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(className, text, run) {
  const node = el('button', className, text);
  node.type = 'button';
  node.addEventListener('click', () => void run(node));
  return node;
}

export function timeZone() {
  return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Berlin';
}

// Ein Fund des Aufpassers: „Nicht wichtig“ stellt solche Meldungen dieses Absenders ab, mit „Rückgängig“.
function muteButton(item, row, mute) {
  return button('myai-day-mute', 'Nicht wichtig', async () => {
    const shown = [...row.children];
    if (!await mute(item.finding, true)) return;
    const note = el('p', 'myai-day-muted', 'Solche Meldungen dieses Absenders kommen nicht mehr.');
    note.setAttribute('role', 'status');
    note.append(' ', button('myai-day-undo', 'Rückgängig', async () => {
      if (await mute(item.finding, false)) row.replaceChildren(...shown);
    }));
    row.replaceChildren(note);
  });
}

const ORDER = ['event', 'mail', 'task', 'found'];

/** Die Zeilen des Tages: die ersten fünf sichtbar, der Rest hinter „Mehr“; ohne Zeilen ein Satz. */
export function dayList(day, open, expanded = false, mute = null) {
  if (!day.items.length) {
    // „Wartet auf dich“ steht dann schon darüber.
    return day.waiting ? [] : [el('p', 'myai-day-empty', 'Für heute steht nichts an. Frag mich einfach, was du brauchst.')];
  }
  const list = el('ul', 'myai-day');
  list.setAttribute('aria-label', 'Heute');
  const rows = day.items.map(item => {
    const row = el('li');
    const tap = button('myai-day-row', '', () => open(item.target));
    tap.append(el('small', '', KINDS[item.kind]), el('strong', '', item.title), el('span', '', item.detail));
    row.append(tap);
    if (item.finding && mute) {
      row.classList.add('is-finding');
      row.append(muteButton(item, row, mute));
    }
    return row;
  });
  rows.forEach((row, index) => { row.hidden = !expanded && index >= SHOWN; });
  // The first lines hold something of every kind; all of them together stand by kind, the appointments by time.
  const rank = index => ORDER.indexOf(day.items[index].kind);
  const sorted = () => rows.map((row, index) => [row, index]).sort((a, b) => rank(a[1]) - rank(b[1]) || a[1] - b[1]).map(([row]) => row);
  const rest = rows.length - SHOWN;
  list.append(...(expanded ? sorted() : rows));
  if (rest <= 0 || expanded) return [list];
  return [list, button('myai-day-more', `Mehr (${rest})`, more => {
    rows.forEach(row => { row.hidden = false; });
    list.append(...sorted());
    more.remove();
  })];
}

function stepHead(setup) {
  return el('p', 'myai-setup-count', `Schritt ${setup.number} von ${setup.of}`);
}

/** Die Karte eines Schritts. Schritt 1 nutzt die vorhandene Karte „KI verbinden“; hier steht nur der Rahmen dazu. */
export function setupCard(setup, pass, connect) {
  const skip = (text = 'Überspringen') => button('myai-setup-skip', text, () => pass({step: setup.step}));
  const card = el('div', `myai-setup is-${setup.step}`);
  if (setup.step === 'model') {
    card.append(stepHead(setup), skip());
    return card;
  }
  card.append(stepHead(setup));
  const actions = el('div', 'myai-setup-actions');
  if (setup.step === 'connect') {
    card.append(el('h2', '', 'Postfach und Kalender verbinden'),
      el('p', '', 'Dann zeigt MyAI dir, was heute ansteht und was auf Antwort wartet.'));
    const link = (done, label, ready, run) => (done ? el('span', 'myai-setup-done', `✓ ${ready}`)
      : button(actions.querySelector('.myai-setup-main') ? 'myai-setup-other' : 'myai-setup-main', label, run));
    actions.append(link(setup.mailbox, 'Postfach verbinden', 'Postfach verbunden', () => connect('mail')));
    actions.append(link(setup.calendar, 'Kalender verbinden', 'Kalender verbunden', () => connect('calendar')));
    if (setup.mailbox || setup.calendar) {
      const primary = actions.querySelector('.myai-setup-main') ? 'myai-setup-other' : 'myai-setup-main';
      actions.append(button(primary, 'Weiter', () => pass({step: 'connect'})));
    } else actions.append(skip());
  } else {
    card.append(el('h2', '', 'Soll ich für dich aufpassen?'),
      el('p', '', 'Jeden Morgen um 7 Uhr liegt dein Überblick bereit: Termine, To-dos und offene Antworten. '
        + 'Kommt eine Mahnung, eine Frist oder eine Preiserhöhung ins Postfach, sage ich dir Bescheid. Kostet nichts.'));
    actions.append(button('myai-setup-main', 'Ja, pass auf', () => pass({step: 'watch', watch: true})), skip('Nein, danke'));
  }
  card.append(actions);
  return card;
}

// Die Stelle erscheint erst, wenn der Bereich geladen ist.
async function reveal(selector) {
  for (let tries = 0; selector && tries < 40; tries += 1) {
    const node = document.querySelector(selector);
    if (node?.checkVisibility()) {
      node.scrollIntoView({block: 'center'});
      node.querySelector('textarea, button:not(:disabled)')?.focus({preventScroll: true});
      return;
    }
    await new Promise(resolve => setTimeout(resolve, 100));
  }
}

export async function openTarget(target) {
  if (target.type === 'calendar' || target.type === 'tasks') return window.__myaiOpenWorkspace?.(target.type);
  if (target.type === 'mail') return openManagedMailSource(target.account, target.message);
  if (target.type === 'task') {
    await window.__myaiOpenWorkspace?.('tasks');
    return reveal(`#myai-organizer-modal [data-note-id="${CSS.escape(String(target.id))}"]`);
  }
  const place = placeOf(target);
  if (place.chat) await window.sessionModule?.selectSession(place.chat, {fromReference: true});
  else {
    await window.__myaiOpenWorkspace?.('automations');
    window.myaiAutomationsArea?.showTab('self');
  }
  return reveal(place.find);
}

async function toast(text) {
  (await import('./ui.js?v=20261223v51')).showToast(text);
}

function start(root) {
  let loading = null;
  let loadedAt = 0;
  let shown = '';

  function render(data) {
    // Gleicher Stand: Zeilen, Aufklappen und Fokus bleiben, wie sie sind.
    const key = JSON.stringify(data);
    if (key === shown) return;
    shown = key;
    if (data.setup) document.body.dataset.myaiSetup = data.setup.step;
    else delete document.body.dataset.myaiSetup;
    root.hidden = false;
    root.replaceChildren(...(data.setup ? [setupCard(data.setup, pass, connect)] : dayList(data.day, openTarget, false, mute)));
    // „Überspringen“ steht wie bei Schritt 2 und 3 neben dem Knopf des Schritts, in der Karte „KI verbinden“.
    const skip = data.setup?.step === 'model' && root.querySelector('.myai-setup-skip');
    document.querySelector('#myai-model-setup-skip')?.replaceChildren(...(skip ? [skip] : []));
  }

  async function read() {
    try {
      const response = await fetch(`${API}?${new URLSearchParams({tz: timeZone()})}`,
        {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok) return;  // der letzte bekannte Stand bleibt
      render(await response.json());
      loadedAt = Date.now();
    } catch (_) {}
  }
  // Mehrere Anlässe zugleich fragen nur einmal.
  const load = () => { loading ||= read().finally(() => { loading = null; }); return loading; };
  const visible = () => !document.hidden && document.getElementById('welcome-screen')?.checkVisibility();
  const refresh = () => { if (visible() && Date.now() - loadedAt > 2000) void load(); };
  // Nach einer Änderung (Modell, Postfach, Kalender) zählt der neue Stand sofort.
  const changed = async () => { await loading; void load(); };

  async function pass(body) {
    root.querySelectorAll('button').forEach(node => { node.disabled = true; });
    try {
      const response = await fetch(`${API}/step`, {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({...body, timezone: timeZone()}),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      const result = await response.json();
      const said = [body.watch && 'Ich passe auf: Dein Überblick liegt jeden Morgen um 7 Uhr bereit.',
        result.files && `Deine Dateien liegen in ${result.files}.`].filter(Boolean).join(' ');
      if (said) void toast(said);
    } catch (_) {
      void toast('Das hat nicht geklappt. Bitte versuche es noch einmal.');
    }
    shown = '';
    await changed();
  }

  async function mute(finding, dismissed) {
    try {
      const response = await fetch(`/api/myai/assistant/mail-watch/findings/${encodeURIComponent(finding)}`, {
        method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({dismissed}),
      });
      if (!response.ok) throw new Error(`HTTP ${response.status}`);
      // Die Liste ist jetzt anders als gezeigt: beim nächsten Anlass neu zeichnen.
      shown = '';
      loadedAt = Date.now();
      return true;
    } catch (_) {
      void toast('Das hat nicht geklappt. Bitte versuche es noch einmal.');
      return false;
    }
  }

  function connect(what) {
    if (what === 'mail') connectMailbox();
    else void openCalendarConnectionSettings();
  }

  for (const name of ['myai:welcome-shown', 'myai:workspace-changed', 'focus']) window.addEventListener(name, refresh);
  document.addEventListener('visibilitychange', refresh);
  for (const name of ['myai:model-configuration-changed', 'myai:mail-connected', 'myai:calendar-synced']) {
    window.addEventListener(name, () => void changed());
  }
  if (visible()) void load();
}

const root = globalThis.document?.getElementById?.('myai-start');
if (root) start(root);
