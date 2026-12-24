// Literatursammlung (Literatur 3): works of an answer go into the collection of the chat's project.
// - under a finished Literaturrecherche: „Ins Projekt übernehmen“ (all works of the report) and „Einzelne auswählen“
// - at each work a literature search found: „Zur Sammlung“
// The browser only says which works of which answer; the server reads them from its stored answer.
// A chat without a project asks once „In welches Projekt?“; the chat then moves into that project.
// Titles and names come from OpenAlex: they are only ever set as text.
import { chooseProject, loadProjects } from './myaiProjectFolders.js?v=20261223v51';
import { LITERATURE_CHANGED, fitText } from './myaiProjectLiterature.js?v=20261223v51';

const WORK_ID = /^W\d{1,15}$/;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function button(label, className) {
  const node = element('button', label, className);
  node.type = 'button';
  return node;
}

const plain = (value, limit) => (typeof value === 'string' ? value.trim().slice(0, limit) : '');
const works = count => (count === 1 ? '1 Arbeit' : `${count} Arbeiten`);

/** The works of a card that can go into a collection: those the server can find again by their id. */
export function collectable(list) {
  const seen = new Set();
  return (Array.isArray(list) ? list : []).filter(work => {
    if (!work || typeof work !== 'object' || !WORK_ID.test(work.id) || seen.has(work.id) || !plain(work.title, 300)) return false;
    seen.add(work.id);
    return true;
  });
}

/** What the person reads after taking works in; ``where: false`` leaves out where to find them. */
export function takenText(result, {moved = null, where = true} = {}) {
  const name = plain(result?.project?.name, 200);
  const added = Number.isInteger(result?.added) ? result.added : 0;
  const already = Number.isInteger(result?.already) ? result.already : 0;
  const missing = Number.isInteger(result?.without_abstract) ? result.without_abstract : 0;
  const parts = [];
  if (added) {
    parts.push(`${works(added)} in „${name}“ aufgenommen${already ? `, ${already === 1 ? '1 war' : `${already} waren`} schon da` : ''}.`);
    if (missing) parts.push(missing === 1 && added === 1 ? 'Die Zusammenfassung fehlt.' : `Bei ${missing === 1 ? 'einer' : missing} fehlt die Zusammenfassung.`);
    if (where) parts.push('Du findest sie im Reiter „Projekt“ unter „Literatur“.');
  } else {
    parts.push(already === 1 ? `Diese Arbeit ist schon in der Sammlung von „${name}“.` : `Alle ${already} Arbeiten sind schon in der Sammlung von „${name}“.`);
  }
  if (moved === true) parts.push('Dieser Chat liegt jetzt in dem Projekt.');
  if (moved === false) parts.push('Der Chat ließ sich nicht in das Projekt legen. Du kannst ihn links in der Chatliste verschieben.');
  return parts.join(' ');
}

// What the server says about the chat that is shown: its project and the works already in that collection.
let cache = {session: '', promise: null};
const views = new Set();
// The sentence after taking works in, kept for the answer it belongs to: moving the chat draws the chat anew.
let flash = null;

async function request(url, options) {
  const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...options});
  const body = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
  return body;
}

function asState(body) {
  const project = body?.project && typeof body.project.id === 'string' ? {id: body.project.id, name: String(body.project.name || '')} : null;
  return {project, ids: new Set(Array.isArray(body?.ids) ? body.ids : [])};
}

function reset() {
  cache = {session: '', promise: null};
}

function known(session) {
  if (cache.session !== session || !cache.promise) {
    const promise = request(`/api/projects/literature/chat?session_id=${encodeURIComponent(session)}`).then(asState);
    cache = {session, promise};
    // A failed question is asked again the next time.
    promise.catch(() => { if (cache.promise === promise) reset(); });
  }
  return cache.promise;
}

function show(session, state) {
  for (const view of [...views]) {
    if (!view.node.isConnected) views.delete(view);
    else if (view.session === session) view.update(state);
  }
}

// Asks the server and draws every view of the chat with the answer, unless a newer answer came meanwhile.
function ask(session) {
  const promise = known(session);
  promise.then(state => { if (cache.promise === promise) show(session, state); }, () => {});
}

