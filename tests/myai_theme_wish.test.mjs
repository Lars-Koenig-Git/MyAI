// The look in the page (myaiThemeWish.js): only allowed variables reach it, a preview comes off again completely,
// saving goes through the real endpoints, and the panel renders from their answers.

import test from 'node:test';
import assert from 'node:assert/strict';

import { FakeElement, findByText, allTexts, tick } from './support/fakeDom.mjs';
import {
  THEME_API, applyThemePayload, loadSavedTheme, submitThemeWish, applyThemePatch, undoTheme, resetTheme,
  mountThemeSettings, mountThemeCards,
} from '../myai/web/js/myaiThemeWish.js';

globalThis.document = { createElement: tag => new FakeElement(tag) };

function page() {
  const values = new Map();
  const root = new FakeElement('html');
  root.style = {
    setProperty: (name, value) => values.set(name, value),
    removeProperty: name => values.delete(name),
    getPropertyValue: name => values.get(name) ?? '',
  };
  return { root, values };
}

const theme = { mode: 'dark', accent: 'türkis', surface_tone: 'cool', radius: 'balanced', density: 'comfortable',
  font: 'standard', font_scale: 1 };
const look = (bg, density = null) => ({
  css_vars: { '--bg': bg },
  layout: { color_scheme: 'dark', density_class: density, font_scale: 1 },
});
const saved = (over = {}) => ({ theme, ...look('#111111'), can_undo: false, presets: { Standard: theme }, ...over });

function server(answers) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, method: init.method, body: init.body ? JSON.parse(init.body) : undefined });
    const path = url.slice(THEME_API.length).split('?')[0];
    const answer = answers[path];
    if (answer instanceof Error) throw answer;
    const [status, data] = Array.isArray(answer) ? answer : [200, answer];
    return { ok: status < 300, status, json: async () => data };
  };
  return { calls, fetchImpl };
}

async function settle() {
  for (let i = 0; i < 5; i += 1) await tick();
}

async function panel(answers, { toasts = [], ...rest } = {}) {
  const { root, values } = page();
  const { calls, fetchImpl } = server(Object.defineProperties({ '': saved({ saved: true }) }, Object.getOwnPropertyDescriptors(answers)));
  const container = new FakeElement('div');
  const handle = mountThemeSettings(container, {
    fetchImpl, root, prefersDark: true, onToast: text => toasts.push(text), ...rest,
  });
  await handle.ready;
  const press = async label => {
    findByText(container, label).click();
    await settle();
  };
  const wish = async text => {
    const form = container.querySelector('.myai-theme-wish');
    form.querySelector('.myai-theme-input').value = text;
    form.listeners.submit({ preventDefault() {} });
    await settle();
  };
  return { container, root, values, calls, handle, press, wish, toasts };
}

test('unknown variables and unsafe values never reach the page', () => {
  const { root, values } = page();
  applyThemePayload({
    css_vars: {
      '--bg': '#123456', '--evil': '#123456', 'background-image': '#123456', '--fg': 'url(https://x.test/a)',
      '--panel': 'red;color:red', '--border': '#12345', '--red': 7,
    },
    layout: { color_scheme: 'purple', density_class: 'evil', font_scale: 9 },
  }, root);
  assert.deepEqual([...values], [['--bg', '#123456']]);
  assert.equal(root.className, '');
});

test('light and dark reach the class and the marks the stylesheets use, an unknown scheme changes nothing', () => {
  const { root, values } = page();
  const scheme = color_scheme => applyThemePayload({ css_vars: {}, layout: { color_scheme } }, root);
  scheme('light');
  assert.ok(root.classList.contains('light'));
  assert.deepEqual(root.dataset, { myaiStudioTheme: 'light', myaiLook: 'light' });
  assert.equal(values.get('color-scheme'), 'light');
  scheme('purple');
  assert.equal(root.dataset.myaiStudioTheme, 'light');
  scheme('dark');
  assert.equal(root.classList.contains('light'), false);
  assert.deepEqual(root.dataset, { myaiStudioTheme: 'dark', myaiLook: 'dark' });
});

test('the font is one class of tokens.css: another one replaces it, the standard font has none', () => {
  const { root } = page();
  const wear = font_class => applyThemePayload({ css_vars: {}, layout: { color_scheme: 'dark', font_class } }, root);
  wear('font-opendyslexic');
  assert.equal(root.className, 'font-opendyslexic');
  wear('font-serif');
  assert.equal(root.className, 'font-serif');
  wear('evil');
  assert.equal(root.className, '');
  wear('font-typewriter');
  wear(undefined);
  assert.equal(root.className, '');
});

