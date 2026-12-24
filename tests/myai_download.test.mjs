import test from 'node:test';
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import { spawnSync } from 'node:child_process';
import { mkdtemp, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { existsSync } from 'node:fs';
import {
  dispositionName, belegFuer, documentChoices, downloadName, memoriesText, plainText, saveFile, savedText, storedFormat, wordBlob,
} from '../myai/web/js/myaiDownload.js';
import { pdfDefinition, textPdfBlob } from '../myai/web/js/myaiPdfExport.js';
import { chartMarker } from '../myai/web/js/myaiChatCharts.js';
import { ausgabeKopf } from '../myai/web/js/documentForm.js';
import { photoOriginal, photoTitle } from '../myai/web/js/photoSearch.js';

// The Python of this run: MYAI_PYTHON (tools/check_source.py sets it), else the checkout's .venv, else the one on PATH.
function pythonOfRun() {
  if (process.env.MYAI_PYTHON) return process.env.MYAI_PYTHON;
  const venv = fileURLToPath(new URL(process.platform === 'win32' ? '../.venv/Scripts/python.exe' : '../.venv/bin/python', import.meta.url));
  if (existsSync(venv)) return venv;
  return process.platform === 'win32' ? 'python' : 'python3';
}

// A real 1×1 PNG: the logo of the tests (the page scales a logo to its box before it goes into Word and PDF).
const LOGO = {
  data: Uint8Array.from(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg==', 'base64')),
  transformation: { width: 90, height: 30 },
};
const LOOK = { kopf: 'Café am Markt', fuss: 'Markt 1 · Hamburg', schrift: 'Arial', logo: LOGO };

async function loadDocxBrowser(withCharts = true) {
  const browser = { Blob, TextEncoder, TextDecoder, Buffer, setTimeout, clearTimeout, queueMicrotask };
  browser.window = browser;
  browser.globalThis = browser;
  vm.runInNewContext(await readFile(new URL('../myai/web/lib/docx.umd.min.js', import.meta.url), 'utf8'), browser);
  if (withCharts) {
    vm.runInNewContext(await readFile(new URL('../myai/web/lib/docx.charts.umd.js', import.meta.url), 'utf8'), browser);
  }
  return browser;
}

test('Word export keeps editable tables, empty and uneven cells, formatting and absolute links', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadDocxBrowser(true);
    const blob = await wordBlob([
      '# Liste',
      '![Extern](https://example.test/a.png)',
      '![Fremd](/api/upload/../admin)',
      '![Links](//example.test/a.png)',
      '',
      '| Name | Menge | Notiz |',
      '| --- | --- | --- |',
      '| **Äpfel** | 0 | A \\| B |',
      '| Birnen | *drei* | extra | überzählig |',
      '',
      '`[Beispiel](https://example.test/inline)`',
      '```text', 'https://example.test/code', '```',
      '[**Wichtig**](https://example.test/a_(b)) und [intern](#ziel)',
      '[Unsicher](javascript:alert) [Ungültig](https:fehlt) [privat](https://name@example.test)',
      '[Besuch](https://example.test/a?x=1&y=2) und https://example.test/blank.',
    ].join('\n'));
    await assert.rejects(wordBlob('![Bild](/api/upload/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)'), /Bild/);
    const inspect = spawnSync(pythonOfRun(), ['-c', [
      'import base64, io, sys, zipfile',
      'from xml.etree import ElementTree as ET',
      'z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))',
      'doc = ET.fromstring(z.read("word/document.xml"))',
      'ns = {"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main", "r":"http://schemas.openxmlformats.org/officeDocument/2006/relationships"}',
      'tables = doc.findall(".//w:tbl", ns)',
      'assert len(tables) == 1, len(tables)',
      'rows = tables[0].findall("./w:tr", ns)',
      'assert len(rows) == 3, len(rows)',
      'cells = [["".join(t.text or "" for t in c.findall(".//w:t", ns)) for c in r.findall("./w:tc", ns)] for r in rows]',
      'assert cells == [["Name","Menge","Notiz",""],["Äpfel","0","A | B",""],["Birnen","drei","extra","überzählig"]], cells',
      'assert doc.find(".//w:pStyle[@w:val=\'Heading1\']", ns) is not None',
      'assert doc.find(".//w:b", ns) is not None and doc.find(".//w:i", ns) is not None',
      'links = [x.attrib.get("{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id") for x in doc.findall(".//w:hyperlink", ns)]',
      'assert rows[0].find("./w:trPr/w:tblHeader", ns) is not None',
      'assert doc.find(".//w:hyperlink/w:r/w:rPr/w:b", ns) is not None',
      'assert "Wichtig" in [t.text for t in doc.findall(".//w:hyperlink//w:t", ns)]',
      'assert len(links) == 3, links',
      'rels = ET.fromstring(z.read("word/_rels/document.xml.rels"))',
      'targets = [e.attrib.get("Target") for e in rels if e.attrib.get("Id") in links]',
      'assert targets == ["https://example.test/a_(b)", "https://example.test/a?x=1&y=2", "https://example.test/blank"], targets',
    ].join('\n')], { input: Buffer.from(await blob.arrayBuffer()).toString('base64'), encoding: 'utf8' });
    assert.equal(inspect.status, 0, inspect.stderr || inspect.stdout);
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('Word: Dokumente mit dem gemeinsamen Aufbau tragen Fassung, Datum und „Vorläufig“ in der Kopfzeile', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadDocxBrowser(false);
    const inspect = async (blob, wanted) => {
      const result = spawnSync(pythonOfRun(), ['-c', [
        'import base64, io, sys, zipfile, re',
        'z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))',
        'heads = sorted(n for n in z.namelist() if re.match(r"word/header\\d*\\.xml$", n))',
        'text = " | ".join("".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", p)) for n in heads for p in z.read(n).decode("utf8").split("</w:p>") if "<w:t" in p)',
        'body = z.read("word/document.xml").decode("utf8")',
        'print(repr([len(heads), text, "headerReference" in body]))',
      ].join('\n')], { input: Buffer.from(await blob.arrayBuffer()).toString('base64'), encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr);
      assert.equal(result.stdout.trim(), wanted);
    };
    const offen = ['# Plan Café', '', 'Art: Plan · 14.12.2026 · Aufwand: Stunden und Euro', '', '## Annahmen', '', '- [ ] Die Gäste bleiben', '- [ ] Der Einkauf kostet 400 € mehr', ''].join('\n');
    await inspect(await wordBlob(offen, true, { fassung: 7, datum: '2026-12-15T10:00:00Z' }),
      `[1, 'Fassung 7 · 15.12.2026 | Vorläufig: 2 Annahmen offen', True]`);
    const fertig = offen.replace(/\[ \]/g, '[x]');
    await inspect(await wordBlob(fertig, true, { fassung: 8, datum: '2026-12-15T10:00:00Z' }), `[1, 'Fassung 8 · 15.12.2026', True]`);
    // Hinweise aus Daten (ein Widerspruch im zitierten Feld) machen es ebenfalls vorläufig; ohne Daten bleibt es beim Text.
    const quelle = '[Quelle: lindner\\.example · abgerufen 12\\.12\\.2026](https://lindner.example/karte)';
    const belegt = ['# Analyse Café', '', 'Art: Analyse · 14.12.2026 · Aufwand: keiner', '', '## Aussagen', '', 'Café Lindner: 9,50 €.', '', quelle, ''].join('\n');
    const daten = { projekt: 'p1', heute: new Date(2026, 11, 15), ansichten: {}, vergleich: { anbieter: [], spalten: [], felder: [
      { a: 'a-lindn', s: 's-fruhs', k: 'offen', g: 'widerspruch', von: 'chat', url: 'https://lindner.example/karte', alt: [{ w: '9,50 €' }, { w: '8,90 €' }] }] } };
    await inspect(await wordBlob(belegt, true, { fassung: 2, datum: '2026-12-15T10:00:00Z' }), `[1, 'Fassung 2 · 15.12.2026', True]`);
    await inspect(await wordBlob(belegt, true, { fassung: 2, datum: '2026-12-15T10:00:00Z', daten }),
      `[1, 'Fassung 2 · 15.12.2026 | Vorläufig: 1 Hinweis zu prüfen', True]`);
    await inspect(await wordBlob('# Einkauf\n\nBrot', true, { fassung: 3 }), '[0, \'\', False]');
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('Word: Logo, Kopfzeile und Fußzeile des Projekts, Seitenzahl, Schrift; ohne Aussehen bleibt alles wie vorher', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadDocxBrowser(false);
    const inspect = async (blob, program) => {
      const result = spawnSync(pythonOfRun(), ['-c', [
        'import base64, io, sys, zipfile, re',
        'z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))',
        ...String.raw`def texts(pattern):
    return [" ".join(re.findall(r"<w:t[^>]*>([^<]*)</w:t>", z.read(n).decode("utf8"))) for n in sorted(z.namelist()) if re.fullmatch(pattern, n)]
def rels(pattern):
    return [re.findall(r'Target="(media/[^"]+)"', z.read(n).decode("utf8")) for n in sorted(z.namelist()) if re.fullmatch(pattern, n)]`.split('\n'),
        program,
      ].join('\n')], { input: Buffer.from(await blob.arrayBuffer()).toString('base64'), encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr || result.stdout);
    };
    const plain = '# Einkauf\n\nBrot';
    await inspect(await wordBlob(plain, true, { gestaltung: LOOK }), [
      'heads = texts(r"word/header\\d*\\.xml")',
      'assert heads == ["Café am Markt"], heads',
      'assert [len(r) for r in rels(r"word/_rels/header\\d*\\.xml\\.rels")] == [1]',
      'foot = z.read("word/footer1.xml").decode("utf8")',
      'assert "Markt 1 · Hamburg" in foot and "PAGE" in foot and "NUMPAGES" in foot and "Seite " in foot and " von " in foot, foot',
      'styles = z.read("word/styles.xml").decode("utf8")',
      'assert re.search(r\'<w:docDefaults>.*<w:rFonts[^>]*w:ascii="Arial"\', styles, re.S), styles[:600]',
      'body = z.read("word/document.xml").decode("utf8")',
      'assert "headerReference" in body and "footerReference" in body',
    ].join('\n'));
    // Mit dem gemeinsamen Aufbau steht die Fassung unter Logo und Kopfzeile.
    const offen = ['# Plan Café', '', 'Art: Plan · 14.12.2026 · Aufwand: Stunden und Euro', '', '## Annahmen', '', '- [ ] Die Gäste bleiben', ''].join('\n');
    await inspect(await wordBlob(offen, true, { fassung: 7, datum: '2026-12-15T10:00:00Z', gestaltung: LOOK }), [
      'assert texts(r"word/header\\d*\\.xml") == ["Café am Markt Fassung 7 · 15.12.2026 Vorläufig: 1 Annahme offen"], texts(r"word/header\\d*\\.xml")',
    ].join('\n'));
    // Nur eine Schrift: keine Kopfzeile, aber die Seitenzahl unten; kein Logo: kein Bild.
    await inspect(await wordBlob(plain, true, { gestaltung: { kopf: '', fuss: '', schrift: 'Verdana', logo: null } }), [
      'assert texts(r"word/header\\d*\\.xml") == [] and "Verdana" in z.read("word/styles.xml").decode("utf8")',
      'assert not [n for n in z.namelist() if n.startswith("word/media/")]',
      'assert "NUMPAGES" in z.read("word/footer1.xml").decode("utf8")',
    ].join('\n'));
    // Ohne Aussehen: weder Kopf noch Fuß noch eigene Schrift.
    await inspect(await wordBlob(plain, true, {}), [
      'assert not [n for n in z.namelist() if re.search(r"header|footer", n)] and "Arial" not in z.read("word/styles.xml").decode("utf8")',
    ].join('\n'));
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

async function loadPdfBrowser() {
  const browser = await loadDocxBrowser(false);
  browser.navigator = { userAgent: 'node' };
  browser.document = { createElement: () => ({}) };
  browser.atob = atob;
  browser.btoa = btoa;
  browser.URL = URL;
  for (const name of ['pdfmake.min.js', 'pdfmake.vfs_fonts.js']) {
    vm.runInNewContext(await readFile(new URL(`../myai/web/lib/${name}`, import.meta.url), 'utf8'), browser);
  }
  return browser;
}

// Word and PDF of one document: the same words in the same order, the same links, the same header (Paket 28).
test('PDF: derselbe Text, dieselben Links und dieselbe Kopfzeile wie Word; Tabellenkopf auf jeder Seite', async () => {
  const previousWindow = globalThis.window;
  try {
    const browser = await loadPdfBrowser();
    globalThis.window = browser;
    const rows = Array.from({ length: 70 }, (_, i) => `| Café Nr. ${i + 1} äöüß | ${(i * 1.5 + 3).toFixed(2).replace('.', ',')} € | [Quelle ${i + 1}](https://example.test/q/${i + 1}?a=1&b=2) |`);
    const text = [
      '# Plan Café', '', 'Art: Plan · 14.12.2026 · Aufwand: Stunden und Euro', '',
      'Die **Gäste** bleiben, siehe [Studie](https://example.test/studie) für 400 € mehr.', '',
      '## Aussagen', '', '- Erstens äöü', '- Zweitens mit [Link](https://example.test/zwei)', '',
      '> Zitat über Preise', '', '| Café | Preis | Beleg |', '| --- | --- | --- |', ...rows, '',
      '## Annahmen', '', '- [ ] Die Gäste bleiben', '- [ ] Der Einkauf kostet 400 € mehr', '',
      'Letzte Zeile ganz.',
    ].join('\n');
    const stand = { fassung: 7, datum: '2026-12-15T10:00:00Z' };
    const word = Buffer.from(await (await wordBlob(text, true, stand)).arrayBuffer());
    const pdf = Buffer.from(await (await textPdfBlob(text, stand)).arrayBuffer());
    assert.equal(pdf.subarray(0, 5).toString(), '%PDF-');
    const dir = await mkdtemp(join(tmpdir(), 'myai-pdf-'));
    try {
      await writeFile(join(dir, 'a.docx'), word);
      await writeFile(join(dir, 'a.pdf'), pdf);
      const python = pythonOfRun();
      const tool = fileURLToPath(new URL('../tools/word_pdf_same.py', import.meta.url));
      const result = spawnSync(python, ['-I', tool, join(dir, 'a.docx'), join(dir, 'a.pdf'), 'Fassung 7 · 15.12.2026', 'Vorläufig: 2 Annahmen offen'], { encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr);
      assert.match(result.stdout, /^ok pages=[3-9] words=\d+ links=72 images=0 head_repeats=\[1, 2/);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('PDF: Pfeile stehen als Zeichen der Schrift, nicht als Kästchen; Spalten sind so breit wie ihr Inhalt', async () => {
  const definition = await pdfDefinition('Unter Beispiel → Datenquellen ← zurück\n\n| Seite | Zu tun |\n| --- | --- |\n| /a | Kurzbeschreibung der Seite schreiben und die Hauptüberschrift ergänzen |', {});
  const text = JSON.stringify(definition.content);
  assert.ok(!/[→←]/u.test(text) && text.includes('Beispiel › Datenquellen ‹ zurück'));
  const tabelle = definition.content.find(teil => teil.table);
  const [schmal, breit] = tabelle.table.widths;
  assert.ok(schmal < breit / 2, `die kurze Spalte ist schmal (${schmal} gegen ${breit})`);
  assert.ok(schmal + breit <= 515);
});

test('PDF: eine Überschrift steht nie allein am Ende einer Seite', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadPdfBrowser();
    await textPdfBlob('x');
    let allein = 0;
    for (let zeilen = 30; zeilen < 42; zeilen++) {
      const definition = await pdfDefinition(`${Array.from({ length: zeilen }, (_, i) => `Zeile ${i + 1}`).join('\n\n')}\n\n## So wurde geprüft\n\nLetzter Satz.`, {});
      const regel = definition.pageBreakBefore;
      definition.pageBreakBefore = (node, near) => {
        const umbruch = regel(node, near);
        if (node.headlineLevel && !near.getFollowingNodesOnPage().length) { allein += 1; assert.equal(umbruch, true, `${zeilen} Zeilen`); }
        return umbruch;
      };
      await globalThis.window.pdfMake.createPdf(definition).getBlob();
    }
    assert.ok(allein > 0, 'mindestens einmal wäre die Überschrift allein geblieben');
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('PDF: Kopfzeile aus derselben Funktion wie Word; Dokumente ohne Aufbau haben keine; Bilder und Tabellen wie in Word', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadPdfBrowser();
    const offen = ['# Plan Café', '', 'Art: Plan · 14.12.2026 · Aufwand: Stunden und Euro', '', '## Annahmen', '', '- [ ] Annahme', ''].join('\n');
    const mit = await pdfDefinition(offen, { fassung: 7, datum: '2026-12-15T10:00:00Z' });
    const kopf = ausgabeKopf(offen, { fassung: 7, datum: '2026-12-15T10:00:00Z' });
    const lines = mit.header().stack.map(line => line.text);
    assert.deepEqual(lines, [kopf.fassung, kopf.vorlaeufig]);
    const ohne = await pdfDefinition('# Einkauf\n\nBrot', { fassung: 3 });
    assert.equal(ohne.header, undefined);
    assert.equal(ohne.info.title, 'Einkauf');
    assert.equal((await pdfDefinition('x', { title: 'Mein Titel' })).info.title, 'Mein Titel');
    // Wider than Word allows: the same limit, the same message.
    const wide = `|${' a |'.repeat(64)}\n|${' - |'.repeat(64)}\n`;
    await assert.rejects(pdfDefinition(wide), /Tabelle ist zu groß für den PDF-Export/);
    await assert.rejects(wordBlob(wide), /Tabelle ist zu groß für den Word-Export/);
    // A picture that cannot be read stops the file, as for Word.
    await assert.rejects(pdfDefinition('![Bild](/api/upload/aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa.png)'), /Bild/);
    // Not a chart picture and not an own address: stays text, no network access.
    const frei = await pdfDefinition('![Extern](https://example.test/a.png)');
    assert.deepEqual(frei.images, {});
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('PDF: Logo und Kopfzeile oben, Fußzeile und Seitenzahl unten; Word und PDF sagen dasselbe', async () => {
  const previousWindow = globalThis.window;
  try {
    globalThis.window = await loadPdfBrowser();
    const offen = ['# Plan Café', '', 'Art: Plan · 14.12.2026 · Aufwand: Stunden und Euro', '', '## Annahmen', '', '- [ ] Annahme', ''].join('\n');
    const stand = { fassung: 7, datum: '2026-12-15T10:00:00Z', gestaltung: LOOK };
    const definition = await pdfDefinition(offen, stand);
    const head = definition.header().stack;
    assert.deepEqual(head.map(line => line.image || line.text), ['logo', 'Café am Markt', 'Fassung 7 · 15.12.2026', 'Vorläufig: 1 Annahme offen']);
    assert.deepEqual([head[0].width, head[0].height], [67.5, 22.5], 'das Logo in Punkten');
    assert.ok(definition.images.logo.startsWith('data:image/png;base64,'));
    const room = definition.pageMargins[1];
    assert.ok(room > 58 + 22 + 6 && room < 140, room);
    assert.deepEqual(definition.footer(2, 5).stack.map(line => line.text), ['Markt 1 · Hamburg', 'Seite 2 von 5']);
    assert.equal(definition.pageMargins[3], 64);
    // Ohne Fuß: nur die Seitenzahl; ohne Logo und Kopf: die Seite behält ihren Rand; ohne Aussehen nichts davon.
    const schlicht = await pdfDefinition('# Einkauf\n\nBrot', { gestaltung: { kopf: '', fuss: '', schrift: '', logo: null } });
    assert.equal(schlicht.header, undefined);
    assert.deepEqual(schlicht.footer(1, 1).stack.map(line => line.text), ['Seite 1 von 1']);
    assert.deepEqual(schlicht.pageMargins, [40, 40, 40, 50]);
    const ohne = await pdfDefinition('# Einkauf\n\nBrot', {});
    assert.equal(ohne.images.logo, undefined);
    assert.deepEqual(ohne.footer(1, 1).stack.map(line => line.text), ['Seite 1 von 1']);
    // Ein ganzes PDF mit Logo; Word dazu: dieselben Wörter, Kopf und Fuß auf jeder Seite, das Logo in beiden.
    globalThis.window.document = { createElement: () => ({}) };
    const lang = Array.from({ length: 90 }, (_, i) => `Zeile ${i + 1} Café`).join('\n\n');
    const text = `${offen}\n${lang}\n`;
    const word = Buffer.from(await (await wordBlob(text, true, stand)).arrayBuffer());
    const pdf = Buffer.from(await (await textPdfBlob(text, stand)).arrayBuffer());
    const dir = await mkdtemp(join(tmpdir(), 'myai-look-'));
    try {
      await writeFile(join(dir, 'a.docx'), word);
      await writeFile(join(dir, 'a.pdf'), pdf);
      const python = pythonOfRun();
      const tool = fileURLToPath(new URL('../tools/word_pdf_same.py', import.meta.url));
      const result = spawnSync(python, ['-I', tool, join(dir, 'a.docx'), join(dir, 'a.pdf'), 'Café am Markt', 'Fassung 7 · 15.12.2026', 'Vorläufig: 1 Annahme offen', 'Markt 1 · Hamburg'], { encoding: 'utf8' });
      assert.equal(result.status, 0, result.stderr || result.stdout);
      assert.match(result.stdout, /^ok pages=[2-9] words=\d+ links=0 images=\d+ /);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  } finally {
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('one message says where the file went', () => {
  assert.equal(savedText('Einkaufsliste Sommerfest.docx'), '„Einkaufsliste Sommerfest.docx“ liegt in deinem Download-Ordner.');
  assert.equal(savedText(['a.txt', 'b.txt', 'c.txt']), '3 Dateien liegen in deinem Download-Ordner.');
});

test('a file name keeps umlauts and spaces, only what Windows forbids goes', () => {
  assert.equal(downloadName('Brief an Vermieter – Käse & Öl'), 'Brief an Vermieter – Käse & Öl');
  assert.equal(downloadName('Rechnung: 3/2026?'), 'Rechnung_ 3_2026');
  // N1 b: a replaced sign at the end or twice in a row leaves no „_“; a long name keeps its ending.
  assert.equal(`${downloadName('Und in Berlin?')}.pdf`, 'Und in Berlin.pdf');
  assert.equal(downloadName('Und in Berlin?.pdf'), 'Und in Berlin.pdf');
  assert.equal(downloadName('A // B?.txt'), 'A _ B.txt');
  const long = downloadName(`${'Ä'.repeat(200)}.docx`);
  assert.equal([...long].length, 150);
  assert.ok(long.endsWith('Ä.docx'));
  const smiles = downloadName(`${'😀'.repeat(200)}.pdf`);
  assert.equal([...smiles].length, 150);
  assert.ok(smiles.endsWith('😀.pdf'), 'counted in characters, not halves of one');
  assert.equal(downloadName('?.pdf'), 'Datei.pdf');
  assert.equal(downloadName('  ..‮gpj.exe  '), 'gpj.exe');
  assert.equal(downloadName('', 'Dokument'), 'Dokument');
  assert.equal(dispositionName("attachment; filename*=UTF-8''R%C3%BCckmeldung%20Sommerfest.pdf"), 'Rückmeldung Sommerfest.pdf');
  assert.equal(dispositionName('attachment; filename="Literatur Kürbis.ris"'), 'Literatur Kürbis.ris');
  // Herunterladen (14c): so benennt MyAI Excel und CSV einer Antwort (quote(name, safe='') in der Route).
  assert.equal(dispositionName("attachment; filename*=UTF-8''Umsatz%20%C2%B7%20K%C3%B6%20%E2%80%93%20Stand%202026-12-14%2014-02.xlsx"),
    'Umsatz · Kö – Stand 2026-12-14 14-02.xlsx');
  assert.equal(dispositionName('inline'), '');
});

test('Text is readable: no Markdown signs and no myai_chart markers', () => {
  const chart = {
    title: 'Umsatz', category: 'Monat', unit: 'Euro', operation: 'sum',
    file: 'Kasse.csv', sheet: null, rows: 2,
    points: [{ label: 'Jan', value: 10 }, { label: 'Feb', value: 20 }],
  };
  const md = [
    '# Einkauf',
    '',
    'Brot, **Käse** und *Trauben*.',
    '',
    '* Saft',
    '* [Rezept](https://example.org/r)',
    '',
    '![Foto vom Tisch](/api/upload/1)',
    '',
    chartMarker(chart),
    '',
    '<!-- normaler Hinweis -->',
    '',
    '<!-- myai_chart {"ungueltig":1} -->',
  ].join('\n');
  assert.equal(plainText(md),
    'Einkauf\n\nBrot, Käse und Trauben.\n\n- Saft\n- Rezept (https://example.org/r)\n\n'
    + '[Bild: Foto vom Tisch]\n\n<!-- normaler Hinweis -->\n\n<!-- myai_chart {"ungueltig":1} -->\n');
});

test('Word export replaces paired chart image with editable ChartRun without fetching image and formats lists, quotes, hr, code', async () => {
  const previousWindow = globalThis.window;
  const realFetch = globalThis.fetch;
  const fetches = [];
  globalThis.fetch = async url => {
    fetches.push(url);
    throw new Error(`unexpected fetch: ${url}`);
  };
  try {
    globalThis.window = await loadDocxBrowser(true);
    const chart = {
      title: 'Tagesumsatz', category: 'Stunde', unit: 'Euro', operation: 'sum',
      file: 'Kasse.csv', sheet: 'Umsatz', rows: 4,
      points: [{ label: '9 Uhr', value: 120 }, { label: '10 Uhr', value: 0 }],
    };
    const negChart = {
      title: 'Korrekturen', category: 'Grund', unit: 'Euro', operation: 'sum',
      file: 'Kasse.csv', sheet: null, rows: 2,
      points: [{ label: 'Storno', value: -15 }],
    };
    const md = [
      '# Kapitel 1',
      '## Abschnitt 1.1',
      '###### Kleinste Überschrift',
      '',
      'Inline `befehl()` in Text.',
      '',
      '- Punkt A',
      '  1. Unterpunkt 1',
      '  2. Unterpunkt 2',
      '- [ ] Offen',
      '- [x] Erledigt',
      '',
      '1. Eins',
      '2. Zwei',
      '',
      'Pause zwischen den Listen.',
      '',
      '3. Drei nach Pause',
      '4. Vier',
      '',
      '> Ein wichtiges Zitat',
      '',
      '---',
      '',
      '### Tagesumsatz',
      '',
      'Euro je Stunde',
      '',
      '![Grafik](/api/upload/chart_image_001.png)',
      '',
      'Zwischennotiz unter der Grafik.',
      '',
      chartMarker(chart, '/api/upload/chart_image_001.png'),
      '',
      'Kasse.csv · Umsatz · 4 Datenzeilen',
      '',
      chartMarker(negChart),
      '',
      chartMarker({...chart, title:'Gelöschte Grafik'}, '/api/upload/deleted_chart.png'),
    ].join('\n');
    const blob = await wordBlob(md);
    assert.deepEqual(fetches, []);

    const inspect = spawnSync(pythonOfRun(), ['-c', [
      'import base64, io, sys, zipfile',
      'from xml.etree import ElementTree as ET',
      'z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))',
      'names = z.namelist()',
      'assert sorted(n for n in names if n.startswith("word/charts/chart") and n.endswith(".xml")) == ["word/charts/chart1.xml", "word/charts/chart2.xml"], names',
      'assert len([n for n in names if n.startswith("word/embeddings/") and n.endswith(".xlsx")]) == 2',
      'assert not any(n.startswith("word/media/") for n in names), names',
      'doc = ET.fromstring(z.read("word/document.xml"))',
      'ns = {"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main", "c":"http://schemas.openxmlformats.org/drawingml/2006/chart"}',
      'assert doc.find(".//w:pStyle[@w:val=\'Heading1\']", ns) is not None',
      'assert doc.find(".//w:pStyle[@w:val=\'Heading2\']", ns) is not None',
      'assert doc.find(".//w:pStyle[@w:val=\'Heading6\']", ns) is not None',
      'assert doc.find(".//w:rFonts[@w:ascii=\'Courier New\']", ns) is not None',
      'assert len(doc.findall(".//w:numPr", ns)) == 9',
      'num = ET.fromstring(z.read("word/numbering.xml"))',
      'assert any(el.attrib.get("{http://schemas.openxmlformats.org/wordprocessingml/2006/main}val") == "3" for el in num.findall(".//w:start", ns))',
      'assert len(doc.findall(".//c:chart", ns)) == 2',
      'texts = ["".join(t.text or "" for t in p.findall(".//w:t", ns)) for p in doc.findall(".//w:p", ns)]',
      'assert any(t == "[ ] Offen" for t in texts) and any(t == "[x] Erledigt" for t in texts), texts',
      'assert any("Zitat" in t for t in texts) and any("Zwischennotiz" in t for t in texts)',
      'assert doc.find(".//w:pPr/w:pBdr/w:left", ns) is not None',
      'assert doc.find(".//w:pPr/w:ind[@w:left=\'720\']", ns) is not None',
      'assert doc.find(".//w:pPr/w:pBdr/w:bottom", ns) is not None',
      'c1 = ET.fromstring(z.read("word/charts/chart1.xml"))',
      'assert c1.find(".//c:valAx/c:scaling/c:min", ns).attrib["val"] == "0"',
      'assert c1.find(".//c:catAx/c:scaling/c:orientation", ns).attrib["val"] == "maxMin"',
      'assert c1.find(".//c:catAx/c:crosses", ns).attrib["val"] == "autoZero"',
      'assert c1.find(".//c:valAx/c:crosses", ns).attrib["val"] == "max"',
      'c2 = ET.fromstring(z.read("word/charts/chart2.xml"))',
      'assert c2.find(".//c:valAx/c:scaling/c:max", ns).attrib["val"] == "0"',
      'assert c2.find(".//c:valAx/c:scaling/c:min", ns) is None',
    ].join('\n')], { input: Buffer.from(await blob.arrayBuffer()).toString('base64'), encoding: 'utf8' });
    assert.equal(inspect.status, 0, inspect.stderr || inspect.stdout);
  } finally {
    globalThis.fetch = realFetch;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('Word export scales to 30 pages with 15 editable charts, lists, quotes, tables and links', async () => {
  const previousWindow = globalThis.window;
  const realFetch = globalThis.fetch;
  const fetches = [];
  globalThis.fetch = async url => {
    fetches.push(url);
    throw new Error(`unexpected fetch: ${url}`);
  };
  try {
    globalThis.window = await loadDocxBrowser(true);
    const sections = ['# Jahresbericht'];
    const para = 'Dies ist ein ausführlicher Absatz mit prüfbaren Kennzahlen, Beobachtungen und Hinweisen zur Entwicklung im gesamten Zeitraum. '.repeat(6);
    for (let i = 1; i <= 15; i++) {
      const chart = {
        title: `Bereich ${i}`,
        category: `Kategorie ${i}`,
        unit: 'Stück',
        operation: 'sum',
        file: `daten_${i}.csv`,
        sheet: null,
        rows: 5,
        points: [
          { label: `Kat-${i}-A`, value: i * 10 },
          { label: `Kat-${i}-B`, value: i * 25 + 5 },
          { label: `Kat-${i}-C`, value: 0 },
        ],
      };
      sections.push(
        `## Abschnitt ${i}`,
        para,
        para,
        `- Punkt ${i}.1 mit \`code_${i}()\``,
        `- [x] Aufgabe ${i} erledigt`,
        `1. Schritt ${i}.A`,
        `2. Schritt ${i}.B`,
        `> Zitat zu Bereich ${i}: ${para.slice(0, 120)}`,
        '| Kennzahl | Wert |\n| --- | --- |\n' + `| Bereich ${i} | ${i * 10} |`,
        `Siehe [Bericht ${i}](https://example.test/bericht/${i}).`,
        '---',
        `### ${chart.title}`,
        `${chart.unit} je ${chart.category}`,
        `![Grafik](/api/upload/chart_scale_${i}.png)`,
        chartMarker(chart, `/api/upload/chart_scale_${i}.png`),
        `${chart.file} · 5 Datenzeilen`,
      );
    }
    const blob = await wordBlob(sections.join('\n\n'));
    assert.deepEqual(fetches, []);

    const inspect = spawnSync(pythonOfRun(), ['-c', [
      'import base64, io, sys, zipfile',
      'from xml.etree import ElementTree as ET',
      'z = zipfile.ZipFile(io.BytesIO(base64.b64decode(sys.stdin.read())))',
      'names = z.namelist()',
      'charts = sorted(n for n in names if n.startswith("word/charts/chart") and n.endswith(".xml"))',
      'sheets = sorted(n for n in names if n.startswith("word/embeddings/Microsoft_Excel_Worksheet") and n.endswith(".xlsx"))',
      'assert len(charts) == 15, charts',
      'assert len(sheets) == 15, sheets',
      'assert not any(n.startswith("word/media/") for n in names)',
      'ns = {"w":"http://schemas.openxmlformats.org/wordprocessingml/2006/main", "c":"http://schemas.openxmlformats.org/drawingml/2006/chart", "x":"http://schemas.openxmlformats.org/spreadsheetml/2006/main"}',
      'doc = ET.fromstring(z.read("word/document.xml"))',
      'assert len(doc.findall(".//w:tbl", ns)) == 15',
      'assert len(doc.findall(".//w:hyperlink", ns)) == 15',
      'assert len(doc.findall(".//c:chart", ns)) == 15',
      'for i in range(1, 16):',
      '    c = ET.fromstring(z.read(f"word/charts/chart{i}.xml"))',
      '    assert c.find(".//c:valAx/c:scaling/c:min", ns).attrib["val"] == "0"',
      '    assert c.find(".//c:catAx/c:scaling/c:orientation", ns).attrib["val"] == "maxMin"',
      '    assert c.find(".//c:catAx/c:crosses", ns).attrib["val"] == "autoZero"',
      '    assert c.find(".//c:valAx/c:crosses", ns).attrib["val"] == "max"',
      '    cats = [v.text for v in c.findall(".//c:cat//c:v", ns)]',
      '    vals = [v.text for v in c.findall(".//c:val//c:v", ns)]',
      '    assert cats == [f"Kat-{i}-A", f"Kat-{i}-B", f"Kat-{i}-C"], cats',
      '    assert vals == [str(i * 10), str(i * 25 + 5), "0"], vals',
      '    with zipfile.ZipFile(io.BytesIO(z.read(f"word/embeddings/Microsoft_Excel_Worksheet{i}.xlsx"))) as xz:',
      '        sst = ET.fromstring(xz.read("xl/sharedStrings.xml"))',
      '        strings = ["".join(t.text or "" for t in si.findall(".//x:t", ns)) for si in sst.findall(".//x:si", ns)]',
      '        assert f"Kat-{i}-A" in strings and f"Kat-{i}-B" in strings and f"Kat-{i}-C" in strings, strings',
      '        sheet = ET.fromstring(xz.read("xl/worksheets/sheet1.xml"))',
      '        nums = [c_el.find("x:v", ns).text for c_el in sheet.findall(".//x:c", ns) if c_el.attrib.get("t") != "s" and c_el.find("x:v", ns) is not None]',
      '        assert nums == [str(i * 10), str(i * 25 + 5), "0"], nums',
    ].join('\n')], { input: Buffer.from(await blob.arrayBuffer()).toString('base64'), encoding: 'utf8' });
    assert.equal(inspect.status, 0, inspect.stderr || inspect.stdout);
  } finally {
    globalThis.fetch = realFetch;
    if (previousWindow === undefined) delete globalThis.window;
    else globalThis.window = previousWindow;
  }
});

test('a document offers Word, PDF, Text; its stored format under „Weitere Formate“', () => {
  const read = () => ({ title: 'x', content: '', language: 'markdown' });
  const written = documentChoices(read, 'markdown');
  assert.deepEqual(written.choices.map(choice => choice.label), ['Word', 'PDF', 'Text']);
  assert.deepEqual(written.more.map(choice => choice.label), ['Markdown (.md)']);
  assert.deepEqual(documentChoices(read, 'python').more.map(choice => choice.label), ['Python (.py)']);
  assert.deepEqual(storedFormat('csv'), ['.csv', 'Tabelle']);
  assert.deepEqual(storedFormat(undefined), ['.md', 'Markdown']);
});

test('the memories read as a list per kind', () => {
  const labels = { fact: 'Fakt', identity: 'Über mich' };
  const at = Date.UTC(2026, 11, 7, 12) / 1000;
  const text = memoriesText([
    { text: 'Ich trinke morgens gern Tee.', category: 'fact', timestamp: at },
    { text: 'Meine Schwester heißt Ida.', category: 'identity', pinned: true, timestamp: at },
    { text: 'Alt\nüber zwei Zeilen', category: 'fact', superseded_by: 'x' },
    { text: '   ', category: 'fact' },
  ], labels, { name: 'Nova', now: new Date(2026, 11, 7, 14, 5) });
  assert.equal(text, 'Was Nova sich gemerkt hat\nHeruntergeladen am 07.12.2026 um 14:05\n\n'
    + 'Fakt\n- Ich trinke morgens gern Tee. (gemerkt am 07.12.2026)\n- Alt über zwei Zeilen (ersetzt)\n\n'
    + 'Über mich\n- Meine Schwester heißt Ida. (gemerkt am 07.12.2026, angeheftet)\n');
});

test('the big photo names its place in the folder and downloads the original', () => {
  const photo = { key: 'f:0b5c3d2e-1f4a-4b6c-8d7e-9f0a1b2c3d4e', name: 'Urlaub/berge_schnee-01.jpg', url: '/api/photos/file/x?size=large' };
  assert.equal(photoTitle(photo), 'Urlaub / berge_schnee-01.jpg');
  assert.deepEqual(photoOriginal(photo), { url: '/api/photos/file/0b5c3d2e-1f4a-4b6c-8d7e-9f0a1b2c3d4e/original', name: 'berge_schnee-01.jpg' });
  const gallery = { key: 'g:7', name: '', url: '/api/generated-image/bild-7.png' };
  assert.equal(photoTitle(gallery), '');
  assert.deepEqual(photoOriginal(gallery), { url: '/api/generated-image/bild-7.png', name: 'bild-7.png' });
});

test('in the Android app files go to the app in one request, without leaving the page (N1 b)', async () => {
  const navigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
  const location = Object.getOwnPropertyDescriptor(globalThis, 'location');
  const realFetch = globalThis.fetch;
  const asked = [];
  let app = 202;
  Object.defineProperty(globalThis, 'navigator', {value: {userAgent: 'Mozilla/5.0 MyAIAndroid'}, configurable: true});
  Object.defineProperty(globalThis, 'location', {value: {assign: () => asked.push('a new page')}, configurable: true});
  globalThis.fetch = async (url, options = {}) => {
    asked.push(`${options.method || 'GET'} ${url}`);
    if (url === '/api/myai/assistant/downloads') {
      const id = `${'a'.repeat(42)}${asked.length}`;
      return new Response(JSON.stringify({id, name: decodeURIComponent(options.headers['X-File-Name'])}), {status: 200});
    }
    return new Response(null, {status: app});
  };
  try {
    const told = [];
    const tell = (text, failed) => told.push([text, failed]);
    saveFile(new Blob(['1']), 'Eins.txt', {tell});
    saveFile(new Blob(['2']), 'Zwei.txt', {tell});
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.deepEqual(asked, ['POST /api/myai/assistant/downloads', 'POST /api/myai/assistant/downloads',
      `GET /myai/android/download/${'a'.repeat(42)}1.${'a'.repeat(42)}2`]);
    assert.deepEqual(told, [], 'the app says where the files went');
    // An older app does not know the way: MyAI answers 404 and the page says it did not work.
    app = 404;
    asked.length = 0;
    saveFile(new Blob(['3']), 'Drei.txt', {tell});
    await new Promise(resolve => setTimeout(resolve, 30));
    assert.deepEqual(told, [['Die Datei ließ sich nicht herunterladen.', true]]);
    assert.ok(!asked.includes('a new page'));
  } finally {
    globalThis.fetch = realFetch;
    if (navigator) Object.defineProperty(globalThis, 'navigator', navigator); else delete globalThis.navigator;
    if (location) Object.defineProperty(globalThis, 'location', location); else delete globalThis.location;
  }
});

test('vor dem Export holt MyAI die Daten für „Vorläufig“; wo das nicht geht, bleibt es beim Text', async () => {
  const text = ['# Analyse', '', 'Art: Analyse · 14.12.2026 · Aufwand: keiner', '', '## Aussagen', '', 'Preis 9,50 €.', '',
    '[Quelle: x](https://lindner.example/karte)', ''].join('\n');
  assert.equal(await belegFuer({ content: text, language: 'markdown' }, 'markdown'), null, 'ohne Vorhaben');
  assert.equal(await belegFuer({ content: text, language: 'python', projectId: 'p1' }, 'python'), null, 'kein Text');
  assert.equal(await belegFuer({ content: '# Notiz\n\nPreis 9,50 €', language: 'markdown', projectId: 'p1' }, 'markdown'), null, 'ohne den Aufbau');
  const realFetch = globalThis.fetch;
  globalThis.fetch = async () => ({ ok: false, status: 500, json: async () => ({}) });
  try {
    assert.equal(await belegFuer({ content: text, language: 'markdown', projectId: 'p1' }, 'markdown'), null, 'Liste der Vorhaben nicht lesbar');
  } finally {
    globalThis.fetch = realFetch;
  }
});

test('das Aussehen holt sich ein Dokument nur von seinem eigenen Projekt; ohne Projekt, ohne Text oder ohne Angaben bleibt es beim Text', async () => {
  const asked = [];
  const realFetch = globalThis.fetch;
  const looks = {
    a: { kopf: 'Café am Markt', fuss: 'Markt 1', schrift: 'Arial', logo: null, at: 5 },
    b: { kopf: '', fuss: '', schrift: '', logo: null, at: 0 },
    c: { kopf: '', fuss: '', schrift: '', logo: { id: 'q', upload: `${'a'.repeat(32)}.png`, name: 'Logo', mime: 'image/png' }, at: 9 },
  };
  globalThis.fetch = async url => {
    asked.push(String(url));
    const id = String(url).match(/^\/api\/projects\/([^/]+)\/look$/)?.[1];
    return looks[id] ? { ok: true, status: 200, json: async () => looks[id] } : { ok: false, status: 404, json: async () => ({}) };
  };
  try {
    const text = '# Plan\n\nBrot';
    const { gestaltungFuer } = await import('../myai/web/js/myaiDownload.js');
    assert.equal(await gestaltungFuer({ content: text, language: 'markdown' }, 'markdown'), null, 'ohne Projekt: nichts gefragt');
    assert.equal(await gestaltungFuer({ content: text, language: 'python', projectId: 'a' }, 'python'), null, 'kein Text');
    assert.deepEqual(asked, []);
    assert.deepEqual(await gestaltungFuer({ content: text, language: 'markdown', projectId: 'a' }, 'markdown'),
      { kopf: 'Café am Markt', fuss: 'Markt 1', schrift: 'Arial', logo: null });
    assert.equal(await gestaltungFuer({ content: text, language: 'markdown', projectId: 'b' }, 'markdown'), null, 'ein anderes Projekt trägt nichts davon');
    assert.equal(await gestaltungFuer({ content: text, language: 'markdown', projectId: 'fremd' }, 'markdown'), null, 'nicht lesbar: Text allein');
    assert.deepEqual(asked, ['/api/projects/a/look', '/api/projects/b/look', '/api/projects/fremd/look']);
    // Eine Logodatei, die sich nicht laden lässt: gedruckt wird ohne Logo, Kopf und Fuß bleiben.
    const missing = await gestaltungFuer({ content: text, language: 'markdown', projectId: 'c' }, 'markdown');
    assert.deepEqual(missing, { kopf: '', fuss: '', schrift: '', logo: null });
  } finally {
    globalThis.fetch = realFetch;
  }
});
