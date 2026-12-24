// Ein lesbarer Name für eine Modellkennung (O1, CH2): „google/gemini-2.5-flash“ → „Gemini 2.5 Flash“.
// Die Kennung selbst steht nur in der Modellauswahl und unter „Details“.

const UPPER = new Set(['gpt', 'glm', 'llm', 'vl', 'ai', 'r1', 'v2', 'v3', 'moe']);

export function modelDisplayName(id) {
  let name = String(id || '').trim().split('/').pop();
  if (!name) return '';
  name = name.replace(/:(free|beta|extended|thinking|nitro|floor)$/i, '')
    .replace(/\.gguf$/i, '')
    // Datumsstempel wie -20241022 oder -2024-08-06 und „-latest“ sagen dem Laien nichts.
    .replace(/[-_](\d{4}-\d{2}-\d{2}|\d{8}|latest)$/i, '');
  const words = name.split(/[-_\s]+/).filter(Boolean);
  const out = [];
  for (const word of words) {
    const lower = word.toLowerCase();
    const previous = out.at(-1);
    // „3-5“ wird „3.5“, wie Anbieter ihre Versionen schreiben.
    if (/^\d+$/.test(word) && previous && /^\d+$/.test(previous)) { out[out.length - 1] = `${previous}.${word}`; continue; }
    if (UPPER.has(lower)) out.push(lower.toUpperCase());
    else if (/^\d+(\.\d+)?[bkm]$/i.test(word)) out.push(word.toUpperCase());
    else if (/^[a-z]/.test(word)) out.push(word[0].toUpperCase() + word.slice(1));
    else out.push(word);
  }
  // „GPT 4o“ schreibt man „GPT-4o“.
  if (out[0] === 'GPT' && /^\d/.test(out[1] || '')) out.splice(0, 2, `GPT-${out[1]}`);
  return out.join(' ');
}

// „Antwortet mit“ einer Persönlichkeit (PE4, W1): die Liste im Gehirn unter „Persönlichkeit“.
// Ein gespeichertes Modell, das gerade nicht bereit ist, bleibt als eigene Wahl stehen, damit nichts still verloren geht.
export function personaModelChoices(providers, stored = '') {
  const list = Array.isArray(providers) ? providers.filter(item => item && typeof item.provider === 'string') : [];
  const ready = list.filter(item => item.chat_ready);
  const choices = [{value: '', label: 'dem Modell des Chats', title: ''}, ...ready.map(item => ({
    value: item.provider, label: `${item.label || item.provider}${item.model ? ' · ' + modelDisplayName(item.model) : ''}`,
    title: item.model || '',
  }))];
  if (stored && !ready.some(item => item.provider === stored)) {
    const known = list.find(item => item.provider === stored);
    choices.push({value: stored, label: `${known?.label || stored} – gerade nicht bereit`, title: known?.model || ''});
  }
  return choices;
}
