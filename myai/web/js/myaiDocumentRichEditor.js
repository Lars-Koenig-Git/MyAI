// MyAI: write documents in their readable form (Paket 2 F).
//
// The hidden source textarea of document.js stays the one place that holds a
// document's Markdown: saving, drafts, versions, sync and MyAI's suggestions
// keep working on it unchanged. This view shows that Markdown formatted, writes
// every change back into the textarea and announces it with an ordinary
// "input" event, and re-renders when document.js puts new text there.

import { parseChartMarker } from './myaiChatCharts.js?v=20261212v2';
import {
  cleanAlt, domToBlocks, escapeHtml, htmlToBlocks, nodeToBlocks, parseMarkdown, plainRangeToSource, plainText, rawBlockAt,
  renderBlocks, safeHref, safeImageSrc, serializeView, suggestionHtml, suggestionView, textToBlocks,
} from './myaiRichText.js?v=20261205v1';

const VALUE = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, 'value');
const SEL_START = '', SEL_END = '';
const ICON = {
  undo: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 14 4 9l5-5"/><path d="M4 9h11a5 5 0 0 1 0 10h-3"/></svg>',
  redo: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m15 14 5-5-5-5"/><path d="M20 9H9a5 5 0 0 0 0 10h3"/></svg>',
  bullets: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><line x1="9" y1="6" x2="20" y2="6"/><line x1="9" y1="12" x2="20" y2="12"/><line x1="9" y1="18" x2="20" y2="18"/><circle cx="4.5" cy="6" r="1.2" fill="currentColor"/><circle cx="4.5" cy="12" r="1.2" fill="currentColor"/><circle cx="4.5" cy="18" r="1.2" fill="currentColor"/></svg>',
  numbers: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><line x1="10" y1="6" x2="20" y2="6"/><line x1="10" y1="12" x2="20" y2="12"/><line x1="10" y1="18" x2="20" y2="18"/><text x="2.5" y="8.5" font-size="7.5" font-family="sans-serif" fill="currentColor" stroke="none">1</text><text x="2.5" y="14.5" font-size="7.5" font-family="sans-serif" fill="currentColor" stroke="none">2</text><text x="2.5" y="20.5" font-size="7.5" font-family="sans-serif" fill="currentColor" stroke="none">3</text></svg>',
  link: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/></svg>',
  image: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-5-5L5 21"/></svg>',
};
const TOOLS = [
  ['undo', 'Rückgängig (Strg+Z)', ICON.undo],
  ['redo', 'Wiederholen (Strg+Umschalt+Z)', ICON.redo],
  ['bold', 'Fett (Strg+B)', '<b>F</b>'],
  ['italic', 'Kursiv (Strg+I)', '<i>K</i>'],
  ['bullets', 'Liste', ICON.bullets],
  ['numbers', 'Nummerierte Liste', ICON.numbers],
  ['link', 'Link (Strg+K)', ICON.link],
  ['image', 'Bild einfügen', ICON.image],
];
// Paragraph styles as in a word processor: "Text ▾" with words, not letters.
const STYLES = [['p', 'Normaler Text', 'Text'], ['h2', 'Überschrift', 'Überschrift'], ['h3', 'Unterüberschrift', 'Unterüberschrift']];
const BLOCK_SELECTOR = 'p,h1,h2,h3,h4,h5,h6,li,pre,blockquote,td,th';
const PICTURE_FAILED = 'Das Bild konnte nicht eingefügt werden.';
const WEB_PICTURES = 'Bilder aus Webseiten werden nicht mit eingefügt. Speichere das Bild und füge es mit „Bild“ ein.';

function toolButton([name, label, icon]) {
  return `<button type="button" class="rt-tool" data-rt-tool="${name}" title="${label}" aria-label="${label.replace(/ \(.*\)$/, '')}">${icon}</button>`;
}

