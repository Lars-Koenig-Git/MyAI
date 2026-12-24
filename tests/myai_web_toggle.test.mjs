import test from 'node:test';
import assert from 'node:assert/strict';

class MemoryStorage {
  constructor(initial = {}) { this.data = new Map(Object.entries(initial)); }
  getItem(key) { return this.data.get(key) ?? null; }
  setItem(key, value) { this.data.set(key, String(value)); }
}
const key = 'odysseus-toggles';
let sequence = 0;
async function load() {
  return import(`../myai/web/js/myaiWebToggle.js?test=${++sequence}`);
}
function controls() {
  const listeners = {};
  const chk = {checked: false, addEventListener(type, fn) { listeners[type] = fn; }, change(value) { this.checked = value; listeners.change(); }};
  const attrs = {};
  const classes = new Set();
  const btn = {classList: {toggle(name, on) { if (on) classes.add(name); else classes.delete(name); }}, setAttribute(name, value) { attrs[name] = value; }};
  return {chk, btn, attrs, classes};
}
function assertVisible(c, value) {
  assert.equal(c.chk.checked, value);
  assert.equal(c.classes.has('active'), value);
  assert.equal(c.attrs['aria-pressed'], String(value));
}

test('legacy session value migrates once, then canonical value wins', async () => {
  globalThis.localStorage = new MemoryStorage({[key]: JSON.stringify({mode: 'chat', web_chat: true})});
  globalThis.sessionStorage = new MemoryStorage({'myai-web-enabled': 'false'});
  const first = await load();
  assert.equal(first.getWebEnabled(), false);
  assert.deepEqual(JSON.parse(localStorage.getItem(key)), {mode: 'chat', web_chat: true, web: false});
  sessionStorage.setItem('myai-web-enabled', 'true');
  const reload = await load();
  assert.equal(reload.getWebEnabled(), false);
});

test('off survives mode changes and reload; checkbox changes update all views', async () => {
  globalThis.localStorage = new MemoryStorage();
  globalThis.sessionStorage = new MemoryStorage();
  const toggle = await load();
  const c = controls();
  toggle.bindWebToggle(c.chk, c.btn);
  assertVisible(c, true);
  c.chk.change(false);
  assertVisible(c, false);
  const state = JSON.parse(localStorage.getItem(key)); state.mode = 'agent'; localStorage.setItem(key, JSON.stringify(state));
  toggle.syncWebToggle();
  assertVisible(c, false);
  const reload = await load();
  const restored = controls(); reload.bindWebToggle(restored.chk, restored.btn);
  assert.equal(reload.getWebEnabled(), false);
  assertVisible(restored, false);
  reload.setWebEnabled(true);
  assertVisible(restored, true);
  reload.setWebEnabled(false);
  assertVisible(restored, false);
});

test('storage failure keeps current state in memory', async () => {
  globalThis.localStorage = {getItem() { throw Error('unavailable'); }, setItem() { throw Error('unavailable'); }};
  globalThis.sessionStorage = {getItem() { throw Error('unavailable'); }};
  const toggle = await load();
  const c = controls(); toggle.bindWebToggle(c.chk, c.btn);
  toggle.setWebEnabled(false);
  assert.equal(toggle.getWebEnabled(), false);
  assertVisible(c, false);
});

test('an existing tab observes a later opt-out saved by a different tab', async () => {
  globalThis.localStorage = new MemoryStorage();
  globalThis.sessionStorage = new MemoryStorage();
  const original = await load();
  const other = await load();
  assert.equal(original.getWebEnabled(), true);
  other.setWebEnabled(false);
  assert.equal(original.getWebEnabled(), false);
});
