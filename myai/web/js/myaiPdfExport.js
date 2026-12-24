// Paket 28 · PDF aus demselben Dokument: Text-PDF (pdfmake), gelesen aus denselben Blöcken wie Word.
//
// Die Blöcke, Bilder, Tabellenbreiten und Links kommen aus myaiDownload.js (documentBlocks, preparePictures, tableData,
// externalUrl, listStart), die Kopfzeile aus documentForm.js (ausgabeKopf) – dieselben Funktionen wie bei Word. Hier steht
// nur, wie ein Block im PDF aussieht. Code-Dokumente und Chats bleiben bei html2pdf (pdfBlob in myaiDownload.js).
//
// Tabellenkopf wird auf jeder Seite wiederholt, eine Tabellenzeile wird nie quer durchgeschnitten, Quellenlinks sind
// echte Link-Anmerkungen. Die Schrift (Roboto) steckt als Datei im Bündel; das PDF holt nichts aus dem Netz.

import { documentBlocks, externalUrl, listStart, preparePictures, scriptOnce, tableData } from './myaiDownload.js?v=20261223v51';
import { parseChartMarker } from './myaiChatCharts.js?v=20261212v2';
import { ausgabeKopf } from './documentForm.js';

const VERSION = '0.3.16';
const PAGE_WIDTH = 515; // A4 (595 pt) minus 40 pt margin on both sides
const LINK = '#0645ad';
const GREY = '#666666';
const SIZES = {1: 20, 2: 16, 3: 13.5, 4: 12, 5: 11, 6: 11};

async function loadPdfText() {
  await scriptOnce(`/static/lib/pdfmake.min.js?v=${VERSION}`, () => !!window.pdfMake?.createPdf);
  await scriptOnce(`/static/lib/pdfmake.vfs_fonts.js?v=${VERSION}`, () => !!window.pdfMake.sharedVirtualfs?.existsSync('Roboto-Regular.ttf'));
  // The finished PDF carries its pictures and its font; nothing is fetched from an address.
  window.pdfMake.setUrlAccessPolicy(() => false);
}

function dataUrl(bytes) {
  let text = '';
  for (let i = 0; i < bytes.length; i += 0x8000) text += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return `data:image/png;base64,${btoa(text)}`;
}

// ---- inline ----

// Roboto im Bündel hat keine Pfeile: sie stehen sonst als Kästchen im PDF. „→“ wird zum Pfeilzeichen, das jede Schrift hat.
const ERSATZ = {'→': '›', '←': '‹', '↔': '‹›'};
const glyphs = text => String(text).replace(/[→←↔]/gu, zeichen => ERSATZ[zeichen]);

function runs(nodes, style = {}) {
  return nodes.flatMap(node => {
    switch (node.t) {
      case 'strong': return runs(node.c, {...style, bold: true});
      case 'em': return runs(node.c, {...style, italics: true});
      case 'strike': return runs(node.c, {...style, decoration: 'lineThrough'});
      case 'code': return [{...style, text: glyphs(node.v || ''), background: '#eeeeee'}];
      case 'link': {
        const link = externalUrl(node.href);
        return runs(node.c, link ? {...style, link, color: LINK, decoration: 'underline'} : style);
      }
      case 'br': return [{text: '\n'}];
      case 'img': return [node.picture || {...style, text: glyphs(node.alt || 'Bild')}];
      default: return [{...style, text: glyphs(node.v || '')}];
    }
  });
}

// One paragraph; a picture ends the line it stands in and gets its own place (pdfmake has no inline pictures).
function paragraph(nodes, {style = {}, extra = {}, lead = []} = {}) {
  const parts = [...lead, ...runs(nodes, style)];
  const out = [];
  let line = [];
  const flush = () => { if (line.length) out.push({text: line, ...extra}); line = []; };
  for (const part of parts) {
    if (part.image) { flush(); out.push(part); } else line.push(part);
  }
  flush();
  if (!out.length) return {text: ' ', ...extra};
  return out.length === 1 ? out[0] : {stack: out, ...extra};
}

