// Einstellungen → Benachrichtigungen: one switch „Erinnerungen“ (O1, ER1). Termine mit Erinnerung und To-dos
// mit Uhrzeit melden sich pünktlich, auch bei geschlossenem Fenster. Who speaks up: on the PC the running MyAI
// (desktop notice, myai/reminders.py), on Android the app's own alarms; the page itself never notifies.
const SETTINGS = '/api/myai/assistant/reminders/settings';
const BACKGROUND = '/api/myai/assistant/background';

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// The same switch as elsewhere in the settings (myai-project-switch): name in bold, one sentence below.
function switchRow(tag, sentence) {
  const row = element(tag, '', 'myai-project-switch myai-reminder-switch');
  const box = element('input');
  box.type = 'checkbox';
  const words = element('span');
  const about = element('small', sentence);
  words.append(element('strong', 'Erinnerungen'), about);
  row.append(box, words);
  return {row, box, about};
}

export function initMyaiReminders(nav, {name = () => 'MyAI', fetchImpl = (...args) => fetch(...args)} = {}) {
  if (!nav) return null;
  if (/\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '')) return androidReminders(nav, name);
  return computerReminders(nav, name, fetchImpl);
}

function computerReminders(nav, name, fetchImpl) {
  const {row, box} = switchRow('label',
    'Termine mit Erinnerung und To-dos mit Uhrzeit melden sich pünktlich mit einer Mitteilung auf diesem Computer, '
    + 'mit Titel und Uhrzeit.');
  box.disabled = true;
  box.setAttribute('role', 'switch');
  box.id = 'myai-reminders-switch';
  const status = element('p');
  status.setAttribute('role', 'status');
  status.id = 'myai-reminders-status';
  const background = element('button', 'Im Hintergrund weiterlaufen', 'myai-project-btn');
  background.type = 'button';
  background.id = 'myai-reminders-background';
  background.hidden = true;
  nav.append(row, status, background);
  let settings = null;
  let running = null;
  const json = async (url, options) => {
    const response = await fetchImpl(url, {credentials: 'same-origin', ...options});
    if (!response.ok) throw new Error(String(response.status));
    return response.json();
  };
  const render = () => {
    const called = name() || 'MyAI';
    box.checked = Boolean(settings?.enabled);
    box.disabled = !settings;
    background.hidden = true;
    if (!settings) { status.textContent = 'Die Einstellung kann gerade nicht gelesen werden.'; return; }
    if (!settings.enabled) { status.textContent = ''; return; }
    if (!settings.desktop) { status.textContent = 'Dieser Computer zeigt gerade keine Mitteilungen an.'; return; }
    // Honest about when it works: only while MyAI runs, with the background start also with the window closed (A4).
    if (!running?.available) status.textContent = `Erinnerungen kommen, solange ${called} läuft.`;
    else if (running.protected) {
      status.textContent = `Dein Profil hat ein ${called}-Passwort: Erinnerungen kommen, solange ${called} geöffnet und entsperrt ist.`;
    } else if (running.enabled) status.textContent = `Auch bei geschlossenem Fenster: ${called} läuft im Hintergrund weiter.`;
    else {
      status.textContent = `Nur solange ${called} geöffnet ist. Damit sie auch bei geschlossenem Fenster kommen:`;
      background.hidden = false;
    }
  };
  const load = async () => {
    const [read, state] = await Promise.all([
      json(SETTINGS).catch(() => null),
      json(BACKGROUND).catch(() => null),
    ]);
    settings = read;
    running = state;
    render();
  };
  box.addEventListener('change', async () => {
    const wanted = box.checked;
    box.disabled = true;
    try {
      settings = await json(SETTINGS, {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({enabled: wanted})});
      render();
      if (!wanted) status.textContent = 'Erinnerungen ausgeschaltet.';
    } catch {
      render();
      status.textContent = 'Das ging gerade nicht. Bitte noch einmal versuchen.';
    }
  });
  background.addEventListener('click', async () => {
    background.disabled = true;
    try {
      running = await json(BACKGROUND, {method: 'PUT', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({enabled: true})});
      render();
    } catch {
      status.textContent = 'Der Hintergrundstart ließ sich gerade nicht einschalten.';
    } finally { background.disabled = false; }
  });
  // The background start can change under Automationen meanwhile: read again whenever the card comes into view.
  if ('IntersectionObserver' in globalThis) {
    new IntersectionObserver(entries => { if (entries.some(entry => entry.isIntersecting)) void load(); }).observe(nav);
  }
  void load();
  return {button: box, status, rename: render, refresh: load};
}

