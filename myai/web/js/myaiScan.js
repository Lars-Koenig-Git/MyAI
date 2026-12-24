// Dokument scannen (Kamera 1): photos of paper pages become one PDF.
// Light by design: pages are turned and cropped by hand, there is no automatic edge finding. The browser
// turns, crops and shrinks each page and hands plain JPEG pictures (no place or camera data) to
// /api/myai/scan, which only puts them into a PDF. Opened from the chat it is attached there (⋯: kept as a
// document), opened from Dokumente it is kept as a document.
// Pages stay while the page is open, so closing the view loses nothing.

const MAX_PAGES = 20;
const SIDE = 2000;        // longer side of a page in the PDF, in pixels (readable, a few hundred KB)
const WORK_SIDE = 2400;   // a page is kept this large while it is edited
const THUMB_SIDE = 360;

let styles = null;
const pages = [];
let removed = null;

function loadStyles() {
  styles ||= new Promise(resolve => {
    const link = document.createElement('link');
    link.id = 'myai-scan-styles';
    link.rel = 'stylesheet';
    link.href = '/static/css/scan.css?v=20261207v2';
    link.addEventListener('load', resolve);
    link.addEventListener('error', resolve);
    document.head.append(link);
  });
  return styles;
}

function toast(message) {
  if (window.uiModule?.showToast) window.uiModule.showToast(message);
  else if (window.showToast) window.showToast(message);
}

function canvasBlob(canvas, type, quality) {
  return new Promise(resolve => canvas.toBlob(resolve, type, quality));
}

async function decode(file) {
  if (typeof createImageBitmap === 'function') {
    try { return await createImageBitmap(file, {imageOrientation: 'from-image'}); } catch (_) {}
  }
  const url = URL.createObjectURL(file);
  try {
    const image = new Image();
    image.src = url;
    await image.decode();
    return image;
  } finally {
    URL.revokeObjectURL(url);
  }
}

// One page: the picture (at most WORK_SIDE), its quarter turns and the kept part (0–1 of the turned page).
async function readPage(file) {
  if (!/^image\/(?:jpeg|png|webp|gif|bmp)$/i.test(file?.type || '')) throw new Error('type');
  const picture = await decode(file);
  const width = picture.width || picture.naturalWidth, height = picture.height || picture.naturalHeight;
  if (!width || !height) throw new Error('empty');
  const scale = Math.min(1, WORK_SIDE / Math.max(width, height));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(width * scale));
  canvas.height = Math.max(1, Math.round(height * scale));
  canvas.getContext('2d').drawImage(picture, 0, 0, canvas.width, canvas.height);
  picture.close?.();
  return {picture: canvas, turns: 0, crop: {x: 0, y: 0, w: 1, h: 1}, thumb: ''};
}

function turnedSize(page) {
  const {width, height} = page.picture;
  return page.turns % 2 ? [height, width] : [width, height];
}

// The page as shown and sent: turned, cropped, at most `side` pixels on its longer side, on white.
export function renderPage(page, side, {whole = false} = {}) {
  const [width, height] = turnedSize(page);
  const crop = whole ? {x: 0, y: 0, w: 1, h: 1} : page.crop;
  const cropWidth = crop.w * width, cropHeight = crop.h * height;
  const scale = Math.min(1, side / Math.max(cropWidth, cropHeight));
  const canvas = document.createElement('canvas');
  canvas.width = Math.max(1, Math.round(cropWidth * scale));
  canvas.height = Math.max(1, Math.round(cropHeight * scale));
  const context = canvas.getContext('2d');
  context.fillStyle = '#fff';
  context.fillRect(0, 0, canvas.width, canvas.height);
  context.scale(scale, scale);
  context.translate(-crop.x * width, -crop.y * height);
  if (page.turns === 1) { context.translate(width, 0); context.rotate(Math.PI / 2); }
  else if (page.turns === 2) { context.translate(width, height); context.rotate(Math.PI); }
  else if (page.turns === 3) { context.translate(0, height); context.rotate(-Math.PI / 2); }
  context.drawImage(page.picture, 0, 0);
  return canvas;
}

