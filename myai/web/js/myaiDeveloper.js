// Für Entwickler (B2): what runs on this device, read from the existing status routes.
// Read only; no keys, no contents. The project folders for programming are their own card (myaiCoding.js).
import {mountTerminalSwitch} from './myaiTerminal.js?v=20261223v51';
import {mountCoding} from './myaiCoding.js?v=20261222v2';

// Same key as myaiVoice.js: the last voice turns, times only.
const VOICE_TIMES = 'myai-voice-timings';
const seconds = new Intl.NumberFormat('de-DE', {minimumFractionDigits: 1, maximumFractionDigits: 1});

async function quiet(url) {
  try {
    const response = await fetch(url, {credentials: 'same-origin', cache: 'no-store'});
    return response.ok ? await response.json().catch(() => null) : null;
  } catch {
    return null;
  }
}

function when(value) {
  const date = value ? new Date(value) : null;
  return date && !Number.isNaN(date.getTime()) ? date.toLocaleString('de-DE', {dateStyle: 'short', timeStyle: 'short'}) : '';
}

export function initMyaiDeveloper(panel) {
  if (!panel) return;
  // The page intro and the MCP card stand in the markup; status and pairing go between them.
  panel.querySelector('.settings-panel-intro').insertAdjacentHTML('afterend', `<div class="admin-card"><h2>Zustand</h2>
    <p class="small">Was auf diesem Gerät läuft. Nur Zustände, keine Inhalte und keine Schlüssel.</p>
    <dl id="myai-developer-status" class="myai-developer-status"></dl>
    <button type="button" id="myai-developer-refresh">Neu laden</button></div>
    <div class="admin-card"><h2>Sprachmodus: Wartezeiten</h2>
    <p class="small">Die letzten fünf gesprochenen Antworten auf diesem Gerät, in Sekunden nach deinem letzten Wort. Nur Zeiten, keine Inhalte.</p>
    <table id="myai-developer-voice-times" class="myai-developer-times" hidden><thead><tr><th scope="col">Uhrzeit</th>
    <th scope="col">Text erkannt</th><th scope="col">Erster Modelltext</th><th scope="col">Erster Ton</th></tr></thead><tbody></tbody></table>
    <p class="small" id="myai-developer-voice-none">Noch keine Sprachantwort gemessen. Sprich einmal mit „Sprechen“, dann stehen die Zeiten hier.</p></div>
    <div class="admin-card"><h2>Geräte von Hand koppeln</h2>
    <p class="small">Ohne Konto-Anmeldung: mit Geräteangebot, Prüfcode, Adresse und Port. Schlüssel gehen hier nur auf Klick.</p>
    <div class="settings-quick-link-grid" id="myai-developer-devices"></div></div>
    <div class="admin-card"><h2>Dokumente</h2>
    <label class="myai-developer-toggle"><input type="checkbox" id="myai-developer-doc-source">
    Markdown-Quelltext anbieten (Knopf „Quelltext“ über dem Text)</label>
    <p class="small">Gespeichert wird immer als Markdown. Normal schreibt man in der Schreibansicht.</p></div>`);
  const list = panel.querySelector('#myai-developer-status');
  const times = panel.querySelector('#myai-developer-voice-times');

  function showVoiceTimes() {
    let turns = [];
    try { turns = JSON.parse(localStorage.getItem(VOICE_TIMES) || '[]'); } catch { /* no storage */ }
    if (!Array.isArray(turns)) turns = [];
    const value = ms => (Number.isFinite(ms) ? seconds.format(ms / 1000) + ' s' : '–');
    times.tBodies[0].replaceChildren(...turns.map(turn => {
      const row = document.createElement('tr');
      const at = new Date(turn.at);
      for (const text of [Number.isNaN(at.getTime()) ? '' : at.toLocaleTimeString('de-DE', {timeStyle: 'medium'}),
        value(turn.recognized), value(turn.firstText), value(turn.firstSound)]) {
        const cell = document.createElement('td');
        cell.textContent = text;
        row.append(cell);
      }
      return row;
    }));
    times.hidden = !turns.length;
    panel.querySelector('#myai-developer-voice-none').hidden = turns.length > 0;
  }

  function row(label, value) {
    const term = document.createElement('dt');
    term.textContent = label;
    const detail = document.createElement('dd');
    detail.textContent = value || '–';
    list.append(term, detail);
  }

  async function load() {
    showVoiceTimes();
    list.replaceChildren();
    const [background, schedules, peers, providers, local, semantic, backup, mailRules] = await Promise.all([
      quiet('/api/myai/assistant/background'), quiet('/api/myai/assistant/schedules'),
      quiet('/api/myai/assistant/devices/preview/paired/list'), quiet('/api/myai/assistant/providers'),
      quiet('/api/myai/assistant/local-models'), quiet('/api/myai/assistant/context/preferences/semantic-status'),
      quiet('/api/myai/assistant/backup/google'), quiet('/api/myai/mail/rules'),
    ]);
    row('Version', background?.version ? `MyAI ${background.version}` : '');
    // EI7: this is about the stored data, not the account password (that always protects the sign-in).
    row('Datenspeicher', background ? (background.protected ? 'mit deinem Passwort verschlüsselt' : 'nicht verschlüsselt') : '');
    row('Hintergrund', background?.available
      ? `${background.background ? 'läuft gerade im Hintergrund' : 'läuft mit Fenster'}; Start beim Anmelden ${background.enabled ? 'an' : 'aus'}`
      : /\bMyAIAndroid\b/.test(navigator.userAgent) ? 'nur auf dem PC' : 'nicht installiert (Entwicklerstart)');
    const items = schedules?.schedules || [];
    const next = items.map(item => item.next_run).filter(Boolean).sort()[0];
    // EI5: mail rules are automations too, as in the Automationen area.
    const rules = mailRules?.rules || [];
    const active = items.filter(item => item.active).length + rules.filter(rule => rule.enabled).length;
    row('Automationen', `${active} aktiv von ${items.length + rules.length}${next ? `; nächster Lauf ${when(next)}` : ''}`);
    const paired = peers?.devices || [];
    row('Gekoppelte Geräte', paired.length
      ? paired.map(peer => [peer.role === 'listen' ? 'wartet auf' : 'verbindet zu', `${peer.host}:${peer.port}`,
        peer.last?.state || '', peer.pending_conflict_count ? `${peer.pending_conflict_count} Konflikte` : ''].filter(Boolean).join(' ')).join('; ')
      : 'keine');
    const ready = (providers?.providers || []).filter(item => item.chat_ready).map(item => item.label);
    row('Modelle', ready.length ? ready.join(', ') : 'keines eingerichtet');
    row('Lokale Modelle', local?.runtime ? (local.device?.platform === 'android'
      ? (local.runtime.enabled ? 'Handy-Modell an' : 'Handy-Modell aus')
      : (local.runtime.ollama ? `Ollama ${local.runtime.version || ''} läuft` : 'Ollama läuft nicht')) : '');
    row('Bedeutungssuche', semantic ? (semantic.ready ? 'bereit' : semantic.reason || 'nicht bereit') : '');
    row('Google-Sicherung', backup ? (backup.connected ? `verbunden${backup.last_backup ? `, zuletzt ${when(backup.last_backup)}` : ''}` : 'nicht verbunden') : '');
  }
  const source = panel.querySelector('#myai-developer-doc-source');
  try { source.checked = localStorage.getItem('myai-doc-source-view') === '1'; } catch { /* no storage */ }
  source.addEventListener('change', () => {
    try {
      if (source.checked) localStorage.setItem('myai-doc-source-view', '1');
      else localStorage.removeItem('myai-doc-source-view');
    } catch { /* no storage */ }
    window.dispatchEvent(new Event('myai:doc-source-setting'));
  });
  panel.querySelector('#myai-developer-refresh').addEventListener('click', () => void load());
  window.addEventListener('myai:voice-timing', showVoiceTimes);
  showVoiceTimes();
  const coding = mountCoding(panel);
  const terminal = mountTerminalSwitch(panel);
  document.querySelector('#settings-modal [data-settings-tab="developer"]')?.addEventListener('click', () => {
    void load();
    void coding.load();
    void terminal.load();
  });
}
