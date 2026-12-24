const MAX_KEEPALIVE_BYTES = 60 * 1024;

export function createEditorRecovery(apiBase, onStatusChange, send = fetch) {
  const drafts = new WeakMap();
  const path = doc => `${apiBase}/api/myai/documents/${doc.id}/recovery`;

  async function request(doc, suffix = '', options = {}) {
    const response = await send(path(doc) + suffix, {
      credentials: 'same-origin', cache: 'no-store', ...options,
    });
    if (!response.ok) throw new Error(`Entwurfswiederherstellung (HTTP ${response.status})`);
    return response.status === 204 ? null : await response.json();
  }

  async function persist(doc, state, keepalive) {
    clearTimeout(state.timer);
    state.timer = null;
    const snapshot = state.snapshot;
    if (state.confirmed === snapshot.sequence) return true;
    const body = JSON.stringify(snapshot);
    const useKeepalive = keepalive && new TextEncoder().encode(body).byteLength <= MAX_KEEPALIVE_BYTES;
    try {
      await request(doc, `/${state.id}`, {
        method: 'PUT', headers: { 'Content-Type': 'application/json' }, body, keepalive: useKeepalive,
      });
      if (state.snapshot === snapshot) {
        state.confirmed = snapshot.sequence;
        state.failed = false;
        onStatusChange(doc);
      }
      return true;
    } catch {
      if (state.snapshot === snapshot && state.confirmed !== snapshot.sequence) {
        state.failed = true;
        onStatusChange(doc);
      }
      return false;
    }
  }

  function checkpoint(doc, { immediate = false, keepalive = false } = {}) {
    if (!doc.revision) return Promise.resolve(false);
    let state = drafts.get(doc);
    const content = doc.content === doc.savedContent ? null : doc.content;
    if (!state) {
      if (content === null) return Promise.resolve(true);
      state = { id: crypto.randomUUID(), sequence: 0, timer: null };
      drafts.set(doc, state);
    }
    if (state.snapshot?.content !== content || state.snapshot?.revision !== doc.revision) {
      state.snapshot = { content, revision: doc.revision, sequence: ++state.sequence };
      state.failed = false;
    }
    if (immediate) return persist(doc, state, keepalive);
    if (state.timer === null && state.confirmed !== state.snapshot.sequence) {
      state.timer = setTimeout(() => void persist(doc, state, false), 240);
    }
  }

  function status(doc) {
    const state = drafts.get(doc);
    if (state?.snapshot.content !== doc.content) return '';
    if (state.confirmed === state.snapshot.sequence) return 'protected';
    return state.failed ? 'failed' : '';
  }

  return {
    checkpoint, status,
    list: doc => request(doc).then(result => result.drafts),
    read: (doc, id) => request(doc, `/${id}`),
    discard: (doc, draft) => request(doc, `/${draft.id}?sequence=${draft.sequence}`, { method: 'DELETE' }),
  };
}
