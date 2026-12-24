// Weitere Stimmen: Thorsten stays the default. Another voice is loaded
// on this device only after the person picks it (with progress, checked by its pinned
// SHA-256 on the server), can be heard first, and speaks from then on. English answers
// can have their own voice; each own personality can have one (Einstellungen → Modelle).
const API = '/api/myai/voice/';
const MB = new Intl.NumberFormat('de-DE', {maximumFractionDigits: 0});
export const CHANGED = 'myai:voice-choice-changed';

let state = null;
let recognition = null;
let loading = null;

export async function refreshRecognition(fetchImpl = (...args) => fetch(...args)) {
  try {
    const response = await fetchImpl(API + 'recognition', {cache: 'no-store'});
    if (!response.ok) return recognition;
    const data = await response.json();
    if (data && (data.mode === 'local' || data.mode === 'mistral')) recognition = data;
  } catch { /* stay on local recognition */ }
  return recognition;
}

export function recognitionMode() {
  return recognition?.mistral_available && recognition?.mode === 'mistral' ? 'mistral' : 'local';
}

export async function refreshVoices(fetchImpl = (...args) => fetch(...args)) {
  try {
    const response = await fetchImpl(API + 'voices', {cache: 'no-store'});
    if (!response.ok) return state;
    const data = await response.json();
    if (Array.isArray(data?.voices)) state = data;
  } catch { /* the voice keeps Thorsten */ }
  return state;
}

function loadedVoice(id) {
  return state?.voices?.find(item => item.id === id && item.installed) ? id : null;
}

