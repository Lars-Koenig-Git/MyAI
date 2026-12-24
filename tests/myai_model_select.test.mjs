import assert from 'node:assert/strict';
import test from 'node:test';

globalThis.Option = class { constructor(text, value) { this.textContent = text; this.value = value; this.dataset = {}; } };
const {modelOption, modelsOf} = await import('../myai/web/js/myaiModelSelect.js');
const {learnChoices} = await import('../myai/web/js/myaiLearn.js');

const together = {provider: 'together', label: 'Together AI', base_url: 'https://t', configured: true, requires_api_key: true, model: 'zai-org/GLM-5.3',
  models: ['zai-org/GLM-5.3', 'moonshotai/Kimi-K3', 'deepseek-ai/DeepSeek-V4.1-Flash-1017', 'black-forest-labs/FLUX.2-dev',
    'BAAI/bge-large-en', 'openai/whisper-large-v3', 'Qwen/Qwen-Image']};

test('every model that writes can be chosen, the tested one first', () => {
  assert.deepEqual(modelsOf(together), ['deepseek-ai/DeepSeek-V4.1-Flash-1017', 'zai-org/GLM-5.3', 'moonshotai/Kimi-K3']);
  assert.deepEqual(modelsOf(together, {images: true}).sort(), ['Qwen/Qwen-Image', 'black-forest-labs/FLUX.2-dev']);
  assert.equal(modelOption('1', 'deepseek-ai/DeepSeek-V4.1-Flash-1017').textContent, 'DeepSeek V4.1 Flash 1017 – empfohlen');
  assert.equal(modelOption('1', 'zai-org/GLM-5.3', ' (Together AI)').textContent, 'GLM 5.3 (Together AI)');
});

test('„Automatisch lernen“ offers all models of every connected provider, the chat model first', () => {
  const others = [{provider: 'phone', label: 'Auf diesem Handy', base_url: 'p', configured: true, text_only: true, model: 'klein', models: []},
    {provider: 'openai', label: 'OpenAI', base_url: 'o', configured: false, has_saved_key: false, model: null, models: ['gpt-5']}];
  const choices = learnChoices([together, ...others], {provider: 'together', model: 'moonshotai/Kimi-K3', base_url: 'https://t'});
  assert.deepEqual(choices.map(choice => choice.model), ['moonshotai/Kimi-K3', 'deepseek-ai/DeepSeek-V4.1-Flash-1017', 'zai-org/GLM-5.3']);
});