test('loading applies the saved look only when saved === true and stays silent when signed out or offline', async () => {
  const { root, values } = page();
  const { calls, fetchImpl } = server({ '': { ...saved(), saved: true } });
  assert.equal((await loadSavedTheme({ fetchImpl, root, prefersDark: false })).can_undo, false);
  assert.equal(calls[0].url, `${THEME_API}?dark=false`);
  assert.equal(calls[0].method, 'GET');
  assert.equal(values.get('--bg'), '#111111');
  for (const answer of [{ ...saved(), saved: false }, saved()]) {
    const other = page();
    assert.ok(await loadSavedTheme({ fetchImpl: server({ '': answer }).fetchImpl, root: other.root }));
    assert.equal(other.values.size, 0);
    assert.deepEqual(other.root.dataset, {});
  }
  for (const answer of [[401, { detail: 'nein' }], new Error('offline')]) {
    const other = page();
    assert.equal(await loadSavedTheme({ fetchImpl: server({ '': answer }).fetchImpl, root: other.root }), null);
    assert.equal(other.values.size, 0);
  }
});

test('apply, undo and reset post to the real endpoints and apply the answer; a wish only asks', async () => {
  const { root, values } = page();
  const { calls, fetchImpl } = server({
    '/wish': { ...look('#222222'), patch: {}, summary: 's' },
    '/apply': saved(look('#333333')),
    '/undo': saved(look('#444444')),
    '/reset': saved(look('#555555')),
  });
  const given = { fetchImpl, root, prefersDark: true };
  assert.equal((await submitThemeWish('dunkler', given)).ok, true);
  assert.equal(values.size, 0);
  await applyThemePatch({ mode: 'light' }, given);
  assert.equal(values.get('--bg'), '#333333');
  await undoTheme(given);
  assert.equal(values.get('--bg'), '#444444');
  await resetTheme(given);
  assert.equal(values.get('--bg'), '#555555');
  assert.deepEqual(calls.map(call => [call.method, call.url, call.body]), [
    ['POST', `${THEME_API}/wish?dark=true`, { text: 'dunkler' }],
    ['POST', `${THEME_API}/apply?dark=true`, { patch: { mode: 'light' } }],
    ['POST', `${THEME_API}/undo?dark=true`, undefined],
    ['POST', `${THEME_API}/reset?dark=true`, undefined],
  ]);
});

test('a refusal comes back with its sentence and suggestion and changes nothing', async () => {
  const { root, values } = page();
  const { fetchImpl } = server({ '/apply': [422, { detail: 'Schwer zu erkennen.', suggestion: '#abcdef' }] });
  const result = await applyThemePatch({ accent: '#000000' }, { fetchImpl, root });
  assert.deepEqual(result, { ok: false, payload: null, error: 'Schwer zu erkennen.', suggestion: '#abcdef' });
  assert.equal(values.size, 0);
});

test('the panel renders the choices as text, with undo only when there is something to undo', async () => {
  const { container } = await panel({ '': saved({ presets: { '<img src=x>': theme } }) });
  const texts = allTexts(container);
  for (const text of ['Erscheinungsbild', 'Vorschau zeigen', 'Hell', 'Wie das Gerät', 'Luftig', 'Sehr groß', 'Violett',
    'Eigene Farbe', 'Zurücksetzen', '<img src=x>']) assert.ok(texts.includes(text), text);
  assert.equal(findByText(container, 'Rückgängig').disabled, true);
  assert.equal(findByText(container, 'Dunkel').attributes['aria-pressed'], 'true');
  assert.equal(findByText(container, 'Hell').attributes['aria-pressed'], 'false');
});

test('a preview is worn at once and „Abbrechen“ brings back exactly the look from before', async () => {
  const answer = { ...look('#222222', 'density-compact'), patch: { density: 'compact' }, action: null,
    summary: 'Ich würde kompaktere Abstände einstellen.' };
  answer.css_vars['--fg'] = '#eeeeee';
  const { container, root, values, calls, press, wish } = await panel({ '/wish': answer });
  values.set('--border', '#999999');
  const earlier = [...values].sort();
  await wish('kompakter');
  assert.equal(values.get('--bg'), '#222222');
  assert.ok(root.classList.contains('density-compact'));
  await press('Abbrechen');
  assert.deepEqual([...values].sort(), earlier);
  assert.equal(values.has('--fg'), false);
  assert.equal(root.classList.contains('density-compact'), false);
  assert.equal(findByText(container, 'Übernehmen'), null);
  assert.deepEqual(calls.map(call => call.url.split('?')[0]), [THEME_API, `${THEME_API}/wish`]);
});

