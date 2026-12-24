// The person's signature for PDFs: draw it with a finger or the mouse, type the name or take
// a photo of it on paper; keep it on this device and use it again.
//
// A signature is a picture (PNG with a see-through background). It is personal: it is
// sent to MyAI's own server on this device only, never to a model and never into a log.
//
// Drawing uses a per-stroke smoother: each stroke is rounded by corner cutting and drawn
// as a curve through the points; slower strokes are thicker, like ink.

import { inkBounds, photoInk, pictureSize } from './myaiPdfModel.js?v=20261210v10';

const ROUTE = '/api/myai/pdf/signatures';
const NOTE = 'Das ist ein Bild deiner Unterschrift, keine qualifizierte elektronische Signatur.';
const KEPT = 'Bleibt nur auf diesem Gerät. Auf anderen Geräten legst du sie einmal neu an.';
const MAX_SIDE = 1200;
const MAX_PHOTO_BYTES = 10 * 1024 * 1024;
const PHOTO_SIDE = 1600;
// Unpacked, each pixel takes four bytes: 40 million are 160 MB, about what a phone can spare.
const MAX_PHOTO_PIXELS = 40_000_000;
const UNREADABLE = 'Das Bild lässt sich nicht öffnen. Bitte ein Foto (JPG oder PNG) wählen.';
const NO_INK = 'Auf dem Bild ist keine Unterschrift zu erkennen. Am besten auf weißem Papier, gut beleuchtet.';

// Ink blue, from tokens.css like every colour.
const inkColour = () => getComputedStyle(document.documentElement).getPropertyValue('--signature-ink').trim() || 'navy';

async function answer(response, fallback) {
  let data = null;
  try { data = await response.json(); } catch (_) {}
  if (!response.ok) throw new Error((data && typeof data.detail === 'string' && data.detail) || fallback);
  return data;
}

export async function listSignatures() {
  const data = await answer(await fetch(ROUTE, {cache: 'no-store'}), 'Die Unterschrift konnte nicht geladen werden.');
  return Array.isArray(data.signatures) ? data.signatures.filter(valid) : [];
}

export async function saveSignature(image) {
  return answer(await fetch(ROUTE, {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({image}),
  }), 'Die Unterschrift konnte nicht gespeichert werden.');
}

export async function deleteSignature(id) {
  await answer(await fetch(`${ROUTE}/${encodeURIComponent(id)}`, {method: 'DELETE'}), 'Die Unterschrift konnte nicht gelöscht werden.');
}

function valid(signature) {
  return !!signature && typeof signature.image === 'string' && /^data:image\/png;base64,[A-Za-z0-9+/=]+$/.test(signature.image)
    && signature.width > 0 && signature.height > 0;
}

class SmoothPad {
  constructor(canvas, opts = {}) {
    this.canvas = canvas;
    this.ctx = canvas.getContext('2d');
    this.minWidth = opts.minWidth ?? 1.0;
    this.maxWidth = opts.maxWidth ?? 3.0;
    this.color = opts.color ?? inkColour();
    // Heavy-smoothing knobs (much smoother than v1):
    //  - minDistance: jitter floor (px) — bigger = more aggressive thinning
    //  - emaAlpha: live EMA on incoming points (lower = smoother, laggier)
    //  - chaikinIters: Chaikin corner-cutting passes on stroke-end redraw
    //    (each pass roughly doubles segment count and rounds every corner;
    //    3 passes is silky, 4 is glass)
    //  - tension: secondary Catmull-Rom tightness for the final cubic curve
    this.minDistance = opts.minDistance ?? 5.0;
    this.emaAlpha = opts.emaAlpha ?? 0.15;
    this.chaikinIters = opts.chaikinIters ?? 4;
    this.tension = opts.tension ?? 0.35;
    this._strokes = [];   // array of { points: [{x,y,t,p}] }
    this._current = null;
    this._currentSmoothed = null; // EMA point used for live drawing
    this._isEmpty = true;
    this._wirePointer();
    this.clear();
  }

