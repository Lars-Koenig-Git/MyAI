// Startbeispiele und zuletzt geöffnete Projekte.

import { openProviderSetup } from './myaiProviderSetup.js?v=20261223v52';
import { fillComposer, ideaAction, renderIdeas } from './myaiStartIdeas.js?v=20261223v51';
import { newProject, openProject } from './myaiProjectPlace.js?v=20261224v56';

const PROJECT_VISITS = 'myai-project-visits';
let projectVisits = [];
try {
  const saved = JSON.parse(localStorage.getItem(PROJECT_VISITS) || '[]');
  if (Array.isArray(saved)) projectVisits = saved.filter(id => typeof id === 'string').slice(0, 3);
} catch (_) {}
let projects = [];
let projectRequestInFlight;
let ready = null;
let readyGeneration = 0;

// Ideen zum Antippen: which ones can start now comes from the server each time the start page shows.
async function renderStartIdeas() {
  const list = document.querySelector('[data-myai-ideas]');
  if (!list) return;
  if (!list.childElementCount) renderIdeas(list, ready);
  const generation = ++readyGeneration;
  try {
    const response = await fetch('/api/myai/assistant/self/start', { credentials: 'same-origin', cache: 'no-store' });
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    const state = await response.json();
    if (generation !== readyGeneration) return;
    // Same state: keep the cards (and a keyboard focus on one of them) as they are.
    if (JSON.stringify(state) === JSON.stringify(ready)) return;
    ready = state;
  } catch (_) {
    return;
  }
  renderIdeas(list, ready);
}

async function startIdea(key) {
  // A tap before the setup state arrived waits for it instead of guessing.
  if (!ready) await renderStartIdeas();
  const action = ideaAction(key, ready || {});
  if (!action) return;
  if (action.fill) fillComposer(document.getElementById('message'), action.fill);
  else if (action.automation) window.dispatchEvent(new CustomEvent('myai:plan-template', { detail: { key: action.automation } }));
  else if (action.access) window.dispatchEvent(new CustomEvent('myai:show-access'));
  else if (action.setup === 'provider') openProviderSetup();
  else window.dispatchEvent(new CustomEvent('myai:start-setup', { detail: { need: action.setup } }));
}
window.__myaiStartIdea = startIdea;

