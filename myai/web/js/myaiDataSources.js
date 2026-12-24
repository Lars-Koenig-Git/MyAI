// Der Katalog „Datenquellen“ einer Erweiterung: woher Daten kommen und wie man sie bekommt. Die Einträge nennt das Paket
// (``sources`` im Vertrag, reine Daten, vom Kern streng geprüft); diese Seite zeichnet sie und hält den Zugang:
//   Datei        2–3 Schritte und ein Link zur offiziellen Seite; die Datei wird in ein Vorhaben hochgeladen.
//   Ohne Anmeldung  (art offen) 2–3 Schritte und der Link zur Quelle; das Werkzeug holt die Zahlen mit einem Klick.
//   Schlüssel    das Feld für den Zugang, „Speichern und prüfen“, „Prüfen“, „Entfernen“. Der Schlüssel geht nur an den Kern
//                (POST …/data-services/<Dienst>), kommt nie zurück und geht nie an das Paket oder an den Chat. Ein Dienst, der
//                Geld kostet (``month`` im Stand), fragt mit dem Zugang nach dem Höchstbetrag im Monat und zeigt, wie viel
//                davon ausgegeben ist; „Grenze ändern“ ändert nur ihn (PUT …/<Dienst>/limit).
//   Einstellung  Websuche und Fachliteratur stehen schon in den Einstellungen: hier nur der Stand und ein Knopf dorthin.
// Alles Gezeigte kommt als Text auf die Seite (``textContent``); ein Link wird nur zu einem Link, wenn er mit https: beginnt.
import { READERS, readSource } from './myaiConnections.js?v=20261223v52';
import { secretField } from './myaiSecretField.js?v=20261223v52';

const API = '/api/myai/assistant/data-services';
const FILTERS = [
  ['Alle', () => true],
  ['Verbunden', (entry, state) => state.kind === 'ok'],
  ['Kostenlos', entry => entry.kosten === 'Kostenlos'],
];
// Name im Paket → Leser in myaiConnections.js und Sprung in die Einstellungen (window.__myaiStepSettings, wie bei einem Schritt, der scheitert)
const READER = {suche: 'search', literatur: 'literature'};

function el(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

function ensureStyles() {
  if (document.getElementById('myai-datasources-styles')) return;
  const link = document.createElement('link');
  link.id = 'myai-datasources-styles';
  link.rel = 'stylesheet';
  link.href = '/static/css/datasources.css?v=20261224v56';
  document.head.append(link);
}

function safeLink(link, className = 'myai-ds-link') {
  const anchor = el('a', className, link.text);
  let url;
  try { url = new URL(link.url); } catch { return null; }
  if (url.protocol !== 'https:') return null;
  anchor.href = url.href;
  anchor.target = '_blank';
  anchor.rel = 'noopener noreferrer';
  return anchor;
}

const day = value => {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('de-DE', {day: 'numeric', month: 'long', year: 'numeric'});
};

/** Wie ein Eintrag dasteht: ``{label, kind, text}`` (kind: ok, need, file, off, error, unknown). */
export function stateOf(entry, services, readers) {
  if (entry.art === 'datei') return {label: 'Als Datei', kind: 'file', text: ''};
  if (entry.art === 'offen') return {label: 'Ohne Anmeldung', kind: 'open', text: ''};
  if (entry.art === 'schluessel') {
    const status = services?.[entry.dienst];
    if (!status) return {label: 'Gerade nicht abrufbar', kind: 'unknown', text: ''};
    if (!status.configured) return {label: 'Zugang nötig', kind: 'need', text: ''};
    const check = status.verification;
    if (check?.ok === false) return {label: 'Zugang prüfen', kind: 'error', text: String(check.message || 'Die Verbindung ist nicht bestätigt.')};
    if (check?.ok === true) return {label: 'Verbunden', kind: 'ok', text: day(check.checked_at) ? `Geprüft am ${day(check.checked_at)}` : 'Geprüft'};
    return {label: 'Verbunden', kind: 'ok', text: 'Gespeichert, noch nicht geprüft'};
  }
  const read = readers?.[entry.dienst];
  if (!read || read.state === 'unknown') return {label: 'Gerade nicht abrufbar', kind: 'unknown', text: ''};
  if (read.state === 'none') return {label: 'Zugang nötig', kind: 'need', text: ''};
  if (read.state === 'ok') return {label: 'Verbunden', kind: 'ok', text: ''};
  if (read.state === 'off') return {label: 'Webzugriff aus', kind: 'off', text: read.text};
  return {label: 'Zugang prüfen', kind: 'error', text: read.text};
}

async function loadServices() {
  try {
    const response = await fetch(API, {cache: 'no-store', credentials: 'same-origin'});
    return response.ok ? (await response.json()).services : null;
  } catch {
    return null;
  }
}

async function loadReaders(entries) {
  const out = {};
  await Promise.all([...new Set(entries.filter(entry => entry.art === 'einstellung').map(entry => entry.dienst))].map(async dienst => {
    if (READER[dienst] && READERS[READER[dienst]]) out[dienst] = await readSource(READER[dienst]);
  }));
  return out;
}

async function send(path, method, body) {
  const response = await fetch(API + path, {method, credentials: 'same-origin', cache: 'no-store',
    ...(body ? {headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)} : {})});
  const answer = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof answer.detail === 'string' ? answer.detail : 'Das hat gerade nicht geklappt.');
  return answer;
}

