// Seite „Wissen und Verhalten“: zwei Reiter. „Wissen“ ist, was MyAI über die Person weiß; „Verhalten“, wie es antwortet und was es
// darf. Daneben (am Handy darunter) steht, was das Modell daraus zu lesen bekommt; das gehört zu beiden.
// Dieselben Zeilen stehen gleich gegliedert im Menü am Eingabefeld (myaiContext.js). Jede
// Einstellung gibt es einmal: Rechte wie unter „Was MyAI darf“, Web wie unter „Websuche“, das Modell wie im Chat.
// Was hinter den Zeilen steht, zeichnen myaiAboutMe.js, memory.js und myaiPersonas.js. Die Vorschau kommt vom Server
// (myai/turn_preview.py), aus derselben Auswahl wie eine Nachricht. Alle Texte werden nur als Text eingesetzt.

import { registerMenuDismiss } from './escMenuStack.js?v=20261223v51';
import { aboutData, minePart, setAboutSwitch } from './myaiAboutMe.js?v=20261223v51';
import { openMemoryModal, savedMemories } from './memory.js?v=20261224v56';
import { assistantName } from './myaiName.js?v=20261223v51';
import { modelDisplayName } from './myaiModelName.js?v=20261210v11';
import { modelOption, modelsOf } from './myaiModelSelect.js?v=20261210v11';
import './myaiPrompts.js?v=20261223v51';
import { PROMPT_TEMPLATES, activePersona, getUserTemplates, switchOffPersona, usePersona } from './presets.js?v=20261223v51';
import uiModule from './ui.js?v=20261223v51';

const PREFS = '/api/myai/assistant/context/preferences';
const AREAS = ['myai_allow_calendar', 'myai_allow_todos', 'myai_allow_documents', 'myai_allow_mail', 'myai_allow_contacts'];
const RIGHTS = [['ask', 'fragt beim ersten Mal'], ['yes', 'lesen und eintragen'], ['read', 'nur lesen'], ['no', 'nein']];
const RIGHT_VALUES = {ask: null, yes: true, read: 'read', no: false};
const FITS = [['yes', 'wenn es passt'], ['no', 'nie']];
const PAGES = {
  memory: ['Was MyAI sich gemerkt hat', 'you'], rules: ['Was MyAI sich merken soll', 'you'],
  persona: ['Persönlichkeit', 'model'], prompt: ['Weitere Anweisungen', 'model'],
};
const MANY = 3;  // so viele Sätze stehen in der Vorschau einzeln da, mehr klappen auf
const NEW = '\nnew';  // letzter Eintrag einer Auswahl: etwas Eigenes anlegen (kein Name sieht so aus)

const byId = id => document.getElementById(id);
const modal = byId('memory-modal');
const body = byId('myai-brain');

// Was die Zeilen zeigen; undefined = noch nicht geladen.
const known = {prefs: {}, memoryChars: 12000, mailboxes: undefined, documents: undefined, projects: undefined, chats: undefined, ways: undefined};

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function button(className, text, run) {
  const node = el('button', className, text);
  node.type = 'button';
  node.addEventListener('click', run);
  return node;
}

async function json(url, options = {}) {
  let response;
  try { response = await fetch(url, {cache: 'no-store', credentials: 'same-origin', ...options}); }
  catch (_) { throw new Error('MyAI ist gerade nicht erreichbar. Bitte noch einmal versuchen.'); }
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const error = new Error(typeof data.detail === 'string' ? data.detail : 'Das hat gerade nicht geklappt. Bitte noch einmal versuchen.');
    error.status = response.status;
    throw error;
  }
  return data;
}

const count = (number, one, many) => `${number.toLocaleString('de-DE')} ${number === 1 ? one : many}`;
const short = (text, length = 60) => {
  const line = String(text || '').replace(/\s+/g, ' ').trim();
  return line.length > length ? `${line.slice(0, length).trimEnd()} …` : line;
};

// ---------------------------------------------------------------------------------------- Einstellungen

const on = key => known.prefs[key] !== false;
const rightOf = key => Object.keys(RIGHT_VALUES).find(name => RIGHT_VALUES[name] === (known.prefs[key] ?? null)) || 'no';
const rightName = value => RIGHTS.find(([id]) => id === value)[1];

