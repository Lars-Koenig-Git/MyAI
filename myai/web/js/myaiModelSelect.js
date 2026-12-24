// Alle Modelle eines Anbieters zum Auswählen. Das eine, mit
// dem MyAI getestet ist, heißt „empfohlen“ und steht oben; für andere verspricht MyAI nichts, hindert aber niemanden.

import { modelDisplayName } from './myaiModelName.js?v=20261210v11';

export const MODEL_NOTE = '„Empfohlen“: Damit haben wir MyAI getestet. Du kannst jedes andere nehmen; '
  + 'wir können nur nicht versprechen, dass damit alles klappt.';
const TOGETHER_TESTED = 'deepseek-ai/DeepSeek-V4.1-Flash-1017';
const TESTED = /(?:^|\/)deepseek-v4\.1-flash/i;
const IMAGES = /(?:^|\/)(?:gpt-image|chatgpt-image|dall-e|hidream|qwen-image|z-image|flux|stable-diffusion|sdxl|boogu|krea-2|imagen)|(?:^|\/)gpt-.*-image/i;
const NO_TEXT = /embed|rerank|whisper|moderation|transcribe|(?:^|[/_-])(?:tts|bge|veo|sora|kokoro|orpheus)(?:$|[\d_-])/i;

export const isRecommended = model => TESTED.test(model);

/** Die Modelle eines Anbieters zum Schreiben (oder für Bilder), das empfohlene zuerst, dann nach Namen. */
export function modelsOf(record, {images = false, hints = []} = {}) {
  const known = !images && record?.provider === 'together' ? [TOGETHER_TESTED] : [];
  const all = new Set([...hints, ...known, record?.model, ...(record?.models || [])].filter(Boolean));
  return [...all].filter(model => images ? IMAGES.test(model) : !IMAGES.test(model) && !NO_TEXT.test(model))
    .sort((one, other) => isRecommended(other) - isRecommended(one)
      || modelDisplayName(one).localeCompare(modelDisplayName(other), 'de', {numeric: true}));
}

export function modelOption(value, model, after = '') {
  const option = new Option(`${modelDisplayName(model)}${after}${isRecommended(model) ? ' – empfohlen' : ''}`, value);
  option.title = model;
  option.dataset.myaiUserContent = '';  // a name, not a word of the interface
  return option;
}
