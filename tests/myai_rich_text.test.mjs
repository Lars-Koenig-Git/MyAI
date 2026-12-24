import test from 'node:test';
import assert from 'node:assert/strict';
import {
  blocksToMarkdown, cleanAlt, domToBlocks, htmlToBlocks, nodeToBlocks, parseMarkdown, plainRangeToSource, plainText,
  rawBlockAt, renderBlocks, safeImageSrc, serializeView, suggestionHtml, suggestionView,
} from '../myai/web/js/myaiRichText.js';

// A small HTML reader for the writing view's own markup and for paste tests.
// It builds just enough of a DOM (nodeType, tagName, childNodes, attributes).
const VOID = new Set(['br', 'hr', 'img', 'input', 'meta', 'link']);
const RAW_TEXT = new Set(['script', 'style', 'textarea', 'title']);
const decode = text => text.replace(/&(#\d+|#x[0-9a-f]+|amp|lt|gt|quot|nbsp|#39);/gi, (_, name) => {
  const lower = name.toLowerCase();
  if (lower === 'amp') return '&';
  if (lower === 'lt') return '<';
  if (lower === 'gt') return '>';
  if (lower === 'quot') return '"';
  if (lower === 'nbsp') return '\u00a0';
  if (lower.startsWith('#x')) return String.fromCodePoint(parseInt(lower.slice(2), 16));
  return String.fromCodePoint(parseInt(lower.slice(1), 10));
});
class TextNode {
  constructor(value) { this.nodeType = 3; this.nodeValue = value; this.childNodes = []; }
  get textContent() { return this.nodeValue; }
}
class ElementNode {
  constructor(tag, attrs) {
    this.nodeType = 1; this.tagName = tag.toUpperCase(); this.attrs = attrs; this.childNodes = [];
    this.classList = { contains: name => (attrs.class || '').split(/\s+/).includes(name) };
  }
  getAttribute(name) { return Object.hasOwn(this.attrs, name) ? this.attrs[name] : null; }
  hasAttribute(name) { return Object.hasOwn(this.attrs, name); }
  get textContent() { return this.childNodes.map(node => node.textContent).join(''); }
  get className() { return this.attrs.class || ''; }
  querySelector(selector) {
    if (selector === 'code') return this.childNodes.find(node => node.tagName === 'CODE') || null;
    if (selector.includes('checkbox')) return this.childNodes.find(node => node.tagName === 'INPUT') || null;
    return null;
  }
}
function readHtml(html) {
  const root = new ElementNode('body', {});
  const stack = [root];
  const re = /<!--[\s\S]*?-->|<\/([a-zA-Z][\w:-]*)\s*>|<([a-zA-Z][\w:-]*)((?:\s+[^\s=>/]+(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s>]+))?)*)\s*(\/?)>|([^<]+|<)/g;
  let m;
  while ((m = re.exec(html))) {
    const top = stack[stack.length - 1];
    if (m[0].startsWith('<!--')) continue;
    if (m[1]) {
      const tag = m[1].toUpperCase();
      const at = stack.findLastIndex(node => node.tagName === tag);
      if (at > 0) stack.length = at;
      continue;
    }
    if (m[2]) {
      const attrs = {};
      for (const a of (m[3] || '').matchAll(/([^\s=>/]+)(?:\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+)))?/g)) {
        attrs[a[1].toLowerCase()] = decode(a[2] ?? a[3] ?? a[4] ?? '');
      }
      const el = new ElementNode(m[2], attrs);
      top.childNodes.push(el);
      const tag = m[2].toLowerCase();
      if (RAW_TEXT.has(tag)) {
        const close = html.toLowerCase().indexOf(`</${tag}`, re.lastIndex);
        const end = close < 0 ? html.length : close;
        el.childNodes.push(new TextNode(html.slice(re.lastIndex, end)));
        re.lastIndex = end;
        continue;
      }
      if (!VOID.has(tag) && !m[4]) stack.push(el);
      continue;
    }
    top.childNodes.push(new TextNode(decode(m[5])));
  }
  return root;
}
const parser = { parseFromString: html => ({ body: readHtml(html) }) };

