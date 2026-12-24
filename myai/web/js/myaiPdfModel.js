// What the PDF view knows about a PDF being filled, without any page element:
// the answers to its form fields and the pieces placed on its pages.
// Positions are in PDF points from the top left corner of the page as shown.

const SOURCE = /<!--\s*pdf_(?:form_)?source\s+upload_id="([0-9a-fA-F]{32}(?:\.[A-Za-z0-9]{1,16})?)"/;

export const TEXT_SIZE = 11;
export const CROSS_SIZE = 12;
const MIN_TEXT = 6, MAX_TEXT = 36, MIN_CROSS = 6, MAX_CROSS = 60, MIN_SIGNATURE = 24;

/** The stored file a PDF document points at, or '' for any other document. */
export function pdfSource(content) {
  const match = SOURCE.exec(typeof content === 'string' ? content : '');
  return match ? match[1] : '';
}

/** The readable text of a PDF document without its pointer line and title. */
export function pdfText(content) {
  return String(content || '').replace(/^\s*<!--[^\n]*-->\s*/, '').replace(/^#[^\n]*\n+/, '').trim();
}

/** The name of the copy says what was done: „Vertrag unterschrieben“, „Anmeldung ausgefüllt“. */
export function filledTitle(title, items = []) {
  const given = String(title || '').replace(/\.pdf$/i, '');
  const name = given.replace(/ (ausgefüllt|unterschrieben)$/, '').trim() || 'PDF';
  return `${name} ${isSigned(items) || given.endsWith(' unterschrieben') ? 'unterschrieben' : 'ausgefüllt'}`;
}

const clamp = (value, low, high) => Math.min(Math.max(value, low), Math.max(low, high));

/** Start values of the form fields: what the PDF already holds. */
export function startValues(fields) {
  const values = {};
  for (const field of fields || []) if (!field.readonly) values[field.name] = field.type === 'check' ? !!field.value : String(field.value || '');
  return values;
}

/** The letter size that fits a form field of this height. */
export function fieldTextSize(rect, multiline) {
  return multiline ? Math.min(10, Math.max(6, rect[3] - 4)) : clamp(rect[3] * 0.62, 6, 12);
}

let counter = 0;
const nextId = () => `p${++counter}`;

/** A new text at the place the person tapped; the tap marks the middle of its first line. */
export function newText(page, at, size, pageSize) {
  const item = {id: nextId(), type: 'text', page, x: at.x, y: at.y - size * 0.6, size, text: ''};
  return keepInside(item, pageSize);
}

/** A new cross centred on the place the person tapped. */
export function newCross(page, at, size, pageSize) {
  return keepInside({id: nextId(), type: 'cross', page, x: at.x - size / 2, y: at.y - size / 2, size}, pageSize);
}

/** A signature picture laid on a page: a third of the page wide, centred on `at`. */
export function newSignature(page, at, signature, pageSize) {
  const ratio = signature.height > 0 && signature.width > 0 ? signature.height / signature.width : 0.33;
  let width = Math.min(pageSize.width * 0.34, 200);
  let height = width * ratio;
  if (height > pageSize.height * 0.2) { height = pageSize.height * 0.2; width = height / ratio; }
  const item = {id: nextId(), type: 'signature', page, x: at.x - width / 2, y: at.y - height / 2, width, height, image: signature.image};
  return keepInside(item, pageSize);
}

export function itemSize(item) {
  if (item.type === 'signature') return {width: item.width, height: item.height};
  if (item.type === 'cross') return {width: item.size, height: item.size};
  const lines = String(item.text || '').split('\n');
  const longest = lines.reduce((most, line) => Math.max(most, line.length), 1);
  return {width: Math.max(item.size * 2, longest * item.size * 0.5), height: lines.length * item.size * 1.2};
}

/** The same piece moved so that its top left corner stays on the page. */
export function keepInside(item, pageSize) {
  const size = itemSize(item);
  const margin = item.type === 'text' ? Math.min(size.width, item.size * 2) : size.width;
  return {
    ...item,
    x: clamp(item.x, 0, pageSize.width - margin),
    y: clamp(item.y, 0, pageSize.height - Math.min(size.height, pageSize.height)),
  };
}

export function moved(item, dx, dy, pageSize) {
  return keepInside({...item, x: item.x + dx, y: item.y + dy}, pageSize);
}

/** Larger or smaller by one step (text, cross) — `step` is +1 or −1. */
export function resized(item, step, pageSize) {
  if (item.type === 'text') return keepInside({...item, size: clamp(item.size + step, MIN_TEXT, MAX_TEXT)}, pageSize);
  if (item.type === 'cross') {
    const size = clamp(item.size + 2 * step, MIN_CROSS, MAX_CROSS);
    const shift = (item.size - size) / 2;
    return keepInside({...item, size, x: item.x + shift, y: item.y + shift}, pageSize);
  }
  return item;
}

/** A signature pulled at its lower right corner: the shape stays, the top left corner too. */
export function stretched(item, dx, dy, pageSize) {
  if (item.type !== 'signature') return item;
  const ratio = item.height / item.width;
  // The wider of both pulls decides, so a pull along either edge works.
  const wanted = Math.max(item.width + dx, (item.height + dy) / ratio);
  const most = Math.min(pageSize.width - item.x, (pageSize.height - item.y) / ratio);
  const width = clamp(wanted, MIN_SIGNATURE, most);
  return {...item, width, height: width * ratio};
}

/** What the server gets: the answers and every placed piece that shows something. */
export function fillRequest({values, items, title, documentId, save}) {
  const added = [];
  for (const item of items || []) {
    const base = {type: item.type, page: item.page, x: round(item.x), y: round(item.y)};
    if (item.type === 'text') {
      if (!String(item.text || '').trim()) continue;
      added.push({...base, size: round(item.size), text: item.text});
    } else if (item.type === 'cross') added.push({...base, size: round(item.size)});
    else added.push({...base, width: round(item.width), height: round(item.height), image: item.image});
  }
  const body = {values: {...values}, added, title: filledTitle(title, added), save: !!save};
  if (documentId) body.document_id = documentId;
  return body;
}

const round = value => Math.round(value * 100) / 100;

export function isSigned(items) {
  return (items || []).some(item => item.type === 'signature');
}

/** Something to keep: an answer differs from the PDF's own, or a piece shows something. */
export function hasWork(fields, values, items) {
  const start = startValues(fields);
  if (Object.keys(start).some(name => start[name] !== values[name])) return true;
  return (items || []).some(item => item.type !== 'text' || String(item.text || '').trim());
}

/** The states of a kept step for „Rückgängig“: copies, so later changes do not reach them. */
export function snapshot(values, items) {
  return {values: {...values}, items: (items || []).map(item => ({...item}))};
}

/** The size at which a page is drawn: sharp on the screen, bounded for small phones. */
export function drawScale(pageWidth, shownWidth, pixelRatio, pageHeight) {
  const wanted = (shownWidth / pageWidth) * Math.min(Math.max(pixelRatio || 1, 1), 2.5);
  const most = Math.sqrt(8_000_000 / (pageWidth * pageHeight));
  return Math.min(wanted, most);
}

/** The drawn or typed signature cut to its ink, as a picture of bounded size. */
export function inkBounds(alpha, width, height, padding = 6) {
  let left = width, top = height, right = -1, bottom = -1;
  for (let y = 0; y < height; y++) {
    for (let x = 0; x < width; x++) {
      if (alpha[(y * width + x) * 4 + 3] > 8) {
        if (x < left) left = x;
        if (x > right) right = x;
        if (y < top) top = y;
        if (y > bottom) bottom = y;
      }
    }
  }
  if (right < 0) return null;
  left = Math.max(0, left - padding);
  top = Math.max(0, top - padding);
  right = Math.min(width - 1, right + padding);
  bottom = Math.min(height - 1, bottom + padding);
  return {x: left, y: top, width: right - left + 1, height: bottom - top + 1};
}

/**
 * A photo of a signature on paper becomes ink on nothing, in place: the paper (the lightest part
 * of the picture) turns see-through, everything clearly darker turns the given ink colour, the
 * darker the more solid. Returns the share of pixels that kept ink (0 to 1).
 */
export function photoInk(pixels, width, height, ink = [20, 30, 90]) {
  const count = width * height;
  if (!count) return 0;
  const light = new Uint8Array(count);
  const histogram = new Uint32Array(256);
  for (let index = 0; index < count; index++) {
    const at = index * 4;
    const alpha = pixels[at + 3] / 255;
    // A see-through pixel counts as white paper.
    const value = Math.round((0.299 * pixels[at] + 0.587 * pixels[at + 1] + 0.114 * pixels[at + 2]) * alpha + 255 * (1 - alpha));
    light[index] = value;
    histogram[value]++;
  }
  // The paper: as light as the lightest tenth of the picture (shadows and grey paper included).
  let paper = 255;
  for (let seen = 0; paper > 0; paper--) {
    seen += histogram[paper];
    if (seen >= count * 0.1) break;
  }
  const limit = paper * 0.62;
  const solid = paper * 0.32;
  let inked = 0;
  for (let index = 0; index < count; index++) {
    const at = index * 4;
    const value = light[index];
    if (value >= limit) { pixels[at + 3] = 0; continue; }
    inked++;
    pixels[at] = ink[0]; pixels[at + 1] = ink[1]; pixels[at + 2] = ink[2];
    pixels[at + 3] = value <= solid ? 255 : Math.round(255 * (limit - value) / (limit - solid));
  }
  return inked / count;
}

/**
 * Width and height of a picture read from the start of its file, without unpacking it:
 * PNG, JPEG, GIF, WebP and BMP. Null when the start says nothing (another kind, a broken file).
 */
export function pictureSize(bytes) {
  const at = (index, length) => (index + length <= bytes.length ? bytes.subarray(index, index + length) : null);
  const big16 = index => (bytes[index] << 8) | bytes[index + 1];
  const big32 = index => ((bytes[index] << 24) >>> 0) + (bytes[index + 1] << 16) + (bytes[index + 2] << 8) + bytes[index + 3];
  const little16 = index => bytes[index] | (bytes[index + 1] << 8);
  const little32 = index => (bytes[index] | (bytes[index + 1] << 8) | (bytes[index + 2] << 16)) + bytes[index + 3] * 0x1000000;
  const text = (index, length) => { const part = at(index, length); return part ? String.fromCharCode(...part) : ''; };
  const sized = (width, height) => (width > 0 && height > 0 ? {width, height} : null);
  if (text(1, 3) === 'PNG' && text(12, 4) === 'IHDR' && at(16, 8)) return sized(big32(16), big32(20));
  if (text(0, 4) === 'GIF8' && at(6, 4)) return sized(little16(6), little16(8));
  if (text(0, 2) === 'BM' && at(18, 8)) return sized(Math.abs(little32(18) | 0), Math.abs(little32(22) | 0));
  if (text(0, 4) === 'RIFF' && text(8, 4) === 'WEBP') {
    const kind = text(12, 4);
    if (kind === 'VP8X' && at(24, 6)) return sized(1 + (bytes[24] | (bytes[25] << 8) | (bytes[26] << 16)), 1 + (bytes[27] | (bytes[28] << 8) | (bytes[29] << 16)));
    if (kind === 'VP8L' && at(21, 4)) {
      const bits = little32(21);
      return sized(1 + (bits & 0x3fff), 1 + ((bits >>> 14) & 0x3fff));
    }
    if (kind === 'VP8 ' && at(26, 4)) return sized(little16(26) & 0x3fff, little16(28) & 0x3fff);
    return null;
  }
  if (bytes[0] === 0xff && bytes[1] === 0xd8) {
    // JPEG: segment by segment up to the frame header (SOF), whose height and width come first.
    let index = 2;
    while (index + 9 <= bytes.length) {
      if (bytes[index] !== 0xff) return null;
      const marker = bytes[index + 1];
      if (marker === 0xff) { index++; continue; }
      if (marker === 0xd8 || marker === 0x01 || (marker >= 0xd0 && marker <= 0xd7)) { index += 2; continue; }
      if (marker >= 0xc0 && marker <= 0xcf && ![0xc4, 0xc8, 0xcc].includes(marker)) return sized(big16(index + 7), big16(index + 5));
      if (marker === 0xd9 || marker === 0xda) return null;
      index += 2 + big16(index + 2);
    }
  }
  return null;
}
