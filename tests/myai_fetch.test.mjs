import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';

const {
  CHAT_DELETED_EVENT,
  createAppFetch,
  deletedChatIdFromRequest,
  installAppFetch,
  isUnauthorizedSessionResponse,
} = await import('../myai/web/js/myaiFetch.js');

test('missing authentication triggers redirect only outside /api/auth/', async () => {
  const unauthorized = [];
  const deleted = [];
  const wrapped = createAppFetch(
    async url => ({
      ok: false,
      status: String(typeof url === 'string' ? url : url.url).includes('ok') ? 200 : 401,
    }),
    {
      onUnauthorized: (_res, input) => unauthorized.push(typeof input === 'string' ? input : input.url),
      onChatDeleted: id => deleted.push(id),
    },
  );

  await wrapped('/api/auth/login', { method: 'POST' });
  await wrapped('/api/auth/status');
  assert.deepEqual(unauthorized, []);

  await wrapped('/api/sessions');
  await wrapped(new Request('http://localhost/api/session/c1', { method: 'GET' }));
  assert.deepEqual(unauthorized, ['/api/sessions', 'http://localhost/api/session/c1']);
  assert.deepEqual(deleted, []);
  assert.equal(isUnauthorizedSessionResponse('/api/auth/2fa', { status: 401 }), false);
});

test('successful chat deletion emits only the deleted chat id, never non-chat or GET calls', async () => {
  const deleted = [];
  const unauthorized = [];
  const wrapped = createAppFetch(
    async () => ({ ok: true, status: 200 }),
    {
      onUnauthorized: () => unauthorized.push(true),
      onChatDeleted: id => deleted.push(id),
    },
  );

  await wrapped('/api/session/chat-1', { method: 'DELETE' });
  await wrapped('/api/myai/assistant/sessions/chat%202?quiet=1', { method: 'delete' });
  await wrapped(new Request('http://localhost/api/session/chat-3', { method: 'DELETE' }));
  await wrapped('/api/session/chat-4', { method: 'GET' });
  await wrapped('/api/notes/note-1', { method: 'DELETE' });

  assert.deepEqual(deleted, ['chat-1', 'chat 2', 'chat-3']);
  assert.deepEqual(unauthorized, []);
});

test('rejected or failed chat deletion never fires deletion and 401 still signals missing auth', async () => {
  const deleted = [];
  const unauthorized = [];
  const statuses = [403, 409, 404, 500, 401];
  const wrapped = createAppFetch(
    async () => {
      if (!statuses.length) throw new Error('network down');
      const status = statuses.shift();
      return { ok: status >= 200 && status < 300, status };
    },
    {
      onUnauthorized: (_res, input) => unauthorized.push(input),
      onChatDeleted: id => deleted.push(id),
    },
  );

  for (const id of ['starred', 'running', 'missing', 'broken']) {
    const response = await wrapped(`/api/session/${id}`, { method: 'DELETE' });
    assert.equal(response.ok, false);
  }
  assert.deepEqual(deleted, []);
  assert.deepEqual(unauthorized, []);

  await wrapped('/api/session/no-auth', { method: 'DELETE' });
  assert.deepEqual(deleted, []);
  assert.deepEqual(unauthorized, ['/api/session/no-auth']);

  await assert.rejects(() => wrapped('/api/session/offline', { method: 'DELETE' }), /network down/);
  assert.deepEqual(deleted, []);
  assert.equal(deletedChatIdFromRequest('/api/session/x', { method: 'DELETE' }, { ok: false, status: 403 }), '');
});

test('installAppFetch wraps window.fetch once and myaiTabs.js never overrides window.fetch', async () => {
  const events = [];
  const prevWindow = globalThis.window;
  const prevCustomEvent = globalThis.CustomEvent;
  globalThis.CustomEvent = class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  };
  const fakeWindow = {
    location: { href: '/' },
    fetch: async () => ({ ok: true, status: 200 }),
    dispatchEvent(event) { events.push(event); },
  };
  globalThis.window = fakeWindow;
  try {
    const first = installAppFetch(fakeWindow);
    const second = installAppFetch(fakeWindow);
    assert.equal(first, second);
    await fakeWindow.fetch('/api/session/c99', { method: 'DELETE' });
    assert.deepEqual(events.map(e => [e.type, e.detail]), [[CHAT_DELETED_EVENT, { id: 'c99' }]]);
  } finally {
    globalThis.window = prevWindow;
    globalThis.CustomEvent = prevCustomEvent;
  }

  const tabsSource = await readFile(new URL('../myai/web/js/myaiTabs.js', import.meta.url), 'utf8');
  assert.equal(tabsSource.includes('window.fetch'), false);
});
