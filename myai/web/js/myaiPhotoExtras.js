// Foto-Zusätze der Galerie (9.3–9.5): Reiter „Ereignisse“, „Text im Bild“ und „Beschreibung“ beim Foto und die
// „Personen und Texte“ mit den Personen, ihren Fotos und „Gesichter zuordnen“. Alles kommt von /api/photos; Namen und
// Texte landen nur als Text auf der Seite.

export const PHOTO_EXTRAS_CSS = '/static/css/photo_extras.css?v=20261223v51';

const PAGE = 24;
const SEARCH_LIMIT = 500;
const GROUPS = 6;           // vorgeschlagene Gesichtergruppen auf einmal
const CROPS = 4;            // gezeigte Gesichter je Gruppe
const NEW_PERSON = 'new';   // Personenkennungen sind 32 Hex-Zeichen, das Wort kann keine sein
const FAILED = 'Das hat gerade nicht geklappt.';

const defaultFetch = (...args) => fetch(...args);

function el(tag, props = {}, children = []) {
  const node = document.createElement(tag);
  const { className, text, attrs, on, ...rest } = props;
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  for (const [name, value] of Object.entries(attrs || {})) node.setAttribute(name, value);
  for (const [name, handler] of Object.entries(on || {})) node.addEventListener(name, handler);
  Object.assign(node, rest);
  node.append(...children.filter(Boolean));
  return node;
}

const button = (text, onClick, props = {}) => el('button', {
  type: 'button', className: 'photo-extras-button', text, on: { click: onClick }, ...props,
});

function addStyles() {
  if (!document.head || document.getElementById('myai-photo-extras-styles')) return;
  document.head.append(el('link', { id: 'myai-photo-extras-styles', rel: 'stylesheet', href: PHOTO_EXTRAS_CSS }));
}
// Gleich beim Laden der Galerie: auch der Knopf „Personen und Texte“ und die vier Reiter brauchen die Regeln.
if (globalThis.document) addStyles();

async function api(fetchImpl, path, { method = 'GET', body, signal } = {}) {
  const init = { method, credentials: 'same-origin', signal };
  if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(body);
  }
  const response = await fetchImpl(path, init);
  const data = await response.json().catch(() => null);
  if (!response.ok) throw new Error(typeof data?.detail === 'string' ? data.detail : FAILED);
  return data || {};
}

// Die Suche ohne Wörter listet Fotos, neueste zuerst; sie braucht keine Zusatzfunktion.
async function listPhotos(fetchImpl, filters = {}) {
  const data = await api(fetchImpl, '/api/photos/search', { method: 'POST', body: { filters } });
  return data.items || [];
}

const photoCount = count => `${count.toLocaleString('de-DE')} ${count === 1 ? 'Foto' : 'Fotos'}`;
const faceCount = count => `${count.toLocaleString('de-DE')} ${count === 1 ? 'Gesicht' : 'Gesichter'}`;
const daysOf = event => ({ from: event.start.slice(0, 10), to: event.end.slice(0, 10) });
const note = text => el('p', { className: 'photo-extras-note', text, attrs: { role: 'status' } });

/** Die Fotos zu den Inhaltskennungen `shas`; was sich nicht finden lässt, fehlt. */
async function photosBySha(fetchImpl, shas) {
  const wanted = new Set(shas);
  const found = new Map();
  const take = items => {
    for (const item of items) if (wanted.has(item.sha256) && !found.has(item.sha256)) found.set(item.sha256, item);
  };
  const newest = await listPhotos(fetchImpl);
  take(newest);
  // Ältere Fotos stehen nicht unter den neuesten Treffern: über das Ereignis holen, zu dem sie gehören.
  if (found.size < wanted.size && newest.length >= SEARCH_LIMIT) {
    const { events = [] } = await api(fetchImpl, '/api/photos/events').catch(() => ({}));
    for (const event of events) {
      if (event.photos.some(sha => wanted.has(sha) && !found.has(sha))) take(await listPhotos(fetchImpl, daysOf(event)));
    }
  }
  return found;
}

function photoGrid(photos, fetchImpl) {
  return el('div', { className: 'photo-extras-photos' }, photos.map((photo, index) => el('button', {
    type: 'button', className: 'photo-extras-photo', attrs: { 'aria-label': photo.name || `Foto ${index + 1}` },
    on: { click: () => openViewer(photos, index, fetchImpl) },
  }, [el('img', { src: photo.thumb, alt: '', loading: 'lazy' })])));
}

