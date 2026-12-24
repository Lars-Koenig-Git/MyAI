// Costs, open source and privacy of every AI provider and search service, as short facts on a card and
// the details behind a tap. The facts come from app/service_info.json (served with the product profile);
// nothing is worded or guessed here. Wherever the official pages are not clear it says so.

export const NO_STATEMENT = 'Keine klare Angabe';

const ICON = {
  geraet: '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',
  kein_training: '<path d="M1 12s4-8 11-8 11 8 11 8-4 8-11 8-11-8-11-8z"/><circle cx="12" cy="12" r="3"/>',
  training: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><line x1="12" y1="9" x2="12" y2="13"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  unklar: '<circle cx="12" cy="12" r="10"/><path d="M9.1 9a3 3 0 0 1 5.8 1c0 2-3 3-3 3"/><line x1="12" y1="17" x2="12.01" y2="17"/>',
  haengt_ab: '<line x1="4" y1="21" x2="4" y2="14"/><line x1="4" y1="10" x2="4" y2="3"/><line x1="12" y1="21" x2="12" y2="12"/><line x1="12" y1="8" x2="12" y2="3"/><line x1="20" y1="21" x2="20" y2="16"/><line x1="20" y1="12" x2="20" y2="3"/><line x1="1" y1="14" x2="7" y2="14"/><line x1="9" y1="8" x2="15" y2="8"/><line x1="17" y1="16" x2="23" y2="16"/>',
  open: '<polyline points="16 18 22 12 16 6"/><polyline points="8 6 2 12 8 18"/>',
  chevron: '<polyline points="6 9 12 15 18 9"/>',
};

