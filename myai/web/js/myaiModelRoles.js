// Einstellungen → Modelle: one model for everything by default (the chat model);
// other models for single tasks stay folded away under one line (U5 H).
// Saved role choices use existing owner preferences and provider credentials.
import { open as openSettings } from './settings.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { MODEL_NOTE, modelOption, modelsOf } from './myaiModelSelect.js?v=20261210v11';
import { LEARN_HINT, LEARN_NAME } from './myaiLearn.js?v=20261223v51';

const FOLLOW_CHAT = ['research', 'deep_research', 'mail'];
const ROLES = [
  ['main', 'Chat', 'Antwortet dir und gibt Teilaufgaben an die Modelle unten ab. Es sollte Kalender, Mail und Aufgaben bedienen können; die meisten großen Modelle können das.'],
  ['research', 'Recherche im Chat', 'Sucht im Gespräch kurz im Web und nennt die Quellen.'],
  ['deep_research', 'Deep Research', 'Gründliche Recherche: plant, sucht in mehreren Runden und schreibt einen ausführlichen Bericht.'],
  ['mail', 'Mail', 'Liest Mails, fasst sie zusammen und entwirft Antworten, auch für Mail-Regeln.'],
  ['upkeep', LEARN_NAME, `Lernt aus deinen Chats und hält „Über dich“ und die Projektblätter aktuell. Ohne Wahl lernt MyAI nichts dazu. Das Chatmodell geht auch. ${LEARN_HINT} Diese Wahl gilt nur auf diesem Gerät.`],
  ['images', 'Bilder erzeugen', 'Wird automatisch genommen, wenn du ein Bild erzeugen lässt. Bilder, die du hochlädst, versteht das Chatmodell.'],
];
const TASK_NAMES = {research: 'Recherche', deep_research: 'Deep Research', mail: 'Mail', upkeep: LEARN_NAME, images: 'Bilder'};
// Suggestions from Together's model list (checked 09.11.2026); people choose and save themselves.
const TOGETHER_IMAGES = ['Qwen/Qwen-Image', 'black-forest-labs/FLUX.2-dev', 'openai/gpt-image-2'];
const OTHER = 'other';

