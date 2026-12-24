import { announceChange, enlargeButton, registerMini } from './myaiMiniLive.js?v=20261205v7';
import { dueText } from './myaiShortText.js?v=20261222v20';

const taskStatuses = {todo:'Offen', doing:'In Arbeit', done:'Erledigt'};
const taskId = /^[a-z0-9-]{1,100}$/i;

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const dueLabel = value => { const text = dueText(value); return text ? 'Fällig ' + text : ''; };

async function getTask(id, done) {
  const response = await fetch('/api/notes/' + encodeURIComponent(id), {
    cache:'no-store',
    ...(typeof done === 'boolean' ? {
      method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({board_status: done ? 'done' : 'todo'}),
    } : {}),
  });
  if (!response.ok) {
    throw new Error(response.status === 404 ? 'Aufgabe nicht mehr verfügbar.' : 'Aufgabe konnte nicht geladen oder geändert werden.');
  }
  return response.json();
}

export function mountTodoCards(wrap, toolEvents, {isActive}) {
  const ids = (toolEvents || []).flatMap(event => event.exit_code === 0 && event.chat_cards?.kind === 'todo'
    && Array.isArray(event.chat_cards.ids) ? event.chat_cards.ids : []);
  const unique = [...new Set(ids.filter(id => typeof id === 'string' && taskId.test(id)))].slice(0, 8);
  if (!unique.length) return;
  const card = element('section', '', 'myai-chat-card myai-mini myai-mini-tasks');
  card.dataset.miniApp = 'tasks';
  const list = element('ul', '', 'myai-chat-card-list');
  const head = element('div', '', 'myai-mini-head');
  head.append(element('h3', unique.length === 1 ? 'Aufgabe' : 'Aufgaben'),
    enlargeButton('tasks', () => ({view: 'list'}), {isActive, offerLabel: () => 'Als Liste anzeigen'}));
  card.append(head, list);
  wrap.append(card);
  const rows = new Map();
  for (const id of unique) {
    const row = element('li', '', 'myai-chat-card-item');
    row.setAttribute('data-myai-item', id); // U5 B: „Rückgängig“ for this task sits in its row
    const status = element('span', 'Aufgabe wird geladen …', 'myai-chat-card-meta');
    status.setAttribute('role', 'status');
    row.append(status);
    list.append(row);
    rows.set(id, row);
  }
  // Every load draws the row from the task as it is now: a change made in the tasks window shows here too.
  function showTask(id, row, task) {
    const title = task.title || 'Aufgabe';
    const link = element('a', title, 'myai-chat-card-title');
    link.setAttribute('href', '#note-' + id);
    const check = element('input');
    check.type = 'checkbox';
    check.setAttribute('aria-label', 'Erledigt: ' + title);
    check.dataset.myaiTaskId = id;
    const controls = element('div', '', 'myai-chat-card-item-heading');
    const details = element('p', '', 'myai-chat-card-meta');
    const status = element('span', '', 'myai-chat-card-meta');
    status.setAttribute('role', 'status');
    const checkItems = Array.isArray(task.items) ? task.items : [];
    function describe(value) {
      return [value.archived ? 'Archiviert' : taskStatuses[value.board_status], dueLabel(value.next_due || value.due_date),
        checkItems.length ? `${checkItems.filter(item => item?.done).length}/${checkItems.length} erledigt` : ''].filter(Boolean).join(' · ');
    }
    const canCheck = !task.archived && !checkItems.length && Object.hasOwn(taskStatuses, task.board_status);
    check.checked = task.board_status === 'done';
    // The label makes the whole 44 px square a target for a thumb.
    const tick = element('label', '', 'myai-mini-check');
    tick.append(check);
    if (canCheck) controls.append(tick);
    controls.append(link);
    details.textContent = describe(task);
    row.replaceChildren(controls, details, status, ...row.querySelectorAll(':scope > .myai-undo'));
    check.addEventListener('change', async () => {
      const done = check.checked;
      if (!row.isConnected || !isActive()) { check.checked = !done; return; }
      check.disabled = true;
      status.textContent = '';
      try {
        const saved = await getTask(id, done);
        for (const checkbox of document.querySelectorAll(`[data-myai-task-id="${id}"]`)) {
          checkbox.checked = saved.board_status === 'done';
          const detail = checkbox.closest('.myai-chat-card-item')?.querySelector('p');
          if (detail) detail.textContent = describe(saved);
        }
        announceChange('tasks');
      } catch (error) {
        check.checked = !done;
        status.textContent = error.message;
      } finally {
        check.disabled = false;
      }
    });
  }
  async function load() {
    await Promise.all([...rows].map(async ([id, row]) => {
      try {
        const task = await getTask(id);
        if (row.isConnected && isActive() && task.id === id) showTask(id, row, task);
      } catch (error) {
        if (!row.isConnected || !isActive()) return;
        const status = element('span', error.message, 'myai-chat-card-meta');
        status.setAttribute('role', 'status');
        row.replaceChildren(status, ...row.querySelectorAll(':scope > .myai-undo'));
      }
    }));
  }
  registerMini(card, load, 'tasks');
  void load();
}