test('„Schriftart“ saves at once, can be undone, and a tried-on font comes off with „Abbrechen“', async () => {
  const worn = font => ({ ...look('#111111'), layout: { ...look('#111111').layout, font_class: `font-${font}` } });
  const trial = { ...worn('serif'), patch: { font: 'serif' }, action: null, summary: 'Serifen?' };
  const { container, root, calls, press, wish } = await panel({
    '/apply': saved({ ...worn('opendyslexic'), theme: { ...theme, font: 'opendyslexic' }, can_undo: true }),
    '/undo': saved(),
    '/wish': trial,
  });
  for (const label of ['Schriftart', 'Standard', 'Wie das Gerät', 'Mit Serifen', 'Schreibmaschine']) {
    assert.ok(allTexts(container).includes(label), label);
  }
  await press('Leseschrift (OpenDyslexic)');
  assert.deepEqual(calls.at(-1).body, { patch: { font: 'opendyslexic' } });
  assert.equal(root.className, 'font-opendyslexic');
  assert.equal(findByText(container, 'Leseschrift (OpenDyslexic)').attributes['aria-pressed'], 'true');
  await wish('mit Serifen');
  assert.equal(root.className, 'font-serif');
  await press('Abbrechen');
  assert.equal(root.className, 'font-opendyslexic');
  await press('Rückgängig');
  assert.equal(root.className, '');
});

test('closing the panel takes a preview off again, and „Übernehmen“ saves exactly the patch', async () => {
  const answer = { ...look('#222222'), patch: { mode: 'light' }, action: null, summary: 'Hell?' };
  const { values, calls, handle, press, wish, toasts } = await panel({
    '/wish': answer, '/apply': saved({ ...look('#333333'), can_undo: true }),
  });
  await wish('heller');
  handle.cancelPreview();
  assert.equal(values.get('--bg'), '#111111');
  await wish('heller');
  await press('Übernehmen');
  assert.deepEqual(calls.at(-1).body, { patch: { mode: 'light' } });
  assert.equal(values.get('--bg'), '#333333');
  assert.deepEqual(toasts, ['Übernommen.']);
});

test('undo and reset from the panel; a wish for „wie vorher“ saves only after the click', async () => {
  const { container, values, calls, press, wish } = await panel({
    '': saved({ can_undo: true }),
    '/wish': { ...look('#111111'), patch: {}, action: 'undo', summary: 'Wie vorher?' },
    '/undo': saved(look('#444444')),
    '/reset': saved({ ...look('#555555'), can_undo: true }),
  });
  await wish('wie vorher');
  assert.equal(calls.length, 2);
  await press('Übernehmen');
  assert.equal(values.get('--bg'), '#444444');
  assert.equal(findByText(container, 'Rückgängig').disabled, true);
  await press('Zurücksetzen');
  assert.equal(values.get('--bg'), '#555555');
  await press('Rückgängig');
  assert.deepEqual(calls.slice(2).map(call => call.url.split('?')[0].slice(THEME_API.length)),
    ['/undo', '/reset', '/undo']);
});

test('a hard to read colour offers the readable one', async () => {
  let refuse = true;
  const { container, calls, press } = await panel({
    get '/apply'() {
      return refuse ? [422, { detail: 'Schwer zu erkennen.', suggestion: '#abcdef' }] : saved();
    },
  });
  const picker = container.querySelector('.myai-theme-color');
  picker.value = '#000000';
  picker.listeners.change();
  await settle();
  assert.ok(findByText(container, 'Schwer zu erkennen.'));
  refuse = false;
  await press('Lesbare Farbe nehmen');
  assert.deepEqual(calls.at(-1).body, { patch: { accent: '#abcdef' } });
  assert.equal(findByText(container, 'Schwer zu erkennen.'), null);
});

test('the panel says when it cannot load and tries again', async () => {
  let offline = true;
  const { container, press } = await panel({
    get '' () {
      return offline ? new Error('offline') : saved();
    },
  });
  assert.ok(findByText(container, 'Das Aussehen kann gerade nicht geladen werden.'));
  offline = false;
  await press('Erneut versuchen');
  assert.ok(findByText(container, 'Vorschau zeigen'));
});

