import test from 'node:test';
import assert from 'node:assert/strict';

const {
  CHAT_TAB, GRACE_MS, MAX_CHATS, MAX_SIDE, MAX_TABS, PIN_WIDTH_KEY, TAB_APPS, addTab, closeTab, emptyModel, extensionTab, findTab, forgetModel, loadModel, moveTab,
  openOrCreate, orderTabs, orphanedTabs, parseModel, pickSetting, pinTab, replaceStoredDocument, saveModel, setTabView, storageKey, sweepDrafts, sweepModels, tabLabel, touchModel,
  touchTab, unpinTab, viewDiffers,
} = await import('../myai/web/js/myaiTabsModel.js');

function memoryStorage() {
  const items = new Map();
  return {
    items,
    getItem: key => (items.has(key) ? items.get(key) : null),
    setItem: (key, value) => { items.set(key, String(value)); },
    removeItem: key => { items.delete(key); },
    get length() { return items.size; },
    key: index => [...items.keys()][index] ?? null,
  };
}

test('an old chat without an entry shows only the chat tab', () => {
  const storage = memoryStorage();
  assert.deepEqual(loadModel(storage, 'old-chat'), emptyModel());
  assert.deepEqual(loadModel(storage, null), emptyModel());
});

test('tabs and their views survive saving and loading per chat', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const mail = addTab(model, 'mail', {query: 'Klara', folder: 'all'});
  addTab(model, 'calendar', {view: 'month', date: '2026-12-01'});
  pinTab(model, mail.id);
  saveModel(storage, 'chat-a', model);
  const loaded = loadModel(storage, 'chat-a');
  assert.deepEqual(loaded.tabs.map(tab => tab.app), ['mail', 'calendar']);
  assert.deepEqual(loaded.tabs[0].view, {query: 'Klara', folder: 'all'});
  assert.deepEqual(loaded.side, [mail.id]);
  assert.deepEqual(loadModel(storage, 'chat-b'), emptyModel(), 'another chat keeps its own tabs');
});

test('a chat without tabs leaves no entry, a deleted chat loses its entry', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const tab = addTab(model, 'tasks');
  saveModel(storage, 'chat-a', model);
  assert.equal(storage.items.size, 1);
  closeTab(model, tab.id);
  saveModel(storage, 'chat-a', model);
  assert.equal(storage.items.size, 0);
  saveModel(storage, 'chat-b', Object.assign(emptyModel(), {tabs: [{id: 'tb1', app: 'mail', view: {}}]}));
  forgetModel(storage, 'chat-b');
  assert.equal(storage.items.size, 0);
});

test('broken, foreign or oversized entries are cleaned', () => {
  assert.deepEqual(parseModel('not json'), emptyModel());
  assert.deepEqual(parseModel('{"tabs": 3}'), emptyModel());
  const parsed = parseModel({tabs: [
    {id: 'ok1', app: 'mail', view: {query: 'x'}},
    {id: 'ok1', app: 'mail', view: {}},
    {id: 'chat', app: 'mail', view: {}},
    {id: 'bad id!', app: 'mail', view: {}},
    {id: 'ok2', app: 'unknown', view: {}},
    {id: 'ok3', app: 'documents', view: 'text'},
    {id: 'ok4', app: 'calendar', view: {note: 'x'.repeat(5000)}},
  ], side: ['missing', 'ok1', 'ok1', 7]});
  assert.deepEqual(parsed.tabs.map(tab => tab.id), ['ok1', 'ok3', 'ok4']);
  assert.deepEqual(parsed.tabs[1].view, {});
  assert.deepEqual(parsed.tabs[2].view, {});
  assert.deepEqual(parsed.side, ['ok1'], 'only known tabs, each once');
  assert.deepEqual(parseModel({tabs: [{id: 'a1', app: 'mail'}, {id: 'a2', app: 'calendar'}, {id: 'a3', app: 'tasks'}],
    side: ['a1', 'a2', 'a3']}).side, ['a1', 'a2'], 'at most two beside the chat');
});

