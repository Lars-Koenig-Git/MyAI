// MyAI: Markdown for the writing view (Paket 2 F).
//
// Documents stay stored as Markdown. The writing view shows them formatted
// and turns what the person changed back into Markdown. Blocks the person did
// not touch keep their exact original text, so nothing is rewritten by just
// opening and saving a document.
//
// Pure functions except domToBlocks/htmlToBlocks, which read a DOM tree that
// the caller passes in. Nothing here touches the page on import.

import { parseChartMarker } from './myaiChatCharts.js?v=20261212v2';

const PUNCT = /[\p{P}\p{S}]/u;
const WS = /\s/;
const ESCAPABLE = /[!"#$%&'()*+,\-./:;<=>?@[\\\]^_`{|}~]/;
// Private-use characters mark removed and added words while a suggestion is
// shown. They are removed from any text before it is diffed.
const RM_OPEN = '\uE000', RM_CLOSE = '\uE001', ADD_OPEN = '\uE002', ADD_CLOSE = '\uE003';
const MARKERS = /[\uE000-\uE003]/g;

// ---------------------------------------------------------------------------
// Lines and offsets

function splitLines(md) {
  // A "\r" before a line end belongs to the line break, not to the text.
  const lines = [];
  let base = 0;
  const parts = md.split('\n');
  parts.forEach((raw, k) => {
    const text = k < parts.length - 1 && raw.endsWith('\r') ? raw.slice(0, -1) : raw;
    lines.push({ text, offs: null, base });
    base += raw.length + 1;
  });
  return lines;
}

function at(line, i) {
  return line.offs ? line.offs[i] : line.base + i;
}

// A line with its first `n` characters removed (prefix of a container).
function strip(line, n) {
  const offs = [];
  for (let i = n; i <= line.text.length; i++) offs.push(at(line, i));
  return { text: line.text.slice(n), offs, base: 0 };
}

function isBlank(text) {
  return !/\S/.test(text);
}

function indentWidth(text) {
  let width = 0;
  for (const ch of text) {
    if (ch === ' ') width++;
    else if (ch === '\t') width += 4 - (width % 4);
    else break;
  }
  return width;
}

// Remove up to `width` columns of indentation; returns the number of characters removed.
function indentChars(text, width) {
  let col = 0, i = 0;
  while (i < text.length && col < width && (text[i] === ' ' || text[i] === '\t')) {
    col += text[i] === '\t' ? 4 - (col % 4) : 1;
    i++;
  }
  return i;
}

// ---------------------------------------------------------------------------
// Block starts

const FENCE = /^( {0,3})(`{3,}|~{3,})(.*)$/;
const HEADING = /^ {0,3}(#{1,6})(?=[ \t]|$)/;
const HR = /^ {0,3}(?:(?:-[ \t]*){3,}|(?:\*[ \t]*){3,}|(?:_[ \t]*){3,})$/;
const QUOTE = /^ {0,3}>/;
const LIST_ITEM = /^( {0,3})([-*+]|\d{1,9}[.)])(?=[ \t]|$)([ \t]*)/;
const RAW_START = /^ {0,3}(?:<(?:[a-zA-Z][\w-]*(?:[\s/>]|$)|\/[a-zA-Z]|!--)|\$\$)/;
const TABLE_DELIM = /^ {0,3}\|?[ \t]*:?-+:?[ \t]*(?:\|[ \t]*:?-+:?[ \t]*)*\|?[ \t]*$/;

function fenceOpen(text) {
  const m = FENCE.exec(text);
  if (!m) return null;
  if (m[2][0] === '`' && m[3].includes('`')) return null;
  return { indent: m[1].length, fence: m[2], info: m[3].trim() };
}

function listItem(text) {
  if (HR.test(text)) return null;
  const m = LIST_ITEM.exec(text);
  if (!m) return null;
  const marker = m[2];
  const ordered = /\d/.test(marker[0]);
  const rest = text.slice(m[0].length);
  let pad = indentWidth(m[3]);
  const emptyItem = isBlank(rest);
  let firstStrip = m[0].length;
  if (emptyItem || pad > 4 || pad === 0) { pad = 1; firstStrip = Math.min(text.length, m[1].length + marker.length + 1); }
  return {
    firstStrip: emptyItem ? text.length : firstStrip,
    indent: m[1].length, marker, ordered,
    bullet: ordered ? marker[marker.length - 1] : marker,
    number: ordered ? parseInt(marker, 10) : null,
    contentCol: m[1].length + marker.length + pad,
    markerEnd: m[1].length + marker.length,
    empty: emptyItem,
  };
}

function splitCells(text) {
  // Split a table row at unescaped pipes outside code spans.
  let s = text.trim();
  let startIdx = text.indexOf(s);
  const cells = [];
  if (s.startsWith('|')) { s = s.slice(1); startIdx += 1; }
  let endTrim = 0;
  if (s.endsWith('|') && !s.endsWith('\\|')) { s = s.slice(0, -1); endTrim = 1; }
  let cur = 0, i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === '\\' && i + 1 < s.length) { i += 2; continue; }
    if (ch === '|') {
      cells.push({ from: startIdx + cur, to: startIdx + i });
      cur = i + 1;
    }
    i++;
  }
  cells.push({ from: startIdx + cur, to: startIdx + s.length });
  void endTrim;
  return cells.map(({ from, to }) => {
    let a = from, b = to;
    while (a < b && /[ \t]/.test(text[a])) a++;
    while (b > a && /[ \t]/.test(text[b - 1])) b--;
    return { from: a, to: b };
  });
}

function isTableStart(lines, i) {
  const head = lines[i]?.text, delim = lines[i + 1]?.text;
  if (head == null || delim == null || !head.includes('|') || !TABLE_DELIM.test(delim)) return false;
  if (!delim.includes('|') && !head.trim().startsWith('|')) return false;
  return splitCells(head).length === splitCells(delim).length;
}

function startsBlock(lines, i) {
  const t = lines[i].text;
  return !!(fenceOpen(t) || HEADING.test(t) || HR.test(t) || QUOTE.test(t) || listItem(t)
    || RAW_START.test(t) || isTableStart(lines, i));
}

// ---------------------------------------------------------------------------
// Block parser

function joinLines(lines, from = 0) {
  // Text of several lines joined with "\n", with the source offset of every character.
  let text = '';
  const offs = [];
  lines.forEach((line, k) => {
    const start = k === 0 ? from : 0;
    for (let i = start; i < line.text.length; i++) offs.push(at(line, i));
    text += line.text.slice(start);
    if (k < lines.length - 1) { offs.push(at(line, line.text.length)); text += '\n'; }
  });
  const last = lines[lines.length - 1];
  offs.push(last ? at(last, last.text.length) : 0);
  return { text, offs };
}

function blockRange(lines, first, last) {
  return { start: at(lines[first], 0), end: at(lines[last], lines[last].text.length) };
}

function parseLines(lines, top = false) {
  const blocks = [];
  let i = 0;
  // Front matter ("---" … "---" at the very start) stays untouched as one protected block.
  if (top && lines.length > 2 && /^---[ \t]*$/.test(lines[0].text)) {
    let j = 1;
    while (j < lines.length && !/^(?:---|\.\.\.)[ \t]*$/.test(lines[j].text)) j++;
    if (j < lines.length && j > 1) {
      const raw = joinLines(lines.slice(0, j + 1));
      blocks.push({ type: 'raw', text: raw.text, pos: raw.offs, ...blockRange(lines, 0, j) });
      i = j + 1;
    }
  }
  while (i < lines.length) {
    const text = lines[i].text;
    if (isBlank(text)) { i++; continue; }
    const fence = fenceOpen(text);
    if (fence) {
      let j = i + 1;
      const close = new RegExp(`^ {0,3}${fence.fence[0] === '`' ? '`' : '~'}{${fence.fence.length},}[ \\t]*$`);
      while (j < lines.length && !close.test(lines[j].text)) j++;
      const body = lines.slice(i + 1, j).map(line => strip(line, indentChars(line.text, fence.indent)));
      const code = body.length ? joinLines(body) : { text: '', offs: [at(lines[i], text.length)] };
      const last = Math.min(j, lines.length - 1);
      blocks.push({ type: 'code', lang: fence.info, fence: fence.fence, text: code.text, pos: code.offs, closed: j < lines.length,
        ...blockRange(lines, i, last) });
      i = j + 1;
      continue;
    }
    const heading = HEADING.exec(text);
    if (heading) {
      let from = heading[0].length;
      while (from < text.length && /[ \t]/.test(text[from])) from++;
      let to = text.length;
      while (to > from && /[ \t]/.test(text[to - 1])) to--;
      const closing = /(^|[ \t])#+$/.exec(text.slice(from, to));
      if (closing) {
        to = from + closing.index;
        while (to > from && /[ \t]/.test(text[to - 1])) to--;
      }
      const offs = [];
      for (let k = from; k <= to; k++) offs.push(at(lines[i], k));
      blocks.push({ type: 'h', level: heading[1].length, inl: parseInline(text.slice(from, to), offs), ...blockRange(lines, i, i) });
      i++;
      continue;
    }
    if (HR.test(text)) {
      blocks.push({ type: 'hr', ...blockRange(lines, i, i) });
      i++;
      continue;
    }
    if (QUOTE.test(text)) {
      let j = i;
      const inner = [];
      while (j < lines.length && QUOTE.test(lines[j].text)) {
        const t = lines[j].text;
        let n = t.indexOf('>') + 1;
        if (t[n] === ' ' || t[n] === '\t') n++;
        inner.push(strip(lines[j], n));
        j++;
      }
      blocks.push({ type: 'quote', children: parseLines(inner), ...blockRange(lines, i, j - 1) });
      i = j;
      continue;
    }
    const item = listItem(text);
    if (item) {
      const parsed = parseList(lines, i, item);
      blocks.push(parsed.block);
      i = parsed.next;
      continue;
    }
    if (isTableStart(lines, i)) {
      let j = i + 2;
      while (j < lines.length && !isBlank(lines[j].text) && lines[j].text.includes('|')
        && !(fenceOpen(lines[j].text) || HEADING.test(lines[j].text) || QUOTE.test(lines[j].text))) j++;
      // As in GitHub tables, "\\|" is a pipe inside a cell, also inside code.
      const cellsOf = line => splitCells(line.text).map(({ from, to }) => {
        const offs = [];
        let text = '';
        for (let k = from; k < to; k++) {
          if (line.text[k] === '\\' && line.text[k + 1] === '|') continue;
          text += line.text[k];
          offs.push(at(line, k));
        }
        offs.push(at(line, to));
        return parseInline(text, offs);
      });
      const align = splitCells(lines[i + 1].text).map(({ from, to }) => {
        const cell = lines[i + 1].text.slice(from, to);
        return cell.startsWith(':') && cell.endsWith(':') ? 'center' : cell.endsWith(':') ? 'right' : cell.startsWith(':') ? 'left' : '';
      });
      const head = cellsOf(lines[i]);
      const rows = lines.slice(i + 2, j).map(cellsOf);
      blocks.push({ type: 'table', align, head, rows, ...blockRange(lines, i, j - 1) });
      i = j;
      continue;
    }
    if (RAW_START.test(text)) {
      let j = i + 1;
      const math = /^ {0,3}\$\$/.test(text);
      if (parseChartMarker(text)) {
        // Keep each chart marker as its own single-line block even without a following blank line.
      } else if (math && !/\$\$[ \t]*$/.test(text.trim().slice(2))) {
        while (j < lines.length && !/\$\$[ \t]*$/.test(lines[j].text)) j++;
        j = Math.min(j + 1, lines.length);
      } else {
        while (j < lines.length && !isBlank(lines[j].text)) j++;
      }
      const raw = joinLines(lines.slice(i, j));
      blocks.push({ type: 'raw', text: raw.text, pos: raw.offs, ...blockRange(lines, i, j - 1) });
      i = j;
      continue;
    }
    // Paragraph
    let j = i + 1;
    while (j < lines.length && !isBlank(lines[j].text) && !startsBlock(lines, j)) j++;
    const para = joinLines(lines.slice(i, j));
    blocks.push({ type: 'p', inl: parseInline(para.text, para.offs), ...blockRange(lines, i, j - 1) });
    i = j;
  }
  return blocks;
}

function parseList(lines, i, first) {
  const items = [];
  let loose = false;
  let j = i;
  let current = first;
  while (j < lines.length) {
    const itemLines = [strip(lines[j], current.firstStrip)];
    let k = j + 1;
    let sawBlank = false, lastNonBlank = j;
    while (k < lines.length) {
      const t = lines[k].text;
      if (isBlank(t)) { sawBlank = true; itemLines.push(strip(lines[k], t.length)); k++; continue; }
      const width = indentWidth(t);
      if (width >= current.contentCol) {
        itemLines.push(strip(lines[k], indentChars(t, current.contentCol)));
        lastNonBlank = k;
        sawBlank = false;
        k++;
        continue;
      }
      if (sawBlank) break;
      // Lazy continuation of a paragraph inside the item.
      if (!startsBlock(lines, k)) {
        itemLines.push(strip(lines[k], indentChars(t, width)));
        lastNonBlank = k;
        k++;
        continue;
      }
      break;
    }
    const used = itemLines.slice(0, lastNonBlank - j + 1);
    const children = parseLines(used);
    let task = null;
    const head = children[0];
    if (head?.type === 'p') {
      const firstText = head.inl[0];
      const m = firstText?.t === 'text' && /^\[([ xX])\](?:[ \t]|$)/.exec(firstText.v);
      if (m) {
        task = m[1] !== ' ';
        const cut = Math.min(firstText.v.length, m[0].length);
        firstText.v = firstText.v.slice(cut);
        firstText.pos = firstText.pos.slice(cut);
        if (!firstText.v) head.inl.shift();
      }
    }
    items.push({ task, children, start: at(lines[j], 0), end: at(lines[lastNonBlank], lines[lastNonBlank].text.length) });
    // Blank lines between blocks inside one item make the list loose too.
    for (let b = j + 1; b < lastNonBlank; b++) if (isBlank(lines[b].text)) loose = true;
    // Next item?
    let n = lastNonBlank + 1;
    let blankBetween = false;
    while (n < lines.length && isBlank(lines[n].text)) { n++; blankBetween = true; }
    const next = n < lines.length ? listItem(lines[n].text) : null;
    if (next && next.ordered === first.ordered && next.bullet === first.bullet && next.indent < current.contentCol) {
      if (blankBetween) loose = true;
      j = n;
      current = next;
      continue;
    }
    j = lastNonBlank + 1;
    break;
  }
  const lastItem = items[items.length - 1];
  return {
    block: {
      type: 'list', ordered: first.ordered, bullet: first.bullet, startNum: first.number ?? 1, loose, items,
      start: items[0].start, end: lastItem.end,
    },
    next: j,
  };
}

export function parseMarkdown(md) {
  const source = String(md ?? '');
  const blocks = parseLines(splitLines(source), true);
  return { source, blocks };
}

// ---------------------------------------------------------------------------
// Inline parser

function isWsAt(s, i) {
  return i < 0 || i >= s.length || WS.test(s[i]);
}

function isPunctAt(s, i) {
  return i >= 0 && i < s.length && PUNCT.test(s[i]);
}

const SAFE_URL = /^(?:https?:\/\/|mailto:|\/(?!\/)|#)/i;

// Browsers read "\\" like "/", so "/\\evil.example" would leave the site: no backslashes at all.
export function safeHref(url) {
  const value = String(url || '').trim();
  if (!SAFE_URL.test(value)) return '';
  if (/[\u0000-\u001f\u007f\\]/.test(value)) return '';
  return value;
}

// Pictures are shown only from this app's own picture addresses: uploads,
// the gallery and MyAI's pictures. Other addresses (other sites, other parts of
// the app) stay in the text but are not loaded.
const OWN_IMAGE = /^\/api\/(?:upload\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}|generated-image\/[A-Za-z0-9][A-Za-z0-9._-]{0,127}|myai\/assistant\/images\/(?:by-id\/)?[A-Za-z0-9][A-Za-z0-9._-]{0,127})$/;

export function safeImageSrc(url) {
  const value = String(url || '').trim();
  if (!OWN_IMAGE.test(value) || /[\u0000-\u001f\u007f\\]|\.\./.test(value)) return '';
  return value;
}

// A picture description fits the stored form ![Beschreibung](…): one line,
// no square brackets, no backslashes.
export function cleanAlt(value) {
  return String(value || '').replace(/[\u0000-\u001f\u007f[\]\\]/g, ' ').replace(/\s+/g, ' ').trim().slice(0, 200);
}

const ALIGN = new Set(['left', 'right', 'center']);
function alignOf(value) {
  const v = String(value || '').toLowerCase();
  return ALIGN.has(v) ? v : '';
}

function textNode(v, pos) {
  return { t: 'text', v, pos };
}

// Parse the destination and optional title after "](", starting at index i (just after "(").
function linkTail(s, i) {
  let k = i;
  while (k < s.length && /[ \t\n]/.test(s[k])) k++;
  let href = '';
  if (s[k] === '<') {
    const close = s.indexOf('>', k + 1);
    if (close < 0 || s.slice(k + 1, close).includes('\n')) return null;
    href = s.slice(k + 1, close);
    k = close + 1;
  } else {
    let depth = 0;
    const from = k;
    while (k < s.length) {
      const ch = s[k];
      if (ch === '\\' && k + 1 < s.length) { k += 2; continue; }
      if (/\s/.test(ch)) break;
      if (ch === '(') depth++;
      else if (ch === ')') { if (depth === 0) break; depth--; }
      k++;
    }
    href = s.slice(from, k).replace(/\\([!-/:-@[-`{-~])/g, '$1');
  }
  let title = '';
  let w = k;
  while (w < s.length && /[ \t\n]/.test(s[w])) w++;
  if (w > k && (s[w] === '"' || s[w] === "'")) {
    const quote = s[w];
    let close = w + 1;
    while (close < s.length && s[close] !== quote) close += s[close] === '\\' ? 2 : 1;
    if (close >= s.length) return null;
    title = s.slice(w + 1, close).replace(/\\([!-/:-@[-`{-~])/g, '$1');
    w = close + 1;
    while (w < s.length && /[ \t\n]/.test(s[w])) w++;
  }
  if (s[w] !== ')') return null;
  return { href, title, end: w + 1 };
}

function matchingBracket(s, i) {
  let depth = 0;
  for (let k = i; k < s.length; k++) {
    const ch = s[k];
    if (ch === '\\') { k++; continue; }
    if (ch === '`') {
      let n = 0;
      while (s[k + n] === '`') n++;
      const close = s.indexOf('`'.repeat(n), k + n);
      if (close >= 0) { k = close + n - 1; continue; }
      k += n - 1;
      continue;
    }
    if (ch === '[') depth++;
    else if (ch === ']') { depth--; if (depth === 0) return k; }
  }
  return -1;
}

export function parseInline(s, offs) {
  const items = [];
  let buf = '', bufPos = [];
  const flush = () => {
    if (buf) items.push(textNode(buf, bufPos));
    buf = ''; bufPos = [];
  };
  const pushChar = (ch, p) => { buf += ch; bufPos.push(p); };
  let i = 0;
  while (i < s.length) {
    const ch = s[i];
    if (ch === '\\' && i + 1 < s.length) {
      if (s[i + 1] === '\n') { flush(); items.push({ t: 'br', pos: offs[i] }); i += 2; continue; }
      if (ESCAPABLE.test(s[i + 1])) { pushChar(s[i + 1], offs[i + 1]); i += 2; continue; }
    }
    if (ch === '\n') { flush(); items.push({ t: 'br', pos: offs[i] }); i++; continue; }
    if (ch === '`') {
      let n = 0;
      while (s[i + n] === '`') n++;
      let search = i + n, close = -1;
      while (search < s.length) {
        const found = s.indexOf('`'.repeat(n), search);
        if (found < 0) break;
        let run = 0;
        while (s[found + run] === '`') run++;
        if (run === n && s[found - 1] !== '`') { close = found; break; }
        search = found + run;
      }
      if (close >= 0) {
        flush();
        let a = i + n, b = close;
        let v = s.slice(a, b).replace(/\n/g, ' ');
        if (v.length > 1 && v.startsWith(' ') && v.endsWith(' ') && /\S/.test(v)) { a++; b--; v = v.slice(1, -1); }
        items.push({ t: 'code', v, pos: offs.slice(a, b + 1), ticks: n });
        i = close + n;
        continue;
      }
      for (let k = 0; k < n; k++) pushChar('`', offs[i + k]);
      i += n;
      continue;
    }
    if ((ch === '!' && s[i + 1] === '[') || ch === '[') {
      const open = ch === '!' ? i + 1 : i;
      const close = matchingBracket(s, open);
      if (close > 0 && s[close + 1] === '(') {
        const tail = linkTail(s, close + 2);
        if (tail) {
          flush();
          const inner = s.slice(open + 1, close);
          if (ch === '!') {
            items.push({ t: 'img', src: tail.href, alt: inner.replace(/\\([!-/:-@[-`{-~])/g, '$1'), title: tail.title });
          } else {
            items.push({ t: 'link', href: tail.href, title: tail.title, c: parseInline(inner, offs.slice(open + 1, close + 1)) });
          }
          i = tail.end;
          continue;
        }
      }
      pushChar(ch, offs[i]);
      i++;
      continue;
    }
    if (ch === '<') {
      const m = /^<((?:https?:\/\/|mailto:)[^\s<>]+)>/i.exec(s.slice(i));
      if (m) {
        flush();
        items.push({ t: 'link', href: m[1], title: '', angle: true, c: [textNode(m[1], offs.slice(i + 1, i + 1 + m[1].length))] });
        i += m[0].length;
        continue;
      }
    }
    if ((ch === 'h' || ch === 'H') && (i === 0 || !/[\p{L}\p{N}/:@.]/u.test(s[i - 1]))) {
      const m = /^https?:\/\/[^\s<>"'`]+/i.exec(s.slice(i));
      if (m) {
        let url = m[0];
        // Trailing punctuation is not part of a bare address.
        while (/[.,;:!?*_~'"]$/.test(url) || (url.endsWith(')') && (url.match(/\(/g) || []).length < (url.match(/\)/g) || []).length)) {
          url = url.slice(0, -1);
        }
        if (url.length > 8 && !/[\\[\]]/.test(url)) {
          flush();
          items.push({ t: 'link', href: url, title: '', bare: true, c: [textNode(url, offs.slice(i, i + url.length))] });
          i += url.length;
          continue;
        }
      }
    }
    if (ch === '*' || ch === '_' || ch === '~') {
      let n = 0;
      while (s[i + n] === ch) n++;
      if (ch === '~' && n !== 2) {
        for (let k = 0; k < n; k++) pushChar('~', offs[i + k]);
        i += n;
        continue;
      }
      flush();
      const before = i - 1, after = i + n;
      const left = !isWsAt(s, after) && (!isPunctAt(s, after) || isWsAt(s, before) || isPunctAt(s, before));
      const right = !isWsAt(s, before) && (!isPunctAt(s, before) || isWsAt(s, after) || isPunctAt(s, after));
      let canOpen = left, canClose = right;
      if (ch === '_') {
        canOpen = left && (!right || isPunctAt(s, before));
        canClose = right && (!left || isPunctAt(s, after));
      }
      items.push({ t: 'delim', ch, len: n, orig: n, canOpen, canClose, pos: offs.slice(i, i + n) });
      i += n;
      continue;
    }
    pushChar(ch, offs[i]);
    i++;
  }
  flush();
  return mergeText(processEmphasis(items));
}

function processEmphasis(items) {
  // Simplified CommonMark "process emphasis".
  for (let c = 0; c < items.length; c++) {
    const closer = items[c];
    if (closer.t !== 'delim' || !closer.canClose) continue;
    while (closer.len > 0) {
      let o = c - 1, found = -1;
      for (; o >= 0; o--) {
        const opener = items[o];
        if (opener.t !== 'delim' || opener.ch !== closer.ch || !opener.canOpen || opener.len === 0) continue;
        if (closer.ch === '~' && (opener.len < 2 || closer.len < 2)) continue;
        if ((opener.canClose || closer.canOpen) && (opener.orig + closer.orig) % 3 === 0
          && !(opener.orig % 3 === 0 && closer.orig % 3 === 0) && closer.ch !== '~') continue;
        found = o;
        break;
      }
      if (found < 0) break;
      const opener = items[found];
      const use = closer.ch === '~' ? 2 : (opener.len >= 2 && closer.len >= 2 ? 2 : 1);
      const kind = closer.ch === '~' ? 'strike' : use === 2 ? 'strong' : 'em';
      const inner = items.slice(found + 1, c).map(delimToText);
      opener.len -= use;
      closer.len -= use;
      const openerKeep = opener.len > 0 ? [{ ...opener, pos: opener.pos.slice(0, opener.len) }] : [];
      closer.pos = closer.pos.slice(use);
      const node = { t: kind, c: mergeText(inner) };
      items.splice(found, c - found, ...openerKeep, node);
      c = found + openerKeep.length + 1;
      if (closer.len === 0) { items.splice(c, 1); c--; break; }
    }
  }
  return items.map(delimToText);
}

function delimToText(item) {
  if (item.t !== 'delim') return item;
  return textNode(item.ch.repeat(item.len), item.pos.slice(0, item.len));
}

function mergeText(nodes) {
  const out = [];
  for (const node of nodes) {
    if (node.t === 'text') {
      if (!node.v) continue;
      const prev = out[out.length - 1];
      if (prev?.t === 'text') { prev.v += node.v; prev.pos = prev.pos.concat(node.pos); continue; }
    }
    out.push(node);
  }
  return out;
}

// ---------------------------------------------------------------------------
// HTML rendering

export function escapeHtml(value) {
  return String(value ?? '').replace(/[&<>"']/g, ch => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch]));
}

function textHtml(v) {
  return escapeHtml(v);
}

function inlineHtml(nodes) {
  return nodes.map(node => {
    switch (node.t) {
      case 'text': return textHtml(node.v);
      case 'br': return '<br>';
      case 'strong': return `<strong>${inlineHtml(node.c)}</strong>`;
      case 'em': return `<em>${inlineHtml(node.c)}</em>`;
      case 'strike': return `<s>${inlineHtml(node.c)}</s>`;
      case 'code': return `<code>${escapeHtml(node.v)}</code>`;
      case 'rm': return `<span class="rt-rm">${inlineHtml(node.c)}</span>`;
      case 'add': return `<span class="rt-add">${inlineHtml(node.c)}</span>`;
      case 'link': {
        const href = safeHref(node.href);
        const title = node.title ? ` title="${escapeHtml(node.title)}"` : '';
        if (!href) return `<span data-rt-href="${escapeHtml(node.href)}"${title}>${inlineHtml(node.c)}</span>`;
        return `<a href="${escapeHtml(href)}"${title}${node.bare ? ' data-rt-bare=""' : ''}>${inlineHtml(node.c)}</a>`;
      }
      case 'img': {
        const src = safeImageSrc(node.src);
        const title = node.title ? ` title="${escapeHtml(node.title)}"` : '';
        if (!src) return `<span class="rt-img-missing" data-rt-src="${escapeHtml(node.src)}" data-rt-alt="${escapeHtml(node.alt)}" data-rt-title="${escapeHtml(node.title || '')}">${escapeHtml(node.alt)}</span>`;
        return `<img src="${escapeHtml(src)}" alt="${escapeHtml(node.alt)}"${title} loading="lazy" decoding="async">`;
      }
      default: return '';
    }
  }).join('');
}

function segmentsHtml(block) {
  if (!block.segs) return escapeHtml(block.text);
  return block.segs.map(seg => (seg.mode === 'rm' || seg.mode === 'add') ? `<span class="rt-${seg.mode}">${escapeHtml(seg.v)}</span>` : escapeHtml(seg.v)).join('');
}

function diffClass(diff) {
  return diff === 'rm' || diff === 'add' ? ` class="rt-block-${diff}"` : '';
}

function blockHtml(block, attrs = '', path = '') {
  const cls = diffClass(block.diff);
  switch (block.type) {
    case 'p': return `<p${attrs}${cls}>${inlineHtml(block.inl) || '<br>'}</p>`;
    case 'h': return `<h${block.level}${attrs}${cls}>${inlineHtml(block.inl) || '<br>'}</h${block.level}>`;
    case 'hr': return `<hr${attrs}>`;
    case 'code': return `<pre${attrs}${cls} data-lang="${escapeHtml(block.lang || '')}"><code>${segmentsHtml(block)}\n</code></pre>`;
    case 'raw': {
      const rawAttr = path ? ` data-rt-raw="${escapeHtml(path)}"` : '';
      if (parseChartMarker(block.text)) return `<div${attrs} class="rt-raw rt-chart-meta" contenteditable="false"${rawAttr} hidden></div>`;
      return `<div${attrs} class="rt-raw" contenteditable="false"${rawAttr}>${segmentsHtml(block)}</div>`;
    }
    case 'quote': return `<blockquote${attrs}${cls}>${block.children.map((child, i) => blockHtml(child, '', path ? `${path}.${i}` : '')).join('') || '<p><br></p>'}</blockquote>`;
    case 'table': {
      const align = k => {
        const value = alignOf(block.align?.[k]);
        return value ? ` style="text-align:${value}" data-align="${value}"` : '';
      };
      const cell = (tag, inl, k) => `<${tag}${align(k)}>${inlineHtml(inl) || '<br>'}</${tag}>`;
      const width = Math.max(block.head.length, ...block.rows.map(row => row.length));
      const pad = row => Array.from({ length: width }, (_, k) => row[k] || []);
      return `<table${attrs}${cls}><thead><tr>${pad(block.head).map((inl, k) => cell('th', inl, k)).join('')}</tr></thead>`
        + `<tbody>${block.rows.map(row => `<tr>${pad(row).map((inl, k) => cell('td', inl, k)).join('')}</tr>`).join('')}</tbody></table>`;
    }
    case 'list': {
      const tag = block.ordered ? 'ol' : 'ul';
      const number = Math.max(0, Math.trunc(Number(block.startNum)) || 1);
      const start = block.ordered && number !== 1 ? ` start="${number}"` : '';
      const items = block.items.map((item, i) => {
        const [first, ...rest] = item.children;
        const head = first?.type === 'p' && !block.loose ? (inlineHtml(first.inl) || '<br>') : (first ? blockHtml(first, '', path ? `${path}.${i}.0` : '') : '<br>');
        const task = item.task == null ? '' : ` data-task="${item.task ? 'x' : ' '}"`;
        const check = item.task == null ? '' : `<span class="rt-check" contenteditable="false" data-rt-check="" role="checkbox" aria-checked="${item.task ? 'true' : 'false'}" aria-label="Erledigt"></span>`;
        const icls = diffClass(item.diff);
        return `<li${task}${icls}>${check}${head}${rest.map((child, j) => blockHtml(child, '', path ? `${path}.${i}.${j + 1}` : '')).join('')}</li>`;
      }).join('');
      return `<${tag}${attrs}${cls}${start}${block.loose ? ' data-loose=""' : ''}>${items}</${tag}>`;
    }
    default: return '';
  }
}

export function rawBlockAt(blocks, path) {
  if (!path || typeof path !== 'string') return null;
  const parts = path.split('.');
  let current = blocks?.[Number(parts[0])];
  for (let i = 1; i < parts.length && current; i++) {
    if (current.type === 'quote') current = current.children?.[Number(parts[i])];
    else if (current.type === 'list') current = current.items?.[Number(parts[i])]?.children?.[Number(parts[++i])];
    else return null;
  }
  return current?.type === 'raw' ? current.text : null;
}

// Top-level blocks carry data-rt="<index>" so the editor can tell which ones changed.
export function renderBlocks(blocks, { numbered = true } = {}) {
  return blocks.map((block, k) => blockHtml(block, numbered ? ` data-rt="${k}"` : '', numbered ? String(k) : '')).join('');
}

// ---------------------------------------------------------------------------
// Markdown serializer

function codeTicks(v) {
  let longest = 0;
  for (const m of v.matchAll(/`+/g)) longest = Math.max(longest, m[0].length);
  return '`'.repeat(longest + 1);
}

// Level 0 writes text as it is, level 1 escapes the usual Markdown signs
// (an underscore only at word edges), level 2 escapes every sign.
function escapeText(v, level) {
  if (!level) return v;
  if (level === 1) {
    return v.replace(/[\\`*[\]]|~~/g, m => m === '~~' ? '\\~\\~' : `\\${m}`)
      .replace(/_/g, (m, k, all) => (/[\p{L}\p{N}]/u.test(all[k - 1] || '') && /[\p{L}\p{N}]/u.test(all[k + 1] || '') ? m : '\\_'));
  }
  return v.replace(/[\\`*_[\]~<]/g, '\\$&');
}

function titleMd(title) {
  return String(title).replace(/[\\"]/g, '\\$&');
}

function balancedParens(value) {
  let depth = 0;
  for (const ch of value) {
    if (ch === '(') depth++;
    else if (ch === ')' && --depth < 0) return false;
  }
  return depth === 0;
}

function inlineMd(nodes, all, ctx = {}) {
  let out = '';
  nodes.forEach((node, k) => {
    switch (node.t) {
      case 'text': {
        let v = escapeText(node.v, all);
        if (ctx.cell) v = v.replace(/\|/g, '\\|');
        out += v;
        break;
      }
      case 'br': out += ctx.cell || ctx.heading ? ' ' : '\n'; break;
      case 'strong': out += `**${inlineMd(node.c, all, ctx)}**`; break;
      case 'em': out += `*${inlineMd(node.c, all, ctx)}*`; break;
      case 'strike': out += `~~${inlineMd(node.c, all, ctx)}~~`; break;
      case 'rm': case 'add': out += inlineMd(node.c, all, ctx); break;
      case 'code': {
        const ticks = codeTicks(node.v);
        const pad = node.v.startsWith('`') || node.v.endsWith('`') || (node.v.startsWith(' ') && node.v.endsWith(' ') && /\S/.test(node.v)) ? ' ' : '';
        out += `${ticks}${pad}${ctx.cell ? node.v.replace(/\|/g, '\\|') : node.v}${pad}${ticks}`;
        break;
      }
      case 'link': {
        const text = inlineMd(node.c, all, ctx);
        const plain = node.c.length === 1 && node.c[0].t === 'text' ? node.c[0].v : null;
        const next = nodes[k + 1];
        const nextChar = next?.t === 'text' ? next.v[0] : '';
        if (plain === node.href && /^https?:\/\//i.test(node.href) && !node.title
          && !(nextChar && /[^\s.,;:!?)]/.test(nextChar)) && !/[\s<>()[\]]/.test(node.href)) {
          out += node.href;
        } else {
          const href = /[\s<>]/.test(node.href) || !balancedParens(node.href) ? `<${node.href}>` : node.href;
          out += `[${text}](${href}${node.title ? ` "${titleMd(node.title)}"` : ''})`;
        }
        break;
      }
      case 'img':
        // The app's own pictures are written in the one form the device sync
        // and the backup recognise: ![Beschreibung](/api/upload/<id>), no title.
        if (safeImageSrc(node.src)) out += `![${cleanAlt(node.alt)}](${node.src})`;
        else out += `![${node.alt.replace(/[[\]\\]/g, '\\$&')}](${/[\s<>]/.test(node.src) || !balancedParens(node.src) ? `<${node.src}>` : node.src}${node.title ? ` "${titleMd(node.title)}"` : ''})`;
        break;
      default: break;
    }
  });
  return out;
}

// Line starts that would turn plain text into another kind of block.
function escapeLineStarts(text) {
  return text.split('\n').map(line => {
    const lines = [{ text: line, offs: null, base: 0 }, { text: '', offs: null, base: 0 }];
    if (!line || isBlank(line)) return line;
    const m = /^(\s*)(\d{1,9})([.)])(?=[ \t]|$)/.exec(line);
    if (m && listItem(line)) return `${m[1]}${m[2]}\\${m[3]}${line.slice(m[0].length)}`;
    if (startsBlock(lines, 0) || TABLE_DELIM.test(line) && line.includes('-')) {
      const lead = /^\s*/.exec(line)[0];
      const rest = line.slice(lead.length);
      if (ESCAPABLE.test(rest[0])) return `${lead}\\${rest}`;
    }
    return line;
  }).join('\n');
}

function shape(nodes) {
  // Structure and text only, for comparing two inline trees.
  return JSON.stringify(nodes.map(node => node.t === 'text' ? ['t', node.v]
    : node.t === 'code' ? ['c', node.v]
      : node.t === 'br' ? ['b']
        : node.t === 'link' ? ['l', node.href, node.title || '', JSON.parse(shape(node.c))]
          : node.t === 'img' ? ['i', node.src, node.alt]
            : [node.t, JSON.parse(shape(node.c || []))]));
}

function normalizeInline(nodes) {
  // Merge neighbours of the same kind and move spaces out of emphasis so the
  // Markdown stays valid ("**a **" is not bold in Markdown).
  const out = [];
  for (let node of nodes) {
    if (['strong', 'em', 'strike', 'rm', 'add', 'link'].includes(node.t)) {
      node = { ...node, c: normalizeInline(node.c) };
      if (!node.c.length && node.t !== 'link') continue;
    }
    if (['strong', 'em', 'strike'].includes(node.t)) {
      const first = node.c[0], last = node.c[node.c.length - 1];
      let lead = '', trail = '';
      if (first?.t === 'text') {
        lead = /^\s*/.exec(first.v)[0];
        if (lead) node.c[0] = { ...first, v: first.v.slice(lead.length), pos: first.pos?.slice(lead.length) };
      }
      if (last?.t === 'text' && node.c[node.c.length - 1].v) {
        const l = node.c[node.c.length - 1];
        trail = /\s*$/.exec(l.v)[0];
        if (trail) node.c[node.c.length - 1] = { ...l, v: l.v.slice(0, l.v.length - trail.length), pos: l.pos?.slice(0, l.v.length - trail.length) };
      }
      node.c = node.c.filter(child => child.t !== 'text' || child.v);
      if (lead) out.push({ t: 'text', v: lead, pos: [] });
      if (node.c.length) {
        const prev = out[out.length - 1];
        if (prev && prev.t === node.t) prev.c = normalizeInline([...prev.c, ...node.c]);
        else out.push(node);
      }
      if (trail) out.push({ t: 'text', v: trail, pos: [] });
      continue;
    }
    out.push(node);
  }
  return mergeText(out.map(node => node.t === 'text' ? { ...node, pos: node.pos || [] } : node));
}

function reparseInline(md, ctx) {
  if (ctx.cell) {
    const text = md.replace(/\\\|/g, '|');
    return parseInline(text, Array.from({ length: text.length + 1 }, (_, k) => k));
  }
  const blocks = parseLines(splitLines(ctx.heading ? `# ${md}` : md));
  if (!blocks.length) return [];
  if (blocks.length !== 1) return null;
  if (ctx.heading) return blocks[0].type === 'h' ? blocks[0].inl : null;
  return blocks[0].type === 'p' ? blocks[0].inl : null;
}

// Serialize inline content, escaping only where Markdown would read it differently.
function safeInline(nodes, ctx = {}) {
  const flat = ctx.heading || ctx.cell ? nodes.map(node => node.t === 'br' ? { t: 'text', v: ' ', pos: [] } : node) : nodes;
  const clean = normalizeInline(flat);
  const want = shape(clean);
  let md = '';
  for (const all of [0, 1, 2]) {
    md = inlineMd(clean, all, ctx);
    if (!ctx.cell && !ctx.heading) md = escapeLineStarts(md);
    if (ctx.heading && /(^|\s)#+\s*$/.test(md)) md = md.replace(/#(\s*)$/, '\\#$1');
    const again = reparseInline(md, ctx);
    if (again && shape(normalizeInline(again)) === want) return md;
  }
  return md;
}

function indentLines(text, prefix, firstPrefix = prefix) {
  return text.split('\n').map((line, k) => (k === 0 ? firstPrefix : (line ? prefix : prefix.trimEnd())) + line).join('\n');
}

function blockMd(block) {
  switch (block.type) {
    case 'p': return safeInline(block.inl);
    case 'h': return `${'#'.repeat(block.level)} ${safeInline(block.inl, { heading: true })}`.trimEnd();
    case 'hr': return '---';
    case 'raw': return block.text;
    case 'code': {
      let longest = 2;
      for (const m of block.text.matchAll(/^ {0,3}(`{3,})/gm)) longest = Math.max(longest, m[1].length);
      const fence = '`'.repeat(longest + 1);
      return `${fence}${block.lang || ''}\n${block.text}${block.text ? '\n' : ''}${fence}`;
    }
    case 'quote': return indentLines(blocksMd(block.children), '> ');
    case 'table': {
      const width = Math.max(block.head.length, ...block.rows.map(row => row.length), 1);
      const row = cells => `| ${Array.from({ length: width }, (_, k) => safeInline(cells[k] || [], { cell: true })).join(' | ')} |`;
      const delim = Array.from({ length: width }, (_, k) => ({ left: ':---', right: '---:', center: ':---:' }[block.align[k]] || '---'));
      return [row(block.head), `| ${delim.join(' | ')} |`, ...block.rows.map(row)].join('\n');
    }
    case 'list': {
      let number = block.startNum ?? 1;
      return block.items.map(item => {
        const marker = block.ordered ? `${number++}${block.bullet === ')' ? ')' : '.'}` : (block.bullet || '-');
        const task = item.task == null ? '' : `[${item.task ? 'x' : ' '}] `;
        const pad = ' '.repeat(marker.length + 1);
        let body = blocksMd(item.children, block.loose);
        if (task && !body) body = '';
        if (!body && !task) return marker;
        return indentLines(task + body, pad, `${marker} `);
      }).join(block.loose ? '\n\n' : '\n');
    }
    default: return '';
  }
}

function blocksMd(blocks, loose = true) {
  return blocks.map(blockMd).filter(text => text !== '').join(loose ? '\n\n' : '\n');
}

function separateLists(prev, block) {
  // Two lists of the same kind next to each other would read as one list.
  if (prev?.type !== 'list' || block.type !== 'list' || prev.ordered !== block.ordered) return block;
  const bullets = block.ordered ? ['.', ')'] : ['-', '*'];
  return { ...block, bullet: bullets.find(bullet => bullet !== prev.bullet) };
}

// Canonical Markdown for a list of blocks (used for edited blocks and pasted content).
export function blocksToMarkdown(blocks) {
  const parts = [];
  let prev = null;
  for (let block of blocks) {
    block = separateLists(prev, block);
    const text = blockMd(block);
    if (text === '' && block.type === 'p') continue;
    parts.push(text);
    prev = block;
  }
  return parts.join('\n\n');
}

// Markdown for the writing view: entries are either {keep: k}, an untouched
// top-level block k of `previous` (its exact source and spacing stay), or
// {blocks}, content the person wrote or changed.
export function serializeView(entries, previous) {
  const source = previous?.source ?? '';
  const old = previous?.blocks ?? [];
  // A document with Windows line ends keeps them in rewritten parts too.
  const eol = /\r\n/.test(source) ? '\r\n' : '\n';
  const fresh = text => (eol === '\n' ? text : text.replace(/\r?\n/g, eol));
  let out = '';
  let prevEntry = null, prevBlock = null;
  for (const entry of entries) {
    if (entry.keep != null) {
      const block = old[entry.keep];
      if (!block) continue;
      if (prevEntry == null) out += entry.keep === 0 ? source.slice(0, block.start) : '';
      else if (prevEntry.keep != null && prevEntry.keep === entry.keep - 1) out += source.slice(old[prevEntry.keep].end, block.start);
      else out += fresh('\n\n');
      out += source.slice(block.start, block.end);
      prevEntry = entry;
      prevBlock = block;
      continue;
    }
    for (let block of entry.blocks || []) {
      block = separateLists(prevBlock, block);
      const text = blockMd(block);
      if (text === '' && block.type === 'p') continue;
      if (prevEntry != null) out += fresh('\n\n');
      out += fresh(text);
      prevEntry = { blocks: true };
      prevBlock = block;
    }
  }
  const last = old[old.length - 1];
  if (prevEntry?.keep != null && last && prevEntry.keep === old.length - 1) out += source.slice(last.end);
  else if (out && /\n$/.test(source)) out += eol;
  return out;
}

// ---------------------------------------------------------------------------
// Plain text with source positions (for selections)

function inlinePlain(nodes, out) {
  for (const node of nodes) {
    if (node.t === 'text' || node.t === 'code') {
      out.text += node.v;
      for (let k = 0; k < node.v.length; k++) out.pos.push(node.pos?.[k] ?? -1);
    } else if (node.t === 'br') {
      out.text += '\n';
      out.pos.push(node.pos ?? -1);
    } else if (node.c) {
      inlinePlain(node.c, out);
    }
  }
}

function blockPlain(block, out) {
  switch (block.type) {
    case 'p': case 'h': inlinePlain(block.inl, out); break;
    case 'code': case 'raw':
      if (block.type === 'raw' && parseChartMarker(block.text)) break;
      out.text += block.text;
      for (let k = 0; k < block.text.length; k++) out.pos.push(block.pos?.[k] ?? -1);
      break;
    case 'quote': blocksPlain(block.children, out, block.end); break;
    case 'list':
      block.items.forEach((item, k) => {
        if (k) { out.text += '\n'; out.pos.push(item.start ?? -1); }
        blocksPlain(item.children, out, item.end);
      });
      break;
    case 'table': {
      const rows = [block.head, ...block.rows];
      rows.forEach((row, r) => {
        if (r) { out.text += '\n'; out.pos.push(-1); }
        row.forEach((cell, c) => {
          if (c) { out.text += '\t'; out.pos.push(-1); }
          inlinePlain(cell, out);
        });
      });
      break;
    }
    default: break;
  }
}

function blocksPlain(blocks, out, end) {
  blocks.forEach((block, k) => {
    if (k) { out.text += '\n'; out.pos.push(blocks[k - 1].end ?? end ?? -1); }
    blockPlain(block, out);
  });
}

// The visible text of a document, with the Markdown offset of each character.
export function plainText(blocks) {
  const out = { text: '', pos: [] };
  blocksPlain(blocks, out);
  return out;
}

// Map a range in the visible text to a range in the Markdown source.
export function plainRangeToSource(map, from, to) {
  if (to <= from) return null;
  let a = from, b = to - 1;
  while (a <= b && map.pos[a] < 0) a++;
  while (b >= a && map.pos[b] < 0) b--;
  if (a > b) return null;
  return { start: map.pos[a], end: map.pos[b] + 1 };
}

// ---------------------------------------------------------------------------
// DOM to blocks (browser only: reads nodes the caller passes in)

const BLOCK_TAGS = new Set(['P', 'DIV', 'H1', 'H2', 'H3', 'H4', 'H5', 'H6', 'UL', 'OL', 'LI', 'BLOCKQUOTE', 'PRE', 'TABLE',
  'HR', 'SECTION', 'ARTICLE', 'HEADER', 'FOOTER', 'MAIN', 'ASIDE', 'NAV', 'FIGURE', 'FIGCAPTION', 'DL', 'DT', 'DD',
  'ADDRESS', 'CENTER', 'DETAILS', 'SUMMARY', 'THEAD', 'TBODY', 'TFOOT', 'TR', 'TD', 'TH', 'CAPTION', 'BODY', 'HTML']);
const SKIP_TAGS = new Set(['SCRIPT', 'STYLE', 'TEMPLATE', 'HEAD', 'META', 'LINK', 'TITLE', 'NOSCRIPT', 'IFRAME', 'OBJECT',
  'EMBED', 'SVG', 'MATH', 'BUTTON', 'INPUT', 'SELECT', 'TEXTAREA', 'CANVAS', 'VIDEO', 'AUDIO', 'MAP', 'FORM', 'OPTION']);

function tagOf(node) {
  return node.nodeType === 1 ? String(node.tagName || '').toUpperCase() : '';
}

function isBlockNode(node) {
  return node.nodeType === 1 && BLOCK_TAGS.has(tagOf(node));
}

function styleOf(node) {
  return String(node.getAttribute?.('style') || '').toLowerCase();
}

function textOfNode(node, ctx) {
  let v = String(node.nodeValue ?? node.data ?? '');
  if (ctx.paste && !ctx.pre) v = v.replace(/[ \t\r\n\f]+/g, ' ');
  return v.replace(/\u00a0/g, ' ').replace(/\u200b/g, '');
}

function inlineFromNodes(nodes, ctx) {
  const out = [];
  for (const node of nodes) out.push(...inlineFromNode(node, ctx));
  return out;
}

function inlineFromNode(node, ctx) {
  if (node.nodeType === 3) {
    const v = textOfNode(node, ctx);
    if (!v) return [];
    if (ctx.paste) return [{ t: 'text', v, pos: [] }];
    // In the writing view a newline inside text is a line break.
    const parts = v.split('\n');
    const out = [];
    parts.forEach((part, k) => {
      if (k) out.push({ t: 'br' });
      if (part) out.push({ t: 'text', v: part, pos: [] });
    });
    return out;
  }
  if (node.nodeType !== 1) return [];
  const tag = tagOf(node);
  if (SKIP_TAGS.has(tag) || node.hasAttribute?.('data-rt-ignore')) return [];
  if (node.hasAttribute?.('data-rt-check')) return [];
  if (tag === 'BR') return [{ t: 'br' }];
  if (tag === 'IMG') {
    const src = node.getAttribute('src') || '';
    if (ctx.paste) {
      // Only pictures of this document come along (cut and paste inside it).
      return safeImageSrc(src) && ctx.images?.(src) ? [{ t: 'img', src, alt: cleanAlt(node.getAttribute('alt')), title: '' }] : [];
    }
    return safeImageSrc(src) ? [{ t: 'img', src, alt: node.getAttribute('alt') || '', title: node.getAttribute('title') || '' }] : [];
  }
  if (node.classList?.contains('rt-img-missing') && !ctx.paste) {
    return [{ t: 'img', src: node.getAttribute('data-rt-src') || '', alt: node.getAttribute('data-rt-alt') || '', title: node.getAttribute('data-rt-title') || '' }];
  }
  const children = () => inlineFromNodes([...node.childNodes], ctx);
  if (['CODE', 'KBD', 'SAMP', 'TT'].includes(tag)) {
    const v = String(node.textContent || '').replace(/\u00a0/g, ' ').replace(/\n/g, ' ');
    return v ? [{ t: 'code', v, pos: [] }] : [];
  }
  if (tag === 'A' || node.hasAttribute?.('data-rt-href')) {
    const href = node.getAttribute('href') ?? node.getAttribute('data-rt-href') ?? '';
    const kids = children();
    if (!kids.length) return [];
    if (ctx.paste && !safeHref(href)) return kids;
    return [{ t: 'link', href, title: node.getAttribute('title') || '', c: kids }];
  }
  const style = styleOf(node);
  let wrapped = children();
  if (isBlockNode(node)) wrapped = [...wrapped, { t: 'br' }];
  const weight = /font-weight\s*:\s*(\w+)/.exec(style)?.[1];
  const bold = ['B', 'STRONG'].includes(tag) ? !(weight && (weight === 'normal' || Number(weight) < 600))
    : !!weight && (weight === 'bold' || weight === 'bolder' || Number(weight) >= 600);
  const italic = ['I', 'EM', 'CITE', 'VAR', 'DFN'].includes(tag) ? !/font-style\s*:\s*normal/.test(style) : /font-style\s*:\s*italic/.test(style);
  const strike = ['S', 'STRIKE', 'DEL'].includes(tag) || /text-decoration[^;]*line-through/.test(style);
  if (!wrapped.length) return [];
  if (strike) wrapped = [{ t: 'strike', c: wrapped }];
  if (italic) wrapped = [{ t: 'em', c: wrapped }];
  if (bold) wrapped = [{ t: 'strong', c: wrapped }];
  return wrapped;
}

function trimInline(nodes) {
  // Drop line breaks at the edges of a block (browsers add a <br> to empty lines).
  const out = [...nodes];
  while (out.length && out[out.length - 1].t === 'br') out.pop();
  if (out.length && out[out.length - 1].t === 'text' && /^\s*$/.test(out[out.length - 1].v) && out.length === 1) return [];
  return out;
}

function hasText(nodes) {
  return nodes.some(node => (node.t === 'text' && /\S/.test(node.v)) || node.t === 'code' || node.t === 'img'
    || (node.c && hasText(node.c)));
}

function headingLevel(tag) {
  return /^H[1-6]$/.test(tag) ? Number(tag[1]) : 0;
}

function listFromNode(node, ctx) {
  const ordered = tagOf(node) === 'OL';
  const items = [];
  for (const child of node.childNodes) {
    const tag = tagOf(child);
    if (tag === 'LI') {
      const taskAttr = child.getAttribute('data-task');
      let task = taskAttr == null ? null : taskAttr.trim().toLowerCase() === 'x';
      const box = child.querySelector?.(':scope > input[type="checkbox"]');
      if (task == null && box) task = !!box.checked || box.hasAttribute('checked');
      items.push({ task, children: blocksFromNodes([...child.childNodes], { ...ctx, inItem: true }) });
    } else if (tag === 'UL' || tag === 'OL') {
      const nested = listFromNode(child, ctx);
      if (items.length) items[items.length - 1].children.push(nested);
      else items.push({ task: null, children: [nested] });
    } else if (child.nodeType === 3 && !/\S/.test(child.nodeValue || '')) {
      continue;
    } else {
      const blocks = blocksFromNodes([child], ctx);
      if (blocks.length) items.push({ task: null, children: blocks });
    }
  }
  const start = ordered ? parseInt(node.getAttribute('start') || '1', 10) || 1 : 1;
  return { type: 'list', ordered, bullet: ordered ? '.' : '-', startNum: start, loose: node.hasAttribute('data-loose'), items };
}

function tableFromNode(node, ctx) {
  const rows = [];
  const walk = el => {
    for (const child of el.childNodes) {
      const tag = tagOf(child);
      if (tag === 'TR') rows.push(child);
      else if (['THEAD', 'TBODY', 'TFOOT'].includes(tag)) walk(child);
    }
  };
  walk(node);
  const cellsOf = tr => [...tr.childNodes].filter(cell => ['TD', 'TH'].includes(tagOf(cell)));
  const asInline = cell => trimInline(inlineFromNodes([...cell.childNodes], ctx)).map(n => n.t === 'br' ? { t: 'text', v: ' ', pos: [] } : n);
  if (!rows.length) return null;
  const headCells = cellsOf(rows[0]);
  const align = headCells.map(cell => alignOf(cell.getAttribute('data-align')) || (/text-align\s*:\s*(left|right|center)/.exec(styleOf(cell))?.[1] || ''));
  return {
    type: 'table', align,
    head: headCells.map(asInline),
    rows: rows.slice(1).map(tr => cellsOf(tr).map(asInline)),
  };
}

function blocksFromNodes(nodes, ctx) {
  const blocks = [];
  let run = [];
  const flush = () => {
    const inl = trimInline(run);
    run = [];
    if (hasText(inl) || inl.some(node => node.t === 'br')) blocks.push({ type: 'p', inl });
    else if (inl.length && !ctx.paste && inl.some(node => node.t === 'text' && node.v)) blocks.push({ type: 'p', inl });
  };
  for (const node of nodes) {
    if (node.nodeType === 1 && (SKIP_TAGS.has(tagOf(node)) || node.hasAttribute?.('data-rt-ignore'))) continue;
    if (!isBlockNode(node) && node.nodeType === 1 && [...node.childNodes].some(isBlockNode)
      && !node.hasAttribute?.('data-rt-raw')) {
      flush();
      blocks.push(...blocksFromNodes([...node.childNodes], ctx));
      continue;
    }
    if (!isBlockNode(node)) {
      if (node.nodeType === 1 && node.hasAttribute?.('data-rt-raw')) {
        flush();
        const raw = ctx.raw?.(node);
        if (raw != null) blocks.push({ type: 'raw', text: raw });
        else blocks.push({ type: 'p', inl: [{ t: 'text', v: node.textContent || '', pos: [] }] });
        continue;
      }
      run.push(...inlineFromNode(node, ctx));
      continue;
    }
    flush();
    const block = blockFromNode(node, ctx);
    if (Array.isArray(block)) blocks.push(...block);
    else if (block) blocks.push(block);
  }
  flush();
  return blocks;
}

function blockFromNode(node, ctx) {
  const tag = tagOf(node);
  if (node.hasAttribute?.('data-rt-raw') || node.classList?.contains('rt-raw')) {
    const raw = ctx.raw?.(node);
    return raw != null ? { type: 'raw', text: raw } : { type: 'p', inl: [{ t: 'text', v: node.textContent || '', pos: [] }] };
  }
  const level = headingLevel(tag);
  if (level) {
    const inl = trimInline(inlineFromNodes([...node.childNodes], ctx));
    return hasText(inl) ? { type: 'h', level, inl } : (ctx.paste ? null : { type: 'p', inl: [] });
  }
  if (tag === 'HR') return { type: 'hr' };
  if (tag === 'UL' || tag === 'OL') return listFromNode(node, ctx);
  if (tag === 'BLOCKQUOTE') return { type: 'quote', children: blocksFromNodes([...node.childNodes], ctx) };
  if (tag === 'PRE') {
    const text = String(preText(node)).replace(/\u00a0/g, ' ').replace(/\n$/, '');
    const lang = node.getAttribute('data-lang') || /language-([\w+-]+)/.exec(node.querySelector?.('code')?.className || '')?.[1] || '';
    return { type: 'code', lang: ctx.paste ? lang.replace(/[^\w+-]/g, '') : lang, text };
  }
  if (tag === 'TABLE') return tableFromNode(node, ctx);
  if (['TR', 'TD', 'TH', 'THEAD', 'TBODY', 'TFOOT'].includes(tag)) return blocksFromNodes([...node.childNodes], ctx);
  if (tag === 'LI') return blocksFromNodes([...node.childNodes], ctx);
  // P, DIV and other containers: a paragraph unless they hold blocks.
  const kids = [...node.childNodes];
  if (kids.some(isBlockNode)) return blocksFromNodes(kids, ctx);
  const inl = trimInline(inlineFromNodes(kids, ctx));
  if (!inl.length) return ctx.paste ? null : { type: 'p', inl: [] };
  return { type: 'p', inl };
}

function preText(node) {
  let text = '';
  for (const child of node.childNodes) {
    if (child.nodeType === 3) text += child.nodeValue;
    else if (tagOf(child) === 'BR') text += '\n';
    else if (child.nodeType === 1 && !SKIP_TAGS.has(tagOf(child))) text += preText(child);
  }
  return text;
}

// Blocks of an element of the writing view. `raw(node)` returns the stored
// source of a protected block.
export function domToBlocks(root, { raw } = {}) {
  return blocksFromNodes([...root.childNodes], { raw, paste: false });
}

export function nodeToBlocks(nodes, { raw } = {}) {
  return blocksFromNodes(Array.isArray(nodes) ? nodes : [nodes], { raw, paste: false });
}

// Pasted HTML becomes blocks of the few kinds a document can hold. Nothing of
// the original markup survives: the result is rendered again from these
// blocks, so scripts, styles, event handlers, frames and forms are gone.
// Pictures are dropped unless `images(src)` says the address is one of this
// document's own pictures.
export function htmlToBlocks(html, parser = new DOMParser(), { images } = {}) {
  const doc = parser.parseFromString(String(html || ''), 'text/html');
  const blocks = blocksFromNodes([...doc.body.childNodes], { paste: true, images });
  return dropEmpty(blocks);
}

function trimEdges(inl) {
  const out = trimInline(inl);
  while (out.length && out[0].t === 'br') out.shift();
  if (out[0]?.t === 'text') out[0] = { ...out[0], v: out[0].v.replace(/^\s+/, '') };
  // Spaces that stood next to left-out pictures at the end.
  while (out.length > 1 && out.at(-1).t === 'text' && !/\S/.test(out.at(-1).v) && out.at(-2).t === 'text') out.pop();
  const last = out.length - 1;
  if (out[last]?.t === 'text') out[last] = { ...out[last], v: out[last].v.replace(/\s+$/, '') };
  return out.filter(node => node.t !== 'text' || node.v);
}

function dropEmpty(blocks) {
  return blocks.filter(block => {
    if (block.type === 'p' || block.type === 'h') {
      block.inl = trimEdges(block.inl);
      return hasText(block.inl);
    }
    if (block.type === 'list') block.items.forEach(item => { item.children = dropEmpty(item.children); });
    if (block.type === 'quote') block.children = dropEmpty(block.children);
    return true;
  });
}

export function textToBlocks(text) {
  return String(text || '').replace(/\r\n?/g, '\n').split(/\n{2,}/).filter(part => part.trim()).map(part => ({
    type: 'p',
    inl: part.split('\n').flatMap((line, k) => [...(k ? [{ t: 'br' }] : []), ...(line ? [{ t: 'text', v: line, pos: [] }] : [])]),
  }));
}

// ---------------------------------------------------------------------------
// Suggestions: removed words struck through, new words marked

function tokens(text) {
  const out = [];
  const re = /\n|[ \t]+|[\p{L}\p{N}]+|[^]/gu;
  let lineStart = true, m;
  let i = 0;
  while (i < text.length) {
    if (lineStart) {
      const syntax = /^[ \t]*(?:(?:[-*+]|\d{1,9}[.)])[ \t]+(?:\[[ xX]\][ \t]+)?|#{1,6}[ \t]+|>[ \t]?)+/.exec(text.slice(i));
      if (syntax) { out.push({ v: syntax[0], structural: true }); i += syntax[0].length; lineStart = false; continue; }
    }
    re.lastIndex = i;
    m = re.exec(text);
    const v = m[0];
    out.push({ v, structural: v === '\n' });
    lineStart = v === '\n';
    i += v.length;
  }
  return out;
}

function diffTokens(a, b) {
  let pre = 0;
  while (pre < a.length && pre < b.length && a[pre].v === b[pre].v) pre++;
  let suf = 0;
  while (suf < a.length - pre && suf < b.length - pre && a[a.length - 1 - suf].v === b[b.length - 1 - suf].v) suf++;
  const ops = a.slice(0, pre).map(token => ({ op: '=', token }));
  const midA = a.slice(pre, a.length - suf), midB = b.slice(pre, b.length - suf);
  const n = midA.length, m = midB.length;
  if (n * m > 2500000) return null;
  const table = Array.from({ length: n + 1 }, () => new Uint32Array(m + 1));
  for (let x = n - 1; x >= 0; x--) {
    for (let y = m - 1; y >= 0; y--) {
      table[x][y] = midA[x].v === midB[y].v ? table[x + 1][y + 1] + 1 : Math.max(table[x + 1][y], table[x][y + 1]);
    }
  }
  let x = 0, y = 0;
  while (x < n || y < m) {
    if (x < n && y < m && midA[x].v === midB[y].v) { ops.push({ op: '=', token: midA[x] }); x++; y++; }
    else if (x < n && (y === m || table[x + 1][y] >= table[x][y + 1])) { ops.push({ op: '-', token: midA[x] }); x++; }
    else { ops.push({ op: '+', token: midB[y] }); y++; }
  }
  for (const token of a.slice(a.length - suf)) ops.push({ op: '=', token });
  return ops;
}

// Neighbouring changed words read better as one removed and one added phrase:
// "Neu gespeichert" → "Sofort abgelegt" instead of word against word.
function groupChanges(ops) {
  const out = [];
  let i = 0;
  while (i < ops.length) {
    if (ops[i].op === '=' || ops[i].token.structural) { out.push(ops[i]); i++; continue; }
    const rm = [], add = [];
    let j = i;
    while (j < ops.length && !ops[j].token.structural) {
      const { op, token } = ops[j];
      if (op === '-') rm.push(token);
      else if (op === '+') add.push(token);
      else if (/^[ \t]+$/.test(token.v) && ops[j + 1] && ops[j + 1].op !== '=' && !ops[j + 1].token.structural) {
        rm.push(token);
        add.push(token);
      } else break;
      j++;
    }
    rm.forEach(token => out.push({ op: '-', token }));
    add.forEach(token => out.push({ op: '+', token }));
    i = j;
  }
  return out;
}

function mergedSource(ops) {
  // Words keep their markers; line structure follows the new text.
  let out = '';
  let open = '';
  const close = () => { if (open) out += open === RM_OPEN ? RM_CLOSE : ADD_CLOSE; open = ''; };
  for (const { op, token } of ops) {
    if (token.structural) {
      if (op === '-') continue;
      close();
      out += token.v;
      continue;
    }
    const want = op === '-' ? RM_OPEN : op === '+' ? ADD_OPEN : '';
    if (want !== open) { close(); if (want) out += want; open = want; }
    out += token.v;
  }
  close();
  return out;
}

function markInline(nodes, state) {
  const out = [];
  for (const node of nodes) {
    if (node.t === 'text' || node.t === 'code') {
      let seg = '';
      const emit = () => {
        if (!seg) return;
        const piece = node.t === 'code' ? { t: 'code', v: seg, pos: [] } : { t: 'text', v: seg, pos: [] };
        out.push(state.mode ? { t: state.mode, c: [piece] } : piece);
        seg = '';
      };
      for (const ch of node.v) {
        if (ch === RM_OPEN || ch === ADD_OPEN || ch === RM_CLOSE || ch === ADD_CLOSE) {
          emit();
          state.mode = ch === RM_OPEN ? 'rm' : ch === ADD_OPEN ? 'add' : '';
          continue;
        }
        seg += ch;
      }
      emit();
    } else if (node.c) {
      const copy = { ...node, c: markInline(node.c, state) };
      if (copy.href) copy.href = copy.href.replace(MARKERS, '');
      out.push(copy);
    } else {
      if (node.src) out.push({ ...node, src: node.src.replace(MARKERS, ''), alt: (node.alt || '').replace(MARKERS, '') });
      else out.push(node);
    }
  }
  return out;
}

function markText(text, state) {
  const segs = [];
  let seg = '';
  for (const ch of text) {
    if (ch === RM_OPEN || ch === ADD_OPEN || ch === RM_CLOSE || ch === ADD_CLOSE) {
      if (seg) segs.push({ v: seg, mode: state.mode });
      seg = '';
      state.mode = ch === RM_OPEN ? 'rm' : ch === ADD_OPEN ? 'add' : '';
      continue;
    }
    seg += ch;
  }
  if (seg) segs.push({ v: seg, mode: state.mode });
  return segs;
}

function onlyMode(nodes) {
  const modes = new Set();
  const walk = list => list.forEach(node => {
    if (node.t === 'rm' || node.t === 'add') { if (hasText(node.c)) modes.add(node.t); }
    else if ((node.t === 'text' && node.v.trim()) || node.t === 'code' || node.t === 'img') modes.add('');
    else if (node.c) walk(node.c);
  });
  walk(nodes);
  return modes.size === 1 ? [...modes][0] : '';
}

function markBlocks(blocks, state) {
  return blocks.map(block => {
    const copy = { ...block };
    if (block.type === 'p' || block.type === 'h') {
      copy.inl = markInline(block.inl, state);
      copy.diff = onlyMode(copy.inl) || undefined;
    } else if (block.type === 'code' || block.type === 'raw') {
      copy.segs = markText(block.text, state);
      copy.text = copy.segs.map(seg => seg.v).join('');
      copy.lang = (block.lang || '').replace(MARKERS, '');
    } else if (block.type === 'quote') {
      copy.children = markBlocks(block.children, state);
    } else if (block.type === 'list') {
      copy.items = block.items.map(item => {
        const children = markBlocks(item.children, state);
        const modes = new Set(children.map(child => child.diff || ''));
        return { ...item, children, diff: modes.size === 1 ? [...modes][0] || undefined : undefined };
      });
    } else if (block.type === 'table') {
      copy.head = block.head.map(cell => markInline(cell, state));
      copy.rows = block.rows.map(row => row.map(cell => markInline(cell, state)));
    }
    return copy;
  });
}

function wholeMode(blocks, mode) {
  const wrap = nodes => (hasText(nodes) ? [{ t: mode, c: nodes }] : nodes);
  return blocks.map(block => {
    const copy = { ...block, diff: mode };
    if (block.type === 'p' || block.type === 'h') copy.inl = wrap(block.inl);
    else if (block.type === 'code' || block.type === 'raw') copy.segs = [{ v: block.text, mode }];
    else if (block.type === 'quote') copy.children = wholeMode(block.children, mode);
    else if (block.type === 'list') copy.items = block.items.map(item => ({ ...item, diff: mode, children: wholeMode(item.children, mode) }));
    else if (block.type === 'table') {
      copy.head = block.head.map(wrap);
      copy.rows = block.rows.map(row => row.map(wrap));
    }
    return copy;
  });
}

// The top-level blocks a source range touches, and how they read with the
// suggestion applied: removed words as "rm", new words as "add".
export function suggestionView(md, start, end, replacement) {
  const source = String(md ?? '');
  const { blocks } = parseMarkdown(source);
  const touched = blocks.map((block, k) => (block.end > start && block.start < end) || (start === end && block.start <= start && block.end >= start) ? k : -1).filter(k => k >= 0);
  if (!touched.length) return null;
  const first = touched[0], last = touched[touched.length - 1];
  const from = Math.min(blocks[first].start, start), to = Math.max(blocks[last].end, end);
  const oldMd = source.slice(from, to).replace(MARKERS, '');
  const newMd = (source.slice(from, start) + String(replacement ?? '') + source.slice(end, to)).replace(MARKERS, '');
  const ops = diffTokens(tokens(oldMd), tokens(newMd));
  let view;
  if (ops) {
    const merged = parseMarkdown(mergedSource(groupChanges(ops))).blocks;
    view = markBlocks(merged, { mode: '' });
  } else {
    view = [...wholeMode(parseMarkdown(oldMd).blocks, 'rm'), ...wholeMode(parseMarkdown(newMd).blocks, 'add')];
  }
  return { first, last, blocks: view };
}

export function suggestionHtml(view) {
  return renderBlocks(view.blocks, { numbered: false });
}

export default {
  parseMarkdown, renderBlocks, rawBlockAt, blocksToMarkdown, serializeView, domToBlocks, nodeToBlocks, htmlToBlocks, textToBlocks, plainText,
  plainRangeToSource, suggestionView, suggestionHtml, safeHref, safeImageSrc, cleanAlt, escapeHtml,
};