async function loadPrefs() {
  try {
    const [prefs, retrieval] = await Promise.all([json(PREFS), json(`${PREFS}/retrieval`)]);
    Object.assign(known.prefs, prefs);
    known.memoryChars = retrieval.myai_memory_context_chars;
  } catch (_) { /* die Zeilen bleiben, wie sie sind */ }
}

async function loadRights() {
  await Promise.all(AREAS.map(async key => {
    try { known.prefs[key] = (await json(`${PREFS}/${key}`)).value; } catch (_) { /* wie oben */ }
  }));
}

// Ein oder zwei Einstellungen speichern; „Rückgängig“ stellt die alten wieder her.
async function save(values, said) {
  const before = Object.fromEntries(Object.keys(values).map(key => [key, known.prefs[key] ?? null]));
  const store = async wanted => {
    for (const [key, value] of Object.entries(wanted)) {
      await json(`${PREFS}/${key}`, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({value})});
      known.prefs[key] = value;
    }
    changed();
  };
  try {
    await store(values);
    uiModule.showUndoToast(said, () => store(before).catch(error => uiModule.showError(error.message)));
  } catch (error) {
    uiModule.showError(error.message);
    await Promise.all([loadPrefs(), loadRights()]);
    changed();
  }
}

// Eine Einstellung hat sich geändert: beide Fassungen zeigen sie, die Vorschau rechnet neu.
function changed() {
  render();
  window.dispatchEvent(new CustomEvent('myai:brain-changed', {detail: {...known.prefs}}));
  void preview();
}

// ---------------------------------------------------------------------------------------- die Zeilen

const about = () => aboutData();
const lines = () => (about()?.lines || []).filter(line => line.text && !line.gone);

function personas() {
  const own = getUserTemplates().filter(item => item?.id && item.name);
  const has = name => own.some(item => item.name.trim().toLowerCase() === name.trim().toLowerCase());
  return [...own, ...PROMPT_TEMPLATES.filter(item => !has(item.name))
    .map(({name, prompt, temperature}) => ({name, system_prompt: prompt, temperature, max_tokens: 0}))];
}

function personaOptions() {
  const own = activePersona()?.own ? [['own', 'eigener Antwortstil']] : [];
  return [['', 'keine'], ...own, ...personas().map(item => [`@${item.name}`, item.name]), [NEW, 'Neue Persönlichkeit …']];
}

// „Neue Persönlichkeit …“ in der Auswahl: gleich das Formular, auch aus dem Menü am Eingabefeld.
const newPersona = () => window.dispatchEvent(new CustomEvent('myai:open-personas', {detail: {create: true}}));

async function choosePersona(value) {
  const persona = personas().find(item => `@${item.name}` === value);
  try {
    if (!persona) {
      const before = personas().find(item => item.name === activePersona()?.name);
      switchOffPersona();
      const said = `${assistantName()} antwortet wieder wie gewohnt.`;
      if (before) uiModule.showUndoToast(said, () => usePersona(before));
      else uiModule.showToast(said);
      return;
    }
    await usePersona(persona);
    uiModule.showToast(`„${persona.name}“ antwortet jetzt in allen Chats.`);
  } catch (error) { uiModule.showError(error.message); render(); }
}

function organizerValue() {
  const [calendar, todos] = [rightOf('myai_allow_calendar'), rightOf('myai_allow_todos')];
  return calendar === todos ? calendar : 'mixed';
}

const openMail = () => window.__myaiStepSettings?.mail?.();
const openSettings = tab => window.settingsModule?.open(tab);
const openArea = name => document.querySelector(`.myai-primary-nav [data-myai-workspace="${name}"]`)?.click();

