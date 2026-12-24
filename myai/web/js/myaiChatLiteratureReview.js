// Literaturrecherche (Literatur 2): the cards of the mode under an answer.
// - a plan that is ready: the button „Starten“ (with one more question from about 1 $),
//   only at the last message of the chat; the server takes question and period from its stored card,
//   and the search strings, unless the person changed them here;
//   a plan that came from another device starts only there (N1 a)
// - a plan with questions back: the next message in this mode carries the id of the card as its answer
// - a run that did not finish: what was found so far
// - a finished report: „Ins Projekt übernehmen“ (Literatur 3, ``collect`` from myaiChatLiteratureCollect.js)
// Titles, names and journals come from OpenAlex: they are only ever set as text; links only as https.
import { about } from './myaiCosts.js?v=20261223v51';
import { fitText, reliabilityNode } from './myaiProjectLiterature.js?v=20261223v51';

const PLAN = 'literature_plan';
const REVIEW = 'literature_review';
const SHOWN_WORKS = 10;
const COUNT = new Intl.NumberFormat('de-DE');
const EURO = 0.9;  // the card carries the estimate in euros (literature_review.py); MyAI writes dollars

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function safeLink(value) {
  if (typeof value !== 'string' || value.length > 2048) return '';
  try {
    const url = new URL(value);
    return url.protocol === 'https:' && !url.username && !url.password ? url.href : '';
  } catch (_) {
    return '';
  }
}

const plain = (value, limit) => (typeof value === 'string' ? value.trim().slice(0, limit) : '');
const whole = value => (Number.isInteger(value) && value >= 0 ? value : 0);

function literatureEvent(toolEvents) {
  return (toolEvents || []).filter(event => {
    const card = event?.chat_cards;
    return card && typeof card === 'object' && (card.kind === PLAN || card.kind === REVIEW);
  }).at(-1) || null;
}

/** The card of the mode an answer carries: the last one of its tool results, or null. */
export function literatureCard(toolEvents) {
  return literatureEvent(toolEvents)?.chat_cards || null;
}

/** A finished report: its answer gets „Als Dokument speichern“ like a research report. */
export function isLiteratureReport(metadata) {
  const card = literatureCard(metadata?.tool_events);
  return card?.kind === REVIEW && card.state === 'done';
}

/** The id of the question card the chat ends with, so the next message of the mode is its answer. */
export function openLiteratureQuestion(box) {
  const last = [...(box?.querySelectorAll('[data-myai-message-id]') || [])].at(-1)?.dataset.myaiMessageId;
  const asked = [...(box?.querySelectorAll('[data-myai-literature-ask]') || [])]
    .find(node => node.dataset.myaiMessageId === last);
  return (last && asked?.dataset.myaiLiteratureAsk) || '';
}

/** „Starten“ stays only at the plan the chat ends with; an older plan is past. */
export function refreshLiteraturePlans(box) {
  const last = [...(box?.querySelectorAll('[data-myai-message-id]') || [])].at(-1)?.dataset.myaiMessageId;
  for (const card of box?.querySelectorAll('.myai-literature-plan') || []) {
    card.hidden = !last || card.dataset.messageId !== last;
  }
}

/** „Damit suche ich“: the search strings of a plan, each in its own line, and a field to change them. */
function searchTerms(card) {
  const planned = (Array.isArray(card.searches) ? card.searches : [])
    .map(search => plain(search?.query, 200)).filter(Boolean);
  if (!planned.length) return {node: null, changed: () => null};
  const box = element('div', '', 'myai-literature-terms');
  box.append(element('strong', 'Damit suche ich:'));
  const list = element('ul');
  list.append(...planned.map(query => {
    const item = element('li', query);
    item.dataset.myaiUserContent = '';
    return item;
  }));
  const field = element('textarea', '', 'myai-literature-terms-field');
  field.setAttribute('aria-label', 'Suchen, eine je Zeile');
  field.dataset.myaiUserContent = '';
  field.hidden = true;
  const change = element('button', 'Suchwörter ändern', 'myai-literature-terms-change');
  change.type = 'button';
  change.addEventListener('click', () => {
    const open = field.hidden;
    field.hidden = !open;
    list.hidden = open;
    field.value = open ? planned.join('\n') : '';
    if (open) field.rows = planned.length + 1;
    change.textContent = open ? 'Vorschlag nehmen' : 'Suchwörter ändern';
    if (open) field.focus();
  });
  box.append(list, field, element('p', 'Jede Zeile ist eine Suche. AND: beides muss vorkommen. OR: eines reicht. '
    + 'NOT: darf nicht vorkommen. Wörter in "Anführungszeichen" müssen genau so zusammenstehen.', 'myai-chat-card-meta'), change);
  return {node: box, changed: () => {
    if (field.hidden) return null;
    const lines = field.value.split('\n').map(line => line.trim()).filter(Boolean);
    return lines.join('\n') === planned.join('\n') ? null : lines;
  }};
}

