// Reiter in einem Chat: welche Anwendungen ein Chat neben sich offen hat, in welcher Reihenfolge, welche am PC rechts
// daneben stehen und welche Ansicht jede zuletzt zeigte. Reine Daten ohne Oberfläche. Gespeichert wird auf diesem Gerät,
// je Chat ein Eintrag (AF1).

export const TAB_KEY_PREFIX = 'myai-tabs-';
export const CHAT_TAB = 'chat';
// Am PC stehen bis zu zwei Reiter rechts neben dem Chat (O1 3b): mit dem Chat drei nebeneinander.
export const MAX_SIDE = 2;
// Höchstens so viele Reiter hat ein Chat (ohne den Chat-Reiter), und höchstens so viele Chats merken sich Reiter.
export const MAX_TABS = 12;
export const MAX_CHATS = 100;
// Die Breiten der Fenster rechts teilen sich den Namensanfang mit den Reitern, gehören aber keinem Chat.
export const PIN_WIDTH_KEY = 'myai-tabs-pin-width';
// Ein Eintrag von einem Chat, den die Chatliste nicht mehr kennt, bleibt noch so lange (Papierkorb, gerade erst angelegt).
export const GRACE_MS = 30 * 24 * 3600 * 1000;

// Die Anwendungen, die als Reiter angeboten werden. „workspace“ ist der Name im Seitenmenü.
export const TAB_APPS = Object.freeze({
  mail: {label: 'Mail', hint: 'Posteingang, Suche und Mails lesen'},
  calendar: {label: 'Kalender', hint: 'Termine nach Woche oder Monat'},
  tasks: {label: 'To-dos', hint: 'Aufgaben zum Abhaken'},
  documents: {label: 'Dokumente', hint: 'Texte, die du schreibst oder importierst'},
  contacts: {label: 'Kontakte', hint: 'Adressen, Mail und Telefon'},
  gallery: {label: 'Galerie', hint: 'Fotos und Bilder'},
  brain: {label: 'Wissen und Verhalten', hint: 'Was MyAI über dich weiß und wie es antwortet'},
  automations: {label: 'Automationen', hint: 'Was MyAI von allein oder auf Knopfdruck tut'},
  terminal: {label: 'Terminal', hint: 'Die Kommandozeile dieses Computers'},  // nur, wenn eingeschaltet
});

// Diese Reiter öffnen sich über einen konkreten Eintrag oder innerhalb eines Projekts.
export const CONTENT_TABS = Object.freeze({
  document: 'Dokument', conversation: 'Chat', files: 'Dateien', tabellen: 'Tabellen', knowledge: 'Wissen', settings: 'Einstellungen', extension: 'Bereich',
});

const knownApp = app => Object.hasOwn(TAB_APPS, app) || Object.hasOwn(CONTENT_TABS, app);

const MAX_VIEW_TEXT = 4000;

export function storageKey(chatId) {
  return `${TAB_KEY_PREFIX}${chatId}`;
}

// side: die Reiter, die am PC rechts neben dem Chat stehen, in der Reihenfolge des Anheftens (der älteste zuerst).
export function emptyModel() {
  return {v: 2, tabs: [], side: []};
}

// Eine gemerkte Ansicht ist ein kleines Objekt aus Text, Zahlen und Ja/Nein; alles andere wird verworfen.
export function cleanView(view) {
  if (!view || typeof view !== 'object' || Array.isArray(view)) return {};
  let text = '';
  try { text = JSON.stringify(view); } catch (_) { return {}; }
  return text.length <= MAX_VIEW_TEXT ? JSON.parse(text) : {};
}

// Aus einer Ansicht nur die genannten Einstellungen: das nimmt ein neuer Reiter vom zuletzt benutzten mit (N1 d2).
export function pickSetting(view, keys = []) {
  const picked = {};
  for (const key of keys) if (view && typeof view === 'object' && key in view) picked[key] = view[key];
  return cleanView(picked);
}