// Wissen (side 'you'): was MyAI über die Person weiß. Verhalten (side 'model'): wie es antwortet, und unter
// „Was MyAI darf“ (group 'rights') seine Rechte. Jede Einstellung steht an genau einem Ort.
const ROWS = [
  {key: 'mine', side: 'you', name: 'Was du geschrieben hast', details: () => [...minePart(), projectsSwitch()], options: [['yes', 'immer'], ['no', 'nie']],
    value: () => about()?.switches.use === false ? 'no' : 'yes', save: value => setAboutSwitch('use', value === 'yes'),
    say: () => about()?.mine ? `„${short(about().mine)}“` : 'Schreib, was MyAI immer über dich wissen soll.'},
  {key: 'memory', side: 'you', name: 'Was MyAI sich gemerkt hat', page: 'memory', options: () => [['yes', allMemories() ? 'immer' : 'wenn es passt'], ['no', 'nie']],
    value: () => on('memory_enabled') ? 'yes' : 'no', save: (value, said) => save({memory_enabled: value === 'yes'}, said),
    say: saidMemory},
  {key: 'rules', side: 'you', name: 'Was MyAI sich merken soll', page: 'rules', menu: false, say: saidRules},
  {key: 'chats', side: 'you', name: 'Deine Chats', options: FITS,
    value: () => on('myai_previous_chats') ? 'yes' : 'no', save: (value, said) => save({myai_previous_chats: value === 'yes'}, said),
    say: () => {
      const chats = known.chats;
      if (chats === undefined) return '';
      return chats ? `${count(chats, 'Chat', 'Chats')}. Der offene geht immer mit.` : 'Der offene Chat geht immer mit.';
    },
    details: () => [el('p', '', 'Wenn es zu deiner Frage passt, sucht MyAI in deinen anderen Chats nach der Stelle und liest sie nach.')]},
  {key: 'skills', side: 'you', name: 'Arbeitsweisen', options: FITS,
    value: () => on('skills_enabled') ? 'yes' : 'no', save: (value, said) => save({skills_enabled: value === 'yes'}, said),
    say: () => known.ways === undefined ? '' : known.ways.length ? `${known.ways.length}, z. B. „${short(known.ways[0], 40)}“`
      : 'Noch keine',
    details: () => [el('p', '', 'So machst du etwas immer gleich, z. B. „Wochenbericht schreiben“.'),
      links(['Arbeitsweisen öffnen', () => window.dispatchEvent(new CustomEvent('myai:open-automations', {detail: {tab: 'say'}}))])]},
  {key: 'answer', side: 'model', name: 'Wer antwortet', menu: false, options: modelGroups, value: modelValue, save: chooseModel,
    action: () => window.__myaiChatModels && !window.__myaiChatModels.list().length
      ? ['KI verbinden', () => window.__myaiStepSettings?.provider?.()] : null,
    say: () => {
      const model = window.__myaiChatModels?.current();
      return model ? model.label : 'Noch kein Modell gewählt';
    },
    details: () => [links(['Modelle einstellen', () => openSettings('ai')])]},
  {key: 'persona', side: 'model', name: 'Persönlichkeit', page: 'persona', options: personaOptions,
    value: () => activePersona()?.own ? 'own' : activePersona() ? `@${activePersona().name}` : '', save: choosePersona, create: newPersona,
    say: () => activePersona()?.name ? 'Antwortet in allen Chats' : activePersona() ? 'Dein Antwortstil gilt in allen Chats'
      : 'MyAI antwortet wie gewohnt'},
  {key: 'prompt', side: 'model', name: 'Weitere Anweisungen', page: 'prompt', menu: false, say: () => 'Texte für Antworten und andere Aufgaben bearbeiten'},
  {key: 'documents', side: 'model', group: 'rights', name: 'Dokumente und Projekte', options: RIGHTS,
    value: () => rightOf('myai_allow_documents'), save: (value, said) => save({myai_allow_documents: RIGHT_VALUES[value]}, said),
    say: () => known.documents === undefined ? '' : [
      known.documents ? count(known.documents, 'Dokument', 'Dokumente') : 'Noch keine Dokumente',
      ...(known.projects ? [count(known.projects, 'Projekt', 'Projekte')] : [])].join(', '),
    details: () => [el('p', '', 'Was du geöffnet hast und wozu ein Projekt gehört, geht mit. Im Übrigen sieht MyAI nach, wenn du danach fragst.'),
      links(['Dokumente öffnen', () => openArea('documents')])]},
  {key: 'organizer', side: 'model', group: 'rights', name: 'Kalender und To-dos',
    options: () => organizerValue() === 'mixed' ? [...RIGHTS, ['mixed', 'verschieden']] : RIGHTS, value: organizerValue,
    save: (value, said) => value !== 'mixed' && save({myai_allow_calendar: RIGHT_VALUES[value], myai_allow_todos: RIGHT_VALUES[value]}, said),
    say: () => organizerValue() === 'mixed'
      ? `Kalender: ${rightName(rightOf('myai_allow_calendar'))}, To-dos: ${rightName(rightOf('myai_allow_todos'))}`
      : {no: 'MyAI sieht nicht nach', read: 'Sieht nach, trägt aber nichts ein'}[organizerValue()] || 'Sieht nach, wenn du danach fragst',
    details: () => [rightField('Kalender', 'myai_allow_calendar'), rightField('To-dos', 'myai_allow_todos')]},
  {key: 'mail', side: 'model', group: 'rights', name: 'Mails', options: () => known.mailboxes ? [['yes', 'nur lesen'], ['no', 'nein']] : [],
    action: () => known.mailboxes === 0 ? ['Verbinden', openMail] : null,
    value: () => known.prefs.myai_allow_mail === true ? 'yes' : 'no',
    save: (value, said) => save({myai_allow_mail: value === 'yes'}, said),
    say: () => known.mailboxes === undefined ? '' : known.mailboxes
      ? `${count(known.mailboxes, 'Postfach', 'Postfächer')}. Gesendet wird nur nach deinem Klick.` : 'Noch kein Postfach verbunden'},
  {key: 'contacts', side: 'model', group: 'rights', name: 'Kontakte', options: [['yes', 'lesen und eintragen'], ['no', 'nein']],
    value: () => known.prefs.myai_allow_contacts === true ? 'yes' : 'no',
    save: (value, said) => save({myai_allow_contacts: value === 'yes'}, said),
    say: () => known.prefs.myai_allow_contacts === true ? 'Sucht Adressen heraus, wenn du jemanden nennst. Neue legt es erst nach deinem Klick an.'
      : 'MyAI sucht keine Adressen heraus',
    details: () => [links(['Kontakte öffnen', () => openArea('contacts')])]},
  {key: 'web', side: 'model', group: 'rights', name: 'Internet', options: FITS,
    value: () => window.__myaiWebAccess?.allowed() === false ? 'no' : 'yes', save: saveWeb,
    say: () => window.__myaiWebAccess?.note() || (window.__myaiWebAccess?.allowed() === false ? 'MyAI antwortet ohne Internet'
      : 'Sucht im Internet und liest Webseiten'),
    details: () => [links(['Websuche einstellen', () => openSettings('search')])]},
];

