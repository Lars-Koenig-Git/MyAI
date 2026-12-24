// The PDF view: look at a PDF, fill its form fields or write on the page, sign it,
// then keep the filled copy as a new document or send it back by mail.
//
// Pages are drawn by pdf.js (display only: no scripts of the PDF run, no forms of
// pdf.js, no links). MyAI's own inputs lie over the page; the filled copy is written
// by the server (myai/pdf_fill.py). The original PDF is never changed.

import {
  CROSS_SIZE, TEXT_SIZE, drawScale, fieldTextSize, fillRequest, filledTitle, hasWork, isSigned, moved, newCross, newSignature, newText,
  pdfSource, resized, snapshot, startValues, stretched,
} from './myaiPdfModel.js?v=20261210v10';
import { chooseSignature, listSignatures } from './myaiSignature.js?v=20261210v10';
import { saveFile } from './myaiDownload.js?v=20261223v51';

const PDFJS = '/static/lib/pdfjs/';
// The steps of − and +; two fingers zoom freely between the first and the last (N1 b).
const ZOOMS = [1, 1.5, 2, 3];
const SVG = 'http://www.w3.org/2000/svg';
let library = null;
let styles = null;
let open = null;

function loadLibrary() {
  library ||= import(`${PDFJS}pdf.min.mjs`).then(lib => {
    lib.GlobalWorkerOptions.workerSrc = `${PDFJS}pdf.worker.min.mjs`;
    return lib;
  });
  library.catch(() => { library = null; });
  return library;
}

function loadStyles() {
  styles ||= new Promise(resolve => {
    const link = document.createElement('link');
    link.id = 'myai-pdf-styles';
    link.rel = 'stylesheet';
    link.href = '/static/css/pdf.css?v=20261223v51';
    link.addEventListener('load', resolve);
    link.addEventListener('error', resolve);
    document.head.append(link);
  });
  return styles;
}

async function answer(response, fallback) {
  let data = null;
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error((data && typeof data.detail === 'string' && data.detail) || fallback);
  return data;
}

function element(tag, attributes = {}, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(attributes)) {
    if (name === 'text') node.textContent = value;
    else if (value === true) node.setAttribute(name, '');
    else if (value !== false && value != null) node.setAttribute(name, value);
  }
  node.append(...children);
  return node;
}

// A cross: inside a box of the form, or from corner to corner as the server draws a placed one.
function crossPicture(placed = false) {
  const svg = document.createElementNS(SVG, 'svg');
  svg.setAttribute('viewBox', '0 0 10 10');
  svg.setAttribute('aria-hidden', 'true');
  const path = document.createElementNS(SVG, 'path');
  path.setAttribute('d', placed ? 'M0 0 10 10M0 10 10 0' : 'M1 1 9 9M1 9 9 1');
  svg.append(path);
  return svg;
}

/** Open the PDF behind a PDF document; other documents answer false. */
export async function openPdfDocument(document_, options = {}) {
  const uploadId = pdfSource(document_ && (document_.current_content ?? document_.content));
  if (!uploadId) return false;
  await openPdf({uploadId, title: document_.title, documentId: document_.id, ...options});
  return true;
}

/**
 * Open a PDF file of this device (a mail attachment). MyAI holds it for the view only: unless the
 * person keeps something, the file is tidied away again by itself.
 */
export async function openPdfFile(file, options = {}) {
  const form = new FormData();
  form.append('file', file, file.name || 'Dokument.pdf');
  const stored = await answer(await fetch('/api/myai/pdf/open', {method: 'POST', body: form}),
    'Das PDF konnte nicht geöffnet werden.');
  if (!stored || !stored.upload_id) throw new Error('Das PDF konnte nicht geöffnet werden.');
  return openPdf({uploadId: stored.upload_id, title: file.name, ...options});
}

/**
 * Open a stored PDF.
 * uploadId: the stored file; title: its name for the person; documentId: its PDF document, if it has one;
 * reply(file): opens the answer to the mail it came from, with the file attached; onSaved(document): after
 * „Als Dokument speichern“; sign: start with the signature.
 */
