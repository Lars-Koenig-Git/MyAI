// Context usage controls over the existing chat/provider/preferences authorities.
export function initMyaiContext({getState, setBusy, afterCompact, status}) {
  const pill = document.querySelector('#chat-context-pill');
  const panel = document.createElement('section');
  panel.id = 'myai-context-details'; panel.className = 'myai-context-usage';
  const content = document.createElement('div');
  panel.append(content);
  document.querySelector('#myai-context-usage-mount')?.append(panel);
  let sequence = 0, info = null, controller = null, timer = null, lastRequest = null;
  const fmt = value => Number(value || 0).toLocaleString('de-DE');
  const note = text => { const p = document.createElement('p'); p.textContent = text; content.append(p); return p; };
  async function put(key, value, input) {
    input.disabled = true;
    try {
      const response = await fetch('/api/myai/assistant/context/preferences/' + key, {
        method:'PUT', headers:{'Content-Type':'application/json'}, body:JSON.stringify({value})});
      if (!response.ok) throw new Error('Kontexteinstellung konnte nicht gespeichert werden.');
      await refresh();
    } catch (error) { status.textContent = error.message; await refresh(); }
    finally { input.disabled = false; }
  }
  function number(label, key, value, {min, max, step, scale=1}, parent = content) {
    const row = document.createElement('label'); row.textContent = label + ' ';
    const field = document.createElement('input'); field.type = 'number'; field.min = min; field.max = max; field.step = step;
    field.value = value * scale; field.dataset.contextPreference = key;
    field.addEventListener('change', () => {
      if (!field.checkValidity()) { field.reportValidity(); return; }
      void put(key, Number(field.value) / scale, field);
    }); row.append(field); parent.append(row);
  }
  // One fullness figure for people: share of the request budget in use.
  // The developer section adds the model window, including the answer reserve.
  const percent = (value, digits = 0) => new Intl.NumberFormat('de-DE', {maximumFractionDigits:digits}).format(value);
  const fullness = meter => meter.input_budget > 0 ? Math.min(100, 100 * (meter.input_tokens || 0) / meter.input_budget) : null;
  let developerOpen = false, detailsOpen = false;
  function canCompact() {
    const state = getState();
    return !controller && !state.busy && Boolean(state.session_id) && Boolean(info?.can_compact);
  }
  function render() {
    content.replaceChildren();
    if (!info) { note('Bitte zuerst ein Chatmodell einrichten.'); if (pill) pill.hidden = true; return; }
    // What only matters when something goes wrong stays visible; fullness, summarizing and numbers
    // sit under „Details“ (O1, CH1).
    if (info.requires_window) note('Für dieses Modell fehlt noch eine Angabe. Trag die Fenstergröße unter „Details“ → „Für Entwickler“ ein, sonst kann MyAI nicht antworten.');
    const details = document.createElement('details'); details.id = 'myai-context-more';
    details.className = 'myai-context-more'; details.open = detailsOpen || Boolean(controller);
    details.addEventListener('toggle', () => { detailsOpen = details.open; });
    const detailsSummary = document.createElement('summary'); detailsSummary.textContent = 'Details';
    details.append(detailsSummary); content.append(details);
    const inner = text => { const p = document.createElement('p'); p.textContent = text; details.append(p); return p; };
    const candidate = lastRequest?.target === info.target ? lastRequest : info.last_request;
    const latest = candidate?.context_length === info.context_length ? candidate : null;
    const meter = latest || info;
    const full = fullness(meter);
    const auto = info.settings.myai_context_auto_compact;
    const after = auto ? ' Wird es zu lang, fasst MyAI Älteres zusammen; dein Chat bleibt vollständig.'
      : ' Automatisches Zusammenfassen ist aus; dein Chat bleibt vollständig.';
    if (full !== null) {
      const bar = document.createElement('div'); bar.className = 'myai-context-bar'; bar.id = 'myai-context-bar';
      bar.setAttribute('role', 'meter'); bar.setAttribute('aria-valuemin', '0'); bar.setAttribute('aria-valuemax', '100');
      bar.setAttribute('aria-valuenow', String(Math.round(full))); bar.setAttribute('aria-label', 'So voll ist dieses Gespräch');
      const fill = document.createElement('span'); fill.style.width = `${full}%`;
      bar.dataset.level = full >= 80 ? 'high' : full >= 50 ? 'mid' : 'low';
      bar.append(fill); details.append(bar);
      inner(`Dieses Gespräch ist zu ${percent(full)} % voll.` + after).id = 'myai-context-sentence';
    } else inner('Wie voll dieses Gespräch ist, lässt sich gerade nicht sagen.' + after).id = 'myai-context-sentence';
    if (info.checkpoint) inner('Ältere Nachrichten sind schon zusammengefasst. Der vollständige Chat bleibt gespeichert.');
    if (pill) {
      pill.hidden = false;
      pill.textContent = full !== null ? `Gespräch zu ${percent(full)} % voll` : 'Füllstand unbekannt';
      pill.title = 'Was MyAI für die Antwort einbezieht. Für Details klicken.';
    }
    // „Jetzt zusammenfassen“ only shows when it works; while it runs, it can be stopped.
    if (canCompact()) {
      const button = document.createElement('button'); button.type = 'button'; button.id = 'myai-context-compact';
      button.textContent = 'Jetzt zusammenfassen';
      button.title = 'Fasst ältere Nachrichten für MyAI zusammen. Dein Chat bleibt vollständig.';
      button.addEventListener('click', compact); details.append(button);
    }
    if (controller) {
      const abort = document.createElement('button'); abort.type='button'; abort.textContent='Zusammenfassung abbrechen';
      abort.addEventListener('click', () => controller?.abort()); details.append(abort);
    }

    // Numbers and fine-tuning for developers, collapsed by default.
    const developer = document.createElement('details'); developer.id = 'myai-context-developer';
    developer.className = 'myai-context-developer'; developer.open = developerOpen;
    developer.addEventListener('toggle', () => { developerOpen = developer.open; });
    const summary = document.createElement('summary'); summary.textContent = 'Für Entwickler';
    developer.append(summary);
    const section = document.createElement('div'); developer.append(section); details.append(developer);
    const add = text => { const p = document.createElement('p'); p.textContent = text; section.append(p); return p; };
    if (meter.context_length) {
      // "Belegt" includes the reserve for the answer, so it matches "frei".
      const free = meter.remaining_tokens ?? Math.max(0, meter.context_length - (meter.input_tokens || 0) - (meter.output_reserve || 0));
      const taken = 100 * (meter.context_length - free) / meter.context_length;
      add(`Modellfenster etwa ${percent(taken, 1)} % belegt (mit Platz für die Antwort); etwa ${fmt(free)} Tokens frei.`);
    } else add('Modellfenster unbekannt.');
    if (latest) {
      add(`Zuletzt vorbereiteter Kontext: etwa ${fmt(latest.input_tokens)} Tokens, davon ${fmt(latest.tool_tokens)} Werkzeugbeschreibung. `
        + (latest.context_length ? `Modellfenster ${fmt(latest.context_length)}; ${fmt(latest.output_reserve)} für die Antwort reserviert.` : 'Modellfenster unbekannt.'));
      if (latest.images_unaccounted) add('Bild-Tokens sind nicht vollständig geschätzt.');
    }
    add(`Verlauf und aktueller Entwurf: etwa ${fmt(info.input_tokens)} Tokens. Anweisungen, neu ausgewählte Quellen und Werkzeuge sind in dieser Vorschau noch nicht enthalten.`);
    if (info.requires_window) {
      add('Für diesen Ollama-Anschluss bitte zuerst das tatsächliche Modellfenster unten einstellen. Ohne diese Angabe startet keine Modellanfrage.');
    } else if (!info.context_length && info.hard_budget_source === 'auto_hard_max') {
      add(`Richtwert für die automatische Zusammenfassung: ${fmt(info.input_budget)} Tokens. Eine größere Anfrage wird deshalb allein nicht blockiert.`);
      add(`Das Modellfenster ist unbekannt; der Anbieter prüft, ob die Anfrage hineinpasst. MyAIs Schutzgrenze pro Anfrage liegt bei ${fmt(info.hard_budget)} Tokens.`);
    } else {
      add(`Eingabebudget für die Modellanfrage: ${fmt(info.input_budget)} Tokens. Die automatische Zusammenfassung richtet sich nach diesem Budget.`);
      if (!info.context_length) add('Das eingestellte Eingabebudget ist keine gemessene Modellkapazität.');
    }
    if (info.context_length) add(`Fensterangabe aus ${info.window_source === 'user_setting' ? 'deiner Einstellung für dieses Modell' : info.window_source === 'provider_cache' ? 'einer gespeicherten Fensterangabe' : 'der vorhandenen Modelltabelle'}; Tokenzahlen bleiben Schätzungen.`);
    const windowLabel = document.createElement('label'); windowLabel.textContent = 'Modellfenster in Tokens (0 = automatisch) ';
    const windowSize = document.createElement('input'); windowSize.type='number'; windowSize.min='0'; windowSize.max='2000000'; windowSize.step='1';
    windowSize.id='myai-context-window'; windowSize.value=info.window_setting;
    windowSize.addEventListener('change', async () => {
      const value=Number(windowSize.value), state=getState();
      if (!Number.isInteger(value) || (value !== 0 && (value < 1024 || value > 2000000))) { status.textContent='Bitte 0 oder eine ganze Fenstergröße zwischen 1024 und 2000000 eingeben.'; return; }
      windowSize.disabled=true;
      try {
        const response=await fetch('/api/myai/assistant/context/window',{method:'PUT',headers:{'Content-Type':'application/json'},body:JSON.stringify({...state,tokens:value})});
        if (!response.ok) throw new Error('Fenstergröße konnte nicht gespeichert werden.');
        lastRequest=null; await refresh();
      } catch(error) { status.textContent=error.message; }
      finally {windowSize.disabled=false;}
    }); windowLabel.append(windowSize); section.append(windowLabel);
    add('Gilt für genau diesen Anbieter, diese Adresse und dieses Modell ab der nächsten Nachricht. Verwende die tatsächliche Anbieterangabe; eine größere Zahl erweitert das Modell nicht.');
    if (info.checkpoint) add(`${info.checkpoint.summarized_count} ältere Nachrichten sind für die Modellanfrage zusammengefasst. Der vollständige Chat bleibt gespeichert.`);
    add('Zusammenfassen nutzt das ausgewählte Chatmodell mit einem zusätzlichen Modellaufruf. Die Originalnachrichten bleiben erhalten; daraus entstehen keine globalen Erinnerungen.');
    const autoLabel = document.createElement('label');
    const autoBox = document.createElement('input'); autoBox.type = 'checkbox'; autoBox.id = 'myai-context-auto';
    autoBox.checked = auto;
    autoBox.addEventListener('change', () => void put('myai_context_auto_compact', autoBox.checked, autoBox));
    autoLabel.append(autoBox, document.createTextNode(' Bei langen Gesprächen automatisch zusammenfassen')); section.append(autoLabel);
    number('Automatisch zusammenfassen ab (% des Eingabebudgets)', 'myai_context_compact_at', info.settings.myai_context_compact_at, {min:50,max:95,step:5,scale:100}, section);
    number('Strenge der lokalen Erinnerungssuche (0,5 empfohlen)', 'myai_memory_threshold', info.settings.myai_memory_threshold, {min:0,max:1,step:0.05}, section);
    add('Niedrigere Schwelle: mehr mögliche Treffer. Der Wert ist keine Trefferwahrscheinlichkeit. Gilt, wenn Erinnerungen nach Bedeutung gefunden werden.');
    number('Textbudget für Erinnerungen (Zeichen)', 'myai_memory_context_chars', info.settings.myai_memory_context_chars, {min:1000,max:40000,step:1000}, section);
    add('Die Zahl der Erinnerungen ist nicht festgelegt. Treffer oberhalb der Schwelle und innerhalb des Textbudgets werden als eigener Kontext mitgegeben. Wenige Erinnerungen (bis 20, 2000 Zeichen) gehen immer alle mit.');
  }
  async function refresh() {
    const state = getState(), id = ++sequence;
    if (!state.provider || !state.model) { info = null; render(); return; }
    try {
      const response = await fetch('/api/myai/assistant/context/status', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(state)});
      if (!response.ok) throw new Error('Kontextstand konnte nicht geladen werden.');
      const data = await response.json();
      if (id !== sequence) return;
      info = data; render();
    } catch (error) {
      if (id !== sequence) return;
      if (pill) { pill.hidden = false; pill.textContent = 'Kontextstand unbekannt'; }
      content.replaceChildren(); note(error.message);
    }
  }
  async function compact() {
    const state = getState();
    if (state.busy || controller || !state.session_id || !info?.can_compact) return false;
    controller = new AbortController(); setBusy(true);
    // Its notes belong to this chat alone.
    const onScreen = () => getState().session_id === state.session_id;
    render();
    status.textContent = 'Ältere Nachrichten werden mit dem gewählten Chatmodell zusammengefasst …';
    try {
      const response = await fetch(`/api/myai/assistant/sessions/${encodeURIComponent(state.session_id)}/compact`, {
        method:'POST', headers:{'Content-Type':'application/json'}, signal:controller.signal,
        body:JSON.stringify({...state, history_digest:info.history_digest})});
      const data = await response.json();
      if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Zusammenfassung fehlgeschlagen.');
      if (onScreen()) {
        status.textContent = 'Gesprächskontext zusammengefasst. Der vollständige Verlauf bleibt erhalten.';
        await afterCompact(state.session_id);
      }
      lastRequest = null;
      return true;
    } catch (error) {
      if (onScreen()) status.textContent = error.name === 'AbortError' ? 'Zusammenfassung abgebrochen.' : error.message;
      return false;
    } finally { controller = null; setBusy(false); await refresh(); }
  }
  pill?.addEventListener('click', event => {
    event.stopImmediatePropagation();
    document.querySelector('#myai-context-trigger')?.click();
  }, true);
  document.querySelector('#myai-context-trigger')?.addEventListener('click', () => void refresh());
  document.querySelector('#export-compact-btn')?.addEventListener('click', event => { event.stopImmediatePropagation(); void compact(); }, true);
  window.__myaiRefreshContextUsage = () => { clearTimeout(timer); timer = setTimeout(() => void refresh(), 250); };
  window.__myaiCompactContext = compact;
  document.querySelector('#message')?.addEventListener('input', window.__myaiRefreshContextUsage);
  window.addEventListener('myai:brain-changed', window.__myaiRefreshContextUsage);
  window.addEventListener('myai:session-changed', () => { controller?.abort(); lastRequest = null; });
  return {refresh, accept(value) { lastRequest = value; render(); }, clear() { lastRequest = null; info = null; render(); }};
}

// U5c: a quiet line in the chat where older messages were summarized for the
// model. The summary itself opens on request.
export function compactionNotice(compaction) {
  const notice = document.createElement('div');
  notice.className = 'myai-compaction-notice';
  notice.setAttribute('role', 'note');
  const text = document.createElement('span');
  text.textContent = 'Ältere Nachrichten wurden zusammengefasst. Dein Chat bleibt vollständig erhalten.';
  notice.append(text);
  if (typeof compaction?.summary === 'string' && compaction.summary.trim()) {
    const details = document.createElement('details');
    const summary = document.createElement('summary');
    summary.textContent = 'Zusammenfassung ansehen';
    const body = document.createElement('p');
    body.textContent = compaction.summary.trim();
    details.append(summary, body);
    details.addEventListener('toggle', () => {
      summary.textContent = details.open ? 'Zusammenfassung ausblenden' : 'Zusammenfassung ansehen';
    });
    notice.append(details);
  }
  return notice;
}