function watch(view) {
  views.add(view);
  ask(view.session);
}

/** The collection changed elsewhere (tab „Projekt“, „Bereich leeren“, another project): ask again. */
export function forgetLiteratureState() {
  const session = cache.session;
  reset();
  if (session && [...views].some(view => view.session === session)) ask(session);
}

async function pickProject() {
  const projects = await loadProjects();
  const id = await chooseProject({projects, title: 'In welches Projekt?', withNone: false,
    hint: 'Die Literatur wird in einem Projekt gesammelt. Dieser Chat kommt mit in das Projekt.'});
  return id || null;
}

async function moveChat(session, name) {
  return Boolean(await window.sessionModule?.moveToFolder?.(session, name));
}

/**
 * Takes works of one answer into the project of its chat. Resolves to the sentence for the person, or to
 * null when the person closed the question for a project. Throws a readable error.
 */
async function take(context, wanted, where) {
  const {sessionId, messageId} = context;
  const before = await known(sessionId);
  let projectId = before.project?.id;
  if (!projectId) {
    projectId = await (context.pick || pickProject)();
    if (!projectId) return null;
  }
  const result = await request(`/api/projects/${encodeURIComponent(projectId)}/literature`, {
    method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({session_id: sessionId, message_id: messageId, works: wanted}),
  });
  const state = asState(result);
  cache = {session: sessionId, promise: Promise.resolve(state)};
  show(sessionId, state);
  // The chat goes along only now: had the collection been full, it would have stayed where it was.
  const moved = before.project ? null : await (context.move || moveChat)(sessionId, state.project?.name || '');
  const text = takenText(result, {moved, where});
  // Moving the chat draws it anew: the sentence is kept for the place it belongs to.
  if (moved) flash = {messageId, work: Array.isArray(wanted) && !where ? wanted[0] : '', text};
  try { window.dispatchEvent(new CustomEvent(LITERATURE_CHANGED, {detail: {project: projectId, source: 'chat'}})); } catch (_) {}
  return text;
}

function status(messageId, work = '') {
  const line = element('p', '', 'myai-chat-card-meta myai-literature-collect-status');
  line.setAttribute('role', 'status');
  if (flash && flash.messageId === messageId && flash.work === work) {
    line.textContent = flash.text;
    flash = null;
  }
  return line;
}

// ``where``: say where the works are found afterwards (once under a report, not at every single work).
async function run(context, wanted, line, controls, where = true) {
  if (!context.isActive()) return false;
  for (const control of controls) control.disabled = true;
  line.classList.remove('is-error');
  line.textContent = 'Wird aufgenommen …';
  try {
    const text = await take(context, wanted, where);
    line.textContent = text || '';
    return text !== null;
  } catch (error) {
    line.textContent = error.message;
    line.classList.add('is-error');
    return false;
  } finally {
    for (const control of controls) control.disabled = false;
  }
}

function workLine(work) {
  const year = Number.isInteger(work.year) ? String(work.year) : '';
  return [plain(work.authors, 120), year].filter(Boolean).join(' · ');
}

/**
 * The helpers for one answer. ``section(works)``: the block under a finished Literaturrecherche;
 * ``workButton(work)``: „Zur Sammlung“ for one work of a search. Both stay empty until the server has said
 * what the chat's project holds, and for good when it cannot say (no account, no connection).
 */