export function initModelRoles(card) {
  if (!card) return;
  const current = card.querySelector('#myai-models-current');
  const details = document.createElement('details');
  details.id = 'myai-model-roles'; details.className = 'myai-model-roles';
  details.innerHTML = `<summary id="myai-model-roles-open"><span>Für einzelne Aufgaben ein anderes Modell wählen</span>
      <small id="myai-model-roles-count"></small></summary>
    <p class="small">Ohne eigene Wahl nimmt jede Aufgabe dein Chatmodell. Anbieter und Schlüssel richtest du oben unter „KI verbinden“ ein. ${MODEL_NOTE}</p>
    <div id="myai-model-role-fields"></div>
    <div class="myai-model-roles-actions">
      <button type="button" id="myai-model-roles-save">Speichern</button>
      <p id="myai-model-roles-status" class="small" role="status"></p>
    </div>
    <section id="myai-settings-personas">
      <h3>Persönlichkeiten</h3>
      <p class="small">Mit welchem Modell und welcher Stimme eine Persönlichkeit antwortet und was sie darf, legst du unter „Wissen und Verhalten“ fest.</p>
      <button type="button" id="myai-settings-personas-open">Persönlichkeiten öffnen</button>
    </section>`;
  card.append(details);
  const fields = details.querySelector('#myai-model-role-fields');
  const status = details.querySelector('#myai-model-roles-status');
  const save = details.querySelector('#myai-model-roles-save');
  const count = details.querySelector('#myai-model-roles-count');
  const controls = {};
  for (const [role, title, description] of ROLES) {
    const section = document.createElement('section'); section.dataset.modelRole = role;
    const heading = document.createElement('h3'); heading.textContent = title;
    const help = document.createElement('p'); help.className = 'small'; help.textContent = description;
    const provider = document.createElement('select'); provider.id = `myai-role-${role}-provider`;
    provider.setAttribute('aria-label', `${title}: Anbieter`);
    const choice = document.createElement('select'); choice.id = `myai-role-${role}-choice`;
    choice.setAttribute('aria-label', `${title}: Modell`);
    const model = document.createElement('input'); model.id = `myai-role-${role}-model`;
    model.setAttribute('aria-label', `${title}: Name des Modells`); model.placeholder = 'Name des Modells';
    model.maxLength = 120;
    const note = document.createElement('p'); note.className = 'small';
    const row = document.createElement('div'); row.className = 'myai-model-role-row';
    row.append(provider, choice, model);
    section.append(heading, help, row, note); fields.append(section);
    controls[role] = {provider, choice, model, note};
    choice.addEventListener('change', () => {
      model.hidden = choice.value !== OTHER;
      model.value = model.hidden ? choice.value : '';
      if (!model.hidden) model.focus();
    });
    if (role === 'mail') {
      // Easy to keep mail on this device, without touching the chat model.
      const label = document.createElement('label'); label.className = 'myai-rights-row';
      const box = document.createElement('input'); box.type = 'checkbox'; box.id = 'myai-mail-on-device';
      const text = document.createElement('span');
      text.textContent = 'Nur das Modell auf diesem Gerät (Ollama am PC, eingebautes Modell auf dem Handy). Mailinhalte verlassen das Gerät dann nicht.';
      label.append(box, text); section.append(label);
      controls[role].onDevice = box;
      box.addEventListener('change', () => { provider.disabled = choice.disabled = model.disabled = box.checked; });
    }
  }
  let providers = [];
  let imageApis = {};
  let skipToggle = false;

  // The line above the fold: which model does everything, and which tasks differ.
  const connectedOf = records => records.filter(record =>
    !record.text_only && (record.key_configured || (record.configured && !record.requires_api_key)));
  function summarize(roles, connected = []) {
    const own = Object.keys(TASK_NAMES).filter(role => roles?.[role]);
    count.textContent = own.length ? `${own.length === 1 ? 'Eine Aufgabe hat' : `${own.length} Aufgaben haben`} ein eigenes Modell` : '';
    const label = document.querySelector('#model-picker-label')?.title.trim() || '';
    const names = connected.map(record => record.label);
    // A connected provider is never described as missing: it only needs a chat model.
    // EI1: a readable name, the provider in brackets; the exact name stays in the model menu.
    const [providerName, modelId] = label.split(' · ');
    const chat = label.includes(' · ') ? `Gerade: ${modelDisplayName(modelId)} (${providerName}).`
      : names.length ? `${names.join(' und ')} ${names.length === 1 ? 'ist' : 'sind'} verbunden – wähle ein Chatmodell.`
      : 'Noch kein Chatmodell gewählt. Verbinde zuerst eine KI.';
    current.textContent = own.length ? `${chat} Eigenes Modell für: ${own.map(role => TASK_NAMES[role]).join(', ')}.` : chat;
    if (!label.includes(' · ') && names.length) {
      const choose = document.createElement('button');
      choose.type = 'button'; choose.className = 'myai-models-choose'; choose.textContent = 'Chatmodell wählen';
      choose.addEventListener('click', () => document.querySelector('#myai-settings-provider-open')?.click());
      current.append(' ', choose);
    }
  }
  async function refreshSummary() {
    try {
      const [roleResponse, providerResponse] = await Promise.all([
        fetch('/api/myai/assistant/model-roles', {cache: 'no-store'}), fetch('/api/myai/assistant/providers', {cache: 'no-store'})]);
      const records = providerResponse.ok ? (await providerResponse.json()).providers || [] : [];
      summarize(roleResponse.ok ? (await roleResponse.json()).roles : {},
        connectedOf(records));
    } catch { summarize({}); }
  }

  function updateModels(role) {
    const {provider, choice, model, note} = controls[role];
    const record = providers.find(item => item.provider === provider.value);
    const images = role === 'images';
    const names = record ? modelsOf(record, {images, hints: images && record.provider === 'together' ? TOGETHER_IMAGES : []}) : [];
    if (model.value && record && !names.includes(model.value)) names.unshift(model.value);
    choice.replaceChildren(...(model.value ? [] : [new Option('Modell auswählen', '')]), ...names.map(name => modelOption(name, name)),
      new Option('Anderer Name …', OTHER));
    choice.value = model.value;
    choice.disabled = model.disabled = !record;
    choice.hidden = !record;
    model.hidden = true;
    note.textContent = record?.text_only ? 'Läuft direkt auf diesem Handy, ohne Internet. Es schreibt und antwortet, bedient aber nichts.'
      : record ? ''
      : FOLLOW_CHAT.includes(role) ? 'Nimmt automatisch dein Chatmodell.'
      : role === 'main' ? 'Nimmt das Modell, das du am Eingabefeld wählst.'
      : role === 'upkeep' ? 'Aus: MyAI lernt nichts dazu; Projektblatt und „Über dich“ zeigen nur, was du selbst schreibst.'
      : 'Noch kein Bildmodell gewählt.';
  }
  async function load() {
    save.disabled = true; status.textContent = 'Wird geladen …';
    const [providerResponse, roleResponse] = await Promise.all([
      fetch('/api/myai/assistant/providers'), fetch('/api/myai/assistant/model-roles')]);
    if (!providerResponse.ok || !roleResponse.ok) throw new Error('Die Modelle konnten nicht geladen werden. Bitte Anmeldung prüfen.');
    providers = (await providerResponse.json()).providers || [];
    const data = await roleResponse.json();
    imageApis = data.image_apis || {};
    for (const [role, control] of Object.entries(controls)) {
      control.provider.replaceChildren();
      const empty = document.createElement('option'); empty.value = '';
      empty.textContent = FOLLOW_CHAT.includes(role) ? 'Chatmodell verwenden (Standard)'
        : role === 'images' ? 'Bildmodell auswählen' : role === 'upkeep' ? 'Aus (Standard)' : 'Modell vom Eingabefeld (Standard)';
      control.provider.append(empty);
      for (const record of providers.filter(item => item.available && (item.configured || item.has_saved_key)
          && (role !== 'images' || data.supported_image_providers.includes(item.provider))
          && (role === 'main' || !item.text_only))) {
        const option = document.createElement('option'); option.value = record.provider; option.textContent = record.label;
        control.provider.append(option);
      }
      const selected = data.roles[role];
      // Keep an unavailable selection visible; never silently replace a recipient.
      if (selected && ![...control.provider.options].some(item => item.value === selected.provider)) {
        const option = document.createElement('option'); option.value = selected.provider;
        option.textContent = selected.provider + ' (nicht verfügbar)'; control.provider.append(option);
      }
      control.provider.value = selected?.provider || '';
      control.model.value = selected?.model || '';
      updateModels(role);
      if (selected && !selected.ready) control.note.textContent = 'Dieses Modell ist nicht mehr verfügbar. Bitte den Anbieter prüfen und neu wählen.';
    }
    const onDevice = controls.mail?.onDevice;
    if (onDevice) {
      const response = await fetch('/api/myai/assistant/context/preferences/myai_mail_on_device', {cache:'no-store'});
      onDevice.checked = response.ok && (await response.json()).value === true;
      if (onDevice.checked) controls.mail.provider.disabled = controls.mail.choice.disabled = true;
      else controls.mail.provider.disabled = false;
    }
    summarize(data.roles, connectedOf(providers));
    status.textContent = '';
    save.disabled = false;
    details.dataset.loads = String(Number(details.dataset.loads || 0) + 1);
  }
  const reload = () => load().catch(error => { status.textContent = error.message; });
  for (const [role, control] of Object.entries(controls)) control.provider.addEventListener('change', () => {
    const record = providers.find(item => item.provider === control.provider.value);
    control.model.value = role === 'images' ? '' : record?.model || '';
    updateModels(role);
  });
  details.addEventListener('toggle', () => {
    if (details.open && !skipToggle) void reload();
    skipToggle = false;
  });
  document.querySelector('#settings-modal [data-settings-tab="ai"]')?.addEventListener('click', () => void refreshSummary());
  document.querySelector('#user-bar-settings')?.addEventListener('click', () => void refreshSummary());
  for (const name of ['myai:model-configuration-changed', 'myai:model-roles-changed']) {
    window.addEventListener(name, () => void refreshSummary());
  }
  void refreshSummary();
  // Connecting an image model from the chat leads here, unfolded at the image row.
  window.addEventListener('myai:configure-model-role', async event => {
    openSettings('ai');
    if (!details.open) { skipToggle = true; details.open = true; }
    await reload();
    const choice = event.detail;
    const control = controls[choice?.role];
    if (!control || ![...control.provider.options].some(item => item.value === choice.provider)) {
      status.textContent = 'Der Anbieter ist verbunden, kann hier aber noch keine Bilder erzeugen.';
      return;
    }
    control.provider.value = choice.provider; control.model.value = choice.model;
    updateModels(choice.role);
    control.provider.closest('section')?.scrollIntoView({block: 'center'});
    status.textContent = 'Bildmodell verbunden. Speichere es hier für Bilder; dein Chatmodell bleibt, wie es ist.';
  });
  save.addEventListener('click', async () => {
    save.disabled = true;
    try {
      const roles = {};
      const onDevice = controls.mail?.onDevice;
      if (onDevice) {
        const stored = await fetch('/api/myai/assistant/context/preferences/myai_mail_on_device', {method:'PUT',
          headers:{'Content-Type':'application/json'}, body:JSON.stringify({value:onDevice.checked})});
        if (!stored.ok) throw new Error('Die Mail-Auswahl konnte nicht gespeichert werden.');
      }
      for (const [role, control] of Object.entries(controls)) {
        const selectedProvider = providers.find(item => item.provider === control.provider.value);
        roles[role] = control.provider.value ? {provider:control.provider.value, model:control.model.value.trim(),
          base_url:selectedProvider?.base_url || '',
          ...(role === 'images' ? {api:imageApis[control.provider.value]} : {})} : null;
        if (roles[role] && !roles[role].model) throw new Error('Bitte für jede gewählte Aufgabe den Namen des Modells angeben.');
      }
      const response = await fetch('/api/myai/assistant/model-roles', {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({roles})});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Die Auswahl konnte nicht gespeichert werden.');
      status.textContent = 'Gespeichert. MyAI nutzt diese Auswahl bei den nächsten Aufträgen.';
      window.dispatchEvent(new CustomEvent('myai:model-roles-changed'));
    } catch (error) { status.textContent = error.message; }
    finally { save.disabled = false; }
  });
}