// Which voice says a piece: English answers take the English voice, otherwise the
// personality's own voice or the chosen German one; a voice not loaded here is never sent.
export function voiceFor(language, personaId = '') {
  const choice = state?.choice;
  if (!choice) return 'thorsten';
  if (language === 'en' && loadedVoice(choice.en)) return choice.en;
  return loadedVoice(choice.personas?.[personaId]) || loadedVoice(choice.de) || 'thorsten';
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// Short enough for a phone: „Kerstin (weiblich) – laden“; the size shows on the load button.
export function label(voice) {
  const kind = voice.description.split(/[,(]/)[0].trim().toLowerCase();
  return `${voice.name} (${kind})${voice.installed || voice.builtin ? '' : ' – laden'}`;
}

async function playSample(id, status) {
  status.textContent = 'Probe wird vorbereitet …';
  try {
    const response = await fetch(API + 'voices/' + encodeURIComponent(id) + '/sample', {method: 'POST'});
    if (!response.ok) {
      const data = await response.json().catch(() => ({}));
      throw new Error(data.detail || 'Die Probe ging gerade nicht.');
    }
    const url = URL.createObjectURL(await response.blob());
    const audio = new Audio(url);
    audio.addEventListener('ended', () => URL.revokeObjectURL(url), {once: true});
    await audio.play();
    status.textContent = 'Probe läuft.';
  } catch (error) {
    status.textContent = error.message || 'Die Probe ging gerade nicht.';
  }
}

async function save(body) {
  const response = await fetch(API + 'choice', {method: 'PUT', headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(body)});
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.detail || 'Die Wahl konnte nicht gespeichert werden.');
  if (state) state.choice = data;
  window.dispatchEvent(new CustomEvent(CHANGED));
  return data;
}

// Load one voice and follow its progress; resolves true once it is loaded and checked.
async function load(id, show) {
  const start = await fetch(API + 'voices/' + encodeURIComponent(id) + '/download', {method: 'POST'});
  const first = await start.json().catch(() => ({}));
  if (!start.ok) throw new Error(first.detail || 'Die Stimme konnte nicht geladen werden.');
  if (Array.isArray(first?.voices)) state = first;
  for (;;) {
    const job = state.download || {};
    if (job.voice_id === id && job.state === 'downloading') {
      show(job);
      await new Promise(resolve => setTimeout(resolve, 400));
      await refreshVoices();
      continue;
    }
    if (state.voices?.some(item => item.id === id && item.installed)) return true;
    if (job.state === 'cancelled') return false;
    throw new Error(job.error || 'Die Stimme konnte nicht geladen werden.');
  }
}

// The „Erkennung“ and „Stimme“ parts of the voice settings next to the microphone.
export function mountVoiceChoice(panel) {
  const recognitionBox = element('fieldset', '', 'myai-voice-choice myai-voice-recognition');
  recognitionBox.id = 'myai-voice-recognition';
  recognitionBox.hidden = true;
  recognitionBox.append(element('legend', 'Erkennung'));
  const recognitionRow = element('div', '', 'myai-voice-choice-row');
  const recognitionLabel = element('label', 'Spracherkennung');
  const recognitionSelect = element('select');
  recognitionSelect.id = 'myai-voice-recognition-mode';
  recognitionLabel.htmlFor = recognitionSelect.id;
  for (const [value, text] of [['local', 'Auf diesem Gerät'], ['mistral', 'Über Mistral']]) {
    const option = document.createElement('option');
    option.value = value;
    option.textContent = text;
    recognitionSelect.append(option);
  }
  recognitionRow.append(recognitionLabel, recognitionSelect);
  const recognitionHint = element('p', 'Deine Aufnahme geht zur Erkennung an Mistral.', 'myai-voice-recognition-hint');
  recognitionHint.hidden = true;
  const recognitionDetails = element('details', '', 'myai-voice-recognition-details');
  recognitionDetails.hidden = true;
  recognitionDetails.append(
    element('summary', 'Details'),
    element('p', 'Kosten: etwa 0,0035–0,008 US-Dollar pro Minute (Voxtral 3.1, Vorabversion bei Mistral; Preise können sich ändern).'),
    element('p', 'Datenschutz: Laut Mistral liegen die Daten in der EU. Im Gratis-Modus darf Mistral Eingaben fürs Training nutzen; beim bezahlten Zugang kannst du dort unter „Privacy“ widersprechen.'),
    element('p', 'Ausfall: Ohne Netz oder bei Fehlern erkennt MyAI für diese Aufnahme lokal mit Whisper. Das eigene Wörterbuch gilt nur auf diesem Gerät.'),
  );
  const recognitionStatus = element('p', '', 'myai-voice-choice-status');
  recognitionStatus.setAttribute('role', 'status');
  recognitionBox.append(recognitionRow, recognitionHint, recognitionDetails, recognitionStatus);
  panel.append(recognitionBox);

  const box = element('fieldset', '', 'myai-voice-choice');
  box.id = 'myai-voice-choice';
  box.append(element('legend', 'Stimme'));
  const rows = {};
  for (const [language, text] of [['de', 'Stimme für deutsche Antworten'], ['en', 'Stimme für englische Antworten']]) {
    const row = element('div', '', 'myai-voice-choice-row');
    const caption = element('label', text);
    const select = element('select');
    select.id = language === 'de' ? 'myai-voice-choice-de' : 'myai-voice-choice-en';
    caption.htmlFor = select.id;
    const sample = element('button', 'Probe hören', 'myai-voice-sample');
    sample.type = 'button';
    // Review 3.12.: „… entfernen“ stands right at the voice it removes.
    const remove = element('button', '', 'myai-voice-remove');
    remove.type = 'button';
    const buttons = element('div', '', 'myai-voice-choice-buttons');
    buttons.append(sample, remove);
    row.append(caption, select, buttons);
    box.append(row);
    rows[language] = {select, sample, remove};
  }
  const action = element('div', '', 'myai-voice-choice-action');
  const loadButton = element('button', '', 'myai-voice-load');
  loadButton.type = 'button';
  const progress = element('progress');
  progress.max = 1; progress.value = 0; progress.hidden = true;
  const stopButton = element('button', 'Abbrechen', 'myai-voice-load-stop');
  stopButton.type = 'button'; stopButton.hidden = true;
  action.append(loadButton, progress, stopButton);
  const status = element('p', '', 'myai-voice-choice-status');
  status.setAttribute('role', 'status');
  box.append(action, status);
  panel.append(box);

  let wanted = null; // a picked voice that is not loaded yet: {language, id}

  function voice(id) { return state?.voices?.find(item => item.id === id); }

  function renderRecognition() {
    const available = Boolean(recognition?.mistral_available);
    recognitionBox.hidden = !available;
    if (!available) return;
    const active = recognition.mode === 'mistral';
    recognitionSelect.value = active ? 'mistral' : 'local';
    recognitionHint.hidden = !active;
    recognitionDetails.hidden = !active;
  }

  recognitionSelect.addEventListener('change', async () => {
    const next = recognitionSelect.value === 'mistral' ? 'mistral' : 'local';
    recognitionStatus.textContent = '';
    try {
      const response = await fetch(API + 'recognition', {
        method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({mode: next}),
      });
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.detail || 'Die Wahl konnte nicht gespeichert werden.');
      recognition = data;
      recognitionStatus.textContent = data.mode === 'mistral'
        ? 'Spracherkennung läuft ab jetzt über Mistral.'
        : 'Spracherkennung läuft ab jetzt auf diesem Gerät.';
    } catch (error) {
      recognitionStatus.textContent = error.message;
    }
    renderRecognition();
  });

  function render() {
    renderRecognition();
    if (!Array.isArray(state?.voices)) { box.hidden = true; return; }
    box.hidden = false;
    for (const [language, {select, sample}] of Object.entries(rows)) {
      const options = language === 'en' ? [new Option('Dieselbe Stimme', '')] : [];
      for (const item of state.voices.filter(row => row.language === language)) {
        const option = new Option(label(item), item.id);
        option.disabled = !item.installed && !state.available;
        options.push(option);
      }
      select.replaceChildren(...options);
      const stored = language === 'en' ? state.choice?.en || '' : state.choice?.de || 'thorsten';
      select.value = wanted?.language === language ? wanted.id : stored;
      sample.disabled = !select.value || !voice(select.value)?.installed;
      sample.hidden = language === 'en' && !select.value;
    }
    const pending = wanted && voice(wanted.id);
    const job = state.download || {};
    const running = job.state === 'downloading';
    loadButton.hidden = !pending || running || pending.installed;
    if (pending) loadButton.textContent = `${pending.name} laden (${MB.format(pending.bytes / 1e6)} MB)`;
    progress.hidden = stopButton.hidden = !running;
    for (const {select, remove} of Object.values(rows)) {
      const removable = voice(select.value);
      remove.hidden = running || !removable || removable.builtin || !removable.installed || !state.available;
      if (removable) remove.textContent = `${removable.name} entfernen`;
    }
    if (!state.available && !status.textContent) status.textContent = 'Auf dem Handy spricht vorerst Thorsten.';
  }

  function showProgress(job) {
    progress.hidden = stopButton.hidden = false;
    loadButton.hidden = true;
    const share = job.total_bytes ? job.received_bytes / job.total_bytes : 0;
    progress.value = share;
    status.textContent = `${voice(job.voice_id)?.name || 'Stimme'} wird geladen … ${Math.floor(share * 100)} %`;
  }

  async function choose(language, id) {
    wanted = null;
    try {
      await save({language, voice: id});
      const name = voice(id)?.name;
      status.textContent = language === 'en'
        ? (id ? `Englische Antworten spricht ab jetzt ${name}.` : 'Englische Antworten spricht dieselbe Stimme.')
        : `MyAI spricht ab jetzt mit ${name}.`;
    } catch (error) { status.textContent = error.message; }
    render();
  }

  for (const [language, {select, sample}] of Object.entries(rows)) {
    select.addEventListener('change', () => {
      const id = select.value;
      const item = voice(id);
      if (!id || item?.installed) { void choose(language, id); return; }
      wanted = {language, id};
      status.textContent = `${item.name} ist noch nicht auf diesem Gerät. Zum Anhören und Verwenden zuerst laden.`;
      render();
    });
    sample.addEventListener('click', () => void playSample(select.value, status));
  }
  loadButton.addEventListener('click', async () => {
    if (!wanted || loading) return;
    const {language, id} = wanted;
    loading = id;
    try {
      if (await load(id, job => { showProgress(job); })) {
        await choose(language, id);
        status.textContent = `${voice(id).name} ist geladen und geprüft. ` + status.textContent;
      } else {
        status.textContent = 'Laden abgebrochen. Es bleibt bei der bisherigen Stimme.';
        wanted = null;
      }
    } catch (error) {
      status.textContent = error.message + ' Es bleibt bei der bisherigen Stimme.';
      wanted = null;
    } finally {
      loading = null;
      await refreshVoices();
      render();
    }
  });
  stopButton.addEventListener('click', async () => {
    await fetch(API + 'voices/download', {method: 'DELETE'}).catch(() => null);
  });
  async function removeVoice(id) {
    const item = voice(id);
    if (!item || item.builtin) return;
    const response = await fetch(API + 'voices/' + encodeURIComponent(id), {method: 'DELETE'}).catch(() => null);
    const data = await response?.json().catch(() => ({}));
    if (!response?.ok) { status.textContent = data?.detail || 'Das ging nicht.'; return; }
    state = data;
    wanted = null;
    status.textContent = `${item.name} entfernt. Bis du eine andere Stimme wählst, spricht Thorsten.`;
    window.dispatchEvent(new CustomEvent(CHANGED));
    render();
  }
  for (const {select, remove} of Object.values(rows)) remove.addEventListener('click', () => void removeVoice(select.value));
  window.addEventListener(CHANGED, render);
  window.addEventListener('myai:model-configuration-changed', () => {
    void refreshRecognition().then(renderRecognition);
  });
  void Promise.all([refreshVoices(), refreshRecognition()]).then(render);
  // Opening the settings shows the current state (e.g. a voice loaded or a Mistral key added in another window).
  return {
    render,
    refresh: () => (loading ? refreshRecognition().then(renderRecognition)
      : Promise.all([refreshVoices(), refreshRecognition()]).then(render)),
  };
}

