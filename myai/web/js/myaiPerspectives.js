// Perspektiven (B1): one question to two or three of the person's models,
// answers side by side. The person ticks the models; nothing is saved.

import { modelDisplayName } from './myaiModelName.js?v=20261210v11';

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined && text !== null && text !== '') node.textContent = String(text);
  if (className) node.className = className;
  return node;
}

export const MAX_QUESTION_CHARS = 4000;

// L1b: the phone model answers only in the chat itself.
export function perspectivesReady(models = []) {
  return models.filter(item => item.chat_ready && !item.text_only);
}

export function showPerspectives(history, question, models, {fetchImpl = (...args) => fetch(...args), onDone, onSetup} = {}) {
  const panel = element('section', undefined, 'myai-chat-card myai-perspectives');
  panel.append(element('strong', 'Perspektiven'), element('p', question, 'myai-perspectives-question'));
  const ready = perspectivesReady(models);
  if (ready.length < 2) {
    const hint = element('p', 'Für einen Vergleich brauchst du mindestens zwei eingerichtete Modelle. '
      + 'Weitere richtest du hier oder unter Einstellungen → Modelle → „KI verbinden“ ein.', 'myai-perspectives-setup');
    if (onSetup) {
      const setup = element('button', 'Modell hinzufügen');
      setup.type = 'button';
      setup.addEventListener('click', () => onSetup());
      hint.append(' ', setup);
    }
    panel.append(hint);
    // Once models change, the outdated hint goes; asking again compares.
    window.addEventListener('myai:model-configuration-changed',
      () => hint.replaceChildren('Die Modelle wurden geändert. Stell die Frage noch einmal.'), {once: true});
    history.append(panel);
    onDone?.();
    return panel;
  }
  const picker = element('fieldset', undefined, 'myai-perspectives-picker');
  picker.append(element('legend', 'Welche Modelle sollen antworten? (zwei oder drei)'));
  for (const item of ready) {
    const label = element('label');
    const box = element('input');
    box.type = 'checkbox';
    box.value = item.provider;
    box.checked = false;
    label.append(box, ` ${item.model ? `${modelDisplayName(item.model)} (${item.label})` : item.label}`);
    picker.append(label);
  }
  const start = element('button', 'Vergleichen');
  start.type = 'button';
  const status = element('p', undefined, 'myai-perspectives-status');
  status.setAttribute('role', 'status');
  const columns = element('div', undefined, 'myai-perspectives-columns');
  panel.append(picker, start, status, columns,
    element('small', 'Jedes gewählte Modell bekommt nur diese Frage, ohne Verlauf und Erinnerungen. Der Vergleich wird nicht gespeichert.'));
  history.append(panel);
  panel.scrollIntoView?.({block: 'nearest'});

  start.addEventListener('click', async () => {
    const chosen = [...picker.querySelectorAll('input:checked')].map(box => box.value);
    if (chosen.length < 2 || chosen.length > 3) {
      status.textContent = 'Bitte zwei oder drei Modelle wählen.';
      return;
    }
    start.disabled = true;
    picker.disabled = true;
    status.textContent = 'Die Modelle antworten …';
    columns.replaceChildren(...chosen.map(provider => {
      const item = ready.find(model => model.provider === provider);
      const column = element('article', undefined, 'myai-perspectives-answer');
      column.dataset.provider = provider;
      column.append(element('h4', item.model ? `${modelDisplayName(item.model)} (${item.label})` : item.label), element('p', 'denkt nach …', 'myai-perspectives-text'));
      return column;
    }));
    try {
      const response = await fetchImpl('/api/myai/assistant/perspectives', {method: 'POST', headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({message: question, providers: chosen, timezone: Intl.DateTimeFormat().resolvedOptions().timeZone || 'Europe/Berlin'})});
      const result = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(typeof result.detail === 'string' ? result.detail : 'Der Vergleich ging gerade nicht.');
      for (const answer of result.answers || []) {
        const column = columns.querySelector(`[data-provider="${CSS.escape(answer.provider)}"]`);
        if (!column) continue;
        const text = column.querySelector('.myai-perspectives-text');
        text.textContent = answer.text || answer.error || '';
        text.classList.toggle('is-error', !answer.text);
        if (answer.text) {
          const copy = element('button', 'Antwort kopieren');
          copy.type = 'button';
          copy.addEventListener('click', async () => {
            try { await navigator.clipboard.writeText(answer.text); copy.textContent = 'Kopiert'; }
            catch { copy.textContent = 'Kopieren ging nicht'; }
          });
          column.append(copy);
        }
      }
      status.textContent = '';
    } catch (error) {
      status.textContent = error.message;
      start.disabled = false;
      picker.disabled = false;
    } finally {
      onDone?.();
    }
  });
  return panel;
}