function planCard(card, messageId, {start, isActive, elsewhere = false}) {
  const section = element('section', '', 'myai-literature-plan');
  section.dataset.messageId = messageId;
  if (elsewhere) {
    // Planned on another device (device sync): it starts there, so that nothing is paid twice.
    section.append(element('p', 'Diese Recherche startest du auf dem Gerät, auf dem du sie geplant hast. '
      + 'Oder stell die Frage hier noch einmal.', 'myai-chat-card-meta'));
    return section;
  }
  const actions = element('div', '', 'myai-chat-card-actions');
  const go = element('button', 'Starten', 'confirm-btn confirm-btn-primary myai-literature-start');
  go.type = 'button';
  const note = element('p', '', 'myai-chat-card-meta');
  note.setAttribute('role', 'status');
  const terms = searchTerms(card);
  const run = async confirmed => {
    if (!isActive()) return;
    const searches = terms.changed();
    if (searches && !searches.length) { note.textContent = 'Schreib mindestens eine Suche.'; return; }
    for (const button of section.querySelectorAll('.confirm-btn')) button.disabled = true;
    // The chat draws the running turn; this card comes back only when nothing was stored.
    const sent = await start(card.id, confirmed, searches);
    if (sent === false && section.isConnected) {
      for (const button of section.querySelectorAll('.confirm-btn')) button.disabled = false;
    }
  };
  go.addEventListener('click', () => {
    if (card.confirm !== true) { void run(false); return; }
    // Asked once more from about 1 $ (the server wants this confirmation, too).
    note.textContent = `Diese Recherche kostet ${about((Number(card.euros) || 0) / EURO)}. Wirklich starten?`;
    const yes = element('button', 'Ja, starten', 'confirm-btn confirm-btn-primary myai-literature-confirm');
    yes.type = 'button';
    const no = element('button', 'Abbrechen', 'confirm-btn');
    no.type = 'button';
    yes.addEventListener('click', () => void run(true));
    no.addEventListener('click', () => { note.textContent = ''; actions.replaceChildren(go); go.focus(); });
    actions.replaceChildren(yes, no);
    yes.focus();
  });
  actions.append(go);
  section.append(...(terms.node ? [terms.node] : []), note, actions);
  return section;
}

function workItem(work) {
  const item = element('li', '', 'myai-chat-card-item');
  const title = plain(work.title, 300) || 'Ohne Titel';
  const target = safeLink(work.url) || safeLink(work.doi);
  if (target) {
    const link = element('a', title, 'myai-chat-card-title');
    link.setAttribute('href', target);
    link.setAttribute('target', '_blank');
    link.setAttribute('rel', 'noopener noreferrer');
    item.append(link);
  } else item.append(element('strong', title, 'myai-chat-card-title'));
  const year = Number.isInteger(work.year) ? String(work.year) : '';
  // Literatur 5: a work the run found over the citations of the best works, not with the search words.
  const found = work.snowball === true ? 'über Zitate gefunden' : '';
  item.append(element('p', [plain(work.authors, 120), year, plain(work.journal, 200), found].filter(Boolean).join(' · '),
    'myai-chat-card-meta'));
  if (work.preprint === true) item.append(element('p', '⚠ Preprint, nicht begutachtet', 'myai-literature-preprint'));
  // The same two lines as in the project's collection: how far the work carries, and whether it fits the question.
  item.append(reliabilityNode(work.reliability));
  const fit = fitText(work);
  if (fit) item.append(element('p', fit, 'myai-project-work-model'));
  if (plain(work.reason, 240)) item.append(element('p', `Grund von MyAI: ${plain(work.reason, 240)}`, 'myai-project-work-model'));
  return item;
}

function interimCard(card) {
  const section = element('section', '', 'myai-chat-card myai-literature-interim');
  section.append(element('h3', 'Zwischenstand der Literaturrecherche'));
  const searches = Array.isArray(card.searches) ? card.searches.length : 0;
  const counts = card.counts && typeof card.counts === 'object' ? card.counts : {};
  const facts = [
    searches === 1 ? '1 Suche' : `${searches} Suchen`,
    `${COUNT.format(whole(counts.found))} gefunden`,
    ...(Number.isInteger(counts.merged) ? [`${COUNT.format(whole(counts.merged))} verschiedene Arbeiten`] : []),
    ...(Number.isInteger(counts.rated) ? [`${COUNT.format(whole(counts.rated))} bewertet`] : []),
  ];
  section.append(element('p', facts.join(' · '), 'myai-chat-card-meta'));
  const works = (Array.isArray(card.works) ? card.works : []).filter(work => work && typeof work === 'object');
  if (works.length) {
    section.append(element('p', 'Bisher am passendsten:', 'myai-chat-card-meta'));
    const list = element('ul', '', 'myai-chat-card-list');
    list.append(...works.slice(0, SHOWN_WORKS).map(workItem));
    section.append(list);
    const more = works.length - SHOWN_WORKS;
    if (more > 0) section.append(element('p', more === 1 ? '1 weitere Arbeit' : `${more} weitere Arbeiten`, 'myai-chat-card-meta'));
  }
  section.append(element('p', 'Die Recherche wurde nicht beendet. Stell die Frage noch einmal, um sie neu zu starten.',
    'myai-chat-card-meta'));
  return section;
}

/**
 * Draws the card of the mode under a saved answer. ``start(id, confirmed, searches)`` sends the start as a chat turn
 * (``searches``: the search strings the person changed, else null)
 * and resolves to false when nothing was stored. Returns true when the answer belongs to the mode.
 */
export function mountLiteratureReview(wrap, message, {start, isActive, collect = null}) {
  const found = literatureEvent(message?.metadata?.tool_events);
  const card = found?.chat_cards;
  if (!card || typeof card.id !== 'string') return false;
  if (card.kind === PLAN && card.state === 'ask') wrap.dataset.myaiLiteratureAsk = card.id;
  else if (card.kind === PLAN && card.state === 'ready' && message.id) {
    wrap.append(planCard(card, message.id, {start, isActive, elsewhere: found.elsewhere === true}));
  }
  else if (card.kind === REVIEW && card.state !== 'done') wrap.append(interimCard(card));
  else if (card.kind === REVIEW && collect) wrap.append(collect.section(card.works));
  return true;
}