function saveWeb(value, said) {
  const allow = wanted => window.__myaiWebAccess?.allow(wanted);
  allow(value === 'yes');
  uiModule.showUndoToast(said, () => allow(value !== 'yes'));
}

// So viel Gemerktes geht immer ganz mit, darüber das Passende (SMALL_MEMORY_… in assistant_model_context.py). Ein Modell
// auf dem Handy hat wenig Platz und bekommt davon, was noch hineinpasst (phone_model.prepare).
function allMemories() {
  if (window.__myaiModelTarget?.()?.provider === 'phone') return false;
  const texts = savedMemories().map(item => item.text);
  return texts.length <= 100 && texts.join('').length <= Math.min(8000, known.memoryChars);
}

function saidMemory() {
  if (!about()) return '';
  const asked = about().asked.length;
  const texts = [...lines().map(line => line.text), ...savedMemories().map(item => item.text)];
  const stored = !texts.length ? 'Noch nichts gemerkt'
    : `${count(texts.length, 'Satz', 'Sätze')}, z. B. „${short(texts[0], 40)}“`;
  return asked ? `${count(asked, 'Frage', 'Fragen')} an dich. ${stored}` : stored;
}

function saidRules() {
  const modes = about()?.modes || [];
  if (!modes.length) return '';
  const said = [['ask', 'fragt vorher bei'], ['auto', 'merkt von allein bei'], ['never', 'nie bei']]
    .map(([mode, words]) => [modes.filter(item => item.mode === mode).length, words]).filter(([number]) => number);
  const [first, ...rest] = said.map(([number, words], index) => `${words} ${index ? number : count(number, 'Thema', 'Themen')}`);
  return [first[0].toUpperCase() + first.slice(1), ...rest].join(', ');
}

function links(...items) {
  const box = el('div', 'myai-brain-links');
  for (const [label, run] of items) box.append(button('myai-brain-link', `${label} →`, run));
  return box;
}

