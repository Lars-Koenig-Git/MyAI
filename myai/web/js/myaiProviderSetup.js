// Provider metadata comes from the public product profile; secrets exist only in
// the key field until they are POSTed to the existing server-side vault.

import { mountLocalModels } from './myaiLocalModels.js?v=20261222v20';
import { hasAccountDevices, missingKeyHint } from './myaiDevicePreview.js?v=20261223v51';
import { assistantName } from './myaiName.js?v=20261223v51';
import { providerLogo } from './providers.js?v=20261205v2';
import { learnChooser } from './myaiLearn.js?v=20261223v51';
import { areaGroups, serviceFacts, servicesOf } from './myaiServiceInfo.js?v=20261215v1';
import { secretField } from './myaiSecretField.js?v=20261223v52';

let profilePromise = null;
let modal = null;
let activeRequest = null;
let selectedProvider = null;
let connectedEndpoint = null;
let selectedModel = '';
let services = new Map();

const OPENROUTER_CREDITS = 'https://openrouter.ai/settings/credits';

async function assistantProviders() {
  const response = await fetch('/api/myai/assistant/providers', { credentials: 'same-origin' });
  if (!response.ok) throw new Error(await responseError(response));
  return (await response.json()).providers || [];
}

function asProvider(record) {
  return { ...record, id: record.provider, base_url: record.base_url || record.origin,
    key_placeholder: record.key_placeholder || 'Schlüssel',
    description: record.description || record.label };
}

function byId(id) {
  return document.getElementById(id);
}

