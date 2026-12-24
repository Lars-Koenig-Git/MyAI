// Kleine Live-Ansichten im Chat (AF2): was Mail, Kalender und Aufgaben im Chatverlauf gemeinsam brauchen.
// Jede Mini-Ansicht holt ihre Daten selbst von der Anwendung (nichts Gespeichertes wird gezeigt) und meldet sich
// hier an. Wechselt jemand im Reiter etwas, sagt der Reiter es an, und die Mini-Ansichten laden neu.

const entries = new Set();
const REFRESH_EVENT = 'myai:minis-refresh';
const CHANGE_EVENT = 'myai:data-changed';
// Eine kleine Mailansicht hat im Chat eine Mail geöffnet (AF3: sie steht dann im Reiter „Projekt“).
const OPENED_EVENT = 'myai:mini-mail-opened';

// refresh: lädt die Ansicht neu; app: 'mail' | 'calendar' | 'tasks' (nur diese Mini-Ansichten bei einer Änderung).
export function registerMini(node, refresh, app = '') {
  const entry = {node, refresh, app, last: Date.now()};
  entries.add(entry);
  return () => entries.delete(entry);
}

// Ohne echte Änderung (Reiterwechsel, Tippen im Fenster, zurück zur Seite) lädt jede Ansicht höchstens alle
// QUIET_MS neu: sonst fragen viele Mail-Karten bei jeder Tipp-Pause das Postfach ab und stoßen an dessen Grenzen.
const QUIET_MS = 30000;

export function refreshMinis(app = '', {force = false} = {}) {
  const now = Date.now();
  for (const entry of [...entries]) {
    if (!entry.node?.isConnected) { entries.delete(entry); continue; }
    if (app && entry.app !== app) continue;
    if (!force && now - entry.last < QUIET_MS) continue;
    entry.last = now;
    try { Promise.resolve(entry.refresh()).catch(() => {}); } catch (_) { /* Eine kaputte Ansicht stört die anderen nicht. */ }
  }
}

// Eine Mini-Ansicht hat etwas geändert (etwa eine Aufgabe abgehakt): andere Mini-Ansichten und der Reiter laden neu.
export function announceChange(app) {
  refreshMinis(app, {force: true});
  try { window.dispatchEvent(new CustomEvent(CHANGE_EVENT, {detail: {app}})); } catch (_) { /* ohne Fenster nichts zu melden */ }
}

if (typeof window !== 'undefined' && typeof window.addEventListener === 'function') {
  window.addEventListener(REFRESH_EVENT, event => refreshMinis(event.detail?.app || '', {force: event.detail?.force === true}));
  if (typeof document !== 'undefined') {
    document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') refreshMinis(); });
  }
}

export const MINI_EVENTS = Object.freeze({refresh: REFRESH_EVENT, change: CHANGE_EVENT, opened: OPENED_EVENT});

// „Vergrößern“: öffnet die echte Anwendung als Reiter dieses Chats (oder wechselt zu ihr) mit derselben Ansicht.
// view: die Ansicht, die die Mini-Ansicht gerade zeigt (etwa die Suche „Klara“); offerLabel: der Wortlaut des Knopfs im
// Reiter, falls dort schon eine eigene Ansicht steht („Suche auf ‚Klara‘ setzen“).
export function enlargeButton(app, getView, {offerLabel = () => '', isActive = () => true} = {}) {
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'myai-mini-enlarge';
  button.textContent = 'Vergrößern';
  button.title = 'Dieselbe Ansicht groß als Fenster öffnen';
  button.addEventListener('click', () => {
    if (!isActive()) return;
    const opener = window.myaiTabs?.open;
    if (typeof opener === 'function') opener(app, getView(), {offerLabel: offerLabel()});
  });
  return button;
}
