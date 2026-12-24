import test from 'node:test';
import assert from 'node:assert/strict';
import { plainSharedName, sharedSummary } from '../myai/web/js/myaiShare.js';

test('the choice says in a few words what was shared', () => {
  assert.equal(sharedSummary([{type: 'image/jpeg'}], ''), '1 Foto');
  assert.equal(sharedSummary([], 'https://example.org/artikel'), 'Link');
  assert.equal(sharedSummary([], 'Ein Absatz https://example.org'), 'Text');
  assert.equal(sharedSummary([{type: 'image/png'}, {type: 'image/webp'}, {type: 'application/pdf'}], ''), '2 Fotos und 1 PDF');
  assert.equal(sharedSummary([{type: 'image/png'}, {type: 'application/pdf'}, {type: 'application/pdf'}], 'https://x.example'),
    '1 Foto, 2 PDFs und Link');
});

test('a shared name loses folders, control and writing-direction characters', () => {
  assert.equal(plainSharedName('Rechnung\u202Efdp.exe', 0), 'Rechnungfdp.exe');
  assert.equal(plainSharedName('/sdcard/DCIM/\u2066Foto\u2069\u200F 1.jpg', 0), 'Foto 1.jpg');
  assert.equal(plainSharedName('a\u0007b\u200B.png', 2), 'ab.png');
  assert.equal(plainSharedName('\u202E\u2067', 2), 'Geteilt 3');
  assert.equal(plainSharedName(undefined, 0), 'Geteilt 1');
});