// ---- blocks ----

function chartTable(chart) {
  const number = new Intl.NumberFormat('de-DE');
  const rows = chart.points.map(point => [{text: point.label}, {text: `${number.format(point.value)} ${chart.unit || ''}`.trim(), alignment: 'right'}]);
  return {
    unbreakable: true,
    margin: [0, 2, 0, 8],
    stack: [
      {text: chart.title || '', bold: true, margin: [0, 0, 0, 3]},
      {table: {dontBreakRows: true, widths: ['*', 110], body: rows}, layout: lineLayout},
    ],
  };
}

const lineLayout = {
  hLineWidth: () => 0.5, vLineWidth: () => 0.5, hLineColor: () => '#bbbbbb', vLineColor: () => '#bbbbbb',
  paddingTop: () => 3, paddingBottom: () => 3, paddingLeft: () => 5, paddingRight: () => 5,
};

const plain = nodes => nodes.map(node => node.v ?? (node.c ? plain(node.c) : '')).join('');

// Die Spalten sind so breit wie ihr Inhalt lang ist (nicht gleich breit): kurze Spalten schmal, lange Texte breit.
function columnWidths(data, width) {
  const weights = Array.from({length: width}, (_, index) => {
    const lengths = data.map(cells => plain(cells[index] || []).length);
    return Math.min(60, Math.max(8, Math.max(...lengths)));
  });
  const sum = weights.reduce((total, weight) => total + weight, 0);
  return weights.map(weight => Math.floor(PAGE_WIDTH * weight / sum));
}

function table(block) {
  const {data, width} = tableData(block, 'PDF');
  const body = data.map((cells, row) => Array.from({length: width}, (_, index) => {
    const cell = paragraph(cells[index] || [], {style: row === 0 ? {bold: true} : {}});
    return row === 0 ? {...cell, fillColor: '#f0f0f0'} : cell;
  }));
  return {
    table: {headerRows: 1, keepWithHeaderRows: 1, dontBreakRows: true, widths: columnWidths(data, width), body},
    layout: lineLayout,
    margin: [0, 2, 0, 8],
  };
}

function listItem(item, ctx) {
  const children = item.children.filter(child => !ctx.skipped.has(child));
  const prefix = item.task == null ? [] : [{text: item.task ? '[x] ' : '[ ] '}];
  const [first, ...rest] = children;
  const lead = first?.type === 'p'
    ? paragraph(first.inl, {lead: prefix})
    : {text: prefix.length ? prefix : ' '};
  const others = blocks(first?.type === 'p' ? rest : children, ctx, {inList: true});
  return others.length ? {stack: [lead, ...others]} : lead;
}

function blocks(list, ctx, {inList = false} = {}) {
  const gap = inList ? [0, 0, 0, 2] : [0, 0, 0, 6];
  const out = [];
  for (const block of list) {
    if (ctx.skipped.has(block)) continue;
    if (block.type === 'table') {
      out.push(table(block));
    } else if (block.type === 'hr') {
      out.push({canvas: [{type: 'line', x1: 0, y1: 0, x2: PAGE_WIDTH, y2: 0, lineWidth: 0.5, lineColor: '#999999'}], margin: [0, 6, 0, 6]});
    } else if (block.type === 'h') {
      out.push(paragraph(block.inl, {style: {bold: true, fontSize: SIZES[block.level] || 12}, extra: {headlineLevel: 1, margin: [0, 8, 0, 4]}}));
    } else if (block.type === 'p') {
      out.push(paragraph(block.inl, {extra: {margin: gap}}));
    } else if (block.type === 'quote') {
      out.push({stack: blocks(block.children, ctx), margin: [14, 0, 0, 4], color: '#444444'});
    } else if (block.type === 'list') {
      const items = block.items.map(item => listItem(item, ctx));
      out.push(block.ordered ? {ol: items, start: listStart(block), margin: [0, 0, 0, 6]} : {ul: items, margin: [0, 0, 0, 6]});
    } else if (block.type === 'raw') {
      const chart = parseChartMarker(block.text);
      if (chart) out.push(chartTable(chart));
      else for (const line of ctx.source.slice(block.start, block.end).split('\n')) out.push({text: line || ' '});
    } else if (block.type === 'code') {
      out.push({text: block.text, background: '#f3f3f3', fontSize: 9.5, preserveLeadingSpaces: true, margin: [0, 0, 0, 6]});
    } else {
      for (const line of ctx.source.slice(block.start, block.end).split('\n')) out.push({text: line || ' '});
    }
  }
  return out;
}