// Der Ausschnitt um ein Gesicht: `box` sind Anteile [x, y, Breite, Höhe] des Bildes, das Feld ist quadratisch.
function faceCrop(photo, [x, y, w, h]) {
  const image = el('img', { alt: '', loading: 'lazy' });
  image.addEventListener('load', () => {
    const width = image.naturalWidth;
    const height = image.naturalHeight;
    if (!width || !height) return;
    const side = Math.min(Math.max(w * width, h * height) * 1.4, width, height);
    const start = (centre, length) => Math.min(Math.max(centre - side / 2, 0), length - side);
    const percent = value => `${(value / side * 100).toFixed(2)}%`;
    Object.assign(image.style, {
      width: percent(width), height: percent(height),
      left: percent(-start((x + w / 2) * width, width)), top: percent(-start((y + h / 2) * height, height)),
    });
  });
  image.src = photo.url;
  return el('span', { className: 'photo-extras-face', attrs: { role: 'img', 'aria-label': 'Gesicht' } }, [image]);
}

// ---- Text im Bild und Beschreibung ----

/** Die Inhaltskennung eines Galerie-Bildes; null, wenn sie sich nicht feststellen lässt. */
export async function findSha(picture, { fetchImpl = defaultFetch } = {}) {
  if (picture.sha256) return picture.sha256;
  try {
    const day = (picture.taken_at || picture.created_at || '').slice(0, 10);
    const items = await listPhotos(fetchImpl, day ? { from: day, to: day } : {});
    const found = items.find(item => item.key === `g:${picture.id}`);
    if (found) return found.sha256;
    // Dasselbe Bild liegt auch im Fotoordner (dann zählt es dort) oder steht nicht unter den ersten Treffern.
    const response = await fetchImpl(picture.url, { credentials: 'same-origin' });
    if (!response.ok) return null;
    const digest = await crypto.subtle.digest('SHA-256', await response.arrayBuffer());
    return [...new Uint8Array(digest)].map(byte => byte.toString(16).padStart(2, '0')).join('');
  } catch (_) {
    return null;
  }
}

async function copyText(text) {
  if (globalThis.window?.uiModule?.copyToClipboard) return window.uiModule.copyToClipboard(text);
  return navigator.clipboard.writeText(text);
}

/**
 * Hängt „Text im Bild“ und „Beschreibung“ an `host`, nur wenn es etwas gibt; `host` bleibt sonst leer.
 * `skip` ist Text, den die Seite schon zeigt. Ist `signal` abgebrochen (das Foto wurde verlassen), kommt nichts mehr.
 */
export async function showPhotoText(host, sha256, { fetchImpl = defaultFetch, copy = copyText, skip = '',
  captionTitle = 'Beschreibung', signal } = {}) {
  const sha = await sha256;
  if (!sha) return;
  const read = (kind, field) => api(fetchImpl, `/api/photos/${kind}/${sha}`, { signal })
    .then(data => String(data[field] || '').trim()).catch(() => '');
  const [text, caption] = await Promise.all([read('text', 'text'), read('caption', 'caption')]);
  if (signal?.aborted) return;
  const section = (title, value, extra) => el('div', { className: 'gallery-detail-section photo-extras-words' }, [
    el('label', { text: title }),
    el('div', { className: 'gallery-detail-prompt photo-extras-text', text: value }),
    extra,
  ]);
  const sections = [];
  if (text && text !== skip.trim()) {
    const copyButton = button('Kopieren', async () => {
      try {
        await copy(text);
        copyButton.textContent = 'Kopiert';
      } catch (_) {
        copyButton.textContent = 'Kopieren ging nicht';
      }
      setTimeout(() => { copyButton.textContent = 'Kopieren'; }, 2500);
    });
    sections.push(section('Text im Bild', text, copyButton));
  }
  if (caption) sections.push(section(captionTitle, caption));
  host.replaceChildren(...sections);
}

// ---- Ereignisse ----