// What the writing view does: show the blocks, read them back, keep untouched ones.
function viewRoundTrip(md, { touch = () => false } = {}) {
  const previous = parseMarkdown(md);
  const root = readHtml(renderBlocks(previous.blocks));
  const entries = root.childNodes.map(node => {
    const index = Number(node.getAttribute?.('data-rt'));
    if (node.nodeType === 1 && Number.isInteger(index) && !touch(index)) return { keep: index };
    return { blocks: domToBlocks({ childNodes: [node] }, { raw: el => previous.blocks[Number(el.getAttribute('data-rt'))]?.text }) };
  });
  return serializeView(entries, previous);
}

// Every block written fresh from what the view shows.
function canonical(md) {
  const previous = parseMarkdown(md);
  const root = readHtml(renderBlocks(previous.blocks));
  return blocksToMarkdown(domToBlocks(root, { raw: el => previous.blocks[Number(el.getAttribute('data-rt'))]?.text }));
}

function shape(md) {
  const strip = value => {
    if (Array.isArray(value)) return value.map(strip);
    if (value && typeof value === 'object') {
      const out = {};
      for (const [key, item] of Object.entries(value)) {
        if (['start', 'end', 'pos', 'closed', 'fence', 'ticks', 'bullet', 'bare', 'angle'].includes(key)) continue;
        out[key] = strip(item);
      }
      return out;
    }
    return value;
  };
  return strip(parseMarkdown(md).blocks);
}

const SAMPLES = {
  heading: '# Urlaubsplan für Übermorgen\n\nWir fahren nach **Köln** und *Düsseldorf*.',
  lists: '- Äpfel\n- Birnen\n  - grüne\n  - gelbe\n- Öl\n\n1. Erster Schritt\n2. Zweiter Schritt\n3. Dritter Schritt',
  tasks: '- [ ] Koffer packen\n- [x] Zug buchen',
  table: '| Name | Ort | Betrag |\n|:-----|:---:|------:|\n| Jörg | Köln | 12,50 € |\n| Anna \\| B | Graz | `a\\|b` |',
  code: 'Vorher:\n\n```python\ndef gruss(name):\n    return "Hallo " + name  # **kein Fett**\n```\n\nNachher.',
  links: 'Siehe [die Seite](https://example.org/a_(b)?x=1&y=2 "Titel") und https://example.com/weg.\nBild: ![Logo](/api/upload/abc.png)',
  quote: '> Ein Zitat mit **Fett**\n> zweite Zeile\n>\n> > verschachtelt',
  marks: 'Sterne * allein, 2 * 3 = 6, snake_case_name, ~~weg~~, `code mit **`, \\*kein Kursiv\\*.',
  html: '<details>\n<summary>Mehr</summary>\nVersteckt\n</details>\n\nText danach.',
  emoji: 'Grüße 🌳🧪 aus Straße – „Anführung“ & <b>keine Formatierung</b>.',
  breaks: 'Zeile eins\nZeile zwei\n\n\n\nNach Abstand\n',
  hr: 'Oben\n\n---\n\nUnten',
  numbers: '2019\\. war ein Jahr.\n\n\\# Kein Titel\n\n\\- keine Liste',
  math: '$$\na^2 + b^2\n$$\n\nDanach',
  crlf: 'Windows\r\nZeilen\r\n',
  frontmatter: '---\ntitle: Brief\ntags: [a, b]\n---\n\n# Inhalt',
  titles: 'Ein [Link](https://example.org "Er sagte \\"hallo\\"") und ![Bild](https://example.org/x.png "Bildtitel") und \uE000privat\uE003.',
  nested: '1. Eins\n   - Unterpunkt mit `code`\n   - Zweiter\n2. Zwei\n\n   Absatz im Punkt\n3. Drei',
};

test('untouched blocks keep their exact Markdown', () => {
  for (const [name, md] of Object.entries(SAMPLES)) {
    assert.equal(viewRoundTrip(md), md, name);
  }
});

test('edited blocks are written again without losing content', () => {
  for (const [name, md] of Object.entries(SAMPLES)) {
    const written = canonical(md);
    assert.deepEqual(shape(written), shape(md), `${name}: ${JSON.stringify(written)}`);
    assert.equal(canonical(written), written, `${name} is stable`);
  }
});