// A quarter turn to the right; the kept part turns with the page.
export function turnPage(page) {
  const {x, y, w, h} = page.crop;
  page.turns = (page.turns + 1) % 4;
  page.crop = {x: 1 - y - h, y: x, w: h, h: w};
}

function refreshThumb(page) {
  page.thumb = renderPage(page, THUMB_SIDE).toDataURL('image/jpeg', 0.8);
}

function scanTitle(what = 'Scan') {
  const now = new Date();
  const pad = value => String(value).padStart(2, '0');
  return `${what} ${now.getDate()}.${now.getMonth() + 1}.${now.getFullYear()} ${pad(now.getHours())}.${pad(now.getMinutes())}`;
}

async function detail(response, fallback) {
  try {
    const data = await response.json();
    if (typeof data?.detail === 'string') return data.detail;
  } catch (_) {}
  return fallback;
}

// The PDF of these pages, made by MyAI from the pictures.
async function makePdf(title, pages) {
  const form = new FormData();
  form.append('title', title);
  for (const [index, page] of pages.entries()) {
    const blob = await canvasBlob(renderPage(page, SIDE), 'image/jpeg', 0.85);
    if (!blob) throw new Error('Eine Seite ließ sich nicht vorbereiten.');
    form.append('pages', blob, `seite-${index + 1}.jpg`);
  }
  const response = await fetch('/api/myai/scan', {method: 'POST', body: form, credentials: 'same-origin'});
  if (!response.ok) throw new Error(await detail(response, 'Der Scan konnte nicht erstellt werden.'));
  return new File([await response.blob()], `${title}.pdf`, {type: 'application/pdf'});
}

async function saveDocument(file) {
  const form = new FormData();
  form.append('file', file, file.name);
  const response = await fetch('/api/documents/import-pdf', {method: 'POST', body: form, credentials: 'same-origin'});
  if (!response.ok) throw new Error(await detail(response, 'Der Scan konnte nicht gespeichert werden.'));
  return response.json();
}

/**
 * „Teilen → In Dokumente“: every PDF becomes a document, the photos together one PDF.
 * Answers with what was kept and the names of what was not.
 */
export async function keepAsDocuments(files) {
  const kept = [], failed = [];
  const keep = async (name, make) => {
    try { kept.push(await saveDocument(await make())); } catch (_) { failed.push(name); }
  };
  for (const file of files.filter(item => item.type === 'application/pdf')) await keep(file.name, () => file);
  const photos = files.filter(item => item.type.startsWith('image/'));
  if (photos.length) {
    const what = photos.length === 1 ? 'Foto' : 'Fotos';
    await keep(photos.length === 1 ? photos[0].name : `${photos.length} Fotos`, async () => {
      const pictures = [];
      for (const photo of photos) pictures.push(await readPage(photo));
      return makePdf(scanTitle(what), pictures);
    });
  }
  return {kept, failed};
}

/**
 * save(file): keeps the PDF as a document and answers with it.
 * attach(file): puts the PDF into the chat; without it „Speichern“ is the main button.
 * onSaved(document): after it was kept as a document, instead of the short notice.
 */