function openViewer(photos, start, fetchImpl) {
  let at = start;
  const image = el('img', { alt: '' });
  const words = el('div', { className: 'photo-extras-viewer-words' });
  const previous = button('‹', () => show(at - 1), { attrs: { 'aria-label': 'Vorheriges Foto' } });
  const next = button('›', () => show(at + 1), { attrs: { 'aria-label': 'Nächstes Foto' } });
  const close = () => { dialog.close?.(); dialog.remove(); };
  const dialog = el('dialog', { className: 'photo-extras-dialog photo-extras-viewer', on: {
    close: () => dialog.remove(),
    click: event => { if (event.target === dialog) close(); },
    keydown: event => {
      if (event.key === 'ArrowLeft') show(at - 1);
      if (event.key === 'ArrowRight') show(at + 1);
    },
  } }, [
    el('header', {}, [previous, next, button('Schließen', close)]),
    image,
    words,
  ]);
  function show(index) {
    if (index < 0 || index >= photos.length) return;
    at = index;
    image.src = photos[at].url;
    previous.disabled = at === 0;
    next.disabled = at === photos.length - 1;
    const host = el('div');
    words.replaceChildren(host);
    void showPhotoText(host, photos[at].sha256, { fetchImpl });
  }
  show(start);
  document.body.append(dialog);
  dialog.showModal?.();
  return dialog;
}

/** Der Reiter „Ereignisse“ in `container`: Karten, neueste zuerst, und die Fotos eines Ereignisses. */
export async function showEvents(container, { fetchImpl = defaultFetch } = {}) {
  const root = el('div', { className: 'photo-extras' });
  container.replaceChildren(root);
  let shown = PAGE;
  let view = 0;       // zählt jeden Wechsel; späte Antworten einer alten Ansicht werden verworfen
  let events = [];
  const thumbs = new Map();

  function card(event) {
    const picture = el('img', { alt: '', loading: 'lazy' });
    const found = thumbs.get(event.cover);
    if (found) picture.src = found;
    else picture.hidden = true;
    const node = el('button', { type: 'button', className: 'photo-extras-card', on: { click: () => openEvent(event) } }, [
      el('span', { className: 'photo-extras-cover' }, [picture]),
      el('span', { className: 'photo-extras-title', text: event.label }),
      el('span', { className: 'photo-extras-count', text: photoCount(event.count) }),
    ]);
    return { node, picture, event };
  }

  async function renderList() {
    const current = ++view;
    if (!events.length) {
      root.replaceChildren(note('Noch keine Ereignisse: Sie entstehen von selbst aus Fotos mit Aufnahmedatum.'));
      return;
    }
    const cards = events.slice(0, shown).map(card);
    root.replaceChildren(el('div', { className: 'photo-extras-events' }, cards.map(one => one.node)));
    if (events.length > shown) {
      root.append(button('Mehr zeigen', () => { shown += PAGE; void renderList(); },
        { className: 'photo-extras-button photo-extras-more' }));
    }
    // Ältere Titelbilder stehen nicht unter den neuesten Treffern: je Ereignis einzeln holen.
    for (const one of cards) {
      if (thumbs.has(one.event.cover)) continue;
      try {
        for (const item of await listPhotos(fetchImpl, daysOf(one.event))) thumbs.set(item.sha256, item.thumb);
      } catch (_) { /* Die Karte bleibt ohne Bild. */ }
      if (current !== view) return;
      if (!thumbs.has(one.event.cover)) continue;
      one.picture.src = thumbs.get(one.event.cover);
      one.picture.hidden = false;
    }
  }

  async function openEvent(event) {
    const current = ++view;
    const back = button('‹ Alle Ereignisse', () => void renderList());
    const head = el('div', { className: 'photo-extras-head' }, [back, el('h3', { text: event.label })]);
    root.replaceChildren(head, note('Fotos werden geladen …'));
    let photos;
    try {
      const members = new Set(event.photos);
      photos = (await listPhotos(fetchImpl, daysOf(event))).filter(item => members.has(item.sha256))
        .sort((a, b) => String(a.taken_at).localeCompare(String(b.taken_at)));
    } catch (error) {
      if (current === view) root.replaceChildren(head, note(error.message));
      return;
    }
    if (current !== view) return;
    root.replaceChildren(head, photoGrid(photos, fetchImpl));
    if (photos.length < event.count) root.append(note(`Hier sind ${photos.length} von ${photoCount(event.count)} zu sehen.`));
  }

  root.replaceChildren(note('Ereignisse werden geladen …'));
  try {
    const [data, newest] = await Promise.all([api(fetchImpl, '/api/photos/events'), listPhotos(fetchImpl).catch(() => [])]);
    events = [...(data.events || [])].reverse();
    for (const item of newest.slice(0, SEARCH_LIMIT)) thumbs.set(item.sha256, item.thumb);
  } catch (error) {
    root.replaceChildren(note(error.message), button('Noch einmal versuchen', () => void showEvents(container, { fetchImpl })));
    return;
  }
  await renderList();
}

