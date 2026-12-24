import assert from 'node:assert/strict';
import test from 'node:test';
import {modelDisplayName, personaModelChoices} from '../myai/web/js/myaiModelName.js';

test('a model id becomes a readable name without vendor, dates or technical suffixes', () => {
  const cases = {
    'google/gemini-synthetic-flash': 'Gemini Synthetic Flash',
    'google/gemini-2.5-flash': 'Gemini 2.5 Flash',
    'openai/gpt-4o-mini': 'GPT-4o Mini',
    'example/writer-3-5-large-20241022': 'Writer 3.5 Large',
    'meta-llama/llama-3.1-8b-instruct:free': 'Llama 3.1 8B Instruct',
    'deepseek/deepseek-r1': 'Deepseek R1',
    'mistral-large-latest': 'Mistral Large',
    'synthetic-model': 'Synthetic Model',
    'qwen2.5:7b': 'Qwen2.5:7b',
  };
  for (const [id, name] of Object.entries(cases)) assert.equal(modelDisplayName(id), name, id);
  assert.equal(modelDisplayName(''), '');
  assert.equal(modelDisplayName(null), '');
});

test('„Antwortet mit“ keeps a stored model that is not ready right now (W1)', () => {
  const providers = [
    {provider: 'openrouter', label: 'OpenRouter', model: 'google/gemini-synthetic-flash', chat_ready: true},
    {provider: 'phone', label: 'Auf dem Handy', model: 'synthetic-local', chat_ready: true, text_only: true},
    {provider: 'anthropic', label: 'Anthropic', model: 'synthetic-writer', chat_ready: false},
  ];
  const ready = personaModelChoices(providers, '');
  assert.deepEqual(ready.map(choice => choice.value), ['', 'openrouter', 'phone'], 'the same list as the settings, phone model included');
  assert.equal(ready[1].label, 'OpenRouter · Gemini Synthetic Flash');
  assert.equal(ready[1].title, 'google/gemini-synthetic-flash');
  const kept = personaModelChoices(providers, 'anthropic');
  assert.deepEqual(kept.at(-1), {value: 'anthropic', label: 'Anthropic – gerade nicht bereit', title: 'synthetic-writer'});
  assert.equal(personaModelChoices(providers, 'gone').at(-1).label, 'gone – gerade nicht bereit');
  assert.equal(personaModelChoices(providers, 'openrouter').length, 3, 'a ready stored model is not listed twice');
});
