// Fachliteratur (Literatur 1): the OpenAlex key under „Websuche“. It is stored like the search keys
// (encrypted, for this person only) and never comes back to the page; the page only learns whether one is saved.
// „Schlüssel anfordern“ sends the typed address to OpenAlex only; the field starts empty every time.
import { SECRET_FIELD } from './myaiSecretField.js?v=20261223v52';

const API = '/api/myai/assistant/search/literature';

export function initLiteratureSettings(panel) {
  const box = document.createElement('section');
  box.id = 'myai-literature-settings';
  box.className = 'admin-card';
  box.innerHTML = `<h3>Fachliteratur</h3>
    <p id="myai-literature-intro">Damit MyAI wissenschaftliche Arbeiten findet und sie als Karten unter der Antwort zeigt.
      Dafür braucht es einen kostenlosen Schlüssel von OpenAlex, einer offenen Datenbank für Fachliteratur.</p>
    <p id="myai-literature-cost">Der kostenlose Schlüssel reicht für etwa 1000 Suchen am Tag. OpenAlex erhält nur die Suchwörter und den Schlüssel.</p>
    <p id="myai-literature-status" role="status" aria-live="polite"></p>
    <details class="myai-search-setup"><summary>Schlüssel ändern oder entfernen</summary>
    <label>OpenAlex-Schlüssel <input id="myai-literature-key" ${SECRET_FIELD}></label>
    <div class="myai-literature-actions">
      <button id="myai-literature-save" type="button">Speichern und prüfen</button>
      <a id="myai-literature-signup" href="https://openalex.org/signup" target="_blank" rel="noopener noreferrer">Schlüssel kostenlos holen</a>
    </div>
    <details id="myai-literature-request">
      <summary>Keinen Schlüssel? MyAI fordert ihn für dich an</summary>
      <label>Deine E-Mail-Adresse <input id="myai-literature-email" type="email" inputmode="email" autocomplete="off" spellcheck="false" maxlength="320"></label>
      <button id="myai-literature-request-key" type="button" aria-describedby="myai-literature-consent">Schlüssel anfordern</button>
      <p id="myai-literature-consent">Deine E-Mail-Adresse geht an OpenAlex. OpenAlex schickt dir einen Link; nach dem Klick darauf funktioniert der Schlüssel. MyAI speichert die Adresse nicht.</p>
    </details>
    <div class="myai-literature-actions">
      <button id="myai-literature-test" type="button" hidden>Verbindung prüfen</button>
      <button id="myai-literature-delete" type="button" hidden>Schlüssel entfernen</button>
    </div>
    </details>`;
  panel.append(box);
  const $ = selector => box.querySelector(selector);
  const status = $('#myai-literature-status');
  const key = $('#myai-literature-key');
  const email = $('#myai-literature-email');
  const buttons = ['#myai-literature-save', '#myai-literature-request-key', '#myai-literature-test', '#myai-literature-delete']
    .map(selector => $(selector));
  let current = null;
  let busy = false;
  let wanted = false; // opened through „Fachliteratur einrichten“: show this part, once it has its height

  function say(text, state = 'idle') {
    status.textContent = text;
    status.dataset.state = state;
  }
  function render(data) {
    current = data;
    const configured = data.configured === true;
    $('#myai-literature-intro').hidden = configured;
    $('#myai-literature-cost').hidden = configured;
    const setup = $('.myai-search-setup');
    const works = configured && data.verification?.ok !== false;
    if (setup.dataset.works !== String(works)) setup.open = !works;
    setup.dataset.works = String(works);
    $('#myai-literature-request').hidden = configured;
    $('#myai-literature-signup').hidden = configured;
    $('#myai-literature-test').hidden = !configured;
    $('#myai-literature-delete').hidden = !configured;
    key.placeholder = configured ? 'Gespeichert – hier bei Bedarf ersetzen' : 'Schlüssel hier eintragen';
    const check = data.verification;
    if (!data.web_enabled) {
      say((configured ? 'Schlüssel gespeichert. ' : '') + 'Der Webzugriff ist aus; solange sucht MyAI auch keine Fachliteratur.');
    } else if (check) {
      say(check.ok ? '✓ Eingerichtet und geprüft.' : check.message || 'Verbindung nicht bestätigt.', check.ok ? 'verified' : 'failed');
    } else {
      say(configured ? '✓ Eingerichtet.' : 'Noch nicht eingerichtet.', configured ? 'verified' : 'idle');
    }
    controls();
  }
  function controls() {
    const ready = Boolean(current) && !busy;
    buttons.forEach(button => { button.disabled = !ready; });
    key.disabled = !ready;
    email.disabled = !ready || !current?.web_enabled;
    $('#myai-literature-request-key').disabled = email.disabled;
  }
  async function call(path, options, progress, fallback) {
    if (busy) return;
    busy = true;
    controls();
    say(progress);
    try {
      const response = await fetch(API + path, options);
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : fallback);
      busy = false;
      render(data);
      return data;
    } catch (error) {
      busy = false;
      controls();
      say(error.message || fallback, 'failed');
      return null;
    }
  }
  const post = body => ({method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});

  $('#myai-literature-save').addEventListener('click', async () => {
    const value = key.value.trim();
    if (!value) { say('Bitte den OpenAlex-Schlüssel eintragen.', 'failed'); key.focus(); return; }
    const saved = await call('', post({api_key:value}), 'Schlüssel wird geprüft und gespeichert …',
      'Der Schlüssel konnte nicht gespeichert werden.');
    if (saved) key.value = '';
  });
  $('#myai-literature-request-key').addEventListener('click', async () => {
    const value = email.value.trim();
    if (!value) { say('Bitte deine E-Mail-Adresse eintragen.', 'failed'); email.focus(); return; }
    const done = await call('/request', post({email:value}), 'Der Schlüssel wird bei OpenAlex angefordert …',
      'Der Schlüssel konnte nicht angefordert werden.');
    if (done) {
      email.value = '';
      say('Schlüssel angefordert und gespeichert. Klick jetzt den Link in der E-Mail von OpenAlex, dann funktioniert er.', 'verified');
    }
  });
  $('#myai-literature-test').addEventListener('click', () => void call('/test', {method:'POST'},
    'MyAI prüft die Verbindung zu OpenAlex …', 'Die Prüfung war nicht möglich.'));
  $('#myai-literature-delete').addEventListener('click', () => void call('', {method:'DELETE'},
    'Schlüssel wird entfernt …', 'Der Schlüssel konnte nicht entfernt werden.'));

  function show() {
    box.scrollIntoView({block:'start'});
    if (!key.disabled) key.focus({preventScroll:true});
  }
  panel.addEventListener('myai:search-settings', event => {
    key.value = '';
    email.value = '';
    if (!event.detail) { wanted = false; return; }
    current = null;
    controls();
    say('Wird geladen …');
    fetch(API).then(response => response.ok ? response.json() : Promise.reject())
      .then(data => { render(data); if (wanted) show(); })
      .catch(() => say('Die Einstellung für Fachliteratur konnte nicht geladen werden.', 'failed'));
  });
  return {
    // Also called again by the web search part once it has loaded: the part above may change its height.
    reveal() {
      wanted = true;
      if (current) show();
    },
  };
}