// `images` (myaiDocumentImages.js) turns on pictures: the "Bild" button,
// pasting and dropping pictures, and choosing one from the gallery. Without
// it, `onFiles(files)` takes files pasted or dropped without text (the mail
// window attaches them). `label` and `placeholder` name the text field.
export function createRichEditor({
  textarea, host, assistantName = () => 'MyAI', onSelection, onNotice, onProposal, onTextReplaced, images = null,
  onFiles = null, label = 'Dokumenttext', placeholder = 'Schreib los. Unter Dokumente abgelegt wird erst, wenn hier Text steht.',
}) {
  const tools = TOOLS.filter(([name]) => name !== 'image' || images);
  host.innerHTML = `
    <div class="rt-shell" data-no-swipe-dismiss>
      <div class="rt-toolbar" role="toolbar" aria-label="Text formatieren">
        ${TOOLS.slice(0, 2).map(toolButton).join('')}
        <span class="rt-style">
          <button type="button" class="rt-tool rt-style-button" data-rt-tool="style" aria-haspopup="menu" aria-expanded="false"
            title="Absatz: Normaler Text, Überschrift oder Unterüberschrift"><span data-rt-style-label>Text</span><span aria-hidden="true">▾</span></button>
          <span class="rt-style-menu" role="menu" aria-label="Absatz" hidden>
            ${STYLES.map(([tag, label]) => `<button type="button" role="menuitemradio" aria-checked="false" data-rt-style="${tag}" class="rt-style-${tag}">${label}</button>`).join('')}
          </span>
        </span>
        ${tools.slice(2).map(toolButton).join('')}
      </div>
      <div class="rt-linkbar" hidden>
        <input type="text" inputmode="url" autocomplete="off" spellcheck="false" aria-label="Adresse des Links" placeholder="Adresse, zum Beispiel beispiel.de">
        <button type="button" data-rt-link-ok>Übernehmen</button>
        <button type="button" data-rt-link-remove hidden>Link entfernen</button>
        <button type="button" data-rt-link-cancel>Abbrechen</button>
      </div>
      <div class="rt-imagebar" role="group" aria-label="Bild einfügen" hidden>
        <button type="button" data-rt-image-device title="Bild oder Foto von diesem Gerät wählen">Vom Gerät wählen</button>
        <button type="button" data-rt-image-gallery>Aus der Galerie</button>
        <button type="button" data-rt-image-cancel>Abbrechen</button>
        <input type="file" data-rt-image-input accept="${images?.ACCEPT || 'image/*'}" multiple hidden>
      </div>
      <div class="rt-gallery" role="group" aria-label="Bild aus der Galerie" hidden>
        <div class="rt-gallery-head"><span>Bild aus der Galerie wählen</span><button type="button" data-rt-gallery-close>Schließen</button></div>
        <div class="rt-gallery-grid" data-rt-gallery-grid></div>
        <p class="rt-gallery-note" data-rt-gallery-note></p>
        <button type="button" data-rt-gallery-more hidden>Weitere Bilder</button>
      </div>
      <div class="rt-imageedit" role="group" aria-label="Ausgewähltes Bild" hidden>
        <label class="rt-alt"><span>Bildbeschreibung</span>
          <input type="text" maxlength="200" autocomplete="off" placeholder="freiwillig: Was zeigt das Bild?"></label>
        <button type="button" data-rt-imageedit-close>Fertig</button>
        <button type="button" data-rt-image-remove>Bild entfernen</button>
      </div>
      <div class="rt-image-status"${images ? ' role="status"' : ''} aria-live="polite" hidden></div>
      <div class="rt-review" hidden>
        <span data-rt-review-count></span>
        <button type="button" data-rt-accept-all>Alle übernehmen</button>
        <button type="button" data-rt-reject-all>Alle ablehnen</button>
      </div>
      <div class="rt-page">
        <div class="rt-image-frame" aria-hidden="true" hidden></div>
        <div class="rt-editor" contenteditable="true" role="textbox" aria-multiline="true" aria-label="${escapeHtml(label)}"
          spellcheck="true" data-placeholder="${escapeHtml(placeholder)}"></div>
      </div>
    </div>`;
  const editor = host.querySelector('.rt-editor');
  const toolbar = host.querySelector('.rt-toolbar');
  const review = host.querySelector('.rt-review');
  const linkbar = host.querySelector('.rt-linkbar');
  const linkInput = linkbar.querySelector('input');
  const page = host.querySelector('.rt-page');
  const imagebar = host.querySelector('.rt-imagebar');
  const imageInput = imagebar.querySelector('[data-rt-image-input]');
  const gallery = host.querySelector('.rt-gallery');
  const imageEdit = host.querySelector('.rt-imageedit');
  const altInput = imageEdit.querySelector('input');
  const imageStatus = host.querySelector('.rt-image-status');
  const imageFrame = host.querySelector('.rt-image-frame');

  let active = false;
  let previous = parseMarkdown('');
  let snapshots = new Map();
  let last = '';
  let writing = false;
  let pendingRender = false;
  let proposals = [];
  // The text the suggestion places were worked out for.
  let proposalsFor = null;
  let busy = false;
  // setDisabled: nothing may change the text, not even „Rückgängig“.
  let locked = false;
  // Undo history of whole texts, also across MyAI's changes.
  let history = [{ md: '', caret: 0 }];
  let historyAt = 0;
  let lastInput = { kind: '', at: 0 };
  // Changes with every document shown; a picture still uploading for an
  // earlier one is not put into the next.
  let opened = 0;
  // Pictures of this person seen here; only those come along when HTML is pasted.
  const ownPictures = new Set();

  // ---- Source textarea ---------------------------------------------------

  Object.defineProperty(textarea, 'value', {
    configurable: true,
    get() { return VALUE.get.call(this); },
    set(v) {
      VALUE.set.call(this, v);
      if (!writing) queueRender();
    },
  });
  textarea.addEventListener('input', () => { if (!writing) queueRender(); });

  function source() {
    return VALUE.get.call(textarea);
  }

  function writeSource(md) {
    if (md === source()) { last = md; return; }
    last = md;
    writing = true;
    try { VALUE.set.call(textarea, md); } finally { writing = false; }
    textarea.dispatchEvent(new Event('input', { bubbles: true }));
  }

  function queueRender() {
    if (!active || pendingRender) return;
    pendingRender = true;
    queueMicrotask(() => {
      pendingRender = false;
      if (!active || source() === last) return;
      const caret = editor.contains(document.activeElement) ? caretOffset() : null;
      render(source());
      remember(source(), caret ?? 0, 'external');
      if (caret != null) setCaret(caret);
      // New text from elsewhere: the suggestions are placed again for it.
      onTextReplaced?.();
    });
  }

  // ---- Rendering ------------------------------------------------------------

  function snapshot(el) {
    return `${el.tagName}|${el.getAttribute('start') || ''}|${el.getAttribute('data-lang') || ''}|${el.hasAttribute('data-loose')}|${el.innerHTML}`;
  }

  function render(md) {
    previous = parseMarkdown(md);
    editor.innerHTML = previous.blocks.length ? renderBlocks(previous.blocks) : '<p><br></p>';
    snapshots = new Map();
    for (const el of editor.children) {
      if (el.hasAttribute('data-rt')) snapshots.set(el.getAttribute('data-rt'), snapshot(el));
    }
    last = md;
    editor.classList.toggle('rt-empty', !md.trim());
    editor.querySelectorAll('img').forEach(img => ownPictures.add(img.getAttribute('src')));
    closeImageEdit(false);
    placeSuggestions();
  }

  function rawSource(el) {
    return rawBlockAt(previous.blocks, el.getAttribute('data-rt-raw'));
  }

  function collectImages(entries) {
    const images = new Set();
    const walkInline = nodes => {
      for (const node of nodes) {
        if (node.t === 'img' && safeImageSrc(node.src)) images.add(node.src);
        if (node.c) walkInline(node.c);
      }
    };
    const walkBlocks = blocks => {
      for (const block of blocks) {
        if (block.inl) walkInline(block.inl);
        if (block.type === 'table') {
          for (const row of [block.head, ...block.rows]) for (const cell of row) walkInline(cell);
        } else if (block.type === 'quote') walkBlocks(block.children);
        else if (block.type === 'list') for (const item of block.items) walkBlocks(item.children);
      }
    };
    for (const entry of entries) {
      walkBlocks(entry.keep != null ? [previous.blocks[entry.keep]] : (entry.blocks || []));
    }
    return images;
  }

  function pruneOrphanCharts(blocks, images) {
    let changed = false;
    const out = [];
    for (const block of blocks) {
      if (block.type === 'raw') {
        const chart = parseChartMarker(block.text);
        if (chart?.image && !images.has(chart.image)) { changed = true; continue; }
      } else if (block.type === 'quote') {
        const next = pruneOrphanCharts(block.children, images);
        if (next.changed) { changed = true; out.push({ ...block, children: next.blocks }); continue; }
      } else if (block.type === 'list') {
        let listChanged = false;
        const items = block.items.map(item => {
          const next = pruneOrphanCharts(item.children, images);
          if (!next.changed) return item;
          listChanged = true;
          return { ...item, children: next.blocks };
        });
        if (listChanged) { changed = true; out.push({ ...block, items }); continue; }
      }
      out.push(block);
    }
    return { blocks: out, changed };
  }

  // Markdown of what the view shows now. Untouched blocks keep their text.
  function serialize() {
    const entries = [];
    const used = new Set();
    let run = [];
    const flush = () => {
      if (run.length) entries.push({ blocks: nodeToBlocks(run, { raw: rawSource }) });
      run = [];
    };
    for (const node of editor.childNodes) {
      if (node.nodeType === 1 && node.hasAttribute('data-rt-ignore')) continue;
      const key = node.nodeType === 1 ? node.getAttribute('data-rt') : null;
      if (key != null && !used.has(key) && snapshots.get(key) === snapshot(node)) {
        flush();
        used.add(key);
        entries.push({ keep: Number(key) });
        continue;
      }
      if (node.nodeType === 1 && /^(P|DIV|H[1-6]|UL|OL|PRE|BLOCKQUOTE|TABLE|HR)$/.test(node.tagName)) {
        flush();
        entries.push({ blocks: nodeToBlocks(node, { raw: rawSource }) });
        continue;
      }
      run.push(node);
    }
    flush();
    const images = collectImages(entries);
    const cleaned = entries.flatMap(entry => {
      if (entry.keep != null) {
        const res = pruneOrphanCharts([previous.blocks[entry.keep]], images);
        return res.changed ? (res.blocks.length ? [{ blocks: res.blocks }] : []) : [entry];
      }
      const res = pruneOrphanCharts(entry.blocks || [], images);
      return res.blocks.length ? [{ blocks: res.blocks }] : [];
    });
    return serializeView(cleaned, previous);
  }

  function writeBack() {
    const md = serialize();
    editor.classList.toggle('rt-empty', !md.trim() && !editor.textContent.trim());
    if (md !== last) writeSource(md);
    return md;
  }

  // ---- Caret as a count of visible characters --------------------------------

  function textNodes() {
    const walker = document.createTreeWalker(editor, NodeFilter.SHOW_TEXT, {
      acceptNode: node => node.parentElement?.closest('[data-rt-ignore],[data-rt-check]') ? NodeFilter.FILTER_REJECT : NodeFilter.FILTER_ACCEPT,
    });
    const nodes = [];
    while (walker.nextNode()) nodes.push(walker.currentNode);
    return nodes;
  }

  function caretOffset() {
    const selection = window.getSelection();
    if (!selection?.rangeCount) return 0;
    const range = selection.getRangeAt(0);
    const probe = document.createRange();
    probe.selectNodeContents(editor);
    try { probe.setEnd(range.startContainer, range.startOffset); } catch { return 0; }
    const before = probe.cloneContents();
    const holder = document.createElement('div');
    holder.append(before);
    holder.querySelectorAll('[data-rt-ignore],[data-rt-check]').forEach(el => el.remove());
    return holder.textContent.length;
  }

  function setCaret(offset) {
    let left = offset;
    for (const node of textNodes()) {
      if (left <= node.length) {
        const selection = window.getSelection();
        const range = document.createRange();
        range.setStart(node, left);
        range.collapse(true);
        selection.removeAllRanges();
        selection.addRange(range);
        return;
      }
      left -= node.length;
    }
    const range = document.createRange();
    range.selectNodeContents(editor);
    range.collapse(false);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  // ---- Undo history ---------------------------------------------------------

  function remember(md, caret, kind) {
    if (history[historyAt]?.md === md) { history[historyAt].caret = caret; return; }
    const now = Date.now();
    const continues = kind === 'insert' && lastInput.kind === 'insert' && now - lastInput.at < 1000 && historyAt > 0
      && historyAt === history.length - 1;
    lastInput = { kind, at: now };
    if (continues) { history[historyAt] = { md, caret }; return; }
    history = history.slice(0, historyAt + 1);
    history.push({ md, caret });
    // Long documents keep fewer steps so the history stays small in memory.
    const limit = md.length > 100000 ? 20 : 200;
    while (history.length > limit) history.shift();
    historyAt = history.length - 1;
  }

  function restore(step) {
    if (locked) return;
    const target = historyAt + step;
    if (target < 0 || target >= history.length) return;
    historyAt = target;
    lastInput = { kind: '', at: 0 };
    const { md, caret } = history[historyAt];
    render(md);
    writeSource(md);
    editor.focus();
    setCaret(caret);
    syncTools();
    onTextReplaced?.();
  }

  // ---- Editing ---------------------------------------------------------------

  editor.addEventListener('beforeinput', event => {
    if (event.inputType === 'historyUndo') { event.preventDefault(); restore(-1); }
    else if (event.inputType === 'historyRedo') { event.preventDefault(); restore(1); }
  });

  editor.addEventListener('input', event => {
    if (!active) return;
    const type = event.inputType || '';
    const kind = type.startsWith('format') ? 'format' : type.startsWith('insertFromPaste') || type.startsWith('insertFromDrop') ? 'paste'
      : type.startsWith('delete') ? 'delete' : 'insert';
    ensureParagraph();
    const md = writeBack();
    remember(md, caretOffset(), kind);
    syncTools();
    if (selectedImage && !selectedImage.isConnected) closeImageEdit(false);
    else placeImageFrame();
  });

  // A change made here (not by typing) is written back and can be undone.
  function changed(kind) {
    ensureParagraph();
    const md = writeBack();
    remember(md, caretOffset(), kind);
    syncTools();
  }

  // Text typed straight into the editor (not into a paragraph) gets one.
  function ensureParagraph() {
    if (!editor.firstChild) { editor.innerHTML = '<p><br></p>'; setCaret(0); return; }
    const loose = [...editor.childNodes].filter(node => node.nodeType === 3 && node.data.trim());
    if (!loose.length) return;
    const offset = caretOffset();
    for (const node of loose) {
      const p = document.createElement('p');
      node.replaceWith(p);
      p.append(node);
    }
    setCaret(offset);
  }

  editor.addEventListener('keydown', event => {
    const mod = event.ctrlKey || event.metaKey;
    const key = event.key.toLowerCase();
    if (mod && key === 'z') { event.preventDefault(); restore(event.shiftKey ? 1 : -1); return; }
    if (mod && key === 'y') { event.preventDefault(); restore(1); return; }
    if (mod && key === 'k') { event.preventDefault(); void tool('link'); return; }
    if (mod && key === 'b') { event.preventDefault(); void tool('bold'); return; }
    if (mod && key === 'i') { event.preventDefault(); void tool('italic'); return; }
    const block = currentBlock();
    if (event.key === 'Enter' && !event.shiftKey && block?.closest('pre')) {
      event.preventDefault();
      document.execCommand('insertText', false, '\n');
      return;
    }
    if (event.key === 'Tab' && block?.closest('li')) {
      event.preventDefault();
      document.execCommand(event.shiftKey ? 'outdent' : 'indent');
    }
  });

  editor.addEventListener('click', event => {
    const check = event.target.closest?.('[data-rt-check]');
    if (!check || locked) return;
    const item = check.closest('li');
    const done = item.getAttribute('data-task') !== 'x';
    item.setAttribute('data-task', done ? 'x' : ' ');
    check.setAttribute('aria-checked', String(done));
    const md = writeBack();
    remember(md, caretOffset(), 'format');
  });

  function insertBlocks(blocks) {
    if (!blocks.length) return;
    let html = renderBlocks(blocks, { numbered: false });
    if (blocks.length === 1 && blocks[0].type === 'p') html = html.replace(/^<p>|<\/p>$/g, '');
    document.execCommand('insertHTML', false, html);
  }

  function pasted(data) {
    const html = data.getData('text/html');
    const text = data.getData('text/plain');
    if (html) {
      const blocks = htmlToBlocks(html, undefined, { images: src => ownPictures.has(src) });
      if (blocks.length) return blocks;
    }
    return textToBlocks(text);
  }

  const hasPicture = blocks => JSON.stringify(blocks).includes('"t":"img"');

  // Text wins over pictures: an office program puts a picture of the copied
  // text next to it. Pictures alone (a screenshot, "Bild kopieren", files)
  // are stored and inserted.
  function takeTransfer(data, range) {
    // Files from the file manager may bring their path as text; without pictures they are files.
    if (onFiles && data.files?.length && !data.getData('text/html')) {
      onFiles([...data.files]);
      return true;
    }
    const blocks = pasted(data);
    const files = images ? images.imageFiles(data.files) : [];
    if (!blocks.length && files.length) {
      void insertPictures(files, range);
      return true;
    }
    if (!blocks.length && data.files?.length) {
      onNotice?.(images ? images.UNSUPPORTED : 'Bilder und Dateien lassen sich hier nicht einfügen. Nur Text wird übernommen.');
      return true;
    }
    if (!blocks.length) return false;
    if (range) selectRange(range);
    insertBlocks(blocks);
    if (images && /<img[\s>]/i.test(data.getData('text/html')) && !hasPicture(blocks)) onNotice?.(WEB_PICTURES);
    return true;
  }

  editor.addEventListener('paste', event => {
    const data = event.clipboardData;
    if (!data) return;
    event.preventDefault();
    takeTransfer(data, null);
  });

  // Moving text inside the document is left to the browser; anything dropped
  // from outside goes through the same cleaning as pasted text.
  let draggingInside = false;
  editor.addEventListener('dragstart', () => { draggingInside = true; });
  editor.addEventListener('dragend', () => { draggingInside = false; });
  editor.addEventListener('dragover', event => {
    if (!(images || onFiles) || draggingInside || ![...(event.dataTransfer?.types || [])].includes('Files')) return;
    event.preventDefault();
    event.dataTransfer.dropEffect = 'copy';
  });
  editor.addEventListener('drop', event => {
    const data = event.dataTransfer;
    if (!data || draggingInside) return;
    event.preventDefault();
    event.stopPropagation();
    const range = document.caretRangeFromPoint?.(event.clientX, event.clientY) || null;
    takeTransfer(data, range);
  });

  function selectRange(range) {
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function currentBlock() {
    const selection = window.getSelection();
    const node = selection?.rangeCount ? selection.getRangeAt(0).startContainer : null;
    const el = node?.nodeType === 3 ? node.parentElement : node;
    return el && editor.contains(el) ? el.closest(BLOCK_SELECTOR) : null;
  }

  function selectionInEditor() {
    const selection = window.getSelection();
    return !!selection?.rangeCount && editor.contains(selection.getRangeAt(0).commonAncestorContainer);
  }

  let savedRange = null;
  document.addEventListener('selectionchange', function track() {
    if (!host.isConnected) { document.removeEventListener('selectionchange', track); return; }
    if (!active || !selectionInEditor()) return;
    savedRange = window.getSelection().getRangeAt(0).cloneRange();
    syncTools();
    scheduleSelection();
  });

  function restoreSelection() {
    if (selectionInEditor()) return;
    editor.focus();
    if (savedRange && editor.contains(savedRange.commonAncestorContainer)) {
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(savedRange);
    }
  }

  function normalizeUrl(value) {
    const text = String(value || '').trim();
    if (!text) return '';
    if (/^[\w.+-]+@[\w-]+\.[\w.-]+$/.test(text)) return `mailto:${text}`;
    const withScheme = /^[a-z][a-z0-9+.-]*:/i.test(text) || text.startsWith('/') || text.startsWith('#') ? text : `https://${text}`;
    return safeHref(withScheme);
  }

  async function tool(name) {
    if (locked) return;
    if (name === 'undo') return restore(-1);
    if (name === 'redo') return restore(1);
    restoreSelection();
    document.execCommand('styleWithCSS', false, false);
    if (name === 'bold') document.execCommand('bold');
    else if (name === 'italic') document.execCommand('italic');
    else if (name === 'bullets') document.execCommand('insertUnorderedList');
    else if (name === 'numbers') document.execCommand('insertOrderedList');
    else if (name === 'link') {
      openLinkbar();
      return;
    } else if (name === 'image') {
      openImagebar();
      return;
    }
    syncTools();
  }

  // ---- Links: a small bar under the tools instead of a browser dialog -----------

  let linkTarget = null;
  function anchorAtSelection() {
    const selection = window.getSelection();
    const node = selection?.rangeCount ? selection.getRangeAt(0).startContainer : null;
    const el = node?.nodeType === 3 ? node.parentElement : node;
    return el && editor.contains(el) ? el.closest('a') : null;
  }

  function openLinkbar() {
    const selection = window.getSelection();
    const anchor = anchorAtSelection();
    linkTarget = { range: selection.rangeCount ? selection.getRangeAt(0).cloneRange() : null, anchor };
    linkInput.value = anchor?.getAttribute('href') || '';
    linkbar.querySelector('[data-rt-link-remove]').hidden = !anchor;
    linkbar.hidden = false;
    linkInput.focus();
  }

  function closeLinkbar(refocus = true) {
    linkbar.hidden = true;
    const target = linkTarget;
    linkTarget = null;
    if (refocus && target?.range) {
      editor.focus();
      const selection = window.getSelection();
      selection.removeAllRanges();
      selection.addRange(target.range);
    }
    return target;
  }

  function selectNode(node) {
    const range = document.createRange();
    range.selectNodeContents(node);
    const selection = window.getSelection();
    selection.removeAllRanges();
    selection.addRange(range);
  }

  function applyLink(remove = false) {
    const answer = linkInput.value;
    const url = remove ? '' : normalizeUrl(answer);
    if (!remove && !url) {
      onNotice?.('Diese Adresse kann kein Link werden. Erlaubt sind Webadressen und E-Mail-Adressen.');
      linkInput.focus();
      return;
    }
    const target = closeLinkbar();
    if (!target) return;
    if (target.anchor?.isConnected) {
      selectNode(target.anchor);
      document.execCommand(remove ? 'unlink' : 'createLink', false, url);
    } else if (target.range && !target.range.collapsed) {
      document.execCommand('createLink', false, url);
    } else {
      document.execCommand('insertHTML', false, `<a href="${escapeHtml(url)}">${escapeHtml(answer.trim())}</a>`);
    }
    syncTools();
  }

  linkbar.addEventListener('click', event => {
    if (event.target.closest('[data-rt-link-ok]')) applyLink(false);
    else if (event.target.closest('[data-rt-link-remove]')) applyLink(true);
    else if (event.target.closest('[data-rt-link-cancel]')) closeLinkbar();
  });
  linkInput.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); applyLink(false); }
    else if (event.key === 'Escape') { event.preventDefault(); event.stopPropagation(); closeLinkbar(); }
  });

  // ---- Pictures: from the device, the gallery, pasted or dropped ---------------

  let imageTarget = null;
  let selectedImage = null;
  let galleryShown = 0;
  const galleryUrls = new Map();

  function status(text) {
    imageStatus.textContent = text;
    imageStatus.hidden = !text;
  }

  function closeImagebars() {
    imagebar.hidden = true;
    gallery.hidden = true;
  }

  function openImagebar() {
    const selection = window.getSelection();
    imageTarget = selectionInEditor() ? selection.getRangeAt(0).cloneRange() : savedRange?.cloneRange() || null;
    closeImageEdit(false);
    linkbar.hidden = true;
    gallery.hidden = true;
    imagebar.hidden = false;
    imagebar.querySelector('[data-rt-image-device]').focus();
  }

  // The editor's own block that holds a node.
  function topBlock(node) {
    let el = node?.nodeType === 3 ? node.parentNode : node;
    while (el && el.parentNode !== editor) el = el.parentNode;
    return el?.parentNode === editor && el.nodeType === 1 && !el.hasAttribute('data-rt-ignore') ? el : null;
  }

  // A picture gets its own paragraph after the one being written (or takes
  // an empty one), and the caret goes to a paragraph after it.
  function placePicture(src, range) {
    const img = document.createElement('img');
    img.setAttribute('src', src);
    img.setAttribute('alt', '');
    const paragraph = document.createElement('p');
    paragraph.append(img);
    const block = range && editor.contains(range.startContainer) ? topBlock(range.startContainer) : null;
    if (block?.tagName === 'P' && !block.textContent.trim() && !block.querySelector('img')) block.replaceWith(paragraph);
    else if (block) block.after(paragraph);
    else {
      const blocks = [...editor.children].filter(el => !el.hasAttribute('data-rt-ignore'));
      const end = blocks.at(-1);
      if (end?.tagName === 'P' && !end.textContent.trim() && !end.querySelector('img')) end.replaceWith(paragraph);
      else editor.append(paragraph);
    }
    let next = paragraph.nextElementSibling;
    if (!(next?.tagName === 'P' && !next.textContent.trim() && !next.querySelector('img'))) {
      next = document.createElement('p');
      next.append(document.createElement('br'));
      paragraph.after(next);
    }
    ownPictures.add(src);
    editor.classList.remove('rt-empty');
    const caret = document.createRange();
    caret.setStart(next, 0);
    caret.collapse(true);
    editor.focus();
    selectRange(caret);
    changed('paste');
    return caret.cloneRange();
  }

  async function insertPictures(files, range) {
    const list = images.imageFiles(files);
    if (!list.length) { onNotice?.(images.UNSUPPORTED); return; }
    const token = opened;
    let target = range || (selectionInEditor() ? window.getSelection().getRangeAt(0).cloneRange() : null);
    status(list.length > 1 ? 'Bilder werden eingefügt …' : 'Bild wird eingefügt …');
    try {
      for (const file of list) {
        let saved;
        try {
          saved = await images.uploadImage(file);
        } catch (error) {
          onNotice?.(error?.message || PICTURE_FAILED);
          continue;
        }
        if (token !== opened || !active) { onNotice?.('Das Bild wurde nicht eingefügt, weil inzwischen ein anderes Dokument offen ist.'); return; }
        if (safeImageSrc(saved.url)) target = placePicture(saved.url, target);
      }
    } finally {
      status('');
    }
  }

  async function pictureFromGallery(id) {
    const token = opened;
    status('Bild wird eingefügt …');
    try {
      const saved = await images.imageFromGallery(id, galleryUrls.get(id));
      if (token !== opened || !active) return;
      if (safeImageSrc(saved.url)) imageTarget = placePicture(saved.url, imageTarget);
    } catch (error) {
      onNotice?.(error?.message || PICTURE_FAILED);
    } finally {
      status('');
    }
  }

  async function showGallery(more = false) {
    const grid = gallery.querySelector('[data-rt-gallery-grid]');
    const note = gallery.querySelector('[data-rt-gallery-note]');
    const moreButton = gallery.querySelector('[data-rt-gallery-more]');
    if (!more) { grid.innerHTML = ''; galleryShown = 0; }
    imagebar.hidden = true;
    gallery.hidden = false;
    moreButton.hidden = true;
    note.textContent = 'Galerie wird geladen …';
    try {
      const { items, total } = await images.galleryPage(galleryShown);
      for (const item of items) {
        const src = safeImageSrc(item.url);
        if (!src) continue;
        const label = item.label || 'Bild aus der Galerie';
        galleryUrls.set(item.id, src);
        grid.insertAdjacentHTML('beforeend', `<button type="button" class="rt-gallery-item" data-rt-gallery-id="${escapeHtml(item.id)}"
          title="${escapeHtml(label)}" aria-label="${escapeHtml(label)}"><img src="${escapeHtml(src)}" alt="" loading="lazy" decoding="async"></button>`);
      }
      galleryShown += items.length;
      note.textContent = total ? '' : 'In deiner Galerie sind noch keine Bilder.';
      moreButton.hidden = !items.length || galleryShown >= total;
    } catch (error) {
      note.textContent = error?.message || 'Die Galerie konnte nicht geladen werden.';
    }
  }

  imagebar.addEventListener('click', event => {
    if (event.target.closest('[data-rt-image-device]')) imageInput.click();
    else if (event.target.closest('[data-rt-image-gallery]')) void showGallery();
    else if (event.target.closest('[data-rt-image-cancel]')) { closeImagebars(); restoreImageTarget(); }
  });
  imageInput.addEventListener('change', () => {
    const files = [...(imageInput.files || [])];
    imageInput.value = '';
    closeImagebars();
    if (files.length) void insertPictures(files, imageTarget);
  });
  gallery.addEventListener('click', event => {
    const item = event.target.closest('[data-rt-gallery-id]');
    if (item) { closeImagebars(); void pictureFromGallery(item.dataset.rtGalleryId); }
    else if (event.target.closest('[data-rt-gallery-more]')) void showGallery(true);
    else if (event.target.closest('[data-rt-gallery-close]')) { closeImagebars(); restoreImageTarget(); }
  });
  for (const bar of [imagebar, gallery, imageEdit]) {
    bar.addEventListener('keydown', event => {
      if (event.key !== 'Escape') return;
      event.preventDefault();
      event.stopPropagation();
      if (bar === imageEdit) closeImageEdit();
      else { closeImagebars(); restoreImageTarget(); }
    });
  }

  function restoreImageTarget() {
    editor.focus();
    if (imageTarget && editor.contains(imageTarget.startContainer)) selectRange(imageTarget);
  }

  // A picture in the text: click it to describe or remove it. Delete and
  // Backspace remove a selected picture, too.
  function placeImageFrame() {
    if (!selectedImage?.isConnected) { imageFrame.hidden = true; return; }
    const box = selectedImage.getBoundingClientRect();
    const outer = page.getBoundingClientRect();
    Object.assign(imageFrame.style, {
      top: `${box.top - outer.top + page.scrollTop}px`, left: `${box.left - outer.left + page.scrollLeft}px`,
      width: `${box.width}px`, height: `${box.height}px`,
    });
    imageFrame.hidden = false;
  }

  function selectImage(img) {
    selectedImage = img;
    const range = document.createRange();
    range.selectNode(img);
    selectRange(range);
    closeImagebars();
    linkbar.hidden = true;
    altInput.value = img.getAttribute('alt') || '';
    imageEdit.hidden = false;
    placeImageFrame();
  }

  function closeImageEdit(refocus = true) {
    const img = selectedImage;
    selectedImage = null;
    imageEdit.hidden = true;
    imageFrame.hidden = true;
    if (refocus && img?.isConnected) {
      editor.focus();
      const range = document.createRange();
      range.setStartAfter(img);
      range.collapse(true);
      selectRange(range);
    }
  }

  function describeImage(refocus = true) {
    const img = selectedImage;
    if (!img?.isConnected) { closeImageEdit(false); return; }
    const alt = cleanAlt(altInput.value);
    altInput.value = alt;
    const different = (img.getAttribute('alt') || '') !== alt;
    if (different) img.setAttribute('alt', alt);
    closeImageEdit(refocus);
    if (different) changed('format');
  }

  function removeImage() {
    const img = selectedImage;
    if (!img?.isConnected) { closeImageEdit(false); return; }
    const block = topBlock(img);
    const caret = document.createRange();
    if (block?.tagName === 'P' && !block.textContent.trim() && block.querySelectorAll('img').length === 1) {
      const next = block.nextElementSibling;
      block.remove();
      if (next) caret.setStart(next, 0);
    } else {
      caret.setStartBefore(img);
      img.remove();
    }
    closeImageEdit(false);
    if (!editor.firstElementChild) editor.innerHTML = '<p><br></p>';
    editor.focus();
    if (!caret.startContainer?.isConnected || caret.startContainer === document) caret.setStart(editor.firstElementChild, 0);
    caret.collapse(true);
    selectRange(caret);
    changed('delete');
  }

  // "Fertig", Enter or a click elsewhere keep the description; Escape drops what was typed.
  editor.addEventListener('click', event => {
    const img = event.target.closest?.('img');
    if (images && img && editor.contains(img) && !img.closest('[data-rt-ignore]')) {
      if (selectedImage && selectedImage !== img) describeImage(false);
      selectImage(img);
    } else if (selectedImage) describeImage(false);
  });
  imageEdit.addEventListener('click', event => {
    if (event.target.closest('[data-rt-image-remove]')) removeImage();
    else if (event.target.closest('[data-rt-imageedit-close]')) describeImage();
  });
  altInput.addEventListener('keydown', event => {
    if (event.key === 'Enter') { event.preventDefault(); describeImage(); }
  });
  window.addEventListener('resize', function frame() {
    if (!host.isConnected) { window.removeEventListener('resize', frame); return; }
    placeImageFrame();
  });

  const styleButton = toolbar.querySelector('[data-rt-tool="style"]');
  const styleMenu = toolbar.querySelector('.rt-style-menu');
  function openStyles(open) {
    styleMenu.hidden = !open;
    styleButton.setAttribute('aria-expanded', String(open));
  }
  function applyStyle(tag) {
    openStyles(false);
    restoreSelection();
    const current = currentBlock()?.tagName || '';
    // A main title (#) already counts as "Überschrift" and stays as it is.
    if (tag === 'h2' && current === 'H1') return;
    document.execCommand('formatBlock', false, tag);
    syncTools();
  }
  document.addEventListener('pointerdown', function outside(event) {
    if (!host.isConnected) { document.removeEventListener('pointerdown', outside); return; }
    if (!styleMenu.hidden && !event.target.closest?.('.rt-style')) openStyles(false);
  });

  toolbar.addEventListener('mousedown', event => {
    // Keep the text selection while a button is pressed.
    if (event.target.closest('[data-rt-tool], [data-rt-style]')) event.preventDefault();
  });
  toolbar.addEventListener('click', event => {
    const style = event.target.closest('[data-rt-style]');
    if (style) { applyStyle(style.dataset.rtStyle); return; }
    const button = event.target.closest('[data-rt-tool]');
    if (!button || button.disabled) return;
    if (button.dataset.rtTool === 'style') { openStyles(styleMenu.hidden); return; }
    void tool(button.dataset.rtTool);
  });
  toolbar.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !styleMenu.hidden) { event.stopPropagation(); openStyles(false); styleButton.focus(); }
  });

  function syncTools() {
    const undo = toolbar.querySelector('[data-rt-tool="undo"]');
    const redo = toolbar.querySelector('[data-rt-tool="redo"]');
    undo.disabled = locked || historyAt <= 0;
    redo.disabled = locked || historyAt >= history.length - 1;
    if (!selectionInEditor()) return;
    const block = currentBlock();
    const state = (name, on) => toolbar.querySelector(`[data-rt-tool="${name}"]`)?.setAttribute('aria-pressed', String(!!on));
    try {
      state('bold', document.queryCommandState('bold'));
      state('italic', document.queryCommandState('italic'));
    } catch { /* not supported */ }
    const tag = block?.closest('h1,h2,h3,h4,h5,h6')?.tagName || '';
    const style = /^H[12]$/.test(tag) ? 'h2' : tag ? 'h3' : 'p';
    const [, , short] = STYLES.find(([key]) => key === style);
    toolbar.querySelector('[data-rt-style-label]').textContent = short;
    toolbar.querySelectorAll('[data-rt-style]').forEach(item => item.setAttribute('aria-checked', String(item.dataset.rtStyle === style)));
    const list = block?.closest('ul,ol');
    state('bullets', list?.tagName === 'UL');
    state('numbers', list?.tagName === 'OL');
  }

  // ---- Selection for "Änderung vorschlagen" ------------------------------------

  let selectionTimer = null;
  function scheduleSelection() {
    clearTimeout(selectionTimer);
    selectionTimer = setTimeout(() => onSelection?.(sourceSelection()), 120);
  }

  function pathTo(node) {
    const path = [];
    while (node && node !== editor) {
      const parent = node.parentNode;
      path.unshift([...parent.childNodes].indexOf(node));
      node = parent;
    }
    return node === editor ? path : null;
  }

  function follow(root, path) {
    let node = root;
    for (const index of path) node = node?.childNodes[index];
    return node;
  }

  function markAt(clone, container, offset, mark) {
    const path = pathTo(container);
    const node = path && follow(clone, path);
    if (!node) return false;
    try {
      if (node.nodeType === 3) node.insertData(Math.min(offset, node.length), mark);
      else node.insertBefore(document.createTextNode(mark), node.childNodes[offset] || null);
    } catch {
      return false;
    }
    return true;
  }

  // The marked text as a range of the Markdown source, or null.
  function sourceSelection() {
    const selection = window.getSelection();
    if (!selection?.rangeCount || !selectionInEditor()) return null;
    const range = selection.getRangeAt(0);
    if (range.collapsed) return { start: 0, end: 0, collapsed: true };
    const md = source();
    const clone = editor.cloneNode(true);
    // The end first, so the start position stays valid when both share a text node.
    if (!markAt(clone, range.endContainer, range.endOffset, SEL_END) || !markAt(clone, range.startContainer, range.startOffset, SEL_START)) return null;
    clone.querySelectorAll('[data-rt-ignore]').forEach(el => el.remove());
    const shown = plainText(domToBlocks(clone, { raw: rawSource })).text;
    const from = shown.indexOf(SEL_START);
    const to = shown.indexOf(SEL_END) - 1;
    const clean = shown.replace(SEL_START, '').replace(SEL_END, '');
    if (from < 0 || to < from) return null;
    const map = plainText(parseMarkdown(md).blocks);
    let found = map.text === clean ? plainRangeToSource(map, from, to) : null;
    if (!found) {
      const picked = clean.slice(from, to).trim();
      const at = picked ? md.indexOf(picked) : -1;
      if (at < 0 || md.indexOf(picked, at + 1) >= 0) return { unmapped: true, text: md };
      found = { start: at, end: at + picked.length };
    }
    return { ...found, text: md };
  }

  // ---- MyAI's suggestions in the text --------------------------------------------

  function clearSuggestions() {
    editor.querySelectorAll('[data-rt-ignore]').forEach(el => el.remove());
    editor.querySelectorAll('.rt-under-review').forEach(el => el.classList.remove('rt-under-review'));
  }

  function placeSuggestions() {
    clearSuggestions();
    const placed = [];
    const taken = new Set();
    if (last === previous.source && last === proposalsFor) {
      for (const proposal of [...proposals].sort((a, b) => a.start - b.start)) {
        const view = suggestionView(last, proposal.start, proposal.end, proposal.replacement);
        if (!view) continue;
        const indices = [];
        for (let k = view.first; k <= view.last; k++) indices.push(k);
        if (indices.some(k => taken.has(k))) continue;
        const blocks = indices.map(k => editor.querySelector(`:scope > [data-rt="${k}"]`));
        if (blocks.some(el => !el)) continue;
        indices.forEach(k => taken.add(k));
        const box = document.createElement('div');
        box.className = 'rt-suggestion';
        box.contentEditable = 'false';
        box.setAttribute('data-rt-ignore', '');
        box.dataset.proposalId = proposal.id;
        box.setAttribute('role', 'group');
        box.setAttribute('aria-label', `Vorschlag von ${assistantName()}`);
        box.innerHTML = `<div class="rt-suggestion-head">Vorschlag von ${escapeHtml(assistantName())}</div>
          <div class="rt-suggestion-body">${suggestionHtml(view)}</div>
          <div class="rt-suggestion-actions">
            <button type="button" data-rt-accept>Übernehmen</button>
            <button type="button" data-rt-reject>Ablehnen</button>
          </div>`;
        blocks[0].before(box);
        blocks.forEach(el => el.classList.add('rt-under-review'));
        placed.push(proposal.id);
      }
    }
    review.hidden = placed.length < 2;
    review.querySelector('[data-rt-review-count]').textContent = `${placed.length} Vorschläge von ${assistantName()}`;
    syncBusy();
    return placed;
  }

  function syncBusy() {
    host.querySelectorAll('[data-rt-accept],[data-rt-reject],[data-rt-accept-all],[data-rt-reject-all]').forEach(button => {
      button.disabled = busy;
    });
  }

  host.addEventListener('mousedown', event => {
    if (event.target.closest('.rt-suggestion button, .rt-review button')) event.preventDefault();
  });
  host.addEventListener('click', event => {
    const button = event.target.closest('.rt-suggestion button, .rt-review button');
    if (!button || button.disabled || busy) return;
    event.preventDefault();
    const id = button.closest('[data-proposal-id]')?.dataset.proposalId;
    const action = button.hasAttribute('data-rt-accept') ? 'accept' : button.hasAttribute('data-rt-reject') ? 'reject'
      : button.hasAttribute('data-rt-accept-all') ? 'acceptAll' : 'rejectAll';
    busy = true;
    syncBusy();
    Promise.resolve(onProposal?.(action, id)).finally(() => { busy = false; syncBusy(); });
  });

  // ---- Public ------------------------------------------------------------------

  return {
    // Show or hide the view. Opening shows what the textarea holds.
    setActive(on) {
      if (on === active) return;
      active = on;
      host.hidden = !on;
      if (on) this.load();
    },
    get active() { return active; },
    // A different document (or a new empty tab): fresh view and history.
    load() {
      opened++;
      closeImagebars();
      status('');
      const md = source();
      render(md);
      history = [{ md, caret: 0 }];
      historyAt = 0;
      lastInput = { kind: '', at: 0 };
      syncTools();
    },
    // MyAI's open suggestions for the shown text; returns the ids shown in the text.
    setProposals(list) {
      proposals = Array.isArray(list) ? list : [];
      proposalsFor = source();
      if (!active) return [];
      if (last !== previous.source) {
        const caret = editor.contains(document.activeElement) ? caretOffset() : null;
        render(last);
        if (caret != null) setCaret(caret);
        return editor.querySelectorAll('.rt-suggestion').length ? [...editor.querySelectorAll('.rt-suggestion')].map(el => el.dataset.proposalId) : [];
      }
      return placeSuggestions();
    },
    sourceSelection,
    // Read only while nothing may change the text (the mail window during sending).
    setDisabled(off) {
      locked = !!off;
      editor.contentEditable = locked ? 'false' : 'true';
      editor.setAttribute('aria-disabled', String(locked));
      toolbar.querySelectorAll('button').forEach(button => { button.disabled = locked; });
      if (!locked) syncTools();
    },
    focus() { editor.focus(); },
    element: editor,
  };
}

export default { createRichEditor };
