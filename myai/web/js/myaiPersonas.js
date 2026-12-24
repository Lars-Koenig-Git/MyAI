// Gehirn → „Persönlichkeit“: Persönlichkeiten ansehen, anlegen, ändern und wählen. Gespeichert
// wird über presets.js; Stimme und Rechte je Persönlichkeit kommen aus myaiVoiceChoice.js und myaiPersonaRights.js.
import { PROMPT_TEMPLATES, activePersona, answerStyle, deletePersona, expandPersona, getUserTemplates, loadUserTemplates,
  saveAnswerStyle, savePersona, savePersonaModel, switchOffPersona, usePersona } from './presets.js?v=20261223v51';
import { cardMenu, node } from './myaiSkillCards.js?v=20261223v51';
import { loadPersonaRights, personaRightsDetails } from './myaiPersonaRights.js?v=20261210v11';
import { personaVoiceSelect } from './myaiVoiceChoice.js?v=20261222v13';
import uiModule from './ui.js?v=20261223v51';

const UNLIMITED = 8192;
const byId = id => document.getElementById(id);
const panel = document.querySelector('#myai-brain [data-brain-page="persona"]');
const form = byId('myai-persona-form');
const styleForm = byId('myai-answer-style-form');
let rights = null;
// What the open form changes: a saved personality, a template, or null for a new one.
let edited = null;
// What the cards show now.
let drawn = '';

const sameName = (one, other) => one.trim().toLowerCase() === other.trim().toLowerCase();
const templates = () => PROMPT_TEMPLATES.map(({name, prompt, temperature}) => ({name, system_prompt: prompt, temperature, max_tokens: 0}));

function isActive(name) {
  return activePersona()?.name === name;
}

async function choose(persona) {
  try {
    await usePersona(persona);
    uiModule.showToast(`„${persona.name}“ antwortet jetzt in allen Chats.`);
  } catch (error) {
    uiModule.showError(error.message);
  }
}

async function remove(persona) {
  if (!await uiModule.styledConfirm(`„${persona.name}“ löschen?\n\nGespeicherte Erinnerungen bleiben.`,
    {title: 'Persönlichkeit löschen', confirmText: 'Löschen', danger: true})) return;
  try {
    await deletePersona(persona.id);
    if (isActive(persona.name)) switchOffPersona();
    uiModule.showToast('Persönlichkeit gelöscht');
  } catch (error) {
    uiModule.showError(error.message);
  }
}

function card(persona) {
  const active = isActive(persona.name);
  const item = node('article', 'myai-way-card');
  item.dataset.personaName = persona.name;
  item.classList.toggle('is-active', active);
  const head = node('div', 'myai-way-head');
  head.append(node('h4', 'myai-way-title', persona.name));
  if (active) head.append(node('span', 'myai-persona-active', 'Antwortet immer'));
  item.append(head);
  if (persona.system_prompt) item.append(node('p', 'myai-way-line myai-persona-text', persona.system_prompt));
  // An own one can be asked by name; that is how it is used without answering always.
  if (persona.id) item.append(node('p', 'myai-way-line myai-persona-call', `Im Chat: @${persona.name}`));
  const actions = node('div', 'myai-way-actions');
  const button = (label, action) => {
    const element = node('button', 'memory-toolbar-btn', label);
    element.type = 'button';
    element.addEventListener('click', action);
    actions.append(element);
    return element;
  };
  if (active) button('Ausschalten', switchOffPersona);
  else button('Immer verwenden', () => void choose(persona));
  button('Ändern', () => openForm(persona)).dataset.personaEdit = '';
  item.append(actions);
  if (persona.id) {
    const {wrap, entry} = cardMenu(persona.name);
    entry('Löschen', () => void remove(persona), true);
    head.append(wrap);
    const more = node('details', 'myai-fold');
    const status = node('p', 'small');
    status.setAttribute('role', 'status');
    more.append(node('summary', '', 'Stimme und Rechte'), personaVoiceSelect(persona.id, persona.name, status));
    if (rights) more.append(personaRightsDetails(persona, rights, status));
    more.append(status);
    item.append(more);
  }
  return item;
}

