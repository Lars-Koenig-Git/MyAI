// „Werkzeug hinzufügen“: die Werkzeuge eines Bereichs als antippbare Karten (Name, ein Satz), mehrere wählbar, keine vorgewählt,
// ein Hauptknopf; was gewählt wird, kommt als Kachel
// aufs Brett (myai/project_board.py), nichts startet. Namen und Sätze kommen vom Paket und werden nur als Text eingesetzt.

const boardPath = projectId => `/api/projects/${encodeURIComponent(projectId)}/board`;

function node(tag, className = '', text = '') {
  const made = document.createElement(tag);
  if (className) made.className = className;
  if (text) made.textContent = text;
  return made;
}

async function post(projectId, body) {
  const response = await fetch(boardPath(projectId), {method: 'POST', credentials: 'same-origin', cache: 'no-store',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const result = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Das hat gerade nicht geklappt.');
  return result;
}

/** The tools of ``item`` (a listed package) that are not on the board: ``[{kind, name, satz}]`` from the board's ``addable``. */
export function freeTools(item, board) {
  const satz = new Map(item.tiles.filter(tile => tile.tool).map(tile => [`package:${item.id}:${tile.id}`, tile.tool]));
  return (board?.addable || []).filter(entry => satz.has(entry.kind) && !entry.tile)
    .map(entry => ({kind: entry.kind, name: entry.name, satz: satz.get(entry.kind)}));
}

/** Whether the package offers tools at all. */
export const hasTools = item => item.tiles.some(tile => tile.tool);

/** Puts the tools on the board, one after the other in the order given; resolves to the last board. */
export async function addTools(projectId, kinds) {
  let board = null;
  for (const kind of kinds) board = await post(projectId, {op: 'add', kind});
  return board;
}

/** „Überspringen“: the board is kept as it is (only the chats), so that the Vorhaben does not ask again. */
export const skipTools = projectId => post(projectId, {op: 'adopt', order: ['chats']});

/** The picker as an element. ``tools``: [{kind, name, satz}]; ``more``: [{label, run}] (MyAI's other tiles, set apart below);
 * ``onPick(kinds)``: resolves when they are on the board; ``onCancel`` (optional) adds the quiet „Abbrechen“. */
export function toolPicker({title, tools, more = [], confirmText = 'Hinzufügen', empty = '', onPick, onCancel = null}) {
  const box = node('section', 'myai-picker');
  box.dataset.toolPicker = '';
  const chosen = new Set();
  box.append(node('h2', 'myai-picker-title', title));
  const list = node('ul', 'myai-picker-tools');
  const go = node('button', 'myai-project-btn is-primary myai-picker-go');
  go.type = 'button';
  go.dataset.toolPickerGo = '';
  const refresh = () => {
    go.disabled = !chosen.size;
    go.textContent = chosen.size ? `${confirmText} (${chosen.size})` : confirmText;
  };
  for (const tool of tools) {
    const item = node('li');
    const card = node('button', 'myai-picker-tool');
    card.type = 'button';
    card.dataset.tool = tool.kind;
    card.setAttribute('aria-pressed', 'false');
    const mark = node('span', 'myai-picker-mark');
    mark.setAttribute('aria-hidden', 'true');
    const words = node('span', 'myai-picker-words');
    words.append(node('strong', '', tool.name), node('span', '', tool.satz));
    card.append(mark, words);
    card.addEventListener('click', () => {
      const on = !chosen.has(tool.kind);
      if (on) chosen.add(tool.kind); else chosen.delete(tool.kind);
      card.setAttribute('aria-pressed', String(on));
      refresh();
    });
    item.append(card);
    list.append(item);
  }
  if (tools.length) box.append(list);
  else if (empty) box.append(node('p', 'myai-picker-empty', empty));
  const actions = node('div', 'myai-picker-actions');
  const busy = async work => {
    for (const control of box.querySelectorAll('button')) control.disabled = true;
    try { await work(); } finally { for (const control of box.querySelectorAll('button')) control.disabled = false; refresh(); }
  };
  go.addEventListener('click', () => void busy(() => onPick([...tools.map(tool => tool.kind).filter(kind => chosen.has(kind))])));
  if (tools.length) actions.append(go);
  if (onCancel) {
    const quiet = node('button', 'myai-project-btn myai-picker-quiet', 'Abbrechen');
    quiet.type = 'button';
    quiet.dataset.toolPickerCancel = '';
    quiet.addEventListener('click', () => void busy(onCancel));
    actions.append(quiet);
  }
  box.append(actions);
  if (more.length) {
    const rest = node('div', 'myai-picker-more');
    rest.append(node('h3', '', 'Weitere Kacheln'));
    const row = node('div', 'myai-picker-more-list');
    for (const entry of more) {
      const button = node('button', 'myai-project-btn myai-picker-quiet', entry.label);
      button.type = 'button';
      button.dataset.toolMore = entry.label;
      button.addEventListener('click', () => void busy(entry.run));
      row.append(button);
    }
    rest.append(row);
    box.append(rest);
  }
  refresh();
  return box;
}
