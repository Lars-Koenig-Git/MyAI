// MyAI: pictures in documents.
//
// The writing view puts a picture into the text as a Markdown image with an
// address of this app (/api/upload/<id>). Here a picture is checked, a big
// photo is made smaller, and the file goes to MyAI, which cleans it (no place
// data, nothing hidden after the picture) and keeps it with the person's other
// files. The gallery helpers copy a picture of the MyAI gallery the same way.

import { cleanAlt } from './myaiRichText.js?v=20261205v1';

export const MAX_BYTES = 10 * 1024 * 1024;
// Picture points after making a picture smaller (about 3100 × 2100): sharp on
// screens, small on disk. Counted by area, so a long screenshot keeps its width
// and stays readable.
export const MAX_AREA = 6_500_000;
// Photos above this size are made smaller even when their sides are short.
export const SHRINK_BYTES = 3 * 1024 * 1024;
export const ACCEPT = 'image/png,image/jpeg,image/webp,image/gif';
export const UNSUPPORTED = 'Nur Bilder im Format PNG, JPEG, WebP oder GIF lassen sich einfügen.';
export const TOO_BIG = 'Das Bild ist größer als 10 MB.';
export const HEIF = 'Dieses Fotoformat kann MyAI noch nicht einfügen. Speichere das Foto als JPEG und versuch es noch einmal.';
const UNREADABLE = 'Das Bild lässt sich nicht lesen.';
const FAILED = 'Das Bild konnte nicht eingefügt werden.';

// The type from the first bytes, never from the file name.
export function sniffType(bytes) {
  const b = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes || []);
  const starts = (...values) => values.every((value, i) => b[i] === value);
  if (starts(0x89, 0x50, 0x4e, 0x47, 0x0d, 0x0a, 0x1a, 0x0a)) return 'image/png';
  if (starts(0xff, 0xd8, 0xff)) return 'image/jpeg';
  if (starts(0x47, 0x49, 0x46, 0x38) && (b[4] === 0x37 || b[4] === 0x39) && b[5] === 0x61) return 'image/gif';
  if (starts(0x52, 0x49, 0x46, 0x46) && b[8] === 0x57 && b[9] === 0x45 && b[10] === 0x42 && b[11] === 0x50) return 'image/webp';
  return '';
}

// HEIC/HEIF/AVIF photos (iPhone, some Android cameras) cannot be inserted yet.
export function isHeif(bytes) {
  const b = bytes instanceof Uint8Array ? bytes : new Uint8Array(bytes || []);
  const text = String.fromCharCode(...b.subarray(4, 12));
  return /^ftyp(heic|heix|heim|heis|hevc|hevx|mif1|msf1|avif|avis)$/.test(text);
}

// How a picture is made smaller, or null when it stays as it is. GIFs keep
// their animation and are never redrawn.
export function shrinkPlan({ type, size, width, height }) {
  if (type === 'image/gif' || !(width > 0 && height > 0)) return null;
  const area = width * height;
  if (area <= MAX_AREA && size <= SHRINK_BYTES) return null;
  const scale = Math.min(1, Math.sqrt(MAX_AREA / area));
  return {
    width: Math.max(1, Math.round(width * scale)),
    height: Math.max(1, Math.round(height * scale)),
    type: type === 'image/png' ? 'image/png' : type === 'image/webp' ? 'image/webp' : 'image/jpeg',
    quality: 0.86,
  };
}