function render() {
  const own = getUserTemplates().filter(item => item?.id && item.name);
  const offered = templates().filter(item => !own.some(saved => sameName(saved.name, item.name)));
  const editing = !form.hidden;
  const active = activePersona();
  byId('myai-persona-intro').hidden = editing || own.length > 0;
  byId('myai-persona-now').hidden = editing || !active;
  byId('myai-persona-now').querySelector('p').textContent = active?.name ? `In allen Chats antwortet „${active.name}“.`
    : 'In allen Chats gilt dein eigener Antwortstil.';
  byId('myai-persona-new').hidden = editing;
  const list = byId('myai-persona-list');
  const offers = byId('myai-persona-templates');
  list.hidden = editing;
  byId('myai-persona-own-title').hidden = editing || !own.length;
  offers.hidden = editing || !offered.length;
  // Opening the tab loads everything again: unchanged cards stay as they are, with what is open and said in them.
  const now = JSON.stringify([own, offered, active, rights]);
  if (now !== drawn) {
    drawn = now;
    const open = new Set([...panel.querySelectorAll('.myai-way-card:has(> details[open])')].map(item => item.dataset.personaName));
    list.replaceChildren(...own.map(card));
    offers.querySelector('div').replaceChildren(...offered.map(card));
    for (const item of list.children) if (open.has(item.dataset.personaName)) item.querySelector('details').open = true;
  }
  byId('myai-answer-style').hidden = editing || Boolean(active?.name);
}

function showSliders(where) {
  const creative = where.elements.temperature;
  const length = where.elements.max_tokens;
  creative.closest('label').querySelector('[data-value]').textContent = Number(creative.value).toLocaleString('de-DE', {minimumFractionDigits: 1});
  length.closest('label').querySelector('[data-value]').textContent = Number(length.value) > UNLIMITED ? 'ohne Grenze'
    : `höchstens ${Number(length.value).toLocaleString('de-DE')} Tokens`;
}

function setSliders(where, {temperature, max_tokens: length}) {
  where.elements.temperature.value = temperature ?? 1;
  where.elements.max_tokens.value = length || 8448;
  showSliders(where);
}

function sliders(where) {
  const length = Number(where.elements.max_tokens.value);
  return {temperature: Number(where.elements.temperature.value), max_tokens: length > UNLIMITED ? 0 : length};
}

function openForm(persona = null) {
  edited = persona;
  form.querySelector('.myai-persona-form-title').textContent = persona ? `„${persona.name}“ ändern` : 'Neue Persönlichkeit';
  form.elements.name.value = persona?.name || '';
  form.elements.prompt.value = persona?.system_prompt || '';
  form.querySelector('[role=status]').textContent = '';
  form.querySelector('details').open = false;
  setSliders(form, persona || {});
  // myaiAssistant.js knows the models and fills „Antwortet mit“.
  window.dispatchEvent(new CustomEvent('myai:persona-form', {detail: {templateId: persona?.id || ''}}));
  form.hidden = false;
  byId('myai-persona-new').setAttribute('aria-expanded', 'true');
  render();
  panel.scrollTop = 0;
  form.elements.name.focus();
}

function closeForm() {
  form.hidden = true;
  edited = null;
  byId('myai-persona-new').setAttribute('aria-expanded', 'false');
  render();
}

