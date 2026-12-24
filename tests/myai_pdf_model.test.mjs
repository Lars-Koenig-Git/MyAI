import test from 'node:test';
import assert from 'node:assert/strict';
import {
  drawScale, fieldTextSize, fillRequest, filledTitle, hasWork, inkBounds, isSigned, moved, newCross, newSignature, newText, photoInk, pictureSize,
  pdfSource, pdfText, resized, snapshot, startValues, stretched,
} from '../myai/web/js/myaiPdfModel.js';

const A4 = {width: 595, height: 842};
const ID = '0123456789abcdef0123456789abcdef';

test('a PDF document is known by its pointer line, and shows its text without it', () => {
  const content = `<!-- pdf_source upload_id="${ID}.pdf" -->\n# Anmeldung\n\nName: ____\nOrt: ____\n`;
  assert.equal(pdfSource(content), `${ID}.pdf`);
  assert.equal(pdfSource(`<!-- pdf_form_source upload_id="${ID}" -->\n`), ID);
  assert.equal(pdfText(content), 'Name: ____\nOrt: ____');
  for (const other of ['', null, undefined, '# Notiz', '<!-- pdf_source upload_id="../../etc/passwd" -->', `<!-- pdf_source upload_id="${ID}/x" -->x`]) {
    assert.equal(pdfSource(other), '');
  }
});

test('the filled copy gets a new name once', () => {
  assert.equal(filledTitle('Anmeldung.pdf'), 'Anmeldung ausgefüllt');
  assert.equal(filledTitle('Anmeldung ausgefüllt'), 'Anmeldung ausgefüllt');
  assert.equal(filledTitle(''), 'PDF ausgefüllt');
  assert.equal(filledTitle('Vertrag.pdf', [{type: 'text'}, {type: 'signature'}]), 'Vertrag unterschrieben');
  assert.equal(filledTitle('Vertrag ausgefüllt', [{type: 'signature'}]), 'Vertrag unterschrieben');
  assert.equal(filledTitle('Vertrag unterschrieben', [{type: 'cross'}]), 'Vertrag unterschrieben');
});

const fields = [
  {name: 'name', type: 'text', value: ''},
  {name: 'kuchen', type: 'check', value: false},
  {name: 'tag', type: 'choice', value: 'Montag'},
  {name: 'amt', type: 'text', value: 'fest', readonly: true},
];

test('start values come from the PDF; locked fields are not answered', () => {
  assert.deepEqual(startValues(fields), {name: '', kuchen: false, tag: 'Montag'});
});

test('there is work once an answer differs or a piece shows something', () => {
  const start = startValues(fields);
  assert.equal(hasWork(fields, start, []), false);
  assert.equal(hasWork(fields, {...start, kuchen: true}, []), true);
  assert.equal(hasWork(fields, start, [newText(0, {x: 50, y: 50}, 11, A4)]), false, 'an empty text is nothing');
  assert.equal(hasWork(fields, start, [{...newText(0, {x: 50, y: 50}, 11, A4), text: 'Ada'}]), true);
  assert.equal(hasWork(fields, start, [newCross(0, {x: 50, y: 50}, 12, A4)]), true);
});

test('new pieces lie where the person tapped and stay on the page', () => {
  const cross = newCross(0, {x: 100, y: 200}, 12, A4);
  assert.deepEqual([cross.x, cross.y, cross.size], [94, 194, 12]);
  const corner = newCross(0, {x: 594, y: 841}, 12, A4);
  assert.ok(corner.x + corner.size <= A4.width && corner.y + corner.size <= A4.height);
  const text = newText(1, {x: 60, y: 100}, 10, A4);
  assert.deepEqual([text.page, text.x, text.y], [1, 60, 94]);
  assert.equal(newText(0, {x: -5, y: -5}, 10, A4).y, 0);
  assert.notEqual(newText(0, {x: 1, y: 1}, 10, A4).id, newText(0, {x: 1, y: 1}, 10, A4).id);
});

