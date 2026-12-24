// The look of MyAI in the page: applies a checked answer of /api/myai/assistant/theme, shows the "Gefällt dir das?"
// card and the "Erscheinungsbild" panel. Safe by construction: only variables from the allowlist are set, only through
// setProperty with a value that matches the shapes the server produces, and all text goes in through textContent.
// Styles: /static/css/theme_customizer.css.

export const THEME_API = '/api/myai/assistant/theme';

const ALLOWED_VARS = new Set([
  '--bg', '--fg', '--panel', '--border', '--red',
  '--myai-surface', '--myai-surface-raised', '--myai-surface-inset', '--myai-canvas',
  '--myai-line', '--myai-ink', '--myai-muted', '--myai-muted-strong', '--myai-hover',
  '--myai-magenta', '--myai-violet',
  '--radius-scale', '--radius-full',
]);
const VALUE = /^(#[0-9a-f]{6}|[0-9]{1,3}(\.[0-9]{1,2})?|[0-9]{1,3}px)$/;
const DENSITY_CLASSES = ['density-compact', 'density-spacious'];
// The font stacks of these classes are in tokens.css; without one the standard font applies.
const FONT_CLASSES = ['font-sans', 'font-serif', 'font-typewriter', 'font-opendyslexic'];
const SCHEMES = ['dark', 'light'];
const SCALE_MIN = 0.9;
const SCALE_MAX = 1.2;

export function applyThemePayload(payload, root = document.documentElement) {
  if (!payload || typeof payload !== 'object') return false;
  const vars = payload.css_vars && typeof payload.css_vars === 'object' ? payload.css_vars : {};
  for (const [name, value] of Object.entries(vars)) {
    if (ALLOWED_VARS.has(name) && typeof value === 'string' && VALUE.test(value)) {
      root.style.setProperty(name, value);
    }
  }
  const layout = payload.layout && typeof payload.layout === 'object' ? payload.layout : null;
  if (!layout) return true;
  root.classList.remove(...DENSITY_CLASSES);
  if (DENSITY_CLASSES.includes(layout.density_class)) root.classList.add(layout.density_class);
  root.classList.remove(...FONT_CLASSES);
  if (FONT_CLASSES.includes(layout.font_class)) root.classList.add(layout.font_class);
  if (SCHEMES.includes(layout.color_scheme)) {
    root.style.setProperty('color-scheme', layout.color_scheme);
    root.classList.toggle('light', layout.color_scheme === 'light');
    root.dataset.myaiStudioTheme = layout.color_scheme;
    // Tells theme_customizer.css to replace what the older colour scheme (theme.js) left on the page.
    root.dataset.myaiLook = layout.color_scheme;
  }
  const scale = layout.font_scale;
  // The density class sets the base size; the text size scales that base and goes back to it at 1.
  root.style.removeProperty('font-size');
  if (typeof scale === 'number' && scale >= SCALE_MIN && scale <= SCALE_MAX && scale !== 1) {
    const base = parseFloat(globalThis.getComputedStyle?.(root)?.fontSize);
    if (base > 0) root.style.setProperty('font-size', `${Math.round(base * scale * 100) / 100}px`);
  }
  return true;
}

function button(label, className, handler) {
  const element = document.createElement('button');
  element.type = 'button';
  element.className = className;
  element.textContent = label;
  element.addEventListener('click', handler);
  return element;
}

export function mountThemePreview(container, { payload, onApply, onUndo, onCancel } = {}) {
  container.replaceChildren();
  const card = document.createElement('div');
  card.className = 'myai-theme-card';
  card.setAttribute('role', 'group');
  card.setAttribute('aria-label', 'Vorschau fürs Aussehen');
  const text = document.createElement('p');
  text.className = 'myai-theme-summary';
  text.textContent = (payload && typeof payload.summary === 'string' && payload.summary) || '';
  const actions = document.createElement('div');
  actions.className = 'myai-theme-actions';
  actions.append(button('Übernehmen', 'confirm-btn confirm-btn-primary', () => onApply?.(payload)));
  if (payload && payload.can_undo) actions.append(button('Rückgängig', 'confirm-btn', () => onUndo?.(payload)));
  actions.append(button('Abbrechen', 'confirm-btn', () => onCancel?.(payload)));
  card.append(text, actions);
  container.append(card);
  return card;
}

// Server ------------------------------------------------------------------------------------------------------------

const OFFLINE = 'Keine Verbindung. Bitte versuch es gleich noch einmal.';
const FAILED = 'Das hat nicht geklappt. Bitte versuch es noch einmal.';
const SIGNED_OUT = 'Bitte melde dich neu an.';
const HEX = /^#[0-9a-f]{6}$/;

function deviceIsDark(prefersDark) {
  if (typeof prefersDark === 'boolean') return prefersDark;
  return globalThis.matchMedia?.('(prefers-color-scheme: dark)')?.matches ?? true;
}

async function call(path, { fetchImpl = globalThis.fetch, prefersDark, body, method = 'POST' } = {}) {
  const init = { method, credentials: 'same-origin', cache: 'no-store' };
  if (body !== undefined) {
    init.headers = { 'Content-Type': 'application/json' };
    init.body = JSON.stringify(body);
  }
  let response;
  try {
    response = await fetchImpl(`${THEME_API}${path}?dark=${deviceIsDark(prefersDark)}`, init);
  } catch {
    return { ok: false, payload: null, error: OFFLINE, suggestion: null };
  }
  let data = null;
  try {
    data = await response.json();
  } catch {
    data = null;
  }
  if (response.ok && data && typeof data === 'object') return { ok: true, payload: data, error: null, suggestion: null };
  const detail = typeof data?.detail === 'string' ? data.detail : null;
  return {
    ok: false,
    payload: null,
    error: response.status === 401 ? SIGNED_OUT : (response.status === 422 && detail) || FAILED,
    suggestion: typeof data?.suggestion === 'string' && HEX.test(data.suggestion) ? data.suggestion : null,
  };
}

async function change(path, { fetchImpl, root, prefersDark, body } = {}) {
  const result = await call(path, { fetchImpl, prefersDark, body });
  if (result.ok) applyThemePayload(result.payload, root);
  return result;
}

// The saved look, applied to the page; ``null`` without a word when signed out or offline.
export async function loadSavedTheme({ fetchImpl, root, prefersDark } = {}) {
  const result = await call('', { fetchImpl, prefersDark, method: 'GET' });
  if (!result.ok) return null;
  if (result.payload.saved === true) applyThemePayload(result.payload, root);
  return result.payload;
}

export function submitThemeWish(text, { fetchImpl, prefersDark } = {}) {
  return call('/wish', { fetchImpl, prefersDark, body: { text } });
}

export function applyThemePatch(patch, { fetchImpl, root, prefersDark } = {}) {
  return change('/apply', { fetchImpl, root, prefersDark, body: { patch } });
}

export function undoTheme({ fetchImpl, root, prefersDark } = {}) {
  return change('/undo', { fetchImpl, root, prefersDark });
}

export function resetTheme({ fetchImpl, root, prefersDark } = {}) {
  return change('/reset', { fetchImpl, root, prefersDark });
}

// Trying a look on and taking it off again -------------------------------------------------------------------------

const PAGE_PROPERTIES = [...ALLOWED_VARS, 'color-scheme', 'font-size'];
const PAGE_CLASSES = [...DENSITY_CLASSES, ...FONT_CLASSES, 'light'];
const PAGE_MARKS = ['myaiStudioTheme', 'myaiLook'];

function snapshot(root) {
  return {
    values: PAGE_PROPERTIES.map(name => [name, root.style.getPropertyValue(name)]),
    classes: PAGE_CLASSES.filter(name => root.classList.contains(name)),
    marks: PAGE_MARKS.map(name => [name, root.dataset[name]]),
  };
}

function restore(root, before) {
  for (const [name, value] of before.values) {
    if (value) root.style.setProperty(name, value);
    else root.style.removeProperty(name);
  }
  root.classList.remove(...PAGE_CLASSES);
  if (before.classes.length) root.classList.add(...before.classes);
  for (const [name, value] of before.marks) {
    if (value === undefined) delete root.dataset[name];
    else root.dataset[name] = value;
  }
}

// The card in the chat ----------------------------------------------------------------------------------------------

const DONE_CARDS = 'myai-theme-cards-done'; // answers whose card was answered, so a reopened chat does not ask again
const liveCards = new Map(); // cards shown while the answer is written; the saved answer takes them over

function doneCards() {
  try {
    const ids = JSON.parse(globalThis.localStorage?.getItem(DONE_CARDS) || '[]');
    return Array.isArray(ids) ? ids : [];
  } catch {
    return [];
  }
}

function rememberDone(id) {
  if (!id || doneCards().includes(id)) return;
  try {
    globalThis.localStorage?.setItem(DONE_CARDS, JSON.stringify([...doneCards(), id].slice(-100)));
  } catch { /* without storage the card asks again after a reload */ }
}

function suggestedLook(toolEvents) {
  const event = (Array.isArray(toolEvents) ? toolEvents : [])
    .findLast(item => item?.tool === 'suggest_theme' && item.exit_code === 0 && item.theme_preview);
  const look = event?.theme_preview;
  if (!look || typeof look !== 'object') return null;
  return look.action === 'undo' || Object.keys(look.patch || {}).length ? look : null;
}

// Shows the look an answer suggests. Without ``messageId`` the answer is still being written; ``latest`` lets the
// newest saved answer take over that card, with whatever was already chosen on it.
export function mountThemeCards(wrap, toolEvents, { messageId = null, latest = false, fetchImpl, root, prefersDark } = {}) {
  const look = suggestedLook(toolEvents);
  if (!look || doneCards().includes(messageId)) return null;
  const key = JSON.stringify([look.action, look.patch, look.summary]);
  const live = messageId && latest ? liveCards.get(key) : null;
  if (live) {
    liveCards.delete(key);
    live.savedAs(messageId);
    wrap.append(live.box);
    return live.box;
  }
  const given = { fetchImpl, root, prefersDark };
  const box = node('div', 'myai-theme-chat');
  const place = node('div', 'myai-theme-place');
  const status = node('p', 'myai-theme-status');
  status.setAttribute('role', 'status');
  box.append(status, place);
  let id = messageId;
  let done = false;
  let busy = false;

  function finish() {
    done = true;
    rememberDone(id);
    place.replaceChildren();
  }

  async function run(request, after) {
    if (busy) return;
    busy = true;
    status.textContent = '';
    const result = await request();
    busy = false;
    if (!result.ok) { status.textContent = result.error; return; }
    finish();
    after(result.payload);
  }

  const goBack = () => run(() => undoTheme(given), () => { status.textContent = 'Wieder wie vorher.'; });

  mountThemePreview(place, {
    payload: { summary: look.summary },
    onApply: () => (look.action === 'undo' ? goBack() : run(() => applyThemePatch(look.patch, given), saved => {
      status.textContent = 'Übernommen.';
      if (saved.can_undo) place.append(button('Rückgängig', 'myai-theme-button', goBack));
    })),
    onCancel: () => { if (!busy) { status.textContent = ''; finish(); } },
  });
  if (!messageId) {
    liveCards.set(key, { box, savedAs(saved) { id = saved; if (done) rememberDone(id); } });
  }
  wrap.append(box);
  return box;
}

// The panel ---------------------------------------------------------------------------------------------------------

const CHOICES = [
  ['mode', 'Helligkeit', [['light', 'Hell'], ['dark', 'Dunkel'], ['system', 'Wie das Gerät']]],
  ['density', 'Abstände', [['compact', 'Kompakt'], ['comfortable', 'Normal'], ['spacious', 'Luftig']]],
  ['font', 'Schriftart', [['standard', 'Standard'], ['sans', 'Wie das Gerät'], ['serif', 'Mit Serifen'],
    ['typewriter', 'Schreibmaschine'], ['opendyslexic', 'Leseschrift (OpenDyslexic)']]],
  ['font_scale', 'Schriftgröße', [[0.9, 'Klein'], [1, 'Normal'], [1.1, 'Groß'], [1.2, 'Sehr groß']]],
  ['accent', 'Farbe', [['türkis', 'Türkis'], ['blau', 'Blau'], ['grün', 'Grün'], ['orange', 'Orange'],
    ['rot', 'Rot'], ['violett', 'Violett']]],
];

function node(tag, className, text) {
  const element = document.createElement(tag);
  element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function group(title, ...content) {
  const section = node('div', 'myai-theme-group');
  section.setAttribute('role', 'group');
  section.setAttribute('aria-label', title);
  section.append(node('h3', 'myai-theme-label', title), ...content);
  return section;
}

// Returns ``{ready, cancelPreview}``; call ``cancelPreview`` when the panel is closed, so a tried-on look does not stay.
export function mountThemeSettings(container, { fetchImpl, root = document.documentElement, onToast, prefersDark } = {}) {
  const options = () => ({ fetchImpl, root, prefersDark: deviceIsDark(prefersDark) });
  let saved = null; // {theme, css_vars, can_undo, presets}
  let before = null; // the page as it was, while a preview is shown
  let turn = 0; // a wish answered after the preview was given up is dropped
  let busy = false;
  let timer = null;

  const panel = node('section', 'myai-theme-settings');
  const status = node('p', 'myai-theme-status');
  status.setAttribute('role', 'status');
  const preview = node('div', 'myai-theme-trial');
  const hint = node('div', 'myai-theme-hint');
  const body = node('div', 'myai-theme-body');
  panel.append(node('h2', 'myai-theme-title', 'Erscheinungsbild'), body, status);
  container.replaceChildren(panel);

  function say(message) {
    if (onToast) return onToast(message);
    status.textContent = message;
    clearTimeout(timer);
    timer = setTimeout(() => { status.textContent = ''; }, 6000);
    timer.unref?.();
  }

  function cancelPreview() {
    turn += 1;
    if (before) restore(root, before);
    before = null;
    preview.replaceChildren();
  }

  // One change at a time, so a double tap cannot save twice (and lose what "Rückgängig" goes back to).
  async function once(work) {
    if (busy) return;
    busy = true;
    try {
      await work();
    } finally {
      busy = false;
    }
  }

  function save(request, done) {
    return once(async () => {
      cancelPreview();
      hint.replaceChildren();
      const result = await request(options());
      if (!result.ok) return refused(result);
      saved = { ...saved, ...result.payload };
      draw();
      say(done);
    });
  }

  const applySaved = (patch, done = 'Übernommen.') => save(given => applyThemePatch(patch, given), done);

  function refused(result) {
    hint.replaceChildren();
    if (!result.suggestion) return say(result.error);
    const swatch = node('span', 'myai-theme-swatch');
    swatch.setAttribute('aria-hidden', 'true');
    swatch.style?.setProperty?.('background-color', result.suggestion);
    const take = button('Lesbare Farbe nehmen', 'myai-theme-button', () => applySaved({ accent: result.suggestion }));
    hint.append(node('p', 'myai-theme-note', result.error), swatch, take);
  }

  function wish(text) {
    return once(async () => {
      cancelPreview();
      hint.replaceChildren();
      const asked = turn;
      const result = await submitThemeWish(text, options());
      if (asked !== turn) return;
      if (!result.ok) return refused(result);
      showPreview(result.payload);
    });
  }

  function showPreview(payload) {
    const changes = Object.keys(payload.patch || {}).length > 0;
    if (!changes && !payload.action) {
      preview.replaceChildren(node('p', 'myai-theme-note', String(payload.summary || '')));
      return;
    }
    if (changes) {
      before = snapshot(root);
      applyThemePayload(payload, root);
    }
    mountThemePreview(preview, {
      payload: { summary: payload.summary },
      onApply: () => (payload.action === 'undo' ? undo() : applySaved(payload.patch)),
      onCancel: cancelPreview,
    });
  }

  const undo = () => save(undoTheme, 'Wieder wie vorher.');

  function wishForm() {
    const form = node('form', 'myai-theme-wish');
    const label = node('label', 'myai-theme-label', 'Was soll anders sein?');
    const input = node('input', 'myai-theme-input');
    input.type = 'text';
    input.maxLength = 300;
    input.placeholder = 'z. B. dunkler, mehr blau'; // longer is cut off on a small phone with large text
    input.setAttribute('aria-label', 'Was soll anders sein?');
    const show = node('button', 'myai-theme-button is-primary', 'Vorschau zeigen');
    show.type = 'submit';
    form.addEventListener('submit', event => {
      event.preventDefault();
      if (input.value.trim()) return wish(input.value.trim());
      input.focus?.();
    });
    const row = node('div', 'myai-theme-row');
    row.append(input, show);
    form.append(label, row);
    return form;
  }

  function choiceRow(entries) {
    const row = node('div', 'myai-theme-row');
    for (const [label, pressed, handler] of entries) {
      const element = button(label, 'myai-theme-button', handler);
      element.setAttribute('aria-pressed', String(pressed));
      row.append(element);
    }
    return row;
  }

  function sameAsSaved(theme) {
    return Object.entries(theme).every(([field, value]) => saved.theme?.[field] === value);
  }

  function colorPicker() {
    const label = node('label', 'myai-theme-own', 'Eigene Farbe');
    const input = node('input', 'myai-theme-color');
    input.type = 'color';
    const current = saved.css_vars?.['--red']; // the accent as it looks now, also for a named colour
    if (HEX.test(current || '')) input.value = current;
    input.addEventListener('change', () => applySaved({ accent: input.value }));
    label.append(input);
    return label;
  }

  function draw() {
    const presets = Object.entries(saved.presets || {}).map(
      ([name, theme]) => [name, sameAsSaved(theme), () => applySaved(theme)]);
    const groups = CHOICES.map(([field, title, choices]) => {
      const row = choiceRow(choices.map(
        ([value, label]) => [label, saved.theme?.[field] === value, () => applySaved({ [field]: value })]));
      return field === 'accent' ? group(title, row, colorPicker(), hint) : group(title, row);
    });
    const back = button('Rückgängig', 'myai-theme-button', undo);
    back.disabled = !saved.can_undo;
    const reset = button('Zurücksetzen', 'myai-theme-button',
      () => save(resetTheme, 'Standard-Aussehen eingestellt.'));
    const foot = node('div', 'myai-theme-row myai-theme-foot');
    foot.append(back, reset);
    body.replaceChildren(wishForm(), preview, group('Vorlagen', choiceRow(presets)), ...groups, foot);
  }

  async function load() {
    body.replaceChildren(node('p', 'myai-theme-note', 'Wird geladen …'));
    const payload = await loadSavedTheme(options());
    if (!payload) {
      body.replaceChildren(node('p', 'myai-theme-note', 'Das Aussehen kann gerade nicht geladen werden.'),
        button('Erneut versuchen', 'myai-theme-button', load));
      return;
    }
    saved = payload;
    draw();
  }

  return { ready: load(), cancelPreview };
}