  _wirePointer() {
    const c = this.canvas;
    c.style.touchAction = 'none';
    c.addEventListener('pointerdown', (e) => this._onDown(e));
    c.addEventListener('pointermove', (e) => this._onMove(e));
    c.addEventListener('pointerup',   (e) => this._onUp(e));
    c.addEventListener('pointercancel', (e) => this._onUp(e));
    c.addEventListener('pointerleave', (e) => this._onUp(e));
  }

  _toLocal(e) {
    const r = this.canvas.getBoundingClientRect();
    const sx = this.canvas.width / r.width;
    const sy = this.canvas.height / r.height;
    return {
      x: (e.clientX - r.left) * sx,
      y: (e.clientY - r.top) * sy,
      t: performance.now(),
      p: e.pressure && e.pressure > 0 ? e.pressure : 0.5,
    };
  }

  _onDown(e) {
    e.preventDefault();
    this.canvas.setPointerCapture(e.pointerId);
    const raw = this._toLocal(e);
    this._current = { points: [raw] };
    this._currentSmoothed = { ...raw };
    this._strokes.push(this._current);
    this._isEmpty = false;
  }

  _onMove(e) {
    if (!this._current) return;
    e.preventDefault();
    const raw = this._toLocal(e);
    const pts = this._current.points;
    const last = pts[pts.length - 1];
    if (Math.hypot(raw.x - last.x, raw.y - last.y) < this.minDistance) return;
    // EMA the incoming point against the running smoothed point so the live
    // preview already reads as smooth (the final stroke-end pass will smooth
    // further via Catmull-Rom).
    const a = this.emaAlpha;
    const sm = this._currentSmoothed;
    const smoothed = {
      x: sm.x + a * (raw.x - sm.x),
      y: sm.y + a * (raw.y - sm.y),
      t: raw.t,
      p: sm.p + a * (raw.p - sm.p),
    };
    this._currentSmoothed = smoothed;
    pts.push(smoothed);
    if (pts.length >= 3) {
      this._drawSegment(pts[pts.length - 3], pts[pts.length - 2], pts[pts.length - 1]);
    } else if (pts.length === 2) {
      const [a0, b0] = pts;
      this._strokeLine(a0, b0, this._widthBetween(a0, b0));
    }
  }

  _onUp(e) {
    if (!this._current) return;
    try { this.canvas.releasePointerCapture(e.pointerId); } catch (_) {}
    // Heavy-smoothing finalize: redraw the just-finished stroke as a
    // Catmull-Rom-fit cubic (much smoother than incremental quadratics).
    const stroke = this._current;
    this._current = null;
    this._currentSmoothed = null;
    if (stroke) this._repaintAll();
    this.onChange?.();
  }

  _repaintAll() {
    this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    for (const stroke of this._strokes) {
      this._drawStrokeSmooth(stroke.points);
    }
  }

  _chaikinPass(pts) {
    // Each interior pair (a,b) becomes two new points at 1/4 and 3/4 along
    // the segment. Endpoints preserved.
    if (pts.length < 3) return pts;
    const out = [pts[0]];
    for (let i = 0; i < pts.length - 1; i++) {
      const a = pts[i], b = pts[i + 1];
      out.push({
        x: a.x * 0.75 + b.x * 0.25,
        y: a.y * 0.75 + b.y * 0.25,
        t: a.t, p: (a.p + b.p) / 2,
      });
      out.push({
        x: a.x * 0.25 + b.x * 0.75,
        y: a.y * 0.25 + b.y * 0.75,
        t: b.t, p: (a.p + b.p) / 2,
      });
    }
    out.push(pts[pts.length - 1]);
    return out;
  }