// Gehirn → Persönlichkeit: „@Anna spricht mit …“ for one personality.
export function personaVoiceSelect(templateId, name, status) {
  const caption = element('label', `@${name} spricht mit `);
  const select = element('select');
  select.className = 'myai-persona-voice';
  select.dataset.templateId = templateId;
  const fill = () => {
    const options = [new Option('der Stimme von MyAI', '')];
    for (const item of (state?.voices || []).filter(row => row.language === 'de')) options.push(new Option(label(item), item.id));
    select.replaceChildren(...options);
    select.value = state?.choice?.personas?.[templateId] || '';
  };
  select.addEventListener('change', async () => {
    try {
      await save({persona: templateId, voice: select.value});
      const item = state?.voices?.find(row => row.id === select.value);
      status.textContent = !item ? 'Gespeichert.' : item.installed ? `Gespeichert. @${name} spricht mit ${item.name}.`
        : `Gespeichert. ${item.name} ist noch nicht geladen: am Mikrofon-Pfeil unter „Stimme“ laden. Bis dahin spricht die Stimme von MyAI.`;
    } catch (error) { status.textContent = error.message; }
  });
  void (state ? Promise.resolve() : refreshVoices()).then(fill);
  window.addEventListener(CHANGED, fill);
  caption.append(select);
  return caption;
}