test('the same application can have several tabs, up to MAX_TABS', () => {
  const model = emptyModel();
  for (let index = 0; index < MAX_TABS; index += 1) addTab(model, 'mail');
  assert.equal(model.tabs.length, MAX_TABS);
  assert.equal(new Set(model.tabs.map(tab => tab.id)).size, MAX_TABS);
  assert.equal(tabLabel(model, model.tabs[0]), 'Mail');
  assert.equal(tabLabel(model, model.tabs[1]), 'Mail');
  const single = emptyModel();
  addTab(single, 'calendar');
  assert.equal(tabLabel(single, single.tabs[0]), 'Kalender');
  assert.equal(addTab(single, 'unknown'), null);
  assert.deepEqual(Object.keys(TAB_APPS), ['mail', 'calendar', 'tasks', 'documents', 'contacts', 'gallery', 'brain', 'automations', 'terminal']);
  assert.deepEqual(Object.values(TAB_APPS).map(app => app.label), ['Mail', 'Kalender', 'To-dos', 'Dokumente', 'Kontakte', 'Galerie', 'Wissen und Verhalten', 'Automationen', 'Terminal']);
});

test('up to two tabs stand beside the chat; a third replaces the first pinned, closing releases', () => {
  assert.equal(MAX_SIDE, 2);
  const model = emptyModel();
  const first = addTab(model, 'mail');
  const second = addTab(model, 'calendar');
  const third = addTab(model, 'tasks');
  pinTab(model, first.id);
  pinTab(model, second.id);
  pinTab(model, first.id);
  assert.deepEqual(model.side, [first.id, second.id], 'pinning again changes nothing');
  pinTab(model, third.id);
  assert.deepEqual(model.side, [second.id, third.id], 'the first pinned goes back into the bar');
  pinTab(model, 'unknown');
  assert.deepEqual(model.side, [second.id, third.id]);
  unpinTab(model, second.id);
  assert.deepEqual(model.side, [third.id]);
  assert.equal(closeTab(model, third.id), true);
  assert.deepEqual(model.side, []);
  assert.equal(closeTab(model, third.id), false);
});

// O1 3b: Reiter lassen sich verschieben; die Reihenfolge bleibt nach dem Neuladen.
test('tabs move by keyboard steps and by dragging, and keep their order after loading', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const [mail, calendar, tasks] = ['mail', 'calendar', 'tasks'].map(app => addTab(model, app));
  assert.equal(moveTab(model, tasks.id, 0), true);
  assert.deepEqual(model.tabs.map(tab => tab.app), ['tasks', 'mail', 'calendar']);
  assert.equal(moveTab(model, tasks.id, -1), false, 'the first stays first (the chat is always in front of it)');
  assert.equal(moveTab(model, 'unknown', 1), false);
  assert.equal(moveTab(model, mail.id, 99), true);
  assert.deepEqual(model.tabs.map(tab => tab.app), ['tasks', 'calendar', 'mail']);
  assert.equal(orderTabs(model, [CHAT_TAB, calendar.id, 'gone', mail.id]), true);
  assert.deepEqual(model.tabs.map(tab => tab.app), ['calendar', 'mail', 'tasks'], 'unknown ids drop out, missing ones stay behind');
  assert.equal(orderTabs(model, [calendar.id, mail.id, tasks.id]), false, 'the same order is no change');
  pinTab(model, tasks.id);
  saveModel(storage, 'chat-a', model);
  const loaded = loadModel(storage, 'chat-a');
  assert.deepEqual(loaded.tabs.map(tab => tab.app), ['calendar', 'mail', 'tasks']);
  assert.deepEqual(loaded.side, [tasks.id]);
});

test('an entry from before (one pinned tab) still loads', () => {
  const parsed = parseModel(JSON.stringify({v: 1, tabs: [{id: 'tm', app: 'mail', view: {}}, {id: 'tk', app: 'calendar', view: {}}],
    pinned: 'tk'}));
  assert.deepEqual(parsed.side, ['tk']);
  assert.equal(parsed.v, 2);
  assert.equal('pinned' in parsed, false);
});