test('a signature keeps its shape when laid down, moved and pulled at the corner', () => {
  const signature = newSignature(0, {x: 300, y: 600}, {image: 'data:image/png;base64,AAAA', width: 600, height: 200}, A4);
  assert.ok(Math.abs(signature.width / signature.height - 3) < 1e-9);
  assert.ok(Math.abs(signature.x + signature.width / 2 - 300) < 1e-9);
  const far = moved(signature, 5000, 5000, A4);
  assert.ok(far.x + far.width <= A4.width + 1e-9 && far.y + far.height <= A4.height + 1e-9);
  const larger = stretched(signature, 60, 0, A4);
  assert.ok(Math.abs(larger.width - signature.width - 60) < 1e-9);
  assert.ok(Math.abs(larger.width / larger.height - 3) < 1e-9);
  assert.deepEqual([larger.x, larger.y], [signature.x, signature.y]);
  assert.equal(stretched(signature, -5000, -5000, A4).width, 24);
  const most = stretched(signature, 5000, 5000, A4);
  assert.ok(most.x + most.width <= A4.width + 1e-9 && most.y + most.height <= A4.height + 1e-9);
});

test('text and crosses grow and shrink in steps within limits', () => {
  let text = {...newText(0, {x: 60, y: 100}, 11, A4), text: 'Ada'};
  assert.equal(resized(text, 1, A4).size, 12);
  for (let step = 0; step < 80; step++) text = resized(text, 1, A4);
  assert.equal(text.size, 36);
  for (let step = 0; step < 80; step++) text = resized(text, -1, A4);
  assert.equal(text.size, 6);
  const cross = newCross(0, {x: 100, y: 100}, 12, A4);
  const bigger = resized(cross, 1, A4);
  assert.deepEqual([bigger.size, bigger.x + bigger.size / 2, bigger.y + bigger.size / 2], [14, 100, 100]);
});

test('the server gets the answers and every piece that shows something', () => {
  const text = {...newText(0, {x: 60.123456, y: 100}, 11, A4), text: 'Ada Beispiel'};
  const empty = newText(0, {x: 10, y: 10}, 11, A4);
  const cross = newCross(1, {x: 100, y: 200}, 12, A4);
  const signature = newSignature(0, {x: 300, y: 600}, {image: 'data:image/png;base64,AAAA', width: 600, height: 200}, A4);
  const body = fillRequest({values: {name: 'Ada'}, items: [text, empty, cross, signature], title: 'Anmeldung.pdf', documentId: 'd1', save: true});
  assert.deepEqual(body.values, {name: 'Ada'});
  assert.equal(body.title, 'Anmeldung unterschrieben');
  assert.equal(body.document_id, 'd1');
  assert.equal(body.save, true);
  assert.deepEqual(body.added.map(piece => piece.type), ['text', 'cross', 'signature']);
  assert.deepEqual(body.added[0], {type: 'text', page: 0, x: 60.12, y: 93.4, size: 11, text: 'Ada Beispiel'});
  assert.equal(body.added[2].image, 'data:image/png;base64,AAAA');
  assert.ok(!('id' in body.added[0]));
  assert.ok(!('document_id' in fillRequest({values: {}, items: [], title: 'x', save: false})));
  assert.equal(isSigned([text, cross]), false);
  assert.equal(isSigned([text, signature]), true);
});

test('a kept step is not changed by later work', () => {
  const values = {name: 'Ada'};
  const items = [{...newText(0, {x: 60, y: 100}, 11, A4), text: 'eins'}];
  const step = snapshot(values, items);
  values.name = 'Bea';
  items[0].text = 'zwei';
  assert.deepEqual([step.values.name, step.items[0].text], ['Ada', 'eins']);
});

test('pages are drawn sharp but bounded, fields get letters that fit', () => {
  assert.equal(drawScale(595, 595, 1, 842), 1);
  assert.equal(drawScale(595, 595, 2, 842), 2);
  assert.equal(drawScale(595, 595, 8, 842), 2.5);
  const huge = drawScale(595, 5950, 3, 842);
  assert.ok(595 * 842 * huge * huge <= 8_000_000 + 1);
  assert.ok(fieldTextSize([0, 0, 200, 22], false) <= 12);
  assert.equal(fieldTextSize([0, 0, 200, 8], false), 6);
  assert.equal(fieldTextSize([0, 0, 200, 64], true), 10);
});

test('a drawn signature is cut to its ink', () => {
  const width = 20, height = 10;
  const pixels = new Uint8ClampedArray(width * height * 4);
  assert.equal(inkBounds(pixels, width, height), null);
  for (const [x, y] of [[8, 4], [11, 6]]) pixels[(y * width + x) * 4 + 3] = 255;
  assert.deepEqual(inkBounds(pixels, width, height, 1), {x: 7, y: 3, width: 6, height: 5});
  assert.deepEqual(inkBounds(pixels, width, height, 50), {x: 0, y: 0, width, height});
});

