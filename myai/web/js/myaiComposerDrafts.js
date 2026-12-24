// The server stores drafts in the signed-in device profile.
// ``withheld(text)``: a text that is never stored; an empty draft takes its place (in the chat: a key typed after „/“).
export function initComposerDrafts({input, notice, request = fetch, delay = 250, kind = 'chat', withheld = () => false}) {
  const endpoint = '/api/myai/assistant/composer-draft';
  const query = id => {
    const params = new URLSearchParams();
    if (kind !== 'chat') params.set('kind', kind);
    if (id !== null) params.set('session_id', id);
    return params.size ? endpoint + '?' + params : endpoint;
  };
  const drafts = new Map();
  let active = null;
  let rendering = false;

  function tell(draft, message) {
    if (active !== draft) return;
    notice.textContent = message;
    notice.hidden = !message;
  }

  // While a message is on its way its text stays stored, but the input is empty.
  const visible = draft => (draft.onItsWay ? '' : draft.text ?? '');

  function render(draft) {
    if (active !== draft || input.value === visible(draft)) return;
    rendering = true;
    try {
      input.value = visible(draft);
      input.dispatchEvent(new Event('input', {bubbles: true}));
    } finally {
      rendering = false;
    }
  }

  function load(draft) {
    if (draft.loaded || draft.local) return Promise.resolve(true);
    if (draft.loading) return draft.loading;
    const url = query(draft.id);
    draft.loading = Promise.resolve().then(async () => {
      try {
        const response = await request(url, {credentials: 'same-origin', cache: 'no-store'});
        if (!response.ok) throw new Error();
        const stored = await response.json();
        draft.revision = stored.revision;
        draft.saved = stored.text;
        draft.loaded = true;
        if (draft.text === undefined) {
          draft.text = stored.text;
          render(draft);
        } else if (stored.text && draft.text !== stored.text) {
          // Never replace a stored draft if the user has already typed here.
          draft.conflict = true;
          tell(draft, 'Ein anderer Entwurf ist bereits gespeichert. Deine Eingabe bleibt hier im Eingabefeld.');
        }
        return true;
      } catch (_) {
        tell(draft, 'Lokaler Entwurf konnte nicht geladen werden.');
        return false;
      } finally {
        draft.loading = null;
      }
    });
    return draft.loading;
  }

  async function flush(draft = active, keepalive = false) {
    if (!draft) return false;
    clearTimeout(draft.timer);
    if (draft.local) return true;
    if (!draft.loaded && !await load(draft)) return false;
    if (draft.conflict) return false;
    // A withheld text is stored as an empty draft (once): what was stored while it was typed goes too.
    const text = draft.text !== undefined && withheld(draft.text) ? '' : draft.text;
    const pending = draft.writing;
    if (text === undefined || (!pending && text === draft.saved)) return true;
    const sequence = draft.sequence + 1;
    const body = JSON.stringify({session_id: draft.id, text, expected_revision: draft.revision,
      writer: draft.writer, sequence});
    const short = keepalive && new TextEncoder().encode(body).length < 60 * 1024;
    if (pending?.text === text && (!short || pending.keepalive)) return pending.promise;
    if (pending && !short) {
      await pending.promise;
      return flush(draft, keepalive);
    }
    draft.sequence = sequence;
    const write = {text, keepalive: short, promise: null};
    draft.writing = write;
    write.promise = Promise.resolve().then(async () => {
      try {
        const response = await request(query(null), {
          method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body,
          keepalive: short,
        });
        if (response.status === 409) {
          if (sequence !== draft.sequence) return true;
          draft.conflict = true;
          tell(draft, 'Entwurf wurde in einem anderen Fenster geändert. Deine Eingabe bleibt hier im Eingabefeld.');
          return false;
        }
        // 413/422: more text than a draft may hold; say that instead of a vague failure.
        if (!response.ok) throw Object.assign(new Error(), {tooLong: [413, 422].includes(response.status)});
        const stored = await response.json();
        if (sequence > draft.confirmed) {
          draft.saved = stored.text;
          draft.revision = stored.revision;
          draft.confirmed = sequence;
        }
        if (sequence === draft.sequence && draft.text === text) tell(draft, '');
        return true;
      } catch (error) {
        if (sequence === draft.sequence) tell(draft, error?.tooLong
          ? 'Dieser Text ist zu lang, um ihn als Entwurf zu sichern. Er bleibt im Eingabefeld, solange diese Seite offen ist.'
          : 'Entwurf konnte nicht gespeichert werden. Deine Eingabe bleibt im Eingabefeld.');
        return false;
      } finally {
        if (draft.writing === write) draft.writing = null;
      }
    });
    return write.promise;
  }

  function create(id, text) {
    const draft = {id, text, writer: crypto.randomUUID().replaceAll('-', ''), sequence: 0, confirmed: 0};
    drafts.set(id, draft);
    return draft;
  }

  /** This message leaves the input; its text stays stored until `sent`, or comes back with `release`. */
  function sending(message) {
    if (active) Object.assign(active, {text: message, onItsWay: true});
  }

  function release(id, message) {
    let draft = drafts.get(id);
    if (!draft) draft = create(id, message);
    if (!draft.onItsWay && draft.text) return false;
    change(draft, message);
    render(draft);
    return true;
  }

  /** A further new chat, next to the one whose draft is stored (id null): its draft stays in this window. */
  function aside(key) {
    return Object.assign(create(key, ''), {local: true});
  }

  /** A new chat whose message is still on its way makes room for the next new one (id null); it goes on as ``key``. */
  function detach(key) {
    const own = aside(key);
    const draft = drafts.get(null);
    if (!draft) return;
    Object.assign(own, {text: draft.text ?? '', onItsWay: draft.onItsWay, detached: draft});
    if (active === draft) active = own;
    // Until the next new chat holds a text of its own, the stored draft still keeps the one on its way.
    clearTimeout(draft.timer);
    Object.assign(draft, {text: '', onItsWay: false});
  }

  function show(id, carry) {
    if (active?.id === id) return load(active);
    if (active) {
      const previous = active;
      void flush(previous, true).then(saved => {
        if (!carry && saved && active !== previous && drafts.get(previous.id) === previous && !previous.onItsWay &&
            !previous.local && previous.text === previous.saved) drafts.delete(previous.id);
      });
    }
    const draft = drafts.get(id) || create(id, carry);
    active = draft;
    tell(draft, draft.conflict ? 'Deine Eingabe bleibt hier im Eingabefeld. Ein anderer Entwurf ist gespeichert.' : '');
    render(draft);
    return load(draft);
  }

  /** The text of a new chat whose draft stays in this window, or its text from before the page was loaded again. */
  function own(key, text) {
    if (text !== undefined) Object.assign(aside(key), {text});
    const draft = drafts.get(key);
    return draft?.local && !withheld(visible(draft)) ? visible(draft) : '';
  }

  /** What stands in the input of this chat, without showing it. */
  async function peek(id) {
    const draft = drafts.get(id);
    if (draft && draft.text !== undefined) return visible(draft);
    try {
      const response = await request(query(id), {credentials: 'same-origin', cache: 'no-store'});
      return response.ok ? (await response.json()).text || '' : '';
    } catch (_) { return ''; }
  }

  function change(draft, text) {
    draft.text = text;
    draft.onItsWay = false;
    clearTimeout(draft.timer);
    draft.timer = setTimeout(() => { void flush(draft); }, delay);
  }

  function sent(from, message, to) {
    const draft = drafts.get(from);
    if (!draft) return;
    const stored = draft.detached;
    draft.onItsWay = false;
    if (draft.text === message) {
      change(draft, '');
      render(draft);
      void flush(draft, true);
    }
    giveUp(stored, message);
    move(from, to);
  }

  // The stored draft of a detached chat belongs to the next new chat by now: the text that went on leaves it too.
  function giveUp(stored, text) {
    if (stored && stored.saved === text && !stored.text) void flush(stored, true);
  }

  function move(from, to) {
    const draft = drafts.get(from);
    if (!draft || from === to) return;
    if (draft !== active) {
      // The chat is not on screen: its draft goes along unseen.
      if (draft.local) drafts.delete(from);
      if (!draft.text || drafts.has(to)) return;
      const target = create(to, draft.text);
      void flush(target, true).then(saved => {
        if (!saved || target.saved !== draft.text) return;
        giveUp(draft.detached, draft.text);
        if (!draft.local) { change(draft, ''); void flush(draft, true); }
      });
      return;
    }
    const carry = draft.text;
    show(to, carry);
    const target = active;
    if (carry && target.text === carry) {
      // Keep the source until the carried text was confirmed for the new chat.
      void flush(target, true).then(saved => {
        if (saved && target.saved === carry && draft.text === carry && active !== draft) {
          giveUp(draft.detached, carry);
          change(draft, '');
          render(draft);
          void flush(draft, true);
        }
      });
    }
  }

  input.addEventListener('input', () => {
    if (!rendering && active) change(active, input.value);
  });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) void flush(active, true);
  });
  window.addEventListener('pagehide', () => { void flush(active, true); });
  // Read the stored draft again when nothing here is unsaved, or after a conflict: the stored
  // draft wins, so a draft changed in another window does not stay locked here.
  function reload() {
    const draft = active;
    if (!draft) return Promise.resolve(false);
    const unsaved = draft.writing || (draft.text !== undefined && draft.text !== draft.saved);
    if (draft.loading || (!draft.conflict && (unsaved || !draft.loaded))) return load(draft);
    clearTimeout(draft.timer);
    draft.conflict = false;
    draft.loaded = false;
    draft.text = undefined;
    tell(draft, '');
    return load(draft);
  }

  /** A message of a chat that is not on screen was stored before the page was loaded again: its draft is used up. */
  async function settle(id, message) {
    const draft = drafts.get(id) || create(id);
    if (await load(draft) && draft.text === message) { change(draft, ''); render(draft); void flush(draft, true); }
  }

  const isSaved = () => !!active && (active.local || (active.loaded && !active.conflict && !active.writing
    && (active.text === undefined || active.text === active.saved)));
  return {show, peek, own, ready: () => (active ? load(active) : Promise.resolve(false)), sending, sent, release, aside, detach, settle, move, reload, isSaved, saveNow: () => flush(active, true)};
}