test('code opens a tab with a start view; an existing view of the person is only offered a change, never overwritten', () => {
  const model = emptyModel();
  const first = openOrCreate(model, 'mail', {query: 'Klara'});
  assert.equal(first.created, true);
  assert.deepEqual(first.tab.view, {query: 'Klara'});
  assert.equal(first.offer, false);
  setTabView(model, first.tab.id, {query: 'meine eigene Suche', folder: 'inbox'});
  const again = openOrCreate(model, 'mail', {query: 'Klara'});
  assert.equal(again.created, false);
  assert.equal(again.tab.id, first.tab.id);
  assert.equal(again.offer, true, 'the person typed another search: MyAI offers its view in the tab');
  assert.deepEqual(again.tab.view, {query: 'meine eigene Suche', folder: 'inbox'}, 'a search the person typed is never overwritten');
  const same = openOrCreate(model, 'mail', {query: 'meine eigene Suche'});
  assert.equal(same.offer, false, 'the same search needs no offer');
  assert.equal(model.tabs.length, 1);
  assert.deepEqual(openOrCreate(model, 'unknown'), {tab: null, created: false, offer: false});
});

test('a tab that never showed anything takes the start view at once', () => {
  const model = emptyModel();
  const tab = addTab(model, 'calendar');
  const result = openOrCreate(model, 'calendar', {view: 'week', date: '2026-12-07'});
  assert.equal(result.tab.id, tab.id);
  assert.deepEqual([result.created, result.offer, result.adopted], [false, false, true]);
  assert.deepEqual(tab.view, {view: 'week', date: '2026-12-07'});
});

test('„nothing“, no and empty are the same view', () => {
  assert.equal(viewDiffers({unread: false}, {unread: false, query: ''}), false);
  assert.equal(viewDiffers({}, {unread: true}), true);
  assert.equal(viewDiffers({query: 'x'}, {}), false);
});

// Ein früher gespeicherter Reiter „Projekt“ fällt weg.
test('a stored project tab from before is dropped', () => {
  const parsed = parseModel(JSON.stringify({v: 1, projectClosed: true, tabs: [
    {id: 'ta', app: 'project', view: {}}, {id: 'tc', app: 'mail', view: {}}], pinned: 'ta'}));
  assert.deepEqual(parsed.tabs.map(tab => tab.id), ['tc']);
  assert.deepEqual(Object.keys(parsed).sort(), ['side', 'tabs', 'v']);
  assert.deepEqual(parsed.side, []);
  assert.equal(addTab(parsed, 'project'), null);
});

test('a new tab takes only the named settings from the view used last', () => {
  const view = {view: 'month', date: '2026-12-01', search: 'Zahnarzt', hiddenCals: ['a', 'b'], important: false};
  assert.deepEqual(pickSetting(view, ['view', 'hiddenCals', 'important']), {view: 'month', hiddenCals: ['a', 'b'], important: false});
  assert.deepEqual(pickSetting(view, ['folder']), {});
  assert.deepEqual(pickSetting(null, ['view']), {});
  assert.deepEqual(pickSetting(view), {});
});

test('lists of hidden calendars survive saving and loading per tab', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const first = addTab(model, 'calendar', {view: 'week', hiddenCals: ['x1'], hiddenTypes: [], important: false});
  const second = addTab(model, 'calendar', {view: 'week', hiddenCals: ['x2', 'x3'], hiddenTypes: ['work'], important: true});
  saveModel(storage, 'chat-c', model);
  const loaded = loadModel(storage, 'chat-c');
  assert.deepEqual(findTab(loaded, first.id).view.hiddenCals, ['x1']);
  assert.deepEqual(findTab(loaded, second.id).view, {view: 'week', hiddenCals: ['x2', 'x3'], hiddenTypes: ['work'], important: true});
});

const entryOf = (storage, chat) => JSON.parse(storage.getItem(storageKey(chat)));
function saveChat(storage, chat, now) {
  const model = emptyModel();
  addTab(model, 'mail');
  saveModel(storage, chat, model, now);
}