function projectsSwitch() {
  const row = el('label', 'myai-about-switch');
  const box = el('span', 'admin-switch');
  const input = el('input');
  input.type = 'checkbox';
  input.id = 'myai-about-switch-projects';
  input.checked = about()?.switches.projects !== false;
  input.addEventListener('change', () => setAboutSwitch('projects', input.checked));
  box.append(input, el('span', 'admin-slider'));
  row.append(el('span', '', 'Was MyAI über dich weiß, auch in Chats von Projekten mitgeben'), box);
  return row;
}

function rightField(name, key) {
  const row = el('label', 'myai-about-mode');
  const select = el('select', 'myai-brain-choice');
  select.dataset.brainRight = key;
  for (const [value, label] of RIGHTS) select.append(new Option(label, value));
  select.value = rightOf(key);
  select.addEventListener('change', () => save({[key]: RIGHT_VALUES[select.value]}, `${name}: ${rightName(select.value)}.`));
  row.append(el('span', '', name), select);
  return row;
}

// „Wer antwortet“: alle Modelle der verbundenen Anbieter, je Anbieter eine Gruppe.
function modelGroups() {
  return (window.__myaiChatModels?.list() || []).map(record => ({label: record.label,
    options: modelsOf(record).map(model => modelOption(`${record.provider}\n${model}`, model))}));
}

function modelValue() {
  const model = window.__myaiChatModels?.current();
  return model ? `${model.provider}\n${model.model}` : '';
}

async function chooseModel(value) {
  const [provider, model] = value.split('\n');
  try {
    await window.__myaiChatModels.choose(provider, model);
    uiModule.showToast(`${modelDisplayName(model)} antwortet ab der nächsten Nachricht.`);
  } catch (error) { uiModule.showError(error.message); }
  changed();
}

// Auswahl einer Zeile: dieselbe auf der Seite und im Menü.
function choice(row) {
  const select = el('select', 'myai-brain-choice');
  select.dataset.brainChoice = row.key;
  select.setAttribute('aria-label', row.name);
  select.addEventListener('change', () => {
    if (select.value === NEW) {
      // Nichts ist gewählt: die Auswahl zeigt wieder, was gilt.
      select.value = row.value();
      row.create();
      return;
    }
    const label = select.selectedOptions[0].textContent;
    void Promise.resolve(row.save(select.value, `${row.name}: ${label}.`)).then(render);
  });
  return select;
}

function drawChoice(row, select, act) {
  const wanted = row.action?.();
  act.hidden = !wanted;
  if (wanted) { act.textContent = wanted[0]; act.onclick = wanted[1]; }
  const options = wanted ? [] : typeof row.options === 'function' ? row.options() : row.options || [];
  select.hidden = !options.length;
  if (select.hidden || select === document.activeElement) return;
  const value = row.value();
  const drawn = JSON.stringify(options.map(item => item.label ? [item.label, item.options.length] : item));
  if (select.dataset.drawn !== drawn) {
    select.dataset.drawn = drawn;
    select.replaceChildren(...options.map(item => {
      if (!item.label) return new Option(item[1], item[0]);
      const group = el('optgroup');
      group.label = item.label;
      group.append(...item.options);
      return group;
    }));
  }
  select.value = value;
  // Ein Modell, das der Anbieter nicht nennt, steht trotzdem da, solange es antwortet.
  if (row.key === 'answer' && select.value !== value && value) {
    select.prepend(modelOption(value, value.split('\n')[1]));
    select.value = value;
  }
}

const drawings = [];

function pageRow(row) {
  const node = el('div', 'myai-brain-row');
  node.id = `myai-brain-${row.key}`;
  const name = el('strong', '', row.name.replace('To-dos', 'To\u2011dos'));  // bricht nicht am Strich um
  const words = el('small');
  const act = button('myai-brain-act', '', () => {});
  const select = choice(row);
  const sign = el('span', 'myai-brain-chevron', row.page ? '›' : '▾');
  const opens = row.page || row.details;
  const open = opens ? button('myai-brain-open', '', () => row.page ? show(row.page) : toggle()) : el('div', 'myai-brain-open');
  if (opens) {
    sign.setAttribute('aria-hidden', 'true');
    name.append('\u00a0', sign);
  }
  open.append(name, words);
  node.append(open, act, select);
  if (row.details) {
    const more = el('div', 'myai-brain-more');
    more.id = `myai-brain-more-${row.key}`;
    more.hidden = true;
    open.setAttribute('aria-expanded', 'false');
    open.setAttribute('aria-controls', more.id);
    node.append(more);
  }
  function toggle(wanted = byId(`myai-brain-more-${row.key}`).hidden) {
    const more = byId(`myai-brain-more-${row.key}`);
    more.hidden = !wanted;
    open.setAttribute('aria-expanded', String(wanted));
    sign.textContent = wanted ? '▴' : '▾';
    const parts = row.details();
    if (wanted && parts.length) more.replaceChildren(...parts);
  }
  drawings.push(() => {
    words.textContent = row.say() || '';
    drawChoice(row, select, act);
    const more = byId(`myai-brain-more-${row.key}`);
    if (more && !more.hidden && !more.contains(document.activeElement)) toggle(true);
  });
  return node;
}