function create(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

export function getMyAIProfile() {
  if (!profilePromise) {
    // Android updates can change local capabilities while keeping the same origin.
    profilePromise = fetch('/api/myai/profile', { credentials: 'same-origin', cache: 'no-store' })
      .then(response => {
        if (!response.ok) throw new Error(`MyAI profile unavailable (HTTP ${response.status})`);
        return response.json();
      })
      .then(profile => {
        if (profile?.id !== 'myai' || !Array.isArray(profile.model_providers)) {
          throw new Error('Invalid MyAI product profile');
        }
        services = servicesOf(profile.service_info);
        return profile;
      })
      .catch(error => {
        profilePromise = null;
        throw error;
      });
  }
  return profilePromise;
}

// A form shows its own message right under the button; otherwise the dialog footer does.
function setStatus(message, kind = '') {
  const near = byId('myai-provider-form-message');
  const footer = byId('myai-provider-status');
  for (const status of [near, footer]) {
    if (!status) continue;
    status.textContent = status === (near || footer) ? message || '' : '';
    status.dataset.kind = kind;
  }
}

function resetConnectionState() {
  if (activeRequest) activeRequest.abort();
  activeRequest = null;
  selectedProvider = null;
  connectedEndpoint = null;
  selectedModel = '';
}

function closeProviderSetup() {
  resetConnectionState();
  if (!modal) return;
  const key = byId('myai-provider-key');
  if (key) key.value = '';
  modal.classList.add('hidden');
  modal.setAttribute('aria-hidden', 'true');
  document.body.classList.remove('myai-provider-open');
  byId('message')?.focus();
}

function externalLink(className, text, href) {
  // A normal link: the browser opens a new tab, the Android app the system browser.
  const link = create('a', className, text);
  link.href = href;
  link.target = '_blank';
  link.rel = 'noopener noreferrer';
  return link;
}

// A label on another company's English page, quoted so the person finds it there.
function foreign(text) {
  const span = create('span', '', `„${text}“`);
  span.lang = 'en';
  return span;
}

function providerMark(provider) {
  const mark = create('span', 'myai-provider-mark');
  mark.dataset.provider = provider.id;
  mark.setAttribute('aria-hidden', 'true');
  // The existing logo set (fixed SVG strings); initials where there is none.
  const logo = providerLogo(provider.id);
  if (logo) { mark.innerHTML = logo; return mark; }
  mark.textContent = provider.label
    .split(/\s+/)
    .map(part => part[0])
    .join('')
    .slice(0, 2)
    .toUpperCase();
  return mark;
}

function providerGrid(providers, records) {
  const grid = create('div', 'myai-provider-grid');
  providers.forEach(provider => {
    const item = create('div', 'myai-provider-item');
    const button = create('button', 'myai-provider-card');
    button.type = 'button';
    button.dataset.providerId = provider.id;
    const copy = create('span', 'myai-provider-card-copy');
    copy.append(create('strong', '', provider.label), create('small', '', provider.description));
    const arrow = create('span', 'myai-provider-card-arrow', '→');
    arrow.setAttribute('aria-hidden', 'true');
    button.append(providerMark(provider), copy, arrow);
    button.addEventListener('click', () => provider.id === 'openrouter' ? renderOpenRouter(provider) : renderCredentialStep(provider));
    item.appendChild(button);
    const service = services.get(provider.id);
    if (service) item.appendChild(serviceFacts(service, provider.label));
    grid.appendChild(item);
  });
  markProviderStates(grid, records);
  return grid;
}

// A saved key (or a working server that needs none) counts as connected; the phone model is set up elsewhere.
function isConnected(record) {
  return Boolean(record && !record.text_only && (record.key_configured || (record.configured && !record.requires_api_key)));
}

function connectedText(record) {
  return record.model ? `Verbunden. Dein Modell: ${record.model}.` : 'Verbunden. Es fehlt noch ein Modell.';
}

// A plain note, not a recommendation and not a block: someone who already has an account for the same
// answers need not open a second one.
function existingAccountNote(provider, records) {
  if (records.some(item => item.provider === provider.id && isConnected(item))) return null;
  const names = records.filter(item => item.provider !== provider.id && isConnected(item))
    .map(item => item.label).sort((a, b) => a.localeCompare(b, 'de'));
  if (!names.length) return null;
  const note = create('p', 'myai-provider-existing', `Du hast schon ${new Intl.ListFormat('de', {type: 'conjunction'}).format(names)} verbunden, einer reicht.`);
  note.setAttribute('role', 'note');
  return note;
}

// Where the model decides (or the plan), the privacy sentence also stands where the model is chosen.
function modelPrivacyNote(provider) {
  const privacy = services.get(provider.id)?.datenschutz;
  if (privacy?.stufe !== 'haengt_ab') return null;
  const note = create('div', 'myai-provider-kind-note');
  note.append(create('strong', '', `Datenschutz hängt vom ${{modell: 'Modell', tarif: 'Tarif', server: 'Server'}[privacy.haengt_ab_von]} ab`), create('p', '', privacy.training));
  return note;
}

// Open the account guide only after an explicit choice.
async function renderOpenRouter(provider) {
  const body = byId('myai-provider-body');
  if (!body) return;
  const records = await assistantProviders().catch(error => { setStatus(error.message, 'error'); return []; });
  const saved = records.find(item => item.provider === provider.id) || null;
  if (saved) provider = {...provider, ...asProvider(saved)};
  const connected = Boolean(saved?.key_configured);
  const accountDevices = saved?.key_missing ? await hasAccountDevices() : false;
  body.replaceChildren();

  body.appendChild(backButton(async () => renderStart(await getMyAIProfile())));
  const guide = create('section', 'myai-provider-guide');
  guide.dataset.providerId = provider.id;
  const head = create('div', 'myai-provider-guide-head');
  head.append(providerMark(provider), create('h4', '', provider.label));
  guide.appendChild(head);
  const existing = existingAccountNote(provider, records);
  if (existing) guide.appendChild(existing);
  const facts = services.get(provider.id);
  if (facts) guide.appendChild(serviceFacts(facts, provider.label));

  let connectedLine = null;
  if (connected) {
    connectedLine = guide.appendChild(create('p', 'myai-provider-connected', connectedText(saved)));
  } else {
    if (saved?.key_missing) {
      const hint = create('p', 'myai-provider-key-missing-hint', missingKeyHint(provider.label, accountDevices));
      hint.setAttribute('role', 'note');
      guide.appendChild(hint);
    }
    const steps = create('ol', 'myai-provider-steps');
    const account = create('li');
    account.append(create('strong', '', 'Konto anlegen. '),
      'Die Seite öffnet sich im Browser. Melde dich dort an, zum Beispiel mit Google oder deiner E-Mail.',
      externalLink('myai-provider-signup', 'Bei OpenRouter anmelden ↗', provider.key_url));
    const key = create('li');
    key.append(create('strong', '', 'Schlüssel erstellen. '), 'Auf der Seite mit deinen Schlüsseln auf ', foreign('Create'),
      ' tippen, als Namen „MyAI“ eingeben und den Schlüssel kopieren. Er beginnt mit sk-or-.');
    const paste = create('li');
    paste.append(create('strong', '', 'Hier einfügen. '), 'Füge den Schlüssel unten ein und tippe auf „Prüfen und weiter“.');
    steps.append(account, key, paste);
    guide.appendChild(steps);
  }

  const form = create('form', 'myai-provider-key-form');
  const label = create('label', '', connected ? 'Neuer Schlüssel (nur zum Ersetzen)' : 'Dein Schlüssel von OpenRouter');
  label.htmlFor = 'myai-provider-key';
  const input = create('input');
  input.id = 'myai-provider-key';
  secretField(input);
  input.placeholder = connected ? 'Leer lassen, um den gespeicherten zu behalten' : provider.key_placeholder;
  const message = create('p', 'myai-provider-form-message');
  message.id = 'myai-provider-form-message';
  message.setAttribute('role', 'status');
  message.setAttribute('aria-live', 'polite');
  const actions = create('div', 'myai-provider-form-actions');
  const submit = create('button', 'myai-provider-primary', connected ? 'Modell wählen' : 'Prüfen und weiter');
  submit.type = 'submit';
  actions.appendChild(submit);
  const keyFields = create('div', 'myai-provider-key-fields');
  keyFields.append(label, input);
  keyFields.hidden = connected;
  let change = null;
  if (connected) {
    change = create('button', 'myai-provider-secondary', 'Schlüssel ändern');
    change.type = 'button';
    change.addEventListener('click', () => { keyFields.hidden = false; change.hidden = true; input.focus(); });
    followKeyInput(input, submit);
    actions.appendChild(change);
    actions.appendChild(externalLink('myai-provider-secondary', 'Guthaben ansehen ↗', OPENROUTER_CREDITS));
    const remove = create('button', 'myai-provider-secondary', 'Verbindung trennen');
    remove.type = 'button';
    remove.addEventListener('click', async () => {
      remove.disabled = true;
      try {
        await removeProvider(provider);
        renderStart(await getMyAIProfile());
      } catch (error) { setStatus(error.message, 'error'); remove.disabled = false; }
    });
    actions.appendChild(remove);
  }
  const privacy = create('small', 'myai-provider-form-note',
    `Beim Prüfen geht nur der Schlüssel an OpenRouter, keine Gespräche. ${assistantName()} speichert ihn verschlüsselt.`);
  form.append(keyFields, actions, message, privacy);
  form.addEventListener('submit', event => {
    event.preventDefault();
    // A hidden field (filled by a password manager, for example) never replaces the saved key.
    connectProvider(provider, keyFields.hidden ? '' : input.value, submit,
      {onKeyRejected: result => handleKeyRejected(result, {connected, line: connectedLine, keyFields, change, input, submit,
        label, placeholder: provider.key_placeholder})});
  });
  guide.appendChild(form);
  body.appendChild(guide);
  setStatus('');
}

// The connected providers, each with its model, „Modell wählen“ and „Schlüssel ändern“.
function savedList(providers) {
  const list = create('section', 'myai-provider-saved');
  list.setAttribute('aria-label', 'Verbundene Anbieter');
  for (const provider of providers) {
    const row = create('div', 'myai-provider-saved-row');
    row.dataset.providerId = provider.id;
    const copy = create('div', 'myai-provider-saved-copy');
    copy.append(create('strong', '', provider.label), create('p', 'myai-provider-connected', connectedText(provider)));
    const actions = create('div', 'myai-provider-form-actions');
    const choose = create('button', 'myai-provider-primary', 'Modell wählen');
    choose.type = 'button';
    choose.addEventListener('click', () => renderCredentialStep(provider, {loadModels: true}));
    actions.appendChild(choose);
    if (provider.requires_api_key) {
      const change = create('button', 'myai-provider-secondary', 'Schlüssel ändern');
      change.type = 'button';
      change.addEventListener('click', () => renderCredentialStep(provider, {changeKey: true}));
      actions.appendChild(change);
    }
    row.append(providerMark(provider), copy, actions);
    const facts = services.get(provider.id);
    if (facts) row.appendChild(serviceFacts(facts, provider.label));
    list.appendChild(row);
  }
  return list;
}

// Vor der Liste: was man braucht, in einem Satz; die Erklärung steht hinter „?“.
function startNotice(sentence) {
  const line = create('p', 'myai-provider-need', 'Du brauchst ein Konto bei einem dieser Dienste. ');
  const help = create('button', 'myai-provider-help', '?');
  help.type = 'button';
  help.setAttribute('aria-expanded', 'false');
  help.setAttribute('aria-label', 'Kurz erklärt: ein Konto bei einem Dienst');
  const hint = create('p', 'myai-provider-hint', `${sentence} Dort legst du ein Konto an und kopierst von dort einen Schlüssel hierher. Was es kostet und was mit deinen Eingaben geschieht, steht bei jedem Dienst. Ein Modell auf deinem eigenen Gerät (unten) braucht kein Konto.`.trim());
  hint.id = 'myai-provider-hint';
  hint.hidden = true;
  help.setAttribute('aria-controls', hint.id);
  help.addEventListener('click', () => {
    hint.hidden = !hint.hidden;
    help.setAttribute('aria-expanded', String(!hint.hidden));
  });
  line.append(help);
  return [line, hint];
}

async function renderStart(profile) {
  const body = byId('myai-provider-body');
  if (!body) return;
  let records = [];
  try { records = await assistantProviders(); } catch (error) { setStatus(error.message, 'error'); }
  const byName = (a, b) => a.label.localeCompare(b.label, 'de');
  const providers = new Map(profile.model_providers.map(item => [item.id, item]));
  for (const record of records) {
    if (!record.text_only && !providers.has(record.provider)) providers.set(record.provider, asProvider(record));
  }
  const saved = records.filter(isConnected).map(asProvider).sort(byName);
  const intro = create('div', 'myai-provider-intro');
  const area = areaGroups(profile.service_info, 'ki');
  if (saved.length) intro.append(create('h3', '', 'Deine KI-Anbieter'), create('p', '', area.sentence));
  else intro.append(...startNotice(area.sentence));
  body.replaceChildren(intro);
  if (saved.length) body.appendChild(savedList(saved));
  // Each group of the facts file, its cards in alphabetical order; what has no facts stands last.
  const all = [...providers.values()].sort(byName);
  const placed = new Set();
  for (const group of area.groups) {
    const members = all.filter(item => services.get(item.id)?.gruppe === group.id);
    if (!members.length) continue;
    members.forEach(item => placed.add(item.id));
    const heading = create('div', 'myai-provider-group');
    heading.append(create('strong', '', group.titel), create('small', '', group.satz));
    body.append(heading, providerGrid(members, records));
  }
  const rest = all.filter(item => !placed.has(item.id));
  if (rest.length) body.appendChild(providerGrid(rest, records));
  mountLocalModels(body);
  if (records.length) setStatus('');
}

// Each card says whether it is connected; U6: or set up on a paired device without its key.
function markProviderStates(grid, records) {
  for (const record of records) {
    const copy = grid.querySelector(`[data-provider-id="${CSS.escape(record.provider)}"] .myai-provider-card-copy`);
    if (!copy || copy.querySelector('.myai-provider-key-missing, .myai-provider-card-connected')) continue;
    if (record.key_missing) copy.append(create('small', 'myai-provider-key-missing', 'Eingerichtet, Schlüssel fehlt'));
    else if (isConnected(record)) copy.append(create('small', 'myai-provider-card-connected', 'Verbunden'));
  }
}

function backButton(onClick) {
  const button = create('button', 'myai-provider-back', '← Zurück');
  button.type = 'button';
  button.addEventListener('click', () => {
    // Leaving stops a model list that is still loading, so it cannot open a later page.
    if (activeRequest) activeRequest.abort();
    activeRequest = null;
    onClick();
  });
  return button;
}

const KEY_REJECTED = 'Der Schlüssel wird nicht mehr angenommen.';
const CHECK_NEW_KEY = 'Neuen Schlüssel prüfen';

// The provider refused a key (401/403). A saved key of a connected provider: no „Verbunden“, the key
// field opens for a new one. A first key: say so plainly under the button.
function handleKeyRejected({savedKey, message}, {connected, line, keyFields, change, input, submit, label, placeholder,
  hide = [], show = []}) {
  if (!connected) {
    setStatus(`Der Schlüssel wurde nicht angenommen. ${message}`, 'error');
    return;
  }
  if (!savedKey) return;  // A mistyped new key: the saved one stays and the message says so.
  line.textContent = KEY_REJECTED;
  line.className = 'myai-provider-key-rejected';
  for (const node of hide) node.hidden = true;
  for (const node of show) node.hidden = false;
  keyFields.hidden = false;
  if (change) change.hidden = true;
  label.textContent = 'Neuer Schlüssel';
  input.placeholder = placeholder;
  input.required = true;
  submit.textContent = CHECK_NEW_KEY;
  submit.dataset.keyRejected = '1';
  input.focus();
}

// Connected: the button says what it does, „Modell wählen“ or checking a newly typed key.
function followKeyInput(input, submit) {
  input.addEventListener('input', () => {
    submit.textContent = input.value.trim() || submit.dataset.keyRejected ? CHECK_NEW_KEY : 'Modell wählen';
  });
}

async function responseError(response) {
  try {
    const payload = await response.json();
    return String(payload.detail || payload.message || `HTTP ${response.status}`);
  } catch (_) {
    return `Verbindung fehlgeschlagen (HTTP ${response.status})`;
  }
}

async function connectProvider(provider, key, connectButton, {onKeyRejected} = {}) {
  if (provider.requires_api_key && !provider.key_configured && !key.trim()) {
    setStatus('Füge zuerst deinen Schlüssel ein.', 'error');
    byId('myai-provider-key')?.focus();
    return;
  }

  connectButton.disabled = true;
  setStatus(`Prüfe den Schlüssel bei ${provider.label} …`, 'loading');
  activeRequest = new AbortController();
  try {
    const payload = {provider: provider.id, approved: true};
    if (key.trim()) payload.api_key = key.trim();
    const url = byId('myai-provider-base-url')?.value?.trim();
    if (url) payload.base_url = url;
    const response = await fetch('/api/myai/assistant/providers/models', {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(payload), signal: activeRequest.signal,
    }).catch(error => {
      if (error.name === 'AbortError') throw error;
      throw new Error('MyAI auf diesem Gerät antwortet nicht. Lade die Seite neu und versuche es noch einmal.');
    });
    if (!response.ok) {
      const error = new Error(await responseError(response));
      error.keyRejected = response.headers.get('X-MyAI-Key-Rejected') === '1';
      throw error;
    }
    const data = await response.json();
    byId('myai-provider-key').value = '';
    connectedEndpoint = {id: provider.id, provider: provider.id, name: provider.label,
      url: data.base_url || url || provider.base_url, models: data.models || []};
    if (data.choices && 'suggested' in data.choices) renderSuggestedStep(provider, connectedEndpoint, data.choices);
    else if (data.choices) renderChoiceStep(provider, connectedEndpoint, data.choices, data.account || {});
    else renderModelStep(provider, connectedEndpoint);
  } catch (error) {
    if (error.name !== 'AbortError') {
      setStatus(error.message || 'Modellliste konnte nicht geladen werden.', 'error');
      // Only the saved key counts as „nicht mehr angenommen“; a mistyped new one leaves it untouched.
      if (error.keyRejected) onKeyRejected?.({savedKey: !key.trim(), message: error.message});
    }
    connectButton.disabled = false;
  } finally { activeRequest = null; }
}

async function removeProvider(provider) {
  const response = await fetch(`/api/myai/assistant/providers/${encodeURIComponent(provider.id)}`, {method: 'DELETE', credentials: 'same-origin'});
  if (!response.ok) throw new Error(await responseError(response));
  window.dispatchEvent(new CustomEvent('myai:model-configuration-changed'));
}

async function renderCredentialStep(provider, {changeKey = false, loadModels = false} = {}) {
  let saved = null;
  let records = [];
  try { records = await assistantProviders(); saved = records.find(item => item.provider === provider.id); }
  catch (error) { setStatus(error.message, 'error'); return; }
  if (saved) provider = {...provider, ...asProvider(saved)};
  const accountDevices = saved?.key_missing ? await hasAccountDevices() : false;
  selectedProvider = provider;
  const body = byId('myai-provider-body');
  if (!body) return;
  body.replaceChildren();
  const connected = isConnected(saved);
  body.appendChild(backButton(async () => renderStart(await getMyAIProfile())));

  const heading = create('div', 'myai-provider-step-heading');
  heading.append(providerMark(provider));
  const headingCopy = create('div');
  const connectedLine = connected
    ? create('p', 'myai-provider-connected', connectedText(saved))
    : create('p', '', 'Dein Schlüssel geht direkt an MyAI auf diesem Gerät und wird nie im Browser gespeichert.');
  headingCopy.append(create('h3', '', connected ? provider.label : `${provider.label} verbinden`), connectedLine);
  const savedNote = create('p', 'myai-provider-saved-note',
    'Dein Schlüssel ist auf diesem Gerät gespeichert. Du musst ihn nicht noch einmal eingeben.');
  if (connected && provider.requires_api_key) headingCopy.appendChild(savedNote);
  heading.appendChild(headingCopy);
  body.appendChild(heading);
  const existing = existingAccountNote(provider, records);
  if (existing) body.appendChild(existing);
  const facts = services.get(provider.id);
  if (facts) body.appendChild(serviceFacts(facts, provider.label));

  const disclosure = create('div', 'myai-provider-disclosure');
  disclosure.append(
    create('strong', '', 'Bevor du verbindest'),
    create(
      'p',
      '',
      `Schreibst du mit diesem Modell, schickt MyAI deine Nachricht und nur den Zusammenhang, den du für diese Antwort gewählt hast, an ${provider.label}. Die Antwort entsteht in der Cloud von ${provider.label} über dein eigenes Konto dort. MyAI speichert den Schlüssel verschlüsselt; für Daten, die der Anbieter bekommt, gelten seine Regeln zum Speichern und Löschen. Das Verbinden holt keine anderen Kontodaten und erlaubt keine Mails, Termine, Veröffentlichungen, Löschungen oder anderen Aktionen.`,
    ),
  );
  // Connected: agreed to when the key was saved; it shows again as soon as the key or the address changes.
  disclosure.hidden = connected;
  body.appendChild(disclosure);
  if (saved?.key_missing) {
    const hint = create('p', 'myai-provider-key-missing-hint', missingKeyHint(provider.label, accountDevices));
    hint.setAttribute('role', 'note');
    body.appendChild(hint);
  }

  const form = create('form', 'myai-provider-key-form');
  const label = create('label', '', saved?.key_configured ? 'Neuer Schlüssel (nur zum Ersetzen)' : 'Schlüssel');
  label.htmlFor = 'myai-provider-key';
  const input = create('input');
  input.id = 'myai-provider-key';
  secretField(input);
  input.required = Boolean(provider.requires_api_key && !saved?.key_configured);
  input.placeholder = saved?.key_configured ? 'Leer lassen, um den gespeicherten zu behalten' : provider.key_placeholder;
  input.setAttribute('aria-describedby', 'myai-provider-key-help');

  const help = create('div', 'myai-provider-key-help');
  help.id = 'myai-provider-key-help';
  if (provider.key_url) {
    help.append('Noch kein Schlüssel? ');
    const keyLink = create('a', '', `${provider.label} öffnen`);
    keyLink.href = provider.key_url;
    keyLink.target = '_blank';
    keyLink.rel = 'noreferrer noopener';
    help.appendChild(keyLink);
  } else {
    help.textContent = provider.requires_api_key ? 'Verwende den Schlüssel deines Anbieter-Kontos.' : 'Ein Schlüssel ist für diesen Server optional.';
  }

  if (provider.id === 'custom' || provider.id === 'local') {
    const urlLabel = create('label', '', 'Adresse des Servers');
    urlLabel.htmlFor = 'myai-provider-base-url';
    const urlInput = create('input');
    urlInput.id = 'myai-provider-base-url';
    urlInput.type = 'url';
    urlInput.required = true;
    urlInput.value = saved?.base_url || (provider.id === 'local' ? 'http://127.0.0.1:11434' : '');
    urlInput.placeholder = provider.id === 'local' ? 'http://127.0.0.1:11434' : 'https://dein-anbieter.example/v1';
    urlInput.addEventListener('input', () => { disclosure.hidden = false; });
    form.append(urlLabel, urlInput);
  }

  const connectButton = create('button', 'myai-provider-primary', connected ? 'Modell wählen' : 'Verbinden und Modelle suchen');
  connectButton.type = 'submit';
  // Connected: the saved key is used; a new one is typed only after „Schlüssel ändern“.
  const keyFields = create('div', 'myai-provider-key-fields');
  keyFields.append(label, input, help);
  keyFields.hidden = connected && provider.requires_api_key && !changeKey;
  if (!keyFields.hidden) disclosure.hidden = false;
  form.append(keyFields);
  // A hidden field (filled by a password manager, for example) never replaces the saved key.
  const typedKey = () => (keyFields.hidden ? '' : input.value.trim());
  let change = null;
  const rejected = result => handleKeyRejected(result, {connected, line: connectedLine, keyFields, change, input,
    submit: connectButton, label, placeholder: provider.key_placeholder, hide: [savedNote], show: [disclosure]});
  if (connected && provider.requires_api_key) {
    change = create('button', '', 'Schlüssel ändern');
    change.type = 'button';
    change.hidden = !keyFields.hidden;
    change.addEventListener('click', () => {
      keyFields.hidden = false;
      disclosure.hidden = false;
      change.hidden = true;
      input.focus();
    });
    followKeyInput(input, connectButton);
    form.append(connectButton, change);
  } else {
    form.append(connectButton);
  }
  // Errors show right under the button, where the person is looking.
  const message = create('p', 'myai-provider-form-message');
  message.id = 'myai-provider-form-message';
  message.setAttribute('role', 'status');
  message.setAttribute('aria-live', 'polite');
  form.append(message);
  disclosure.querySelector('p').textContent = `„${connected ? CHECK_NEW_KEY : 'Verbinden und Modelle suchen'}“ sendet deinen Schlüssel ausschließlich zur Modelllisten-Abfrage an ${provider.label}; gespeichert wird er erst, wenn ${provider.label} ihn annimmt. Keine Gesprächsinhalte werden dabei gesendet. „Modellname selbst eintippen“ speichert nur lokal. Mit „Senden“ gehen deine Nachricht, der Gesprächsverlauf und die für deine Anfrage verwendeten Notizen, Aufgaben oder Termine an den ausgewählten Anbieter. Es gibt keine Rückfrage bei jeder Nachricht. Die Speicherbedingungen des Anbieters gelten weiterhin.`;
  const manual = create('button', '', 'Modellname selbst eintippen');
  manual.type = 'button';
  manual.addEventListener('click', async () => {
    if (typedKey() && saved?.key_configured) {
      // A new key replaces the saved one only after the provider accepted it.
      setStatus('Einen neuen Schlüssel prüft MyAI zuerst: Tippe auf „Neuen Schlüssel prüfen“.', 'error');
      return;
    }
    manual.disabled = true;
    try {
      const payload = {provider: provider.id};
      if (typedKey()) payload.api_key = typedKey();
      const url = byId('myai-provider-base-url')?.value?.trim();
      if (url) payload.base_url = url;
      const response = await fetch('/api/myai/assistant/providers', {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(payload),
      });
      if (!response.ok) throw new Error(await responseError(response));
      const stored = await response.json();
      input.value = '';
      renderModelStep(provider, {id: provider.id, provider: provider.id, name: provider.label,
        url: stored.base_url || url || provider.base_url, models: saved?.models || []});
    } catch (error) { setStatus(error.message, 'error'); manual.disabled = false; }
  });
  form.append(manual);
  if (saved?.key_configured || saved?.configured) {
    const remove = create('button', '', 'Verbindung trennen');
    remove.type = 'button';
    remove.addEventListener('click', async () => {
      remove.disabled = true;
      try {
        await removeProvider(provider);
        renderCredentialStep(provider);
      } catch (error) { setStatus(error.message, 'error'); remove.disabled = false; }
    });
    form.append(remove);
  }
  form.addEventListener('submit', event => {
    event.preventDefault();
    connectProvider(provider, typedKey(), connectButton, {onKeyRejected: rejected});
  });
  body.appendChild(form);
  setStatus('');
  if (connected && loadModels) connectProvider(provider, '', connectButton, {onKeyRejected: rejected});
  else if (!keyFields.hidden) window.setTimeout(() => input.focus(), 0);
}

// After a checked OpenRouter key: free or paid models, each with one suggestion from the list.
function renderChoiceStep(provider, endpoint, choices, account) {
  const body = byId('myai-provider-body');
  if (!body) return;
  body.replaceChildren();
  body.appendChild(backButton(async () => renderStart(await getMyAIProfile())));
  const names = choices.names || {};
  const nameOf = model => names[model] || model;
  const heading = create('div', 'myai-provider-intro');
  heading.append(
    create('h3', '', 'Der Schlüssel passt. Welches Modell soll antworten?'),
    create('p', '', 'Du kannst das später jederzeit oben im Eingabefeld ändern.'),
  );
  body.appendChild(heading);

  const tabs = create('div', 'myai-provider-kinds');
  tabs.setAttribute('role', 'tablist');
  tabs.setAttribute('aria-label', 'Art der Modelle');
  const panel = create('div', 'myai-provider-kind-panel');
  panel.setAttribute('role', 'tabpanel');
  const footer = create('div', 'myai-provider-model-footer');
  const useButton = create('button', 'myai-provider-primary', 'Modell nehmen');
  useButton.type = 'button';
  useButton.addEventListener('click', () => saveSelectedModel(provider, endpoint, useButton));
  footer.append(create('span', '', `Wenn du schreibst, gehen deine Nachricht und der Zusammenhang, den ${assistantName()} dafür nutzt, über ${provider.label} an das gewählte Modell.`), useButton);
  const kinds = [['free', 'Kostenlose Modelle'], ['paid', 'Bezahlte Modelle']];
  const buttons = kinds.map(([kind, text]) => {
    const button = create('button', 'myai-provider-kind', text);
    button.type = 'button';
    button.dataset.modelKind = kind;
    button.setAttribute('role', 'tab');
    button.addEventListener('click', () => show(kind));
    return button;
  });
  tabs.append(...buttons);
  body.append(tabs, panel, footer);

  function choose(model) {
    selectedModel = model || '';
    useButton.disabled = !selectedModel;
    useButton.textContent = selectedModel ? `Mit ${nameOf(selectedModel)} loslegen` : 'Erst ein Modell wählen';
    panel.querySelectorAll('[data-model]').forEach(row => {
      row.classList.toggle('active', row.dataset.model === selectedModel);
      row.setAttribute('aria-pressed', String(row.dataset.model === selectedModel));
    });
  }

  function modelButton(model, className, exact = true) {
    const button = create('button', className);
    button.type = 'button';
    button.dataset.model = model;
    button.append(create('strong', '', nameOf(model)));
    if (exact) button.append(create('small', '', model));
    button.addEventListener('click', () => choose(model));
    return button;
  }

  function show(kind) {
    buttons.forEach(button => button.setAttribute('aria-selected', String(button.dataset.modelKind === kind)));
    panel.dataset.modelKind = kind;
    panel.replaceChildren();
    const note = create('div', 'myai-provider-kind-note');
    if (kind === 'free') {
      note.append(
        create('strong', '', 'Kostenlos, aber nicht privat'),
        create('p', '', 'Die Anbieter hinter kostenlosen Modellen können deine Eingaben speichern oder damit ihre KI trainieren. Ob dich das stört, entscheidest du. Ohne Guthaben gehen bis zu 50 Anfragen am Tag, mit mindestens 10 $ Guthaben 1000.'),
      );
    } else {
      note.append(
        create('strong', '', 'Bezahlt mit deinem Guthaben'),
        create('p', '', `Jede Antwort kostet einen kleinen Betrag von deinem Guthaben bei ${provider.label}; ein Abo gibt es nicht. Was mit deinen Eingaben geschieht, regelt jeder Anbieter selbst.`),
      );
      const empty = account.free_tier || (typeof account.limit_remaining === 'number' && account.limit_remaining <= 0);
      if (empty) {
        const warning = create('p', 'myai-provider-credit-warning', account.free_tier
          ? `Du hast bei ${provider.label} noch kein Guthaben. Bezahlte Modelle antworten erst, wenn du welches aufgeladen hast. `
          : 'Das Ausgabenlimit dieses Schlüssels ist erreicht. ');
        warning.setAttribute('role', 'note');
        warning.appendChild(externalLink('', 'Guthaben aufladen ↗', OPENROUTER_CREDITS));
        note.appendChild(warning);
      }
    }
    panel.appendChild(note);

    const models = choices[kind] || [];
    const recommended = choices.recommended?.[kind];
    if (!models.length) {
      panel.appendChild(create('p', 'myai-provider-empty', kind === 'free'
        ? `${provider.label} bietet gerade keine kostenlosen Modelle an.` : `${provider.label} meldet gerade keine bezahlten Modelle.`));
      choose('');
      return;
    }
    if (recommended) {
      const pick = create('div', 'myai-provider-recommended');
      pick.append(create('span', 'myai-provider-badge', 'Empfohlen für den Anfang'), modelButton(recommended, 'myai-provider-pick', false));
      panel.appendChild(pick);
    }
    const others = create('details', 'myai-provider-others');
    others.open = !recommended;
    others.appendChild(create('summary', '', `Anderes Modell wählen (${models.length})`));
    const search = create('input', 'myai-provider-model-search');
    search.type = 'search';
    search.placeholder = 'Modelle suchen …';
    search.autocomplete = 'off';
    search.setAttribute('aria-label', 'Modelle suchen');
    const list = create('div', 'myai-provider-model-list');
    const renderRows = () => {
      const query = search.value.trim().toLowerCase();
      const matches = models.filter(model => !query || `${model} ${nameOf(model)}`.toLowerCase().includes(query));
      list.replaceChildren(...matches.slice(0, 100).map(model => modelButton(model, 'myai-provider-model-row')));
      if (!matches.length) list.appendChild(create('div', 'myai-provider-empty', 'Kein Modell passt zur Suche.'));
      if (matches.length > 100) list.appendChild(create('div', 'myai-provider-more', `${matches.length - 100} weitere – such genauer, um sie zu finden.`));
      choose(selectedModel);
    };
    search.addEventListener('input', renderRows);
    others.append(search, list);
    panel.appendChild(others);
    renderRows();
    choose(models.includes(selectedModel) ? selectedModel : recommended || '');
  }

  const paidFirst = !account.free_tier && choices.recommended?.paid;
  show(paidFirst || !(choices.free || []).length ? 'paid' : 'free');
  setStatus('');
}

const PRICE = new Intl.NumberFormat('de-DE', {minimumFractionDigits: 2, maximumFractionDigits: 3});

// List prices as the provider states them (US dollars per million word pieces), never estimated.
function priceText(pair) {
  if (!Array.isArray(pair) || pair.length !== 2) return '';
  return `${PRICE.format(pair[0])} $ für deine Fragen, ${PRICE.format(pair[1])} $ für die Antworten – je Million Wortteile`;
}

// Together AI: one checked model up front, every other chat model below.
function renderSuggestedStep(provider, endpoint, choices) {
  const body = byId('myai-provider-body');
  if (!body) return;
  body.replaceChildren();
  selectedModel = '';
  body.appendChild(backButton(() => renderCredentialStep(provider)));
  const names = choices.names || {};
  const prices = choices.prices || {};
  const models = choices.all || [];
  const suggested = models.includes(choices.suggested) ? choices.suggested : '';
  const nameOf = model => names[model] || model;
  const heading = create('div', 'myai-provider-intro');
  heading.append(
    create('h3', '', 'Der Schlüssel passt. Welches Modell soll antworten?'),
    create('p', '', 'Du kannst das später jederzeit oben im Eingabefeld ändern.'),
  );
  body.appendChild(heading);
  const panel = create('div', 'myai-provider-kind-panel');
  const note = create('div', 'myai-provider-kind-note');
  note.append(
    create('strong', '', 'Bezahlt mit deinem Guthaben'),
    create('p', '', `Jede Antwort kostet einen kleinen Betrag von deinem Guthaben bei ${provider.label}; ein Abo gibt es nicht. Die Preise nennt ${provider.label} in seiner Modellliste.`),
  );
  panel.appendChild(note);
  const footer = create('div', 'myai-provider-model-footer');
  const useButton = create('button', 'myai-provider-primary', 'Modell nehmen');
  useButton.type = 'button';
  useButton.addEventListener('click', () => saveSelectedModel(provider, endpoint, useButton));
  footer.append(create('span', '', `Wenn du schreibst, gehen deine Nachricht und der Zusammenhang, den ${assistantName()} dafür nutzt, über ${provider.label} an das gewählte Modell.`), useButton);

  function choose(model) {
    selectedModel = model || '';
    useButton.disabled = !selectedModel;
    useButton.textContent = selectedModel ? `Mit ${nameOf(selectedModel)} loslegen` : 'Erst ein Modell wählen';
    body.querySelectorAll('[data-model]').forEach(row => {
      row.classList.toggle('active', row.dataset.model === selectedModel);
      row.setAttribute('aria-pressed', String(row.dataset.model === selectedModel));
    });
  }

  function modelButton(model, className) {
    const button = create('button', className);
    button.type = 'button';
    button.dataset.model = model;
    button.append(create('strong', '', nameOf(model)));
    const price = priceText(prices[model]);
    if (price) button.append(create('span', 'myai-provider-price', price));
    button.append(create('small', '', model));
    button.addEventListener('click', () => choose(model));
    return button;
  }

  if (suggested) {
    const pick = create('div', 'myai-provider-recommended');
    pick.append(create('span', 'myai-provider-badge', 'Empfohlen'), modelButton(suggested, 'myai-provider-pick'));
    panel.appendChild(pick);
  }
  const others = create('details', 'myai-provider-others');
  others.open = !suggested;
  others.appendChild(create('summary', '', `Alle Modelle (${models.length})`));
  const search = create('input', 'myai-provider-model-search');
  search.type = 'search';
  search.placeholder = 'Modelle suchen …';
  search.autocomplete = 'off';
  search.setAttribute('aria-label', 'Modelle suchen');
  const list = create('div', 'myai-provider-model-list');
  const renderRows = () => {
    const query = search.value.trim().toLowerCase();
    const matches = models.filter(model => !query || `${model} ${nameOf(model)}`.toLowerCase().includes(query));
    list.replaceChildren(...matches.slice(0, 100).map(model => modelButton(model, 'myai-provider-model-row')));
    if (!matches.length) list.appendChild(create('div', 'myai-provider-empty', 'Kein Modell passt zur Suche.'));
    if (matches.length > 100) list.appendChild(create('div', 'myai-provider-more', `${matches.length - 100} weitere – such genauer, um sie zu finden.`));
    choose(selectedModel);
  };
  search.addEventListener('input', renderRows);
  others.append(search, list);
  panel.appendChild(others);
  if (!models.length) panel.appendChild(create('p', 'myai-provider-empty', `${provider.label} meldet gerade keine Chatmodelle.`));
  body.append(panel, footer);
  renderRows();
  choose(suggested);
  setStatus('');
}

function renderModelStep(provider, endpoint) {
  const body = byId('myai-provider-body');
  if (!body) return;
  body.replaceChildren();
  selectedModel = '';
  body.appendChild(backButton(() => renderCredentialStep(provider)));

  const heading = create('div', 'myai-provider-intro');
  heading.append(
    create('h3', '', `Modell von ${provider.label} wählen`),
    create('p', '', 'Dieses Modell gilt für neue Chats. Du kannst es jederzeit oben im Eingabefeld wechseln.'),
  );
  body.appendChild(heading);
  const privacyNote = modelPrivacyNote(provider);
  if (privacyNote) body.appendChild(privacyNote);

  const search = create('input', 'myai-provider-model-search');
  search.type = 'search';
  search.placeholder = 'Modelle suchen …';
  search.autocomplete = 'off';
  search.setAttribute('aria-label', 'Modelle des Anbieters suchen');
  body.appendChild(search);

  const list = create('div', 'myai-provider-model-list');
  body.appendChild(list);
  const footer = create('div', 'myai-provider-model-footer');
  const count = create('span', '', `${endpoint.models.length} Modelle verfügbar`);
  const useButton = create('button', 'myai-provider-primary', 'Dieses Modell nehmen');
  useButton.type = 'button';
  useButton.disabled = true;
  useButton.addEventListener('click', () => saveSelectedModel(provider, endpoint, useButton));
  footer.append(count, useButton);
  body.appendChild(footer);

  const label = create('label', '', 'Oder exakten Modellnamen eingeben');
  const manual = create('input');
  manual.id = 'myai-provider-manual-model';
  manual.autocomplete = 'off';
  manual.placeholder = 'Modell-ID des Anbieters';
  manual.addEventListener('input', () => { selectedModel = manual.value.trim(); useButton.disabled = !selectedModel; });
  label.append(manual);
  body.insertBefore(label, footer);

  function renderRows() {
    const query = search.value.trim().toLowerCase();
    const matches = endpoint.models.filter(model => !query || model.toLowerCase().includes(query));
    list.replaceChildren();
    matches.slice(0, 100).forEach(model => {
      const button = create('button', 'myai-provider-model-row', model);
      button.type = 'button';
      button.title = model;
      button.classList.toggle('active', selectedModel === model);
      button.addEventListener('click', () => {
        selectedModel = model;
        list.querySelectorAll('.myai-provider-model-row').forEach(row => row.classList.toggle('active', row === button));
        useButton.disabled = false;
      });
      list.appendChild(button);
    });
    if (!matches.length) list.appendChild(create('div', 'myai-provider-empty', 'Kein Modell passt zur Suche.'));
    if (matches.length > 100) {
      list.appendChild(create('div', 'myai-provider-more', `${matches.length - 100} weitere – such genauer, um sie zu finden.`));
    }
    count.textContent = `${matches.length} von ${endpoint.models.length} Modellen`;
  }
  search.addEventListener('input', renderRows);
  renderRows();
  setStatus('Anbieter verbunden. Wähle jetzt ein Modell.', 'success');
  window.setTimeout(() => search.focus(), 0);
}

// O1 Paket 5a: is this the first model? Then MyAI asks once whether it may learn from the chats. Unsure: no question.
async function firstModel() {
  try {
    const [providers, roles] = await Promise.all([assistantProviders(),
      fetch('/api/myai/assistant/model-roles', {credentials: 'same-origin', cache: 'no-store'}).then(r => r.ok ? r.json() : null)]);
    return Boolean(roles) && !roles.roles?.upkeep && !providers.some(item => item.chat_ready);
  } catch (_) {
    return false;
  }
}

// „Soll MyAI aus deinen Chats automatisch lernen?“ – the same small choice as in „Über dich“, Ja and Nein side by side.
function renderLearnStep(provider, endpoint, model) {
  const body = byId('myai-provider-body');
  if (!body) { closeProviderSetup(); return; }
  body.replaceChildren();
  setStatus('');
  const heading = create('div', 'myai-provider-intro');
  heading.id = 'myai-provider-learn';
  heading.append(
    create('h3', '', 'Soll MyAI aus deinen Chats automatisch lernen?'),
    create('p', '', 'Dann merkt sich MyAI von selbst, was es über dich und deine Projekte erfährt. Du kannst das jederzeit unter Einstellungen → Modelle ändern.'),
  );
  body.append(heading, learnChooser({where: 'setup', chat: {provider: provider.id, model, base_url: endpoint.url},
    submitLabel: 'Ja, einschalten', cancelLabel: 'Nein', equal: true, onDone: turnedOn => {
      closeProviderSetup();
      // ST2: „Nein“ also ends with a word that all is ready; „Ja“ already says „Automatisch lernen ist an …“.
      if (!turnedOn) void import('./ui.js?v=20261223v51').then(ui => ui.showToast(`${assistantName()} ist eingerichtet. Schreib einfach los.`));
    }}));
}

async function saveSelectedModel(provider, endpoint, button) {
  if (!selectedModel) return;
  button.disabled = true;
  setStatus(`${selectedModel} wird eingeschaltet …`, 'loading');
  try {
    const ask = await firstModel();
    const model = selectedModel;
    const response = await fetch('/api/myai/assistant/providers', {
      method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({provider: provider.id, model, expected_base_url:endpoint.url}),
    });
    if (!response.ok) throw new Error(await responseError(response));
    window.dispatchEvent(new CustomEvent('myai:assistant-provider-selected', {detail: {provider: provider.id, model, base_url:endpoint.url}}));
    window.dispatchEvent(new CustomEvent('myai:model-configuration-changed'));
    if (ask) renderLearnStep(provider, endpoint, model);
    else closeProviderSetup();
  } catch (error) {
    setStatus(error?.message || 'Das Modell ließ sich nicht einschalten.', 'error');
    button.disabled = false;
  }
}

async function ensureModal() {
  if (modal) return modal;
  modal = create('div', 'modal myai-provider-modal hidden');
  modal.id = 'myai-provider-modal';
  modal.setAttribute('aria-hidden', 'true');

  const content = create('div', 'modal-content myai-provider-dialog');
  content.setAttribute('data-no-swipe-dismiss', '');
  content.setAttribute('role', 'dialog');
  content.setAttribute('aria-modal', 'true');
  content.setAttribute('aria-labelledby', 'myai-provider-title');
  const header = create('div', 'modal-header myai-provider-header');
  const title = create('h4', '', 'KI verbinden');
  title.id = 'myai-provider-title';
  const close = create('button', 'close-btn', '✕');
  close.type = 'button';
  close.setAttribute('aria-label', 'Schließen');
  close.addEventListener('click', closeProviderSetup);
  header.append(title, close);
  const body = create('div', 'modal-body myai-provider-body');
  body.id = 'myai-provider-body';
  const status = create('div', 'myai-provider-status');
  status.id = 'myai-provider-status';
  status.setAttribute('role', 'status');
  status.setAttribute('aria-live', 'polite');
  content.append(header, body, status);
  modal.appendChild(content);
  modal.addEventListener('click', event => {
    if (event.target === modal) closeProviderSetup();
  });
  document.body.appendChild(modal);
  return modal;
}

export async function openProviderSetup(providerId) {
  try {
    const [profile] = await Promise.all([getMyAIProfile(), ensureModal()]);
    resetConnectionState();
    const selected = providerId === 'openrouter' && profile.model_providers.find(item => item.id === providerId);
    if (selected) await renderOpenRouter(selected);
    else await renderStart(profile);
    modal.classList.remove('hidden');
    modal.setAttribute('aria-hidden', 'false');
    document.body.classList.add('myai-provider-open');
    // On a phone the keyboard would cover the steps before anyone has a key.
    if (!window.matchMedia('(max-width: 768px)').matches) window.setTimeout(() => byId('myai-provider-key')?.focus(), 0);
  } catch (error) {
    const setup = byId('myai-model-setup');
    if (setup) setup.hidden = false;
    console.error('MyAI provider setup unavailable:', error);
  }
}

document.addEventListener('keydown', event => {
  if (event.key === 'Escape' && modal && !modal.classList.contains('hidden')) closeProviderSetup();
});

export { closeProviderSetup };