test('a 13th tab pushes out the longest unused one, never a pinned one, and the chat tab is no tab', () => {
  assert.equal(MAX_TABS, 12);
  const model = emptyModel();
  const first = addTab(model, 'mail', {}, Math.random, 1000);
  pinTab(model, first.id);
  const second = addTab(model, 'calendar', {}, Math.random, 1001);
  for (let index = 0; index < 10; index += 1) addTab(model, 'tasks', {}, Math.random, 2000 + index);
  assert.equal(model.tabs.length, 12);
  touchTab(model, second.id, 5000);
  const added = addTab(model, 'documents', {}, Math.random, 6000);
  assert.equal(model.tabs.length, 12);
  assert.ok(findTab(model, first.id), 'the pinned tab stays although it is oldest');
  assert.ok(findTab(model, second.id), 'a used tab stays');
  assert.ok(findTab(model, added.id));
  assert.equal(findTab(model, 'chat'), null);
  assert.ok(!model.tabs.some(tab => tab.used === 2000), 'the oldest unpinned tab went');
  assert.deepEqual(model.side, [first.id]);
});

test('an entry from before with more than 12 tabs keeps the newest ones when loaded', () => {
  const tabs = Array.from({length: 20}, (_, index) => ({id: `t${index}`, app: 'mail', view: {}, ...(index >= 10 ? {used: index} : {})}));
  const model = parseModel({v: 2, tabs, side: ['t0', 't19']});
  assert.equal(model.tabs.length, 12);
  assert.ok(model.tabs.some(tab => tab.id === 't19'));
  assert.deepEqual(model.side, ['t0', 't19'].filter(id => model.tabs.some(tab => tab.id === id)));
});

test('only the 100 chats used last keep their tabs; the one being saved always stays', () => {
  const storage = memoryStorage();
  for (let index = 0; index < MAX_CHATS; index += 1) saveChat(storage, `chat-${index}`, 10_000 + index);
  assert.equal(storage.items.size, MAX_CHATS);
  saveChat(storage, 'chat-101', 20_000);
  assert.equal(storage.items.size, MAX_CHATS);
  assert.equal(storage.getItem(storageKey('chat-0')), null, 'the oldest chat lost its entry');
  assert.ok(storage.getItem(storageKey('chat-1')));
  assert.equal(entryOf(storage, 'chat-101').used, 20_000);
  // Ein sehr alter Chat, der jetzt gespeichert wird, bleibt trotzdem (er ist der zuletzt benutzte).
  saveChat(storage, 'chat-1', 30_000);
  assert.ok(storage.getItem(storageKey('chat-1')));
  assert.equal(storage.items.size, MAX_CHATS);
  // Entries without a time stamp count as old, not as broken.
  storage.setItem(storageKey('legacy'), JSON.stringify({v: 2, tabs: [{id: 'tl', app: 'mail', view: {}}], side: []}));
  saveChat(storage, 'chat-102', 40_000);
  assert.equal(storage.getItem(storageKey('legacy')), null);
  assert.equal(storage.items.size, MAX_CHATS);
});

test('opening a chat renews its time stamp without changing the tabs', () => {
  const storage = memoryStorage();
  saveChat(storage, 'chat-a', 1000);
  const before = loadModel(storage, 'chat-a');
  touchModel(storage, 'chat-a', 9000);
  assert.equal(entryOf(storage, 'chat-a').used, 9000);
  assert.deepEqual(loadModel(storage, 'chat-a'), before);
  touchModel(storage, 'no-entry', 9000);
  assert.equal(storage.getItem(storageKey('no-entry')), null);
});

test('with the complete chat list, entries of vanished chats and broken entries go; the width setting stays', () => {
  const storage = memoryStorage();
  const now = 10 * GRACE_MS;
  saveChat(storage, 'alive', now - 5 * GRACE_MS);
  saveChat(storage, 'gone-old', now - 5 * GRACE_MS);
  saveChat(storage, 'gone-new', now - 1000);
  storage.setItem(storageKey('legacy-gone'), JSON.stringify({v: 2, tabs: [{id: 'tl', app: 'mail', view: {}}], side: []}));
  storage.setItem(storageKey('legacy-alive'), JSON.stringify({v: 2, tabs: [{id: 'tl', app: 'mail', view: {}}], side: []}));
  storage.setItem(storageKey('broken'), 'not json');
  storage.setItem(storageKey('empty'), JSON.stringify({v: 2, tabs: [], side: []}));
  storage.setItem(storageKey('alien'), JSON.stringify({tabs: [{id: 'x', app: 'unknown'}]}));
  storage.setItem(PIN_WIDTH_KEY, '{"1":[400]}');
  storage.setItem('other-key', 'x');
  const removed = sweepModels(storage, ['alive', 'legacy-alive', 'broken', 'empty'], now);
  assert.equal(removed, 5);
  assert.deepEqual([...storage.items.keys()].sort(), [PIN_WIDTH_KEY, 'myai-tabs-alive', 'myai-tabs-gone-new', 'myai-tabs-legacy-alive', 'other-key'].sort());
});

