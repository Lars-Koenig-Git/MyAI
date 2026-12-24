// Saved work is shown inside the conversation that owns it. It uses the
// assistant's existing model, permission checks, and run endpoint.
export function initAgentWork({mount, getState, openSession}) {
  const base = '/api/myai/assistant/work';
  const records = new Map(), runs = new Map(), drafts = new Map();
  const activeIds = new Set();
  let activeSessionId = null, viewVersion = 0, timer = null, refreshPending = null;

  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  const button = (text, handler, className) => {
    const node = el('button', text, className);
    node.type = 'button';
    node.addEventListener('click', () => { Promise.resolve().then(handler).catch(showError); });
    return node;
  };
  const idPath = id => `${base}/${encodeURIComponent(id)}`;
  const statuses = {queued:'Startet gleich', running:'Arbeitet', working:'Arbeitet', needs_you:'Wartet auf dich', failed:'Nicht geklappt', partial:'Noch nicht fertig', paused:'Angehalten', held:'Angehalten („Alle anhalten“)', done:'Erledigt', cancelled:'Gestoppt'};
  const showError = error => {
    if (!mount || !activeSessionId) return;
    mount.hidden = false;
    let message = mount.querySelector?.('[data-agent-work-error]');
    if (!message) { message = el('p', null, 'myai-agent-work-error'); message.dataset.agentWorkError = 'true'; mount.append(message); }
    message.textContent = error?.message || 'Die Anfrage ist fehlgeschlagen.';
  };
  const json = async response => {
    if (!response.ok) {
      if (response.status === 401) throw new Error('Bitte melde dich an, um Aufträge zu verwenden.');
      let detail; try { detail = (await response.json()).detail; } catch (_) {}
      throw new Error(typeof detail === 'string' ? detail : `Anfrage fehlgeschlagen (HTTP ${response.status}).`);
    }
    return response.json();
  };
  const post = (url, body, signal) => fetch(url, {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(body), ...(signal ? {signal} : {})});
  function owns(item, sessionId = activeSessionId) {
    return !!sessionId && (item?.parent_session_id === sessionId || item?.session_id === sessionId);
  }
  function accept(item) {
    if (!item || typeof item.id !== 'string' || !Number.isFinite(item.revision)) return false;
    const old = records.get(item.id);
    if (old && old.revision > item.revision) return false;
    if (old && old.revision === item.revision && typeof old.updated_at === 'string' && typeof item.updated_at === 'string' && old.updated_at > item.updated_at) return false;
    if (old && JSON.stringify(old) === JSON.stringify(item)) return false;
    records.set(item.id, item);
    return true;
  }
  function bounded(value, limit = 1400) {
    if (typeof value !== 'string' || !value.trim()) return '';
    const text = value.trim();
    return text.length > limit ? `${text.slice(0, limit).trimEnd()}…` : text;
  }
  function schedule() {
    clearTimeout(timer); timer = null;
    if (!activeSessionId || document.visibilityState === 'hidden') return;
    const pending = [...activeIds].some(id => {
      const item = records.get(id);
      return item?.state === 'open' && ['queued','running','working'].includes(item.turn_status || item.status);
    });
    if (pending) timer = setTimeout(() => { refresh().catch(showError); }, 5000);
  }
  // "- [x] Schritt" lines become a real checklist; other lines stay items.
  function checklist(plan) {
    const list = el('ul', null, 'myai-agent-work-plan');
    for (const line of plan.split('\n')) {
      const match = line.match(/^\s*(?:[-*]\s*)?(?:\[([ xX])\]\s*)?(.*\S)\s*$/);
      if (!match) continue;
      const done = /x/i.test(match[1] || '');
      const item = el('li', null, match[1] === undefined ? 'myai-agent-work-step' : done ? 'myai-agent-work-step done' : 'myai-agent-work-step open');
      if (match[1] !== undefined) {
        const mark = el('span', done ? '\u2713' : '', 'myai-agent-work-check');
        mark.setAttribute('aria-hidden', 'true');
        item.append(mark);
        item.setAttribute('aria-label', `${done ? 'Erledigt' : 'Offen'}: ${match[2]}`);
      }
      item.append(el('span', match[2]));
      list.append(item);
    }
    return list;
  }
  function render() {
    if (!mount) return;
    const cards = [];
    for (const id of activeIds) {
      const item = records.get(id); if (!item) continue;
      const card = el('article', null, 'myai-agent-work-card');
      card.dataset.workId = id;
      card.append(el('h3', item.title || item.goal || 'Auftrag'));
      // The buttons stand side by side at the end: one main step, the others quiet.
      const actions = el('div', null, 'myai-agent-work-actions');
      // While a card of the job waits for a click, the job is not finished for the person.
      const statusText = item.waiting_card && item.state !== 'cancelled' ? statuses.needs_you
        : statuses[item.status] || statuses[item.turn_status] || item.status || item.turn_status || 'Unbekannt';
      const status = el('p', `Status: ${statusText}`, 'myai-agent-work-status');
      status.dataset.status = item.status || item.turn_status || '';
      card.append(status);

      const question = item.question && typeof item.question === 'object' ? item.question : null;
      const questionText = bounded(question?.question, 1400);
      const run = runs.get(id);
      // What the person has to do comes first: question, choices and answer.
      if (questionText) card.append(el('h4', 'Frage'), el('p', questionText, 'myai-agent-work-question'));
      // A job given in a chat goes on in the background, with or without this window.
      const own = item.from_chat && item.state === 'open' && !item.uncertain_action;
      if (item.state === 'open' && !item.uncertain_action && !run && ['waiting','interrupted','failed'].includes(item.turn_status)) {
        const answer = el('textarea');
        answer.value = drafts.get(id) || '';
        answer.setAttribute('aria-label', questionText ? 'Antwort auf die Frage' : 'Weiterarbeit beschreiben');
        answer.addEventListener('input', () => drafts.set(id, answer.value));
        if (questionText && Array.isArray(question?.options)) {
          const options = el('div', null, 'myai-agent-work-options');
          for (const option of question.options.slice(0, 12)) {
            if (!option || typeof option.label !== 'string') continue;
            const choice = button(option.description ? `${option.label} – ${option.description}` : option.label, () => {
              answer.value = option.label; drafts.set(id, option.label); answer.focus?.();
            });
            options.append(choice);
          }
          if (options.children.length) card.append(options);
        }
        const label = el('label', questionText ? 'Antwort' : 'Weiterarbeit'); label.append(answer);
        card.append(label);
        actions.append(button(item.turn_status === 'waiting' ? 'Fortsetzen' : 'Weiterarbeiten', () => own ? goOn(id, answer.value) : start(id, answer.value), 'myai-agent-work-resume'));
      }
      if (own && item.capped) {
        card.append(el('p', item.now, 'myai-agent-work-reason'));
        actions.append(button('Grenze ändern', openLimit, 'myai-agent-work-limit'));
      }
      if (own && ['partial','paused','held'].includes(item.turn_status)) {
        actions.prepend(button('Weiter', () => goOn(id, ''), 'myai-agent-work-resume'));
      }
      if (own && ['queued','running'].includes(item.turn_status)) {
        const steer = el('textarea');
        steer.value = drafts.get(id) || '';
        steer.setAttribute('aria-label', 'Etwas dazu sagen');
        steer.addEventListener('input', () => drafts.set(id, steer.value));
        const label = el('label', 'Etwas dazu sagen'); label.append(steer);
        card.append(label);
        actions.append(button('Schicken', () => goOn(id, steer.value), 'myai-agent-work-steer'),
          button('Anhalten', () => halt(id), 'myai-agent-work-pause'));
      }

      const plan = bounded(item.plan, 1400);
      if (plan) card.append(el('h4', 'Plan'), checklist(plan));
      const now = bounded(item.now, 1400);
      if (now && item.state === 'open' && !item.capped && !['partial', 'paused', 'held', 'failed', 'interrupted'].includes(item.turn_status)) card.append(el('h4', 'Gerade'), el('p', now, 'myai-agent-work-progress'));
      // A result only counts once the work is done; a question is not a result.
      const result = typeof item.result === 'string' ? item.result.trim() : '';
      // In the job's own chat a finished answer stands right above; it is shown once.
      const shownAbove = item.session_id === activeSessionId && (item.state === 'done' || item.turn_status === 'partial');
      if (result && result !== questionText && !shownAbove) {
        card.append(el('h4', item.status === 'done' ? 'Ergebnis' : 'Zwischenstand'), el('p', result, 'myai-agent-work-result'));
      }
      if (run?.preview) card.append(el('h4', 'Aktuelle Antwort'), el('p', bounded(run.preview, 4000)));
      if (item.uncertain_action && item.state === 'open') {
        card.append(el('p', 'Unklar, ob die letzte Aktion schon ausgeführt wurde. Prüfe zuerst das Ziel. „Weiter“ wiederholt sie nicht.', 'myai-agent-work-warning'));
        if (!run) actions.prepend(button('Weiter', () => goAnyway(id), 'myai-agent-work-resume'));
      }

      if (item.state === 'open') {
        if (!item.from_chat && !item.uncertain_action && !run && item.turn_status === 'queued') {
          actions.append(button('Auftrag starten', () => start(id, item.goal || '', true), 'myai-agent-work-start'));
        }
        actions.append(button('Auftrag stoppen', () => stop(id), 'myai-agent-work-stop'));
      }
      if (openSession && item.session_id && item.session_id !== activeSessionId) {
        actions.append(button('Gespräch öffnen', () => openSession(item.session_id), 'myai-agent-work-open-session'));
      }
      if (actions.children.length) card.append(actions);
      cards.push(card);
    }
    mount.replaceChildren(...cards);
    mount.hidden = !cards.length;
    schedule();
  }
  async function show(sessionId) {
    const id = typeof sessionId === 'string' ? sessionId.trim() : '';
    if (activeSessionId === (id || null)) return;
    activeSessionId = id || null;
    const version = ++viewVersion;
    activeIds.clear(); clearTimeout(timer); timer = null;
    render();
    if (!activeSessionId) return;
    try { await refresh(version); }
    catch (error) { if (version === viewVersion) showError(error); }
  }
  async function refresh(expectedVersion = viewVersion) {
    if (!activeSessionId || expectedVersion !== viewVersion) return;
    if (refreshPending?.version === viewVersion) return refreshPending.promise;
    const sessionId = activeSessionId, version = viewVersion;
    const snapshot = new Map([...activeIds].map(id => [id, records.get(id)]));
    const promise = (async () => {
      const data = await json(await fetch(`/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/work`));
      if (version !== viewVersion || sessionId !== activeSessionId) return;
      const present = new Set();
      for (const item of data.items || []) {
        if (!item || typeof item.id !== 'string' || !owns(item, sessionId)) continue;
        present.add(item.id); activeIds.add(item.id); accept(item);
      }
      for (const [id, before] of snapshot) {
        if (!present.has(id) && !runs.has(id) && records.get(id) === before) activeIds.delete(id);
      }
      render();
    })().finally(() => { if (refreshPending?.version === version) refreshPending = null; });
    refreshPending = {version, promise};
    return promise;
  }
  function update(item) {
    if (!owns(item)) return false;
    const changed = accept(item), wasActive = activeIds.has(item.id);
    activeIds.add(item.id);
    if (changed || !wasActive) render();
    return changed || !wasActive;
  }
  async function refreshOne(id) {
    const item = await json(await fetch(idPath(id)));
    if (owns(item)) { accept(item); activeIds.add(item.id); render(); }
    return item;
  }
  async function stop(id) {
    const item = records.get(id); if (!item || item.state !== 'open') return;
    const response = await post(`${idPath(id)}/stop`, {expected_revision:item.revision});
    if (response.status === 409) { await refreshOne(id); throw new Error('Der Auftrag hat sich geändert. Bitte prüfe den aktuellen Stand.'); }
    const stopped = await json(response); accept(stopped);
    const run = runs.get(id); if (run) { runs.delete(id); run.controller.abort(); }
    render();
  }
  async function consume(response, run, id) {
    if (!response.body) throw new Error('Keine Antwort vom Auftrag erhalten.');
    const reader = response.body.getReader(), decoder = new TextDecoder();
    let buffer = '', eventLines = [], received = false;
    function event() {
      if (!eventLines.length) return;
      const payload = eventLines.join('\n'); eventLines = [];
      if (payload === '[DONE]') return;
      let data; try { data = JSON.parse(payload); } catch (_) { throw new Error('Ungültige Antwort vom Auftrag erhalten.'); }
      if (runs.get(id) !== run || records.get(id)?.state !== 'open' || records.get(id)?.revision > run.revision) return;
      received = true;
      if (data.type === 'work_state') {
        const dto = data.data || data.work || (typeof data.state === 'object' ? data.state : null);
        if (dto && owns(dto) && accept(dto)) { run.revision = dto.revision; run.preview = ''; activeIds.add(id); render(); }
      } else if (typeof data.delta === 'string') { run.preview += data.delta; render(); }
      if (data.error) showError(new Error(String(data.error)));
    }
    while (true) {
      const part = await reader.read();
      buffer += decoder.decode(part.value || new Uint8Array(), {stream:!part.done});
      let index;
      while ((index = buffer.indexOf('\n')) >= 0) {
        let line = buffer.slice(0,index); buffer = buffer.slice(index+1);
        if (line.endsWith('\r')) line = line.slice(0,-1);
        if (!line) event(); else if (line.startsWith('data:')) eventLines.push(line.slice(5).replace(/^ /, ''));
      }
      if (part.done) { if (buffer.startsWith('data:')) eventLines.push(buffer.slice(5).replace(/\r$/, '').replace(/^ /, '')); event(); break; }
    }
    if (!received && runs.get(id) === run) throw new Error('Keine Antwort vom Auftrag erhalten.');
  }
  async function start(id, input, initial = false, despiteUnclear = false) {
    const item = records.get(id);
    if (!item || item.state !== 'open' || item.uncertain_action && !despiteUnclear || runs.has(id)) return;
    if (!initial && !['waiting','interrupted','failed'].includes(item.turn_status)) return;
    if (!initial && (typeof input !== 'string' || !input.trim())) { showError(new Error('Bitte eine Antwort eingeben.')); return; }
    const text = typeof input === 'string' ? input : '';
    const pending = drafts.get(`${id}:request`);
    const key = pending && pending.input === text && pending.revision === item.revision ? pending.id : crypto.randomUUID();
    drafts.set(`${id}:request`, {id:key,input:text,revision:item.revision});
    const run = {controller:new AbortController(), preview:'', revision:item.revision + 1};
    runs.set(id,run); render();
    try {
      const context = await getState();
      if (runs.get(id) !== run) return;
      const response = await post(`${idPath(id)}/run`, {...context, request_id:key, expected_revision:item.revision, input:text, ...(despiteUnclear ? {despite_unclear:true} : {})}, run.controller.signal);
      if (response.status === 409) { drafts.delete(`${id}:request`); await refreshOne(id); throw new Error('Der Auftrag hat sich geändert. Bitte prüfe den aktuellen Stand.'); }
      if (!response.ok) throw await json(response);
      await consume(response,run,id);
      if (runs.get(id) === run) { drafts.delete(`${id}:request`); drafts.delete(id); }
    } catch (error) {
      if (error?.name !== 'AbortError' && runs.get(id) === run && owns(records.get(id))) { showError(error); await refreshOne(id).catch(() => {}); }
    } finally { if (runs.get(id) === run) runs.delete(id); render(); }
  }
  async function send(id, action, body) {
    const response = await post(`${idPath(id)}/${action}`, body);
    if (response.status === 409) { await refreshOne(id); }
    const item = await json(response);
    accept(item); render();
  }
  async function goOn(id, input) {
    const item = records.get(id); if (!item || item.state !== 'open') return;
    drafts.delete(id);
    await send(id, 'continue', {input:String(input || '').trim(), expected_revision:item.revision});
  }
  const halt = id => send(id, 'pause', {});
  async function goAnyway(id) {
    const item = records.get(id); if (!item || item.state !== 'open') return;
    if (item.from_chat) await send(id, 'continue', {input:'', despite_unclear:true, expected_revision:item.revision});
    else await start(id, 'Mach dort weiter, wo du aufgehört hast.', false, true);
  }
  async function openLimit() {
    await window.__myaiOpenWorkspace?.('automations');
    window.myaiAutomationsArea?.showTab('self');
    document.querySelector('[data-limit="budget"]')?.scrollIntoView({block:'center'});
  }
  async function endConversation(sessionId) {
    if (typeof sessionId !== 'string' || !sessionId.trim()) return;
    const result = await json(await post(`/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/end`, {}));
    for (const [id, run] of runs) if (owns(records.get(id), sessionId)) { runs.delete(id); run.controller.abort(); }
    if (sessionId === activeSessionId) await refresh().catch(showError);
    return result;
  }
  document.addEventListener?.('visibilitychange', schedule);
  document.addEventListener?.('myai:question-answered', () => { refresh().catch(showError); });
  window.addEventListener?.('pagehide', () => { clearTimeout(timer); for (const run of runs.values()) run.controller.abort(); });
  return {show, refresh:() => refresh(), update, endConversation};
}
