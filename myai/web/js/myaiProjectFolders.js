// Folders for documents and to-dos: "Zuletzt", "Alle", the projects (the same
// as for chats) and "Ohne Projekt", each with a count. On a phone the list is
// one selection at the top. "In Projekt verschieben" opens chooseProject().

import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';

export const RECENT = 'recent';
export const ALL = 'all';
export const NONE = 'none';
export const RECENT_DAYS = 30;

const FOLDER_ICON = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>';

function escapeHtml(value) {
  const node = document.createElement('div');
  node.textContent = String(value ?? '');
  return node.innerHTML;
}

async function readError(response) {
  try {
    const body = await response.json();
    return String(body.detail || body.message || `Fehler ${response.status}`);
  } catch (_) {
    return `Fehler ${response.status}`;
  }
}

/** The person's projects that can hold documents and to-dos ({id, name}). */
export async function loadProjects() {
  const response = await fetch('/api/projects', { credentials: 'same-origin', cache: 'no-store' });
  if (!response.ok) throw new Error('Projekte konnten nicht geladen werden.');
  const rows = await response.json();
  return (Array.isArray(rows) ? rows : [])
    .filter(project => project && project.id)
    .map(project => ({ id: String(project.id), name: String(project.name || '') }));
}

async function createProject(name) {
  const response = await fetch('/api/projects', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ name }),
  });
  if (!response.ok) throw new Error(await readError(response));
  const project = await response.json();
  try { window.dispatchEvent(new CustomEvent('myai:projects-updated', { detail: { ...project, source: 'folders' } })); } catch (_) {}
  return { id: String(project.id), name: String(project.name) };
}

/** A folder key that still exists; a deleted project falls back to "Alle". */
export function validFolder(key, projects) {
  if (key === RECENT || key === ALL || key === NONE) return key;
  return projects.some(project => project.id === key) ? key : ALL;
}

export function projectName(id, projects) {
  return projects.find(project => project.id === id)?.name || '';
}

/** The small project mark on an entry (empty outside a project or inside its own folder). */
export function projectTag(id, projects, folder) {
  const name = projectName(id, projects);
  if (!name || folder === id) return '';
  return `<span class="myai-project-tag" title="Projekt „${escapeHtml(name)}“">${FOLDER_ICON}<span>${escapeHtml(name)}</span></span>`;
}

function entries(counts, projects) {
  return [
    { key: RECENT, name: 'Zuletzt', count: counts.recent, hint: `In den letzten ${RECENT_DAYS} Tagen geändert` },
    { key: ALL, name: 'Alle', count: counts.all, hint: 'Alles an einem Ort' },
    ...projects.map(project => ({ key: project.id, name: project.name, count: counts.projects?.[project.id] || 0, project: true })),
    { key: NONE, name: 'Ohne Projekt', count: counts.none, hint: 'Was noch in keinem Projekt liegt' },
  ];
}

/**
 * Draw the folder list into host. kind names the items ("Dokumente", "To-dos").
 * onSelect(key) is called with "recent", "all", "none" or a project id.
 */
export function renderFolders(host, { selected, counts, projects, kind, onSelect }) {
  if (!host) return;
  const list = entries(counts || {}, projects || []);
  const projectRows = list.filter(entry => entry.project);
  const row = entry => `<button type="button" class="myai-folder${entry.key === selected ? ' active' : ''}${entry.project ? ' project' : ''}"
      data-folder="${escapeHtml(entry.key)}"${entry.key === selected ? ' aria-current="true"' : ''}${entry.hint ? ` title="${escapeHtml(entry.hint)}"` : ''}>
      ${entry.project ? FOLDER_ICON : ''}<span class="myai-folder-name">${escapeHtml(entry.name)}</span><span class="myai-folder-count">${Number(entry.count || 0)}</span>
    </button>`;
  host.innerHTML = `
    <nav class="myai-folders" aria-label="Ordner für ${escapeHtml(kind)}">
      ${row(list[0])}${row(list[1])}
      <div class="myai-folders-heading">Projekte</div>
      ${projectRows.map(row).join('') || '<p class="myai-folders-empty">Noch keine Projekte</p>'}
      ${row(list.at(-1))}
    </nav>
    <label class="myai-folders-select"><span>Ordner</span>
      <select aria-label="Ordner für ${escapeHtml(kind)}">
        ${list.map(entry => `<option value="${escapeHtml(entry.key)}"${entry.key === selected ? ' selected' : ''}>${escapeHtml(entry.project ? `Projekt: ${entry.name}` : entry.name)} (${Number(entry.count || 0)})</option>`).join('')}
      </select>
    </label>`;
  host.querySelectorAll('[data-folder]').forEach(button => button.addEventListener('click', () => onSelect(button.dataset.folder)));
  host.querySelector('select')?.addEventListener('change', event => onSelect(event.target.value));
}