// Android: the app sets its alarms itself; the page shows the switch and links to the app (a real tap is needed).
function androidReminders(nav, name) {
  const link = (href, text) => {
    const node = element('a', text, 'myai-nav-item');
    node.href = href;
    return node;
  };
  const {row, box, about} = switchRow('a', '');
  row.id = 'myai-reminders-switch';
  row.setAttribute('role', 'switch');
  box.tabIndex = -1;
  box.setAttribute('aria-hidden', 'true');
  const status = element('p');
  status.setAttribute('role', 'status');
  status.id = 'myai-reminders-status';
  const notices = element('div', '', 'myai-phone-notices');
  const explain = element('p');
  const limits = element('p', '', 'small');
  notices.append(
    element('h3', 'Mitteilungen aufs Handy'),
    explain,
    link('/myai/android/notices-enable', 'Mitteilungen erlauben'),
    link('/myai/android/notices-settings', 'Mitteilungen in den Android-Einstellungen ändern'),
    limits,
  );
  // Switched on at the computer (myaiAwayNotices.js); the phone only says that it listens.
  const away = element('p', '', 'myai-away-listening');
  away.hidden = true;
  notices.append(away);
  let listening = false;
  const showAway = () => {
    away.hidden = !listening;
    // Without the permission nothing rings; the signals wait until it is given.
    away.textContent = globalThis.window?.__myaiAndroidNotices === false
      ? `Auch unterwegs melden: Android zeigt gerade keine Mitteilungen von ${name() || 'MyAI'}. Tippe auf „Mitteilungen erlauben“.`
      : 'Auch unterwegs melden: an (auf deinem Computer eingeschaltet).';
  };
  void fetch('/api/myai/assistant/phone-notices/away', {credentials: 'same-origin'})
    .then(response => response.ok ? response.json() : null)
    .then(state => {
      listening = Boolean(state?.listening);
      showAway();
    })
    .catch(() => {});
  nav.append(row, status, notices);
  // U4: the chosen name, also when it changes later. The shell tells the state: on, off, or on but not allowed.
  const render = () => {
    const called = name() || 'MyAI';
    const state = globalThis.window?.__myaiAndroidReminders || 'on';
    const on = state !== 'off';
    about.textContent = 'Termine mit Erinnerung und To-dos mit Uhrzeit melden sich pünktlich mit einer Mitteilung, '
      + `auch wenn ${called} geschlossen ist. Titel und Uhrzeit siehst du erst nach dem Entsperren.`;
    box.checked = on;
    row.setAttribute('aria-checked', String(on));
    row.href = on ? '/myai/android/reminders-disable' : '/myai/android/reminders-enable';
    status.textContent = state === 'blocked' ? `Android zeigt gerade keine Mitteilungen von ${called}. Tippe unten auf „Mitteilungen erlauben“.` : '';
    explain.textContent = 'Wenn eine Automation fertig ist oder auf deine Erlaubnis wartet, zeigt dein Handy eine Mitteilung. '
      + 'Das gilt auch für Automationen auf deinem Computer, sobald dein Handy und dein Computer verbunden sind. '
      + `Auf dem Sperrbildschirm steht nur „${called} hat etwas für dich“. `
      + 'Ob sich eine Automation meldet, stellst du bei der Automation unter „Mitteilung“ ein. '
      + `Hast du ein Ergebnis in ${called} schon geöffnet, verschwindet die Mitteilung meist von selbst.`;
    limits.textContent = `Mitteilungen zu Automationen kommen, solange ${called} auf dem Handy läuft; Android kann ${called} im Hintergrund anhalten.`;
  };
  render();
  globalThis.window?.addEventListener?.('myai:android-foreground', () => { render(); showAway(); });
  return {button: row, status, rename: render};
}