test('a light preview over a page without a saved look leaves no mark behind', async () => {
  const light = { css_vars: { '--bg': '#eeeeee' }, layout: { color_scheme: 'light', density_class: null, font_scale: 1 } };
  const { root, press, wish } = await panel({
    '': saved({ saved: false }), '/wish': { ...light, patch: { mode: 'light' }, action: null, summary: 'Hell?' },
  });
  root.dataset.myaiStudioTheme = 'dark';
  await wish('heller');
  assert.ok(root.classList.contains('light'));
  assert.equal(root.dataset.myaiStudioTheme, 'light');
  await press('Abbrechen');
  assert.equal(root.classList.contains('light'), false);
  assert.deepEqual(root.dataset, { myaiStudioTheme: 'dark' });
});

function storage() {
  const kept = new Map();
  globalThis.localStorage = { getItem: key => kept.get(key) ?? null, setItem: (key, value) => kept.set(key, value) };
}

const suggested = (over = {}) => [{ tool: 'suggest_theme', exit_code: 0,
  theme_preview: { ok: true, action: null, summary: 'Heller?', patch: { mode: 'light' }, can_undo: true, ...over } }];

function chat(answers) {
  const { root } = page();
  const { calls, fetchImpl } = server(answers);
  const wrap = new FakeElement('div');
  const press = async label => { findByText(wrap, label).click(); await settle(); };
  return { wrap, calls, press, given: { fetchImpl, root, prefersDark: true } };
}
const paths = calls => calls.map(call => call.url.split('?')[0].slice(THEME_API.length));

test('the chat card of a saved answer saves the patch, offers the way back and does not ask again', async () => {
  storage();
  const { wrap, calls, press, given } = chat({ '/apply': saved({ can_undo: true }), '/undo': saved() });
  assert.ok(mountThemeCards(wrap, suggested(), { ...given, messageId: 'a1' }));
  assert.equal(calls.length, 0);
  assert.equal(findByText(wrap, 'Rückgängig'), null);
  await press('Übernehmen');
  assert.deepEqual(calls[0].body, { patch: { mode: 'light' } });
  assert.ok(findByText(wrap, 'Übernommen.'));
  await press('Rückgängig');
  assert.deepEqual(paths(calls), ['/apply', '/undo']);
  assert.equal(mountThemeCards(new FakeElement('div'), suggested(), { ...given, messageId: 'a1' }), null);
});

test('the chat card: undo goes back, „Abbrechen“ saves nothing, a failure keeps the card', async () => {
  storage();
  const undo = chat({ '/undo': saved() });
  mountThemeCards(undo.wrap, suggested({ action: 'undo', patch: {} }), { ...undo.given, messageId: 'b1' });
  await undo.press('Übernehmen');
  assert.deepEqual(paths(undo.calls), ['/undo']);
  const cancel = chat({});
  mountThemeCards(cancel.wrap, suggested(), { ...cancel.given, messageId: 'b2' });
  await cancel.press('Abbrechen');
  assert.equal(cancel.calls.length, 0);
  assert.equal(findByText(cancel.wrap, 'Übernehmen'), null);
  const offline = chat({ '/apply': new Error('offline') });
  mountThemeCards(offline.wrap, suggested(), { ...offline.given, messageId: 'b3' });
  await offline.press('Übernehmen');
  assert.ok(findByText(offline.wrap, 'Keine Verbindung. Bitte versuch es gleich noch einmal.'));
  assert.ok(findByText(offline.wrap, 'Übernehmen'));
});

test('the saved answer takes over the live card with what was chosen; an older answer never does', async () => {
  storage();
  const { wrap, press, given } = chat({ '/apply': saved() });
  const live = mountThemeCards(wrap, suggested(), given);
  await press('Übernehmen');
  const older = mountThemeCards(new FakeElement('div'), suggested(), { ...given, messageId: 'c1' });
  assert.notEqual(older, live);
  const box = new FakeElement('div');
  assert.equal(mountThemeCards(box, suggested(), { ...given, messageId: 'c2', latest: true }), live);
  assert.ok(findByText(box, 'Übernommen.'));
  assert.equal(mountThemeCards(new FakeElement('div'), suggested(), { ...given, messageId: 'c2', latest: true }), null);
});

test('no chat card for other tools, failures or a wish that changes nothing', () => {
  storage();
  for (const events of [undefined, [{ ...suggested()[0], tool: 'manage_todos' }], [{ ...suggested()[0], exit_code: 1 }],
    suggested({ patch: {} })]) assert.equal(mountThemeCards(new FakeElement('div'), events, { messageId: 'd1' }), null);
});
