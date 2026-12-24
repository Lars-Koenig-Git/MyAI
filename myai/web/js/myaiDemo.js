// Automationen as an area like Mail or Dokumente (AU10): it fills the space next to the side menu, which
// stays usable; its entry in the side menu, „Mehr“ on the phone and „+ Fenster“ open it through myaiShell.js.
// The briefing is its first card. Loads the assistant runtime.
import Modals from './modalManager.js?v=20261210v10';

const android = /\bMyAIAndroid\b/.test(navigator.userAgent);
const modal = document.createElement('div');
modal.id = 'myai-automations-modal';
modal.className = 'modal hidden';
modal.setAttribute('aria-hidden', 'true');
const briefingBody = `<p>Deine Termine, Aufgaben, offenen Mails und worauf du noch wartest.</p>
  <label>Tag <input type="date" id="myai-demo-day" required></label>
  <button type="button" id="myai-demo-refresh">Anzeigen</button>
  <p id="myai-demo-briefing-status" role="status" aria-live="polite"></p>
  <pre id="myai-demo-briefing-text"></pre>
  <p id="myai-demo-mail-reading" hidden>MyAI darf deine Mails gerade nicht lesen.
    <button type="button" id="myai-demo-mail-reading-on">Mails lesen erlauben</button></p>
  <button type="button" id="myai-demo-discuss">Im Chat besprechen</button>
  <button type="button" id="myai-demo-speak" disabled>Vorlesen</button>
  <button type="button" id="myai-demo-stop">Stopp</button>`;
const briefingPlan = `<details id="myai-demo-schedule-details"><summary>Zeitplan</summary>
    <label><input type="checkbox" id="myai-demo-schedule-enabled"> Tägliches Briefing</label>
    <label>Uhrzeit <input type="time" id="myai-demo-schedule-time" value="08:00" required aria-describedby="myai-demo-schedule-evening"></label>
    <p id="myai-demo-schedule-evening" class="small">Ab 17 Uhr zeigt das Briefing den nächsten Tag – so hast du ihn schon am Vorabend.</p>
    <button type="button" id="myai-demo-schedule-save">Zeitplan speichern</button>
    <p id="myai-demo-schedule-status" role="status"></p>
    <p class="small">MyAI erstellt das Briefing, solange es auf diesem Gerät läuft. Startest du MyAI später, holt es das heutige Briefing nach.</p>
    ${android ? `<p><a href="/myai/android/briefing-reminders-enable">Android-Mitteilung aktivieren</a>
      · <a href="/myai/android/briefing-reminders-disable">Android-Mitteilung ausschalten</a></p>
      <p class="small">Mitteilungen für bis zu 30 Tage. Nach einer Änderung der Systemzeit oder Zeitzone den Zeitplan erneut speichern und die Mitteilung aktivieren.</p>` : `
      <label><input type="checkbox" id="myai-demo-desktop-notice" aria-describedby="myai-demo-desktop-notice-help" disabled> Desktop-Hinweis</label>
      <p id="myai-demo-desktop-notice-help" class="small"></p>
      <div id="myai-demo-closed-notice-controls" hidden>
        <label><input type="checkbox" id="myai-demo-closed-notice" aria-describedby="myai-demo-closed-notice-help" disabled> Auch bei geschlossener App erinnern</label>
        <p id="myai-demo-closed-notice-help" class="small">Braucht den Desktop-Zeitgeber. Für bis zu 30 Tage speichert dieser Computer nur die Hinweiszeiten außerhalb des gesperrten Profils.</p>
      </div>
      <div id="myai-demo-desktop-timer-controls" hidden>
        <p class="small">Der Zeitgeber gilt für dieses Gerät. Er prüft fällige Briefings und freigegebene Mailregeln auch nach dem Beenden von MyAI. Gesperrte Profile liefern nur den freigegebenen Briefing-Hinweis.</p>
        <button type="button" id="myai-demo-desktop-timer" aria-describedby="myai-demo-desktop-timer-status">Erneut prüfen</button>
        <p id="myai-demo-desktop-timer-status" role="status" aria-live="polite"></p>
      </div>`}
  </details>`;
