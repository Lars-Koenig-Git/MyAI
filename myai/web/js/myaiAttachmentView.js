// Laien-Klicktest A2: tapping a text attachment (in a chat or a project) shows it, read only. A
// document under „Dokumente“ is made only with „Als Dokument speichern“, never quietly. The file is
// someone else's: at most MAX_BYTES are read, within WAIT_MS, and shown as plain text.

const MAX_BYTES = 1024 * 1024;
const WAIT_MS = 20000;

/** Read at most maxBytes, including when a server sends no size header. */
export async function readUploadBytes(url, { maxBytes = MAX_BYTES, timeout = WAIT_MS, fetchImpl = fetch } = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeout);
  try {
    const response = await fetchImpl(url, { signal: controller.signal, credentials: 'same-origin', mode: 'same-origin', redirect: 'error' });
    if (!response.ok) throw new Error('Der Anhang ließ sich nicht laden.');
    const reader = response.body.getReader();
    const parts = [];
    let size = 0, cut = false;
    for (;;) {
      const { done, value } = await reader.read();
      if (done) break;
      if (size + value.length > maxBytes) {
        parts.push(value.subarray(0, maxBytes - size));
        size = maxBytes;
        cut = true;
        await reader.cancel().catch(() => {});
        break;
      }
      parts.push(value);
      size += value.length;
    }
    const bytes = new Uint8Array(size);
    let at = 0;
    for (const part of parts) { bytes.set(part, at); at += part.length; }
    return {bytes, cut};
  } catch (error) {
    if (error?.name === 'AbortError') throw new Error('Der Anhang lädt zu lange.');
    throw error;
  } finally {
    clearTimeout(timer);
  }
}

export async function readTextUpload(url, options = {}) {
  const {bytes, cut} = await readUploadBytes(url, options);
  const csv = /\.csv$/i.test(options.name || '');
  const [a, b, c] = bytes;
  const utf16 = a === 255 && b === 254 ? 'utf-16le' : a === 254 && b === 255 ? 'utf-16be' : '';
  const marked = utf16 || (a === 239 && b === 187 && c === 191);
  // A cut preview can end inside a character. Leave that character in the decoder.
  try {
    const text = new TextDecoder(utf16 || 'utf-8', {fatal:csv}).decode(bytes, {stream:cut});
    return {text, cut};
  } catch {
    if (marked) throw new Error('Die Tabelle ließ sich nicht lesen. Bitte als UTF-8 speichern.');
    return {text:new TextDecoder('windows-1252').decode(bytes), cut};
  }
}

/** A document title from a file name: without its ending, „Dokument“ when nothing is left. */
export function titleFromFileName(name) {
  return String(name || '').replace(/\.[^.]+$/, '').trim() || 'Dokument';
}

/**
 * Show one text attachment. ``save(text)`` makes the document and resolves when it is done (it
 * reports itself); ``download()`` is offered when given. ``savedAs`` names a document made from it
 * before: then the main button opens that one instead of making another.
 */
export function showTextAttachment({ name, url, save, open = null, download = null, savedAs = null, line = '' }) {
  const view = document.createElement('dialog');
  view.className = 'myai-attachment-view';
  view.setAttribute('aria-labelledby', 'myai-attachment-view-title');
  view.innerHTML = `
    <header>
      <h2 id="myai-attachment-view-title"></h2>
      <button type="button" class="myai-attachment-view-close" aria-label="Schließen" title="Schließen">×</button>
    </header>
    <pre class="myai-attachment-view-text" tabindex="0">Wird geladen …</pre>
    <p class="myai-attachment-view-note" hidden>Die Datei ist lang, hier steht nur der Anfang.</p>
    <div class="myai-attachment-view-actions">
      <button type="button" class="confirm-btn confirm-btn-primary" data-attachment-save disabled></button>
    </div>`;
  view.querySelector('h2').textContent = name || 'Anhang';
  if (line) {
    // ``line``: one calm line under the title (an earlier version says from when it is).
    const said = document.createElement('p');
    said.className = 'myai-earlier-line';
    said.textContent = line;
    view.querySelector('header').after(said);
  }
  const textBox = view.querySelector('pre');
  const main = view.querySelector('[data-attachment-save]');
  main.textContent = savedAs && open ? 'Dokument öffnen' : 'Als Dokument speichern';
  if (download) {
    const button = document.createElement('button');
    button.type = 'button';
    button.className = 'confirm-btn';
    button.dataset.attachmentDownload = '';
    button.textContent = 'Herunterladen';
    button.addEventListener('click', () => download());
    view.querySelector('.myai-attachment-view-actions').append(button);
  }
  let text = '';
  main.addEventListener('click', async () => {
    if (savedAs && open) { view.close(); open(savedAs); return; }
    main.disabled = true;
    try {
      await save(text);
      view.close();
    } catch {
      main.disabled = false;
    }
  });
  view.querySelector('.myai-attachment-view-close').addEventListener('click', () => view.close());
  view.addEventListener('close', () => view.remove());
  document.body.append(view);
  view.showModal();
  readTextUpload(url, {name}).then(result => {
    text = result.text;
    textBox.textContent = text || '(leer)';
    // Only the whole file becomes a document; a cut one can still be downloaded.
    view.querySelector('.myai-attachment-view-note').hidden = !result.cut;
    main.disabled = result.cut && !(savedAs && open);
  }, error => {
    textBox.textContent = error.message;
  });
  return view;
}
