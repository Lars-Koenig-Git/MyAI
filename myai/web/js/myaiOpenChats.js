// Offene Chats: welche Chats als Reiter stehen, welcher zu sehen ist und was im Hintergrund in ihnen geschieht.
// Jeder Chat hat hier ein Objekt, das alles trägt, was nur zu ihm gehört (Antwort, Anhänge, Zitat, Modus, Modell);
// so kann nichts in einen anderen Chat geraten. Ein neuer Chat hat noch keine Kennung (id), aber immer einen `key`.

const STORE = 'myai-open-chats';
const MAX_OPEN = 20;
// Der Browser hält nur etwa sechs Verbindungen gleichzeitig offen: vier Antworten lassen Platz für alles andere.
export const MAX_ANSWERS = 4;
export const TOO_MANY = 'Es laufen schon vier Antworten. Sobald eine davon fertig ist, kannst du hier senden.';

export function createOpenChats({storage = null, onChange = () => {}} = {}) {
  let chats = [];
  let shown = null;
  let counter = 0;

  const busy = chat => Boolean(chat.run || chat.writing);
  const state = chat => (busy(chat) ? 'running' : chat.mark);
  const idle = chat => !chat.id && !busy(chat);

  function changed() {
    // Ein neuer Chat, in dem noch nichts steht, verschwindet, sobald ein anderer zu sehen ist.
    chats = chats.filter(chat => chat === shown || chat.id || busy(chat) || chat.unsent);
    try {
      const saved = list().filter(chat => chat.id).map(({id, name}) => ({id, name}));
      storage?.setItem(STORE, JSON.stringify(saved));
    } catch (_) { /* Speicher gesperrt */ }
    onChange();
  }

  function create(id = null, name = '') {
    const chat = {key: `c${++counter}`, id, name, question: '', open: true, used: 0, mark: '',
      run: null, writing: null, holds: 0, unsent: false, detached: false, uploaded: [], notice: []};
    chats.push(chat);
    return chat;
  }

  const byId = id => chats.find(chat => id && (chat.id === id || chat.run?.sessionId === id)) || null;
  const byKey = key => chats.find(chat => chat.key === key) || null;

  /** Die Reiter von links nach rechts. */
  function list() {
    return chats.filter(chat => chat.open);
  }

  // Wer zu viele Chats öffnet, verliert nur den Reiter des am längsten unbenutzten.
  function trim() {
    const spare = list().filter(chat => chat !== shown && chat.id && !busy(chat) && !chat.mark)
      .sort((a, b) => a.used - b.used);
    for (let over = list().length - MAX_OPEN; over > 0 && spare.length; over--) spare.shift().open = false;
  }

  function open(id, name = '') {
    const chat = byId(id) || create(id, name);
    if (name) chat.name = name;
    if (!chat.open) {
      chat.open = true;
      chats = [...chats.filter(other => other !== chat), chat];
    }
    chat.used = ++counter;
    trim();
    changed();
    return chat;
  }

  return {
    busy, byId, byKey, list, open,
    all: () => [...chats],
    shown: () => shown,

    /** Dieser Chat ist jetzt zu sehen. */
    show(chat) {
      shown = chat;
      if (!chats.includes(chat)) chats.push(chat);
      chat.open = true;
      chat.mark = '';
      chat.used = ++counter;
      trim();
      changed();
    },

    /** Der neue Chat, in dem noch nichts läuft; davon gibt es höchstens einen. */
    fresh() {
      const chat = chats.find(other => idle(other) && !other.detached) || create();
      chat.open = true;
      return chat;
    },

    /** Ein neuer Chat neben dem, in dem vielleicht schon etwas angefangen ist. */
    apart() {
      return Object.assign(create(), {detached: true});
    },

    /** Ein neuer Chat bekam mit seiner ersten Antwort eine Kennung. */
    adopt(chat, id) {
      if (chat.id === id) return;
      chats = chats.filter(other => other === chat || other.id !== id);
      chat.id = id;
      changed();
    },

    /** Schließt nur den Reiter. Nennt den Chat, der danach zu sehen sein soll (null: ein neuer). */
    close(chat) {
      const tabs = list();
      const next = tabs[tabs.indexOf(chat) + 1] || tabs[tabs.indexOf(chat) - 1] || null;
      chat.open = false;
      changed();
      return chat === shown ? next : shown;
    },

    /** Der Chat ist gelöscht: sein Reiter geht, eine laufende Antwort endet. */
    forget(id) {
      const chat = byId(id);
      if (!chat) return;
      chat.run?.drop();
      chat.open = false;
      chats = chats.filter(other => other !== chat);
      changed();
    },

    full: () => chats.filter(busy).length >= MAX_ANSWERS,

    /** Was sonst am Chat hängt (laufende Antwort, Schreiben, ungesendeter Text), hat sich geändert. */
    changed,

    /** „new“ (neue Antwort), „waiting“ (Rückfrage oder Freigabe), „error“: bis man in den Chat hineinsieht. */
    mark(chat, mark) {
      chat.mark = mark;
      changed();
    },

    state,
    stateOf: id => { const chat = byId(id); return chat ? state(chat) : ''; },
    label: chat => chat.name || chat.question || (chat.id ? 'Chat' : 'Neuer Chat'),

    /** Namen aus der Chatliste übernehmen. */
    rename(sessions) {
      const names = new Map(sessions.map(item => [String(item.id), String(item.name || '').trim()]));
      let renamed = false;
      for (const chat of chats) {
        const name = names.get(chat.id);
        if (!name || name === chat.name) continue;
        chat.name = name;
        renamed = true;
      }
      if (renamed) changed();
    },

    /** Die Reiter vom letzten Mal; was es nicht mehr gibt, nimmt `forget` heraus. */
    restore() {
      let saved = null;
      try { saved = JSON.parse(storage?.getItem(STORE) || '[]'); } catch (_) { saved = null; }
      for (const item of Array.isArray(saved) ? saved.slice(-MAX_OPEN) : []) {
        if (typeof item?.id === 'string' && item.id && !byId(item.id)) {
          create(item.id, typeof item.name === 'string' ? item.name.slice(0, 120) : '');
        }
      }
      return list().map(chat => chat.id);
    },
  };
}

export const CHATS_CHANGED = 'myai:open-chats';
const browserStorage = (() => { try { return globalThis.localStorage ?? null; } catch (_) { return null; } })();
export const openChats = createOpenChats({storage: browserStorage,
  onChange: () => globalThis.window?.dispatchEvent(new CustomEvent(CHATS_CHANGED))});