// ---- Personen und Texte ----

const PLAIN_REASON = /Handy|nur auf dem PC/;

function featureRow(title, ready, reason) {
  const plain = PLAIN_REASON.test(reason || '') ? `${reason}.` : 'Auf diesem Gerät fehlt dafür noch etwas.';
  return el('section', { className: 'photo-extras-feature' }, [
    el('div', { className: 'photo-extras-feature-head' }, [
      el('h4', { text: title }),
      el('span', { className: 'photo-extras-state', text: ready ? 'Verfügbar' : 'Noch nicht eingerichtet' }),
    ]),
    ready ? null : el('p', { className: 'photo-extras-note', text: plain }),
    ready || !reason || PLAIN_REASON.test(reason) ? null : el('details', {}, [
      el('summary', { text: 'Details' }),
      el('p', { className: 'photo-extras-note', text: reason }),
    ]),
  ]);
}

/** Der Dialog „Personen und Texte“; `loaded` ist erfüllt, sobald er gefüllt ist. */
export function openExtras({ fetchImpl = defaultFetch } = {}) {
  const body = el('div', { className: 'photo-extras-body' });
  const status = el('p', { className: 'photo-extras-status', attrs: { role: 'status', 'aria-live': 'polite' } });
  const close = () => { dialog.close?.(); dialog.remove(); };
  const dialog = el('dialog', { className: 'photo-extras-dialog', on: {
    close: () => dialog.remove(),
    click: event => { if (event.target === dialog) close(); },
  } }, [
    el('header', {}, [el('h3', { text: 'Personen und Texte' }), button('Schließen', close)]),
    body,
    status,
  ]);

  let view = 0;               // zählt jeden Wechsel; späte Antworten einer alten Ansicht werden verworfen
  let groupsShown = GROUPS;

  async function run(work, done = '') {
    status.replaceChildren();
    status.textContent = '';
    try {
      await work();
      status.textContent = done;
      return true;
    } catch (error) {
      status.textContent = error.message;
      return false;
    }
  }

  // Eine kurze Rückfrage direkt in der Zeile: ein Fenster darüber läge hinter diesem Dialog.
  function ask(row, question, yes, action) {
    const box = el('div', { className: 'photo-extras-confirm', attrs: { role: 'group' } }, [
      el('p', { text: question }),
      button(yes, action, { className: 'photo-extras-button photo-extras-danger' }),
      button('Abbrechen', () => box.remove()),
    ]);
    row.append(box);
  }

  function personRow(person, redraw) {
    const row = el('li', { className: 'photo-extras-person' });
    const view = () => row.replaceChildren(
      button(person.name, () => void openPerson(person), { className: 'photo-extras-button photo-extras-name' }),
      el('span', { className: 'photo-extras-count', text: photoCount(person.photos || 0) }),
      button('Umbenennen', edit),
      button('Entfernen', () => {
        view();
        ask(row, `„${person.name}“ entfernen? Die Fotos bleiben.`, 'Ja, entfernen', () => run(async () => {
          await api(fetchImpl, `/api/photos/people/${person.id}`, { method: 'DELETE' });
          await redraw();
        }, 'Entfernt.'));
      }),
    );
    const edit = () => {
      const input = el('input', { type: 'text', maxLength: 80, value: person.name, attrs: { 'aria-label': 'Neuer Name' } });
      row.replaceChildren(el('form', { className: 'photo-extras-form', on: { submit: event => {
        event.preventDefault();
        const name = input.value.trim();
        if (!name) return;
        void run(async () => {
          await api(fetchImpl, `/api/photos/people/${person.id}`, { method: 'PATCH', body: { name } });
          await redraw();
        }, 'Gespeichert.');
      } } }, [input, el('button', { type: 'submit', className: 'photo-extras-button', text: 'Speichern' }),
        button('Abbrechen', view)]));
      input.focus?.();
    };
    view();
    return row;
  }

  function addForm(redraw) {
    const input = el('input', { type: 'text', maxLength: 80, placeholder: 'Name', attrs: { 'aria-label': 'Name der Person' } });
    return el('form', { className: 'photo-extras-form', on: { submit: event => {
      event.preventDefault();
      const name = input.value.trim();
      if (!name) return;
      void run(async () => {
        await api(fetchImpl, '/api/photos/people', { method: 'POST', body: { name } });
        await redraw();
      }, 'Hinzugefügt.');
    } } }, [input, el('button', { type: 'submit', className: 'photo-extras-button', text: 'Hinzufügen' })]);
  }

  async function openPerson(person) {
    const current = ++view;
    status.replaceChildren();
    status.textContent = '';
    const head = el('div', { className: 'photo-extras-head' }, [
      button('‹ Zurück', () => void run(draw)), el('h3', { text: person.name }),
    ]);
    body.replaceChildren(head, note('Fotos werden geladen …'));
    let shas;
    let found;
    try {
      shas = (await api(fetchImpl, `/api/photos/people/${person.id}/photos`)).photos || [];
      found = shas.length ? await photosBySha(fetchImpl, shas) : new Map();
    } catch (error) {
      if (current === view) body.replaceChildren(head, note(error.message));
      return;
    }
    if (current !== view) return;
    if (!shas.length) {
      body.replaceChildren(head, note('Noch keine Fotos: Sie erscheinen hier, sobald Gesichter zugeordnet sind.'));
      return;
    }
    const photos = [...found.values()].sort((a, b) => String(b.taken_at).localeCompare(String(a.taken_at)));
    body.replaceChildren(head, photoGrid(photos, fetchImpl));
    if (photos.length < shas.length) body.append(note(`Hier sind ${photos.length} von ${photoCount(shas.length)} zu sehen.`));
  }

  // Erst hier wird etwas zugeordnet: nach der Wahl und dem Knopf. Ein Vorschlag ist nur vorausgewählt.
  async function assign(faces, choice, name, people) {
    let person = people.find(one => one.id === choice);
    const done = await run(async () => {
      try {
        if (choice === NEW_PERSON) person = await api(fetchImpl, '/api/photos/people', { method: 'POST', body: { name } });
        for (const face of faces) {
          await api(fetchImpl, '/api/photos/people/assign', { method: 'POST', body: { face_id: face, person_id: person.id } });
        }
      } finally {
        await draw();
      }
    });
    if (!done) return;
    const undo = () => void run(async () => {
      if (choice === NEW_PERSON) {
        await api(fetchImpl, `/api/photos/people/${person.id}`, { method: 'DELETE' });
      } else {
        for (const face of faces) {
          await api(fetchImpl, '/api/photos/people/unassign', { method: 'POST', body: { face_id: face } });
        }
      }
      await draw();
    }, 'Rückgängig gemacht.');
    status.replaceChildren(
      el('span', { text: `${faceCount(faces.length)} zu „${person.name}“ zugeordnet.` }), button('Rückgängig', undo),
    );
  }

  function faceGroup(group, crops, people) {
    const option = (value, text) => el('option', { value, text });
    const suggested = people.find(person => person.id === group.suggested_person);
    const select = people.length ? el('select', { attrs: { 'aria-label': 'Wer ist das?' } }, [
      option('', 'Wer ist das?'),
      ...people.map(person => option(person.id, person.name)),
      option(NEW_PERSON, 'Neue Person …'),
    ]) : null;
    if (select) select.value = suggested?.id || '';
    const input = el('input', {
      type: 'text', maxLength: 80, placeholder: select ? 'Name' : 'Wer ist das?', hidden: Boolean(select),
      attrs: { 'aria-label': 'Name der neuen Person' },
    });
    select?.addEventListener('change', () => {
      input.hidden = select.value !== NEW_PERSON;
      if (!input.hidden) input.focus?.();
    });
    const submit = el('button', { type: 'submit', className: 'photo-extras-button', text: 'Zuordnen' });
    const form = el('form', { className: 'photo-extras-form', on: { submit: event => {
      event.preventDefault();
      if (submit.disabled) return;
      const choice = select ? select.value : NEW_PERSON;
      const name = input.value.trim();
      if (!choice || (choice === NEW_PERSON && !name)) {
        status.textContent = choice ? 'Bitte gib einen Namen ein.' : 'Bitte wähle aus, wer das ist.';
        return;
      }
      submit.disabled = true;
      void assign(group.faces, choice, name, people);
    } } }, [select, input, submit]);
    return el('li', { className: 'photo-extras-group' }, [
      el('div', { className: 'photo-extras-faces' }, crops),
      el('span', {
        className: 'photo-extras-count',
        text: suggested ? `${faceCount(group.faces.length)} · vielleicht ${suggested.name}` : faceCount(group.faces.length),
      }),
      form,
    ]);
  }

  // „Gesichter zuordnen“ gibt es nur, wenn es Gruppen gibt, deren Gesichter sich auch zeigen lassen.
  async function fillFaces(host, people, current) {
    let groups;
    let shown;
    let photos;
    const faces = new Map();
    try {
      groups = (await api(fetchImpl, '/api/photos/people/unassigned')).groups || [];
      if (!groups.length) return;
      shown = groups.slice(0, groupsShown);
      photos = await photosBySha(fetchImpl, shown.flatMap(group => group.photos.slice(0, CROPS)));
      await Promise.all([...photos.keys()].map(async sha => {
        const data = await api(fetchImpl, `/api/photos/faces/${sha}`).catch(() => ({}));
        faces.set(sha, data.faces || []);
      }));
    } catch (_) {
      return;   // Ohne Vorschläge bleibt die Personenliste, wie sie ist.
    }
    if (current !== view) return;
    const cards = shown.map(group => {
      const crops = group.photos.slice(0, CROPS).flatMap(sha => (faces.get(sha) || [])
        .filter(face => group.faces.includes(face.id)).map(face => faceCrop(photos.get(sha), face.box)));
      return crops.length ? faceGroup(group, crops.slice(0, CROPS), people) : null;
    }).filter(Boolean);
    if (!cards.length) return;
    host.replaceChildren(el('h4', { text: 'Gesichter zuordnen' }), el('ul', { className: 'photo-extras-people' }, cards));
    if (groups.length > shown.length) {
      host.append(button('Mehr zeigen', () => { groupsShown += GROUPS; void run(draw); },
        { className: 'photo-extras-button photo-extras-more' }));
    }
  }

  async function draw() {
    const current = ++view;
    const [extras, settings] = await Promise.all([
      api(fetchImpl, '/api/photos/extras/status'), api(fetchImpl, '/api/photos/people/settings'),
    ]);
    const faces = extras.people || {};
    const enabled = settings.enabled === true;
    const people = featureRow('Personen', faces.available === true, faces.reason);
    // Ohne Gesichtserkennung gibt es nichts einzuschalten; ausschalten (und löschen) geht immer.
    if (faces.available || enabled) {
      const toggle = el('input', { type: 'checkbox', checked: enabled });
      const set = (value, done) => run(async () => {
        await api(fetchImpl, '/api/photos/people/settings', {
          method: 'POST', body: value ? { enabled: true } : { enabled: false, wipe: true },
        });
        await draw();
      }, done);
      toggle.addEventListener('change', () => {
        if (toggle.checked) { void set(true, 'Personen sind eingeschaltet.'); return; }
        toggle.checked = true;
        ask(people, 'Gespeicherte Gesichtsdaten werden dabei gelöscht.', 'Ausschalten',
          () => set(false, 'Personen sind ausgeschaltet.'));
      });
      people.append(el('label', { className: 'photo-extras-toggle' }, [toggle, el('span', { text: 'Personen erkennen' })]));
    }
    let named = [];
    const assignHost = el('div', { className: 'photo-extras-assign' });
    if (enabled) {
      named = (await api(fetchImpl, '/api/photos/people')).people || [];
      people.append(
        el('ul', { className: 'photo-extras-people' }, named.map(person => personRow(person, draw))),
        addForm(draw),
        assignHost,
      );
    }
    if (current !== view) return;
    body.replaceChildren(
      featureRow('Texterkennung im Bild', extras.ocr?.ready === true, extras.ocr?.reason),
      featureRow('Bildbeschreibung', extras.caption?.ready === true, extras.caption?.reason),
      people,
    );
    if (enabled) await fillFaces(assignHost, named, current);
  }

  document.body.append(dialog);
  dialog.showModal?.();
  dialog.loaded = run(draw);
  return dialog;
}
