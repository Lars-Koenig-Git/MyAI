// Proposal based document editing for MyAI's document pane.
// This module owns proposal UI state only; document content remains in
// document.js and is changed only after an explicit accept.

const esc = (value) => String(value ?? '').replace(/[&<>"']/g, ch => ({
  '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
}[ch]));

export function proposalMatchesDocument(proposal, documentState) {
  return !!proposal && !!documentState
    && String(documentState.revision ?? '') === String(proposal.revision ?? '')
    && String(documentState.content ?? '').slice(Number(proposal.start), Number(proposal.end)) === String(proposal.original ?? '');
}

// Where a suggestion applies in the text it was made for.
export function locateProposal(proposal, documentState) {
  return proposalMatchesDocument(proposal, documentState) ? { start: Number(proposal.start), end: Number(proposal.end) } : null;
}

// Follow a range through a change from `before` to `after`. Text before or
// after the changed part moves along; a range the change touches is gone.
// Never guessed by searching: the suggestion keeps exactly its own place.
export function shiftRange(range, before, after) {
  if (!range) return null;
  if (before === after) return { start: range.start, end: range.end };
  const limit = Math.min(before.length, after.length);
  let head = 0;
  while (head < limit && before[head] === after[head]) head++;
  let tail = 0;
  while (tail < before.length - head && tail < after.length - head
    && before[before.length - 1 - tail] === after[after.length - 1 - tail]) tail++;
  if (range.end <= head) return { start: range.start, end: range.end };
  if (range.start >= before.length - tail) {
    const moved = after.length - before.length;
    return { start: range.start + moved, end: range.end + moved };
  }
  return null;
}

export function proposalCanAccept(proposal, documentState, place) {
  if (!(place === undefined ? locateProposal(proposal, documentState) : place)) return false;
  return !Object.hasOwn(documentState, 'savedContent')
    || (documentState.savedContent != null && documentState.content === documentState.savedContent);
}

// Old local suggestions have no revision. They may only be offered when their
// literal source occurs once in the saved text and the editor still matches it.
export function legacySuggestionStatus(suggestion, documentState) {
  if (!suggestion || typeof suggestion.find !== 'string' || !suggestion.find
    || typeof suggestion.replace !== 'string' || !documentState
    || typeof documentState.savedContent !== 'string') return 'unknown';
  const saved = documentState.savedContent;
  const at = saved.indexOf(suggestion.find);
  if (at < 0) return 'stale';
  if (saved.indexOf(suggestion.find, at + 1) >= 0) return 'ambiguous';
  return documentState.content === saved ? 'ready' : 'stale';
}

export function buildProposalRequest({ selection, instruction, revision, model }) {
  return {
    expected_revision: String(revision ?? ''),
    start: Number(selection.start), end: Number(selection.end),
    instruction: String(instruction || '').trim(),
    provider: model.provider, model: model.model, base_url: model.base_url,
    model_role: model.model_role,
  };
}

export function formatModelChoice(choice) {
  if (!choice?.provider || !choice?.model) return '';
  let endpoint = '';
  try { endpoint = choice.base_url ? new URL(choice.base_url).host : ''; } catch (_) {}
  return `${choice.label || choice.provider} · ${choice.model}${endpoint ? ` · ${endpoint}` : ''}`;
}

export function legacyReplacement(item, state) {
  if (legacySuggestionStatus(item, state) !== 'ready') return null;
  return state.content.replace(item.find, () => item.replace);
}