  _drawStrokeSmooth(pts) {
    if (!pts || !pts.length) return;
    if (pts.length === 1) {
      // A tap: the dot on an i.
      this.ctx.fillStyle = this.color;
      this.ctx.beginPath();
      this.ctx.arc(pts[0].x, pts[0].y, this.maxWidth * 0.6, 0, Math.PI * 2);
      this.ctx.fill();
      return;
    }
    if (pts.length === 2) {
      this._strokeLine(pts[0], pts[1], this._widthBetween(pts[0], pts[1]));
      return;
    }
    // Aggressive smoothing: N passes of Chaikin's corner-cutting, then a
    // Catmull-Rom cubic through the densified points.
    let smoothed = pts;
    for (let i = 0; i < this.chaikinIters; i++) {
      smoothed = this._chaikinPass(smoothed);
    }
    const ctx = this.ctx;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.strokeStyle = this.color;
    const t = Math.max(0.05, Math.min(1, this.tension));
    const padded = [smoothed[0], ...smoothed, smoothed[smoothed.length - 1]];
    for (let i = 1; i < padded.length - 2; i++) {
      const p0 = padded[i - 1];
      const p1 = padded[i];
      const p2 = padded[i + 1];
      const p3 = padded[i + 2];
      const c1 = {
        x: p1.x + ((p2.x - p0.x) / 6) * t * 3,
        y: p1.y + ((p2.y - p0.y) / 6) * t * 3,
      };
      const c2 = {
        x: p2.x - ((p3.x - p1.x) / 6) * t * 3,
        y: p2.y - ((p3.y - p1.y) / 6) * t * 3,
      };
      const w = this._widthBetween(p1, p2);
      ctx.lineWidth = w;
      ctx.beginPath();
      ctx.moveTo(p1.x, p1.y);
      ctx.bezierCurveTo(c1.x, c1.y, c2.x, c2.y, p2.x, p2.y);
      ctx.stroke();
    }
  }

  _widthBetween(a, b) {
    const dt = Math.max(1, b.t - a.t);
    const dist = Math.hypot(b.x - a.x, b.y - a.y);
    const v = dist / dt;          // px/ms
    // Slower strokes → thicker line. Tunable mapping.
    const k = 1 / (1 + v * 4);
    let w = this.minWidth + (this.maxWidth - this.minWidth) * k;
    // Stylus pressure further modulates
    const pAvg = (a.p + b.p) / 2;
    w *= 0.6 + 0.8 * pAvg;
    return Math.max(this.minWidth * 0.8, Math.min(this.maxWidth * 1.2, w));
  }

  _strokeLine(a, b, width) {
    const ctx = this.ctx;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.strokeStyle = this.color;
    ctx.lineWidth = width;
    ctx.beginPath();
    ctx.moveTo(a.x, a.y);
    ctx.lineTo(b.x, b.y);
    ctx.stroke();
  }

  _drawSegment(p0, p1, p2) {
    // Quadratic bezier from mid(p0,p1) to mid(p1,p2) with control p1.
    const m1 = { x: (p0.x + p1.x) / 2, y: (p0.y + p1.y) / 2 };
    const m2 = { x: (p1.x + p2.x) / 2, y: (p1.y + p2.y) / 2 };
    const w = this._widthBetween(p1, p2);
    const ctx = this.ctx;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    ctx.strokeStyle = this.color;
    ctx.lineWidth = w;
    ctx.beginPath();
    ctx.moveTo(m1.x, m1.y);
    ctx.quadraticCurveTo(p1.x, p1.y, m2.x, m2.y);
    ctx.stroke();
  }

  clear() {
    this.ctx.clearRect(0, 0, this.canvas.width, this.canvas.height);
    this._strokes = [];
    this._current = null;
    this._isEmpty = true;
    this.onChange?.();
  }

  undo() {
    if (!this._strokes.length) return;
    this._strokes.pop();
    this._repaintAll();
    this._isEmpty = this._strokes.length === 0;
    this.onChange?.();
  }

  isEmpty() { return this._isEmpty; }
}

/** The ink of a canvas as a PNG cut to its edges, or null when nothing is drawn. */
function inkPicture(canvas) {
  const context = canvas.getContext('2d');
  const bounds = inkBounds(context.getImageData(0, 0, canvas.width, canvas.height).data, canvas.width, canvas.height);
  if (!bounds) return null;
  const scale = Math.min(1, MAX_SIDE / Math.max(bounds.width, bounds.height));
  const cut = document.createElement('canvas');
  cut.width = Math.max(1, Math.round(bounds.width * scale));
  cut.height = Math.max(1, Math.round(bounds.height * scale));
  cut.getContext('2d').drawImage(canvas, bounds.x, bounds.y, bounds.width, bounds.height, 0, 0, cut.width, cut.height);
  return {image: cut.toDataURL('image/png'), width: cut.width, height: cut.height};
}