// Arbeitsweisen (stored as skills; skills.js fills the list): what runs when the person says so.
const waysPanel = `<p class="myai-auto-tab-lead">Eine Arbeitsweise ist ein Ablauf auf Knopfdruck, z. B. „Wochenplan erstellen“. Bevor sich etwas an deinen Daten ändert, fragt MyAI nach.</p>
  <div id="myai-ways-off" class="myai-ways-off" hidden><p>Arbeitsweisen sind ausgeschaltet.</p>
    <button type="button" class="memory-toolbar-btn" id="myai-ways-on">Einschalten</button></div>
  <button type="button" id="myai-way-new" class="confirm-btn confirm-btn-primary myai-way-new" aria-expanded="false" aria-controls="myai-way-form">Neue Arbeitsweise</button>
  <form id="myai-way-form" class="myai-way-form" hidden></form>
  <input type="search" id="skills-search" placeholder="Arbeitsweisen durchsuchen …" class="memory-search-input" aria-label="Arbeitsweisen durchsuchen" hidden>
  <div id="skills-list"></div>
  <details class="myai-fold"><summary>Einstellungen für Arbeitsweisen</summary>
    <div class="myai-memory-setting"><label for="skills-enabled-header-toggle">Arbeitsweisen in Antworten nutzen</label>
      <label class="admin-switch"><input type="checkbox" id="skills-enabled-header-toggle" aria-describedby="myai-skills-enabled-description" checked><span class="admin-slider"></span></label></div>
    <p id="myai-skills-enabled-description" class="admin-toggle-sub">MyAI darf eine passende Arbeitsweise als Anleitung nutzen. Aus: Arbeitsweisen laufen weder im Chat noch als Automation.</p>
    <div class="myai-assistant-only">
      <div class="myai-memory-setting"><label for="myai-skill-learning-toggle">Arbeitsweisen lernen</label>
        <label class="admin-switch"><input type="checkbox" id="myai-skill-learning-toggle" aria-describedby="myai-skill-learning-description"><span class="admin-slider"></span></label></div>
      <p id="myai-skill-learning-description" class="admin-toggle-sub">Nach einem gelungenen Auftrag darf MyAI daraus eine Arbeitsweise vorschlagen. Dafür bekommt das Chatmodell die letzte Anfrage, die Antwort und die Namen der benutzten Werkzeuge. Vorschläge stehen hier und gelten erst, wenn du sie übernimmst.</p>
    </div>
  </details>`;
// U3: Automationen is one list of cards; the briefing is its first card. AU4: its switch sits in the head like
// on every card („Läuft“ / „Angehalten“); the briefing is made without a model and costs nothing.
modal.innerHTML = `<div class="modal-content myai-automations-content" role="region" aria-label="Automationen">
  <div class="modal-header"><h4>Automationen</h4>
    <button type="button" class="close-btn" id="myai-automations-close" aria-label="Automationen schließen"></button></div>
  <div class="memory-tabs myai-auto-tabs" role="tablist" aria-label="Automationen">
    <button type="button" class="memory-tab active" data-auto-tab="self" role="tab" aria-selected="true" aria-controls="myai-automations-body">Läuft von allein</button>
    <button type="button" class="memory-tab" data-auto-tab="say" role="tab" aria-selected="false" aria-controls="myai-automations-ways">Läuft, wenn ich es sage</button>
  </div>
  <section class="myai-auto-explained myai-area-hint" data-myai-hint="automations" aria-label="Über die Automationen" hidden>
    <p>Was „von allein“ läuft, macht MyAI zu festen Zeiten selbst, z. B. jeden Morgen wichtige Mails zusammenfassen. Verpasstes holt es einmal nach.</p>
    <button type="button" class="myai-area-hint-done" data-myai-hint-done>Verstanden</button>
  </section>
  <div class="modal-body" id="myai-automations-body" role="tabpanel" data-auto-panel="self">
  <div id="myai-schedules"></div>
  <details id="myai-demo-briefing-card" class="myai-auto-card myai-auto-briefing">
    <summary><span class="myai-auto-head"><span class="myai-auto-icon" aria-hidden="true">☀</span>
      <span class="myai-auto-heading"><strong>Morgenbriefing</strong><span id="myai-demo-briefing-summary" class="myai-auto-when"></span>
        <span id="myai-demo-briefing-flash" class="myai-auto-flash" role="status"></span></span>
      <label class="myai-auto-switch"><input type="checkbox" role="switch" id="myai-demo-briefing-switch" class="myai-schedule-toggle"
        aria-label="„Morgenbriefing“ läuft"><span class="myai-auto-state"></span></label></span></summary>
    ${briefingBody}${briefingPlan}
    <p class="small">Vorlesen nutzt die Stimme auf diesem Gerät. Im Sprachmodus sagst du einfach „Lies mir mein Briefing vor“.</p>
  </details>
  </div>
  <div class="modal-body" id="myai-automations-ways" role="tabpanel" data-auto-panel="say" hidden>${waysPanel}</div></div>`;
