// Search credentials use the existing encrypted, owner-scoped endpoint store.
// The search service is chosen independently of the chat model.
import { open as openSettings, close as closeSettings } from './settings.js?v=20261223v51';
import { getMyAIProfile, openProviderSetup } from './myaiProviderSetup.js?v=20261223v52';
import { areaGroups, serviceFacts, servicesOf } from './myaiServiceInfo.js?v=20261215v1';
import { initLiteratureSettings } from './myaiLiteratureSettings.js?v=20261223v52';
import { initWebSites } from './myaiWebSites.js?v=20261223v51';
import { SECRET_FIELD } from './myaiSecretField.js?v=20261223v52';

// Alphabetical, none first: what each service costs and does with the searches comes from the facts file.
const CHOICES = [
  ['brave', 'Brave'],
  ['shared', 'Gemeinsamer Suchdienst'],
  ['openrouter', 'OpenRouter'],
  ['searxng', 'SearXNG'],
  ['tavily', 'Tavily'],
];
const option = ([value, title]) => `<label class="myai-context-source" data-choice="${value}"${['shared', 'searxng'].includes(value) ? ' hidden' : ''}>
        <span><strong>${title}</strong><small></small></span>
        <input type="radio" name="myai-search-choice" value="${value}">
      </label>`;
// The search through OpenRouter has its own entry in the facts file; the others share their name.
const serviceId = value => (value === 'openrouter' ? 'openrouter-suche' : value);
const NAMES = {openrouter:'über OpenRouter', brave:'mit Brave', shared:'über den gemeinsamen Suchdienst',
  tavily:'mit Tavily', searxng:'mit deiner SearXNG-Suche'};