function relativeTime(raw) {
  if (!raw) return 'Noch keine Chats';
  const value = String(raw);
  const date = new Date(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`);
  if (Number.isNaN(date.getTime())) return 'Früher';
  const seconds = Math.round((date.getTime() - Date.now()) / 1000);
  // German like the rest of MyAI, not the browser's language („vor 1 Minute“, never „1 minute ago“).
  const formatter = new Intl.RelativeTimeFormat('de-DE', { numeric: 'auto' });
  if (Math.abs(seconds) < 60) return 'Gerade eben';
  const minutes = Math.round(seconds / 60);
  if (Math.abs(minutes) < 60) return formatter.format(minutes, 'minute');
  const hours = Math.round(minutes / 60);
  if (Math.abs(hours) < 24) return formatter.format(hours, 'hour');
  const days = Math.round(hours / 24);
  if (Math.abs(days) < 30) return formatter.format(days, 'day');
  return new Intl.DateTimeFormat('de-DE', { dateStyle: 'medium' }).format(date);
}

function renderSidebarProjects() {
  const list = document.getElementById('myai-sidebar-project-list');
  if (!list) return;
  const currentProject = document.body.dataset.myaiProject;
  // Zuerst die hier zuletzt geöffneten; auf einem neuen Gerät füllen die neuesten Projekte auf.
  const ids = [...new Set([...projectVisits, ...projects.map(item => item.id)])].filter(id => projects.some(item => item.id === id));
  list.replaceChildren(...ids.slice(0, 3).map(id => {
    const project = projects.find(item => item.id === id);
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'list-item myai-sidebar-project-row';
    button.dataset.sidebarProjectName = project.name;
    if (currentProject === project.name) {
      button.classList.add('active');
      button.setAttribute('aria-current', 'page');
    }
    button.innerHTML = `
      <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 6h6l2 2h10v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>
      <span class="text-ellipsis"></span>`;
    button.querySelector('span').textContent = project.name;
    return button;
  }));
}

function rememberProject(project) {
  // A Vorhaben stays in its package's area: it is not one of the projects last opened here.
  if (!project?.id || project.area) return;
  if (!projects.some(item => item.id === project.id)) projects = [...projects, project];
  if (projectVisits[0] !== project.id) {
    projectVisits = [project.id, ...projectVisits.filter(id => id !== project.id)].slice(0, 3);
    try { localStorage.setItem(PROJECT_VISITS, JSON.stringify(projectVisits)); } catch (_) {}
  }
  renderSidebarProjects();
}

function loadProjects() {
  projectRequestInFlight ||= projectRequest('/api/projects').then(payload => {
    if (!Array.isArray(payload)) throw new Error('Projekte konnten nicht geladen werden.');
    projects = payload;
    renderSidebarProjects();
    return projects;
  }).finally(() => { projectRequestInFlight = null; });
  return projectRequestInFlight;
}

function render() {
  const root = document.getElementById('myai-chat-home');
  if (root) root.hidden = false;
}

async function projectRequest(path, options) {
  const response = await fetch(path, options);
  if (!response.ok) {
    const detail = await response.json().then(payload => String(payload.detail || payload.message || ''), () => '');
    throw new Error(detail || `HTTP ${response.status}`);
  }
  return response.json();
}

// Any project of the person by id or name, also a Vorhaben in a package's area (?areas=true): to look up the
// project of an open chat or tab, never to offer one. The lists here hold normal projects only.
async function findProject(match) {
  const rows = await projectRequest('/api/projects?areas=true', {credentials: 'same-origin', cache: 'no-store'});
  return (Array.isArray(rows) ? rows : []).find(item => item.id && (item.id === match.id || item.name === match.name));
}

// „Im Projekt speichern“ under an answer: the answer becomes one of the project's sources („Immer dabei“).
window.__myaiSaveProjectAnswer = async (name, messageId) => {
  let project = projects.find(item => item.name === name && item.id);
  if (!project) project = await findProject({name});
  if (!project) throw new Error('Dieses Gespräch gehört zu keinem gespeicherten Projekt.');
  return projectRequest(`/api/projects/${encodeURIComponent(project.id)}/sources`, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({kind: 'answer', reference: messageId}),
  });
};

async function showProject(project) {
  await openProject(project);
  if (window.myaiProjectPlace?.shown()) rememberProject(window.myaiProjectPlace.project());
}

async function createProject() {
  await newProject();
  if (window.myaiProjectPlace?.shown()) rememberProject(window.myaiProjectPlace.project());
}

function bind() {
  const root = document.getElementById('myai-chat-home');
  if (!root || root.dataset.bound === '1') return;
  root.dataset.bound = '1';
  const examples = document.getElementById('myai-chat-examples');
  const toggle = document.getElementById('myai-chat-examples-toggle');
  toggle.addEventListener('click', () => {
    examples.hidden = !examples.hidden;
    toggle.setAttribute('aria-expanded', String(!examples.hidden));
    // Opened examples must not end up behind the input field.
    if (!examples.hidden) void renderStartIdeas().then(() => examples.scrollIntoView({block: 'nearest', behavior: 'smooth'}));
  });
  root.addEventListener('click', event => {
    const idea = event.target.closest('[data-myai-idea]');
    if (idea) void startIdea(idea.dataset.myaiIdea);
  });
  document.getElementById('myai-sidebar-new-project')?.addEventListener('click', () => void createProject());
  document.getElementById('myai-sidebar-project-list')?.addEventListener('click', event => {
    const name = event.target.closest('[data-sidebar-project-name]')?.dataset.sidebarProjectName;
    if (name) void showProject(projects.find(project => project.name === name));
  });
  refreshProjects();
  render();
}

function refreshProjects() {
  void loadProjects().catch(() => {});
}

window.addEventListener('myai:projects-updated', refreshProjects);
window.addEventListener('myai:project-opened', event => rememberProject(event.detail));
window.addEventListener('myai:session-changed', renderSidebarProjects);
window.addEventListener('myai:workspace-changed', renderSidebarProjects);
window.addEventListener('myai:welcome-shown', render);
window.addEventListener('myai:model-configuration-changed', () => {
  if (!document.getElementById('myai-chat-examples')?.hidden) void renderStartIdeas();
});
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', bind, { once: true });
else bind();

// B1: a picked work folder becomes a project; app.js opens it here.
export { createProject, findProject, loadProjects, relativeTime, render, showProject };
