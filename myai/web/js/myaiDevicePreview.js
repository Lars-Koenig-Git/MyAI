// Local device pairing and status. The native host runs future syncs.
const previewPath = '/api/myai/assistant/devices/preview';
const recordLabels = new Map(Object.entries({note: 'Notiz', task: 'Aufgabe', calendar: 'Termin', calendar_catalog: 'Kalender',
  chat: 'Chat', project: 'Projekt', document: 'Dokument', memory: 'Erinnerung', preference: 'Einstellung',
  gallery: 'Galeriebild', gallery_album: 'Album', skill: 'Arbeitsweise', work: 'Auftrag', contact: 'Kontakt'}));
const preferenceLabels = new Map(Object.entries({persona_custom: 'Eigene Persona',
  myai_memory_threshold: 'Mindesttreffer für Erinnerungen', myai_memory_context_chars: 'Textbudget für Erinnerungen',
  myai_context_compact_at: 'Grenze für Zusammenfassungen', myai_context_auto_compact: 'Automatisch zusammenfassen',
  myai_assistant_name: 'Name deiner KI', 'web-sites': 'Seitenlisten der Websuche',
  myai_automation_pause: '„Alle anhalten“ der Automationen'}));
// U6: the model setup syncs one entry per provider, task and personality.
const modelSetupLabels = [['model-provider-', 'Modell beim Anbieter'], ['model-role-', 'Modell nach Aufgabe'],
  ['persona-model-', 'Modell einer Persönlichkeit']];
function preferenceLabel(reference) {
  return preferenceLabels.get(reference) || modelSetupLabels.find(([prefix]) => reference.startsWith(prefix))?.[1];
}

// U6: for a device paired by hand, one key goes to one paired device only on a click.
const keyStates = {
  waiting: 'wartet auf die nächste Verbindung mit dem Gerät.',
  sent: 'gesendet, Bestätigung fehlt. Schau dort unter Einstellungen → Protokoll nach oder sende ihn noch einmal.',
  stored: 'dort übernommen.',
  same: 'war dort schon gespeichert.',
  kept: 'nicht übernommen: Dort ist schon ein anderer gespeichert und bleibt. Lösche ihn dort zuerst, wenn du diesen nutzen willst.',
  refused: 'dort nicht angenommen, weil er nicht zur Einrichtung dort passt.',
  missing: 'hier nicht mehr gespeichert, daher nicht gesendet.',
  expired: 'nicht angekommen: Das Gerät war zehn Minuten nicht erreichbar oder braucht eine neuere MyAI-Version.',
};

export function keyLabel(label) {
  return label.includes(' ') ? `Schlüssel für ${label}` : `${label}-Schlüssel`;
}

// U7: within one account keys follow on their own; only a missing one needs typing once.
// Only devices joined to the account take a key on their own; a device paired by hand does not.
export function missingKeyHint(label, accountDevices = false) {
  return `${label} ist eingerichtet, der ${keyLabel(label)} fehlt noch. Gib ihn hier unter „KI verbinden“ ein. `
    + (accountDevices ? 'Deine anderen Geräte mit demselben Konto bekommen ihn dann von selbst.'
      : 'Deine anderen Geräte bekommen ihn, sobald du sie über „Gerät hinzufügen“ mit diesem Konto verbindest.');
}

// Whether another device belongs to this account (U7); unknown counts as no.
export async function hasAccountDevices() {
  try {
    const response = await fetch('/api/myai/assistant/devices/account', {credentials: 'same-origin'});
    return response.ok && ((await response.json()).account_devices || []).length > 0;
  } catch {
    return false;
  }
}

// The kind is what the other device says; two alike get a short code from their device code.
function deviceNames(devices) {
  const base = devices.map(device => {
    const kind = device.last?.peer_device;
    return kind === 'phone' ? 'Handy' : kind === 'pc' ? 'PC' : `Gerät ${device.host}`;
  });
  return base.map((name, index) => (base.filter(other => other === name).length > 1
    ? `${name} (${devices[index].pin_hex.slice(0, 6)})` : name));
}