test('a single changed block is rewritten, the others stay byte for byte', () => {
  const md = '# Titel\n\n*Kursiv* bleibt _so_.\n\n- a\n- b\n';
  const out = viewRoundTrip(md, { touch: k => k === 2 });
  assert.equal(out, '# Titel\n\n*Kursiv* bleibt _so_.\n\n- a\n- b\n');
  assert.deepEqual(shape(out), shape(md));
});

test('typed text that looks like Markdown stays text', () => {
  const blocks = [
    { type: 'p', inl: [{ t: 'text', v: '# kein Titel', pos: [] }] },
    { type: 'p', inl: [{ t: 'text', v: '1. keine Liste und *keine* Betonung', pos: [] }] },
    { type: 'p', inl: [{ t: 'text', v: 'Preis: 5 * 3 und a_b_c, Pfad C:\\temp', pos: [] }] },
    { type: 'p', inl: [{ t: 'strong', c: [{ t: 'text', v: 'fett ', pos: [] }] }, { t: 'text', v: 'normal', pos: [] }] },
  ];
  const md = blocksToMarkdown(blocks);
  const again = parseMarkdown(md).blocks;
  assert.equal(again.length, 4, md);
  assert.deepEqual(again.map(b => b.type), ['p', 'p', 'p', 'p'], md);
  assert.equal(plainText(again).text, '# kein Titel\n1. keine Liste und *keine* Betonung\nPreis: 5 * 3 und a_b_c, Pfad C:\\temp\nfett normal');
  assert.equal(again[3].inl[0].t, 'strong');
  assert.match(md, /^\*\*fett\*\* normal$/m);
  // Plain sentences are not filled with backslashes.
  assert.equal(blocksToMarkdown([{ type: 'p', inl: [{ t: 'text', v: 'Ein ganz normaler Satz, mit Komma.', pos: [] }] }]),
    'Ein ganz normaler Satz, mit Komma.');
});

test('two lists next to each other stay two lists', () => {
  const list = items => ({ type: 'list', ordered: false, bullet: '-', startNum: 1, loose: false,
    items: items.map(v => ({ task: null, children: [{ type: 'p', inl: [{ t: 'text', v, pos: [] }] }] })) });
  const md = blocksToMarkdown([list(['a']), list(['b'])]);
  assert.equal(parseMarkdown(md).blocks.length, 2, md);
});

test('visible text maps back to the Markdown source', () => {
  const md = '# Plan\n\nWir **packen** den [Koffer](https://example.org).\n\n- Zelt\n- Öl';
  const { blocks } = parseMarkdown(md);
  const map = plainText(blocks);
  assert.equal(map.text, 'Plan\nWir packen den Koffer.\nZelt\nÖl');
  const from = map.text.indexOf('packen');
  const range = plainRangeToSource(map, from, from + 'packen den Koffer'.length);
  assert.equal(md.slice(range.start, range.end), 'packen** den [Koffer');
  const word = map.text.indexOf('Öl');
  const one = plainRangeToSource(map, word, word + 2);
  assert.equal(md.slice(one.start, one.end), 'Öl');
});

test('pasted HTML keeps only text, emphasis, lists, tables and safe links', () => {
  const html = `<meta charset="utf-8"><b style="font-weight:normal" id="docs-internal-guid-1">
    <h2>Über<script>alert(1)</script>schrift</h2>
    <p style="color:red" onclick="alert(2)">Ein <span style="font-weight:700">fetter</span> und <i>kursiver</i>
      <a href="javascript:alert(3)">böser</a> und <a href="https://example.org/x" onmouseover="x()">guter</a> Link.</p>
    <img src="https://tracker.example/pixel.gif" onerror="alert(4)">
    <iframe src="https://example.org"></iframe><style>p{}</style>
    <ul><li>eins</li><li>zwei<ul><li>drei</li></ul></li></ul>
    <table><tr><th>A</th><th>B</th></tr><tr><td>1</td><td>2 | 3</td></tr></table>
    <svg><script>alert(5)</script></svg><form><input value="x"></form>
  </b>`;
  const blocks = htmlToBlocks(html, parser);
  const md = blocksToMarkdown(blocks);
  assert.equal(md, '## Überschrift\n\nEin **fetter** und *kursiver* böser und [guter](https://example.org/x) Link.\n\n'
    + '- eins\n- zwei\n  - drei\n\n| A | B |\n| --- | --- |\n| 1 | 2 \\| 3 |');
  const html2 = renderBlocks(blocks);
  assert.doesNotMatch(html2, /script|onclick|onmouseover|onerror|javascript:|iframe|tracker|<img|<style|<svg|<form|<input/i);
});

