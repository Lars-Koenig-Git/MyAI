import test from 'node:test';
import assert from 'node:assert/strict';
import { readTextUpload, titleFromFileName } from '../myai/web/js/myaiAttachmentView.js';

const answer = (chunks, status = 200) => async () => new Response(new ReadableStream({
  pull(controller) {
    const next = chunks.shift();
    if (next === undefined) controller.close();
    else controller.enqueue(new TextEncoder().encode(next));
  },
}), { status });

test('a text attachment is read whole when it is small', async () => {
  const result = await readTextUpload('/api/upload/x', { fetchImpl: answer(['Rezept: ', 'Äpfel, Zimt ', 'und Zucker.']) });
  assert.deepEqual(result, { text: 'Rezept: Äpfel, Zimt und Zucker.', cut: false });
});

test('a prepared huge attachment is cut at the limit and says so', async () => {
  let pulled = 0;
  const endless = async () => new Response(new ReadableStream({
    pull(controller) { pulled++; controller.enqueue(new Uint8Array(4096).fill(65)); },
  }));
  const result = await readTextUpload('/api/upload/x', { fetchImpl: endless, maxBytes: 10000 });
  assert.equal(result.text.length, 10000);
  assert.equal(result.cut, true);
  assert(pulled < 10, 'stops reading once the limit is reached');
});

test('broken bytes become a replacement sign, not an error', async () => {
  const bytes = async () => new Response(new Uint8Array([0x48, 0x69, 0xff, 0xfe]));
  const result = await readTextUpload('/api/upload/x', { fetchImpl: bytes });
  assert.equal(result.text, 'Hi��');
});

test('a slow or failing file gives a plain German message', async () => {
  const never = (url, { signal }) => new Promise((_, reject) => signal.addEventListener('abort', () => {
    const error = new Error('aborted'); error.name = 'AbortError'; reject(error);
  }));
  await assert.rejects(readTextUpload('/api/upload/x', { fetchImpl: never, timeout: 20 }), /lädt zu lange/);
  await assert.rejects(readTextUpload('/api/upload/x', { fetchImpl: answer([], 404) }), /ließ sich nicht laden/);
});

test('the document title is the file name without its ending', () => {
  assert.equal(titleFromFileName('Rezept_Apfelkuchen.txt'), 'Rezept_Apfelkuchen');
  assert.equal(titleFromFileName('Notizen vom 3.12.md'), 'Notizen vom 3.12');
  assert.equal(titleFromFileName('.txt'), 'Dokument');
  assert.equal(titleFromFileName(''), 'Dokument');
});

test('CSV previews keep accents, non-Latin alphabets and zero in both UTF-16 byte orders', async () => {
  const text = 'Ort;Gäste\nКиїв;0\n東京;３\nدبي;١٣\nदिल्ली;१२\n';
  const raw = Buffer.from('\uFEFF' + text, 'utf16le');
  for (const data of [raw, Buffer.from(raw).swap16()]) {
    const result = await readTextUpload('/api/upload/x', {name:'Orte.csv', fetchImpl:async () => new Response(data)});
    assert.deepEqual(result, {text, cut:false});
  }
  const csv = Uint8Array.of(0x54, 0x65, 0x65, 0x3b, 0x33, 0x20, 0x80);
  const old = await readTextUpload('/api/upload/x', {name:'Kasse.CSV', fetchImpl:async () => new Response(csv)});
  assert.equal(old.text, 'Tee;3 €');
});

test('preview limits never leave half a character or change earlier UTF-8 accents', async () => {
  for (const data of [Buffer.from('é🧪'), Buffer.from('\uFEFFé🧪', 'utf16le')]) {
    const result = await readTextUpload('/api/upload/x', {name:'Ort.csv', maxBytes:data.length - 1, fetchImpl:async () => new Response(data)});
    assert.deepEqual(result, {text:'é', cut:true});
  }
});