/** A typed name in the handwriting font, as a picture like a drawn one. */
async function typedPicture(name) {
  const text = name.trim().slice(0, 80);
  if (!text) return null;
  const font = `96px ${getComputedStyle(document.documentElement).getPropertyValue('--font-signature').trim() || 'cursive'}`;
  try { await document.fonts.load(font, text); } catch (_) {}
  const canvas = document.createElement('canvas');
  const measure = canvas.getContext('2d');
  measure.font = font;
  canvas.width = Math.min(2400, Math.ceil(measure.measureText(text).width) + 60);
  canvas.height = 200;
  const context = canvas.getContext('2d');
  context.font = font;
  context.fillStyle = inkColour();
  context.textBaseline = 'middle';
  context.fillText(text, 30, 100);
  return inkPicture(canvas);
}

/** The colour of the ink as red, green and blue, for pictures made in the page. */
function inkRgb() {
  const probe = document.createElement('canvas').getContext('2d');
  probe.fillStyle = inkColour();
  probe.fillRect(0, 0, 1, 1);
  return [...probe.getImageData(0, 0, 1, 1).data.slice(0, 3)];
}

/**
 * A photo or picture of a signature on paper, as a picture like a drawn one. Everything happens
 * here in the page: only the finished signature goes on, the same way as a drawn one.
 */
/**
 * The size of a picture before it is unpacked: from the start of the file, otherwise from the
 * browser's picture element, which learns the size without drawing the picture.
 */
async function photoSize(file) {
  const known = pictureSize(new Uint8Array(await file.slice(0, 256 * 1024).arrayBuffer()));
  if (known) return known;
  const url = URL.createObjectURL(file);
  try {
    const picture = new Image();
    picture.decoding = 'async';
    await new Promise((resolve, reject) => { picture.onload = resolve; picture.onerror = reject; picture.src = url; });
    return {width: picture.naturalWidth, height: picture.naturalHeight};
  } catch (_) {
    throw new Error(UNREADABLE);
  } finally { URL.revokeObjectURL(url); }
}

async function photoPicture(file) {
  if (!file) return null;
  if (file.size > MAX_PHOTO_BYTES) throw new Error('Das Bild ist größer als 10 MB.');
  const size = await photoSize(file);
  if (!size.width || !size.height) throw new Error(UNREADABLE);
  if (size.width * size.height > MAX_PHOTO_PIXELS) {
    throw new Error('Das Bild ist zu groß (mehr als 40 Megapixel). Bitte ein kleineres Foto wählen.');
  }
  // Unpacked straight to the size that is used; only the width is given, so a turned photo keeps its shape.
  const shrink = Math.min(1, PHOTO_SIDE / Math.max(size.width, size.height));
  let bitmap;
  try {
    bitmap = await createImageBitmap(file, shrink < 1 ? {resizeWidth: Math.max(1, Math.round(size.width * shrink)), resizeQuality: 'high'} : {});
  } catch (_) { throw new Error(UNREADABLE); }
  try {
    if (!bitmap.width || !bitmap.height) throw new Error(NO_INK);
    const scale = Math.min(1, PHOTO_SIDE / Math.max(bitmap.width, bitmap.height));
    const canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(bitmap.width * scale));
    canvas.height = Math.max(1, Math.round(bitmap.height * scale));
    const context = canvas.getContext('2d', {willReadFrequently: true});
    context.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const pixels = context.getImageData(0, 0, canvas.width, canvas.height);
    const share = photoInk(pixels.data, canvas.width, canvas.height, inkRgb());
    // No ink, or so much that it is no signature on paper (a dark photo, a picture of something else).
    if (!share || share > 0.35) throw new Error(NO_INK);
    context.putImageData(pixels, 0, 0);
    const picture = inkPicture(canvas);
    if (!picture) throw new Error(NO_INK);
    return picture;
  } finally { bitmap.close?.(); }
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