async function save(event) {
  event.preventDefault();
  const status = form.querySelector('[role=status]');
  const name = form.elements.name.value.trim();
  if (!name) { status.textContent = 'Bitte gib der Persönlichkeit einen Namen.'; form.elements.name.focus(); return; }
  if (getUserTemplates().some(item => sameName(item.name || '', name) && item.id !== edited?.id)) {
    status.textContent = `„${name}“ gibt es schon. Bitte nimm einen anderen Namen.`;
    form.elements.name.focus();
    return;
  }
  const submit = form.querySelector('[type=submit]');
  submit.disabled = true;
  status.textContent = 'Wird gespeichert …';
  try {
    const active = edited && isActive(edited.name);
    const saved = await savePersona({id: edited?.id, name, system_prompt: form.elements.prompt.value, ...sliders(form)});
    // What answers in all chats is a copy of the personality: it changes along.
    if (active) await usePersona(saved);
    const model = byId('myai-persona-model');
    // W1: an untouched choice is not stored again (it could only lose a model that is not ready right now).
    const kept = byId('myai-persona-model-row').hidden || model.value === (model.dataset.stored || '')
      || await savePersonaModel(saved.id, model.value);
    rights = await loadPersonaRights().catch(() => null);
    const fresh = !edited?.id;
    closeForm();
    if (fresh) showNew(saved);
    if (!kept) uiModule.showError(`„${name}“ gespeichert, aber „Antwortet mit“ nicht. Bitte das Modell prüfen.`);
    else if (fresh && !active) uiModule.showToast(`„${name}“ gespeichert. Frag sie im Chat mit @${name}.`,
      {duration: 8000, leadingIcon: 'check', action: 'Immer verwenden', onAction: () => void choose(saved)});
    else uiModule.showToast(`„${name}“ gespeichert. Frag sie im Chat mit @${name}.`, {duration: 6000, leadingIcon: 'check'});
  } catch (error) {
    status.textContent = error.message;
  } finally {
    submit.disabled = false;
  }
}

// A new personality: its card comes into view, marked for a moment, with the next step under the finger.
function showNew(persona) {
  const item = [...byId('myai-persona-list').children].find(entry => entry.dataset.personaName === persona.name);
  if (!item) return;
  item.classList.add('is-new');
  setTimeout(() => item.classList.remove('is-new'), 4000);
  item.scrollIntoView({block: 'center'});
  item.querySelector('.myai-way-actions button')?.focus({preventScroll: true});
}

async function expand() {
  const status = form.querySelector('[role=status]');
  const name = form.elements.name.value.trim();
  const prompt = form.elements.prompt.value.trim();
  if (!name && !prompt) { status.textContent = 'Schreib zuerst ein paar Stichworte.'; form.elements.prompt.focus(); return; }
  const button = byId('myai-persona-expand');
  button.disabled = true;
  status.textContent = 'Wird ausgearbeitet …';
  try {
    form.elements.prompt.value = await expandPersona(name, prompt);
    status.textContent = 'Vorschlag eingetragen. Er gilt, sobald du speicherst.';
  } catch (error) {
    status.textContent = error.message;
  }
  button.disabled = false;
}

function showStyle() {
  setSliders(styleForm, answerStyle());
}

async function saveStyle(event) {
  event.preventDefault();
  const button = styleForm.querySelector('[type=submit]');
  button.disabled = true;
  try {
    await saveAnswerStyle(sliders(styleForm));
    uiModule.showToast('Antwortstil gespeichert');
  } catch (error) {
    uiModule.showError(error.message);
  }
  button.disabled = false;
}

async function refresh() {
  render();
  rights = await loadPersonaRights().catch(() => rights);
  await loadUserTemplates();
}

// Every way here: „@“ in the chat, Einstellungen → Modelle, a step an own right refused.
function openPersonas({create = false} = {}) {
  closeForm();
  window.__myaiOpenBrain?.('persona');
  if (create) openForm();
}

byId('myai-persona-new').addEventListener('click', () => openForm());
byId('myai-persona-off').addEventListener('click', switchOffPersona);
byId('myai-persona-expand').addEventListener('click', () => void expand());
form.querySelector('[data-cancel]').addEventListener('click', closeForm);
form.addEventListener('submit', event => void save(event));
styleForm.addEventListener('submit', event => void saveStyle(event));
byId('myai-answer-style-rules').addEventListener('click', () => window.__myaiOpenBrain?.('prompt'));
byId('myai-answer-style').addEventListener('toggle', event => { if (event.target.open) showStyle(); });
for (const where of [form, styleForm]) where.addEventListener('input', () => showSliders(where));
window.addEventListener('myai:brain-page', ({detail}) => { if (detail.page === 'persona') void refresh(); });
window.addEventListener('myai:open-personas', ({detail}) => openPersonas(detail || {}));
window.addEventListener('myai:personas-updated', render);
window.addEventListener('myai:persona-changed', render);
