// „Wartet auf dich“ und „Läuft gerade“ auf der Startseite (myai/waiting_for_you.py): was ohne die Person nicht
// weitergeht und was gerade arbeitet (Aufträge, Automationen, Recherchen). Gibt es nichts davon, ist nichts zu sehen.
// Ein Tipp öffnet die Liste, ein zweiter führt dorthin, wo die Sache steht; was läuft, lässt sich hier anhalten,
// weiterlaufen lassen und etwas dazu sagen. Alle Texte werden nur als Text eingesetzt.

import { ago } from './myaiProjectSheet.js?v=20261223v51';

const API = '/api/myai/assistant/waiting';
const WORK = '/api/myai/assistant/work/';
const SCHEDULES = '/api/myai/assistant/schedules/';
const KINDS = {work: 'Auftrag', permission: 'Erlaubnis', automation: 'Automation', learning: 'Merken?', research: 'Recherche'};
const REFRESH_MS = 3000;

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

export function showPill(pill, total, running = 0, paused = 0) {
  pill.hidden = !(total > 0) && !(running > 0);
  const going = running > paused ? `Läuft gerade · ${running - paused}` : `Angehalten · ${paused}`;
  pill.textContent = total > 0 ? `Wartet auf dich · ${total}` : running > 0 ? going : '';
}

/** Wohin ein Eintrag führt: {chat, find} oder {area, find}; find ist die Stelle, die dann ins Bild kommt. */
export function placeOf(target) {
  const at = (name, value) => `[${name}="${CSS.escape(String(value))}"]`;
  if (target?.type === 'chat' && target.entry_id) return {chat: target.session_id, find: `#chat-history ${at('data-entry-id', target.entry_id)}`};
  if (target?.type === 'chat') return {chat: target.session_id, find: target.work_id ? `#chat-history ${at('data-work-id', target.work_id)}` : ''};
  if (target?.type === 'automation' && target.session_id) return {chat: target.session_id, find: ''};
  if (target?.type === 'automation') return {area: 'automations', find: `#myai-schedule-list ${at('data-schedule-id', target.schedule_id)}`};
  if (target?.type === 'limit') return {area: 'automations', find: '#myai-auto-limits [data-limit="budget"]'};
  if (target?.type === 'about_me') return {area: 'memory', find: `#myai-about-asked ${at('data-asked-key', target.key)}`};
  return null;
}

function entry(item, open) {
  const button = el('button', 'myai-waiting-item');
  button.type = 'button';
  button.append(el('small', '', [KINDS[item.kind], item.at ? ago(item.at) : ''].filter(Boolean).join(' · ')), el('strong', '', item.title));
  if (item.reason) button.append(el('span', '', item.reason));
  button.addEventListener('click', () => open(item.target));
  return button;
}

export function waitingList(items, open) {
  const list = el('ul', 'myai-waiting-list');
  for (const item of items) {
    const row = el('li');
    row.append(entry(item, open));
    list.append(row);
  }
  return list;
}

/** Was arbeitet, und was angehalten ist, je unter seiner Überschrift. */
export function runningGroups(items = []) {
  return {going: items.filter(item => !item.aside), aside: items.filter(item => item.aside)};
}

/** Was an einem laufenden Eintrag getan werden kann: [Beschriftung, Weg, Inhalt, Rückmeldung]. */
export function actionsFor(item) {
  if (item.kind === 'automation') return [['Anhalten', `${SCHEDULES}${encodeURIComponent(item.schedule_id)}/stop`, {}, 'Angehalten.']];
  if (item.kind === 'research') return [['Anhalten', `${API}/research/${encodeURIComponent(item.session_id)}/stop`, {}, 'Angehalten.']];
  const path = WORK + encodeURIComponent(item.work_id);
  if (item.aside) return item.steer ? [['Weiter', `${path}/continue`, {}, 'Läuft weiter.']] : [];
  return [['Anhalten', `${path}/pause`, {}, 'Angehalten.']];
}

/** drafts: was in den Feldern steht, bleibt beim Neuzeichnen erhalten. */
export function runningList(items, open, act, drafts = new Map()) {
  const list = el('ul', 'myai-waiting-list');
  for (const item of items) {
    const row = el('li', 'myai-running-row');
    row.dataset.runningId = item.id;
    row.append(entry(item, open));
    const bar = el('div', 'myai-running-actions');
    for (const [label, path, body, told] of actionsFor(item)) {
      const button = el('button', 'myai-running-button', label);
      button.type = 'button';
      button.addEventListener('click', () => act(path, body, told));
      bar.append(button);
    }
    if (item.capped) {
      const limit = el('button', 'myai-running-button', 'Grenze ändern');
      limit.type = 'button';
      limit.addEventListener('click', () => open({type: 'limit'}));
      bar.append(limit);
    }
    if (item.kind === 'work' && item.steer) {
      const form = el('form', 'myai-running-steer');
      const field = el('input');
      field.type = 'text';
      field.maxLength = 2000;
      field.placeholder = 'Etwas dazu sagen …';
      field.setAttribute('aria-label', `Etwas dazu sagen: ${item.title}`);
      field.value = drafts.get(item.id) || '';
      field.addEventListener('input', () => drafts.set(item.id, field.value));
      const send = el('button', 'myai-running-button', 'Schicken');
      send.type = 'submit';
      form.addEventListener('submit', event => {
        event.preventDefault();
        const text = field.value.trim();
        if (!text) return;
        drafts.delete(item.id);
        act(`${WORK}${encodeURIComponent(item.work_id)}/continue`, {input: text}, 'Ist angekommen.');
      });
      form.append(field, send);
      bar.append(form);
    }
    row.append(bar);
    list.append(row);
  }
  return list;
}