// Files of a paste or drop that may be pictures (checked again by content).
export function imageFiles(list) {
  return [...(list || [])].filter(file => file && (/^image\//i.test(file.type || '') || /\.(png|jpe?g|webp|gif)$/i.test(file.name || '')));
}

function canvasBlob(canvas, type, quality) {
  if (canvas.convertToBlob) return canvas.convertToBlob({ type, quality });
  return new Promise(resolve => canvas.toBlob(resolve, type, quality));
}

// Check the picture and make a big photo smaller. Drawing it anew also turns
// the photo upright and leaves its camera data behind.
export async function prepareImage(file) {
  const head = new Uint8Array(await file.slice(0, 16).arrayBuffer());
  const type = sniffType(head);
  if (!type) throw new Error(isHeif(head) ? HEIF : UNSUPPORTED);
  if (type === 'image/gif') {
    if (file.size > MAX_BYTES) throw new Error(TOO_BIG);
    return file;
  }
  let bitmap;
  try {
    bitmap = await createImageBitmap(file, { imageOrientation: 'from-image' });
  } catch {
    throw new Error(UNREADABLE);
  }
  try {
    const plan = shrinkPlan({ type, size: file.size, width: bitmap.width, height: bitmap.height });
    if (!plan) {
      if (file.size > MAX_BYTES) throw new Error(TOO_BIG);
      return file;
    }
    const canvas = typeof OffscreenCanvas === 'function' ? new OffscreenCanvas(plan.width, plan.height)
      : Object.assign(document.createElement('canvas'), { width: plan.width, height: plan.height });
    const context = canvas.getContext('2d');
    context.imageSmoothingQuality = 'high';
    context.drawImage(bitmap, 0, 0, plan.width, plan.height);
    let blob = await canvasBlob(canvas, plan.type, plan.quality);
    // A very detailed screenshot can stay big as PNG; WebP keeps transparency.
    if (blob && blob.size > MAX_BYTES && plan.type === 'image/png') blob = await canvasBlob(canvas, 'image/webp', 0.9);
    if (!blob) throw new Error(UNREADABLE);
    if (blob.size > MAX_BYTES) throw new Error(TOO_BIG);
    return blob;
  } finally {
    bitmap.close?.();
  }
}

async function answer(response) {
  let data = null;
  try { data = await response.json(); } catch { /* no JSON */ }
  if (!response.ok) {
    const detail = typeof data?.detail === 'string' ? data.detail : typeof data?.message === 'string' ? data.message : '';
    const error = new Error(response.status === 413 ? TOO_BIG : detail && /[äöüÄÖÜß]|Bild/.test(detail) ? detail : FAILED);
    error.status = response.status;
    throw error;
  }
  if (!data || typeof data.url !== 'string' || !/^\/api\/upload\/[0-9a-f]{32}\.[a-z]+$/.test(data.url)) throw new Error(FAILED);
  return data;
}

// Store a picture for this document; returns {url, width, height}.
export async function uploadImage(file) {
  return uploadPrepared(await prepareImage(file));
}

// Store a picture that ``prepareImage`` has made ready, under a name of its own (a Vorhaben's „Dateien“ show it;
// MyAI adds the extension); the writing view keeps „bild“.
export async function uploadPrepared(ready, name = 'bild') {
  const form = new FormData();
  form.append('file', ready, name);
  return answer(await fetch('/api/myai/documents/images', { method: 'POST', credentials: 'same-origin', body: form }));
}

// A gallery picture is copied by MyAI. One above 10 MB is made smaller here
// first, as a picture from the device is.
export async function imageFromGallery(id, url) {
  try {
    return await answer(await fetch('/api/myai/documents/images/from-gallery', {
      method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }),
    }));
  } catch (error) {
    if (error?.status !== 413 || !/^\/api\/generated-image\/[A-Za-z0-9][A-Za-z0-9._-]*$/.test(url || '')) throw error;
    const shown = await fetch(url, { credentials: 'same-origin' });
    if (!shown.ok) throw error;
    return uploadImage(await shown.blob());
  }
}

// One page of the person's MyAI gallery.
export async function galleryPage(offset = 0, limit = 24) {
  const response = await fetch(`/api/gallery/library?limit=${limit}&offset=${offset}`, { credentials: 'same-origin' });
  if (!response.ok) throw new Error('Die Galerie konnte nicht geladen werden.');
  const data = await response.json();
  const items = (Array.isArray(data?.items) ? data.items : [])
    .filter(item => typeof item?.id === 'string' && /^\/api\/generated-image\/[A-Za-z0-9][A-Za-z0-9._-]*$/.test(item.url || ''))
    .map(item => ({ id: item.id, url: item.url, label: cleanAlt(item.caption || item.prompt || '') }));
  return { items, total: Number(data?.total) || 0 };
}

export default { ACCEPT, galleryPage, isHeif, imageFiles, imageFromGallery, prepareImage, sniffType, uploadImage };