test('a suggestion shows removed words struck and new words marked at their place', () => {
  const md = '# Brief\n\nLiebe Anna, wir kommen am Montag.\n\nViele Grüße';
  const start = md.indexOf('wir kommen am Montag.');
  const view = suggestionView(md, start, start + 'wir kommen am Montag.'.length, 'wir kommen schon am Sonntag.');
  assert.equal(view.first, 1);
  assert.equal(view.last, 1);
  const html = suggestionHtml(view);
  assert.match(html, /<span class="rt-rm">Montag<\/span><span class="rt-add">Sonntag<\/span>/);
  assert.match(html, /<span class="rt-add">schon <\/span>|<span class="rt-add">schon<\/span>/);
  assert.match(html, /^<p>Liebe Anna, wir kommen /);
  // A changed list keeps its list shape.
  const list = '- Zelt\n- Kocher\n- Lampe';
  const changed = suggestionView(list, 0, list.length, '- Zelt\n- Gaskocher\n- Lampe\n- Seil');
  const listHtml = suggestionHtml(changed);
  assert.match(listHtml, /^<ul>/);
  assert.match(listHtml, /rt-add">Seil/);
  assert.match(listHtml, /rt-rm">Kocher<\/span><span class="rt-add">Gaskocher|rt-add">Gaskocher<\/span><span class="rt-rm">Kocher/);
  assert.doesNotMatch(listHtml, /[\uE000-\uE003]/);
});

test('rewritten blocks keep Windows line ends, titles, private characters and front matter', () => {
  const crlf = 'Erste Zeile\r\n\r\nZweiter Absatz\r\n';
  assert.equal(viewRoundTrip(crlf, { touch: k => k === 1 }), crlf);
  const front = '---\ntitle: Brief\n---\n\nText';
  const blocks = parseMarkdown(front).blocks;
  assert.equal(blocks[0].type, 'raw');
  assert.equal(viewRoundTrip(front, { touch: () => true }), front);
  const titled = 'Ein [Link](https://example.org "Er sagte \\"hallo\\"") und ![Bild](https://example.org/x.png "Bildtitel") \uE001.';
  assert.equal(canonical(titled), titled);
});

test('attributes from pasted or shown HTML cannot break out of the markup', () => {
  const html = `<table><tr><th data-align='"><img src=x onerror=alert(1)>'>A</th><th style="text-align:right">B</th></tr>
    <tr><td>1</td><td>2</td></tr></table><ol start='3"><img src=x onerror=alert(2)>'><li>x</li></ol>
    <p><a href="/\\evil.example">weg</a> <a href="https://example.org/" title='"><script>alert(3)</script>'>gut</a></p>`;
  const blocks = htmlToBlocks(html, parser);
  const out = renderBlocks(blocks);
  assert.doesNotMatch(out, /<img|<script|onerror/i, out);
  assert.match(out, /data-align="right"/);
  assert.doesNotMatch(out, /evil/);
  const shown = renderBlocks([{ type: 'table', align: ['"><img src=x onerror=1>'], head: [[{ t: 'text', v: 'A', pos: [] }]], rows: [] },
    { type: 'list', ordered: true, bullet: '.', startNum: '2"><img src=x>', loose: false, items: [{ task: null, children: [] }] },
    { type: 'p', inl: [{ t: 'link', href: '/\\evil.example', title: '', c: [{ t: 'text', v: 'x', pos: [] }] }] }]);
  assert.doesNotMatch(shown, /<img|onerror|<a [^>]*evil/i, shown);
});

// Pictures in documents: stored as ![Beschreibung](/api/upload/<id>), the form the
// device sync and the backup carry (myai/app/device_document_references.py).
const PICTURE = '/api/upload/0123456789abcdef0123456789abcdef.jpg';
const SYNCED_PICTURE = /!\[[^[\]\r\n]*\]\(\/api\/upload\/[0-9a-fA-F]{32}(?:\.[A-Za-z0-9]+)?\)/g;

test('a picture is shown from the own store and kept byte for byte', () => {
  const md = `Vorher.\n\n![Boot am See](${PICTURE})\n\nNachher mit ![Logo](/api/generated-image/a1b2.png) im Satz.`;
  const html = renderBlocks(parseMarkdown(md).blocks);
  assert.match(html, new RegExp(`<img src="${PICTURE}" alt="Boot am See"`));
  assert.match(html, /<img src="\/api\/generated-image\/a1b2\.png" alt="Logo"/);
  assert.equal(viewRoundTrip(md), md);
  assert.equal(viewRoundTrip(md, { touch: () => true }), md);
  assert.equal(canonical(md), md);
});

test('pictures from elsewhere are not loaded but stay in the text', () => {
  for (const src of ['https://tracker.example/p.gif', `${PICTURE}?thumb=1`, '//evil.example/p.png', '/api/upload/../../api/auth/logout', '/api/upload/x\\y.png',
    '/api/session/abc', 'javascript:alert(1)', 'data:image/svg+xml;base64,PHN2Zz4=', '/api/upload/.hidden']) {
    assert.equal(safeImageSrc(src), '', src);
    const md = `![Fremd](<${src}>)`;
    const html = renderBlocks(parseMarkdown(md).blocks);
    assert.doesNotMatch(html, /<img/, src);
    assert.match(html, /class="rt-img-missing"/, src);
    assert.equal(viewRoundTrip(md), md, src);
    assert.equal(parseMarkdown(viewRoundTrip(md, { touch: () => true })).blocks[0].inl[0].src, src);
  }
  for (const src of [PICTURE, '/api/generated-image/bild_1.webp', '/api/myai/assistant/images/by-id/b3dd170f-a2f0']) {
    assert.equal(safeImageSrc(src), src);
  }
});

test('a picture inserted in the writing view is saved as its own paragraph', () => {
  const md = 'Erster Absatz.';
  const previous = parseMarkdown(md);
  const view = readHtml(`${renderBlocks(previous.blocks)}<p><img src="${PICTURE}" alt=""></p><p><br></p>`);
  const entries = view.childNodes.map(node => node.getAttribute('data-rt') != null ? { keep: Number(node.getAttribute('data-rt')) }
    : { blocks: nodeToBlocks(node) });
  const saved = serializeView(entries, previous);
  assert.equal(saved, `Erster Absatz.\n\n![](${PICTURE})`);
  assert.equal(saved.match(SYNCED_PICTURE).length, 1);
  // A description, then removing the picture again.
  const described = blocksToMarkdown(domToBlocks(readHtml(`<p>Erster Absatz.</p><p><img src="${PICTURE}" alt="${cleanAlt('Boot [alt] \\ am\nSee')}"></p>`)));
  assert.equal(described, `Erster Absatz.\n\n![Boot alt am See](${PICTURE})`);
  assert.equal(described.match(SYNCED_PICTURE).length, 1);
  const removed = parseMarkdown(described);
  const kept = serializeView([{ keep: 0 }], removed);
  assert.equal(kept, 'Erster Absatz.');
});

test('pasted HTML keeps only this document\'s own pictures', () => {
  const html = `<p>Text <img src="${PICTURE}" alt="Boot [1]"> <img src="/api/upload/ffffffffffffffffffffffffffffffff.png">`
    + ' <img src="https://example.org/a.png"> <img src="/api/upload/../x"></p>';
  const own = src => src === PICTURE;
  const blocks = htmlToBlocks(html, parser, { images: own });
  assert.equal(blocksToMarkdown(blocks), `Text ![Boot 1](${PICTURE})`);
  assert.equal(blocksToMarkdown(htmlToBlocks(html, parser)), 'Text');
  // A picture alone (cut and pasted) is kept as a paragraph.
  assert.equal(blocksToMarkdown(htmlToBlocks(`<img src="${PICTURE}">`, parser, { images: own })), `![](${PICTURE})`);
  assert.deepEqual(htmlToBlocks('<img src="https://example.org/a.png">', parser, { images: () => true }), []);
});

test('picture descriptions fit on one line without brackets', () => {
  assert.equal(cleanAlt('  Urlaub [2026]\nam\tMeer \\ '), 'Urlaub 2026 am Meer');
  assert.equal(cleanAlt('x'.repeat(300)).length, 200);
  assert.equal(cleanAlt(null), '');
});

// Every form the writing view writes for an own picture must be the one the
// device sync accepts (_IMAGE in myai/app/device_document_references.py),
// otherwise the document would stay on this device.
test('every written picture form passes the device sync check', async () => {
  const { readFile } = await import('node:fs/promises');
  const python = await readFile(new URL('../myai/app/device_document_references.py', import.meta.url), 'utf8');
  const id = /^_ID = r'([^']+)'$/m.exec(python)[1];
  const [, before, after] = /^_IMAGE = re\.compile\(r'([^']+)' \+ _ID \+ r'([^']+)'\)$/m.exec(python);
  const synced = new RegExp((before + id + after).replace(/\(\?P</g, '(?<'), 'g');
  const alts = ['', 'Boot', 'Boot [am] See', 'a\\b', 'Zeile\nzwei', '*fett* _kursiv_', '"Zitat" (Klammer)', 'Über Straße', ']', '['.repeat(5)];
  for (const alt of alts) {
    for (const title of ['', 'Titel "x"']) {
      const md = blocksToMarkdown([{ type: 'p', inl: [{ t: 'text', v: 'Vor ', pos: [] }, { t: 'img', src: PICTURE, alt, title }, { t: 'text', v: ' nach', pos: [] }] },
        { type: 'p', inl: [{ t: 'img', src: PICTURE, alt, title }] }]);
      assert.equal(md.match(synced)?.length, 2, JSON.stringify({ alt, title, md }));
      assert.doesNotMatch(md.replace(synced, ''), /\/api\/upload\//, md);
      // Read back and written again: still the same accepted form.
      assert.equal(canonical(md), md, md);
    }
  }
});

test('chart data markers stay hidden in the writing view, outside plainText, and byte-stable when untouched', () => {
  const marker = '<!-- myai_chart {"title":"Gäste","category":"Tag","unit":"Gäste","operation":"sum","file":"Kasse.csv","sheet":null,"rows":2,"points":[{"label":"Mo","value":10},{"label":"Di","value":20}],"image":"/api/upload/0123456789abcdef0123456789abcdef.jpg"} -->';
  const md = `### Gäste\n\n![Grafik](${PICTURE})\n\n${marker}\n\nKasse.csv · 2 Datenzeilen`;
  const { blocks } = parseMarkdown(md);
  const html = renderBlocks(blocks);
  assert.match(html, /class="rt-raw rt-chart-meta" contenteditable="false" data-rt-raw="2" hidden><\/div>/);
  assert.doesNotMatch(html, /myai_chart/);
  assert.doesNotMatch(plainText(blocks).text, /myai_chart/);
  assert.equal(viewRoundTrip(md, { touch: k => k === 0 }), md);

  // Without a following blank line, a marker stays its own single-line block; nested markers keep rawBlockAt.
  const tight = `Text\n${marker}\nNächste Zeile\n\n> ${marker}\n\n- ${marker}`;
  const parsed = parseMarkdown(tight);
  assert.equal(parsed.blocks[1].type, 'raw');
  assert.equal(parsed.blocks[2].type, 'p');
  const tightDom = readHtml(renderBlocks(parsed.blocks));
  const nested = domToBlocks(tightDom, { raw: el => rawBlockAt(parsed.blocks, el.getAttribute('data-rt-raw')) });
  assert.equal(blocksToMarkdown(nested), `Text\n\n${marker}\n\nNächste Zeile\n\n> ${marker}\n\n- ${marker}`);
  assert.equal(rawBlockAt(parsed.blocks, null), null);

  const untrusted = '<!-- myai_chart {"title":"<script>","category":"Tag","unit":"Gäste","operation":"sum","file":"Kasse.csv","sheet":null,"rows":1,"points":[{"label":"Mo","value":10}]} -->';
  const badHtml = renderBlocks(parseMarkdown(untrusted).blocks);
  assert.doesNotMatch(badHtml, /rt-chart-meta/);
  assert.match(badHtml, /&lt;script&gt;/);
});