export async function openPdf({uploadId, title = '', line = '', documentId = '', reply = null, onSaved = null, host = null, onClose = null, onReady = null, sign: signFirst = false}) {
  if (!host && open) return open;
  await loadStyles();
  if (host && !host.isConnected) return;
  if (!host && open) return open;
  const view = element(host ? 'section' : 'dialog', {class: 'myai-pdf', 'aria-label': 'PDF ausfüllen und unterschreiben'});
  const name = element('strong', {class: 'myai-pdf-title', text: String(title || 'PDF').replace(/\.pdf$/i, '')});
  const done = element('button', {type: 'button', class: 'myai-pdf-primary', 'data-pdf-done': true, text: 'Fertig', disabled: true});
  const close = element('button', {type: 'button', class: 'myai-pdf-close', 'data-pdf-close': true, 'aria-label': 'PDF schließen', text: '×'});
  const pages = element('div', {class: 'myai-pdf-pages', 'data-pdf-pages': true, tabindex: '0'});
  const status = element('p', {class: 'myai-pdf-status', role: 'status'});
  const tools = {
    text: element('button', {type: 'button', 'data-pdf-tool': 'text', 'aria-pressed': 'false', text: 'Text'}),
    cross: element('button', {type: 'button', 'data-pdf-tool': 'cross', 'aria-pressed': 'false', text: 'Kreuz'}),
    signature: element('button', {type: 'button', 'data-pdf-tool': 'signature', class: 'myai-pdf-sign', text: 'Unterschreiben'}),
  };
  const smaller = element('button', {type: 'button', class: 'myai-pdf-zoom', 'data-pdf-zoom': 'out', 'aria-label': 'Kleiner anzeigen', title: 'Kleiner anzeigen', text: '−', disabled: true});
  const larger = element('button', {type: 'button', class: 'myai-pdf-zoom', 'data-pdf-zoom': 'in', 'aria-label': 'Größer anzeigen', title: 'Größer anzeigen', text: '+'});
  const more = element('button', {type: 'button', class: 'myai-pdf-more', 'data-pdf-more': true, 'aria-label': 'Weitere Aktionen', title: 'Weitere Aktionen', text: '⋯'});
  const toolbar = element('div', {class: 'myai-pdf-tools', role: 'toolbar', 'aria-label': 'Ausfüllen', hidden: true},
    tools.text, tools.cross, tools.signature, element('span', {class: 'myai-pdf-tools-gap'}), smaller, larger, more);
  view.append(element('header', {class: 'myai-pdf-header'}, name, done, close),
    ...(line ? [element('p', {class: 'myai-earlier-line', text: line})] : []), pages, status, toolbar);
  (host || document.body).append(view);
  if (!host) view.showModal();

  let settle;
  const untilClosed = new Promise(resolve => { settle = resolve; });
  if (!host) open = untilClosed;
  const state = {
    pdf: null, info: null, values: {}, items: [], undo: [], mode: '', selected: '', zoom: 1, pinch: null, signature: null,
    saved: null, given: false, busy: false, closed: false, pageNodes: [], observer: null, resize: null,
  };

  const say = (text, action = null) => {
    status.replaceChildren(text);
    if (action) status.append(' ', action);
  };
  const finish = (report = true) => {
    if (state.closed) return;
    state.closed = true;
    state.observer?.disconnect();
    state.resize?.disconnect();
    try { state.pdf?.loadingTask?.destroy(); } catch (_) {}
    if (!host) view.close();
    view.remove();
    if (!host) open = null;
    settle();
    if (report) onClose?.();
  };
  const work = () => !!state.info && hasWork(state.info.fields, state.values, state.items);
  const keep = () => {
    state.undo.push(snapshot(state.values, state.items));
    if (state.undo.length > 60) state.undo.shift();
    state.saved = null; state.given = false;
  };

  // ── Closing ──
  const leave = async (report = true) => {
    if (state.busy) return false;
    if (!work() || state.saved || state.given) {
      finish(report);
      return true;
    }
    const choice = await ask({
      title: 'Deine Eingaben sind noch nicht gespeichert',
      actions: [
        {id: 'save', label: 'Als Dokument speichern', primary: true},
        {id: 'drop', label: 'Verwerfen'},
        {id: 'stay', label: 'Weiter ausfüllen'},
      ],
    });
    if (choice === 'drop') {
      finish(report);
      return true;
    }
    if (choice === 'save') return saveAsDocument(report);
    return false;
  };
  let ready = false;
  onReady?.({
    leave: () => leave(false), discard: () => finish(false),
    sign: () => { if (ready) void startSigning(); else signFirst = true; },
  });
  close.addEventListener('click', () => { void leave(); });
  view.addEventListener('cancel', event => { event.preventDefault(); void leave(); });

  // ── Small sheets: a title, an optional sentence, a list of actions ──
  function ask({title: heading, note = '', actions}) {
    return new Promise(resolve => {
      const sheet = element('dialog', {class: 'myai-pdf-sheet', 'aria-label': heading});
      sheet.append(element('h2', {text: heading}));
      if (note) sheet.append(element('p', {class: 'myai-pdf-sheet-note', text: note}));
      const list = element('div', {class: 'myai-pdf-sheet-list'});
      let settled = false;
      const pick = id => {
        if (settled) return;
        settled = true;
        sheet.close();
        sheet.remove();
        resolve(id);
      };
      for (const action of actions) {
        const button = element('button', {type: 'button', 'data-pdf-action': action.id, class: action.primary ? 'myai-pdf-primary' : null, text: action.label});
        button.addEventListener('click', () => pick(action.id));
        list.append(button);
      }
      sheet.append(list);
      sheet.addEventListener('cancel', event => { event.preventDefault(); pick(''); });
      sheet.addEventListener('click', event => { if (event.target === sheet) pick(''); });
      view.append(sheet);
      sheet.showModal();
    });
  }

  // ── Loading ──
  say('PDF wird geladen …');
  try {
    const [lib, info, bytes] = await Promise.all([
      loadLibrary(),
      fetch(`/api/myai/pdf/${encodeURIComponent(uploadId)}/fields`).then(response => answer(response, 'Das PDF konnte nicht geöffnet werden.')),
      fetch(`/api/upload/${encodeURIComponent(uploadId)}`).then(response => {
        if (!response.ok) throw new Error('Das PDF wurde nicht gefunden.');
        return response.arrayBuffer();
      }),
    ]);
    if (state.closed) return;
    // Display only: nothing of the PDF is executed, no form layer, no fetches by the worker.
    state.pdf = await lib.getDocument({
      data: new Uint8Array(bytes), isEvalSupported: false, enableXfa: false, useWorkerFetch: false,
      wasmUrl: `${PDFJS}wasm/`, stopAtErrors: false, verbosity: 0,
    }).promise;
    if (state.closed) return;
    state.info = info;
    state.lib = lib;
    state.values = startValues(info.fields);
    if (!title && info.title) name.textContent = info.title;
  } catch (error) {
    if (state.closed) return;
    const reason = error && typeof error.message === 'string' && /^(Das|Der|Die|Eine|Es) /.test(error.message)
      ? error.message : 'Das PDF lässt sich nicht anzeigen.';
    pages.replaceChildren(element('p', {class: 'myai-pdf-problem', 'data-pdf-problem': true, text: reason}));
    say('');
    done.textContent = 'Schließen';
    done.disabled = false;
    done.addEventListener('click', () => finish());
    return untilClosed;
  }

  // ── Pages ──
  const fieldNodes = new Map();  // field name → [{node, place}]
  const pieceNodes = new Map();  // piece id → node
  const pageSize = index => state.info.pages[index];

  function buildPages() {
    pages.replaceChildren();
    state.pageNodes = state.info.pages.map((size, index) => {
      const canvas = element('canvas', {class: 'myai-pdf-canvas', 'aria-hidden': 'true'});
      const layer = element('div', {class: 'myai-pdf-layer', 'data-pdf-layer': String(index)});
      const page = element('div', {class: 'myai-pdf-page', 'data-pdf-page': String(index), role: 'group', 'aria-label': `Seite ${index + 1} von ${state.info.pages.length}`}, canvas, layer);
      page.style.aspectRatio = `${size.width} / ${size.height}`;
      layer.addEventListener('click', event => placeAt(index, layer, event));
      pages.append(page);
      return {page, canvas, layer, drawn: 0, drawing: false};
    });
    for (const field of state.info.fields) buildField(field);
    state.observer = new IntersectionObserver(entries => {
      for (const entry of entries) if (entry.isIntersecting) void draw(Number(entry.target.dataset.pdfPage));
    }, {root: pages, rootMargin: '600px 0px'});
    for (const node of state.pageNodes) state.observer.observe(node.page);
    state.resize = new ResizeObserver(() => layout());
    state.resize.observe(pages);
    layout();
  }

  function layout() {
    const room = Math.max(160, pages.clientWidth - 24);
    for (const [index, node] of state.pageNodes.entries()) {
      const size = pageSize(index);
      const width = Math.min(room, 920) * state.zoom;
      node.page.style.width = `${width}px`;
      node.page.style.setProperty('--pt', `${width / size.width}px`);
      if (node.drawn && Math.abs(node.drawn - width) > 1) node.drawn = 0;
    }
    // While two fingers zoom, the drawn pages only stretch; they are drawn sharp again when the fingers lift.
    if (state.pinch) return;
    for (const entry of state.observer.takeRecords()) if (entry.isIntersecting) void draw(Number(entry.target.dataset.pdfPage));
    for (const [index, node] of state.pageNodes.entries()) {
      const box = node.page.getBoundingClientRect(), frame = pages.getBoundingClientRect();
      if (!node.drawn && box.bottom > frame.top - 600 && box.top < frame.bottom + 600) void draw(index);
    }
    for (const item of state.items) sizeText(item);
  }

  async function draw(index) {
    const node = state.pageNodes[index];
    const width = node.page.clientWidth;
    if (state.pinch || !width || node.drawing || Math.abs(node.drawn - width) <= 1) return;
    node.drawing = true;
    try {
      const page = await state.pdf.getPage(index + 1);
      const size = pageSize(index);
      const viewport = page.getViewport({scale: drawScale(size.width, width, window.devicePixelRatio, size.height)});
      const canvas = document.createElement('canvas');
      canvas.width = Math.ceil(viewport.width);
      canvas.height = Math.ceil(viewport.height);
      // Form fields are MyAI's own inputs above the page; pdf.js draws the rest.
      await page.render({canvas, canvasContext: canvas.getContext('2d'), viewport, annotationMode: state.lib.AnnotationMode.ENABLE_FORMS}).promise;
      if (state.closed) return;
      node.canvas.width = canvas.width;
      node.canvas.height = canvas.height;
      node.canvas.getContext('2d').drawImage(canvas, 0, 0);
      node.drawn = width;
      node.page.dataset.pdfDrawn = '1';
    } catch (_) {
      node.page.dataset.pdfDrawn = 'failed';
    } finally {
      node.drawing = false;
      if (!state.closed && Math.abs(node.drawn - node.page.clientWidth) > 1 && node.page.dataset.pdfDrawn !== 'failed') void draw(index);
    }
  }

  const place = (node, size, rect) => {
    node.style.left = `${rect[0] / size.width * 100}%`;
    node.style.top = `${rect[1] / size.height * 100}%`;
    node.style.width = `${rect[2] / size.width * 100}%`;
    node.style.height = `${rect[3] / size.height * 100}%`;
  };

  // ── Form fields ──
  function buildField(field) {
    const nodes = [];
    const label = field.label || field.name.split('.').pop().replace(/[_\[\]]+/g, ' ').trim();
    for (const spot of field.places) {
      const size = pageSize(spot.page);
      let node;
      if (field.type === 'text') {
        node = element(field.multiline ? 'textarea' : 'input', {class: 'myai-pdf-field', 'aria-label': label});
        if (!field.multiline) node.type = 'text';
        if (field.max_length) node.maxLength = field.max_length;
        node.style.fontSize = `calc(var(--pt) * ${fieldTextSize(spot.rect, field.multiline)})`;
        node.addEventListener('focus', () => { node.dataset.before = node.value; });
        node.addEventListener('input', () => {
          if (node.dataset.before !== undefined) { keepWith(field.name, node.dataset.before); delete node.dataset.before; }
          state.values[field.name] = node.value;
          showField(field, node);
          changed();
        });
      } else if (field.type === 'choice' && !field.free) {
        node = element('select', {class: 'myai-pdf-field', 'aria-label': label}, element('option', {value: '', text: ''}),
          ...field.options.map(option => element('option', {value: option.value, text: option.label})));
        node.style.fontSize = `calc(var(--pt) * ${fieldTextSize(spot.rect, false)})`;
        node.addEventListener('change', () => { keep(); state.values[field.name] = node.value; showField(field, node); changed(); });
      } else if (field.type === 'choice') {
        const list = element('datalist', {id: `myai-pdf-options-${fieldNodes.size}`}, ...field.options.map(option => element('option', {value: option.value, text: option.label})));
        node = element('input', {type: 'text', class: 'myai-pdf-field', 'aria-label': label, list: list.id});
        node.style.fontSize = `calc(var(--pt) * ${fieldTextSize(spot.rect, false)})`;
        node.addEventListener('change', () => { keep(); state.values[field.name] = node.value; showField(field, node); changed(); });
        state.pageNodes[spot.page].layer.append(list);
      } else {
        const radio = field.type === 'radio';
        node = element('button', {type: 'button', class: 'myai-pdf-box', role: radio ? 'radio' : 'checkbox', 'aria-checked': 'false',
          'aria-label': radio ? `${label}: ${String(spot.state).replace(/^\//, '')}` : label}, crossPicture());
        node.addEventListener('click', event => {
          event.stopPropagation();
          keep();
          if (radio) state.values[field.name] = state.values[field.name] === spot.state ? '' : spot.state;
          else state.values[field.name] = !state.values[field.name];
          showField(field);
          changed();
        });
      }
      node.dataset.pdfField = field.name;
      if (field.readonly) { node.disabled = true; node.classList.add('is-fixed'); }
      node.addEventListener('click', event => event.stopPropagation());
      place(node, size, spot.rect);
      state.pageNodes[spot.page].layer.append(node);
      nodes.push({node, spot});
    }
    fieldNodes.set(field.name, nodes);
    showField(field);
  }

  function keepWith(fieldName, before) {
    const values = {...state.values, [fieldName]: before};
    state.undo.push(snapshot(values, state.items));
    state.saved = null; state.given = false;
  }

  // The answer of a field in every box that shows it; `typing` keeps its own text.
  function showField(field, typing = null) {
    const value = state.values[field.name];
    for (const {node, spot} of fieldNodes.get(field.name) || []) {
      if (field.type === 'check') node.setAttribute('aria-checked', String(!!value));
      else if (field.type === 'radio') node.setAttribute('aria-checked', String(value === spot.state));
      else if (node !== typing && node.value !== value) node.value = value ?? '';
    }
  }

  // ── Pieces placed on the page ──
  function placeAt(index, layer, event) {
    if (event.target !== layer) return;
    if (!state.mode) return select('');
    const box = layer.getBoundingClientRect();
    const size = pageSize(index);
    const at = {x: (event.clientX - box.left) / box.width * size.width, y: (event.clientY - box.top) / box.height * size.height};
    if (state.mode === 'signature') {
      setMode('signature');
      return laySignature(index, at);
    }
    keep();
    const item = state.mode === 'text' ? newText(index, at, state.textSize || TEXT_SIZE, size) : newCross(index, at, state.crossSize || CROSS_SIZE, size);
    state.items.push(item);
    buildPiece(item);
    select(item.id, true);
    changed();
  }

  const find = id => state.items.find(item => item.id === id);
  function replace(item) {
    state.items = state.items.map(other => (other.id === item.id ? item : other));
    showPiece(item);
  }

  function buildPiece(item) {
    const node = element('div', {class: 'myai-pdf-piece', 'data-pdf-piece': item.id, 'data-kind': item.type});
    const bar = element('div', {class: 'myai-pdf-piece-bar'});
    const grip = element('button', {type: 'button', class: 'myai-pdf-grip', 'data-piece-move': true, 'aria-label': 'Verschieben', title: 'Verschieben', text: '⠿'});
    const remove = element('button', {type: 'button', 'data-piece-remove': true, 'aria-label': 'Entfernen', title: 'Entfernen', text: '×'});
    bar.append(grip);
    if (item.type !== 'signature') {
      const less = element('button', {type: 'button', 'data-piece-size': '-1', 'aria-label': 'Kleiner', title: 'Kleiner', text: 'A−'});
      const moreSize = element('button', {type: 'button', 'data-piece-size': '1', 'aria-label': 'Größer', title: 'Größer', text: 'A+'});
      for (const button of [less, moreSize]) {
        button.addEventListener('click', event => {
          event.stopPropagation();
          keep();
          const next = resized(find(item.id), Number(button.dataset.pieceSize), pageSize(item.page));
          if (next.type === 'text') state.textSize = next.size; else state.crossSize = next.size;
          replace(next);
        });
      }
      bar.append(less, moreSize);
    }
    bar.append(remove);
    remove.addEventListener('click', event => { event.stopPropagation(); keep(); drop(item.id); changed(); });
    let body;
    if (item.type === 'text') {
      body = element('textarea', {class: 'myai-pdf-piece-text', rows: '1', 'aria-label': 'Text auf der Seite', spellcheck: 'false'});
      body.value = item.text;
      body.addEventListener('focus', () => { body.dataset.before = body.value; select(item.id); });
      body.addEventListener('input', () => {
        if (body.dataset.before !== undefined) {
          const before = state.items.map(other => (other.id === item.id ? {...other, text: body.dataset.before} : other));
          state.undo.push(snapshot(state.values, before));
          delete body.dataset.before;
          state.saved = null; state.given = false;
        }
        const current = find(item.id);
        current.text = body.value;
        sizeText(current);
        changed();
      });
    } else if (item.type === 'cross') {
      body = element('div', {class: 'myai-pdf-piece-cross'}, crossPicture(true));
    } else {
      body = element('img', {class: 'myai-pdf-piece-signature', src: item.image, alt: 'Deine Unterschrift', draggable: 'false'});
      const corner = element('button', {type: 'button', class: 'myai-pdf-corner', 'data-piece-stretch': true, 'aria-label': 'Größe ändern'});
      drag(corner, item.id, (start, dx, dy) => stretched(start, dx, dy, pageSize(item.page)));
      node.append(corner);
    }
    node.append(bar, body);
    node.addEventListener('click', event => { event.stopPropagation(); select(item.id); });
    drag(grip, item.id, (start, dx, dy) => moved(start, dx, dy, pageSize(item.page)));
    if (item.type !== 'text') drag(body, item.id, (start, dx, dy) => moved(start, dx, dy, pageSize(item.page)));
    state.pageNodes[item.page].layer.append(node);
    pieceNodes.set(item.id, node);
    showPiece(item);
  }

  // Pull with the mouse or a finger: `change` gives the piece for a pull of dx, dy points.
  // A second finger means zooming (N1 b): the pull stops and the piece goes back where it was.
  let pulling = null;
  function drag(handle, id, change) {
    handle.style.touchAction = 'none';
    handle.addEventListener('pointerdown', event => {
      if (event.button > 0 || state.pinch) return;
      pulling?.cancel();
      const start = find(id);
      if (!start) return;
      event.preventDefault();
      event.stopPropagation();
      select(id);
      const layer = state.pageNodes[start.page].layer.getBoundingClientRect();
      const scale = pageSize(start.page).width / layer.width;
      const before = snapshot(state.values, state.items);
      let pulled = false;
      const move = step => {
        const dx = (step.clientX - event.clientX) * scale, dy = (step.clientY - event.clientY) * scale;
        if (!pulled && Math.hypot(dx, dy) < 1) return;
        pulled = true;
        replace(change(start, dx, dy));
      };
      const stop = () => {
        pulling = null;
        handle.removeEventListener('pointermove', move);
        handle.removeEventListener('pointerup', end);
        handle.removeEventListener('pointercancel', end);
      };
      const end = () => {
        stop();
        if (pulled) { state.undo.push(before); state.saved = null; state.given = false; changed(); }
      };
      pulling = {cancel: () => { stop(); if (pulled) replace(start); }};
      try { handle.setPointerCapture(event.pointerId); } catch (_) {}
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', end);
      handle.addEventListener('pointercancel', end);
    });
  }

  let ruler = null;
  function sizeText(item) {
    if (item.type !== 'text') return;
    const node = pieceNodes.get(item.id);
    const body = node?.querySelector('textarea');
    if (!body) return;
    const style = getComputedStyle(body);
    const letter = parseFloat(style.fontSize) || item.size;
    ruler ||= document.createElement('canvas').getContext('2d');
    ruler.font = `${letter}px ${style.fontFamily}`;
    const lines = body.value.split('\n');
    const widest = Math.max(...lines.map(line => ruler.measureText(line || ' ').width), letter * 2.5);
    body.style.width = `${Math.ceil(widest) + 4}px`;
    body.style.height = `${lines.length * 1.2}em`;
  }

  function showPiece(item) {
    const node = pieceNodes.get(item.id);
    if (!node) return;
    const size = pageSize(item.page);
    node.style.left = `${item.x / size.width * 100}%`;
    node.style.top = `${item.y / size.height * 100}%`;
    // The small bar of a piece lies above it; near the top edge below, near the right edge to the left.
    const point = parseFloat(getComputedStyle(node).getPropertyValue('--pt')) || 1;
    node.classList.toggle('is-low', item.y * point < 56);
    node.classList.toggle('is-right', item.x > size.width * 0.55);
    if (item.type === 'text') {
      const body = node.querySelector('textarea');
      body.style.fontSize = `calc(var(--pt) * ${item.size})`;
      if (body.value !== item.text) body.value = item.text;
      sizeText(item);
    } else {
      const width = item.type === 'cross' ? item.size : item.width, height = item.type === 'cross' ? item.size : item.height;
      node.style.width = `${width / size.width * 100}%`;
      node.style.height = `${height / size.height * 100}%`;
    }
  }

  function drop(id) {
    state.items = state.items.filter(item => item.id !== id);
    pieceNodes.get(id)?.remove();
    pieceNodes.delete(id);
    if (state.selected === id) state.selected = '';
  }

  function select(id, focus = false) {
    // A text left empty is not kept.
    const previous = find(state.selected);
    if (previous && previous.id !== id && previous.type === 'text' && !previous.text.trim()) drop(previous.id);
    state.selected = id;
    for (const [other, node] of pieceNodes) node.classList.toggle('is-selected', other === id);
    if (focus) pieceNodes.get(id)?.querySelector('textarea')?.focus();
  }

  function setMode(mode) {
    state.mode = state.mode === mode ? '' : mode;
    tools.text.setAttribute('aria-pressed', String(state.mode === 'text'));
    tools.cross.setAttribute('aria-pressed', String(state.mode === 'cross'));
    tools.signature.setAttribute('aria-pressed', String(state.mode === 'signature'));
    pages.dataset.pdfMode = state.mode;
    say(state.mode === 'text' ? 'Tippe auf die Stelle, an die der Text soll.' : state.mode === 'cross' ? 'Tippe auf die Stelle für das Kreuz.'
      : state.mode === 'signature' ? 'Geh zur richtigen Seite und tippe dorthin, wo du unterschreiben willst.' : '');
  }
  tools.text.addEventListener('click', () => { select(''); setMode('text'); });
  tools.cross.addEventListener('click', () => { select(''); setMode('cross'); });

  function changed() {
    done.disabled = state.busy;
    if (status.dataset.kind === 'result') { delete status.dataset.kind; say(''); }
  }

  function restore(step) {
    state.values = step.values;
    for (const id of [...pieceNodes.keys()]) { pieceNodes.get(id).remove(); pieceNodes.delete(id); }
    state.items = step.items;
    state.selected = '';
    for (const item of state.items) buildPiece(item);
    for (const field of state.info.fields) showField(field);
    state.saved = null; state.given = false;
  }

  // ── Signature ──
  function visiblePage() {
    const frame = pages.getBoundingClientRect();
    let best = 0, most = -1;
    for (const [index, node] of state.pageNodes.entries()) {
      const box = node.page.getBoundingClientRect();
      const seen = Math.min(box.bottom, frame.bottom) - Math.max(box.top, frame.top);
      if (seen > most) { most = seen; best = index; }
    }
    const box = state.pageNodes[best].page.getBoundingClientRect();
    const size = pageSize(best);
    const top = Math.max(box.top, frame.top), bottom = Math.min(box.bottom, frame.bottom);
    return {index: best, at: {x: size.width / 2, y: ((top + bottom) / 2 - box.top) / box.height * size.height}};
  }

  // tap: the person taps the place of the signature; otherwise it lies on the page in view.
  async function sign({other = false, tap = false} = {}) {
    if (state.busy) return;
    if (state.mode) setMode(state.mode);
    let signature = other ? null : state.signature;
    if (!signature && !other) {
      try { signature = (await listSignatures())[0] || null; } catch (_) { signature = null; }
    }
    signature ||= await chooseSignature(view);
    if (!signature || state.closed) return;
    state.signature = signature;
    if (tap) return setMode('signature');
    const spot = visiblePage();
    laySignature(spot.index, spot.at);
  }

  function laySignature(index, at) {
    keep();
    const item = newSignature(index, at, state.signature, pageSize(index));
    state.items.push(item);
    buildPiece(item);
    select(item.id);
    changed();
    say('Zieh die Unterschrift an ihre Stelle. An der Ecke änderst du die Größe.');
  }
  tools.signature.addEventListener('click', () => { void sign(); });
  // „Unterschreiben“ in the ⋯ of Dokumente: like a click on the tool. A letter of several pages is mostly signed
  // further down than the page in view, so there the person taps the place.
  const startSigning = () => (isSigned(state.items) ? null : sign({tap: state.info.pages.length > 1}));

  // ── Zoom ──
  function zoomTo(value) {
    state.zoom = Math.min(ZOOMS.at(-1), Math.max(ZOOMS[0], value));
    smaller.disabled = state.zoom <= ZOOMS[0];
    larger.disabled = state.zoom >= ZOOMS.at(-1);
    pages.dataset.pdfZoom = String(Math.round(state.zoom * 100) / 100);
    layout();
  }
  const step = direction => zoomTo(direction > 0 ? ZOOMS.find(value => value > state.zoom + 0.01) ?? ZOOMS.at(-1)
    : ZOOMS.findLast(value => value < state.zoom - 0.01) ?? ZOOMS[0]);
  smaller.addEventListener('click', () => step(-1));
  larger.addEventListener('click', () => step(1));

  // Two fingers on the pages (N1 b): larger or smaller around the point between them, and moved along
  // with them; header and bar stay as they are (pdf.css lets the browser only scroll here). One finger
  // scrolls as before.
  const between = touches => ({x: (touches[0].clientX + touches[1].clientX) / 2, y: (touches[0].clientY + touches[1].clientY) / 2,
    apart: Math.hypot(touches[0].clientX - touches[1].clientX, touches[0].clientY - touches[1].clientY)});
  pages.addEventListener('touchstart', event => {
    if (event.touches.length !== 2 || !state.pageNodes.length) return;
    pulling?.cancel();
    const start = between(event.touches), frame = pages.getBoundingClientRect();
    state.pinch = {zoom: state.zoom, apart: Math.max(start.apart, 1),
      x: pages.scrollLeft + start.x - frame.left, y: pages.scrollTop + start.y - frame.top};
  }, {passive: true});
  pages.addEventListener('touchmove', event => {
    const pinch = state.pinch;
    if (!pinch || event.touches.length !== 2) return;
    event.preventDefault();
    const now = between(event.touches), frame = pages.getBoundingClientRect();
    zoomTo(pinch.zoom * now.apart / pinch.apart);
    const grown = state.zoom / pinch.zoom;
    pages.scrollLeft = pinch.x * grown - (now.x - frame.left);
    pages.scrollTop = pinch.y * grown - (now.y - frame.top);
  }, {passive: false});
  const lift = event => {
    if (!state.pinch || event.touches.length >= 2) return;
    state.pinch = null;
    layout();
  };
  pages.addEventListener('touchend', lift);
  pages.addEventListener('touchcancel', lift);

  // ── Filled copy ──
  const fillBody = save => JSON.stringify(
    fillRequest({values: state.values, items: state.items, title: name.textContent, documentId, save}));
  const fillUrl = `/api/myai/pdf/${encodeURIComponent(uploadId)}/fill`;
  const asJson = {'Content-Type': 'application/json'};

  /** Keep the filled copy as a document; answers with the stored file and its document. */
  async function saved() {
    select('');
    if (state.saved) return state.saved;
    const data = await answer(await fetch(fillUrl, {method: 'POST', headers: asJson, body: fillBody(true)}),
      'Das PDF konnte nicht ausgefüllt werden.');
    state.saved = data;
    return data;
  }

  async function busy(text, task) {
    if (state.busy) return null;
    state.busy = true;
    done.disabled = true;
    say(text);
    try { return await task(); }
    catch (error) { say(error.message || 'Das hat nicht geklappt.'); return null; }
    finally { state.busy = false; done.disabled = false; }
  }

  /** The filled copy as a file in the page's hands: MyAI stores nothing for it. An untouched PDF stays itself. */
  async function filledFile() {
    select('');
    if (!work()) {
      const response = await fetch(`/api/upload/${encodeURIComponent(uploadId)}`);
      if (!response.ok) throw new Error('Das PDF wurde nicht gefunden.');
      return new File([await response.blob()], `${name.textContent}.pdf`, {type: 'application/pdf'});
    }
    const fileName = `${filledTitle(name.textContent, state.items)}.pdf`;
    const response = state.saved
      ? await fetch(`/api/upload/${encodeURIComponent(state.saved.upload_id)}`)
      : await fetch(fillUrl, {method: 'POST', headers: asJson, body: fillBody(false)});
    if (!response.ok) await answer(response, 'Das PDF konnte nicht ausgefüllt werden.');
    return new File([await response.blob()], state.saved?.name || fileName, {type: 'application/pdf'});
  }

  async function saveAsDocument(report = true) {
    const data = await busy('Wird gespeichert …', saved);
    if (!data) return false;
    const kept = data.document;
    finish(report);
    try { onSaved?.(kept); } catch (_) {}
    window.dispatchEvent(new CustomEvent('myai:pdf-saved', {detail: {document: kept}}));
    notify(`Gespeichert in Dokumente: „${kept.title}“. Das Original bleibt, wie es ist.`, {
      action: 'Öffnen', onAction: () => {
        if (window.documentModule) window.documentModule.injectFreshDoc(kept);
        else void openPdfDocument(kept, {onSaved});
      },
    });
    return true;
  }

  /** Give the PDF to a mail or the chat. A filled copy is kept as a document first, so nothing gets lost. */
  async function passOn(give, problem) {
    const file = await busy('Wird vorbereitet …', async () => {
      if (work()) await saved();
      return filledFile();
    });
    if (!file) return;
    const kept = work() && state.saved?.document;
    finish();
    if (kept) window.dispatchEvent(new CustomEvent('myai:pdf-saved', {detail: {document: kept}}));
    try { await give(file); }
    catch (_) { notify(kept ? `${problem} Das PDF liegt in Dokumente.` : problem); }
  }
  const byMail = () => passOn(reply || mailPdf, 'Das Mailfenster ließ sich nicht öffnen.');
  const toChat = () => passOn(attachPdf, 'Das PDF ließ sich nicht an den Chat hängen.');

  async function download() {
    const file = await busy('Wird vorbereitet …', filledFile);
    if (!file) return;
    state.given = true;
    status.dataset.kind = 'result';
    saveFile(file, file.name, {tell: text => say(text)});
  }

  const passing = () => [
    {id: 'mail', label: reply ? 'Per Mail zurückschicken' : 'Per Mail schicken'},
    {id: 'chat', label: 'An den Chat hängen'},
    {id: 'download', label: 'Herunterladen'},
  ];
  const pass = choice => ({mail: byMail, chat: toChat, download}[choice]?.());

  done.addEventListener('click', async () => {
    if (state.busy) return;
    select('');
    if (!work()) return finish();
    const actions = [{id: 'save', label: 'Als Dokument speichern', primary: true}];
    actions.push(...passing(), {id: '', label: 'Weiter ausfüllen'});
    const fixed = isSigned(state.items) && state.info.fields.length > 0;
    const choice = await ask({
      title: 'Ausgefülltes PDF',
      note: fixed ? 'Mit Unterschrift werden die Angaben fest ins PDF geschrieben.' : '',
      actions,
    });
    if (choice === 'save') await saveAsDocument();
    else await pass(choice);
  });

  more.addEventListener('click', async () => {
    if (state.busy) return;
    const actions = [];
    if (state.undo.length) actions.push({id: 'undo', label: 'Rückgängig'});
    actions.push({id: 'other', label: 'Andere Unterschrift'});
    actions.push(...passing());
    const choice = await ask({title: 'Weitere Aktionen', actions});
    if (choice === 'undo') { restore(state.undo.pop()); changed(); say('Rückgängig gemacht.'); }
    else if (choice === 'other') await sign({other: true});
    else await pass(choice);
  });

  buildPages();
  toolbar.hidden = false;
  done.disabled = false;
  say(state.info.fields.some(field => !field.readonly) ? 'Tippe in ein markiertes Feld und schreib los.' : '');
  ready = true;
  if (signFirst) void startSigning();
  return untilClosed;
}

// A new mail with the PDF attached; nothing is sent.
async function mailPdf(file) {
  const {openAreaMailWindow} = await import('./myaiMailAreaCompose.js?v=20261224v56');
  return openAreaMailWindow({mode: 'new', files: [file], own: true});
}

// The PDF waits in the input of the chat that is open; nothing is sent.
async function attachPdf(file) {
  const files = await import('./fileHandler.js?v=20261223v51');
  document.querySelector('#myai-primary-nav [data-myai-workspace="chat"]')?.click();
  await files.addFiles([file], {skipCrop: true});
  document.querySelector('#message')?.focus();
  notify('Das PDF hängt am Chat. Schreib dazu, was MyAI damit tun soll.');
}

function notify(text, options) {
  import('./ui.js?v=20261223v51').then(ui => ui.showToast(text, options ? {duration: 8000, ...options} : 5000)).catch(() => {});
}
