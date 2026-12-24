// Einstellungen → Benachrichtigungen: the switch „Auch unterwegs melden“ (myai/away_notices.py). Only the computer
// sends, so only there it is switched; under „Details“ an own server and „Probe senden“.
const URL = '/api/myai/assistant/phone-notices/away';

function element(tag, text = '', className = '') {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function awayWords(state) {
  let about = 'Dein Handy sagt dir unterwegs Bescheid, dass etwas da ist, meist binnen 15 Minuten. '
    + 'Das Ergebnis siehst du, sobald es wieder mit dem PC verbunden ist.';
  // Before switching on: who carries the signal.
  if (!state.enabled) {
    about += state.server ? ` Dafür geht ein Signal über deinen Server ${state.service}.`
      : ` Dafür geht ein Signal über einen fremden Dienst (${state.service}).`;
  }
  const seen = `${state.server ? 'Dein Server' : state.service} sieht die Zeitpunkte und die Internetadressen von PC und Handy, `
    + 'nie den Inhalt.';
  return {about, seen, status: state.enabled ? statusWords(state) : ''};
}

function statusWords(state) {
  if (!state.paired) return 'Noch kein Handy verbunden. Verbinde es unter „Daten und Sicherung“.';
  if (!state.phones) return 'Dein Handy hat die Einstellung noch nicht. Öffne MyAI auf dem Handy, im selben WLAN wie dieser PC.';
  const words = [];
  if (state.failing) words.push('Klappt gerade nicht. MyAI versucht es weiter.');
  else if (state.sent_at) {
    const sent = new Date(state.sent_at);
    const time = sent.toLocaleTimeString('de-DE', {hour: '2-digit', minute: '2-digit'});
    const day = sent.toDateString() === new Date().toDateString()
      ? 'heute' : sent.toLocaleDateString('de-DE', {day: 'numeric', month: 'long'});
    words.push(`Handy verbunden. Zuletzt gemeldet: ${day}, ${time}`);
  } else words.push('Handy verbunden. Noch nichts gemeldet.');
  if (state.waiting) words.push('Ein weiteres Handy bekommt die Einstellung, sobald es sich mit diesem PC verbindet.');
  return words.join(' ');
}

export function initMyaiAwayNotices(nav, {fetchImpl = (...args) => fetch(...args)} = {}) {
  // The phone only listens; its line stands with the other phone notices (myaiReminders.js).
  if (!nav || /\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '')) return null;
  const row = element('label', '', 'myai-project-switch myai-away-switch');
  const box = element('input');
  box.type = 'checkbox';
  box.id = 'myai-away-switch';
  box.disabled = true;
  box.setAttribute('role', 'switch');
  const words = element('span');
  const about = element('small');
  words.append(element('strong', 'Auch unterwegs melden'), about);
  row.append(box, words);
  const status = element('p', '', 'myai-away-status');
  status.setAttribute('role', 'status');
  const details = element('details', '', 'myai-away-details');
  const field = element('label', 'Adresse eines eigenen ntfy-Servers');
  const input = element('input');
  input.type = 'url';
  input.id = 'myai-away-server';
  input.placeholder = 'https://ntfy.sh';
  input.autocomplete = 'off';
  field.append(input);
  const save = element('button', 'Speichern', 'myai-project-btn');
  save.type = 'button';
  save.id = 'myai-away-save';
  const probe = element('button', 'Probe senden', 'myai-project-btn');
  probe.type = 'button';
  probe.id = 'myai-away-probe';
  const actions = element('div', '', 'myai-away-actions');
  actions.append(save, probe);
  const summary = element('summary');
  summary.append(element('span', 'Details'));
  const seen = element('p', '', 'myai-away-seen');
  details.append(summary, seen, field, actions);
  nav.append(row, status, details);

  let state = null;
  let fading = null;
  const render = () => {
    const shown = state ? awayWords(state) : {about: '', status: 'Die Einstellung kann gerade nicht gelesen werden.'};
    box.checked = Boolean(state?.enabled);
    box.disabled = !state;
    // Only when a phone really holds the channel: else nothing would ring.
    probe.hidden = !(state?.enabled && state.phones);
    about.textContent = shown.about;
    seen.textContent = shown.seen || '';
    status.textContent = shown.status;
    if (state && document.activeElement !== input) input.value = state.server;
  };
  const say = text => {
    clearTimeout(fading);
    status.textContent = text;
    fading = setTimeout(render, 6000);
  };
  const request = async (url, options) => {
    const response = await fetchImpl(url, {credentials: 'same-origin', ...options});
    const body = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof body.detail === 'string' ? body.detail : '');
    return body;
  };
  const load = async () => {
    state = await request(URL).catch(() => null);
    render();
  };
  const change = async (wanted, done) => {
    box.disabled = save.disabled = true;
    try {
      state = await request(URL, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(wanted)});
      render();
      say(done);
    } catch (error) {
      render();
      say(error.message || 'Das ging gerade nicht. Bitte noch einmal versuchen.');
    } finally {
      save.disabled = false;
    }
  };
  box.addEventListener('change', () => change({enabled: box.checked}, box.checked
    ? 'Eingeschaltet. Dein Handy erfährt davon bei der nächsten Verbindung daheim.' : 'Ausgeschaltet.'));
  save.addEventListener('click', () => change({server: input.value}, 'Adresse gespeichert.'));
  probe.addEventListener('click', async () => {
    probe.disabled = true;
    try {
      state = await request(`${URL}/test`, {method: 'POST'});
      render();
      say(state.sent ? 'Probe gesendet. Dein Handy meldet sich in etwa einer Viertelstunde.' : 'Die Probe kam nicht an.');
    } catch (error) {
      say(error.message || 'Die Probe kam nicht an.');
    } finally {
      probe.disabled = false;
    }
  });
  // Each time the page is opened: a phone may have connected since.
  nav.closest?.('#settings-modal')?.addEventListener('myai:settings-tab', ({detail}) => {
    if (detail === 'notifications') void load();
  });
  void load();
  return {button: box, status, refresh: load};
}