// Im Menü am Eingabefeld: der Name und dieselbe Auswahl; darunter nur, wenn mit dem Internet gerade etwas ist.
function menuRow(row) {
  const node = el('div', 'myai-context-source');
  node.id = `myai-context-${row.key}`;
  const words = el('small');
  words.id = `myai-context-${row.key}-status`;
  if (row.key === 'web') words.setAttribute('role', 'status');
  const text = el('span');
  text.append(el('strong', '', row.name), words);
  const act = button('myai-context-row-btn', '', () => {});
  const select = choice(row);
  node.append(text, act, select);
  drawings.push(() => {
    if (row.key === 'web') words.textContent = window.__myaiWebAccess?.note() || '';
    words.hidden = !words.textContent;
    drawChoice(row, select, act);
  });
  return node;
}

function render() {
  for (const draw of drawings) draw();
}

// ---------------------------------------------------------------------------------------- Hauptseite und Unterseiten

let current = 'main';
let release = null;
let side = 'you';  // der offene Reiter
const tabs = [...body.querySelectorAll('[data-brain-tab]')];

/** Zeigt den Reiter „Wissen“ ('you') oder „Verhalten“ ('model'). */
function showSide(wanted) {
  side = wanted;
  for (const tab of tabs) {
    const on = tab.dataset.brainTab === side;
    tab.setAttribute('aria-selected', String(on));
    tab.tabIndex = on ? 0 : -1;
    byId(tab.getAttribute('aria-controls')).hidden = !on;
  }
  render();
}

/** Zeigt eine Unterseite, oder mit 'main' die Seite „Wissen und Verhalten“ selbst. Esc führt erst zurück. */
function show(page = 'main') {
  const before = current;
  current = PAGES[page] ? page : 'main';
  for (const part of body.querySelectorAll('[data-brain-page]')) part.hidden = part.dataset.brainPage !== current;
  byId('myai-brain-head').hidden = current === 'main';
  release?.();
  release = null;
  if (current !== before) body.scrollTop = 0;
  if (current !== 'main') {
    const [title, side] = PAGES[current];
    byId('myai-brain-title').textContent = title;
    byId('myai-brain-head').dataset.side = side;
    release = registerMenuDismiss(() => { release = null; show('main'); });
    byId('myai-brain-title').focus({preventScroll: true});
  } else if (before !== 'main') {
    const row = ROWS.find(item => item.page === before);
    if (row) showSide(row.side);
    if (row) byId(`myai-brain-${row.key}`).querySelector('button')?.focus({preventScroll: true});
    void preview();
  }
  window.dispatchEvent(new CustomEvent('myai:brain-page', {detail: {page: current}}));
}

/** Öffnet die Fläche „Wissen und Verhalten“ selbst, ohne Umweg über versteckte Knöpfe. */
export function showBrainSurface(page = 'main') {
  if (current !== page) show(page);
  openMemoryModal();
}

/** Öffnet „Wissen und Verhalten“, auf Wunsch gleich mit einer Unterseite. */
function openBrain(page = 'main') {
  const closed = !modal.checkVisibility() || modal.querySelector('.modal-closing');
  if (closed && typeof window.__myaiOpenWorkspace === 'function') {
    void window.__myaiOpenWorkspace('brain');
  } else if (closed) {
    openMemoryModal();
  }
  show(page);
}
window.__myaiOpenBrain = openBrain;