async function request(path = '', method = 'GET', body) {
  const response = await fetch(previewPath + path, {method, credentials: 'same-origin',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  const data = await response.json().catch(() => null);
  if (!response.ok || !data) {
    throw new Error(typeof data?.detail === 'string' ? data.detail : 'Gerätevergleich fehlgeschlagen.');
  }
  return data;
}

function release(id) {
  return fetch(previewPath + '/' + id, {method: 'DELETE', credentials: 'same-origin', keepalive: true})
    .catch(() => {});
}

// N1 a: chats over a limit of the sync are named; they stay on this device.
function tooLarge(names) {
  if (!Array.isArray(names) || !names.length) return '';
  const quoted = names.map(name => `„${name}“`).join(', ');
  return names.length === 1
    ? ` Der Chat ${quoted} ist zu groß für den Abgleich und bleibt nur auf diesem Gerät.`
    : ` Die Chats ${quoted} sind zu groß für den Abgleich und bleiben nur auf diesem Gerät.`;
}

/** N1 a: site lists of the web search that would be too long together stay as they are on each device. */
function sitesTooLong(names) {
  if (!Array.isArray(names) || !names.length) return '';
  const quoted = names.map(name => `„${name}“`).join(' und ');
  return names.length === 1
    ? ` Die Liste ${quoted} der Websuche ist auf beiden Geräten zusammen zu lang. Bitte auf einem Gerät kürzen.`
    : ` Die Listen ${quoted} der Websuche sind auf beiden Geräten zusammen zu lang. Bitte auf einem Gerät kürzen.`;
}

function quoted(names) {
  return names.map(name => `„${name}“`).join(', ');
}

/** 12a: values of add-ons that did not travel in this sync (no room, or not transferable) are named. */
function packagesWaiting(names) {
  if (!Array.isArray(names) || !names.length) return '';
  return ` Die Paketdaten in ${quoted(names)} konnten diesmal nicht übertragen werden.`;
}

/** 12a: too many values of both devices together are not joined; each device keeps its own. */
function packagesCrowded(names) {
  if (!Array.isArray(names) || !names.length) return '';
  return ` In ${quoted(names)} sind es auf beiden Geräten zusammen zu viele Einträge. `
    + 'Die Paketdaten bleiben auf beiden Geräten getrennt erhalten.';
}

/** 14a: how the tables of a project are read did not travel in this sync (no room, or not transferable). */
function tablesWaiting(names) {
  if (!Array.isArray(names) || !names.length) return '';
  return ` Wie die Tabellen in ${quoted(names)} gelesen werden, konnte diesmal nicht übertragen werden.`;
}

/** 14a: both devices together had more tables than a project keeps; the ones chosen longest ago went. */
function tablesDropped(names) {
  if (!Array.isArray(names) || !names.length) return '';
  return ` Zu viele Tabellen in einem Vorhaben: Wie ${quoted(names)} gelesen werden, wurde nicht behalten.`;
}

/** 14a: what the other device sent about how the tables are read did not pass the check; nothing of it was kept. */
function tablesRefused(names) {
  if (!Array.isArray(names) || !names.length) return '';
  return ` Wie die Tabellen in ${quoted(names)} gelesen werden, kam unbrauchbar an und wurde nicht übernommen.`;
}

export function syncSummary(result) {
  const text = `${result.added} neu, ${result.updated} aktualisiert, ${result.removed} gelöscht.`;
  const conflicts = result.conflicts ? ` Konflikte: ${result.conflicts}.` : '';
  const excluded = result.excluded ? ` ${result.excluded} Einträge konnten in dieser Fassung nicht abgeglichen werden.` : '';
  return text + conflicts + excluded + tooLarge(result.too_large) + sitesTooLong(result.sites_too_long)
    + packagesWaiting(result.packages_waiting) + packagesCrowded(result.packages_crowded)
    + tablesWaiting(result.tables_waiting) + tablesDropped(result.tables_dropped)
    + tablesRefused(result.tables_refused);
}

function conflictDetails(result, heading, {pin, actOnConflict} = {}) {
  if (!result.conflict_details?.length) return null;
  const details = document.createElement('details');
  const summary = document.createElement('summary');
  summary.textContent = heading;
  if (pin) summary.dataset.refreshKey = `details:${pin}`;
  const items = document.createElement('ul');
  for (const conflict of result.conflict_details) {
    const item = document.createElement('li');
    const label = recordLabels.get(conflict.kind) || 'Eintrag';
    const title = conflict.title || (conflict.kind === 'preference' && preferenceLabel(conflict.reference));
    const record = title ? `${label} „${title}“` : `${label} (${conflict.reference.slice(0, 12)})`;
    const state = conflict.reason === 'rejected' ? 'Übernahme fehlgeschlagen.'
      : !conflict.local_present ? 'Auf diesem Gerät fehlte der Eintrag.'
        : !conflict.peer_present ? 'Auf dem anderen Gerät fehlte der Eintrag.'
          : 'Die Fassungen waren unterschiedlich.';
    item.textContent = `${record}. ${state}`;
    const resolution = conflict.resolution;
    if (pin && resolution && /^[0-9a-f]{64}$/.test(resolution.token || '')
        && ['ready', 'queued'].includes(resolution.state)) {
      const keepDocumentCopy = conflict.kind === 'document' && resolution.action === 'keep_document_copy';
      const comparison = document.createElement('section');
      comparison.className = 'myai-device-resolution';
      comparison.setAttribute('aria-label', `Fassungsvergleich für ${record}`);
      const local = document.createElement('div');
      local.className = 'myai-device-resolution-version';
      local.setAttribute('role', 'group');
      const localHeading = document.createElement('h4');
      localHeading.textContent = 'Dieses Gerät';
      const localText = document.createElement('div');
      localText.className = 'myai-device-resolution-text';
      localText.textContent = resolution.local;
      local.append(localHeading, localText);
      const peer = document.createElement('div');
      peer.className = 'myai-device-resolution-version';
      peer.setAttribute('role', 'group');
      const peerHeading = document.createElement('h4');
      peerHeading.textContent = 'Anderes Gerät';
      const peerText = document.createElement('div');
      peerText.className = 'myai-device-resolution-text';
      peerText.textContent = resolution.peer;
      peer.append(peerHeading, peerText);
      comparison.append(local, peer);
      item.append(comparison);

      const actions = document.createElement('div');
      actions.className = 'myai-device-resolution-actions';
      const stateText = document.createElement('span');
      stateText.setAttribute('role', 'status');
      stateText.textContent = keepDocumentCopy && resolution.state === 'queued'
        ? 'Kopie und Übernahme vorgemerkt. Beim Abgleich wird dein gespeichertes Dokument samt Verlauf als separate Kopie erhalten und die Fassung des anderen Geräts übernommen, wenn beide Fassungen unverändert sind.'
        : resolution.state === 'queued'
        ? 'Übernahme vorgemerkt. Beim Abgleich wird sie ausgeführt, wenn beide Fassungen unverändert sind.'
        : 'Beide Fassungen bleiben erhalten, bis du eine Übernahme vormerkst.';
      actions.append(stateText);
      const action = document.createElement('button');
      action.type = 'button';
      action.dataset.refreshKey = `${resolution.state === 'queued' ? 'cancel' : 'takeover'}:${pin}:${resolution.token}`;
      action.textContent = resolution.state === 'queued'
        ? 'Vormerkung zurücknehmen'
        : keepDocumentCopy ? 'Mein gespeichertes Dokument samt Verlauf als Kopie behalten und andere Fassung übernehmen'
        : conflict.peer_present ? 'Fassung des anderen Geräts hier übernehmen' : 'Löschung hier übernehmen';
      action.addEventListener('click', () => actOnConflict?.({
        pin, token: resolution.token, queued: resolution.state === 'queued', action, stateText, keepDocumentCopy,
      }));
      actions.append(action);
      item.append(actions);
    }
    items.append(item);
  }
  const remainder = result.conflicts - result.conflict_details.length;
  if (remainder > 0) {
    const item = document.createElement('li');
    item.textContent = `Weitere Konflikte: ${remainder}.`;
    items.append(item);
  }
  details.append(summary, items);
  return details;
}

export function initMyaiDevicePreview(nav) {
  if (!nav) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.id = 'myai-device-preview-open';
  button.className = 'myai-nav-item';
  button.textContent = 'Geräte von Hand koppeln';
  nav.append(button);

  const dialog = document.createElement('dialog');
  dialog.id = 'myai-device-preview-dialog';
  dialog.className = 'myai-backup-dialog';
  dialog.style.cssText = 'width:min(90vw,620px);max-height:85vh;overflow:auto;padding:20px;color:var(--fg,#eee);background:var(--panel,#101d29);border:1px solid var(--border,#345);border-radius:var(--radius-xl)';
  dialog.setAttribute('aria-labelledby', 'myai-device-title');
  dialog.innerHTML = `
    <h2 id="myai-device-title">Geräteabgleich</h2>
    <label>Aktion
      <select data-device-intent>
        <option value="sync">Geräte koppeln und synchronisieren</option>
        <option value="compare">Notizen vergleichen</option>
      </select>
    </label>
    <p data-device-scope></p>
    <button type="button" data-device-start>Gerätecode erstellen</button>
    <section data-device-offer hidden>
      <label>Geräteangebot zum Weitergeben
        <textarea data-device-own readonly rows="3" style="width:100%;box-sizing:border-box"></textarea>
      </label>
      <button type="button" data-device-copy>Geräteangebot kopieren</button>
      <p>Eigener Prüfcode <code data-device-own-fingerprint style="overflow-wrap:anywhere"></code></p>
      <form>
        <label>Geräteangebot der Gegenstelle
          <textarea data-device-peer required maxlength="4096" rows="3" style="width:100%;box-sizing:border-box"></textarea>
        </label>
        <label>Prüfcode, den die Gegenstelle auf ihrem Bildschirm anzeigt
          <input data-device-fingerprint required minlength="64" maxlength="64" spellcheck="false" autocapitalize="off" style="display:block;width:100%;box-sizing:border-box">
        </label>
        <label>Dieses Gerät
          <select data-device-mode>
            <option value="listen">Auf Verbindung warten</option>
            <option value="connect">Mit dem wartenden Gerät verbinden</option>
          </select>
        </label>
        <label><span data-device-host-label>Eigene lokale IP-Adresse</span>
          <input data-device-host required maxlength="45" spellcheck="false" autocapitalize="off" style="display:block;width:100%;box-sizing:border-box">
        </label>
        <label data-device-port-label hidden>Port vom wartenden Gerät
          <input data-device-port type="number" min="1" max="65535" inputmode="numeric">
        </label>
        <p>Vergleiche den Prüfcode direkt mit dem Bildschirm des anderen Geräts. Gib auf dem verbindenden Gerät anschließend Adresse und Port des wartenden Geräts ein.</p>
        <button type="submit">Geräte verbinden</button>
      </form>
    </section>
    <p data-device-address hidden></p>
    <p data-device-status role="status"></p>
    <div data-device-conflicts></div>
    <section data-device-paired hidden>
      <h3>Gekoppelte Geräte</h3>
      <ul data-device-links></ul>
    </section>
    <section data-device-keys hidden>
      <h3>Schlüssel an ein gekoppeltes Gerät senden</h3>
      <p>Modelle und Einstellungen gleicht MyAI ab, Schlüssel nie. Hier schickst du einen einzelnen Schlüssel verschlüsselt an ein gekoppeltes Gerät; er geht bei der nächsten Verbindung hinüber.</p>
      <ul data-device-key-list></ul>
      <div data-device-key-confirm role="group" aria-labelledby="myai-device-key-question" hidden>
        <p id="myai-device-key-question" data-device-key-question></p>
        <button type="button" data-device-key-yes>Senden</button>
        <button type="button" data-device-key-no>Abbrechen</button>
      </div>
      <p data-device-key-received></p>
    </section>
    <button type="button" data-device-close>Schließen</button>`;
  document.body.append(dialog);

  const get = key => dialog.querySelector(`[data-device-${key}]`);
  const form = dialog.querySelector('form');
  const message = value => { get('status').textContent = value; };
  let id = null;
  let generation = 0;
  let timer;
  let linkTimer;
  let busy = false;
  let offerRequest = null;
  let closing = null;
  let shownLinks = '';
  let linkRefresh = 0;
  const conflictBusy = new Set();
  let keyChoice = null;

  function modeChanged() {
    const target = get('mode').value === 'connect';
    get('host-label').textContent = target ? 'Lokale IP-Adresse des wartenden Geräts' : 'Eigene lokale IP-Adresse';
    get('port-label').hidden = !target;
    get('port').required = target;
  }

  function scopeChanged() {
    get('scope').textContent = get('intent').value === 'sync'
      ? 'Kopple beide Geräte einmal im selben lokalen Netzwerk. MyAI gleicht deine persönlichen Inhalte ab, solange beide Apps erreichbar sind. Wenn sich Änderungen widersprechen, zeigt MyAI den Konflikt an.'
      : 'Beim Vergleich tauschen die Geräte Kennungen und Prüfsummen aus. Notiztexte und Änderungen bleiben auf dem jeweiligen Gerät.';
  }

  async function refreshLinks(previousFocus) {
    if (!dialog.open) return;
    const refresh = ++linkRefresh;
    try {
      const [{devices}, keyData] = await Promise.all([request('/paired/list'), request('/paired/keys')]);
      if (!dialog.open || refresh !== linkRefresh) return;
      const serialized = JSON.stringify([devices, keyData]);
      if (shownLinks === serialized) return;
      shownLinks = serialized;
      renderKeys(devices, keyData);
      get('paired').hidden = !devices.length;
      const list = get('links');
      const active = document.activeElement;
      const focusKey = active && list.contains(active) ? active.dataset.refreshKey : previousFocus;
      const expanded = new Set([...list.querySelectorAll('details[open]')].map(details => details.dataset.peer));
      list.replaceChildren();
      const actOnConflict = async ({pin, token, queued, action, stateText, keepDocumentCopy}) => {
        const localKey = `${pin}:${token}`;
        if (conflictBusy.has(localKey)) return;
        conflictBusy.add(localKey);
        const actionFocus = document.activeElement === action ? action.dataset.refreshKey : undefined;
        action.disabled = true;
        stateText.textContent = queued ? 'Vormerkung wird zurückgenommen …'
          : keepDocumentCopy ? 'Kopie und Übernahme werden vorgemerkt …' : 'Übernahme wird vorgemerkt …';
        try {
          const response = queued
            ? await request(`/paired/${encodeURIComponent(pin)}/conflicts/${token}`, 'DELETE')
            : await request(`/paired/${encodeURIComponent(pin)}/conflicts`, 'POST', {token});
          if (queued) {
            if (response.state !== 'cancelled') throw new Error('Die Vormerkung konnte nicht zurückgenommen werden.');
            message('Vormerkung zurückgenommen.');
          } else {
            if (response.state !== 'queued') throw new Error('Die Übernahme konnte nicht vorgemerkt werden.');
            stateText.textContent = keepDocumentCopy ? 'Kopie und Übernahme vorgemerkt.' : 'Übernahme vorgemerkt.';
            message(keepDocumentCopy
              ? 'Kopie und Übernahme vorgemerkt. MyAI prüft beide Fassungen beim nächsten Abgleich erneut.'
              : 'Übernahme vorgemerkt. MyAI prüft beide Fassungen beim nächsten Abgleich erneut.');
          }
          shownLinks = '';
          await refreshLinks(actionFocus);
        } catch (error) {
          stateText.textContent = error.message;
          action.disabled = false;
          message(error.message);
        } finally {
          action.disabled = false;
          conflictBusy.delete(localKey);
        }
      };
      for (const device of devices) {
        const row = document.createElement('li');
        const stamp = device.last?.completed_at ? new Date(device.last.completed_at * 1000).toLocaleString('de-DE') : '';
        const state = device.last ? `Letzter Abgleich${stamp ? ' am ' + stamp : ''}: ` + syncSummary(device.last) : 'Warte auf Abgleich.';
        // „Kopplung aufheben“ lives under Einstellungen → Daten und Sicherung → Geräte.
        row.append(document.createTextNode(`${device.host} · ${device.pin_hex.slice(0, 12)} · ${state}`));
        const last = device.last;
        const details = last && conflictDetails(last, 'Konflikte beim letzten Abgleich', {
          pin: device.pin_hex,
          actOnConflict,
        });
        if (details) {
          details.dataset.peer = device.pin_hex;
          details.open = expanded.has(device.pin_hex);
          row.append(details);
        }
        list.append(row);
        const pending = device.pending_conflict_choices || [];
        if (pending.length) {
          const pendingList = document.createElement('ul');
          pendingList.setAttribute('aria-label', 'Vorgemerkte Fassungsübernahmen');
          for (const choice of pending) {
            if (!/^[0-9a-f]{64}$/.test(choice.token)) continue;
            const pendingItem = document.createElement('li');
            const label = recordLabels.get(choice.kind) || 'Eintrag';
            const name = choice.reference ? ` (${String(choice.reference).slice(0, 12)})` : '';
            const stateText = document.createElement('span');
            stateText.setAttribute('role', 'status');
            stateText.textContent = `${label}${name}: Übernahme vorgemerkt. MyAI prüft beide Fassungen beim nächsten Abgleich erneut. `;
            const cancel = document.createElement('button');
            cancel.type = 'button';
            cancel.textContent = 'Vormerkung zurücknehmen';
            cancel.dataset.refreshKey = `cancel:${device.pin_hex}:${choice.token}`;
            cancel.addEventListener('click', () => actOnConflict({
              pin: device.pin_hex, token: choice.token, queued: true, action: cancel, stateText,
            }));
            pendingItem.append(stateText, cancel);
            pendingList.append(pendingItem);
          }
          if (pendingList.childElementCount) row.append(pendingList);
          const remaining = device.pending_conflict_count - pending.length;
          if (remaining > 0) row.append(document.createTextNode(`Weitere vorgemerkte Übernahmen: ${remaining}.`));
        }
      }
      if (focusKey) {
        const keyed = [...list.querySelectorAll('[data-refresh-key]')];
        let target = keyed.find(element => element.dataset.refreshKey === focusKey);
        if (!target && focusKey.startsWith('takeover:')) {
          target = keyed.find(element => element.dataset.refreshKey === focusKey.replace('takeover:', 'cancel:'));
        } else if (!target && focusKey.startsWith('cancel:')) {
          target = keyed.find(element => element.dataset.refreshKey === focusKey.replace('cancel:', 'takeover:'));
        }
        if (!target && (focusKey.startsWith('cancel:') || focusKey.startsWith('takeover:'))) {
          const pin = focusKey.split(':')[1];
          target = keyed.find(element => element.dataset.refreshKey === `details:${pin}`);
        }
        target?.focus({preventScroll: true});
      }
    } catch (error) {
      if (dialog.open) message(error.message);
    }
  }

  function renderKeys(devices, {keys = [], received = []}) {
    get('keys').hidden = !devices.length || (!keys.length && !received.length);
    const latest = received.find(item => item.stored);
    get('key-received').textContent = latest
      ? `Zuletzt hier angekommen: ${latest.summary} (${new Date(latest.at + 'Z').toLocaleString('de-DE')}).` : '';
    if (keyChoice) return; // Keep an open question in place.
    const list = get('key-list');
    list.replaceChildren();
    const names = deviceNames(devices);
    devices.forEach((device, index) => {
      const name = names[index];
      for (const key of keys) {
        const row = document.createElement('li');
        const state = device.keys?.[key.name];
        const text = document.createElement('span');
        text.setAttribute('role', 'status');
        text.textContent = state ? `${key.label} an „${name}“: ${keyStates[state] || ''} ` : '';
        const send = document.createElement('button');
        send.type = 'button';
        send.dataset.keySend = `${device.pin_hex}:${key.name}`;
        send.textContent = `${key.label} an „${name}“ senden`;
        send.disabled = state === 'waiting';
        send.addEventListener('click', () => {
          keyChoice = {pin: device.pin_hex, name: key.name, label: key.label, device: name};
          get('key-question').textContent = `Den ${key.label} an „${name}“ senden? Danach kann auch dieses Gerät ihn nutzen. `
            + 'Löschst du ihn später hier, bleibt er dort.';
          get('key-confirm').hidden = false;
          get('key-yes').focus();
        });
        row.append(text, send);
        list.append(row);
      }
    });
  }

  function closeKeyQuestion() {
    keyChoice = null;
    get('key-confirm').hidden = true;
    shownLinks = '';
  }

  get('key-no').addEventListener('click', () => {
    closeKeyQuestion();
    void refreshLinks();
  });
  get('key-yes').addEventListener('click', async () => {
    const choice = keyChoice;
    if (!choice) return;
    get('key-yes').disabled = true;
    try {
      await request(`/paired/${encodeURIComponent(choice.pin)}/keys`, 'POST', {name: choice.name});
      message(`${choice.label} geht bei der nächsten Verbindung an „${choice.device}“.`);
    } catch (error) {
      message(error.message);
    } finally {
      get('key-yes').disabled = false;
      closeKeyQuestion();
      void refreshLinks();
    }
  });

  function end() {
    ++generation;
    ++linkRefresh;
    clearTimeout(timer);
    clearInterval(linkTimer);
    shownLinks = '';
    keyChoice = null;
    get('key-confirm').hidden = true;
    get('conflicts').replaceChildren();
    if (id) closing = release(id);
    id = null;
    busy = false;
    form.reset();
    modeChanged();
    get('address').hidden = true;
    get('address').textContent = '';
    get('offer').hidden = true;
    get('own').value = '';
    get('own-fingerprint').textContent = '';
    get('start').hidden = false;
    get('start').disabled = false;
    get('intent').disabled = false;
    message('');
  }

  async function poll(key, version) {
    if (generation !== version || !dialog.open) return;
    try {
      const data = await request('/' + key);
      if (generation !== version || !dialog.open) return;
      switch (data.state) {
        case 'ready':
        case 'starting':
        case 'listening':
        case 'connecting':
        case 'finishing':
          timer = setTimeout(() => poll(key, version), 1000);
          return;
        case 'complete':
          if (data.sync) {
            message('Geräte gekoppelt. ' + syncSummary(data.sync));
            const details = conflictDetails(data.sync, 'Konflikte beim Koppeln');
            if (details) get('conflicts').replaceChildren(details);
            void refreshLinks();
            window.dispatchEvent(new Event('calendar-refresh'));
          } else {
            message(`${data.matching} gleiche Notizen. ${data.different} Abweichungen. Beide Bestände bleiben unverändert.`);
          }
          break;
        case 'expired':
          message('Der Gerätecode ist abgelaufen. Erstelle auf beiden Geräten einen neuen Gerätecode.');
          break;
        default:
          message('Direkte Verbindung fehlgeschlagen. Prüfe die Gerätecodes, Adresse und die lokale Firewall.');
      }
    } catch (error) {
      if (generation !== version) return;
      message(error.message);
    }
    closing = release(key);
    id = null;
    get('address').hidden = true;
    get('offer').hidden = true;
    get('start').hidden = false;
    get('start').disabled = false;
    get('intent').disabled = false;
    busy = false;
  }

  scopeChanged();
  button.addEventListener('click', () => {
    dialog.showModal();
    void refreshLinks();
    linkTimer = setInterval(refreshLinks, 5000);
  });
  get('close').addEventListener('click', () => dialog.close());
  dialog.addEventListener('close', end);
  window.addEventListener('pagehide', end);
  get('mode').addEventListener('change', modeChanged);
  get('intent').addEventListener('change', scopeChanged);
  get('copy').addEventListener('click', async () => {
    try {
      await navigator.clipboard.writeText(get('own').value);
      message('Geräteangebot kopiert.');
    } catch {
      get('own').select();
      message('Das Geräteangebot ist markiert. Kopiere es über dein Gerät.');
    }
  });
  get('start').addEventListener('click', async () => {
    if (busy || id) return;
    const version = ++generation;
    busy = true;
    get('conflicts').replaceChildren();
    get('start').disabled = true;
    get('intent').disabled = true;
    message('Gerätecode wird erstellt …');
    try {
      // A quickly reopened dialog must wait for an in-flight offer and its
      // cancellation, otherwise both create requests compete for this profile.
      await offerRequest?.catch(() => {});
      await closing;
      if (generation !== version || !dialog.open) return;
      const pending = request('', 'POST', {mode: get('intent').value}).then(async offer => {
        if (generation === version && dialog.open) return offer;
        await release(offer.id);
        return null;
      });
      offerRequest = pending;
      const offer = await pending;
      if (offerRequest === pending) offerRequest = null;
      if (!offer) return;
      if (generation !== version || !dialog.open) {
        closing = release(offer.id);
        return;
      }
      id = offer.id;
      get('own').value = offer.certificate;
      get('own-fingerprint').textContent = offer.fingerprint;
      form.hidden = false;
      get('offer').hidden = false;
      get('start').hidden = true;
      message('Der Gerätecode gilt vier Minuten.');
      timer = setTimeout(() => poll(id, version), 1000);
    } catch (error) {
      if (generation === version) message(error.message);
    } finally {
      if (generation === version) {
        get('start').disabled = false;
        get('intent').disabled = !!id;
        busy = false;
      }
    }
  });
  form.addEventListener('submit', async event => {
    event.preventDefault();
    if (busy || !id) return;
    const version = generation;
    const key = id;
    const mode = get('mode').value;
    busy = true;
    const submit = form.querySelector('button');
    submit.disabled = true;
    message('Direkte Verbindung wird vorbereitet …');
    try {
      const data = await request('/' + key + '/' + mode, 'POST', {
        host: get('host').value.trim(), port: mode === 'listen' ? 0 : Number(get('port').value),
        certificate: get('peer').value.trim(), fingerprint: get('fingerprint').value.trim(),
      });
      if (generation !== version) return;
      form.hidden = true;
      if (mode === 'listen') {
        get('address').textContent = `Am zweiten Gerät eingeben: IP-Adresse ${data.host}, Port ${data.port}.`;
        get('address').hidden = false;
      }
      message(mode === 'listen' ? 'Warte bis zu zwei Minuten auf das zweite Gerät …' : 'Verbindung wird geprüft …');
    } catch (error) {
      if (generation === version) message(error.message);
    } finally {
      if (generation === version) {
        busy = false;
        submit.disabled = false;
      }
    }
  });
}