test('a photo of a signature turns its paper see-through and its ink solid', () => {
  const width = 40, height = 20;
  const pixels = new Uint8ClampedArray(width * height * 4);
  const paint = (x, y, [r, g, b]) => pixels.set([r, g, b, 255], (y * width + x) * 4);
  // Light grey paper with a little shade, a black line and one grey pencil dot.
  for (let y = 0; y < height; y++) for (let x = 0; x < width; x++) paint(x, y, x < 20 ? [205, 205, 200] : [190, 192, 188]);
  for (let x = 5; x < 35; x++) paint(x, 10, [20, 20, 25]);
  paint(30, 4, [100, 100, 100]);
  const share = photoInk(pixels, width, height, [1, 2, 3]);
  assert.equal(share, 31 / (width * height));
  const at = (x, y) => [...pixels.slice((y * width + x) * 4, (y * width + x) * 4 + 4)];
  assert.deepEqual(at(10, 10), [1, 2, 3, 255], 'the line is solid ink');
  assert.equal(at(2, 2)[3], 0, 'the paper is see-through');
  assert.equal(at(25, 2)[3], 0, 'the shaded paper too');
  const dot = at(30, 4);
  assert.ok(dot[3] > 0 && dot[3] < 255, `a lighter stroke stays, fainter: ${dot}`);
  assert.deepEqual(inkBounds(pixels, width, height, 0), {x: 5, y: 4, width: 30, height: 7});
  // A blank page has no ink; an empty picture neither.
  const blank = new Uint8ClampedArray(16).fill(255);
  assert.equal(photoInk(blank, 2, 2), 0);
  assert.equal(photoInk(new Uint8ClampedArray(0), 0, 0), 0);
});

test('the size of a picture is read from the start of its file, without unpacking it', () => {
  const bytes = list => Uint8Array.from(list);
  const png = bytes([0x89, 0x50, 0x4e, 0x47, 13, 10, 26, 10, 0, 0, 0, 13, 0x49, 0x48, 0x44, 0x52, 0, 0, 0x4e, 0x20, 0, 0, 0x4e, 0x20, 8, 6, 0, 0, 0]);
  assert.deepEqual(pictureSize(png), {width: 20000, height: 20000});
  // A JPEG with an EXIF part before its frame header (SOF2, progressive): 4000 wide, 3000 high.
  const exif = [0xff, 0xe1, 0, 8, 0x45, 0x78, 0x69, 0x66, 0, 0];
  const jpeg = bytes([0xff, 0xd8, ...exif, 0xff, 0xc2, 0, 17, 8, 0x0b, 0xb8, 0x0f, 0xa0, 3, 1, 0x22, 0, 2, 0x11, 1, 3, 0x11, 1, 0xff, 0xda]);
  assert.deepEqual(pictureSize(jpeg), {width: 4000, height: 3000});
  // A table (DHT, C4) is no frame header; the stream start (SOS) before one says nothing.
  assert.equal(pictureSize(bytes([0xff, 0xd8, 0xff, 0xc4, 0, 4, 0, 0, 0xff, 0xda, 0, 2, 0, 0, 0, 0, 0])), null);
  assert.deepEqual(pictureSize(bytes([0x47, 0x49, 0x46, 0x38, 0x39, 0x61, 0x10, 0x27, 0x20, 0x4e])), {width: 10000, height: 20000});
  const bmp = new Uint8Array(26); bmp.set([0x42, 0x4d]); new DataView(bmp.buffer).setInt32(18, 640, true); new DataView(bmp.buffer).setInt32(22, -480, true);
  assert.deepEqual(pictureSize(bmp), {width: 640, height: 480});
  const webp = new Uint8Array(30); webp.set([...'RIFF'].map(c => c.charCodeAt(0))); webp.set([...'WEBPVP8X'].map(c => c.charCodeAt(0)), 8);
  webp.set([0x3f, 0x1f, 0, 0x9f, 0x0f, 0], 24);
  assert.deepEqual(pictureSize(webp), {width: 8000, height: 4000});
  // Broken or unknown: no size, so the page asks the browser in a way that does not unpack the picture.
  assert.equal(pictureSize(bytes([0x89, 0x50, 0x4e, 0x47])), null);
  assert.equal(pictureSize(bytes([0xff, 0xd8, 0xff, 0xe1, 0xff, 0xff])), null);
  assert.equal(pictureSize(new TextEncoder().encode('kein Bild')), null);
});