function icon(name) {
  const span = document.createElement('span');
  span.className = 'myai-fact-icon';
  span.setAttribute('aria-hidden', 'true');
  span.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${ICON[name]}</svg>`;
  return span;
}

function create(tag, className = '', text = '') {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text) node.textContent = text;
  return node;
}

const COST = {
  kostenlos: () => 'Kostenlos',
  kostenlos_bis: cost => `Kostenlos bis ${cost.detail}`,
  kostenlos_teils: () => 'Einige Modelle kostenlos',
  verbrauch: () => 'Nach Verbrauch',
  abo: () => 'Abo',
  keine_angabe: () => `${NO_STATEMENT} zu den Kosten`,
};

const DEPENDS = {modell: 'Modell', tarif: 'Tarif', server: 'Server'};

export function costText(service) {
  return service.kosten.map(cost => COST[cost.art](cost)).join(' · ');
}

export function privacyText(service) {
  const privacy = service.datenschutz;
  return {
    geraet: 'Bleibt auf deinem Gerät',
    kein_training: 'Sieht deine Eingaben, kein Training',
    training: 'Darf deine Eingaben weiterverwenden',
    unklar: `${NO_STATEMENT} zum Datenschutz`,
    haengt_ab: `Datenschutz hängt vom ${DEPENDS[privacy.haengt_ab_von]} ab`,
  }[privacy.stufe];
}

function openText(service) {
  if (service.open_source.wert === 'ja') return 'Open Source';
  if (service.offene_modelle.wert === 'ja') return 'Offene Modelle';
  if (service.offene_modelle.wert === 'teils') return 'Auch offene Modelle';
  return '';
}

// The few short facts of a card: cost, privacy and (only where it is true) open source.
function factChips(service) {
  const chips = [];
  const cost = create('span', 'myai-fact myai-fact-cost', costText(service));
  chips.push(cost);
  const privacy = create('span', 'myai-fact myai-fact-privacy');
  privacy.dataset.level = service.datenschutz.stufe;
  privacy.append(icon(service.datenschutz.stufe), privacyText(service));
  chips.push(privacy);
  const open = openText(service);
  if (open) {
    const chip = create('span', 'myai-fact myai-fact-open');
    chip.append(icon('open'), open);
    chips.push(chip);
  }
  return chips;
}

function row(label, value) {
  const wrap = create('div', 'myai-service-row');
  const term = create('dt', '', label);
  const description = create('dd');
  if (typeof value === 'string') description.textContent = value;
  else description.append(...value);
  wrap.append(term, description);
  return wrap;
}

function link(text, href) {
  const anchor = create('a', '', text);
  anchor.href = href;
  anchor.target = '_blank';
  anchor.rel = 'noopener noreferrer';
  return anchor;
}

function dateText(iso) {
  const date = new Date(`${iso}T12:00:00`);
  return Number.isFinite(date.getTime()) ? date.toLocaleDateString('de-DE', {day: 'numeric', month: 'long', year: 'numeric'}) : iso;
}

function optOutText(off) {
  if (off.moeglich === 'keine_angabe') return off.wo ? `${NO_STATEMENT}. ${off.wo}` : `${NO_STATEMENT}.`;
  return `${off.moeglich === 'ja' ? 'Ja.' : 'Nicht nötig.'} ${off.wo}`;
}

function costRows(service) {
  const line = cost => [COST[cost.art](cost), cost.detail && cost.art !== 'kostenlos_bis' ? `: ${cost.detail}` : ''].join('');
  return service.kosten.map(cost => line(cost)).join('. ');
}

function openRows(service) {
  const rows = [];
  const {open_source: source, offene_modelle: models} = service;
  if (source.wert === 'ja' || source.zusatz) {
    rows.push(row('Open Source', source.wert === 'ja' ? `Ja. ${source.zusatz}`.trim() : `${NO_STATEMENT} für diesen Dienst. ${source.zusatz}`));
  }
  if (models.wert !== 'keine_angabe') rows.push(row('Offene Modelle', `${models.wert === 'ja' ? 'Ja.' : 'Zum Teil.'} ${models.zusatz}`));
  return rows;
}

// „Was erfährt …?“: what is sent, how long it stays, where, how to switch training off, links, and when it was checked.
export function serviceDetails(service, label) {
  const privacy = service.datenschutz;
  const panel = create('div', 'myai-service-details');
  panel.append(create('strong', 'myai-service-question', service.eigener_betrieb ? 'Was passiert mit deinen Eingaben?' : `Was erfährt ${label}?`));
  const list = create('dl', 'myai-service-list');
  list.append(
    row('Training', privacy.training),
    row('Gesendet', privacy.gesendet),
    row('Gespeichert', privacy.speicherdauer),
    row('Land', privacy.land),
    row('Training abschalten', optOutText(privacy.abschalten)),
    row('Kosten', costRows(service)),
    ...openRows(service),
  );
  panel.appendChild(list);
  const links = [['datenschutz', 'Datenschutz'], ['preise', 'Preise'], ['bedingungen', 'Bedingungen']]
    .filter(([key]) => service.links[key]).map(([key, text]) => link(text, service.links[key]));
  if (links.length) panel.appendChild(create('p', 'myai-service-links')).append(...links);
  const checked = service.eigener_betrieb ? `Zuletzt nachgesehen am ${dateText(service.geprueft)}.`
    : `Zuletzt nachgesehen am ${dateText(service.geprueft)}. Das ist die Angabe des Anbieters und kann sich ändern. Sie gilt für den Zugang mit Schlüssel, den MyAI nutzt, nicht für die Chat-App des Anbieters.`;
  panel.appendChild(create('p', 'myai-service-checked', checked));
  return panel;
}

// The row of facts; tapping it opens the details right below.
export function serviceFacts(service, label) {
  const facts = create('details', 'myai-service-facts');
  facts.dataset.service = service.id;
  const summary = create('summary', 'myai-service-summary');
  const chips = create('span', 'myai-service-chips');
  chips.append(...factChips(service));
  const chevron = icon('chevron');
  chevron.classList.add('myai-service-chevron');
  summary.append(chips, chevron);
  facts.append(summary, serviceDetails(service, label));
  return facts;
}

export function servicesOf(info) {
  return new Map((info?.dienste || []).map(service => [service.id, service]));
}

// Each group of an area, with its services; the cards inside stay in the order the caller gives.
export function areaGroups(info, areaId) {
  const area = (info?.bereiche || []).find(item => item.id === areaId);
  if (!area) return {sentence: '', groups: []};
  return {
    sentence: area.satz,
    groups: area.gruppen.map(group => ({...group, services: (info.dienste || []).filter(service => service.gruppe === group.id)})),
  };
}