async function loadCounts() {
  await Promise.all([
    json('/api/myai/mail/accounts').then(data => { known.mailboxes = (data.accounts || []).length; }).catch(() => {}),
    json('/api/documents/library?limit=1').then(data => { known.documents = data.total || 0; }).catch(() => {}),
    json('/api/myai/assistant/sessions?limit=1').then(data => { known.chats = data.total || 0; }).catch(() => {}),
    json('/api/projects').then(data => { known.projects = (Array.isArray(data) ? data : data.projects || []).length; }).catch(() => {}),
    json('/api/skills').then(data => {
      known.ways = (data.skills || []).filter(item => item.status === 'published').map(item => item.title || item.name);
    }).catch(() => {}),
  ]);
}

async function opened() {
  render();
  if (current === 'main') window.dispatchEvent(new CustomEvent('myai:brain-page', {detail: {page: current}}));
  void preview();
  await Promise.all([loadPrefs(), loadRights(), loadCounts()]);
  changed();
}

// ---------------------------------------------------------------------------------------- „Das bekommt das Modell zu lesen“

let turn = 0;
let timer = 0;
const wording = byId('myai-brain-wording');
const wordingText = byId('myai-brain-wording-text');

function soon() {
  clearTimeout(timer);
  timer = setTimeout(() => void preview(), 450);
}

async function preview() {
  const box = byId('myai-brain-preview');
  if (!box.checkVisibility()) return;
  clearTimeout(timer);
  const mine = ++turn;
  const question = byId('myai-brain-question').value.trim();
  box.setAttribute('aria-busy', 'true');
  if (!box.querySelector('.myai-brain-lines')) box.replaceChildren(el('p', 'myai-brain-note', 'Wird zusammengestellt …'));
  // Gleich nach dem Start ist der Chat noch nicht so weit: er meldet sich (myai:chat-model-state), dann geht es weiter.
  if (!window.__myaiTurnBody) return;
  let result;
  try {
    result = await json('/api/myai/brain/preview', {method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(await window.__myaiTurnBody(question))});
  } catch (error) {
    result = {error: error.message};
  }
  if (mine !== turn) return;
  box.removeAttribute('aria-busy');
  drawPreview(box, result);
}

function previewLine({side, kind, name, text, fits}) {
  const node = el('li', 'myai-brain-line');
  node.dataset.side = side;
  const dot = el('span', 'myai-brain-dot');
  const hidden = el('span', 'a11y-visually-hidden', side === 'you' ? 'Wissen: ' : 'Verhalten: ');
  const words = el('span', 'myai-brain-words', kind === 'mine' ? `${name}: „${short(text, 120)}“`
    : text && kind !== 'persona' ? `${name}: ${text}` : kind === 'persona' ? `Persönlichkeit: ${name}` : name);
  node.append(dot, hidden, words, el('em', '', fits ? 'passt zur Frage' : 'immer'));
  return node;
}

// Viele Sätze, die immer mitgehen, stehen als eine Zeile da und klappen auf.
function previewLines(items) {
  const always = items.filter(item => item.kind === 'memory' && !item.fits);
  const result = [];
  for (const item of items) {
    if (always.length <= MANY || !always.includes(item)) { result.push(previewLine(item)); continue; }
    if (item !== always[0]) continue;
    const node = previewLine({...item, name: ''});
    const fold = el('details', 'myai-brain-fold');
    fold.append(el('summary', '', `${count(always.length, 'Satz', 'Sätze')}, die MyAI sich gemerkt hat`));
    const list = el('ul');
    list.append(...always.map(entry => el('li', '', entry.name)));
    fold.append(list);
    node.querySelector('.myai-brain-words').replaceChildren(fold);
    result.push(node);
  }
  return result;
}

function drawPreview(box, shown) {
  const parts = shown.wording || [];
  wording.hidden = !parts.length || !!shown.error || !!shown.answers_itself;
  wordingText.replaceChildren(...(wording.hidden ? [] :
    parts.map(part => textPart(part, !['System-Prompt', 'Werkzeuge'].includes(part.name)))));
  if (shown.error) {
    const note = el('p', 'myai-brain-note myai-brain-wrong');
    note.append(el('span', '', shown.error), button('myai-brain-link', 'Noch einmal versuchen', () => void preview()));
    box.replaceChildren(note);
    return;
  }
  if (shown.answers_itself) {
    box.replaceChildren(el('p', 'myai-brain-note', 'Das beantwortet MyAI selbst. Kein Modell bekommt etwas zu lesen.'));
    return;
  }
  const list = el('ul', 'myai-brain-lines');
  list.append(...previewLines(shown.items));
  const rest = [shown.left_out, shown.lookups].filter(Boolean).map(text => el('p', 'myai-brain-note', text));
  box.replaceChildren(...(shown.no_model ? [noModel()] : []), list, ...rest);
}

