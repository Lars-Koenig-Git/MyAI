// Herunterladen (Daten verwalten, Paket 2): one way for every file MyAI hands out, and one message
// that says where it went: „„Einkaufsliste Sommerfest.docx“ liegt in deinem Download-Ordner.“
//
// In the Android app (N1 b) the same buttons work: a WebView passes no download on, so the page
// leaves the finished file with MyAI (myai/android_downloads.py) and asks for
// /myai/android/download/<id> (a request the app answers itself); the app puts it into „Downloads“
// and says so itself.
// Documents and chats are turned into Word, PDF or text here, with the libraries the documents
// already used (docx, html2pdf).

import { readUploadBytes } from './myaiAttachmentView.js?v=20261215v1';
import { parseChartMarker } from './myaiChatCharts.js?v=20261212v2';
import { MAX_BYTES, sniffType } from './myaiDocumentImages.js?v=20261205v1';
import { parseMarkdown, safeHref, safeImageSrc, cleanAlt } from './myaiRichText.js?v=20261205v1';
import { bindMenuDismiss } from './escMenuStack.js?v=20261223v51';
import { topPortalZ } from './toolWindowZOrder.js?v=20261210v10';
import { ausgabeKopf, belegBedarf } from './documentForm.js';
import { readLook } from './documentLook.js?v=20261223v51';

const MENU = 'myai-download-menu';

const inAndroidApp = () => /\bMyAIAndroid\b/.test(globalThis.navigator?.userAgent || '');

