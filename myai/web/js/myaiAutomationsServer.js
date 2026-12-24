// Automationen: what the server says and does: calls, quiet reads, running and stopping, and the choices
// (models, personalities, ways of working) the form offers.
import { wayTitle } from './myaiSkillCards.js?v=20261223v51';
import { API, detail, skillTitles, when } from './myaiAutomationsBasics.js?v=20261223v51';

export function createServer(fetchImpl) {
  async function call(path, options = {}) {
    let message = '';
    try {
      const response = await fetchImpl(API + path, options);
      const result = response.ok ? await response.json().catch(() => ({})) : {};
      if (!response.ok) message = await detail(response);
      return {ok: response.ok, status: response.status, message, result};
    } catch {
      return {ok: false, status: 0, message: 'Das ging nicht.', result: {}};
    }
  }

  async function quietJson(url, fallback) {
    try {
      const response = await fetchImpl(url);
      return response.ok ? await response.json() : fallback;
    } catch {
      return fallback;
    }
  }

  async function runNow(item) {
    const result = await call(`/${encodeURIComponent(item.id)}/run`, {method: 'POST'});
    if (!result.ok) return result.message;
    const where = item.output && item.output !== 'chat' ? 'in seinem Dokument' : 'in seinem Chat';
    const later = item.repeat === 'once' && item.active && item.next_run ? ` Der geplante Lauf am ${when(item.next_run)} bleibt.` : '';
    return `„${item.title}“ läuft. Das Ergebnis erscheint gleich ${where}.${later}`;
  }

  // „Prüfen (ohne zu starten)“: for the plan in the form, or for a saved automation by its id.
  const checkForm = plan => call('/preview-run', {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(plan)});
  const checkSaved = item => call(`/${encodeURIComponent(item.id)}/preview-run`, {method: 'POST'});

  // The newest runs of an automation for „Verlauf“; null when they did not load.
  const runsOf = async item => (await quietJson(`${API}/${encodeURIComponent(item.id)}/runs`, null))?.runs || null;
  // One click changes a saved automation the same way as its form does.
  const savePlan = (id, plan) => call(`/${encodeURIComponent(id)}`, {method: 'PUT',
    headers: {'Content-Type': 'application/json'}, body: JSON.stringify(plan)});

  async function stopRun(item) {
    const result = await call(`/${encodeURIComponent(item.id)}/stop`, {method: 'POST'});
    if (!result.ok) return result.message;
    const next = result.result.next_run ? ` Nächster Lauf: ${when(result.result.next_run)}.` : '';
    return result.result.stopped_run ? `„${item.title}“ ist gestoppt.${next}` : `„${item.title}“ war schon fertig.`;
  }

  return {call, quietJson, runNow, stopRun, checkForm, checkSaved, runsOf, savePlan};
}

export function createChoices(quietJson) {
  const data = {providers: [], templates: [], styles: {}, skills: [], allProviders: [], mailboxes: []};

  async function load() {
    const [providers, persona, skills, mail] = await Promise.all([
      quietJson('/api/myai/assistant/providers', null), quietJson('/api/myai/assistant/persona', null), quietJson('/api/skills', null),
      quietJson('/api/myai/mail/accounts', null)]);
    // Only mailboxes that are connected now can be chosen (B14).
    if (Array.isArray(mail?.accounts)) data.mailboxes = mail.accounts.filter(box => box && typeof box.id === 'string');
    // What did not load keeps its last known state: a model never reads „fehlt“ because of the connection.
    const named = value => value && typeof value === 'object' ? value : {};
    if (providers) {
      data.allProviders = providers.providers || [];
      data.providers = data.allProviders.filter(item => item.chat_ready);
    }
    if (persona) {
      data.templates = (persona.templates || []).filter(item => item && typeof item.id === 'string' && item.name);
      data.styles = named(persona.styles);
    }
    if (skills) {
      const published = (skills.skills || []).filter(skill => skill?.status === 'published' && typeof skill.name === 'string' && skill.name);
      skillTitles.clear();
      for (const skill of published) skillTitles.set(skill.name, wayTitle(skill));
      data.skills = published.map(skill => skill.name);
    }
  }

  return {data, load};
}
