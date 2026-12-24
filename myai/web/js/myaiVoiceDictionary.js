// Eigenes Wörterbuch: Namen und Fachwörter für die lokale Spracherkennung (höchstens 100).
// Die Liste gehört der angemeldeten Person und wird auf dem Gerät gespeichert, auf dem MyAI läuft.
// Sie geht nur als Hinweis an die lokale Spracherkennung, nie in einen Chat.
const API = '/api/myai/voice/dictionary';
export const MAX_TERMS = 100;
export const MAX_TERM_CHARS = 40;

// „Müller GmbH, Kubernetes“ or one word per line → single clean entries (pasting a list works too).
export function splitTerms(text) {
  return String(text ?? '').split(/[\n\r,;]+/).map(part => part.normalize('NFC').replace(/\s+/g, ' ').trim()).filter(Boolean);
}

export function countText(count, max = MAX_TERMS) { return `${count} von ${max}`; }

// What the editor says about a stored list.
export class Dictionary {
  constructor({fetchImpl = (...args) => fetch(...args), onChange = () => {}} = {}) {
    this.fetch = fetchImpl;
    this.onChange = onChange;
    this.terms = [];
    this.max = MAX_TERMS;
    this.used = 0;
    this.loaded = false;
  }

  async load() {
    const response = await this.fetch(API, {cache: 'no-store'});
    if (!response.ok) throw new Error('Das Wörterbuch ließ sich nicht laden.');
    this._take(await response.json());
    return this;
  }

  _take(data) {
    if (!Array.isArray(data?.terms)) throw new Error('Das Wörterbuch ließ sich nicht laden.');
    this.terms = data.terms.map(String);
    this.max = Number(data.max_terms) || MAX_TERMS;
    this.used = Number(data.used) || 0;
    this.loaded = true;
    this.onChange(this);
  }

  async _save(next) {
    let response;
    try {
      response = await this.fetch(API, {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({terms: next})});
    } catch (_) { throw new Error('Das Wörterbuch konnte nicht gespeichert werden.'); }
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das Wörterbuch konnte nicht gespeichert werden.');
    this._take(data);
  }

  get full() { return this.terms.length >= this.max; }

  // Several entries at once. Doubles and too-long entries are skipped and named; the rest is saved.
  async add(text) {
    const next = [...this.terms], seen = new Set(next.map(term => term.toLocaleLowerCase('de')));
    const outcome = {added: [], doubles: [], tooLong: [], noRoom: []};
    for (const term of splitTerms(text)) {
      const key = term.toLocaleLowerCase('de');
      if (seen.has(key)) outcome.doubles.push(term);
      else if (term.length > MAX_TERM_CHARS) outcome.tooLong.push(term);
      else if (next.length >= this.max) outcome.noRoom.push(term);
      else { seen.add(key); next.push(term); outcome.added.push(term); }
    }
    if (outcome.added.length) await this._save(next);
    return outcome;
  }

  async remove(index) {
    if (!(index >= 0 && index < this.terms.length)) return;
    await this._save(this.terms.filter((_, at) => at !== index));
  }

  // One entry changed in place. Empty removes it; a double or a too-long text is refused.
  async edit(index, text) {
    const [term, ...more] = splitTerms(text);
    if (!(index >= 0 && index < this.terms.length) || more.length) throw new Error('Bitte nur ein Wort oder einen Namen eintragen.');
    if (term === this.terms[index]) return;
    if (!term) return this.remove(index);
    if (term.length > MAX_TERM_CHARS) throw new Error(`„${term.slice(0, 12)}…“ ist zu lang (höchstens ${MAX_TERM_CHARS} Zeichen).`);
    const key = term.toLocaleLowerCase('de');
    if (this.terms.some((other, at) => at !== index && other.toLocaleLowerCase('de') === key)) throw new Error(`„${term}“ steht schon im Wörterbuch.`);
    await this._save(this.terms.map((other, at) => at === index ? term : other));
  }
}