// A file name as the person wrote it, as the server shows uploads: umlauts, ß and spaces stay;
// control and direction characters go, what Windows forbids (\ / : * ? " < > |) becomes one „_“,
// though not at the start or end („Und in Berlin?“ → „Und in Berlin“). A long name is shortened
// before its ending (at most 150 characters), so it still opens. Same rule as android_downloads.py.
const ENDING = /\.[\p{L}\p{N}]{1,10}$/u;
export function downloadName(title, fallback = 'Datei') {
  const name = String(title || '').normalize('NFC').replace(/[\p{C}ᅟᅠ⠀ㅤﾠ]/gu, ' ').replace(/ {2,}/g, ' ').replace(/^ +| +$/g, '');
  const ending = ENDING.exec(name)?.[0] || '';
  const ends = text => text.replace(/^[ .\0]+|[ .\0]+$/g, '');
  const marked = ends(name.slice(0, name.length - ending.length).replace(/[\\/:*?"<>|]+/g, '\0'));
  const stem = ends([...marked].slice(0, 150 - [...ending].length).join('')).replaceAll('\0', '_');
  return stem ? stem + ending : fallback && fallback + ending;
}

// The name a server gives a file (Content-Disposition), umlauts included; '' without one.
export function dispositionName(header) {
  const text = String(header || '');
  const encoded = /filename\*\s*=\s*UTF-8''([^;]+)/i.exec(text);
  if (encoded) {
    try { return downloadName(decodeURIComponent(encoded[1].trim()), ''); } catch (_) { /* below */ }
  }
  const plain = /filename\s*=\s*"([^"]*)"|filename\s*=\s*([^;]+)/i.exec(text);
  return plain ? downloadName((plain[1] ?? plain[2] ?? '').trim(), '') : '';
}

export function savedText(names) {
  const list = [].concat(names).filter(Boolean);
  if (list.length === 1) return `„${list[0]}“ liegt in deinem Download-Ordner.`;
  return `${list.length} Dateien liegen in deinem Download-Ordner.`;
}

/** Say where the files went: a short toast, or tell(text) where a toast would lie under an open dialog. */
export function tellSaved(names, tell = null) {
  const text = savedText(names);
  if (inAndroidApp()) return text;  // the app says it once the files are in „Downloads“
  if (tell) tell(text);
  else import('./ui.js?v=20261223v51').then(ui => ui.showToast(text, 5000)).catch(() => {});
  return text;
}

function tellFailed(text) {
  import('./ui.js?v=20261223v51').then(ui => ui.showError(text)).catch(() => {});
}

// Android: the files left with MyAI wait here until the app takes them; files of one moment go in one
// hand-over. The hand-over is a request the app answers itself (202), not a new page address: leaving
// the page would end reading aloud and the voice mode (beforeunload).
const ANDROID_FILE = /^[A-Za-z0-9_-]{43}$/;
const FAILED = 'Die Datei ließ sich nicht herunterladen.';
let batch = null;

export async function saveInAndroidDownloads(blob, name) {
  const response = await fetch('/api/myai/assistant/downloads', {method: 'POST', credentials: 'same-origin',
    headers: {'Content-Type': blob.type || 'application/octet-stream', 'X-File-Name': encodeURIComponent(name)}, body: blob});
  const data = await response.json().catch(() => ({}));
  if (!response.ok || !ANDROID_FILE.test(data.id || '')) {
    throw new Error(typeof data.detail === 'string' ? data.detail : FAILED);
  }
  if (!batch || batch.ids.length >= 20) {
    const mine = {ids: []};
    mine.done = new Promise(resolve => setTimeout(resolve, 0)).then(async () => {
      if (batch === mine) batch = null;
      const handed = await fetch(`/myai/android/download/${mine.ids.join('.')}`, {cache: 'no-store', credentials: 'same-origin'})
        .catch(() => null);
      // An app without this way (older version) leaves the request to MyAI, which does not know it.
      if (handed?.status !== 202) throw new Error(FAILED);
    });
    batch = mine;
  }
  batch.ids.push(data.id);
  return batch.done;
}

/** Hand a file to the download folder (in the Android app: „Downloads“). quiet: the caller says it (several files at once). */
export function saveFile(blob, name, {quiet = false, tell = null} = {}) {
  if (inAndroidApp()) {
    // The app says where the file went once it is there; here only a failure.
    saveInAndroidDownloads(blob, name).catch(error => {
      if (tell) tell(error.message, true);
      else tellFailed(error.message);
    });
    return name;
  }
  const link = document.createElement('a');
  link.href = URL.createObjectURL(blob);
  link.download = name;
  link.hidden = true;
  document.body.append(link);
  link.click();
  link.remove();
  // Revoked later: the browser may still be reading it.
  setTimeout(() => URL.revokeObjectURL(link.href), 60000);
  if (!quiet) tellSaved(name, tell);
  return name;
}

/** A file MyAI serves (upload, photo, mail attachment): loaded first, so a failure says so (tell(text, true)). */
export async function saveUrl(url, name = '', {quiet = false, tell = null} = {}) {
  let response;
  try {
    response = await fetch(url, {credentials: 'same-origin'});
  } catch (_) {
    response = null;
  }
  if (!response?.ok) {
    const text = 'Die Datei ließ sich nicht herunterladen.';
    if (tell) tell(text, true);
    else if (!quiet) tellFailed(text);
    throw new Error(text);
  }
  const blob = await response.blob();
  return saveFile(blob, downloadName(name, '') || dispositionName(response.headers.get('content-disposition')) || 'Datei',
    {quiet, tell});
}

// ---- the choice of format ----

/**
 * A small menu at anchor (an element or a rectangle): choices [{label, run}], more (under
 * „Weitere Formate“) the same.
 * A choice's run makes and saves the file; a failure is said, not thrown.
 */
export function downloadMenu(anchor, choices, more = []) {
  return choiceMenu(anchor, choices, {more, label: 'Herunterladen als'});
}

/** The same small menu for other actions next to „Herunterladen“ (⋯ of a project file). With ``sheet`` it opens on
 * a phone as a sheet from below, in reach of the thumb (the menus of a table's columns and rows). */
export function choiceMenu(anchor, choices, {more = [], label = 'Aktionen', title = '', sheet = false} = {}) {
  document.querySelectorAll(`.${MENU}`).forEach(menu => menu._dismiss?.());
  const menu = document.createElement('div');
  const asSheet = sheet && window.matchMedia?.('(max-width: 768px)').matches;
  menu.className = `dropdown session-dropdown-menu ${MENU}${asSheet ? ' myai-menu-sheet' : ''}`;
  if (asSheet) {
    const grip = document.createElement('span');
    grip.className = 'myai-menu-grip';
    menu.append(grip);
  }
  menu.setAttribute('role', 'menu');
  menu.setAttribute('aria-label', label);
  let close = () => menu.remove();
  const row = (label, onClick, extra = '', before = null) => {
    const item = document.createElement('button');
    item.type = 'button';
    item.className = `dropdown-item-compact ${extra}`.trim();
    item.setAttribute('role', 'menuitem');
    item.dataset.choice = label;
    item.textContent = label;
    item.addEventListener('click', event => { event.stopPropagation(); onClick(item); });
    menu.insertBefore(item, before);
    return item;
  };
  const choose = choice => {
    close();
    Promise.resolve().then(choice.run).catch(error => {
      console.error('Download failed:', error);
      tellFailed('Die Datei ließ sich nicht erstellen.');
    });
  };
  if (title) {
    const heading = document.createElement('div');
    heading.className = 'myai-menu-title';
    heading.textContent = title;
    menu.setAttribute('aria-label', title);
    menu.append(heading);
  }
  for (const choice of choices) row(choice.label, () => choose(choice));
  const cancel = row('Abbrechen', () => close(), 'dropdown-cancel-mobile');
  if (more.length) {
    row('Weitere Formate …', item => {
      const first = more.map(choice => row(choice.label, () => choose(choice), '', cancel))[0];
      item.remove();
      first.focus({preventScroll: true});
      place();
    }, 'myai-download-more', cancel);
  }
  menu.style.cssText = `position:fixed;display:block;z-index:${topPortalZ()};`;
  document.body.append(menu);
  const place = () => {
    if (asSheet) return;  // the sheet lies at the bottom (myai.css)
    const rect = anchor.getBoundingClientRect ? anchor.getBoundingClientRect() : anchor;
    const box = menu.getBoundingClientRect();
    const left = Math.min(rect.right - box.width, innerWidth - box.width - 8);
    const below = rect.bottom + 4;
    menu.style.left = `${Math.max(8, left)}px`;
    menu.style.top = `${below + box.height > innerHeight - 8 ? Math.max(8, rect.top - box.height - 4) : below}px`;
  };
  place();
  // Geht das Menü per Esc, „Abbrechen“ oder Wahl zu, kommt der Fokus zum Auslöser zurück (nicht beim Klick daneben).
  const remove = () => {
    const focused = menu.contains(document.activeElement);
    menu.remove();
    if (focused && anchor.isConnected && typeof anchor.focus === 'function') anchor.focus({preventScroll: true});
  };
  close = bindMenuDismiss(menu, remove, event => !menu.contains(event.target) && !anchor.contains?.(event.target));
  menu._dismiss = () => close();
  menu.querySelector('button')?.focus({preventScroll: true});
  return menu;
}

// ---- documents ----

const CODE_FILES = {
  javascript: ['.js', 'JavaScript'], typescript: ['.ts', 'TypeScript'], python: ['.py', 'Python'], html: ['.html', 'HTML'],
  css: ['.css', 'CSS'], json: ['.json', 'JSON'], yaml: ['.yml', 'YAML'], bash: ['.sh', 'Shell'], sql: ['.sql', 'SQL'],
  rust: ['.rs', 'Rust'], go: ['.go', 'Go'], java: ['.java', 'Java'], c: ['.c', 'C'], cpp: ['.cpp', 'C++'],
  csharp: ['.cs', 'C#'], ruby: ['.rb', 'Ruby'], php: ['.php', 'PHP'], xml: ['.xml', 'XML'], toml: ['.toml', 'TOML'],
  ini: ['.ini', 'INI'], csv: ['.csv', 'Tabelle'],
};

export const isMarkdown = language => !language || ['markdown', 'text', 'email'].includes(String(language).toLowerCase());

// Readable text from the Markdown the writing view stores: no #, ** or link brackets.
export function plainText(markdown) {
  return String(markdown || '').replace(/\r\n/g, '\n')
    .split('\n')
    .filter(line => !parseChartMarker(line.trim()))
    .join('\n')
    .replace(/!\[([^\]]*)\]\([^)]*\)/g, (_, alt) => `[Bild${alt ? `: ${alt}` : ''}]`)
    .replace(/\[([^\]]+)\]\(([^)\s]+)\)/g, (_, label, href) => (label === href ? label : `${label} (${href})`))
    .replace(/^#{1,6}\s+/gm, '')
    .replace(/^(\s*)[*+]\s+/gm, '$1- ')
    .replace(/^\s*>\s?/gm, '')
    .replace(/(\*\*|__)(?=\S)([\s\S]*?\S)\1/g, '$2')
    .replace(/(^|[^*\w])\*(?=\S)([^*\n]*?\S)\*(?!\*)/g, '$1$2')
    .replace(/~~(?=\S)([\s\S]*?\S)~~/g, '$1')
    .replace(/`([^`\n]+)`/g, '$1')
    .replace(/\n{3,}/g, '\n\n')
    .trim() + '\n';
}

export function scriptOnce(src, ready) {
  if (ready()) return Promise.resolve();
  scriptOnce.loading ||= new Map();
  if (!scriptOnce.loading.has(src)) {
    scriptOnce.loading.set(src, new Promise((resolve, reject) => {
      const script = document.createElement('script');
      script.src = src;
      script.onload = resolve;
      script.onerror = () => { scriptOnce.loading.delete(src); reject(new Error(`${src} not loaded`)); };
      document.head.append(script);
    }));
  }
  return scriptOnce.loading.get(src);
}

const loadWord = () => scriptOnce('/static/lib/docx.umd.min.js?v=9.16.2', () => !!window.docx);
const loadWordCharts = async () => {
  await loadWord();
  return scriptOnce('/static/lib/docx.charts.umd.js?v=9.16.2', () => !!window.docxCharts);
};
const loadPdf = () => scriptOnce('/static/lib/html2pdf.bundle.min.js?v=20261205v1', () => !!window.html2pdf);

export function externalUrl(value) {
  if (!safeHref(value) || !/^https?:\/\/[^/]/i.test(value) || /[\\\u0000-\u0020]/.test(value)) return null;
  try {
    const url = new URL(value);
    return url.username || url.password ? null : url.href;
  } catch { return null; }
}

const isChartImageBlock = block => block?.type === 'p' && block.inl?.length === 1 && block.inl[0].t === 'img' && safeImageSrc(block.inl[0].src);

export function listStart(block) {
  const num = Math.trunc(Number(block?.startNum));
  return Number.isFinite(num) && num >= 0 ? num : 1;
}

// What Word and PDF both read from one document: the blocks, the chart markers with their pictures, the list starts.
export function documentBlocks(text, formatted = true) {
  const {source, blocks} = formatted ? parseMarkdown(text) : {source:text, blocks:[{type:'code', text}]};
  return {text, source, blocks, ...scanWordBlocks(blocks)};
}

function scanWordBlocks(blocks) {
  const imageBlocks = new Map();
  const imageSrcs = new Set();
  const markers = [];
  const startNums = new Set([1]);

  function collectInline(nodes) {
    for (const node of nodes) {
      if (node.c) collectInline(node.c);
      if (node.t === 'img') {
        const src = safeImageSrc(node.src);
        if (src) imageSrcs.add(src);
      }
    }
  }

  function walk(list) {
    for (let i = 0; i < list.length; i++) {
      const block = list[i];
      const ownSrc = isChartImageBlock(block);
      if (ownSrc && !imageBlocks.has(ownSrc)) imageBlocks.set(ownSrc, block);
      if (block.inl) collectInline(block.inl);
      if (block.type === 'table') {
        for (const row of [block.head, ...block.rows]) for (const cell of row) collectInline(cell);
      } else if (block.type === 'quote') {
        walk(block.children);
      } else if (block.type === 'list') {
        if (block.ordered) startNums.add(listStart(block));
        for (const item of block.items) walk(item.children);
      } else if (block.type === 'raw') {
        const chart = parseChartMarker(block.text);
        if (chart) markers.push({ block, prev: list[i - 1], chart });
      }
    }
  }
  walk(blocks);

  const skipped = new Set();
  const paired = new Map();
  let hasCharts = false;
  for (const { block, prev, chart } of markers) {
    if (chart.image) {
      if (!imageSrcs.has(chart.image)) {
        // Orphaned marker whose chart image was deleted: omit from Word export.
        skipped.add(block);
        continue;
      }
      hasCharts = true;
      const imgBlock = imageBlocks.get(chart.image);
      if (imgBlock) {
        paired.set(imgBlock, chart);
        skipped.add(block);
      }
    } else {
      hasCharts = true;
      if (isChartImageBlock(prev)) skipped.add(prev);
    }
  }
  return { hasCharts, skipped, paired, startNums: [...startNums] };
}

// The local Word writer names each embedded picture .png. Re-encode pixels so
// JPEG, WebP and GIF input also matches that format and carries no metadata.
async function wordPicture(src) {
  const {bytes, cut} = await readUploadBytes(src, {maxBytes:MAX_BYTES});
  const type = sniffType(bytes);
  if (cut || !type) throw new Error();
  const bitmap = await createImageBitmap(new Blob([bytes], {type}));
  try {
    const scale = Math.min(1, 600 / bitmap.width, 840 / bitmap.height);
    const width = Math.max(1, Math.round(bitmap.width * scale));
    const height = Math.max(1, Math.round(bitmap.height * scale));
    const canvas = document.createElement('canvas');
    canvas.width = Math.min(bitmap.width, width * 2);
    canvas.height = Math.min(bitmap.height, height * 2);
    canvas.getContext('2d').drawImage(bitmap, 0, 0, canvas.width, canvas.height);
    const png = await new Promise(resolve => canvas.toBlob(resolve, 'image/png'));
    return {data:new Uint8Array(await png.arrayBuffer()), transformation:{width, height}};
  } finally { bitmap.close(); }
}

// Reads every picture of the document once (as PNG bytes) and hands it to make(picture, name), which returns what the
// output puts into the text: node.picture of each picture node.
export async function preparePictures(blocks, skipped, paired, make) {
  const pictures = new Map();
  let bytes = 0;
  async function visit(nodes) {
    for (const node of nodes) {
      if (node.c) await visit(node.c);
      if (node.t !== 'img') continue;
      const src = safeImageSrc(node.src);
      if (!src) continue;
      if (!pictures.has(src)) pictures.set(src, await wordPicture(src));
      const picture = pictures.get(src);
      bytes += picture.data.length;
      if (bytes > 64 * 1024 * 1024) throw new Error();
      const name = cleanAlt(node.alt) || 'Bild';
      node.picture = make(picture, name, src);
    }
  }
  async function walk(items) {
    for (const block of items) {
      if (skipped.has(block) || paired.has(block)) continue;
      if (block.inl) await visit(block.inl);
      if (block.type === 'table') {
        for (const row of [block.head, ...block.rows]) for (const cell of row) await visit(cell);
      } else if (block.type === 'quote') {
        await walk(block.children);
      } else if (block.type === 'list') {
        for (const item of block.items) await walk(item.children);
      }
    }
  }
  try {
    await walk(blocks);
  } catch {
    throw new Error('Das Dokument konnte nicht mit allen Bildern erstellt werden.');
  }
}

function inlineRuns(nodes, style = {}) {
  const { TextRun, ExternalHyperlink } = window.docx;
  return nodes.flatMap(node => {
    switch (node.t) {
      case 'strong': return inlineRuns(node.c, {...style, bold:true});
      case 'em': return inlineRuns(node.c, {...style, italics:true});
      case 'strike': return inlineRuns(node.c, {...style, strike:true});
      case 'code': return new TextRun({...style, font:'Courier New', text:node.v || ''});
      case 'link': {
        const link = externalUrl(node.href);
        const children = inlineRuns(node.c, style);
        return link ? new ExternalHyperlink({link, children}) : children;
      }
      case 'br': return new TextRun({break:1});
      case 'img': return node.picture || new TextRun(node.alt || 'Bild');
      default: return new TextRun({...style, text:node.v || ''});
    }
  });
}

// The rows of a table as Word and PDF write them: every row as wide as the widest.
export function tableData(block, output) {
  const data = [block.head, ...block.rows];
  const width = data.reduce((size, row) => Math.max(size, row.length), 1);
  // A single wide row must not expand every other row without limit.
  if (width > 63 || width * data.length > 100000) throw new Error(`Die Tabelle ist zu groß für den ${output}-Export.`);
  return {data, width};
}

function wordTable(block) {
  const { Table, TableRow, TableCell, Paragraph } = window.docx;
  const { data, width } = tableData(block, 'Word');
  const rows = data.map((cells, row) => new TableRow({
    tableHeader: row === 0,
    children: Array.from({length:width}, (_, index) => {
      const children = inlineRuns(cells[index] || [], row === 0 ? {bold:true} : {});
      return new TableCell({children:[new Paragraph({children})]});
    }),
  }));
  return new Table({rows});
}

function wordChart(chart) {
  const { ChartRun } = window.docxCharts;
  const values = chart.points.map(point => point.value);
  const low = Math.min(0, ...values), high = Math.max(0, ...values);
  return new ChartRun({
    type: 'bar',
    title: chart.title,
    categories: chart.points.map(point => point.label),
    series: [{ name: chart.unit, values, color: '34A8C9' }],
    categoryAxis: { title: chart.category, reverseOrder: true },
    valueAxis: {
      title: chart.unit,
      minimum: low === 0 ? 0 : undefined,
      maximum: high === 0 ? (low === 0 ? 1 : 0) : undefined,
      crossesAt: 'maximum',
      numberFormat: '#,##0',
    },
    legend: false,
    transformation: {
      width: 576,
      height: Math.max(240, Math.min(640, 120 + chart.points.length * 26)),
    },
  });
}

function quoteBorder(quoteDepth) {
  const { BorderStyle } = window.docx;
  return quoteDepth > 0 ? { border: { left: { style: BorderStyle.SINGLE, size: 12, space: 8, color: 'CCCCCC' } } } : {};
}

function paraStyle(quoteDepth, listLevel) {
  const opts = quoteBorder(quoteDepth);
  if (quoteDepth + listLevel > 0) opts.indent = { left: 720 * (quoteDepth + listLevel) };
  return opts;
}

function wordBlocks(blocks, source, ctx, { quoteDepth = 0, listLevel = 0 } = {}) {
  const { Paragraph, TextRun, HeadingLevel } = window.docx;
  const children = [];
  for (const block of blocks) {
    if (ctx.skipped.has(block)) continue;
    if (ctx.paired.has(block)) {
      children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), children: [wordChart(ctx.paired.get(block))] }));
      continue;
    }
    if (block.type === 'table') {
      children.push(wordTable(block));
    } else if (block.type === 'hr') {
      children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), thematicBreak: true }));
    } else if (block.type === 'h') {
      children.push(new Paragraph({
        ...paraStyle(quoteDepth, listLevel),
        children: inlineRuns(block.inl),
        heading: HeadingLevel['HEADING_' + block.level],
      }));
    } else if (block.type === 'p') {
      children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), children: inlineRuns(block.inl) }));
    } else if (block.type === 'quote') {
      children.push(...wordBlocks(block.children, source, ctx, { quoteDepth: quoteDepth + 1, listLevel }));
    } else if (block.type === 'list') {
      const level = Math.min(listLevel, 8);
      const listProp = block.ordered
        ? { numbering: { reference: `myai-numbered-${listStart(block)}`, level, instance: ctx.nextInstance() } }
        : { bullet: { level } };
      for (const item of block.items) {
        const prefix = item.task == null ? [] : [new TextRun(item.task ? '[x] ' : '[ ] ')];
        let placedMarker = false;
        for (const child of item.children) {
          if (ctx.skipped.has(child)) continue;
          if (ctx.paired.has(child)) {
            if (!placedMarker) {
              placedMarker = true;
              children.push(new Paragraph({ ...quoteBorder(quoteDepth), ...listProp, children: prefix }));
            }
            children.push(new Paragraph({ ...paraStyle(quoteDepth, level + 1), children: [wordChart(ctx.paired.get(child))] }));
            continue;
          }
          if (!placedMarker && child.type === 'p') {
            placedMarker = true;
            children.push(new Paragraph({
              ...quoteBorder(quoteDepth),
              ...listProp,
              children: [...prefix, ...inlineRuns(child.inl)],
            }));
          } else {
            if (!placedMarker) {
              placedMarker = true;
              children.push(new Paragraph({ ...quoteBorder(quoteDepth), ...listProp, children: prefix }));
            }
            children.push(...wordBlocks([child], source, ctx, { quoteDepth, listLevel: level + 1 }));
          }
        }
        if (!placedMarker) {
          children.push(new Paragraph({ ...quoteBorder(quoteDepth), ...listProp, children: prefix }));
        }
      }
    } else if (block.type === 'raw') {
      const chart = parseChartMarker(block.text);
      if (chart) {
        children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), children: [wordChart(chart)] }));
        continue;
      }
      const rawText = source.slice(block.start, block.end);
      for (const line of rawText.split('\n')) children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), text: line }));
    } else {
      const text = block.type === 'code' ? block.text : source.slice(block.start, block.end);
      for (const line of text.split('\n')) {
        const runs = block.type === 'code' ? [new TextRun({ text: line, font: 'Courier New' })] : [new TextRun(line)];
        children.push(new Paragraph({ ...paraStyle(quoteDepth, listLevel), children: runs }));
      }
    }
  }
  return children;
}

/** Share the editor's interpretation of links, code, escaped punctuation and table cells. */
export async function wordBlob(markdown, formatted = true, stand = {}) {
  const text = String(markdown ?? '');
  const { source, blocks, hasCharts, skipped, paired, startNums } = documentBlocks(text, formatted);
  if (hasCharts) await loadWordCharts();
  else await loadWord();
  const { Document, Packer, LevelFormat, AlignmentType } = window.docx;
  const look = stand.gestaltung || null;
  const headers = wordHeader(formatted ? ausgabeKopf(text, stand) : null, look);
  await preparePictures(blocks, skipped, paired, (picture, name) => new window.docx.ImageRun({...picture, altText:{name, description:name, title:name}}));
  let instances = 0;
  const children = wordBlocks(blocks, source, { skipped, paired, nextInstance: () => ++instances });
  return Packer.toBlob(new Document({
    numbering: {
      config: startNums.map(startNum => ({
        reference: `myai-numbered-${startNum}`,
        levels: Array.from({ length: 9 }, (_, level) => ({
          level,
          format: LevelFormat.DECIMAL,
          text: `%${level + 1}.`,
          alignment: AlignmentType.START,
          start: level === 0 ? startNum : 1,
          style: { paragraph: { indent: { left: 720 * (level + 1), hanging: 360 } } },
        })),
      })),
    },
    ...(look?.schrift ? { styles: { default: { document: { run: { font: look.schrift } } } } } : {}),
    sections: [{ headers, footers: wordFooter(look), children }],
  }));
}

// Das Aussehen des Projekts (documentLook.js, ``look``: Logo, Kopfzeile, Fußzeile, Schrift) steht auf jeder Seite: oben das Logo
// und die Kopfzeile, unten die Fußzeile und „Seite 2 von 5“. Dokumente mit dem gemeinsamen Aufbau (documentForm.js) tragen darunter
// „Fassung 7 · 15.12.2026“ und, solange eine Annahme oder Quelle offen ist, „Vorläufig: 2 Annahmen offen“. Alle anderen
// Dokumente ohne Aussehen behalten ihre Ausgabe.
function wordHeader(kopf, look) {
  if (!kopf && !look?.logo && !look?.kopf) return undefined;
  const { Header, ImageRun, Paragraph, TextRun } = window.docx;
  const lines = [];
  if (look?.logo) {
    const { data, transformation } = look.logo;
    lines.push(new Paragraph({ children: [new ImageRun({ data, transformation, altText: { name: 'Logo', description: 'Logo', title: 'Logo' } })] }));
  }
  if (look?.kopf) lines.push(new Paragraph({ children: [new TextRun({ text: look.kopf, bold: true, size: 22 })] }));
  if (kopf) {
    lines.push(new Paragraph({ children: [new TextRun({ text: kopf.fassung, color: '666666', size: 18 })] }));
    if (kopf.vorlaeufig) lines.push(new Paragraph({ children: [new TextRun({ text: kopf.vorlaeufig, bold: true, size: 20 })] }));
  }
  return { default: new Header({ children: lines }) };
}

function wordFooter(look) {
  if (!look) return undefined;
  const { AlignmentType, Footer, PageNumber, Paragraph, TextRun } = window.docx;
  const grey = { color: '666666' };
  const lines = [];
  if (look.fuss) lines.push(new Paragraph({ alignment: AlignmentType.CENTER, children: [new TextRun({ text: look.fuss, size: 18, ...grey })] }));
  lines.push(new Paragraph({ alignment: AlignmentType.CENTER, children: [
    new TextRun({ children: ['Seite ', PageNumber.CURRENT, ' von ', PageNumber.TOTAL_PAGES], size: 16, ...grey })] }));
  return { default: new Footer({ children: lines }) };
}

// html2canvas draws one picture per part; a picture taller than a browser canvas comes out empty,
// so long texts go in parts of a few pages each.
const PART_CHARACTERS = 3500;

function partsOf(html) {
  const box = document.createElement('div');
  box.innerHTML = html;
  const parts = [];
  let current = '', size = 0;
  for (const node of [...box.childNodes]) {
    const text = node.textContent || '';
    if (size && size + text.length > PART_CHARACTERS) { parts.push(current); current = ''; size = 0; }
    current += node.nodeType === 1 ? node.outerHTML : escapeHtml(text);
    size += text.length;
  }
  if (current || !parts.length) parts.push(current);
  return parts;
}

export function escapeHtml(text) {
  return String(text ?? '').replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
}

/** A PDF (A4) from HTML, black on white, page by page. */
export async function pdfBlob(html) {
  await loadPdf();
  const options = {
    margin: 12,
    image: { type: 'jpeg', quality: 0.92 },
    html2canvas: { scale: 2, backgroundColor: '#ffffff' },
    jsPDF: { unit: 'mm', format: 'a4', orientation: 'portrait' },
    pagebreak: { mode: ['css', 'legacy'] },
  };
  const page = content => {
    const box = document.createElement('div');
    box.style.cssText = 'width:180mm;padding:0;font-family:sans-serif;font-size:12px;color:#000;background:#fff;line-height:1.55;';
    box.innerHTML = content;
    return box;
  };
  const parts = partsOf(html);
  let worker = window.html2pdf().set(options).from(page(parts[0])).toPdf();
  for (const part of parts.slice(1)) {
    worker = worker.get('pdf').then(pdf => { pdf.addPage(); }).from(page(part)).toContainer().toCanvas().toPdf();
  }
  return worker.outputPdf('blob');
}

async function markdownHtml(markdown) {
  const module = await import('./markdown.js?v=20261223v51');
  const markdownModule = module.default || module;
  return markdownModule.mdToHtml(String(markdown || ''), { shortcodes: false });
}

// Dasselbe wie im Blatt „Hinweise“: was ``ansicht`` zu Vergleich und Ansichten sagt, vor dem Export geholt, damit „Vorläufig“ auch
// einen Widerspruch oder eine alte Quelle nennt. Geht das nicht (kein Vorhaben, nichts zu lesen), bleibt es beim Text allein.
export async function belegFuer(doc, language) {
  if (!doc.projectId || !isMarkdown(doc.language ?? language)) return null;
  const need = belegBedarf(String(doc.content ?? ''));
  if (!need) return null;
  try {
    return await (await import('./myaiExtensions.js')).belegDaten(doc.projectId, need);
  } catch {
    return null;
  }
}

// Das Aussehen des Projekts für Word und PDF (documentLook.js), vor dem Export geholt: {kopf, fuss, schrift, logo} mit dem Logo als
// PNG-Bytes in passender Größe, oder null, wo es keins gibt (kein Projekt, nichts eingestellt, kein Text). Fehlt die Logodatei,
// wird ohne Logo gedruckt und die Person erfährt es; das Aussehen selbst nicht zu lesen lässt den Export am Text allein.
const LOGO_BOX = { width: 180, height: 48 };

export async function gestaltungFuer(doc, language) {
  if (!doc.projectId || !isMarkdown(doc.language ?? language)) return null;
  let look;
  try { look = await readLook(doc.projectId); } catch { return null; }
  if (!look.kopf && !look.fuss && !look.schrift && !look.logo) return null;
  let logo = null;
  if (look.logo) {
    try {
      const { data, transformation } = await wordPicture(`/api/upload/${encodeURIComponent(look.logo.upload)}`);
      const fit = Math.min(1, LOGO_BOX.width / transformation.width, LOGO_BOX.height / transformation.height);
      logo = { data, transformation: { width: Math.max(1, Math.round(transformation.width * fit)), height: Math.max(1, Math.round(transformation.height * fit)) } };
    } catch {
      import('./ui.js?v=20261223v51').then(ui => ui.showToast('Das Logo ließ sich nicht laden. Die Datei kommt ohne Logo.', 6000)).catch(() => {});
    }
  }
  return { kopf: look.kopf, fuss: look.fuss, schrift: look.schrift, logo };
}

/** A document as a PDF: {blob, name}. read() gives {title, content, language …}. */
export async function documentPdf(read, language) {
  const doc = await read();
  const name = `${downloadName(doc.title, 'Dokument')}.pdf`;
  if (!isMarkdown(doc.language ?? language)) {
    const html = `<pre style="white-space:pre-wrap;font-family:monospace;font-size:11px">${escapeHtml(doc.content)}</pre>`;
    return { blob: await pdfBlob(html), name };
  }
  // Text and links from the same blocks as Word (myaiPdfExport.js); code documents and chats stay a picture of the page.
  const { textPdfBlob } = await import('./myaiPdfExport.js');
  const blob = await textPdfBlob(doc.content, { fassung: doc.fassung, datum: doc.datum, title: doc.title,
    daten: await belegFuer(doc, language), gestaltung: await gestaltungFuer(doc, language) });
  return { blob, name };
}

/**
 * The download choice for a document: Word, PDF, Text; the stored format (Markdown, Python …)
 * under „Weitere Formate“. read() gives {title, content, language} when chosen.
 */
export function documentChoices(read, language) {
  const named = async () => {
    const doc = await read();
    return { ...doc, name: downloadName(doc.title, 'Dokument'), daten: await belegFuer(doc, language), gestaltung: await gestaltungFuer(doc, language) };
  };
  const choices = [
    { label: 'Word', run: async () => {
      const doc = await named();
      saveFile(await wordBlob(doc.content, isMarkdown(doc.language ?? language), { fassung: doc.fassung, datum: doc.datum, daten: doc.daten, gestaltung: doc.gestaltung }), `${doc.name}.docx`);
    } },
    { label: 'PDF', run: async () => {
      const pdf = await documentPdf(read, language);
      saveFile(pdf.blob, pdf.name);
    } },
    { label: 'Text', run: async () => {
      const doc = await named();
      const text = isMarkdown(doc.language) ? plainText(doc.content) : String(doc.content || '');
      saveFile(new Blob([text], { type: 'text/plain;charset=utf-8' }), `${doc.name}.txt`);
    } },
  ];
  const [extension, kind] = storedFormat(language);
  const more = [{ label: `${kind} (${extension})`, run: async () => {
    const doc = await named();
    const type = extension === '.csv' ? 'text/csv' : extension === '.json' ? 'application/json' : 'text/plain';
    saveFile(new Blob([String(doc.content || '')], { type: `${type};charset=utf-8` }), `${doc.name}${extension}`);
  } }];
  return { choices, more };
}

/** The format a document is stored in: [extension, name]; Markdown for written text. */
export function storedFormat(language) {
  return CODE_FILES[String(language || '').toLowerCase()] || ['.md', 'Markdown'];
}

export function documentMenu(anchor, read, language) {
  const { choices, more } = documentChoices(read, language);
  return downloadMenu(anchor, choices, more);
}

// ---- chats ----

async function chatExport(sessionId) {
  const zone = Intl.DateTimeFormat().resolvedOptions().timeZone || '';
  const response = await fetch(`/api/myai/assistant/sessions/${encodeURIComponent(sessionId)}/export?tz=${encodeURIComponent(zone)}`,
    {credentials: 'same-origin'});
  if (!response.ok) throw new Error('Der Chat ließ sich nicht laden.');
  return response.json();
}

/** The PDF of a chat: title, then each message with who and when; answers keep their formatting. */
export async function chatHtml(chat) {
  const parts = [`<h1 style="font-size:18px;margin:0 0 4px">${escapeHtml(`Chat „${chat.title}“`)}</h1>`,
    `<p style="margin:0 0 16px;color:#555">Heruntergeladen am ${escapeHtml(chat.downloaded)}</p>`];
  for (const entry of chat.entries) {
    const own = entry.who === 'Du';
    const body = own ? escapeHtml(entry.text).replace(/\n/g, '<br>') : await markdownHtml(entry.text);
    parts.push(`<div style="margin:0 0 14px;padding:8px 10px;border-left:3px solid ${own ? '#888' : '#2a8fb0'};background:${own ? '#f2f2f2' : '#fff'}">`
      + `<div style="font-weight:600;margin-bottom:4px">${escapeHtml(entry.who)}${entry.when ? ` <span style="font-weight:400;color:#555">· ${escapeHtml(entry.when)}</span>` : ''}</div>`
      + (entry.quote ? `<blockquote style="margin:0 0 6px;padding-left:8px;border-left:2px solid #bbb;color:#444">${escapeHtml(entry.quote)}</blockquote>` : '')
      + (entry.text ? `<div>${body}</div>` : '')
      + entry.attachments.map(name => `<div style="color:#444">Anhang: ${escapeHtml(name)}</div>`).join('')
      + '</div>');
  }
  return parts.join('');
}

/** „Herunterladen“ of a chat: PDF or Text. */
export function chatMenu(anchor, sessionId) {
  return downloadMenu(anchor, [
    { label: 'PDF', run: async () => {
      const chat = await chatExport(sessionId);
      saveFile(await pdfBlob(await chatHtml(chat)), `${downloadName(chat.file_name, 'Chat')}.pdf`);
    } },
    { label: 'Text', run: async () => {
      const chat = await chatExport(sessionId);
      saveFile(new Blob([chat.text], { type: 'text/plain;charset=utf-8' }), `${downloadName(chat.file_name, 'Chat')}.txt`);
    } },
  ]);
}

// ---- memories ----

const dayText = seconds => new Date(seconds * 1000).toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' });

/** All memories as readable text, grouped by kind: what MyAI keeps about the person. */
export function memoriesText(memories, labels, { name = 'MyAI', now = new Date() } = {}) {
  const when = `${now.toLocaleDateString('de-DE', { day: '2-digit', month: '2-digit', year: 'numeric' })} um ${now.toLocaleTimeString('de-DE', { hour: '2-digit', minute: '2-digit' })}`;
  const lines = [`Was ${name} sich gemerkt hat`, `Heruntergeladen am ${when}`, ''];
  const kinds = [...Object.keys(labels), ...new Set(memories.map(memory => memory.category || 'fact'))]
    .filter((kind, index, all) => all.indexOf(kind) === index);
  for (const kind of kinds) {
    const group = memories.filter(memory => (memory.category || 'fact') === kind && String(memory.text || '').trim());
    if (!group.length) continue;
    lines.push(labels[kind] || kind);
    for (const memory of group) {
      const notes = [memory.timestamp ? `gemerkt am ${dayText(memory.timestamp)}` : '', memory.pinned ? 'angeheftet' : '',
        memory.superseded_by ? 'ersetzt' : ''].filter(Boolean);
      lines.push(`- ${String(memory.text).trim().replace(/\s*\n\s*/g, ' ')}${notes.length ? ` (${notes.join(', ')})` : ''}`);
    }
    lines.push('');
  }
  return lines.join('\n');
}