export function parseModel(raw) {
  const model = emptyModel();
  let data = null;
  try { data = typeof raw === 'string' ? JSON.parse(raw) : raw; } catch (_) { return model; }
  if (!data || typeof data !== 'object' || !Array.isArray(data.tabs)) return model;
  const seen = new Set([CHAT_TAB]);
  for (const tab of data.tabs) {
    if (!tab || typeof tab.id !== 'string' || !/^[\w-]{1,24}$/.test(tab.id) || seen.has(tab.id)) continue;
    // Unbekannte Anwendungen (etwa der frühere Reiter „Projekt“) fallen weg.
    if (!knownApp(tab.app)) continue;
    // Ein installierter Bereich ohne Paketkennung zeigt nichts.
    if (tab.app === 'extension' && typeof tab.view?.extension !== 'string') continue;
    seen.add(tab.id);
    const entry = {id: tab.id, app: tab.app, view: cleanView(tab.view)};
    if (Number.isFinite(tab.used) && tab.used > 0) entry.used = tab.used;
    model.tabs.push(entry);
  }
  // Bis Version 1 gab es genau einen angehefteten Reiter (pinned).
  const side = Array.isArray(data.side) ? data.side : typeof data.pinned === 'string' ? [data.pinned] : [];
  for (const id of side) {
    if (model.side.length < MAX_SIDE && model.tabs.some(tab => tab.id === id) && !model.side.includes(id)) model.side.push(id);
  }
  // Mehr als MAX_TABS gibt es nicht (Einträge aus der Zeit ohne Grenze): die zuletzt benutzten bleiben, angeheftete zuerst.
  while (model.tabs.length > MAX_TABS) {
    const out = leastUsed(model, []).id;
    model.tabs = model.tabs.filter(tab => tab.id !== out);
    unpinTab(model, out);
  }
  return model;
}

export function loadModel(storage, chatId) {
  if (!chatId) return emptyModel();
  try { return parseModel(storage.getItem(storageKey(chatId))); } catch (_) { return emptyModel(); }
}

// Ohne Reiter wird nichts gespeichert: alte Chats bleiben ohne Eintrag. `used` ist der Zeitpunkt, an dem der Chat zuletzt
// benutzt wurde; über MAX_CHATS Einträgen fallen die ältesten weg.
export function saveModel(storage, chatId, model, now = Date.now()) {
  if (!chatId) return;
  try {
    if (model.tabs.length) {
      storage.setItem(storageKey(chatId), JSON.stringify({...model, used: now}));
      trimChats(storage, chatId);
    } else storage.removeItem(storageKey(chatId));
  } catch (_) { /* Speicher voll oder gesperrt: die Reiter gelten dann nur bis zum Neuladen. */ }
}

// Ein Chat wurde geöffnet: sein Eintrag gilt als frisch benutzt, ohne dass sich an den Reitern etwas ändert.
export function touchModel(storage, chatId, now = Date.now()) {
  if (!chatId) return;
  try {
    const raw = storage.getItem(storageKey(chatId));
    if (raw !== null && parseModel(raw).tabs.length) storage.setItem(storageKey(chatId), JSON.stringify({...JSON.parse(raw), used: now}));
  } catch (_) {}
}

function tabKeys(storage) {
  const keys = [];
  const count = Number(storage.length) || 0;
  for (let index = 0; index < count; index += 1) {
    const key = storage.key(index);
    if (typeof key === 'string' && key.startsWith(TAB_KEY_PREFIX) && key !== PIN_WIDTH_KEY) keys.push(key);
  }
  return keys;
}

// Je Eintrag: Schlüssel, zuletzt benutzt (0 = unbekannt, also alt) und ob der Inhalt in Ordnung ist.
function entries(storage) {
  return tabKeys(storage).map(key => {
    try {
      const data = JSON.parse(storage.getItem(key));
      const sound = Boolean(data) && typeof data === 'object' && parseModel(data).tabs.length > 0;
      return {key, sound, used: Number.isFinite(data?.used) && data.used > 0 ? data.used : 0};
    } catch (_) { return {key, sound: false, used: 0}; }
  });
}

function trimChats(storage, keepChat) {
  if (tabKeys(storage).length <= MAX_CHATS) return;
  const all = entries(storage);
  for (const item of all) if (!item.sound) storage.removeItem(item.key);
  const keep = storageKey(keepChat);
  const sound = all.filter(item => item.sound && item.key !== keep).sort((a, b) => b.used - a.used);
  for (const item of sound.slice(MAX_CHATS - 1)) storage.removeItem(item.key);
}

