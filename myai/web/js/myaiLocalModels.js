// L1: local models like in Odysseus, kept lean: a checked list, whether each
// model fits this device, and load / use / remove. Phone: MyAI's built-in
// engine. PC: Ollama downloads and runs the models.
// L1b: „Verwenden“ makes a loaded model selectable in the chat (phone: „Auf
// diesem Handy“, PC: „Lokales Modell“); without another working model it
// becomes the chat model at once. Every step says what comes next.
const LIST = '/api/myai/assistant/local-models';
const PHONE = '/api/myai/assistant/local-model';
const FIT = {good: 'Passt gut', slow: 'Langsam', later: 'Später', too_big: 'Zu groß'};

async function request(url, options) {
  const response = await fetch(url, options);
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    const detail = result.detail;
    const error = new Error(typeof detail === 'string' ? detail : detail?.message || 'Lokale Modelle konnten nicht geladen werden.');
    error.code = detail?.code;
    throw error;
  }
  return result;
}

const json = (method, body) => ({method, headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
const gigabytes = value => `${(value / 1000 ** 3).toLocaleString('de-DE', {maximumFractionDigits: 1})} GB`;

function element(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

export function mountLocalModels(container) {
  const section = element('section', 'myai-local-models');
  section.hidden = true;
  const heading = element('strong', '', 'Lokale Modelle');
  const hint = element('p', 'myai-local-hint');
  const device = element('p', 'myai-local-device');
  const runtime = element('div', 'myai-local-runtime');
  const status = element('p', 'myai-local-status');
  status.setAttribute('role', 'status');
  const list = element('ul', 'myai-local-list');
  section.append(heading, hint, device, runtime, status, list);
  container.append(section);

  let state;
  let busy = false;
  let timer;
  const visible = () => section.isConnected && !section.closest('.modal.hidden');
  const phone = () => state?.device.platform === 'android';

  let next = '';  // the sentence after a finished step; stays until the next action
  async function act(url, options, done, retry) {
    if (busy) return;
    busy = true;
    status.textContent = next = '';
    const finish = result => {
      if (done) status.textContent = next = typeof done === 'function' ? done(result) : done;
      // The chat's model picker shows the change at once.
      window.dispatchEvent(new CustomEvent('myai:model-roles-changed'));
    };
    try {
      finish(await request(url, options));
    } catch (error) {
      // Replacing another local server needs the person's yes.
      if (error.code === 'replace_local_server' && retry && await window.styledConfirm(error.message, {confirmText: 'Ersetzen'})) {
        try {
          finish(await request(url, retry));
        } catch (second) { status.textContent = second.message; }
      } else status.textContent = error.message;
    }
    busy = false;
    await refresh();
  }
  const inUse = item => item.installed && item.selected && (!phone() || state.runtime.enabled);
  const useDone = item => result => result?.main
    ? `${item.name} ist jetzt dein Chatmodell. Schreib im Chat einfach los.`
    : `${item.name} ist jetzt im Chat wählbar: Tippe im Chat oben auf den Modellnamen und wähle es aus.`;

  function deviceLine(info) {
    const parts = [];
    if (info.memory_bytes) parts.push(`${gigabytes(info.memory_bytes)} Arbeitsspeicher`);
    if (info.gpu_name) parts.push(`Grafikkarte ${info.gpu_name} (${gigabytes(info.gpu_bytes)})`);
    return parts.length ? `Dieses Gerät: ${parts.join(', ')}.` : '';
  }

  // One plain sentence: what is in use, or the next step.
  function stepLine(value) {
    const used = value.models.find(inUse);
    if (used) return phone() ? `${used.name} läuft auf diesem Handy und ist im Chat wählbar („${used.name} · Auf diesem Handy“).`
      : `${used.name} ist im Chat wählbar („Lokales Modell“).`;
    const download = value.runtime.download;
    const loaded = value.models.find(item => item.installed && item.id === download?.model_id) || value.models.find(item => item.installed);
    if (loaded) return `${loaded.name} ist geladen. Tippe auf „Verwenden“, dann kannst du im Chat damit schreiben.`;
    return 'Lade ein Modell mit „Passt gut“. Danach tippst du auf „Verwenden“ und kannst im Chat damit schreiben.';
  }

  function renderRuntime(value) {
    runtime.replaceChildren();
    if (phone()) {
      runtime.append(element('span', '', stepLine(value)));
      return;
    }
    if (!value.runtime.ollama) {
      const link = element('a', '', 'Ollama herunterladen');
      link.href = 'https://ollama.com/download';
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      runtime.append(element('span', '', 'Am PC lädt und startet Ollama die Modelle. Ollama läuft hier noch nicht: '), link,
        element('span', '', ' – danach diese Seite neu öffnen.'));
      return;
    }
    runtime.append(element('span', '', `Ollama ${value.runtime.version || ''} läuft. ${stepLine(value)}`));
  }

  function row(item, download) {
    const entry = element('li', `myai-local-model fit-${item.fit}`);
    const copy = element('div', 'myai-local-copy');
    const title = element('strong', '', item.name);
    const badge = element('span', `myai-local-badge fit-${item.fit}`, inUse(item) ? 'In Verwendung' : FIT[item.fit]);
    title.append(' ', badge);
    copy.append(title, element('span', '', `${gigabytes(item.size_bytes)} · ${item.good_for}`),
      element('small', '', [item.reason, item.note].filter(Boolean).join(' ')));
    const actions = element('div', 'myai-local-actions');
    const loading = download?.model_id === item.id && download.state === 'downloading';
    if (loading) {
      const bar = element('progress');
      bar.max = phone() ? item.size_bytes : (download.total_bytes || item.size_bytes);
      bar.value = phone() ? download.received_bytes : download.completed_bytes;
      bar.setAttribute('aria-label', `${item.name} wird geladen`);
      const cancel = element('button', '', 'Abbrechen');
      cancel.type = 'button';
      cancel.addEventListener('click', () => act(phone() ? `${PHONE}/download` : `${LIST}/ollama/pull`, {method: 'DELETE'}));
      actions.append(bar, cancel);
    } else if (!item.installed && ['good', 'slow'].includes(item.fit)) {
      const load = element('button', '', 'Laden');
      load.type = 'button';
      load.disabled = download?.state === 'downloading' || download?.state === 'busy' || (!phone() && !state.runtime.ollama);
      load.addEventListener('click', () => act(phone() ? `${PHONE}/download` : `${LIST}/ollama/pull`, json('POST', {model: item.id})));
      actions.append(load);
    } else if (inUse(item) && phone()) {
      const stop = element('button', 'myai-local-remove', 'Nicht mehr verwenden');
      stop.type = 'button';
      stop.addEventListener('click', () => act(`${PHONE}/preference`, json('PUT', {enabled: false}),
        `${item.name} ist nicht mehr im Chat wählbar. Die Datei bleibt geladen.`));
      actions.append(stop);
    } else if (item.installed && !inUse(item)) {
      const use = element('button', 'myai-local-use', 'Verwenden');
      use.type = 'button';
      use.addEventListener('click', () => act(phone() ? `${PHONE}/preference` : `${LIST}/ollama/use`,
        phone() ? json('PUT', {enabled: true, model: item.id}) : json('POST', {model: item.id}),
        useDone(item), phone() ? null : json('POST', {model: item.id, replace: true})));
      const remove = element('button', 'myai-local-remove', 'Entfernen');
      remove.type = 'button';
      remove.addEventListener('click', () => act(phone() ? `${PHONE}/files/${item.id}` : `${LIST}/ollama/models/${item.id}`,
        {method: 'DELETE'}, `${item.name} entfernt.`));
      actions.append(use, remove);
    }
    entry.append(copy, actions);
    return entry;
  }

  function render(value) {
    state = value;
    section.hidden = false;
    hint.textContent = value.hint;
    device.textContent = deviceLine(value.device);
    renderRuntime(value);
    const download = value.runtime.download;
    if (download?.state === 'failed' && download.error) status.textContent = download.error;
    else if (next) status.textContent = next;
    list.replaceChildren(...value.models.map(item => row(item, download)));
    clearTimeout(timer);
    if (['downloading', 'busy'].includes(download?.state)) timer = setTimeout(() => { if (visible()) void refresh(); }, 1500);
  }

  async function refresh() {
    if (busy) return;
    try { render(await request(LIST)); }
    catch (error) {
      section.hidden = false;
      status.textContent = error.message;
    }
  }
  // Auch wenn das Fenster erst gleich aufgeht: Die Liste wird immer einmal geholt.
  void refresh();
}
