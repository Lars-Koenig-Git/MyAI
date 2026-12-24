// Weitere Stimmen: which voice says a piece; a voice not loaded here is never asked for.
import test from 'node:test';
import assert from 'node:assert/strict';
import { label, recognitionMode, refreshRecognition, refreshVoices, voiceFor } from '../myai/web/js/myaiVoiceChoice.js';

const voices = (installed, choice) => ({ok: true, json: async () => ({available: true, choice, voices: [
  {id: 'thorsten', name: 'Thorsten', language: 'de', description: 'Männlich, Deutsch (eingebaut)', builtin: true, installed: true, bytes: 0},
  {id: 'kerstin', name: 'Kerstin', language: 'de', description: 'Weiblich, Deutsch', installed: installed.includes('kerstin'), bytes: 63227831},
  {id: 'linda', name: 'Linda', language: 'en', description: 'Weiblich, Englisch (für englische Antworten)', installed: installed.includes('linda'), bytes: 63536868},
]})});

test('Thorsten speaks until a voice is loaded and chosen', async () => {
  assert.equal(voiceFor('de'), 'thorsten', 'nothing known yet');
  await refreshVoices(async () => voices([], {de: 'kerstin', en: 'linda', personas: {'user-anna': 'kerstin'}}));
  assert.equal(voiceFor('de'), 'thorsten');
  assert.equal(voiceFor('en'), 'thorsten');
  assert.equal(voiceFor('de', 'user-anna'), 'thorsten');
});

test('English answers take the English voice, a personality its own, else the chosen German one', async () => {
  await refreshVoices(async () => voices(['kerstin', 'linda'], {de: 'thorsten', en: 'linda', personas: {'user-anna': 'kerstin'}}));
  assert.equal(voiceFor('de'), 'thorsten');
  assert.equal(voiceFor('en'), 'linda');
  assert.equal(voiceFor('de', 'user-anna'), 'kerstin');
  assert.equal(voiceFor('en', 'user-anna'), 'linda', 'English stays English, also for a personality');
  assert.equal(voiceFor('de', 'user-bob'), 'thorsten');
  await refreshVoices(async () => voices(['kerstin'], {de: 'kerstin', en: null, personas: {}}));
  assert.equal(voiceFor('en'), 'kerstin', 'without an English voice the German one reads');
});

test('a failed list keeps the last known voices and the labels stay short', async () => {
  await refreshVoices(async () => voices(['kerstin'], {de: 'kerstin', en: null, personas: {}}));
  await refreshVoices(async () => ({ok: false}));
  await refreshVoices(async () => { throw new Error('offline'); });
  assert.equal(voiceFor('de'), 'kerstin');
  assert.equal(label({name: 'Linda', description: 'Weiblich, Englisch (für englische Antworten)', bytes: 63536868}),
    'Linda (weiblich) – laden');
  assert.equal(label({name: 'Thorsten', description: 'Männlich, Deutsch (eingebaut)', builtin: true, bytes: 0}),
    'Thorsten (männlich)');
});

test('recognition stays local unless a Mistral key exists and Mistral was chosen', async () => {
  assert.equal(recognitionMode(), 'local');
  await refreshRecognition(async () => ({ok: true, json: async () => ({mode: 'mistral', mistral_available: false})}));
  assert.equal(recognitionMode(), 'local', 'never mistral without a key');
  await refreshRecognition(async () => ({ok: true, json: async () => ({mode: 'local', mistral_available: true})}));
  assert.equal(recognitionMode(), 'local', 'default stays local even with a key');
  await refreshRecognition(async () => ({ok: true, json: async () => ({mode: 'mistral', mistral_available: true})}));
  assert.equal(recognitionMode(), 'mistral');
  await refreshRecognition(async () => { throw new Error('offline'); });
  assert.equal(recognitionMode(), 'mistral', 'failed status keeps last known choice');
});