// Räumt auf, sobald die Chatliste vollständig geladen ist (`chatIds`): Einträge mit kaputtem Inhalt und Einträge von Chats,
// die es nicht mehr gibt, fallen weg. Ein Eintrag ohne Zeitstempel gilt als alt; einer mit jungem Zeitstempel bleibt noch
// GRACE_MS (der Chat kann im Papierkorb liegen oder gerade erst entstanden sein). Ohne vollständige Liste (null) werden nur
// kaputte Einträge entfernt. Gibt die Zahl der entfernten Einträge zurück.
export function sweepModels(storage, chatIds, now = Date.now()) {
  let removed = 0;
  try {
    const known = Array.isArray(chatIds) ? new Set(chatIds.map(String)) : null;
    for (const item of entries(storage)) {
      const owner = item.key.slice(TAB_KEY_PREFIX.length);
      const gone = known && !owner.startsWith('project:') && !owner.startsWith('area:') && !known.has(owner) && now - item.used > GRACE_MS;
      if (item.sound && !gone) continue;
      storage.removeItem(item.key);
      removed += 1;
    }
  } catch (_) {}
  return removed;
}

// Ein neues Dokument ist gespeichert: sein Reiter zeigt jetzt dieses.
export function replaceDocumentIn(model, oldId, id, title) {
  const tab = model.tabs.find(item => item.app === 'document' && item.view.document === oldId);
  if (tab) tab.view = {document: id, title: title || tab.view.title};
  return Boolean(tab);
}

// Dasselbe in allen gespeicherten Einträgen (der Chat mit diesem Reiter muss nicht mehr vorn stehen).
export function replaceStoredDocument(storage, oldId, id, title) {
  try {
    for (const key of tabKeys(storage)) {
      const data = JSON.parse(storage.getItem(key));
      const model = parseModel(data);
      if (replaceDocumentIn(model, oldId, id, title)) storage.setItem(key, JSON.stringify({...model, used: data.used}));
    }
  } catch (_) { /* Speicher gesperrt */ }
}

// Nach dem Neuladen gibt es ein nie gespeichertes Dokument nicht mehr: sein Reiter fällt weg.
export function sweepDrafts(storage) {
  for (const key of tabKeys(storage)) {
    try {
      const data = JSON.parse(storage.getItem(key));
      const model = parseModel(data);
      const drafts = model.tabs.filter(tab => tab.app === 'document' && String(tab.view.document).startsWith('draft:'));
      if (!drafts.length) continue;
      for (const tab of drafts) closeTab(model, tab.id);
      if (model.tabs.length) storage.setItem(key, JSON.stringify({...model, used: data.used}));
      else storage.removeItem(key);
    } catch (_) { /* kaputter Eintrag: sweepModels räumt ihn weg */ }
  }
}

export function forgetModel(storage, chatId) {
  if (!chatId) return;
  try { storage.removeItem(storageKey(chatId)); } catch (_) {}
}

function freshId(model, random) {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    const id = `t${random().toString(36).slice(2, 8)}`;
    if (id.length > 2 && !model.tabs.some(tab => tab.id === id)) return id;
  }
  return `t${model.tabs.length + 1}${Date.now().toString(36)}`;
}

// Der am längsten unbenutzte Reiter, der nicht angeheftet ist und nicht in `keep` steht (ohne Zeitstempel gilt als der älteste).
function leastUsed(model, keep) {
  const free = model.tabs.filter(tab => !model.side.includes(tab.id) && !keep.includes(tab.id));
  return (free.length ? free : model.tabs).reduce((oldest, tab) => ((tab.used || 0) < (oldest.used || 0) ? tab : oldest));
}

// Ein neuer Reiter; ist der Chat bei MAX_TABS, geht dafür der am längsten unbenutzte (nicht angeheftete) Reiter.
// Ein Reiter gilt als benutzt, wenn er entsteht oder von touchTab angefasst wird.
export function addTab(model, app, view = {}, random = Math.random, now = Date.now()) {
  if (!knownApp(app)) return null;
  while (model.tabs.length >= MAX_TABS) closeTab(model, leastUsed(model, []).id);
  const tab = {id: freshId(model, random), app, view: cleanView(view), used: now};
  model.tabs.push(tab);
  return tab;
}

export function touchTab(model, id, now = Date.now()) {
  const tab = findTab(model, id);
  if (tab) tab.used = now;
}

export function findTab(model, id) {
  return model.tabs.find(tab => tab.id === id) || null;
}

// Der Reiter eines installierten Bereichs ({id, area}): je Paket einer, dazu je behaltener Ansicht einer (14c, ``tile``:
// die acht Zeichen ihrer Kachel).
/** The table tab of a project (14a): ``tile`` '' shows the open table, eight digits a kept view, „alle“ all views. */
export function tablesTab(model, random = Math.random, tile = '') {
  return model.tabs.find(tab => tab.app === 'tabellen' && (tab.view.tile || '') === tile)
    || addTab(model, 'tabellen', tile ? {tile} : {}, random);
}