// The sentence under the add field after an add: what happened and what was left out.
export function addMessage(outcome) {
  const parts = [];
  if (outcome.added.length) parts.push(outcome.added.length === 1 ? `„${outcome.added[0]}“ hinzugefügt.` : `${outcome.added.length} Wörter hinzugefügt.`);
  if (outcome.doubles.length) parts.push(outcome.doubles.length === 1 ? `„${outcome.doubles[0]}“ steht schon drin.` : `${outcome.doubles.length} standen schon drin.`);
  if (outcome.tooLong.length) parts.push(`${outcome.tooLong.length === 1 ? 'Ein Eintrag ist' : outcome.tooLong.length + ' Einträge sind'} zu lang (höchstens ${MAX_TERM_CHARS} Zeichen).`);
  if (outcome.noRoom.length) parts.push(`Das Wörterbuch ist voll (höchstens ${MAX_TERMS} Wörter).`);
  return parts.join(' ');
}

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

// „Eigenes Wörterbuch“ in the voice settings. Closed it costs one line with the count.
export function mountVoiceDictionary(panel, {fetchImpl} = {}) {
  const box = element('details', '', 'myai-voice-section myai-voice-dictionary');
  box.id = 'myai-voice-dictionary';
  const summary = element('summary', 'Eigenes Wörterbuch');
  const count = element('span', '', 'myai-voice-section-count');
  summary.append(count);
  const body = element('div', '', 'myai-voice-section-body');
  const empty = element('p', 'Noch keine Wörter. Trag Namen oder Fachwörter ein, die oft falsch erkannt werden.', 'myai-voice-dictionary-empty');
  const add = element('div', '', 'myai-voice-dictionary-add');
  const input = element('input', '', 'myai-voice-dictionary-input');
  input.type = 'text'; input.id = 'myai-voice-dictionary-input'; input.autocomplete = 'off';
  input.placeholder = 'Wort oder Name'; input.setAttribute('aria-label', 'Neues Wort oder Name');
  const addButton = element('button', 'Hinzufügen', 'myai-voice-dictionary-add-button');
  addButton.type = 'button';
  add.append(input, addButton);
  const list = element('ul', '', 'myai-voice-dictionary-list');
  const status = element('p', '', 'myai-voice-dictionary-status');
  status.setAttribute('role', 'status');
  body.append(empty, add, list, status);
  box.append(summary, body);
  panel.append(box);
  box.addEventListener('toggle', () => { if (box.open) box.scrollIntoView?.({block: 'nearest'}); });

  let timer = null;
  const say = text => {
    status.textContent = text;
    clearTimeout(timer);
    if (text) timer = setTimeout(() => { status.textContent = ''; }, 6000);
  };
  const dictionary = new Dictionary({fetchImpl, onChange: render});

  function render() {
    count.textContent = countText(dictionary.terms.length, dictionary.max);
    empty.hidden = dictionary.terms.length > 0;
    list.hidden = !dictionary.terms.length;
    input.disabled = addButton.disabled = dictionary.full;
    const rows = dictionary.terms.map((term, index) => {
      const row = element('li', '', 'myai-voice-dictionary-row');
      const field = element('input');
      field.type = 'text'; field.value = term; field.autocomplete = 'off'; field.setAttribute('aria-label', `„${term}“ bearbeiten`);
      field.addEventListener('change', () => {
        dictionary.edit(index, field.value).then(() => say('Gespeichert.'), error => { field.value = term; say(error.message); });
      });
      field.addEventListener('keydown', event => { if (event.key === 'Enter') field.blur(); });
      const remove = element('button', '×', 'myai-voice-dictionary-remove');
      remove.type = 'button'; remove.setAttribute('aria-label', `„${term}“ entfernen`); remove.title = 'Entfernen';
      remove.addEventListener('click', () => {
        dictionary.remove(index).then(() => say(`„${term}“ entfernt.`), error => say(error.message));
      });
      row.append(field, remove);
      return row;
    });
    list.replaceChildren(...rows);
    // Whisper reads only so many words as a hint; when fewer than all fit, the top of the list counts.
    const note = dictionary.used < dictionary.terms.length
      ? `Beim Erkennen helfen die ersten ${dictionary.used} Wörter der Liste.` : '';
    if (note) say(note);
  }

  async function submit() {
    const text = input.value;
    if (!text.trim()) { say(''); return; }
    try {
      const outcome = await dictionary.add(text);
      input.value = outcome.added.length ? '' : text;
      say(addMessage(outcome));
    } catch (error) { say(error.message); }
    input.focus();
  }
  addButton.addEventListener('click', () => { void submit(); });
  input.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); void submit(); }
  });

  async function refresh() {
    try { await dictionary.load(); }
    catch (error) { count.textContent = ''; empty.hidden = true; say(error.message); }
  }
  render();
  return {dictionary, refresh};
}