export function literatureCollector(context) {
  function section(list) {
    const found = collectable(list);
    const box = element('section', '', 'myai-literature-collect');
    box.hidden = true;
    if (!found.length) return box;
    const info = element('p', '', 'myai-chat-card-meta');
    const actions = element('div', '', 'myai-chat-card-actions');
    const all = button('Ins Projekt übernehmen', 'confirm-btn confirm-btn-primary myai-literature-take');
    const some = button('Einzelne auswählen', 'confirm-btn myai-literature-choose');
    const line = status(context.messageId);
    const pick = element('div', '', 'myai-literature-pick');
    pick.hidden = true;
    let state = null;

    function draw() {
      const inside = found.filter(work => state.ids.has(work.id)).length;
      const name = state.project?.name || '';
      const done = inside === found.length;
      info.textContent = done
        ? `✓ ${found.length === 1 ? 'Die Arbeit ist' : `Alle ${found.length} Arbeiten sind`} in der Sammlung von „${name}“.`
        : (inside ? `${inside} von ${found.length} ${inside === 1 ? 'ist' : 'sind'} schon in der Sammlung von „${name}“.` : '');
      actions.hidden = done || !pick.hidden;
      box.hidden = false;
    }

    function choose() {
      const checks = [];
      const rows = element('div', '', 'myai-literature-pick-list');
      rows.setAttribute('role', 'group');
      rows.setAttribute('aria-label', 'Arbeiten auswählen');
      const go = button('Ausgewählte übernehmen', 'confirm-btn confirm-btn-primary myai-literature-take-chosen');
      const cancel = button('Abbrechen', 'confirm-btn');
      const refresh = () => { go.disabled = !checks.some(([, check]) => check.checked && !check.disabled); };
      for (const work of found) {
        const row = element('label', '', 'myai-literature-pick-row');
        const check = element('input');
        check.type = 'checkbox';
        const inside = state.ids.has(work.id);
        check.checked = inside;
        check.disabled = inside;
        check.addEventListener('change', refresh);
        const text = element('span');
        // A title and names are not MyAI's own wording: the check for German leaves them alone.
        text.dataset.myaiUserContent = '';
        text.append(element('strong', plain(work.title, 300)),
          element('small', inside ? 'schon in der Sammlung' : workLine(work)));
        // The same two lines as in the chat card and the collection, from the server (_kept).
        if (!inside && typeof work.reliability?.level === 'string') text.append(element('small', `Wie belastbar: ${work.reliability.level}`));
        if (!inside && fitText(work)) text.append(element('small', fitText(work)));
        row.append(check, text);
        rows.append(row);
        checks.push([work.id, check]);
      }
      const close = () => { pick.hidden = true; pick.replaceChildren(); draw(); };
      cancel.addEventListener('click', () => { close(); some.focus?.(); });
      go.addEventListener('click', async () => {
        const wanted = checks.filter(([, check]) => check.checked && !check.disabled).map(([id]) => id);
        const controls = [go, cancel, ...checks.map(([, check]) => check).filter(check => !check.disabled)];
        if (wanted.length && await run(context, wanted, line, controls) && box.isConnected) close();
      });
      refresh();
      const bar = element('div', '', 'myai-chat-card-actions');
      bar.append(go, cancel);
      pick.replaceChildren(rows, bar);
      pick.hidden = false;
      line.textContent = '';
      draw();
      checks.find(([, check]) => !check.disabled)?.[1].focus?.();
    }

    all.addEventListener('click', () => run(context, 'all', line, [all, some]));
    some.addEventListener('click', choose);
    actions.append(all, some);
    box.append(info, actions, pick, line);
    watch({node: box, session: context.sessionId, update(next) { state = next; if (pick.hidden) draw(); }});
    return box;
  }

  function workButton(work) {
    const [found] = collectable([work]);
    const holder = element('p', '', 'myai-literature-collect-work');
    holder.hidden = true;
    if (!found) return holder;
    const add = button('Zur Sammlung', 'myai-literature-add');
    const line = status(context.messageId, found.id);
    let state = null;
    const draw = () => {
      const inside = state.ids.has(found.id);
      add.textContent = inside ? '✓ In der Sammlung' : 'Zur Sammlung';
      add.disabled = inside;
      holder.hidden = false;
    };
    add.addEventListener('click', async () => {
      await run(context, [found.id], line, [add], false);
      if (state) draw();
    });
    holder.append(add, line);
    watch({node: holder, session: context.sessionId, update(next) { state = next; draw(); }});
    return holder;
  }

  return {section, workButton};
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener(LITERATURE_CHANGED, event => { if (event.detail?.source !== 'chat') forgetLiteratureState(); });
  for (const name of ['myai:data-cleared', 'myai:projects-updated']) window.addEventListener(name, forgetLiteratureState);
  // Another chat, or this one drawn anew (it moved into a project): its new cards ask for themselves.
  window.addEventListener('myai:session-changed', reset);
}
