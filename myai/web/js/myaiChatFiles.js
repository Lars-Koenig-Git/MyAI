// Die Karte einer fertigen Datei (Excel, Folien, Word, PDF): Name, Art, Vorschau, „Herunterladen“; unter „⋯“ in ein
// Projekt speichern und „Rückgängig“. Gespeichert liegt die Datei schon unter „Dateien“; jede Fassung behält ihre Karte.
import { protocolEntries } from './myaiChatConfirmations.js?v=20261223v51';
import { choiceMenu, saveUrl } from './myaiDownload.js?v=20261223v51';

const PROTOCOL = '/api/myai/assistant/protocol/';
const uploadId = /^[a-f0-9]{32}\.[a-z]{3,4}$/;
const entryId = /^[a-f0-9]{32}$/;
const KINDS = {xlsx: 'Excel-Tabelle', pptx: 'Folien', docx: 'Word-Datei', pdf: 'PDF'};

function element(tag, text, className) {
  const node = document.createElement(tag);
  if (text) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const amount = (count, one, many) => `${count.toLocaleString('de-DE')} ${count === 1 ? one : many}`;

function sizeText(bytes) {
  return bytes >= 1024 * 1024 ? `${(bytes / 1024 / 1024).toLocaleString('de-DE', {maximumFractionDigits: 1})} MB`
    : `${Math.max(1, Math.round(bytes / 1024)).toLocaleString('de-DE')} KB`;
}

function meta(file, preview) {
  const parts = [KINDS[file.format]];
  if (preview.type === 'table') parts.push(amount(preview.count, 'Zeile', 'Zeilen'));
  if (preview.type === 'table' && preview.sheets > 1) parts.push(amount(preview.sheets, 'Blatt', 'Blätter'));
  if (preview.type === 'slides') parts.push(amount(preview.count, 'Folie', 'Folien'));
  if (preview.pages) parts.push(amount(preview.pages, 'Seite', 'Seiten'));
  parts.push(sizeText(file.size));
  if (file.version > 1) parts.push(`Fassung ${file.version}`);
  return parts.join(' · ');
}

function tablePreview(preview) {
  const box = element('div', '', 'myai-file-preview myai-file-table');
  const table = element('table');
  const row = (cells, tag, className) => {
    const line = element('tr', '', className);
    cells.forEach((cell, index) => line.append(element(tag, cell, preview.right?.[index] ? 'myai-file-right' : '')));
    return line;
  };
  const head = element('thead');
  head.append(row(preview.header, 'th'));
  const body = element('tbody');
  for (const cells of preview.rows) body.append(row(cells, 'td'));
  if (preview.sum) body.append(row(preview.sum, 'td', 'myai-file-sum'));
  table.append(head, body);
  box.append(table);
  const hidden = preview.count - preview.rows.length;
  if (hidden > 0) box.append(element('p', `… ${amount(hidden, 'weitere Zeile', 'weitere Zeilen')}`, 'myai-chat-card-meta'));
  return box;
}

function slidesPreview(preview) {
  const box = element('div', '', 'myai-file-preview');
  const slide = element('div', '', 'myai-file-slide');
  slide.append(element('strong', preview.title), element('span', preview.subtitle));
  const list = element('ol', '', 'myai-file-titles');
  list.start = 2;
  for (const title of preview.titles) list.append(element('li', title));
  box.append(slide, list);
  if (preview.count > preview.titles.length + 1) box.append(element('p', '…', 'myai-chat-card-meta'));
  return box;
}

function pagePreview(preview) {
  const box = element('div', '', 'myai-file-preview myai-file-page');
  box.append(element('strong', preview.title));
  for (const line of preview.lines) box.append(element('p', line.text, line.head ? 'myai-file-head' : ''));
  return box;
}

const PREVIEWS = {table: tablePreview, slides: slidesPreview, page: pagePreview};

async function json(response) {
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(typeof data.detail === 'string' ? data.detail : 'Das ging nicht.');
  return data;
}

const usable = file => file && file.kind === 'file' && uploadId.test(file.id || '') && Object.hasOwn(KINDS, file.format)
  && Object.hasOwn(PREVIEWS, file.preview?.type) && typeof file.name === 'string';

function fileCard(file, log, isActive) {
  const card = element('section', '', 'myai-chat-card myai-file-card');
  card.dataset.fileId = file.id;
  const head = element('div', '', 'myai-file-head-row');
  const names = element('div', '', 'myai-file-names');
  names.append(element('h3', file.name), element('p', meta(file, file.preview), 'myai-chat-card-meta'));
  head.append(names);
  const status = element('p', '', 'myai-chat-card-meta myai-file-status');
  status.setAttribute('role', 'status');
  const actions = element('div', '', 'myai-file-actions');
  const download = element('button', 'Herunterladen', 'myai-file-download');
  download.type = 'button';
  download.addEventListener('click', () => {
    status.textContent = '';
    saveUrl(`/api/upload/${file.id}`, file.name, {tell: (text, failed) => {
      if (failed) status.textContent = text;
      else import('./ui.js?v=20261223v51').then(ui => ui.showToast(text, 5000));
    }}).catch(() => {});
  });
  const more = element('button', '⋯', 'myai-file-more');
  more.type = 'button';
  more.setAttribute('aria-label', `Mehr zu „${file.name}“`);
  more.setAttribute('aria-haspopup', 'menu');
  actions.append(download, more);

  let entry = null;  // the protocol entry while „Rückgängig“ is possible
  const takenBack = () => {
    entry = null;
    card.classList.add('myai-file-undone');
    actions.hidden = true;
    status.textContent = 'Rückgängig gemacht';
  };
  const undo = async () => {
    try {
      await json(await fetch(PROTOCOL + entry + '/undo', {method: 'POST'}));
      if (isActive()) takenBack();
    } catch (error) {
      if (isActive()) status.textContent = error.message;
    }
  };
  const save = async project => {
    try {
      await json(await fetch(`/api/projects/${encodeURIComponent(project.id)}/sources`, {method: 'POST',
        headers: {'Content-Type': 'application/json'}, body: JSON.stringify({kind: 'file', reference: file.id})}));
      if (isActive()) status.textContent = `Im Projekt „${project.name}“ gespeichert.`;
    } catch (error) {
      if (isActive()) status.textContent = error.message;
    }
  };
  const chooseProject = async () => {
    try {
      const projects = (await json(await fetch('/api/projects', {cache: 'no-store'}))).filter(project => project.id);
      if (!isActive()) return;
      if (!projects.length) { status.textContent = 'Du hast noch kein Projekt.'; return; }
      choiceMenu(more, projects.slice(0, 12).map(project => ({label: project.name, run: () => save(project)})),
        {label: 'In welches Projekt?', title: 'In welches Projekt?', sheet: true});
    } catch (error) {
      if (isActive()) status.textContent = error.message;
    }
  };
  more.addEventListener('click', () => {
    choiceMenu(more, [
      {label: 'In Projekt speichern …', run: chooseProject},
      ...(entry ? [{label: 'Rückgängig', run: undo}] : []),
    ], {label: `„${file.name}“`, sheet: true});
  });

  card.append(head, PREVIEWS[file.preview.type](file.preview));
  if (file.note) card.append(element('p', file.note, 'myai-chat-card-meta'));
  card.append(actions, status);
  if (file.undone === true) takenBack();
  else if (entryId.test(log?.id || '')) {
    void protocolEntries(undefined, [log.id]).then(entries => {
      const found = entries?.find(item => item.id === log.id);
      if (!found || !isActive()) return;
      if (found.can_undo) entry = log.id;
      else if (found.status === 'rückgängig gemacht') takenBack();
    });
  }
  return card;
}

export function mountFileCards(wrap, toolEvents, {isActive = () => true} = {}) {
  if (!wrap) return;
  for (const event of toolEvents || []) {
    const file = event?.exit_code === 0 ? event.chat_cards : null;
    if (!usable(file) || wrap.querySelector(`[data-file-id="${file.id}"]`)) continue;
    wrap.append(fileCard(file, event.myai_log, isActive));
  }
}
