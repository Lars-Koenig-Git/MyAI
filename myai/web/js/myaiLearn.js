// „Automatisch lernen“ einschalten (O1 Paket 5a): eine kleine Auswahl gleich dort, wo es fehlt – in „Über dich“, im
// Projektblatt und einmal beim Einrichten des ersten Modells. Vorausgewählt ist das Chatmodell; die Empfehlung steht
// nur als Größe da, der Verbrauch in Alltagsworten (ST1: keine Token-Zahl), ohne Kostenrechnung. Erst „Einschalten“ speichert die Rolle
// `upkeep` (myai/model_roles.py); nichts wird still eingeschaltet.

import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { MODEL_NOTE, modelOption, modelsOf } from './myaiModelSelect.js?v=20261210v11';

const ui = () => import('./ui.js?v=20261223v51');
export const LEARN_NAME = 'Automatisch lernen';
export const LEARN_HINT = 'Kleine Modelle direkt auf dem PC lernen weniger.';
export const LEARN_USE = 'Verbrauch: je Durchgang etwa so viel wie ein längerer Chat; höchstens alle Viertelstunde und nur, wenn es Neues gibt.';

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

async function json(url) {
  const response = await fetch(url, {cache: 'no-store', credentials: 'same-origin'});
  if (!response.ok) throw new Error('Die Modelle konnten nicht geladen werden.');
  return response.json();
}

/** Die Modelle, die lernen dürfen: zuerst das vom Chat, dann alle jedes verbundenen Anbieters (nicht das im Handy). */
export function learnChoices(providers, chat) {
  const choices = [];
  const seen = new Set();
  const add = (record, model) => {
    const key = `${record.provider}\n${model}`;
    if (!model || seen.has(key)) return;
    seen.add(key);
    choices.push({provider: record.provider, model, base_url: record.base_url, label: record.label});
  };
  const usable = providers.filter(item => item.available !== false && (item.configured || item.has_saved_key) && !item.text_only);
  const chatRecord = chat && usable.find(item => item.provider === chat.provider && item.base_url === chat.base_url);
  if (chatRecord) add(chatRecord, chat.model);
  for (const record of usable) for (const model of modelsOf(record)) add(record, model);
  return choices;
}

/**
 * Die Auswahl als Formular. `onDone(true)` nach dem Einschalten, `onDone(false)` bei „Abbrechen“/„Nein“.
 * Beim ersten Modell „Ja, einschalten“ und „Nein“ gleichwertig (`equal`), sonst „Einschalten“ und „Abbrechen“.
 */
export function learnChooser({onDone = () => {}, chat = null, cancelLabel = 'Abbrechen', submitLabel = 'Einschalten',
  equal = false, where = ''} = {}) {
  const form = el('form', 'myai-learn');
  form.dataset.learnWhere = where;
  form.setAttribute('aria-label', `${LEARN_NAME} einschalten`);
  const field = el('label', 'myai-learn-field');
  const select = el('select', 'myai-learn-model');
  select.name = 'model';
  select.disabled = true;
  field.append(el('span', '', 'Modell'), select);
  const hint = el('p', 'myai-learn-hint', `${MODEL_NOTE} ${LEARN_HINT} ${LEARN_USE}`);
  const submit = el('button', `confirm-btn ${equal ? '' : 'confirm-btn-primary '}myai-learn-on`, submitLabel);
  submit.type = 'submit';
  submit.disabled = true;
  const cancel = el('button', 'confirm-btn myai-learn-cancel', cancelLabel);
  cancel.type = 'button';
  const actions = el('div', 'myai-learn-actions');
  actions.append(submit, cancel);
  const status = el('p', 'myai-learn-status');
  status.setAttribute('role', 'status');
  form.append(field, hint, actions, status);
  let choices = [];

  (async () => {
    status.textContent = 'Wird geladen …';
    try {
      const [{providers = []}, {roles = {}}] = await Promise.all([
        json('/api/myai/assistant/providers'), json('/api/myai/assistant/model-roles')]);
      const target = chat || window.__myaiModelTarget?.() || roles.main;
      choices = learnChoices(providers, target?.model ? target : roles.main);
      const groups = new Map();
      for (const [index, choice] of choices.entries()) {
        if (!index) { select.append(modelOption('0', choice.model, ` (${choice.label})`)); continue; }
        if (!groups.has(choice.label)) {
          const group = el('optgroup');
          group.label = `Alle Modelle: ${choice.label}`;
          groups.set(choice.label, group);
          select.append(group);
        }
        groups.get(choice.label).append(modelOption(String(index), choice.model));
      }
      if (!choices.length) {
        status.textContent = 'Dafür braucht MyAI zuerst ein Modell. Richte es unter Einstellungen → Modelle ein.';
        return;
      }
      select.disabled = false;
      submit.disabled = false;
      status.textContent = '';
    } catch (error) {
      status.textContent = error.message;
    }
  })();

  cancel.addEventListener('click', () => onDone(false));
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const choice = choices[Number(select.value)];
    if (!choice) return;
    submit.disabled = cancel.disabled = true;
    status.textContent = 'Wird eingeschaltet …';
    try {
      const response = await fetch('/api/myai/assistant/model-roles', {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({roles: {upkeep: {provider: choice.provider, model: choice.model, base_url: choice.base_url}}}),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
      window.dispatchEvent(new CustomEvent('myai:model-roles-changed'));
      (await ui()).showToast(`${LEARN_NAME} ist an: MyAI lernt mit ${modelDisplayName(choice.model)}.`);
      onDone(true);
    } catch (error) {
      status.textContent = error.message;
      submit.disabled = cancel.disabled = false;
    }
  });
  return form;
}