const row = (term, text) => {
  const box = document.createDocumentFragment();
  box.append(el('dt', '', term), el('dd', '', text));
  return box;
};

/** Zeichnet den Katalog in ``element``. ``entries``: die Einträge des Pakets; ``focus``: ein Eintrag, der aufgeklappt ist;
 * ``reason``: warum der Katalog von selbst aufging (``{entry, text, renew}``), steht beim Eintrag, bis der Zugang wieder geht (dann
 * ``onSolved``); ``onBack``: der Weg zurück; ``notify``: die kurze Meldung. */
export async function dataSources(element, {entries = [], focus = '', reason = null, onSolved = () => {}, onBack, notify = () => {}} = {}) {
  ensureStyles();
  const box = el('section', 'myai-ds');
  box.dataset.dataSources = '';
  element.replaceChildren(box);
  let services = null;
  let readers = {};
  let filter = 'Alle';
  let query = '';
  let open = focus || reason?.entry || '';
  let why = reason;
  const solved = () => { why = null; onSolved(); };

  const head = el('div', 'myai-ds-head');
  if (onBack) {
    const back = el('button', 'myai-ds-back', 'Zurück');
    back.type = 'button';
    back.dataset.dataSourcesBack = '';
    back.addEventListener('click', onBack);
    head.append(back);
  }
  if (onBack) head.append(el('h2', 'myai-ds-title', 'Datenquellen'));  // as a page of its own the page already has the name
  const search = el('input', 'myai-ds-input');
  search.type = 'search';
  search.placeholder = 'Suchen, zum Beispiel: Ladezeit';
  search.setAttribute('aria-label', 'Datenquelle suchen');
  search.autocomplete = 'off';
  search.dataset.dataSourcesSearch = '';
  const chips = el('div', 'myai-ds-chips');
  chips.setAttribute('role', 'group');
  chips.setAttribute('aria-label', 'Filter');
  for (const [name] of FILTERS) {
    const chip = el('button', 'myai-ds-chip', name);
    chip.type = 'button';
    chip.addEventListener('click', () => { filter = name; draw(); });
    chips.append(chip);
  }
  const list = el('div', 'myai-ds-list');
  list.setAttribute('aria-live', 'polite');
  box.append(head, search, chips, list);

  const reload = async () => {
    [services, readers] = await Promise.all([loadServices(), loadReaders(entries)]);
    draw();
  };

  const status = (node, text, bad = false) => {
    node.textContent = text;
    node.dataset.state = bad ? 'error' : 'idle';
    node.setAttribute('role', bad ? 'alert' : 'status');
  };

  // Der Höchstbetrag im Monat eines Dienstes, der Geld kostet: wie viel schon ausgegeben ist, und „Grenze ändern“.
  function limitPart(entry, month, act, note) {
    const box = el('div', 'myai-ds-limit');
    const text = el('p', 'myai-ds-note', `Diesen Monat ${month.spent} von ${month.limit} ausgegeben.`);
    text.dataset.dataSourcesSpent = '';
    const lokal = el('p', 'myai-ds-note', 'Die Grenze gilt nur auf diesem Gerät. Sie wird nicht auf andere Geräte übertragen.');
    lokal.dataset.dataSourcesLocal = '';
    box.append(text, lokal);
    if (month.without_answer > 0) {
      const [abruf, kosten, zaehlt] = month.without_answer === 1
        ? ['Bei einem Abruf', 'was er gekostet hat', 'ihn']
        : [`Bei ${month.without_answer} Abrufen`, 'was sie gekostet haben', 'sie'];
      const sage = el('p', 'myai-ds-note', `${abruf} ist nicht sicher, ${kosten} (keine Antwort, noch offen oder nicht verbucht). `
        + `MyAI zählt ${zaehlt} vorsorglich mit dem Höchstpreis zur Monatsgrenze; bezahlt ist vielleicht weniger.`);
      sage.dataset.dataSourcesPending = '';
      box.append(sage);
    }
    const label = el('label', 'myai-ds-field', 'Höchstens im Monat ausgeben ($)');
    const field = el('input', 'myai-ds-input');
    field.type = 'text';
    field.inputMode = 'decimal';
    field.autocomplete = 'off';
    field.maxLength = 12;
    field.value = month.limit_value;
    field.dataset.dataSourcesLimit = entry.dienst;
    label.append(field);
    const change = act('Grenze ändern', 'myai-ds-btn', async () => {
      const value = field.value.trim();
      if (!value) throw new Error('Sag, wie viel MyAI im Monat höchstens ausgeben darf.');
      status(note, '');
      await send(`/${encodeURIComponent(entry.dienst)}/limit`, 'PUT', {grenze: value});
      open = entry.id;
      await reload();
      notify(`Die Grenze für ${entry.name} ist geändert.`);
    });
    box.append(label, change);
    return box;
  }

  function keyPart(entry, state, into) {
    const note = el('p', 'myai-ds-status');
    note.dataset.dataSourcesStatus = '';
    const acts = el('div', 'myai-ds-acts');
    const act = (label, className, run) => {
      const knopf = el('button', className, label);
      knopf.type = 'button';
      knopf.addEventListener('click', async () => {
        knopf.disabled = true;
        try { await run(); } catch (error) { status(note, error.message, true); }
        knopf.disabled = false;
      });
      return knopf;
    };
    // Das Formular für den Zugang; bei einem, der schon eingetragen ist, ersetzt er ihn.
    const accessForm = month => {
      const status_ = services?.[entry.dienst];
      const fields = status_?.fields?.length ? status_.fields : [{name: 'api_key', label: 'Schlüssel', secret: true}];
      const costs = Boolean(status_?.month);
      const form = el('form', 'myai-ds-form');
      const inputs = new Map();
      for (const spec of fields) {
        const label = el('label', 'myai-ds-field', spec.label);
        const field = el('input', 'myai-ds-input');
        if (spec.secret) secretField(field);
        else { field.type = 'text'; field.autocomplete = 'off'; field.spellcheck = false; }
        field.maxLength = 4096;
        field.dataset.dataSourcesKey = fields.length === 1 ? entry.dienst : `${entry.dienst}-${spec.name}`;
        label.append(field);
        inputs.set(spec.name, field);
        form.append(label);
      }
      let limitField = null;
      if (costs) {
        const label = el('label', 'myai-ds-field', 'Höchstens im Monat ausgeben ($)');
        limitField = el('input', 'myai-ds-input');
        limitField.type = 'text';
        limitField.inputMode = 'decimal';
        limitField.autocomplete = 'off';
        limitField.maxLength = 12;
        limitField.dataset.dataSourcesLimit = entry.dienst;
        label.append(limitField);
        form.append(label, el('p', 'myai-ds-note', 'Die Grenze gilt nur auf diesem Gerät.'));
      }
      if (limitField && month) limitField.value = month.limit_value ?? '';
      const save = el('button', 'myai-ds-btn is-primary', 'Speichern und prüfen');
      save.type = 'submit';
      const help = entry.hilfe ? safeLink(entry.hilfe, 'myai-ds-link') : null;
      const send_ = el('div', 'myai-ds-acts');
      send_.append(save, ...(help ? [help] : []));
      form.append(send_);
      form.addEventListener('submit', async event => {
        event.preventDefault();
        const body = {};
        for (const [name, field] of inputs) {
          body[name] = field.value.trim();
          if (!body[name]) { status(note, `Trag bei „${fields.find(spec => spec.name === name).label}“ etwas ein.`, true); field.focus(); return; }
        }
        if (limitField) {
          body.grenze = limitField.value.trim();
          if (!body.grenze) { status(note, 'Sag, wie viel MyAI im Monat höchstens ausgeben darf.', true); limitField.focus(); return; }
        }
        save.disabled = true;
        status(note, 'MyAI prüft den Zugang …');
        try {
          const result = await send(`/${encodeURIComponent(entry.dienst)}`, 'POST', fields.length === 1 && !limitField ? {api_key: body.api_key} : body);
          for (const field of inputs.values()) field.value = '';
          open = entry.id;
          if (why?.entry === entry.id && result.verification?.ok !== false) solved();
          await reload();
          notify(result.verification?.ok === false ? `${entry.name}: ${result.verification.message}` : `${entry.name} ist verbunden.`);
        } catch (error) {
          status(note, error.message, true);
          save.disabled = false;
          inputs.values().next().value.focus();
        }
      });
      return form;
    };
    const steps = () => {
      if (!entry.schritte) return [];
      const list_ = el('ol', 'myai-ds-steps');
      list_.append(...entry.schritte.map(step => el('li', '', step)));
      return [list_];
    };
    if (state.kind === 'need' || state.kind === 'unknown') {
      into.append(...steps(), accessForm(null), note);
      return;
    }
    acts.append(
      act('Prüfen', 'myai-ds-btn is-primary', async () => {
        status(note, 'MyAI prüft den Zugang …');
        const result = await send(`/${encodeURIComponent(entry.dienst)}/test`, 'POST');
        open = entry.id;
        if (why?.entry === entry.id && result.verification?.ok === true) solved();
        await reload();
        notify(result.verification?.ok === false ? `${entry.name}: ${result.verification.message}` : `${entry.name} ist verbunden.`);
      }),
      act('Entfernen', 'myai-ds-btn is-quiet', async () => {
        await send(`/${encodeURIComponent(entry.dienst)}`, 'DELETE');
        open = entry.id;
        await reload();
        notify(`Der Zugang zu ${entry.name} ist entfernt. Du kannst ihn jederzeit neu eintragen.`);
      }),
    );
    const month = services?.[entry.dienst]?.month;
    // Der Dienst kennt den Zugang nicht mehr: gleich neu eintragen, der Rest steht darunter.
    if (state.kind === 'error') {
      acts.firstChild.classList.remove('is-primary');  // die Hauptaktion ist hier „Speichern und prüfen“
      into.append(...steps(), accessForm(month), note, acts);
      return;
    }
    if (month) into.append(limitPart(entry, month, act, note));
    into.append(acts, note);
  }

  function details(entry, state) {
    const body = el('div', 'myai-ds-body');
    if (why?.entry === entry.id) {
      const box = el('p', 'myai-ds-reason', why.text);
      box.dataset.dataSourcesReason = '';
      box.setAttribute('role', 'alert');
      body.append(box);
    }
    const facts = el('dl', 'myai-ds-facts');
    facts.append(row('Kosten', entry.preis || entry.kosten));
    if (entry.art === 'datei' || entry.art === 'offen') facts.append(row('Braucht', entry.braucht));
    else facts.append(row('Erfährt', entry.erfaehrt));
    if (entry.art === 'schluessel' && state.text) facts.append(row('Zugang', state.text));
    body.append(facts);
    const preisHilfe = entry.preis_hilfe ? safeLink(entry.preis_hilfe) : null;
    if (preisHilfe) body.append(preisHilfe);
    if (entry.art === 'einstellung') {
      body.append(el('p', 'myai-ds-note', entry.text));
      if (state.text) body.append(el('p', 'myai-ds-note', state.text));
      const go = el('button', 'myai-ds-btn is-primary', state.kind === 'need' ? 'Dort einrichten' : 'Dort ändern');
      go.type = 'button';
      go.dataset.dataSourcesGo = entry.dienst;
      go.addEventListener('click', () => window.__myaiStepSettings?.[READER[entry.dienst]]?.());
      body.append(go);
    } else if (entry.art === 'datei' || entry.art === 'offen') {
      const steps = el('ol', 'myai-ds-steps');
      for (const step of entry.schritte) steps.append(el('li', '', step));
      body.append(steps);
      const link = entry.link ? safeLink(entry.link) : null;
      if (link) body.append(link);
    } else {
      keyPart(entry, state, body);
    }
    return body;
  }

  function draw() {
    for (const chip of chips.children) {
      chip.classList.toggle('is-on', chip.textContent === filter);
      chip.setAttribute('aria-pressed', String(chip.textContent === filter));
    }
    const words = query.toLowerCase().trim().split(/\s+/u).filter(Boolean);
    const shown = entries.map(entry => ({entry, state: why?.renew && why.entry === entry.id ? {label: 'Zugang prüfen', kind: 'error', text: ''} : stateOf(entry, services, readers)}))
      .filter(({entry, state}) => FILTERS.find(([name]) => name === filter)[1](entry, state)
        && words.every(word => [entry.thema, entry.name, entry.liefert, entry.woerter].join(' ').toLowerCase().includes(word)));
    if (!shown.length) {
      list.replaceChildren(el('p', 'myai-ds-empty', 'Dazu gibt es noch keine Datenquelle. Such nach einem anderen Wort oder wähle „Alle“.'));
      return;
    }
    const themes = [...new Set(shown.map(({entry}) => entry.thema))];
    const only = words.length > 0 && shown.length === 1;
    const out = [];
    for (const theme of themes) {
      const group = el('div', 'myai-ds-group');
      group.append(el('h3', 'myai-ds-theme', theme));
      const inTheme = shown.filter(({entry}) => entry.thema === theme);
      for (const {entry, state} of inTheme) {
        const item = el('details', 'myai-ds-entry');
        item.dataset.dataSource = entry.id;
        item.dataset.state = state.kind;
        item.open = open === entry.id || only;
        const summary = el('summary', 'myai-ds-summary');
        const what = el('span', 'myai-ds-what');
        what.append(el('span', 'myai-ds-name', entry.name), el('span', 'myai-ds-gives', entry.liefert));
        summary.append(what, el('span', 'myai-ds-cost', entry.kosten), el('span', `myai-ds-state is-${state.kind}`, state.label));
        item.append(summary);
        item.addEventListener('toggle', () => { if (item.open) open = entry.id; else if (open === entry.id) open = ''; });
        item.append(details(entry, state));
        group.append(item);
      }
      out.push(group);
    }
    list.replaceChildren(...out);
  }

  search.addEventListener('input', () => { query = search.value; draw(); });
  await reload();
  // Erst nach dem Einhängen der Seite: die Fläche des Bereichs setzt ihre Teile um, und das nähme dem Feld den Fokus wieder.
  const target = focus ? list.querySelector(`[data-data-source="${CSS.escape(focus)}"]`) : null;
  if (target) {
    setTimeout(() => {
      if (!target.isConnected) return;
      target.scrollIntoView({block: 'start'});
      target.querySelector('input, button')?.focus({preventScroll: true});
    }, 0);
  }
}