export function extensionTab(model, item, random = Math.random, tile = '') {
  return model.tabs.find(tab => tab.app === 'extension' && tab.view.extension === item.id && (tab.view.tile || '') === tile)
    || addTab(model, 'extension', {extension: item.id, title: item.area?.name ?? item.area, ...(tile ? {tile} : {})}, random);
}

// Die Reiter, deren Paket nicht (mehr) unter den installierten Kennungen ist.
export function orphanedTabs(model, extensionIds) {
  return model.tabs.filter(tab => tab.app === 'extension' && !extensionIds.includes(tab.view.extension));
}

export function closeTab(model, id) {
  const index = model.tabs.findIndex(tab => tab.id === id);
  if (index < 0) return false;
  model.tabs.splice(index, 1);
  unpinTab(model, id);
  return true;
}

export function setTabView(model, id, view) {
  const tab = findTab(model, id);
  if (tab) tab.view = cleanView(view);
}

// Ein Reiter kommt rechts neben den Chat. Sind schon MAX_SIDE daneben, geht der zuerst angeheftete zurück in die Leiste.
export function pinTab(model, id) {
  if (!findTab(model, id) || model.side.includes(id)) return;
  model.side.push(id);
  while (model.side.length > MAX_SIDE) model.side.shift();
}

export function unpinTab(model, id) {
  model.side = model.side.filter(other => other !== id);
}

// Ein Reiter rückt an die Stelle index (0 = gleich hinter dem Chat, der immer vorne steht).
export function moveTab(model, id, index) {
  const from = model.tabs.findIndex(tab => tab.id === id);
  if (from < 0) return false;
  const to = Math.max(0, Math.min(model.tabs.length - 1, Math.round(Number(index) || 0)));
  if (to === from) return false;
  const [tab] = model.tabs.splice(from, 1);
  model.tabs.splice(to, 0, tab);
  return true;
}

// Die Reihenfolge aus einer Liste von Kennungen (etwa nach dem Ziehen); unbekannte fallen weg, fehlende bleiben hinten.
export function orderTabs(model, ids) {
  const wanted = ids.map(id => findTab(model, id)).filter(Boolean);
  const rest = model.tabs.filter(tab => !wanted.includes(tab));
  const next = [...new Set(wanted)].concat(rest);
  const changed = next.some((tab, index) => tab !== model.tabs[index]);
  model.tabs.splice(0, model.tabs.length, ...next);
  return changed;
}

export function tabLabel(model, tab) {
  return String(tab.view.title || CONTENT_TABS[tab.app] || TAB_APPS[tab.app].label);
}

// Der Reiter einer Anwendung in diesem Chat; gibt es mehrere, zuerst der bevorzugte (etwa der gerade sichtbare).
function tabForApp(model, app, preferId = '') {
  return model.tabs.find(tab => tab.app === app && tab.id === preferId) || model.tabs.find(tab => tab.app === app) || null;
}

// Zeigt die gemerkte Ansicht etwas anderes als das, was gewünscht wird? „Nichts“, Nein und Leer gelten als gleich.
export function viewDiffers(current, wanted) {
  const plain = value => (value === false || value === null || value === undefined ? '' : value);
  return Object.entries(wanted && typeof wanted === 'object' ? wanted : {})
    .some(([key, value]) => JSON.stringify(plain(current?.[key])) !== JSON.stringify(plain(value)));
}

// Code öffnet einen Reiter mit einer Startansicht (etwa MyAI aus einer kleinen Ansicht im Chat). Gibt es die Anwendung
// in diesem Chat noch nicht, entsteht der Reiter mit dieser Ansicht. Gibt es sie, bleibt eine vorhandene Ansicht
// (etwa eine selbst eingegebene Suche) unberührt: `offer` sagt dann, dass die Ansicht von MyAI nur angeboten wird.
// Ein Reiter, der noch nie etwas gezeigt hat (leere Ansicht), nimmt die Startansicht gleich an.
export function openOrCreate(model, app, view = {}, random = Math.random, preferId = '') {
  const existing = tabForApp(model, app, preferId);
  if (!existing) {
    const tab = addTab(model, app, view, random);
    return {tab, created: Boolean(tab), offer: false};
  }
  if (!Object.keys(existing.view || {}).length) {
    existing.view = cleanView(view);
    return {tab: existing, created: false, offer: false, adopted: true};
  }
  return {tab: existing, created: false, offer: viewDiffers(existing.view, view)};
}