// Noch antwortet kein Modell: die Vorschau zeigt trotzdem, was mitginge, und sagt in einem Satz, was daran offen ist.
function noModel() {
  const note = el('p', 'myai-brain-note');
  note.id = 'myai-brain-no-model';
  note.append(el('span', '', 'Noch ist keine KI verbunden. Das ginge mit jeder Nachricht mit; eine kleine KI auf dem Handy bekäme weniger.'), button('myai-brain-link', 'KI verbinden →', () => window.__myaiStepSettings?.provider?.()));
  return note;
}

function textPart({side, name, text}, open) {
  const part = el('details', 'myai-brain-text');
  part.dataset.side = side;
  part.open = open;
  const title = el('summary');
  title.append(el('span', 'myai-brain-dot'), el('strong', '', name), el('small', '', short(text, 90)));
  const words = el('pre', '', text);
  words.dataset.myaiUserContent = '';
  title.querySelector('small').dataset.myaiUserContent = '';
  part.append(title, words);
  return part;
}

// ---------------------------------------------------------------------------------------- Anfang

for (const row of ROWS) {
  byId(`myai-brain-${row.group || row.side}`).append(pageRow(row));
  if (row.menu !== false) byId(`myai-context-${row.side}`).append(menuRow(row));
}
byId('myai-brain-back').addEventListener('click', () => show('main'));
wording.addEventListener('toggle', () => {
  if (wording.open && !wording.hidden) wordingText.querySelector('summary')?.scrollIntoView({block: 'nearest'});
});
for (const tab of tabs) {
  tab.addEventListener('click', () => showSide(tab.dataset.brainTab));
  tab.addEventListener('keydown', event => {
    if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return;
    event.preventDefault();
    showSide(side === 'you' ? 'model' : 'you');
    tabs.find(item => item.dataset.brainTab === side).focus();
  });
}
// Am Handy steht die Vorschau unter den Zeilen: ein Tipp führt hin.
byId('myai-brain-jump-preview').addEventListener('click', () => {
  const result = body.querySelector('.myai-brain-result');
  body.scrollTop += result.getBoundingClientRect().top - body.getBoundingClientRect().top;
  // Die Überschrift, nicht das Feld: am Handy schöbe sich sonst die Tastatur vor die Vorschau.
  byId('myai-brain-result-title').focus({preventScroll: true});
});
byId('myai-brain-question').addEventListener('input', soon);
byId('myai-brain-question').addEventListener('keydown', event => {
  if (event.key === 'Enter' && !event.isComposing) void preview();
});
document.addEventListener('click', event => {
  // Wer „Wissen und Verhalten“ im Menü antippt, will die Seite selbst sehen.
  if (event.target.closest?.('button[data-myai-workspace="brain"], #tool-memory-btn') && current !== 'main') show('main');
}, true);
let visible = false;
new MutationObserver(() => {
  const now = !modal.classList.contains('hidden');
  if (now === visible) return;
  visible = now;
  if (now) void opened();
  else { release?.(); release = null; show('main'); showSide('you'); }
}).observe(modal, {attributes: true, attributeFilter: ['class']});
// Das Menü am Eingabefeld geht auf: was gilt, kann sich anderswo geändert haben.
window.addEventListener('myai:brain-menu', async () => {
  await Promise.all([loadPrefs(), loadRights(), known.mailboxes === undefined ? loadCounts() : null]);
  changed();
});
for (const name of ['myai:about-changed', 'myai:memories-changed', 'myai:persona-changed', 'myai:personas-updated',
  'myai:chat-model-state', 'myai:web-access']) {
  window.addEventListener(name, () => { render(); soon(); });
}
window.addEventListener('myai:session-changed', soon);
window.addEventListener('myai:prompts-changed', soon);
// Automationen: „Arbeitsweisen nutzen“ ist dieselbe Einstellung.
document.addEventListener('change', event => {
  if (event.target.id !== 'skills-enabled-header-toggle') return;
  known.prefs.skills_enabled = event.target.checked;
  changed();
});
void loadPrefs().then(changed);