document.body.append(modal);
// Two tabs: what runs on its own and what runs when asked for. The last one chosen stays.
function showTab(name) {
  for (const tab of modal.querySelectorAll('[data-auto-tab]')) {
    const on = tab.dataset.autoTab === name;
    tab.classList.toggle('active', on);
    tab.setAttribute('aria-selected', String(on));
  }
  for (const panel of modal.querySelectorAll('[data-auto-panel]')) panel.hidden = panel.dataset.autoPanel !== name;
  if (name === 'say') window.dispatchEvent(new Event('myai:ways-opened'));
}
for (const tab of modal.querySelectorAll('[data-auto-tab]')) tab.addEventListener('click', () => showTab(tab.dataset.autoTab));
const el = id => modal.querySelector(`#myai-demo-${id}`);
const isOpen = () => !modal.classList.contains('hidden') && getComputedStyle(modal).display !== 'none';
const deviceZone = () => Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
const scheduleUrl = '/api/myai/assistant/briefing/schedule';
let scheduleRequest = 0;
let scheduleSaving = false;
let scheduleEdited = false;
let desktopNoticeAvailable = false;
let closedNoticeAvailable = false;
let briefingRequest = 0;
let lastPlan = null;
const desktopNotice = el('desktop-notice');
const closedNotice = el('closed-notice');
const timerButton = el('desktop-timer');
const timerStatus = el('desktop-timer-status');
let timerEnabled = null;
let timerBusy = false;
function updateTimerButton() {
  if (!timerButton) return;
  timerButton.disabled = timerBusy || (timerEnabled === false && (scheduleEdited || scheduleSaving));
  timerButton.textContent = timerEnabled === null ? 'Erneut prüfen'
    : timerEnabled ? 'Desktop-Zeitgeber ausschalten' : 'Desktop-Zeitgeber einschalten';
}
async function readOrSetTimer(enabled = null) {
  if (!timerButton || timerBusy) return;
  timerBusy = true;
  updateTimerButton();
  try {
    const response = await fetch(scheduleUrl + '/desktop-timer', enabled === null ? {cache:'no-store'} : {
      method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({enabled}),
    });
    const group = el('desktop-timer-controls');
    if (response.status === 403 || response.status === 404) {
      group.hidden = true;
      return;
    }
    const state = await response.json();
    group.hidden = state.available === false;
    if (!response.ok) throw new Error(typeof state.detail === 'string' ? state.detail : 'Zeitgeber gerade nicht verfügbar.');
    timerEnabled = Boolean(state.enabled);
    timerStatus.textContent = timerEnabled ? 'Desktop-Zeitgeber ist an.' : 'Desktop-Zeitgeber ist aus.';
  } catch (error) {
    timerStatus.textContent = error.message;
  } finally {
    timerBusy = false;
    updateTimerButton();
  }
}
timerButton?.addEventListener('click', () => void readOrSetTimer(timerEnabled === null ? null : !timerEnabled));
const scheduleDetails = modal.querySelector('#myai-demo-schedule-details');
scheduleDetails?.addEventListener('toggle', () => { if (scheduleDetails.open && isOpen()) void readOrSetTimer(); });
function updateClosedNotice() {
  if (!closedNotice) return;
  el('closed-notice-controls').hidden = !closedNoticeAvailable && !closedNotice.checked;
  const canActivate = closedNoticeAvailable && el('schedule-enabled').checked && desktopNotice.checked;
  closedNotice.disabled = scheduleSaving || (!canActivate && !closedNotice.checked);
}
const briefingSwitch = el('briefing-switch');
let automationsPaused = false;
let automationsUnknown = false;
function showSwitch() {
  const on = Boolean(lastPlan?.enabled) && !automationsPaused && !automationsUnknown;
  briefingSwitch.checked = on;
  briefingSwitch.disabled = automationsPaused || automationsUnknown || scheduleSaving;
  briefingSwitch.nextElementSibling.textContent = automationsUnknown ? 'Unklar' : on ? 'Läuft' : 'Angehalten';
  el('briefing-card').classList.toggle('is-paused', !on);
}
// „Alle anhalten“ (myaiAutomations.js): the briefing shows „Angehalten“ and waits for „Alle fortsetzen“.
window.addEventListener('myai:automations-paused', event => {
  automationsUnknown = event.detail?.paused === null;  // not readable: the switch claims nothing
  const paused = event.detail?.paused === true;
  // A word from the briefing's own switch no longer fits once all are paused or resumed.
  if (paused !== automationsPaused) el('briefing-flash').textContent = '';
  automationsPaused = paused;
  showSwitch();
});
function showSchedule(plan) {
  if (!scheduleEdited) {
    el('schedule-enabled').checked = plan.enabled;
    el('schedule-time').value = plan.local_time;
    if (desktopNotice) desktopNotice.checked = plan.desktop_notice;
    if (closedNotice) closedNotice.checked = Boolean(plan.closed_desktop_notice);
  }
  closedNoticeAvailable = Boolean(plan.closed_desktop_notice_available);
  updateClosedNotice();
  if (desktopNotice) {
    desktopNoticeAvailable = plan.desktop_notice_available;
    desktopNotice.disabled = scheduleSaving || (!desktopNoticeAvailable && !desktopNotice.checked);
    el('desktop-notice-help').textContent = desktopNoticeAvailable
      ? 'Erscheint auch bei geschlossenem Browserfenster, solange der lokale MyAI-Dienst läuft. Aufgaben und Termine stehen im Briefing.'
      : 'Beim aktuellen Start steht kein Desktop-Benachrichtigungsdienst zur Verfügung.';
  }
  lastPlan = plan;
  el('schedule-status').textContent = plan.enabled
    ? `Täglich um ${plan.local_time} Uhr${plan.evening ? ' · Überblick für den nächsten Tag' : ''}`
    : 'Zeitplan aus.';
  const summary = el('briefing-summary');
  if (summary) summary.textContent = (plan.enabled ? `täglich ${plan.local_time}${plan.evening ? ' für morgen' : ''}` : 'nur auf Abruf')
    + (plan.ready_day ? ' · heute bereit' : '') + ' · kostet nichts';
  showSwitch();
}
async function readSchedule() {
  if (scheduleSaving) return;
  const version = ++scheduleRequest;
  try {
    const response = await fetch(scheduleUrl, {cache:'no-store'});
    if (!response.ok) return;
    const plan = await response.json();
    if (version === scheduleRequest) showSchedule(plan);
  } catch { /* Keep the last loaded plan when the app is unavailable. */ }
}
for (const id of ['schedule-enabled', 'schedule-time', 'desktop-notice', 'closed-notice']) {
  el(id)?.addEventListener('input', () => { scheduleEdited = true; updateClosedNotice(); updateTimerButton(); });
}
el('schedule-save')?.addEventListener('click', () => void saveSchedule());
async function saveSchedule() {
  const field = el('schedule-time');
  if (!field.reportValidity()) return false;
  ++scheduleRequest;
  scheduleSaving = true;
  updateTimerButton();
  const controls = ['schedule-enabled', 'schedule-time', 'schedule-save', 'desktop-notice', 'closed-notice'].map(el).filter(Boolean);
  controls.forEach(control => { control.disabled = true; });
  try {
    const response = await fetch(scheduleUrl, {method:'PUT', headers:{'Content-Type':'application/json'},
      body:JSON.stringify({enabled:el('schedule-enabled').checked, local_time:field.value, timezone:deviceZone(),
        ...(desktopNotice ? {desktop_notice:desktopNotice.checked} : {}),
        ...(closedNoticeAvailable ? {closed_desktop_notice:closedNotice.checked} : {})})});
    if (!response.ok) throw new Error();
    const plan = await response.json();
    scheduleEdited = false;
    showSchedule(plan);
    return true;
  } catch {
    el('schedule-status').textContent = 'Zeitplan konnte nicht gespeichert werden. Bitte versuche es erneut.';
    return false;
  } finally {
    scheduleSaving = false;
    controls.forEach(control => { control.disabled = false; });
    if (desktopNotice) desktopNotice.disabled = !desktopNoticeAvailable && !desktopNotice.checked;
    updateClosedNotice();
    updateTimerButton();
    showSwitch();
  }
}
// The switch in the card's head saves the plan like „Zeitplan speichern“, with the time chosen there.
briefingSwitch.addEventListener('change', async () => {
  const on = briefingSwitch.checked;
  el('schedule-enabled').checked = on;
  scheduleEdited = true;
  const flash = el('briefing-flash');
  const saved = await saveSchedule();
  flash.textContent = !saved ? 'Das ging gerade nicht.' : on ? 'Läuft wieder.' : 'Angehalten – läuft nicht mehr und kostet nichts.';
  setTimeout(() => { flash.textContent = ''; }, 6000);
});
void readSchedule();
window.setInterval(() => { if (!document.hidden) void readSchedule(); }, 20000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) void readSchedule(); });
const updateVoice = () => { el('speak').disabled = !el('briefing-text').textContent; };
const stopVoice = () => {
  window.speechSynthesis?.cancel();
  window.dispatchEvent(new Event('myai:voice-stop'));
};
window.addEventListener('myai:voice-status', event => {
  if (isOpen() && event.detail?.text) el('briefing-status').textContent = event.detail.text;
});
window.speechSynthesis?.addEventListener('voiceschanged', updateVoice);
async function refresh({scheduled = false} = {}) {
  const turn = ++briefingRequest;
  stopVoice();
  el('briefing-text').textContent = '';
  el('mail-reading').hidden = true;
  updateVoice();
  if (!el('day').value) { el('briefing-status').textContent = 'Bitte einen Tag wählen.'; return; }
  el('briefing-status').textContent = 'Wird geladen …';
  try {
    let response = scheduled ? await fetch(scheduleUrl + '/open?unopened_only=true', {method:'POST'}) : null;
    // 204: no new briefing prepared on schedule (AU4), so it is made on this device.
    const prepared = response?.status === 200;
    if (!prepared) {
      const query = new URLSearchParams({ day: el('day').value, tz: deviceZone() });
      response = await fetch(`/api/myai/briefing?${query}`);
    }
    if (!response.ok) throw new Error('Briefing konnte nicht geladen werden. Bitte Anmeldung und Datum prüfen.');
    const data = await response.json();
    if (turn !== briefingRequest || !isOpen()) return;
    if (prepared) {
      el('day').value = data.day;
      // Overview first: a briefing prepared on schedule says „heute bereit“ in its card's line; the card stays closed.
      void readSchedule();
    }
    el('briefing-text').textContent = data.text;
    // U5 E: with reading off the mail section is missing; one click allows reading again.
    el('mail-reading').hidden = !data.text.includes('Entfällt: MyAI darf deine Mails nicht lesen.');
    el('briefing-status').textContent = prepared ? 'Zum Zeitplan vorbereitet' : 'Auf diesem Gerät erstellt';
    updateVoice();
  } catch (error) { if (turn === briefingRequest) el('briefing-status').textContent = error.message; }
}
// The area opens through the shell (side menu, „Mehr“, „+ Fenster“); these two do the showing and hiding.
function openArea() {
  if (isOpen()) return;
  const now = new Date();
  el('day').value = [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'),
    String(now.getDate()).padStart(2, '0')].join('-');
  modal.style.display = '';
  modal.classList.remove('hidden');
  modal.removeAttribute('aria-hidden');
  void refresh({scheduled:true});
  if (scheduleDetails?.open) void readOrSetTimer();
  window.dispatchEvent(new Event('myai:automations-opened'));
  if (!modal.querySelector('[data-auto-panel="say"]').hidden) window.dispatchEvent(new Event('myai:ways-opened'));
}
function closeArea() {
  modal.classList.add('hidden');
  modal.setAttribute('aria-hidden', 'true');
  stopVoice();
}
modal.querySelector('#myai-automations-close').addEventListener('click', closeArea);
Modals.register('myai-automations-modal', {closeFn: closeArea});
window.myaiAutomationsArea = {open: openArea, close: closeArea, isOpen, showTab};
el('refresh').addEventListener('click', () => void refresh());
el('mail-reading-on').addEventListener('click', async () => {
  const button = el('mail-reading-on');
  button.disabled = true;
  const response = await fetch('/api/myai/assistant/context/preferences/myai_allow_mail', {method:'PUT',
    headers:{'Content-Type':'application/json'}, body:JSON.stringify({value:true})}).catch(() => null);
  button.disabled = false;
  if (!response?.ok) { el('briefing-status').textContent = 'Das ging gerade nicht. Bitte im Mailbereich unter ⋯ → „Was darf MyAI?“ einschalten.'; return; }
  void refresh();
});
el('discuss')?.addEventListener('click', () => {
  const text = el('briefing-text').textContent;
  if (!text) return;
  const composer = document.querySelector('#message');
  if (composer) {
    const draft = `Bitte hilf mir bei der Tagesplanung anhand dieses Briefings:\n\n${text}`;
    composer.value = [composer.value, draft].filter(Boolean).join('\n\n');
    composer.dispatchEvent(new Event('input', {bubbles: true}));
    document.querySelector('.myai-primary-nav [data-myai-workspace="chat"]')?.click();
    composer.focus();
  }
});
el('speak').addEventListener('click', () => {
  window.dispatchEvent(new CustomEvent('myai:read-aloud', {detail: {text: el('briefing-text').textContent}}));
});
el('stop').addEventListener('click', stopVoice);
// Assistants review no. 8: „Lies mir mein Briefing vor“ in the voice mode reads the current briefing,
// in the evening (with an evening plan) the one for the next day.
window.addEventListener('myai:read-briefing', async () => {
  const now = new Date();
  const evening = lastPlan?.enabled && lastPlan.evening && now.toTimeString().slice(0, 5) >= lastPlan.local_time;
  const day = new Date(now.getFullYear(), now.getMonth(), now.getDate() + (evening ? 1 : 0));
  const iso = [day.getFullYear(), String(day.getMonth() + 1).padStart(2, '0'), String(day.getDate()).padStart(2, '0')].join('-');
  const text = await fetch(`/api/myai/briefing?${new URLSearchParams({day: iso, tz: deviceZone()})}`)
    .then(response => response.ok ? response.json() : null).then(data => data?.text).catch(() => null);
  window.dispatchEvent(new CustomEvent('myai:read-aloud', {detail: {text: text
    || 'Das Briefing ließ sich gerade nicht laden. Bitte öffne es unter Automationen.'}}));
});
document.addEventListener('visibilitychange', () => { if (document.hidden) stopVoice(); });
// app.js opens a direct address (/email, /notes …) only after this signal, so
// the assistant is wired up before any workspace opens.
const runtimeReady = () => { window.__myaiRuntimeReady = true; window.dispatchEvent(new Event('myai:runtime-ready')); };
import('./myaiAssistant.js?v=20261224v56').finally(runtimeReady);