export async function openScan({camera = false, attach = null, save = saveDocument, onSaved = null} = {}) {
  await loadStyles();
  document.querySelector('dialog.myai-scan')?.remove();
  const dialog = document.createElement('dialog');
  dialog.className = 'myai-scan';
  dialog.setAttribute('aria-labelledby', 'myai-scan-title');
  dialog.innerHTML = `
    <header class="myai-scan-header">
      <h2 id="myai-scan-title" class="myai-scan-title">Dokument scannen</h2>
      <button type="button" class="myai-scan-close" data-scan-close aria-label="Schließen">×</button>
    </header>
    <div class="myai-scan-body" data-scan-body></div>
    <p class="myai-scan-status" role="status" data-scan-status></p>
    <footer class="myai-scan-tools" data-scan-tools></footer>
    <div class="myai-scan-menu" role="menu" data-scan-menu hidden>
      ${camera ? '<button type="button" role="menuitem" data-scan-pick>Bilder wählen</button>' : ''}
      ${attach ? '<button type="button" role="menuitem" data-scan-save>Als Dokument speichern</button>' : ''}
    </div>
    <input type="file" hidden accept="image/jpeg,image/png,image/webp" ${camera ? 'capture="environment"' : 'multiple'} data-scan-input>
    <input type="file" hidden accept="image/jpeg,image/png,image/webp" multiple data-scan-pictures>`;
  document.body.append(dialog);
  const body = dialog.querySelector('[data-scan-body]');
  const tools = dialog.querySelector('[data-scan-tools]');
  const status = dialog.querySelector('[data-scan-status]');
  const menu = dialog.querySelector('[data-scan-menu]');
  const input = dialog.querySelector('[data-scan-input]');
  const pictures = dialog.querySelector('[data-scan-pictures]');
  const mainLabel = attach ? 'An den Chat hängen' : 'Speichern';
  const addLabel = camera ? 'Seite aufnehmen' : 'Bilder wählen';
  let busy = false;
  let editing = null;

  const say = (text, undo) => {
    status.replaceChildren(text);
    if (undo) {
      const button = document.createElement('button');
      button.type = 'button';
      button.textContent = 'Rückgängig';
      button.addEventListener('click', undo);
      status.append(' ', button);
    }
  };

  function button(label, attributes = {}) {
    const node = document.createElement('button');
    node.type = 'button';
    node.textContent = label;
    for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
    return node;
  }

  function showList() {
    editing = null;
    menu.hidden = true;
    body.classList.remove('is-cropping');
    if (!pages.length) {
      const empty = document.createElement('div');
      empty.className = 'myai-scan-empty';
      const text = document.createElement('p');
      text.textContent = camera ? 'Fotografiere die Seiten nacheinander.' : 'Wähle Fotos der Seiten aus.';
      empty.append(text, button(addLabel, {'data-scan-add': '', class: 'myai-scan-primary', autofocus: ''}));
      body.replaceChildren(empty);
      tools.replaceChildren();
      tools.hidden = true;
      return;
    }
    const list = document.createElement('ol');
    list.className = 'myai-scan-pages';
    pages.forEach((page, index) => {
      const item = document.createElement('li');
      item.className = 'myai-scan-page';
      item.dataset.scanPage = String(index);
      const open = button('', {class: 'myai-scan-thumb', 'data-scan-crop': String(index), 'aria-label': `Seite ${index + 1} zuschneiden`});
      const image = document.createElement('img');
      image.src = page.thumb;
      image.alt = '';
      open.append(image);
      const label = document.createElement('span');
      label.className = 'myai-scan-page-label';
      label.textContent = `Seite ${index + 1}`;
      const actions = document.createElement('div');
      actions.className = 'myai-scan-page-actions';
      actions.append(
        button('↻', {'data-scan-turn': String(index), 'aria-label': `Seite ${index + 1} drehen`, title: 'Drehen'}),
        button('✂', {'data-scan-crop': String(index), 'aria-label': `Seite ${index + 1} zuschneiden`, title: 'Zuschneiden'}),
        button('×', {'data-scan-remove': String(index), 'aria-label': `Seite ${index + 1} entfernen`, title: 'Entfernen'}),
      );
      item.append(open, label, actions);
      list.append(item);
    });
    body.replaceChildren(list);
    tools.hidden = false;
    const mainButton = button(mainLabel, {[attach ? 'data-scan-attach' : 'data-scan-save']: '', class: 'myai-scan-primary'});
    mainButton.disabled = busy;
    const add = button(camera ? '+ Seite' : '+ Bilder', {'data-scan-add': '', 'aria-label': camera ? 'Weitere Seite aufnehmen' : 'Weitere Bilder wählen'});
    add.disabled = busy || pages.length >= MAX_PAGES;
    const more = attach || camera ? button('⋯', {'data-scan-more': '', class: 'myai-scan-more', 'aria-label': 'Weitere Aktionen', 'aria-haspopup': 'menu'}) : '';
    if (more) more.disabled = busy;
    const gap = document.createElement('span');
    gap.className = 'myai-scan-gap';
    tools.replaceChildren(add, gap, more, mainButton);
  }

  // Zuschneiden: the whole turned page with a frame; its four corners are dragged with finger or mouse.
  function showCrop(index) {
    const page = pages[index];
    editing = {index, crop: {...page.crop}};
    menu.hidden = true;
    const stage = document.createElement('div');
    stage.className = 'myai-scan-stage';
    const whole = renderPage(page, 1400, {whole: true});
    whole.className = 'myai-scan-whole';
    const frame = document.createElement('div');
    frame.className = 'myai-scan-frame';
    frame.dataset.scanFrame = '';
    for (const corner of ['nw', 'ne', 'sw', 'se']) {
      const handle = document.createElement('span');
      handle.className = `myai-scan-handle is-${corner}`;
      handle.dataset.corner = corner;
      frame.append(handle);
    }
    stage.append(whole, frame);
    body.replaceChildren(stage);
    body.classList.add('is-cropping');
    const place = () => {
      const box = whole.getBoundingClientRect(), outer = stage.getBoundingClientRect();
      const {x, y, w, h} = editing.crop;
      Object.assign(frame.style, {
        left: `${box.left - outer.left + x * box.width}px`, top: `${box.top - outer.top + y * box.height}px`,
        width: `${w * box.width}px`, height: `${h * box.height}px`,
      });
    };
    let drag = null;
    frame.addEventListener('pointerdown', event => {
      event.preventDefault();
      frame.setPointerCapture(event.pointerId);
      drag = {corner: event.target.dataset.corner || 'move', x: event.clientX, y: event.clientY, start: {...editing.crop}};
    });
    frame.addEventListener('pointermove', event => {
      if (!drag) return;
      const box = whole.getBoundingClientRect();
      const dx = (event.clientX - drag.x) / Math.max(1, box.width), dy = (event.clientY - drag.y) / Math.max(1, box.height);
      const s = drag.start, least = 0.08;
      let left = s.x, top = s.y, right = s.x + s.w, bottom = s.y + s.h;
      if (drag.corner === 'move') {
        const x = Math.max(0, Math.min(1 - s.w, s.x + dx)), y = Math.max(0, Math.min(1 - s.h, s.y + dy));
        editing.crop = {x, y, w: s.w, h: s.h};
      } else {
        if (drag.corner.includes('w')) left = Math.max(0, Math.min(right - least, s.x + dx));
        if (drag.corner.includes('e')) right = Math.min(1, Math.max(left + least, right + dx));
        if (drag.corner.includes('n')) top = Math.max(0, Math.min(bottom - least, s.y + dy));
        if (drag.corner.includes('s')) bottom = Math.min(1, Math.max(top + least, bottom + dy));
        editing.crop = {x: left, y: top, w: right - left, h: bottom - top};
      }
      place();
    });
    const stop = () => { drag = null; };
    frame.addEventListener('pointerup', stop);
    frame.addEventListener('pointercancel', stop);
    requestAnimationFrame(place);
    editing.place = place;
    tools.hidden = false;
    const gap = document.createElement('span');
    gap.className = 'myai-scan-gap';
    tools.replaceChildren(
      button('Ganze Seite', {'data-scan-whole': ''}), gap,
      button('Abbrechen', {'data-scan-cancel': ''}),
      button('Übernehmen', {'data-scan-keep': '', class: 'myai-scan-primary'}),
    );
    say(`Seite ${index + 1}: Ziehe die Ecken an den Rand des Blatts.`);
  }

  async function addFiles(list) {
    const chosen = Array.from(list || []);
    if (!chosen.length) return;
    let failed = 0, full = false;
    for (const file of chosen) {
      if (pages.length >= MAX_PAGES) { full = true; break; }
      try {
        const page = await readPage(file);
        refreshThumb(page);
        pages.push(page);
      } catch (_) {
        failed++;
      }
    }
    showList();
    if (full) say(`Ein Scan hat höchstens ${MAX_PAGES} Seiten.`);
    else if (failed) say(failed === 1 ? 'Ein Bild ließ sich nicht lesen. Bitte als JPEG oder PNG noch einmal.' : `${failed} Bilder ließen sich nicht lesen.`);
    else say(pages.length === 1 ? `1 Seite. Weitere Seite oder „${mainLabel}“.` : `${pages.length} Seiten.`);
  }

  async function finish(kind) {
    if (busy || !pages.length) return;
    busy = true;
    menu.hidden = true;
    showList();
    say(kind === 'save' ? 'Wird als Dokument gespeichert …' : 'Der Scan wird erstellt …');
    try {
      const file = await makePdf(scanTitle(), pages);
      const count = pages.length;
      let kept = null;
      if (kind === 'save') {
        kept = await save(file);
        if (!onSaved) toast(`Als Dokument gespeichert: ${file.name.replace(/\.pdf$/, '')}`);
      } else {
        await attach(file);
        toast(count === 1 ? 'Scan mit 1 Seite angehängt.' : `Scan mit ${count} Seiten angehängt.`);
      }
      pages.length = 0;
      removed = null;
      busy = false;
      dialog.close();
      if (kept) onSaved?.(kept);
    } catch (error) {
      busy = false;
      showList();
      say(error?.message || 'Der Scan konnte nicht erstellt werden.');
    }
  }

  dialog.addEventListener('click', event => {
    const target = event.target.closest('button');
    if (!menu.hidden && !event.target.closest('[data-scan-menu], [data-scan-more]')) menu.hidden = true;
    if (!target || busy && !target.matches('[data-scan-close]')) return;
    if (target.matches('[data-scan-close]')) dialog.close();
    else if (target.matches('[data-scan-add]')) input.click();
    else if (target.matches('[data-scan-pick]')) { menu.hidden = true; pictures.click(); }
    else if (target.matches('[data-scan-more]')) menu.hidden = !menu.hidden;
    else if (target.matches('[data-scan-attach]')) void finish('attach');
    else if (target.matches('[data-scan-save]')) void finish('save');
    else if (target.matches('[data-scan-turn]')) {
      const page = pages[Number(target.dataset.scanTurn)];
      turnPage(page);
      refreshThumb(page);
      showList();
      target.blur();
      dialog.querySelector(`[data-scan-turn="${target.dataset.scanTurn}"]`)?.focus();
    } else if (target.matches('[data-scan-crop]')) showCrop(Number(target.dataset.scanCrop));
    else if (target.matches('[data-scan-remove]')) {
      const index = Number(target.dataset.scanRemove);
      removed = {index, page: pages.splice(index, 1)[0]};
      showList();
      say(`Seite ${index + 1} entfernt.`, () => {
        if (!removed) return;
        pages.splice(Math.min(removed.index, pages.length), 0, removed.page);
        removed = null;
        showList();
        say('Seite wieder da.');
      });
    } else if (target.matches('[data-scan-whole]') && editing) {
      editing.crop = {x: 0, y: 0, w: 1, h: 1};
      editing.place();
    } else if (target.matches('[data-scan-cancel]')) { showList(); say(''); }
    else if (target.matches('[data-scan-keep]') && editing) {
      const page = pages[editing.index];
      page.crop = editing.crop;
      refreshThumb(page);
      const index = editing.index;
      showList();
      say(`Seite ${index + 1} zugeschnitten.`);
    }
  });
  input.addEventListener('change', () => { const list = input.files; void addFiles(list).finally(() => { input.value = ''; }); });
  pictures.addEventListener('change', () => { const list = pictures.files; void addFiles(list).finally(() => { pictures.value = ''; }); });
  const follow = () => editing?.place?.();
  window.addEventListener('resize', follow);
  dialog.addEventListener('close', () => { window.removeEventListener('resize', follow); dialog.remove(); });
  showList();
  dialog.showModal();
  return dialog;
}