export function initSearchSettings(panel, onConfigured) {
  if (!panel) return;
  const form = document.createElement('section'); form.id = 'myai-search-settings'; form.className = 'admin-card';
  form.innerHTML = `<label class="myai-context-source">
      <span><strong>Webzugriff</strong><small id="myai-search-web-help">Im Internet suchen und Webseiten lesen, in allen Chats</small><small id="myai-search-web-status" role="status"></small></span>
      <input id="myai-search-web-toggle" type="checkbox" aria-describedby="myai-search-web-help" disabled>
    </label>
    <fieldset id="myai-search-choice" class="myai-search-choice" disabled>
      <legend>Womit soll MyAI im Internet suchen?</legend>
      <p id="myai-search-area" class="myai-search-area"></p>
      <p id="myai-search-existing" class="myai-provider-existing" role="note" hidden></p>
      ${CHOICES.map(option).join('')}
      <p id="myai-search-active" role="status" aria-live="polite"></p>
      <button id="myai-search-openrouter-setup" type="button" hidden>OpenRouter verbinden</button>
    <section id="myai-search-tavily" hidden>
      <h3>Tavily</h3>
      <p id="myai-tavily-status" role="status" aria-live="polite"></p>
      <details class="myai-search-setup"><summary>Schlüssel ändern oder entfernen</summary>
      <ol class="myai-search-steps">
        <li>Öffne <a href="https://app.tavily.com/" target="_blank" rel="noopener noreferrer">app.tavily.com</a> und melde dich an (kostenlos, ohne Kreditkarte).</li>
        <li>Kopiere dort deinen Schlüssel (beginnt mit „tvly-“).</li>
        <li>Füge ihn hier ein und tippe auf „Speichern und prüfen“.</li>
      </ol>
      <p>Tavily erhält die Suchbegriffe und den Schlüssel. Tavily sitzt in den USA und darf Suchanfragen laut eigener Datenschutzerklärung zur Verbesserung des Dienstes nutzen.
        <a href="https://www.tavily.com/privacy" target="_blank" rel="noopener noreferrer">Datenschutz bei Tavily</a></p>
      <label>Tavily-Schlüssel <input id="myai-tavily-key" ${SECRET_FIELD}></label>
      <button id="myai-tavily-save" type="button">Speichern und prüfen</button>
      <button id="myai-tavily-delete" type="button">Schlüssel entfernen</button>
      </details>
    </section>
    <details id="myai-search-developer">
      <summary>Für Entwickler: eigene SearXNG-Suche</summary>
      <p>MyAI fragt nur die eingetragene Adresse, ohne Schlüssel. Erlaubt sind HTTPS-Adressen im Internet oder im Heimnetz; unverschlüsseltes http:// nur auf diesem Gerät (z. B. http://127.0.0.1:8888). In SearXNG muss das JSON-Format eingeschaltet sein.</p>
      <label>SearXNG-Adresse <input id="myai-searxng-url" type="url" maxlength="300" placeholder="https://suche.example.org"></label>
      <p id="myai-searxng-status" role="status" aria-live="polite"></p>
      <button id="myai-searxng-save" type="button">Speichern</button>
      <button id="myai-searxng-delete" type="button" hidden>Adresse entfernen</button>
    </details>
    </fieldset>
    <fieldset id="myai-shared-search" hidden>
      <legend>Gemeinsamer Suchdienst</legend>
      <p>Mit deiner Freigabe erhält dieser Dienst die Suchbegriffe, Sprache und einen gewählten Zeitraum.</p>
      <div id="myai-shared-search-current" hidden>
        <p><code id="myai-shared-search-endpoint"></code></p>
        <button id="myai-shared-search-toggle" type="button" hidden></button>
        <button id="myai-shared-search-delete" type="button" hidden>Zugang entfernen</button>
      </div>
      <form id="myai-shared-search-form" hidden>
        <label>Suchdienst-Adresse <input name="endpoint" type="url" maxlength="300" required placeholder="https://suche.example.com/v1/search"></label>
        <label>Installationsschlüssel <input name="token" ${SECRET_FIELD} maxlength="128" required></label>
        <button type="submit">Speichern und freigeben</button>
      </form>
      <p id="myai-shared-search-status" role="status"></p>
    </fieldset>
    <section id="myai-search-brave" hidden>
    <h3>Brave</h3>
    <p id="myai-search-status" role="status" aria-live="polite" aria-atomic="true"></p>
    <details class="myai-search-setup"><summary>Schlüssel ändern oder entfernen</summary>
    <ol class="myai-search-steps">
      <li>Öffne <a href="https://brave.com/search/api/" target="_blank" rel="noopener noreferrer">brave.com/search/api</a> und lege ein kostenloses Konto an.</li>
      <li>Erstelle dort einen Suchschlüssel und kopiere ihn.</li>
      <li>Füge ihn hier ein und tippe auf „Speichern und prüfen“.</li>
    </ol>
    <p>Brave erhält die Suchbegriffe und den Suchschlüssel. Aufgerufene Webseiten erhalten die Seitenanfrage.</p>
    <p>Brave nennt für Suchprotokolle eine Speicherdauer bis zu 90 Tagen für Abrechnung und Fehlerbehebung; eine Option ohne Speicherung wird für Enterprise-Kunden angeboten.
      <a href="https://api-dashboard.search.brave.com/documentation/resources/privacy-notice" target="_blank" rel="noopener noreferrer">Datenschutz bei Brave</a> ·
      <a href="https://api-dashboard.search.brave.com/documentation/resources/terms-of-service" target="_blank" rel="noopener noreferrer">Nutzungsbedingungen</a></p>
    <label>Brave-Suchschlüssel <input id="myai-search-key" ${SECRET_FIELD}></label>
    <button id="myai-search-save" type="button" aria-describedby="myai-search-test-help">Speichern und prüfen</button>
    <button id="myai-search-test" type="button" aria-describedby="myai-search-test-help" disabled>Verbindung testen</button>
    <button id="myai-search-delete" type="button">Schlüssel entfernen</button>
    <p id="myai-search-test-help">Bei eingeschaltetem Webzugriff sendet der Test einmal den öffentlichen Suchbegriff „Brave Search“. Brave kann die Anfrage auf dein Kontingent anrechnen.</p>
    </details>
    </section>`;
  panel.append(form);
  // Right under „Webzugriff“: the pages MyAI never visits, or the only ones it may visit.
  const refreshSites = initWebSites(form.querySelector('#myai-search-web-toggle').closest('label'));
  // Literatur 1: „Fachliteratur“ sits right under the web search, with its own key.
  const literature = initLiteratureSettings(panel);
  let revealLiterature = false;
  const key = form.querySelector('#myai-search-key');
  const status = form.querySelector('#myai-search-status');
  const save = form.querySelector('#myai-search-save');
  const remove = form.querySelector('#myai-search-delete');
  const test = form.querySelector('#myai-search-test');
  const shared = form.querySelector('#myai-shared-search');
  const sharedCurrent = form.querySelector('#myai-shared-search-current');
  const sharedForm = form.querySelector('#myai-shared-search-form');
  const sharedDelete = form.querySelector('#myai-shared-search-delete');
  const sharedToggle = form.querySelector('#myai-shared-search-toggle');
  const sharedStatus = form.querySelector('#myai-shared-search-status');
  const choice = form.querySelector('#myai-search-choice');
  const active = form.querySelector('#myai-search-active');
  const openrouterSetup = form.querySelector('#myai-search-openrouter-setup');
  const braveSection = form.querySelector('#myai-search-brave');
  const tavilySection = form.querySelector('#myai-search-tavily');
  const tavilyKey = form.querySelector('#myai-tavily-key');
  const tavilyStatus = form.querySelector('#myai-tavily-status');
  const tavilySave = form.querySelector('#myai-tavily-save');
  const tavilyDelete = form.querySelector('#myai-tavily-delete');
  const searxUrl = form.querySelector('#myai-searxng-url');
  const searxStatus = form.querySelector('#myai-searxng-status');
  const searxSave = form.querySelector('#myai-searxng-save');
  const searxDelete = form.querySelector('#myai-searxng-delete');
  const area = form.querySelector('#myai-search-area');
  const existing = form.querySelector('#myai-search-existing');
  let facts = new Map();
  let accountNames = new Map();
  let sharedService = null;
  let opening = 0;
  let visible = false;
  let busy = false;
  let settings = null;
  // Set up: one line says so, everything about the key is folded away. Not yet set up: the steps lie open.
  function foldSetup(section, works) {
    const setup = section.querySelector('.myai-search-setup');
    if (setup.dataset.works !== String(works)) setup.open = !works;
    setup.dataset.works = String(works);
  }
  function showStatus(message, state = 'idle') {
    status.textContent = message;
    status.dataset.state = state;
  }
  function updateControls() {
    key.disabled = save.disabled = busy || !settings;
    remove.disabled = test.disabled = busy || !settings?.configured;
  }
  function showCheck(check) {
    const date = check.checked_at && new Date(check.checked_at);
    const lastCheck = date && Number.isFinite(date.getTime()) ? ` Letzter Test: ${date.toLocaleString('de-DE', {dateStyle:'short', timeStyle:'short'})}.` : '';
    const message = check.ok
      ? '✓ Eingerichtet und geprüft.'
      : `Verbindung nicht bestätigt. ${check.message || 'Der Test konnte nicht abgeschlossen werden.'}`;
    showStatus(message + lastCheck, check.ok ? 'verified' : 'failed');
  }
  function activeText(data) {
    if (data.active && !data.web_enabled) return 'Eingerichtet, aber der Webzugriff ist aus.';
    if (data.active) return `✓ Eingerichtet: MyAI sucht ${NAMES[data.active]}.`;
    if (data.choice === 'openrouter') return 'Für die Suche über OpenRouter fehlt noch der OpenRouter-Zugang.';
    if (!data.choice) return 'Wähle einen Suchdienst aus.';
    if (data.choice === 'shared' && !data.shared) return 'Der gemeinsame Suchdienst ist nicht verfügbar.';
    return 'Dieser Suchdienst ist noch nicht eingerichtet.';
  }
  function renderChoice(data) {
    const picked = data.choice;
    choice.querySelectorAll('input').forEach(input => { input.checked = input.value === picked; });
    for (const [value, shown] of [['searxng', data.searxng?.url || picked === 'searxng'], ['shared', data.shared || picked === 'shared']]) {
      const label = choice.querySelector(`[data-choice="${value}"]`);
      label.hidden = !shown;
      if (label.nextElementSibling?.matches('.myai-service-facts')) label.nextElementSibling.hidden = !shown;
    }
    // A plain note, no recommendation: whoever has an OpenRouter account need not open a second one for searching.
    const owner = accountNames.get(facts.get(serviceId('openrouter'))?.konto_von);
    existing.hidden = !(data.openrouter?.available && owner);
    existing.textContent = existing.hidden ? '' : `Dein ${owner}-Konto kann auch im Internet suchen. Du brauchst dafür kein zweites.`;
    active.textContent = activeText(data);
    active.dataset.state = data.active && data.web_enabled ? 'ready' : 'missing';
    openrouterSetup.hidden = !data.openrouter || data.openrouter.available || picked !== 'openrouter';
    braveSection.hidden = picked !== 'brave';
    tavilySection.hidden = picked !== 'tavily';
    const tavily = data.tavily || {};
    tavilyKey.placeholder = tavily.configured ? 'Gespeichert – hier bei Bedarf ersetzen' : 'Schlüssel hier eintragen';
    tavilyDelete.disabled = !tavily.configured;
    foldSetup(tavilySection, Boolean(tavily.configured) && tavily.verification?.ok !== false);
    if (tavily.verification) {
      tavilyStatus.textContent = tavily.verification.ok ? '✓ Eingerichtet und geprüft.'
        : `Verbindung nicht bestätigt. ${tavily.verification.message || ''}`.trim();
      tavilyStatus.dataset.state = tavily.verification.ok ? 'verified' : 'failed';
    } else {
      tavilyStatus.textContent = tavily.configured ? '✓ Eingerichtet.' : 'Noch nicht eingerichtet.';
      tavilyStatus.dataset.state = tavily.configured ? 'verified' : 'idle';
    }
    const searx = data.searxng?.url || '';
    if (document.activeElement !== searxUrl) searxUrl.value = searx;
    searxDelete.hidden = !searx;
    choice.disabled = false;
  }
  function render(data) {
    settings = data;
    renderChoice(data);
    key.placeholder = data.configured ? 'Gespeichert – hier bei Bedarf ersetzen' : 'Schlüssel hier eintragen';
    updateControls();
    foldSetup(braveSection, Boolean(data.configured) && data.verification?.ok !== false);
    if (!busy) {
      if (data.verification) showCheck(data.verification);
      else if (data.configured) showStatus('✓ Eingerichtet.', 'verified');
      else showStatus('Noch nicht eingerichtet.');
    }
    sharedService = data.shared || null;
    shared.hidden = !sharedService || data.choice !== 'shared';
    sharedCurrent.hidden = !sharedService;
    sharedForm.hidden = !sharedService?.stored;
    sharedDelete.hidden = !sharedService?.stored;
    sharedToggle.hidden = !sharedService || !!sharedService.stored;
    if (sharedService) {
      form.querySelector('#myai-shared-search-endpoint').textContent = sharedService.endpoint;
      sharedToggle.textContent = sharedService.enabled ? 'Freigabe widerrufen' : 'Gemeinsamen Dienst freigeben';
      sharedStatus.textContent = sharedService.enabled
        ? 'Freigegeben.'
        : 'Freigabe aus.';
    }
    sharedForm.elements.token.value = '';
    sharedForm.elements.endpoint.value = sharedService?.stored ? sharedService.endpoint : '';
    if (data.active) onConfigured?.(data.active);
  }
  let changes = 0;
  async function refresh(isCurrent = () => true) {
    const started = changes;
    const response = await fetch('/api/myai/assistant/search');
    if (!response.ok) throw new Error('Sucheinstellungen konnten nicht geladen werden. Bitte Anmeldung prüfen.');
    const data = await response.json();
    // A change saved meanwhile already rendered the newer state.
    if (isCurrent() && started === changes) render(data);
  }
  // Under each service: what it costs, what it does with the searches, and the details behind a tap.
  void getMyAIProfile().then(profile => {
    facts = servicesOf(profile.service_info);
    accountNames = new Map(profile.model_providers.map(item => [item.id, item.label]));
    area.textContent = areaGroups(profile.service_info, 'suche').sentence;
    for (const [value, title] of CHOICES) {
      const service = facts.get(serviceId(value));
      const label = choice.querySelector(`[data-choice="${value}"]`);
      if (!service || !label) continue;
      label.querySelector('small').textContent = service.liefert;
      const details = serviceFacts(service, title);
      details.hidden = label.hidden;
      label.after(details);
    }
    if (settings) renderChoice(settings);
  }).catch(() => {});
  panel.addEventListener('myai:search-settings', event => {
    const current = ++opening;
    visible = Boolean(event.detail);
    key.value = '';
    sharedForm.elements.token.value = '';
    if (!event.detail) { revealLiterature = false; return; }
    void refreshSites();
    const isCurrent = () => current === opening;
    settings = null;
    updateControls();
    shared.disabled = true;
    choice.disabled = true;
    showStatus(busy ? 'Brave-Zugang wird geprüft …' : 'Sucheinstellungen werden geladen …');
    refresh(isCurrent).then(() => {
      if (isCurrent()) shared.disabled = false;
      if (isCurrent() && revealLiterature) literature.reveal();
    }).catch(error => {
      if (isCurrent()) showStatus(error.message, 'failed');
    });
  });
  async function changeShared(path, options) {
    const controls = [sharedToggle, sharedDelete, ...sharedForm.elements];
    controls.forEach(control => { control.disabled = true; });
    sharedStatus.textContent = 'Suchzugang wird gespeichert …';
    try {
      const response = await fetch('/api/myai/assistant/search/shared' + path, options);
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || 'Suchzugang konnte nicht gespeichert werden.');
      render(data);
    } catch (error) {
      sharedStatus.textContent = error.message;
    } finally {
      controls.forEach(control => { control.disabled = false; });
    }
  }
  const put = body => ({method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  sharedToggle.addEventListener('click', async () => {
    if (!sharedService) return;
    await changeShared('', put({enabled:!sharedService.enabled, endpoint:sharedService.endpoint}));
  });
  sharedForm.addEventListener('submit', event => {
    event.preventDefault();
    void changeShared('/connection', put({
      endpoint:sharedForm.elements.endpoint.value.trim(), token:sharedForm.elements.token.value.trim(),
    }));
  });
  sharedDelete.addEventListener('click', () => void changeShared('/connection', {method:'DELETE'}));
  async function changePersonal(progress, action) {
    if (busy || !settings) return;
    const current = opening;
    const isCurrent = () => current === opening;
    busy = true;
    updateControls();
    showStatus(progress);
    let data, failure;
    try {
      data = await action(isCurrent);
    } catch (error) {
      failure = error.message;
    }
    busy = false;
    updateControls();
    if (isCurrent()) {
      if (data) render(data);
      if (failure) showStatus(failure, 'failed');
    } else if (visible) {
      const reopened = opening;
      await refresh(() => reopened === opening).catch(error => {
        if (reopened === opening) showStatus(error.message, 'failed');
      });
    }
  }
  async function searchRequest(path, options, fallback) {
    const response = await fetch('/api/myai/assistant/search' + path, options);
    const data = await response.json();
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : fallback);
    return data;
  }
  async function verify(data, isCurrent) {
    if (isCurrent()) showStatus('Schlüssel gespeichert. MyAI prüft die Verbindung zu Brave …');
    const verification = await searchRequest('/test', {method:'POST'}, 'Der Verbindungstest war nicht möglich.');
    return {...data, verification};
  }
  save.addEventListener('click', () => {
    const api_key = key.value.trim();
    if (!api_key) { showStatus('Bitte einen Brave-Schlüssel eintragen.', 'failed'); return; }
    void changePersonal('Schlüssel wird gespeichert …', async isCurrent => {
      const saved = await searchRequest('', {...put({api_key}), method:'POST'}, 'Schlüssel konnte nicht gespeichert werden.');
      if (isCurrent()) {
        key.value = '';
        render(saved);
      }
      if (!saved.web_enabled) return saved;
      try {
        return await verify(saved, isCurrent);
      } catch (error) {
        throw new Error(`Schlüssel gespeichert. ${error.message}`);
      }
    });
  });
  remove.addEventListener('click', () => void changePersonal('Schlüssel wird entfernt …', async isCurrent => {
    const data = await searchRequest('', {method:'DELETE'}, 'Schlüssel konnte nicht entfernt werden.');
    if (isCurrent()) key.value = '';
    return data;
  }));
  test.addEventListener('click', () => void changePersonal('MyAI prüft die Verbindung zu Brave …',
    isCurrent => verify(settings, isCurrent)));
  async function changeSearch(path, options, message, statusLine) {
    changes++;
    try {
      const data = await searchRequest(path, options, message);
      render(data);
      return data;
    } catch (error) {
      statusLine.textContent = error.message;
      statusLine.dataset.state = 'failed';
      return null;
    }
  }
  choice.addEventListener('change', event => {
    if (event.target.name !== 'myai-search-choice') return;
    choice.disabled = true;
    void changeSearch('/choice', put({choice:event.target.value}), 'Die Auswahl konnte nicht gespeichert werden.', active)
      .then(saved => {
        if (!saved) choice.querySelectorAll('input[type="radio"]').forEach(input => { input.checked = input.value === settings?.choice; });
      })
      .finally(() => { choice.disabled = false; });
  });
  openrouterSetup.addEventListener('click', () => {
    closeSettings({immediate:true});
    openProviderSetup('openrouter');
  });
  tavilySave.addEventListener('click', async () => {
    const api_key = tavilyKey.value.trim();
    if (!api_key) { tavilyStatus.textContent = 'Bitte einen Tavily-Schlüssel eintragen.'; tavilyStatus.dataset.state = 'failed'; return; }
    tavilySave.disabled = true;
    tavilyStatus.textContent = 'Schlüssel wird gespeichert …';
    const saved = await changeSearch('/tavily', {...put({api_key}), method:'POST'}, 'Schlüssel konnte nicht gespeichert werden.', tavilyStatus);
    if (saved) {
      tavilyKey.value = '';
      if (saved.web_enabled) {
        tavilyStatus.textContent = 'Schlüssel gespeichert. MyAI prüft die Verbindung zu Tavily …';
        try {
          await searchRequest('/tavily/test', {method:'POST'}, 'Der Verbindungstest war nicht möglich.');
          await refresh();
        } catch (error) {
          tavilyStatus.textContent = `Schlüssel gespeichert. ${error.message}`;
          tavilyStatus.dataset.state = 'failed';
        }
      }
    }
    tavilySave.disabled = false;
  });
  tavilyDelete.addEventListener('click', () => void changeSearch('/tavily', {method:'DELETE'},
    'Schlüssel konnte nicht entfernt werden.', tavilyStatus));
  searxSave.addEventListener('click', async () => {
    searxStatus.textContent = 'Adresse wird gespeichert …';
    searxStatus.dataset.state = 'idle';
    const saved = await changeSearch('/searxng', put({url:searxUrl.value.trim()}), 'Die Adresse konnte nicht gespeichert werden.', searxStatus);
    if (saved) {
      searxStatus.textContent = 'Gespeichert. Wähle „SearXNG“ oben, damit MyAI darüber sucht.';
      searxStatus.dataset.state = 'verified';
    }
  });
  searxDelete.addEventListener('click', async () => {
    if (await changeSearch('/searxng', {method:'DELETE'}, 'Die Adresse konnte nicht entfernt werden.', searxStatus)) {
      searxStatus.textContent = 'Adresse entfernt.';
      searxStatus.dataset.state = 'idle';
    }
  });
  return place => {
    revealLiterature = place === 'literature';
    openSettings('search');
    if (revealLiterature) literature.reveal();
  };
}
