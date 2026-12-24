import test from 'node:test';
import assert from 'node:assert/strict';

function installDom(t, {initialMessage = 'Mein Entwurf'} = {}) {
  const prev = {window: globalThis.window, document: globalThis.document, localStorage: globalThis.localStorage, MutationObserver: globalThis.MutationObserver, fetch: globalThis.fetch};
  const makeNode = (tag) => {
    const attrs = new Map();
    const listeners = new Map();
    const node = {
      tagName: String(tag).toUpperCase(),
      className: '',
      classList: { contains: () => false, add() {}, remove() {}, toggle() {} },
      children: [],
      dataset: {},
      style: {},
      disabled: false,
      checked: false,
      type: '',
      value: '',
      placeholder: '',
      textContent: '',
      id: '',
      tabIndex: 0,
      isConnected: false,
      parentElement: null,
      setAttribute(name, value) { attrs.set(name, String(value)); },
      getAttribute(name) { return attrs.has(name) ? attrs.get(name) : null; },
      addEventListener(name, fn) {
        if (!listeners.has(name)) listeners.set(name, []);
        listeners.get(name).push(fn);
      },
      async dispatch(name, event = {}) {
        for (const fn of listeners.get(name) || []) await fn({preventDefault() {}, ...event, target: node});
      },
      click() { return node.dispatch('click'); },
      appendChild(child) {
        child.parentElement = node;
        child.isConnected = node.isConnected;
        const mark = (n, connected) => {
          n.isConnected = connected;
          for (const c of n.children || []) mark(c, connected);
        };
        mark(child, node.isConnected);
        node.children.push(child);
        return child;
      },
      remove() {
        if (node.parentElement) {
          node.parentElement.children = node.parentElement.children.filter((c) => c !== node);
        }
        node.parentElement = null;
        const mark = (n) => { n.isConnected = false; for (const c of n.children || []) mark(c); };
        mark(node);
      },
      scrollIntoView() {},
      focus() {},
      querySelectorAll(selector) {
        const out = [];
        const walk = (n) => {
          for (const c of n.children || []) {
            if (matches(c, selector)) out.push(c);
            walk(c);
          }
        };
        walk(node);
        return out;
      },
    };
    Object.defineProperty(node, 'innerHTML', {
      get() { return node._html || ''; },
      set(val) { node._html = String(val); node.textContent = String(val); },
    });
    return node;
  };

  function matches(node, selector) {
    return selector.split(',').some((part) => {
      const s = part.trim();
      if (s === '.ask-user-card') return node.className.split(/\s+/).includes('ask-user-card');
      if (s === 'button') return node.tagName === 'BUTTON';
      if (s === 'input') return node.tagName === 'INPUT';
      if (s === '.ask-user-option input:checked') {
        return node.tagName === 'INPUT' && node.checked && node.parentElement?.className.split(/\s+/).includes('ask-user-option');
      }
      return false;
    });
  }

  const chatHistory = makeNode('div');
  chatHistory.id = 'chat-history';
  chatHistory.isConnected = true;
  const messageBox = makeNode('textarea');
  messageBox.id = 'message';
  messageBox.value = initialMessage;
  messageBox.isConnected = true;
  const sendBtn = makeNode('button');
  sendBtn.className = 'send-btn';
  let sendBtnClicks = 0;
  sendBtn.addEventListener('click', () => { sendBtnClicks += 1; });

  globalThis.localStorage = {getItem: () => null, setItem() {}, removeItem() {}};
  globalThis.MutationObserver = class { observe() {} disconnect() {} };
  globalThis.fetch = async () => ({ok: false, json: async () => ({})});
  globalThis.window = {
    addEventListener() {},
    removeEventListener() {},
    innerWidth: 1280,
    innerHeight: 850,
    matchMedia: () => ({matches: false, addEventListener() {}, removeEventListener() {}}),
    location: {origin: 'http://127.0.0.1'},
  };
  globalThis.document = {
    body: makeNode('body'),
    head: makeNode('head'),
    documentElement: makeNode('html'),
    readyState: 'complete',
    createElement: makeNode,
    addEventListener() {},
    removeEventListener() {},
    getElementById: (id) => ({'chat-history': chatHistory, message: messageBox})[id] || null,
    querySelector: (selector) => (selector === '.send-btn' ? sendBtn : null),
    querySelectorAll: () => [],
  };

  t.after(() => Object.assign(globalThis, prev));
  return {chatHistory, messageBox, sendBtnClicks: () => sendBtnClicks};
}