/** The empty-list sentence of a folder. */
export function emptyFolderText(folder, projects, kind) {
  if (folder === RECENT) return `In den letzten ${RECENT_DAYS} Tagen hat sich nichts geändert. Alles findest du unter „Alle“.`;
  if (folder === NONE) return `Alle ${kind} liegen in Projekten.`;
  if (folder !== ALL) {
    return `In „${projectName(folder, projects)}“ liegen noch keine ${kind}. Lege hier etwas an oder verschiebe es über ··· hierher.`;
  }
  return '';
}

let openDialog = null;

/**
 * Ask where an item goes. Resolves to a project id, null ("Ohne Projekt") or
 * undefined (cancelled). A new project can be made right here.
 * ``title`` and ``hint`` word the question for something other than a move; ``withNone: false``
 * leaves out "Ohne Projekt" where a project is needed.
 */
export function chooseProject({ current = null, projects = [], itemName = '', title = 'In Projekt verschieben', hint = '', withNone = true } = {}) {
  openDialog?.close();
  return new Promise(resolve => {
    const overlay = document.createElement('div');
    overlay.className = 'myai-project-choice';
    overlay.innerHTML = `
      <div class="myai-project-choice-dialog" role="dialog" aria-modal="true" aria-labelledby="myai-project-choice-title">
        <h4 id="myai-project-choice-title">${escapeHtml(title)}</h4>
        ${itemName ? `<p class="myai-project-choice-item">„${escapeHtml(itemName)}“</p>` : ''}
        ${hint ? `<p class="myai-project-choice-item">${escapeHtml(hint)}</p>` : ''}
        <div class="myai-project-choice-list" role="list">
          ${withNone ? `<button type="button" role="listitem" data-choice=""${!current ? ' aria-current="true"' : ''}>Ohne Projekt${!current ? ' <span>(jetzt)</span>' : ''}</button>` : ''}
          ${projects.map(project => `<button type="button" role="listitem" data-choice="${escapeHtml(project.id)}"${project.id === current ? ' aria-current="true"' : ''}>${FOLDER_ICON}${escapeHtml(project.name)}${project.id === current ? ' <span>(jetzt)</span>' : ''}</button>`).join('')}
          <button type="button" role="listitem" class="myai-project-choice-new" data-new-project>+ Neues Projekt …</button>
        </div>
        <p class="myai-project-choice-status" role="status"></p>
        <footer><button type="button" data-choice-cancel>Abbrechen</button></footer>
      </div>`;
    let done = false;
    const finish = value => {
      if (done) return;
      done = true;
      document.removeEventListener('keydown', onKey, true);
      overlay.remove();
      openDialog = null;
      resolve(value);
    };
    const onKey = event => {
      if (event.key !== 'Escape' || !document.body.contains(overlay)) return;
      const prompt = document.getElementById('styled-prompt-overlay');
      if (prompt && !prompt.classList.contains('hidden')) return;
      event.stopPropagation();
      finish(undefined);
    };
    openDialog = { close: () => finish(undefined) };
    overlay.addEventListener('click', async event => {
      if (event.target === overlay || event.target.closest('[data-choice-cancel]')) {
        finish(undefined);
        return;
      }
      const choice = event.target.closest('[data-choice]');
      if (choice) {
        finish(choice.dataset.choice || null);
        return;
      }
      if (!event.target.closest('[data-new-project]')) return;
      // Loaded on use: the folder helpers also run where no page is drawn (tests).
      const { styledPrompt } = await import('./ui.js?v=20261223v51');
      const name = await styledPrompt('Wie soll das Projekt heißen?', {
        title: 'Neues Projekt',
        placeholder: 'z. B. Umzug, Urlaub, Arbeit',
        confirmText: 'Anlegen',
      });
      if (done || !name || !name.trim()) return;
      try {
        const project = await createProject(name.trim().replace(/\s+/gu, ' '));
        finish(project.id);
      } catch (error) {
        const status = overlay.querySelector('.myai-project-choice-status');
        if (status) status.textContent = error.message || 'Das Projekt ließ sich nicht anlegen.';
      }
    });
    document.addEventListener('keydown', onKey, true);
    // Above the open window, below the name prompt (z 99999).
    overlay.style.zIndex = String(Math.min(topPortalZ(), 99990));
    document.body.appendChild(overlay);
    (overlay.querySelector('[aria-current="true"]') || overlay.querySelector('.myai-project-choice-list button'))?.focus();
  });
}

/** File one document or to-do; returns the chosen project id or null. Throws a readable error. */
export async function fileItem(kind, id, projectId) {
  const path = kind === 'document' ? `/api/document/${encodeURIComponent(id)}/project` : `/api/notes/${encodeURIComponent(id)}/project`;
  const response = await fetch(path, {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ project_id: projectId || null }),
  });
  if (!response.ok) throw new Error(await readError(response));
  if (kind === 'document') window.dispatchEvent(new CustomEvent('myai:document-filed', { detail: { id, project: projectId || '' } }));
  return projectId || null;
}

/** The sentence after a move, e.g. „In „Umzug“ verschoben.“ */
export function movedText(projectId, projects) {
  return projectId ? `In „${projectName(projectId, projects)}“ verschoben.` : 'Liegt jetzt ohne Projekt.';
}