export function createDocumentCollaboration({ apiBase = '', getContext, getDocumentState, save, apply, showInText, writingView,
  getLegacySuggestions, acceptLegacySuggestion, discardLegacySuggestion }) {
  let root = null;
  let activeProposal = null;
  let selectionByDoc = new Map();
  let modelChoice = null;
  const visibleProposals = new Map();
  const legacyCards = new WeakMap();
  const generating = new Set();
  const instructions = new Map();
  let proposalActionInFlight = false;
  let panelDocument = null;
  let opening = 0;
  let listing = 0;
  let modelRequest = 0;
  // The opening that starts its proposal by itself keeps the button off until it runs.
  let startingOpening = 0;
  let counting = 0;
  // Suggestions the person closed stay closed until a new one arrives.
  const dismissed = new Map();
  // Suggestions shown inside the text of the writing view, by document.
  const inText = new Map();
  const pendingById = new Map();
  // Each suggestion's place, followed through every change seen since it was made.
  const anchors = new Map();
  let syncing = 0;

  function context() {
    const c = getContext?.();
    return c && c.id ? c : null;
  }

  function setStatus(message, kind = '') {
    const el = root?.querySelector('[data-proposal-status]');
    if (!el) return;
    el.textContent = message || '';
    el.dataset.kind = kind;
  }

  function syncGenerateButton() {
    const button = root?.querySelector('[data-proposal-generate]');
    // A proposal goes to the model the panel shows: none shown yet (still loading), none sent.
    if (button) button.disabled = !panelDocument || generating.has(panelDocument) || !modelChoice || startingOpening === opening;
  }

  function bindPanel(id) {
    if (panelDocument === id) return;
    const input = root.querySelector('[data-proposal-instruction]');
    if (panelDocument) instructions.set(panelDocument, input.value);
    panelDocument = id;
    input.value = instructions.get(id) || '';
    opening++;
    activeProposal = null;
    visibleProposals.clear();
    root.querySelector('[data-proposal-list]').replaceChildren();
    setStatus('');
    syncGenerateButton();
  }

  function previewShown() {
    const preview = document.getElementById('doc-md-preview');
    return !!preview && preview.style.display !== 'none';
  }

  function getSelection(c = context()) {
    const ta = document.getElementById('doc-editor-textarea');
    if (ta && c?.id && !previewShown() && !writingView?.()) {
      const sel = { start: ta.selectionStart || 0, end: ta.selectionEnd || 0, text: ta.value };
      if (sel.start !== sel.end) {
        selectionByDoc.set(c.id, sel);
        return sel;
      }
    }
    const saved = c?.id && selectionByDoc.get(c.id);
    // An unclear mark from the formatted view only counts while that view is shown.
    if (saved && saved.text === c.content && (!saved.unmapped || previewShown() || saved.writing)) return saved;
    return null;
  }

  // Without a selection a request is meant for the whole document.
  function targetFor(c) {
    const selected = getSelection(c);
    if (selected) return selected;
    const text = String(c?.content ?? '');
    return { start: 0, end: text.length, text, whole: true, empty: !text.trim() };
  }

  function sameTarget(a, b) {
    return !!a && !!b && !a.unmapped && !b.unmapped && a.start === b.start && a.end === b.end;
  }

  // Text marked in the formatted view counts when it appears exactly once in
  // the document text; otherwise the person is asked to mark it while writing.
  document.addEventListener?.('selectionchange', () => {
    const preview = document.getElementById('doc-md-preview');
    const selection = window.getSelection?.();
    if (!preview || !previewShown() || !selection?.rangeCount || !preview.contains(selection.anchorNode)) return;
    const c = context();
    if (!c) return;
    const picked = selection.toString().trim();
    if (!picked) { selectionByDoc.delete(c.id); return; }
    const start = c.content.indexOf(picked);
    const unique = start !== -1 && c.content.indexOf(picked, start + 1) === -1;
    selectionByDoc.set(c.id, unique ? { start, end: start + picked.length, text: c.content } : { unmapped: true, text: c.content });
  });

  function labelOpenButton(count) {
    const button = document.getElementById('doc-proposal-open-btn');
    if (!button || button.dataset.count === String(count)) return;
    button.dataset.count = String(count);
    if (count) button.textContent = `Vorschläge (${count})`;
    else button.innerHTML = '<span aria-hidden="true">✦</span> Änderung vorschlagen';
  }

  async function pendingFor(id) {
    try {
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(id)}/proposals`, { credentials: 'same-origin' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      return (Array.isArray(data.proposals) ? data.proposals : []).filter(p => p.state === 'pending');
    } catch (_) {
      return null;
    }
  }

  function ensureMounted() {
    if (root?.isConnected) return root;
    const pane = document.getElementById('doc-editor-pane');
    const before = document.getElementById('doc-editor-wrap');
    if (!pane || !before) return null;
    root = document.createElement('section');
    root.className = 'doc-proposal-panel';
    root.id = 'doc-proposal-panel';
    root.hidden = true;
    root.setAttribute('aria-label', 'Änderungsvorschlag');
    root.innerHTML = `
      <header class="doc-proposal-heading">
        <div><strong>Änderungsvorschlag</strong><span data-proposal-model>Modell wird geladen</span></div>
        <button type="button" data-proposal-close aria-label="Vorschlagsbereich schließen">×</button>
      </header>
      <label class="doc-proposal-instruction-label" for="doc-proposal-instruction">Was soll geändert werden?</label>
      <textarea id="doc-proposal-instruction" data-proposal-instruction rows="2" maxlength="4000" placeholder="Beschreibe die Änderung"></textarea>
      <div class="doc-proposal-actions">
        <button type="button" data-proposal-generate>Vorschlag erstellen</button>
      </div>
      <div data-proposal-status role="status" aria-live="polite"></div>
      <div data-proposal-list></div>
    `;
    before.before(root);
    return root;
  }

  window.addEventListener('click', event => {
    const button = event.target.closest?.('#doc-proposal-panel button');
    if (!button || button.disabled || root?.hidden || !root?.contains(button)) return;
    const key = button.closest('[data-proposal-id]')?.dataset.proposalId;
    const entry = visibleProposals.get(key);
    const legacy = button.closest('[data-legacy-suggestion]');
    if (button.hasAttribute('data-proposal-close')) close();
    else if (button.hasAttribute('data-proposal-generate')) void generate();
    else if (legacy && legacy.dataset.documentId === context()?.id && !proposalActionInFlight) {
      const shown = legacyCards.get(legacy);
      if (!shown) return;
      const {item, index, state} = shown;
      const current = getLegacySuggestions(state.id)[index];
      if (JSON.stringify(current) !== JSON.stringify(item)) void refresh();
      else if (button.hasAttribute('data-legacy-discard')) {
        discardLegacySuggestion(state.id, item, index);
        void refresh();
      } else if (button.hasAttribute('data-legacy-accept')) void acceptLegacy(item, state, index);
    } else if (entry && entry.documentId === context()?.id && !proposalActionInFlight) {
      activeProposal = entry.proposal;
      if (button.hasAttribute('data-proposal-accept')) void accept();
      else if (button.hasAttribute('data-proposal-discard')) void discard();
    }
    event.preventDefault();
    event.stopImmediatePropagation();
  }, true);

  window.addEventListener('input', event => {
    if (event.target.id !== 'doc-editor-textarea' || !root || root.hidden) return;
    const current = context();
    for (const card of root.querySelectorAll('[data-proposal-id]')) {
      const entry = visibleProposals.get(card.dataset.proposalId);
      if (!entry) continue;
      const stale = entry.documentId !== current?.id || !proposalCanAccept(entry.proposal, current, where(entry.proposal, current));
      card.querySelector('[data-proposal-accept]').disabled = stale;
      card.querySelector('.doc-proposal-stale').hidden = !stale;
    }
  }, true);

  window.addEventListener('myai:chat-model-state', event => {
    if (root && !root.hidden) showModel(event.detail);
  });

  function ensureStyles() {
    if (document.getElementById('doc-proposal-styles')) return;
    const link = document.createElement('link');
    link.id = 'doc-proposal-styles';
    link.rel = 'stylesheet';
    link.href = '/static/css/document-collaboration.css?v=20261223v51';
    document.head.append(link);
  }

  function open(instruction = '', {generateNow = false, isCurrent, signal} = {}) {
    ensureStyles();
    const panel = ensureMounted();
    if (!panel) return false;
    const c = context();
    if (!c) {
      setStatus('Öffne zuerst ein Textdokument.', 'error');
      panel.hidden = false;
      return false;
    }
    panel.hidden = false;
    bindPanel(c.id);
    const revision = ++opening;
    const input = panel.querySelector('[data-proposal-instruction]');
    syncGenerateButton();
    if (instruction) input.value = instruction;
    const language = document.getElementById('doc-language-select')?.value || c.language;
    const saved = targetFor(c);
    const supported = !language || ['markdown', 'plaintext', 'text', 'txt'].includes(language);
    if (!supported) {
      setStatus('Vorschläge gibt es für Textdokumente.', 'error');
    } else if (saved.unmapped) {
      setStatus('Bitte die Stelle noch einmal genau markieren.', 'error');
    } else if (saved.whole) {
      setStatus('Nichts markiert: Der Vorschlag gilt für das ganze Dokument.', 'hint');
    } else {
      setStatus('Der markierte Text ist bereit für einen Vorschlag.', 'hint');
    }
    const ready = Promise.all([refreshModel(), refresh()]);
    if (generateNow && supported && instruction && !saved.unmapped && !saved.empty) {
      startingOpening = revision;
      syncGenerateButton();
      const sameOpening = () => revision === opening && !panel.hidden && (!isCurrent || isCurrent());
      return ready.then(async () => {
        const latest = context();
        if (!sameOpening() || latest?.id !== c.id || latest.content !== c.content
            || input.value !== instruction || !sameTarget(targetFor(latest), saved)) return;
        await generate(sameOpening, signal);
      }).catch(() => {
        if (sameOpening()) setStatus('Der Änderungsvorschlag konnte nicht erstellt werden.', 'error');
      }).finally(() => {
        if (startingOpening === revision) startingOpening = 0;
        if (revision === opening) syncGenerateButton();
      }).then(() => true);
    }
    return true;
  }

  function close() {
    opening++;
    if (root && !root.hidden && panelDocument) dismissed.set(panelDocument, [...visibleProposals.keys()].join());
    if (root) root.hidden = true;
    activeProposal = null;
  }

  function showModel({choice, error}) {
    const out = root?.querySelector('[data-proposal-model]');
    if (!out) return;
    modelChoice = choice || null;
    syncGenerateButton();
    out.textContent = choice ? formatModelChoice(choice) : error;
    if (choice) {
      try { out.title = choice.base_url ? new URL(choice.base_url).host : ''; } catch (_) { out.title = ''; }
      out.dataset.provider = choice.provider;
      out.dataset.model = choice.model;
    } else {
      out.title = '';
      delete out.dataset.provider;
      delete out.dataset.model;
    }
  }

  async function refreshModel(signal) {
    const request = ++modelRequest;
    try {
      const choice = await window.__myaiDocumentModel?.(signal);
      if (!choice?.provider || !choice.model) throw new Error('Das Chatmodell konnte noch nicht geladen werden.');
      if (request === modelRequest) showModel({choice});
      return {choice};
    } catch (err) {
      if (request === modelRequest && !signal?.aborted) showModel({error:err.message});
      return {error:err.message};
    }
  }

  function renderProposal(p, c) {
    const list = root?.querySelector('[data-proposal-list]');
    if (!list || visibleProposals.has(p.id)) return;
    const unchanged = proposalCanAccept(p, c, c ? where(p, c) : null);
    const state = p.state === 'pending' ? 'offen' : (p.state === 'accepted' ? 'angenommen' : (p.state === 'discarded' ? 'verworfen' : p.state || 'offen'));
    const canAccept = p.state === 'pending' && unchanged;
    const card = document.createElement('article');
    card.className = 'doc-proposal-card';
    card.dataset.proposalId = p.id;
    visibleProposals.set(p.id, {proposal: p, documentId: c?.id});
    card.innerHTML = `
        <div class="doc-proposal-meta">${state === 'offen' ? 'Offener Vorschlag' : esc(state)}</div>
        <div class="doc-proposal-compare">
          <section><h4>Original</h4><pre>${esc(p.original)}</pre></section>
          <section><h4>Vorschlag</h4><pre>${esc(p.replacement)}</pre></section>
        </div>
        <p class="doc-proposal-stale" ${unchanged ? 'hidden' : ''}>Der Text hat sich geändert. Der Vorschlag gilt für die frühere Fassung.</p>
        <div class="doc-proposal-actions">
          <button type="button" data-proposal-accept ${canAccept ? '' : 'disabled'}>Übernehmen</button>
          ${p.state === 'pending' ? '<button type="button" data-proposal-discard>Verwerfen</button>' : ''}
        </div>
      `;
    list.append(card);
  }

  function renderLegacySuggestions(c) {
    const list = root?.querySelector('[data-proposal-list]');
    const items = getLegacySuggestions?.(c?.id) || [];
    for (const [index, item] of items.entries()) {
      const status = legacySuggestionStatus(item, c);
      const card = document.createElement('article');
      card.className = 'doc-proposal-card doc-proposal-legacy';
      card.dataset.legacySuggestion = String(index);
      card.dataset.documentId = c.id;
      legacyCards.set(card, {item, index, state:c});
      const explanation = status === 'ready' ? 'Aus einem früheren lokalen Vorschlag.'
        : status === 'ambiguous' ? 'Mehrere passende Textstellen gefunden. Dieser Vorschlag bleibt gespeichert.'
          : status === 'stale' ? 'Der gespeicherte Text hat sich geändert. Dieser Vorschlag bleibt gespeichert.'
            : 'Dieser ältere Vorschlag kann nicht geprüft werden und bleibt gespeichert.';
      card.innerHTML = `
        <div class="doc-proposal-meta">Lokaler älterer Vorschlag</div>
        <div class="doc-proposal-compare">
          <section><h4>Original</h4><pre>${esc(item?.find)}</pre></section>
          <section><h4>Vorschlag</h4><pre>${esc(item?.replace)}</pre></section>
        </div>
        ${item?.reason ? `<p>${esc(item.reason)}</p>` : ''}
        <p>${esc(explanation)}</p>
        <div class="doc-proposal-actions">
          <button type="button" data-legacy-accept ${status === 'ready' ? '' : 'disabled'}>Übernehmen</button>
          <button type="button" data-legacy-discard>Verwerfen</button>
        </div>`;
      list?.append(card);
    }
    return items.length;
  }

  async function acceptLegacy(item, state, index) {
    const documentId = state.id;
    const c = context();
    if (!c || c.id !== documentId || c.revision !== state.revision || c.content !== state.content || legacySuggestionStatus(item, c) !== 'ready') {
      await refresh();
      setStatus('Der gespeicherte Text hat sich geändert. Dieser ältere Vorschlag bleibt erhalten.', 'warning');
      return;
    }
    const acceptedBase = { id: c.id, revision: c.revision, content: c.content, savedContent: c.savedContent };
    proposalActionInFlight = true;
    setStatus('Älterer Vorschlag wird übernommen …');
    try {
      const ok = await acceptLegacySuggestion(legacyReplacement(item, c), acceptedBase);
      const latest = context();
      if (!ok || latest?.id !== acceptedBase.id || latest.savedContent !== latest.content) {
        throw new Error('Der neue Text konnte nicht bestätigt gespeichert werden.');
      }
      const removed = discardLegacySuggestion(documentId, item, index);
      await refresh();
      if (!removed) {
        setStatus('Der Text ist gespeichert. Bitte prüfe den alten Vorschlag erneut.', 'warning');
        return;
      }
      setStatus('Älterer Vorschlag übernommen und gespeichert.');
    } catch (err) {
      if (context()?.id === documentId) {
        await refresh();
        setStatus(`Älterer Vorschlag blieb erhalten: ${err.message}`, 'error');
      }
    } finally { proposalActionInFlight = false; }
  }

  async function refresh() {
    const c = context();
    const requestedId = c?.id;
    const list = ensureMounted()?.querySelector('[data-proposal-list]');
    if (!c || !list) return;
    const revision = ++listing;
    const visible = () => revision === listing && !root.hidden && context()?.id === requestedId;
    try {
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(c.id)}/proposals`, { credentials: 'same-origin' });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const data = await res.json();
      if (!visible()) return;
      const pending = (Array.isArray(data.proposals) ? data.proposals : []).filter(p => p.state === 'pending');
      list.replaceChildren();
      visibleProposals.clear();
      const legacyCount = renderLegacySuggestions(context());
      labelOpenButton(pending.length + legacyCount);
      const shownInText = placeInText(context(), pending);
      const cards = pending.filter(p => !shownInText.has(p.id));
      if (pending.length && !cards.length) {
        activeProposal = null;
        setStatus(pending.length === 1 ? 'Der Vorschlag steht im Text: Übernehmen oder Ablehnen.'
          : `${pending.length} Vorschläge stehen im Text: Übernehmen oder Ablehnen.`);
        return;
      }
      if (!pending.length) {
        activeProposal = null;
        // Keep a hint about what the next suggestion will cover.
        const kind = root.querySelector('[data-proposal-status]')?.dataset.kind;
        if (kind !== 'hint' && kind !== 'error') setStatus(legacyCount ? `${legacyCount} ältere lokale Vorschläge.` : 'Keine offenen Vorschläge.');
        return;
      }
      cards.forEach(p => renderProposal(p, context()));
      const current = context();
      const freshCount = cards.filter(p => proposalCanAccept(p, current, where(p, current))).length;
      const waiting = cards.length === 1 ? '1 offener Vorschlag' : `${cards.length} offene Vorschläge`;
      setStatus(freshCount === cards.length
        ? `${waiting}.`
        : `${waiting}. Vorschläge für eine frühere Fassung lassen sich nicht mehr übernehmen.`,
      freshCount === cards.length ? '' : 'warning');
    } catch (err) {
      if (visible()) setStatus(`Vorschläge konnten nicht geladen werden (${err.message}).`, 'error');
    }
  }

  async function generate(isCurrent = () => true, signal) {
    if (!isCurrent()) return;
    const c = context();
    if (!c || generating.has(c.id)) return;
    const revision = opening;
    const visible = () => revision === opening && !root.hidden && context()?.id === c.id && isCurrent();
    const saved = targetFor(c);
    const instruction = root?.querySelector('[data-proposal-instruction]')?.value.trim() || '';
    const shownModel = modelChoice;
    if (saved.unmapped) { setStatus('Bitte die Stelle noch einmal genau markieren.', 'error'); return; }
    if (saved.empty) { setStatus('Das Dokument enthält noch keinen Text.', 'error'); return; }
    if (saved.text !== c.content) {
      setStatus('Der Text hat sich geändert. Bitte noch einmal markieren.', 'error');
      return;
    }
    if (saved.end - saved.start > 12000) {
      setStatus('Das ist zu viel Text auf einmal. Markiere bitte den Teil, der sich ändern soll.', 'error');
      return;
    }
    if (!instruction) { setStatus('Beschreibe zuerst die gewünschte Änderung.', 'error'); return; }
    generating.add(c.id);
    syncGenerateButton();
    try {
      setStatus('Aktuellen Text speichern …');
      const savedOk = await save?.({ silent: true });
      if (!visible()) return;
      const latest = context();
      if (savedOk === false || latest.content !== saved.text) {
        setStatus('Das Dokument ließ sich nicht sicher speichern. Dein Text bleibt im Editor erhalten.', 'error');
        return;
      }
      const {choice, error} = await refreshModel(signal);
      if (!visible() || signal?.aborted) return;
      if (!choice) { setStatus(error, 'error'); return; }
      if (!shownModel || ['provider', 'model', 'base_url'].some(key => shownModel[key] !== choice[key])) {
        setStatus('Prüfe das angezeigte Chatmodell und starte den Vorschlag erneut.');
        return;
      }
      if (context()?.revision !== latest.revision || context()?.content !== latest.content) {
        setStatus('Das Dokument wurde geändert. Prüfe den markierten Text und starte den Vorschlag erneut.', 'error');
        return;
      }
      setStatus('Vorschlag wird erstellt …');
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(c.id)}/proposals`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, signal,
        body: JSON.stringify(buildProposalRequest({ selection: saved, instruction, revision: latest.revision, model: choice })),
      });
      if (res.status === 409) {
        if (!visible()) return;
        await refreshModel();
        throw new Error('Dokument oder Modellauswahl hat sich geändert. Prüfe das angezeigte Modell und versuche es erneut.');
      }
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const proposal = await res.json();
      if (!visible()) {
        if (!root.hidden && context()?.id === c.id) await refresh();
        return;
      }
      listing++;
      pendingById.set(proposal.id, proposal);
      if (placeInText(context(), [...(inText.get(c.id)?.list || []), proposal]).has(proposal.id)) {
        setStatus('Der Vorschlag steht jetzt im Text: alt durchgestrichen, neu markiert.');
        labelOpenButton((inText.get(c.id)?.list || []).length);
        // On a phone the text needs the room; the suggestion explains itself there.
        if (window.matchMedia?.('(max-width: 600px)').matches) close();
      } else {
        renderProposal(proposal, context());
        setStatus('Prüfe beide Fassungen, bevor du den Vorschlag übernimmst.');
      }
    } catch (err) {
      if (visible()) setStatus(`Vorschlag fehlgeschlagen: ${err.message}`, 'error');
    } finally {
      generating.delete(c.id);
      if (panelDocument === c.id) {
        if (signal?.aborted && revision === opening && !root.hidden) setStatus('');
        syncGenerateButton();
      }
    }
  }

  async function accept() {
    if (proposalActionInFlight) return;
    let c = context();
    const p = activeProposal;
    // Typing is saved a moment later; save now so a suggestion can be taken right away.
    if (c && p && c.content !== c.savedContent && Object.hasOwn(c, 'savedContent') && where(p, c)) {
      proposalActionInFlight = true;
      try { await save?.({ silent: true }); } finally { proposalActionInFlight = false; }
      if (context()?.id !== c.id) return;
      c = context();
    }
    const place = c && p ? where(p, c) : null;
    if (!c || !p || !proposalCanAccept(p, c, place)) {
      if (root?.hidden !== false) { await syncHidden(); return; }
      await refresh();
      if (context()?.id === c?.id) {
        setStatus('Der Text hat sich geändert. Deine Eingaben bleiben im Editor. Bitte fordere einen neuen Vorschlag an.', 'error');
      }
      return;
    }
    const acceptedBase = { revision: c.revision, content: c.content };
    proposalActionInFlight = true;
    setStatus('Vorschlag wird übernommen …');
    try {
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(c.id)}/proposals/${encodeURIComponent(p.id)}/accept`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        // The server replaces exactly this place in exactly this saved text, or refuses.
        body: JSON.stringify({ expected_revision: String(c.revision ?? ''), start: place.start, end: place.end }),
      });
      if (res.status === 409) throw new Error('Das Dokument wurde geändert. Dein aktueller Text bleibt erhalten.');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const doc = await res.json();
      const latest = getDocumentState?.(c.id);
      const unchangedDuringRequest = latest && latest.revision === acceptedBase.revision
        && latest.content === acceptedBase.content;
      if (unchangedDuringRequest) apply?.(doc, c.id, p);
      activeProposal = null;
      if (context()?.id !== c.id) return;
      if (root?.hidden !== false) { await syncHidden(); return; }
      await refresh();
      if (context()?.id !== c.id || root.hidden) return;
      setStatus(unchangedDuringRequest
        ? 'Vorschlag übernommen und gespeichert.'
        : 'Der Vorschlag wurde serverseitig übernommen. Deine währenddessen vorgenommenen Eingaben bleiben lokal erhalten; wegen des Versionskonflikts ist ein Abgleich erforderlich.',
      unchangedDuringRequest ? '' : 'warning');
    } catch (err) {
      if (context()?.id === c.id && !root.hidden) {
        await refresh();
        if (context()?.id === c.id && !root.hidden) setStatus(`Übernehmen fehlgeschlagen: ${err.message}`, 'error');
      }
    } finally {
      proposalActionInFlight = false;
    }
  }

  async function discard() {
    if (proposalActionInFlight) return;
    const c = context();
    const p = activeProposal;
    if (!c || !p) return;
    proposalActionInFlight = true;
    try {
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(c.id)}/proposals/${encodeURIComponent(p.id)}`, {
        method: 'DELETE', credentials: 'same-origin',
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      activeProposal = null;
      if (context()?.id !== c.id) return;
      if (root?.hidden !== false) { await syncHidden(); return; }
      await refresh();
      if (context()?.id === c.id && !root.hidden) setStatus('Vorschlag verworfen.');
    } catch (err) {
      if (context()?.id === c.id && root && !root.hidden) setStatus(`Verwerfen fehlgeschlagen: ${err.message}`, 'error');
    }
    finally { proposalActionInFlight = false; }
  }

  // The place of a suggestion in the current text, or null. It starts where the
  // suggestion was made (same saved text) and follows each change from there.
  function where(p, c) {
    if (!p || !c) return null;
    const key = `${c.id}\u0000${p.id}`;
    const content = String(c.content ?? '');
    let anchor = anchors.get(key);
    if (!anchor) {
      const base = typeof c.savedContent === 'string' ? c.savedContent : content;
      if (String(c.revision ?? '') !== String(p.revision ?? '')
        || base.slice(Number(p.start), Number(p.end)) !== String(p.original ?? '') || !p.original) return null;
      anchor = { start: Number(p.start), end: Number(p.end), base };
    }
    const place = shiftRange(anchor, anchor.base, content);
    if (!place || content.slice(place.start, place.end) !== String(p.original)) {
      anchors.delete(key);
      return null;
    }
    anchors.set(key, { ...place, base: content });
    return place;
  }

  // Suggestions for the writing view: shown in the text where they still apply.
  function placeInText(c, pending) {
    if (!c || !showInText) return new Set();
    const located = [];
    for (const p of pending) {
      pendingById.set(p.id, p);
      const at = where(p, c);
      if (at) located.push({ ...p, start: at.start, end: at.end });
    }
    const shown = showInText(c.id, located);
    if (!shown) { inText.delete(c.id); return new Set(); }
    inText.set(c.id, { list: pending, shown: new Set(shown) });
    return new Set(shown);
  }

  // Panel closed: fetch the open suggestions, show them in the text, and open
  // the panel only for those that no longer fit the text.
  async function syncHidden() {
    const c = context();
    if (!c) return;
    const request = ++syncing;
    const pending = await pendingFor(c.id);
    if (!pending || request !== syncing || context()?.id !== c.id) return;
    if (root?.isConnected && !root.hidden) { await refresh(); return; }
    labelOpenButton(pending.length + (getLegacySuggestions?.(c.id)?.length || 0));
    const shown = placeInText(context(), pending);
    const rest = pending.filter(p => !shown.has(p.id));
    if (rest.length && dismissed.get(c.id) !== rest.map(p => p.id).join()) open('');
  }

  async function acceptAll() {
    const c = context();
    const shown = c && inText.get(c.id);
    if (!c || !shown?.shown.size || proposalActionInFlight) return;
    proposalActionInFlight = true;
    try {
      if (c.content !== c.savedContent && Object.hasOwn(c, 'savedContent')) await save?.({ silent: true });
      const base = context();
      if (base?.id !== c.id) return;
      const items = [...shown.shown].map(id => ({ id, place: pendingById.get(id) && where(pendingById.get(id), base) }))
        .filter(item => item.place).map(({ id, place }) => ({ id, start: place.start, end: place.end }));
      if (!items.length) return;
      const res = await fetch(`${apiBase}/api/myai/documents/${encodeURIComponent(c.id)}/proposals/accept-all`, {
        method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items, expected_revision: String(base.revision ?? '') }),
      });
      if (res.status === 409) throw new Error('Das Dokument wurde geändert. Dein aktueller Text bleibt erhalten.');
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      const result = await res.json();
      const latest = getDocumentState?.(c.id);
      if (latest && latest.revision === base.revision && latest.content === base.content) apply?.(result.document, c.id, null);
      if (result.skipped?.length && root && !root.hidden) {
        setStatus(`${result.skipped.length} Vorschläge passten nicht mehr zum Text und bleiben offen.`, 'warning');
      }
    } catch (err) {
      if (root && !root.hidden) setStatus(`Übernehmen fehlgeschlagen: ${err.message}`, 'error');
    } finally {
      proposalActionInFlight = false;
    }
    if (context()?.id === c.id) await (root?.hidden === false ? refresh() : syncHidden());
  }

  // A button in the text: "Übernehmen", "Ablehnen", "Alle übernehmen", "Alle ablehnen".
  async function decide(action, id) {
    const c = context();
    if (!c) return;
    if (action === 'acceptAll') return acceptAll();
    if (action === 'rejectAll') {
      for (const key of [...(inText.get(c.id)?.shown || [])]) {
        if (context()?.id !== c.id) return;
        activeProposal = pendingById.get(key);
        await discard();
      }
      return;
    }
    activeProposal = pendingById.get(id) || null;
    if (!activeProposal) return;
    if (action === 'accept') await accept();
    else await discard();
  }

  // Text marked in the writing view, as a range of the Markdown source.
  function setSelection(id, selection) {
    if (!id) return;
    if (!selection || selection.collapsed) { selectionByDoc.delete(id); return; }
    selectionByDoc.set(id, selection.unmapped
      ? { unmapped: true, writing: true, text: selection.text }
      : { start: selection.start, end: selection.end, text: selection.text, writing: true });
  }

  function rememberSelection() {
    const c = context();
    const ta = document.getElementById('doc-editor-textarea');
    if (!c || !ta) return;
    // A click into the text without marking means: no selection any more.
    if (ta.selectionStart === ta.selectionEnd) selectionByDoc.delete(c.id);
    else selectionByDoc.set(c.id, { start: ta.selectionStart, end: ta.selectionEnd, text: ta.value });
  }

  // Waiting suggestions show up without asking: the area opens when the
  // document has any, unless the person closed it for exactly these.
  async function onDocumentChange() {
    const c = context();
    if (!c) return;
    if (root?.isConnected && !root.hidden) {
      bindPanel(c.id);
      await refresh();
      return;
    }
    const request = ++counting;
    labelOpenButton(0);
    if (showInText) { await syncHidden(); return; }
    const pending = await pendingFor(c.id);
    if (!pending || request !== counting || context()?.id !== c.id || (root?.isConnected && !root.hidden)) return;
    labelOpenButton(pending.length + (getLegacySuggestions?.(c.id)?.length || 0));
    if (pending.length && dismissed.get(c.id) !== pending.map(p => p.id).join()) open('');
  }

  // A suggestion from the chat for the open document appears at once.
  function show(id) {
    const c = context();
    if (!c || c.id !== id) return false;
    if (root?.isConnected && !root.hidden) {
      bindPanel(c.id);
      void refresh();
      return true;
    }
    if (showInText) { void syncHidden(); return true; }
    return open('');
  }

  // The text changed from elsewhere (MyAI, another device, undo): place the known suggestions again.
  let relocating = null;
  function relocate() {
    const c = context();
    const known = c && inText.get(c.id);
    if (!known) return;
    placeInText(c, known.list);
    // A suggestion whose place was changed is shown as no longer fitting (after a short pause).
    clearTimeout(relocating);
    relocating = setTimeout(() => {
      if (context()?.id !== c.id) return;
      void (root?.isConnected && !root.hidden ? refresh() : syncHidden());
    }, 250);
  }

  return { open, close, refresh, rememberSelection, onDocumentChange, getSelection, show, decide, setSelection, relocate };
}

export default { createDocumentCollaboration };