test('ask_user choice card binds to its session, preserves composer draft, and handles option/skip/multi', async (t) => {
  const dom = installDom(t, {initialMessage: 'Wichtiger Entwurf im Chat'});
  const {renderAskUserCard, setAskUserHandler, removeAskUserCards} = await import('../myai/web/js/chatRenderer.js');

  let activeId = 'chat-a';
  let runningId = '';
  const sent = [];
  let nextOutcome = true;
  setAskUserHandler({
    activeSessionId: () => activeId,
    isSessionRunning: (id) => runningId && id === runningId,
    send: async (text, {sessionId, cardChoice}) => {
      if (nextOutcome instanceof Error) throw nextOutcome;
      if (nextOutcome === false || (nextOutcome && typeof nextOutcome === 'object' && nextOutcome.ok === false)) {
        return nextOutcome;
      }
      sent.push({sessionId, text, cardChoice});
      return true;
    },
  });
  t.after(() => setAskUserHandler(null));

  const payload = {
    question: 'Welcher Schwerpunkt?',
    options: [{label: 'Lokal', description: 'Stammkunden'}, {label: 'Online'}],
    multi: false,
  };

  // Wrong active session or running session must not mount a choice card.
  assert.equal(renderAskUserCard(payload, {sessionId: 'chat-b'}), null);
  runningId = 'chat-a';
  assert.equal(renderAskUserCard(payload, {sessionId: 'chat-a'}), null);
  runningId = '';
  assert.equal(dom.chatHistory.children.length, 0);

  // Matching session mounts card, keeps draft intact, and clicking option routes to chat-a with cardChoice=true.
  const cardA = renderAskUserCard(payload, {sessionId: 'chat-a'});
  assert.ok(cardA);
  assert.equal(cardA.dataset.sessionId, 'chat-a');
  const buttons = cardA.children.find((c) => c.className === 'ask-user-options').children;
  await buttons[0].click();
  assert.deepEqual(sent, [{sessionId: 'chat-a', text: 'Lokal', cardChoice: true}]);
  assert.equal(dom.messageBox.value, 'Wichtiger Entwurf im Chat');
  assert.equal(dom.sendBtnClicks(), 0);
  assert.equal(cardA.isConnected, false);

  // Failed send (structured error and rejection) unhides card, keeps typed text/choices, and shows German error.
  const cardFail = renderAskUserCard({...payload, multi: true}, {sessionId: 'chat-a'});
  const failChecks = cardFail.children.find((c) => c.className === 'ask-user-options').children.map((row) => row.children[0]);
  failChecks[0].checked = true;
  const failOther = cardFail.children.find((c) => c.className === 'ask-user-other');
  const failInput = failOther.children[0];
  const failSend = failOther.children[1].children[0];
  const failSkip = failOther.children[1].children[1];
  const failError = cardFail.children.find((c) => c.className === 'ask-user-error');
  failInput.value = 'Eigener Entwurf';
  nextOutcome = {ok: false, error: 'Verbindung zum Server fehlgeschlagen. Bitte erneut versuchen.'};
  await failSend.click();
  assert.equal(cardFail.isConnected, true);
  assert.equal(cardFail.hidden, false);
  assert.equal(failSend.disabled, false);
  assert.equal(failInput.value, 'Eigener Entwurf');
  assert.equal(failChecks[0].checked, true);
  assert.equal(failError.hidden, false);
  assert.equal(failError.textContent, 'Verbindung zum Server fehlgeschlagen. Bitte erneut versuchen.');

  nextOutcome = new Error('Netzwerkfehler im Test');
  await failSkip.click();
  assert.equal(cardFail.isConnected, true);
  assert.equal(cardFail.hidden, false);
  assert.equal(failSkip.disabled, false);
  assert.equal(failError.hidden, false);
  assert.equal(failError.textContent, 'Netzwerkfehler im Test');

  // Retrying skips cleanly, preserves composer draft, and clears the card.
  assert.equal(failSkip.textContent, 'Überspringen');
  nextOutcome = true;
  await failSkip.click();
  assert.deepEqual(sent.at(-1), {sessionId: 'chat-a', text: 'Überspringen', cardChoice: true});
  assert.equal(cardFail.isConnected, false);
  assert.equal(dom.messageBox.value, 'Wichtiger Entwurf im Chat');

  // Multi-select combines checked choices and typed text, setting cardChoice=false only when free text is present.
  const cardMulti = renderAskUserCard({...payload, multi: true}, {sessionId: 'chat-a'});
  const checkboxes = cardMulti.children.find((c) => c.className === 'ask-user-options').children.map((row) => row.children[0]);
  checkboxes[1].checked = true;
  const otherRow = cardMulti.children.find((c) => c.className === 'ask-user-other');
  const otherInput = otherRow.children[0];
  const otherSend = otherRow.children[1].children[0];
  await otherSend.click();
  assert.deepEqual(sent.at(-1), {sessionId: 'chat-a', text: 'Online', cardChoice: true});

  const cardCustom = renderAskUserCard({...payload, multi: true}, {sessionId: 'chat-a'});
  const cb2 = cardCustom.children.find((c) => c.className === 'ask-user-options').children.map((row) => row.children[0]);
  cb2[1].checked = true;
  const row2 = cardCustom.children.find((c) => c.className === 'ask-user-other');
  row2.children[0].value = 'Newsletter';
  await row2.children[1].children[0].click();
  assert.deepEqual(sent.at(-1), {sessionId: 'chat-a', text: 'Online, Newsletter', cardChoice: false});
  assert.equal(dom.messageBox.value, 'Wichtiger Entwurf im Chat');
  removeAskUserCards(dom.chatHistory);
});