// ---- document ----

/** The pdfmake document of a Markdown text; stand = {fassung, datum, title} as for Word. */
export async function pdfDefinition(markdown, stand = {}) {
  const text = String(markdown ?? '');
  const {source, blocks: list, skipped} = documentBlocks(text, true);
  const images = {};
  const keys = new Map();
  await preparePictures(list, skipped, new Map(), (picture, name, src) => {
    if (!keys.has(src)) { keys.set(src, `bild${keys.size + 1}`); images[keys.get(src)] = dataUrl(picture.data); }
    const scale = Math.min(1, PAGE_WIDTH / (picture.transformation.width * 0.75), 680 / (picture.transformation.height * 0.75));
    return {image: keys.get(src), width: picture.transformation.width * 0.75 * scale, margin: [0, 4, 0, 6]};
  });
  const kopf = ausgabeKopf(text, stand);
  // Das Aussehen des Projekts (documentLook.js): Logo und Kopfzeile oben, Fußzeile unten; die Schrift gilt nur in Word.
  const look = stand.gestaltung || null;
  if (look?.logo) images.logo = dataUrl(look.logo.data);
  const oben = look && (look.logo || look.kopf);
  const content = blocks(list, {skipped, source});
  const heading = list.find(block => block.type === 'h' && block.level === 1);
  const title = String(stand.title || '') || (heading ? heading.inl.map(node => node.v || '').join('') : '');
  const logo = look?.logo ? {image: 'logo', width: look.logo.transformation.width * 0.75, height: look.logo.transformation.height * 0.75, margin: [0, 0, 0, 4]} : null;
  const lines = [
    ...(logo ? [logo] : []),
    ...(look?.kopf ? [{text: look.kopf, fontSize: 11, bold: true}] : []),
    ...(kopf ? [{text: kopf.fassung, fontSize: 9, color: GREY}] : []),
    ...(kopf?.vorlaeufig ? [{text: kopf.vorlaeufig, fontSize: 10, bold: true}] : []),
  ];
  const base = kopf ? (kopf.vorlaeufig ? 72 : 58) : 40;
  const top = base + (oben ? (look.logo ? look.logo.transformation.height * 0.75 + 6 : 0) + (look.kopf ? 14 : 0) : 0);
  return {
    info: {title, creator: 'MyAI', producer: 'MyAI'},
    pageSize: 'A4',
    pageMargins: [40, top, 40, look?.fuss ? 64 : 50],
    ...(lines.length ? {header: () => ({margin: [40, 24, 40, 0], stack: lines})} : {}),
    footer: (page, count) => ({
      margin: [40, 18, 40, 0],
      stack: [
        ...(look?.fuss ? [{text: look.fuss, alignment: 'center', fontSize: 9, color: GREY, margin: [0, 0, 0, 2]}] : []),
        {text: `Seite ${page} von ${count}`, alignment: 'center', fontSize: 8, color: GREY},
      ],
    }),
    // Eine Überschrift steht nie allein am Ende einer Seite.
    pageBreakBefore: (node, near) => node.headlineLevel === 1 && near.getFollowingNodesOnPage().length === 0,
    defaultStyle: {font: 'Roboto', fontSize: 11, lineHeight: 1.2},
    images,
    content: content.length ? content : [{text: ' '}],
  };
}

/** A text PDF (A4) of a Markdown document: same blocks, same header as the Word file. */
export async function textPdfBlob(markdown, stand = {}) {
  const definition = await pdfDefinition(markdown, stand);
  await loadPdfText();
  return window.pdfMake.createPdf(definition).getBlob();
}