/**
 * Ask for a signature: one of the kept ones, a drawn one, a typed name or one from a photo.
 * Resolves to {image, width, height} or null when the person closes the sheet.
 */
export function chooseSignature(host = document.body) {
  return new Promise(resolve => {
    const sheet = element('dialog', {class: 'myai-pdf-sheet myai-sign-sheet', 'aria-label': 'Unterschrift'});
    const status = element('p', {class: 'myai-pdf-sheet-status', role: 'status'});
    const kept = element('div', {class: 'myai-sign-kept', hidden: true});
    const draw = element('button', {type: 'button', role: 'tab', 'data-sign-tab': 'draw', 'aria-selected': 'true', text: 'Zeichnen'});
    const type = element('button', {type: 'button', role: 'tab', 'data-sign-tab': 'type', 'aria-selected': 'false', text: 'Tippen'});
    const photo = element('button', {type: 'button', role: 'tab', 'data-sign-tab': 'photo', 'aria-selected': 'false', text: 'Foto'});
    const canvas = element('canvas', {class: 'myai-sign-pad', 'aria-label': 'Hier mit dem Finger oder der Maus unterschreiben'});
    const clear = element('button', {type: 'button', 'data-sign-clear': true, text: 'Neu zeichnen', disabled: true});
    const drawPane = element('div', {class: 'myai-sign-pane', 'data-sign-pane': 'draw'}, canvas, clear);
    const name = element('input', {type: 'text', 'data-sign-name': true, maxlength: '80', placeholder: 'Vor- und Nachname', autocomplete: 'name', 'aria-label': 'Dein Name'});
    const preview = element('p', {class: 'myai-sign-typed', 'aria-hidden': 'true'});
    const typePane = element('div', {class: 'myai-sign-pane', 'data-sign-pane': 'type', hidden: true}, name, preview);
    const photoFile = element('input', {type: 'file', accept: 'image/*', 'data-sign-photo-file': true, hidden: true});
    const photoPick = element('button', {type: 'button', 'data-sign-photo': true, text: 'Foto oder Bild wählen'});
    const photoHint = element('p', {class: 'myai-sign-note', text: 'Unterschrift auf weißem Papier, gut beleuchtet.'});
    const photoShown = element('img', {class: 'myai-sign-photo', alt: 'Deine Unterschrift aus dem Bild', hidden: true});
    const photoPane = element('div', {class: 'myai-sign-pane', 'data-sign-pane': 'photo', hidden: true}, photoPick, photoHint, photoShown, photoFile);
    const remember = element('input', {type: 'checkbox', 'data-sign-remember': true, checked: true});
    const use = element('button', {type: 'button', class: 'myai-pdf-primary', 'data-sign-use': true, disabled: true, text: 'Übernehmen'});
    const cancel = element('button', {type: 'button', 'data-sign-cancel': true, text: 'Abbrechen'});
    sheet.append(
      element('h2', {text: 'Unterschrift'}),
      kept,
      element('div', {class: 'myai-sign-tabs', role: 'tablist'}, draw, type, photo),
      drawPane, typePane, photoPane,
      element('label', {class: 'myai-sign-remember'}, remember, element('span', {}, 'Für später merken', element('small', {text: KEPT}))),
      element('p', {class: 'myai-sign-note', text: NOTE}),
      status,
      element('div', {class: 'myai-pdf-sheet-actions'}, cancel, use),
    );
    host.append(sheet);

    let mode = 'draw', pad = null, done = false, fromPhoto = null;
    const finish = value => {
      if (done) return;
      done = true;
      sheet.close();
      sheet.remove();
      resolve(value);
    };
    const ready = () => {
      use.disabled = mode === 'draw' ? !pad || pad.isEmpty() : mode === 'type' ? !name.value.trim() : !fromPhoto;
      clear.disabled = !pad || pad.isEmpty();
    };
    const show = next => {
      mode = next;
      draw.setAttribute('aria-selected', String(mode === 'draw'));
      type.setAttribute('aria-selected', String(mode === 'type'));
      photo.setAttribute('aria-selected', String(mode === 'photo'));
      drawPane.hidden = mode !== 'draw';
      typePane.hidden = mode !== 'type';
      photoPane.hidden = mode !== 'photo';
      if (mode === 'type') name.focus();
      ready();
    };
    draw.addEventListener('click', () => show('draw'));
    type.addEventListener('click', () => show('type'));
    photo.addEventListener('click', () => show('photo'));
    photoPick.addEventListener('click', () => photoFile.click());
    photoFile.addEventListener('change', async () => {
      const [file] = photoFile.files;
      photoFile.value = '';
      if (!file) return;
      status.textContent = 'Das Bild wird vorbereitet …';
      try {
        fromPhoto = await photoPicture(file);
        photoShown.src = fromPhoto.image;
        photoShown.hidden = false;
        photoHint.hidden = true;
        photoPick.textContent = 'Anderes Bild wählen';
        status.textContent = '';
      } catch (error) {
        fromPhoto = null;
        photoShown.hidden = true;
        photoShown.removeAttribute('src');
        status.textContent = error.message;
      }
      ready();
    });
    name.addEventListener('input', () => { preview.textContent = name.value; ready(); });
    clear.addEventListener('click', () => pad.clear());
    cancel.addEventListener('click', () => finish(null));
    sheet.addEventListener('cancel', event => { event.preventDefault(); finish(null); });
    use.addEventListener('click', async () => {
      use.disabled = true;
      const picture = mode === 'draw' ? inkPicture(canvas) : mode === 'type' ? await typedPicture(name.value) : fromPhoto && {...fromPhoto};
      if (!picture) { status.textContent = 'Bitte zuerst unterschreiben.'; ready(); return; }
      if (remember.checked) {
        try { Object.assign(picture, await saveSignature(picture.image)); }
        catch (error) { status.textContent = error.message; ready(); return; }
      }
      finish(picture);
    });

    function showKept(signatures) {
      kept.replaceChildren();
      kept.hidden = !signatures.length;
      if (!signatures.length) return;
      kept.append(element('p', {class: 'myai-sign-kept-title', text: 'Gemerkt'}));
      for (const signature of signatures) {
        const pick = element('button', {type: 'button', class: 'myai-sign-kept-pick', 'data-sign-kept': signature.id, 'aria-label': 'Diese Unterschrift verwenden'},
          element('img', {src: signature.image, alt: ''}));
        const remove = element('button', {type: 'button', class: 'myai-sign-kept-remove', 'data-sign-remove': signature.id, 'aria-label': 'Diese Unterschrift löschen', text: 'Löschen'});
        pick.addEventListener('click', () => finish({image: signature.image, width: signature.width, height: signature.height}));
        remove.addEventListener('click', async () => {
          try {
            await deleteSignature(signature.id);
            const rest = signatures.filter(other => other !== signature);
            showKept(rest);
            status.replaceChildren('Unterschrift gelöscht. ');
            const undo = element('button', {type: 'button', 'data-sign-undo': true, text: 'Rückgängig'});
            undo.addEventListener('click', async () => {
              try { showKept([await saveSignature(signature.image), ...rest]); status.textContent = ''; }
              catch (error) { status.textContent = error.message; }
            });
            status.append(undo);
          } catch (error) { status.textContent = error.message; }
        });
        kept.append(element('div', {class: 'myai-sign-kept-row'}, pick, remove));
      }
    }

    sheet.showModal();
    // The pad is as sharp as the screen; its size is known once the sheet shows.
    const box = canvas.getBoundingClientRect();
    const ratio = Math.min(Math.max(window.devicePixelRatio || 1, 1), 3);
    canvas.width = Math.round(box.width * ratio);
    canvas.height = Math.round(box.height * ratio);
    pad = new SmoothPad(canvas, {minWidth: 1.6 * ratio, maxWidth: 3.6 * ratio, minDistance: 2.5 * ratio});
    pad.onChange = ready;
    ready();
    listSignatures().then(showKept).catch(() => {});
  });
}