// Der Chat oder Bereich lädt erst: warten, bis die Stelle da ist, dann ins Bild holen.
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

async function go(target) {
  const place = placeOf(target);
  if (!place) return;
  if (place.chat) await window.sessionModule?.selectSession(place.chat, {fromReference: true});
  else if (place.area === 'memory') window.__myaiOpenBrain?.('memory');
  else {
    await window.__myaiOpenWorkspace?.('automations');
    window.myaiAutomationsArea?.showTab('self');
  }
  await reveal(place.find);
}

function start(pill) {
  let data = null;
  let loading = null;
  let poll = null;

  async function read() {
    try {
      const response = await fetch(API, {cache: 'no-store', credentials: 'same-origin'});
      if (!response.ok) return;
      data = await response.json();
    } catch (_) {
      return;  // der letzte bekannte Stand bleibt
    }
    showPill(pill, data.total, data.running?.length || 0, data.running?.filter(item => item.aside).length || 0);
    pace();
  }
  // Mehrere Anlässe zugleich fragen nur einmal.
  const load = () => { loading ||= read().finally(() => { loading = null; }); return loading; };
  const onStart = () => !document.hidden && document.getElementById('welcome-screen')?.checkVisibility();
  const refresh = () => {
    if (onStart()) void load();
  };
  // Nur lesen, und nur solange etwas läuft und zu sehen ist.
  function pace() {
    clearTimeout(poll);
    poll = data?.running?.length ? setTimeout(refresh, 4 * REFRESH_MS) : null;
  }

  async function show() {
    await load();
    if (!data?.total && !data?.running?.length) return;
    const sheet = el('dialog', 'myai-waiting');
    sheet.setAttribute('aria-labelledby', 'myai-waiting-title');
    const body = el('div', 'myai-waiting-body');
    const told = el('p', 'myai-waiting-told');
    told.setAttribute('role', 'status');
    const drafts = new Map();
    const open = target => { sheet.close(); void go(target); };
    let drawn = '';
    let quiet = null;

    function draw() {
      const next = JSON.stringify([data.items, data.running, data.total]);
      if (next === drawn) return;
      drawn = next;
      const focused = body.contains(document.activeElement) ? document.activeElement.getAttribute('aria-label') : null;
      const parts = [];
      const head = (text, id) => {
        const line = el('div', 'myai-waiting-head');
        const title = el('h2', '', text);
        if (id) title.id = id;
        line.append(title);
        return line;
      };
      const {going, aside} = runningGroups(data.running);
      const titled = () => (parts.length ? '' : 'myai-waiting-title');
      if (going.length) parts.push(head('Läuft gerade', titled()), runningList(going, open, act, drafts));
      if (data.items.length) parts.push(head('Wartet auf dich', titled()), waitingList(data.items, open));
      if (aside.length) parts.push(head('Angehalten', titled()), runningList(aside, open, act, drafts));
      if (data.truncated) parts.push(el('p', 'myai-waiting-rest', `Hier stehen ${data.items.length} von ${data.total}.`));
      if (!parts.length) parts.push(head('Nichts mehr offen', 'myai-waiting-title'));
      body.replaceChildren(...parts);
      if (focused) body.querySelector(`[aria-label="${CSS.escape(focused)}"]`)?.focus();
    }
    async function act(path, payload, done) {
      clearTimeout(quiet);
      let text = done;
      try {
        const response = await fetch(path, {method: 'POST', credentials: 'same-origin',
          headers: {'Content-Type': 'application/json'}, body: JSON.stringify(payload)});
        const answer = await response.json().catch(() => ({}));
        if (!response.ok) text = typeof answer.detail === 'string' ? answer.detail : 'Das ging nicht.';
        else if (answer.turn_status === 'held') text = '„Alle anhalten“ ist an. Es läuft nach „Alle fortsetzen“.';
      } catch (_) {
        text = 'Das ging nicht.';
      }
      told.textContent = text;
      quiet = setTimeout(() => { told.textContent = ''; }, 5000);
      drawn = '';
      await load();
      draw();
    }

    const close = el('button', 'myai-waiting-close', '×');
    close.type = 'button';
    close.setAttribute('aria-label', 'Schließen');
    close.addEventListener('click', () => sheet.close());
    sheet.append(close, body, told);
    draw();
    const live = setInterval(() => { if (!document.hidden) void load().then(draw); }, REFRESH_MS);
    // Ein Tipp daneben schließt.
    sheet.addEventListener('click', event => { if (event.target === sheet) sheet.close(); });
    sheet.addEventListener('close', () => { clearInterval(live); clearTimeout(quiet); sheet.remove(); });
    document.body.append(sheet);
    sheet.showModal();
  }

  pill.addEventListener('click', () => void show());
  for (const name of ['myai:welcome-shown', 'myai:about-changed', 'myai:workspace-changed', 'focus']) window.addEventListener(name, refresh);
  document.addEventListener('visibilitychange', refresh);
  void load();
}

const pill = globalThis.document?.getElementById?.('myai-waiting');
if (pill) start(pill);
