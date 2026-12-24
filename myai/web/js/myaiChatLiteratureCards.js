// Fachliteratur (Literatur 1): the works a literature search found, as cards under the answer.
// Titles, names and journals come from OpenAlex: they are only ever set as text; links only as https.
// Literatur 3: ``collect`` (myaiChatLiteratureCollect.js) adds „Zur Sammlung“ to each work.
const MAX_WORKS = 5;
const COUNT = new Intl.NumberFormat('de-DE');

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

function link(text, href, className) {
  const node = element('a', text, className);
  node.setAttribute('href', href);
  node.setAttribute('target', '_blank');
  node.setAttribute('rel', 'noopener noreferrer');
  return node;
}

const plain = (value, limit) => (typeof value === 'string' ? value.trim().slice(0, limit) : '');

function workItem(work, collect) {
  const item = element('li', '', 'myai-chat-card-item myai-literature-work');
  const title = plain(work.title, 300) || 'Ohne Titel';
  const target = safeLink(work.url) || safeLink(work.doi);
  item.append(target ? link(title, target, 'myai-chat-card-title') : element('strong', title, 'myai-chat-card-title'));
  const year = Number.isInteger(work.year) ? String(work.year) : '';
  item.append(element('p', [plain(work.authors, 120), year, plain(work.journal, 200)].filter(Boolean).join(' · '),
    'myai-chat-card-meta'));
  const facts = element('p', '', 'myai-chat-card-meta myai-literature-facts');
  const cited = Number.isInteger(work.cited_by) && work.cited_by >= 0 ? work.cited_by : 0;
  facts.append(element('span', cited === 1 ? '1-mal zitiert' : `${COUNT.format(cited)}-mal zitiert`));
  const doi = safeLink(work.doi);
  if (doi) facts.append(link('DOI', doi));
  const free = safeLink(work.free_url);
  if (free) facts.append(link('frei lesbar', free, 'myai-literature-free'));
  item.append(facts);
  if (work.preprint === true) {
    const warning = element('p', '⚠ Preprint, nicht begutachtet', 'myai-literature-preprint');
    item.append(warning);
  }
  if (collect) item.append(collect.workButton(work));
  return item;
}

export function mountLiteratureCards(wrap, toolEvents, {collect = null} = {}) {
  const results = (toolEvents || []).filter(event => event?.exit_code === 0 && event.chat_cards?.kind === 'literature');
  for (const {chat_cards: cards} of results) {
    const works = (Array.isArray(cards.works) ? cards.works : []).filter(work => work && typeof work === 'object')
      .slice(0, MAX_WORKS);
    const card = element('section', '', 'myai-chat-card myai-literature-card');
    card.append(element('h3', 'Fachliteratur'));
    // Literatur 2: MyAI searched with its own (mostly English) words for the question and says which.
    const query = plain(cards.query, 200);
    if (query) card.append(element('p', `Gesucht mit: ${query}`, 'myai-chat-card-meta myai-literature-query'));
    if (works.length) {
      const list = element('ul', '', 'myai-chat-card-list');
      list.append(...works.map(work => workItem(work, collect)));
      card.append(list);
    } else {
      card.append(element('p', plain(cards.note, 300) || 'Keine Treffer.', 'myai-chat-card-meta'));
    }
    const more = Number.isInteger(cards.total) ? cards.total - works.length : 0;
    if (works.length && more > 0) {
      card.append(element('p', more === 1 ? '1 weiterer Treffer' : `${COUNT.format(more)} weitere Treffer`,
        'myai-chat-card-meta'));
    }
    wrap.append(card);
  }
  return results.length > 0;
}