test('without a complete chat list only broken entries are removed', () => {
  const storage = memoryStorage();
  saveChat(storage, 'a', 1);
  storage.setItem(storageKey('legacy'), JSON.stringify({v: 2, tabs: [{id: 'tl', app: 'mail', view: {}}], side: []}));
  storage.setItem(storageKey('broken'), '{{');
  for (const list of [null, undefined]) {
    sweepModels(storage, list, 10 * GRACE_MS);
    assert.deepEqual([...storage.items.keys()].sort(), ['myai-tabs-a', 'myai-tabs-legacy']);
  }
  // An empty list is complete: it is not the same as none.
  assert.equal(sweepModels(storage, [], 10 * GRACE_MS), 2);
  assert.equal(storage.items.size, 0);
});

test('a new document keeps its tab in a chat that is not in front; one never stored leaves with the page', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  addTab(model, 'document', {document: 'draft:a', title: 'Neues Dokument'});
  addTab(model, 'document', {document: 'draft:b', title: 'Neues Dokument'});
  saveModel(storage, 'chat', model, 7);
  const only = emptyModel();
  addTab(only, 'document', {document: 'draft:b', title: 'Neues Dokument'});
  saveModel(storage, 'project:p', only, 7);
  replaceStoredDocument(storage, 'draft:a', 'doc-1', 'Einkauf');
  assert.deepEqual(loadModel(storage, 'chat').tabs[0].view, {document: 'doc-1', title: 'Einkauf'});
  assert.equal(JSON.parse(storage.getItem(storageKey('chat'))).used, 7);
  sweepDrafts(storage);
  assert.deepEqual(loadModel(storage, 'chat').tabs.map(tab => tab.view.document), ['doc-1']);
  assert.equal(storage.getItem(storageKey('project:p')), null);
});

test('an installed area has one project tab per package that survives reloading', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const tab = extensionTab(model, {id: 'counter', area: 'Zähler'});
  assert.equal(extensionTab(model, {id: 'counter', area: 'Zähler'}), tab);
  extensionTab(model, {id: 'other', area: 'Anderes'});
  assert.equal(model.tabs.length, 2);
  assert.equal(tabLabel(model, tab), 'Zähler');
  saveModel(storage, 'project:p1', model);
  assert.deepEqual(loadModel(storage, 'project:p1').tabs.map(item => item.view.extension), ['counter', 'other']);
  assert.deepEqual(loadModel(storage, 'project:p2'), emptyModel(), 'another project has no such tab');
  assert.deepEqual(parseModel({tabs: [{id: 'e1', app: 'extension', view: {}}]}), emptyModel(), 'without a package id');
});

test('only tabs of removed packages are orphaned', () => {
  const model = emptyModel();
  addTab(model, 'mail');
  const counter = extensionTab(model, {id: 'counter', area: 'Zähler'});
  assert.deepEqual(orphanedTabs(model, ['counter']), []);
  assert.deepEqual(orphanedTabs(model, []), [counter]);
});

test('a kept view has its own tab next to the tab of its package and keeps it after a reload', () => {
  const storage = memoryStorage();
  const model = emptyModel();
  const pkg = {id: 'beispiel', area: 'Beispiel'};
  const haupt = extensionTab(model, pkg);
  const ansicht = extensionTab(model, pkg, Math.random, 'ab12cd34');
  assert.notEqual(ansicht, haupt);
  assert.equal(extensionTab(model, pkg, Math.random, 'ab12cd34'), ansicht);
  assert.equal(extensionTab(model, pkg), haupt);
  saveModel(storage, 'project:p1', model);
  assert.deepEqual(loadModel(storage, 'project:p1').tabs.map(item => item.view.tile || ''), ['', 'ab12cd34']);
  assert.deepEqual(orphanedTabs(model, []), [haupt, ansicht], 'goes with its package');
});
