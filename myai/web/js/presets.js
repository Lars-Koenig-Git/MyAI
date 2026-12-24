// Persönlichkeiten: die mitgelieferten Vorlagen, die eigenen dieses Kontos und was gerade in allen Chats antwortet.
// Angezeigt und geändert werden sie unter Gehirn → „Persönlichkeit“ (myaiPersonas.js).
const API = '/api/myai/assistant/persona';
// What answers in all chats: a personality (with a name) or the own Antwortstil (without one).
let custom = null;
let selectedPreset = null;
let userTemplates = [];

// Mitgelieferte Vorlagen (O1, PE1): drei Alltagsstile auf Deutsch. Eigene Persönlichkeiten liegen getrennt
// beim Konto und bleiben, wie sie sind.
export const PROMPT_TEMPLATES = [
  {
    id: 'kurz-und-knapp',
    name: 'Kurz und knapp',
    temperature: 0.4,
    isPreset: true,
    isCharacter: true,
    prompt: "Antworte kurz und klar. Komm direkt zum Punkt, ohne Einleitung und ohne Floskeln. Reicht ein Satz, nimm keine zwei. Nutze eine Aufzählung nur, wenn sie wirklich hilft."
  },
  {
    id: 'geduldig-erklaeren',
    name: 'Geduldig erklären',
    temperature: 0.7,
    isPreset: true,
    isCharacter: true,
    prompt: "Erkläre geduldig und in einfachen Worten, so wie für jemanden, der sich mit dem Thema nicht auskennt. Geh Schritt für Schritt vor, nimm Beispiele aus dem Alltag und erkläre jedes Fachwort, das du brauchst. Frag am Ende kurz, ob noch etwas unklar ist."
  },
  {
    id: 'kritisch-nachfragen',
    name: 'Kritisch nachfragen',
    temperature: 0.7,
    isPreset: true,
    isCharacter: true,
    prompt: "Nimm Aussagen und Pläne nicht einfach hin. Frag freundlich, aber deutlich nach: Was ist belegt, was nur angenommen? Wo gibt es Lücken, Risiken oder Widersprüche? Nenne die wichtigsten Einwände und schlag vor, wie man sie prüfen kann. Sei ehrlich, nie herablassend."
  },
];

async function post(path, body) {
  const response = await fetch(API + path, {method: 'POST', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat nicht geklappt.');
  return data;
}

export function init() {
  window.__myaiPersona = activePersona;
  void loadUserTemplates();
}

/** The own personalities of this account, read anew. */
export async function loadUserTemplates() {
  try {
    const response = await fetch(API);
    userTemplates = response.ok ? (await response.json()).templates || [] : [];
  } catch {
    userTemplates = [];
  }
  window.dispatchEvent(new CustomEvent('myai:personas-updated'));
}

// What the style of an answer consists of, without a personality's name and text.
function hasStyle(value) {
  return !!((typeof value.temperature === 'number' && value.temperature !== 1.0)
    || (typeof value.max_tokens === 'number' && value.max_tokens !== 0));
}

/** What answers in all chats, read from the account. */
export async function loadPresets(showError) {
  try {
    const response = await fetch(API);
    if (!response.ok) throw new Error(String(response.status));
    const data = await response.json();
    custom = data.custom ? {...data.custom, character_name: data.custom.name || ''} : null;
    if (custom && custom.enabled !== false && (custom.character_name || custom.system_prompt || hasStyle(custom))) {
      selectedPreset = 'custom';
    }
    changed();
  } catch (error) {
    console.error('Failed to load presets:', error);
    if (showError) showError('Persönlichkeiten konnten nicht geladen werden');
  }
}

async function store(config) {
  await post('/custom', config);
  custom = {...custom, ...config, character_name: config.name};
  selectedPreset = config.enabled ? 'custom' : null;
  // A research mode does not fit a personality.
  if (config.enabled) window._syncResearchIndicator?.(false);
  changed();
}

/** „Immer verwenden“: this personality answers in all chats. */
export function usePersona(persona) {
  return store({name: persona.name, system_prompt: persona.system_prompt || '', enabled: true,
    temperature: persona.temperature ?? 1.0, max_tokens: persona.max_tokens || 0});
}

/** The Antwortstil for all chats, as it is stored now (a personality brings its own). */
export function answerStyle() {
  const own = custom && !custom.character_name;
  return {temperature: own ? custom.temperature ?? 1.0 : 1.0, max_tokens: own ? custom.max_tokens || 0 : 0};
}

/** Saves the Antwortstil. The person's own sentences are in „Eigene Regeln“ (myaiPrompts.js). */
export function saveAnswerStyle(style) {
  return store({name: '', system_prompt: '', ...style, enabled: hasStyle(style)});
}

/** Keeps an own personality; with the id of a saved one it changes that one (and keeps what it may do). */
export async function savePersona({id, ...persona}) {
  const {template} = await post('/templates', {id: id || 'user-' + Math.random().toString(16).slice(2, 10), ...persona});
  await loadUserTemplates();
  return template;
}

export async function deletePersona(id) {
  const response = await fetch(`${API}/templates/${encodeURIComponent(id)}`, {method: 'DELETE'});
  if (!response.ok) throw new Error('Die Persönlichkeit konnte nicht gelöscht werden.');
  await loadUserTemplates();
}

/** Which model a personality answers with ('' = the chat's model). */
export async function savePersonaModel(id, provider) {
  const response = await fetch(`${API}/models`, {method: 'PUT', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({template_id: id, provider})}).catch(() => null);
  window.dispatchEvent(new CustomEvent('myai:persona-models-changed'));
  return !!response?.ok;
}

/** „Ausarbeiten“: the chat model turns a few words into a full instruction. */
export async function expandPersona(name, prompt) {
  return (await post('/expand', {name, prompt, provider: sessionStorage.getItem('myai-assistant-provider'),
    ...window.__myaiModelTarget?.()})).prompt;
}

export function getSelectedPreset() {
  return selectedPreset;
}

export function getPreset(presetId) {
  return presetId === 'custom' ? custom : undefined;
}

/** The own personalities in memory (loadUserTemplates reads them anew). */
export function getUserTemplates() {
  return [...userTemplates];
}

export function getCharacterName() {
  return selectedPreset && custom && custom.enabled !== false ? custom.character_name || '' : '';
}

/**
 * Fully deactivate the character (no request); „Wissen und Verhalten“ shows it at once.
 */
export function deactivateCharacter() {
  selectedPreset = null;
  if (custom) custom.enabled = false;
  changed();
}

/** „keine“ at „Persönlichkeit“ under „Wissen und Verhalten“: MyAI answers as usual again, in all chats. */
export function switchOffPersona() {
  deactivateCharacter();
  if (!custom) return;
  const {character_name: name, ...stored} = custom;
  post('/custom', {...stored, name: name || ''}).catch(() => {});
}

/**
 * What answers right now, for „Persönlichkeit“ under „Wissen und Verhalten“: a personality's name, the own Antwortstil without a name, or nothing.
 */
export function activePersona() {
  if (!custom || custom.enabled === false) return null;
  if (custom.character_name) return {name: custom.character_name, own: false};
  return hasStyle(custom) ? {name: '', own: true} : null;
}

function changed() {
  window.dispatchEvent(new CustomEvent('myai:persona-changed'));
}

export default {init, loadPresets, deactivateCharacter};
