import test from 'node:test';
import assert from 'node:assert/strict';
import {
  MAX_AREA, MAX_BYTES, imageFiles, isHeif, shrinkPlan, sniffType,
} from '../myai/web/js/myaiDocumentImages.js';

const bytes = (...parts) => Uint8Array.from(parts.flatMap(part => typeof part === 'string' ? [...part].map(c => c.charCodeAt(0)) : part));

test('the picture type is read from the content, not the name', () => {
  assert.equal(sniffType(bytes([0x89], 'PNG\r\n\x1a\n', [0, 0])), 'image/png');
  assert.equal(sniffType(bytes([0xff, 0xd8, 0xff, 0xe0])), 'image/jpeg');
  assert.equal(sniffType(bytes('GIF89a')), 'image/gif');
  assert.equal(sniffType(bytes('GIF87a')), 'image/gif');
  assert.equal(sniffType(bytes('RIFF', [1, 2, 3, 4], 'WEBPVP8 ')), 'image/webp');
  for (const other of [bytes('<svg xmlns="http://www.w3.org/2000/svg">'), bytes('<html>'), bytes('RIFF', [0, 0, 0, 0], 'WAVE'),
    bytes('GIF80a'), bytes([0xff, 0xd8]), new Uint8Array(), bytes('%PDF-1.7')]) {
    assert.equal(sniffType(other), '');
  }
  assert.equal(isHeif(bytes([0, 0, 0, 0x18], 'ftypheic')), true);
  assert.equal(isHeif(bytes([0, 0, 0, 0x18], 'ftypmif1')), true);
  assert.equal(isHeif(bytes([0, 0, 0, 0x18], 'ftypisom')), false);
});

test('big photos are made smaller, small pictures and GIFs stay as they are', () => {
  assert.equal(shrinkPlan({ type: 'image/png', size: 200_000, width: 1920, height: 1080 }), null);
  assert.equal(shrinkPlan({ type: 'image/gif', size: 9_000_000, width: 5000, height: 5000 }), null);
  const photo = shrinkPlan({ type: 'image/jpeg', size: 4_500_000, width: 4000, height: 3000 });
  assert.deepEqual(photo, { width: 2944, height: 2208, type: 'image/jpeg', quality: 0.86 });
  const upright = shrinkPlan({ type: 'image/webp', size: 1_000_000, width: 3024, height: 4032 });
  assert(Math.abs(upright.width * upright.height - MAX_AREA) < 6000 && upright.type === 'image/webp');
  // A long screenshot keeps a readable width: by area, not by its longest side.
  const long = shrinkPlan({ type: 'image/png', size: 2_000_000, width: 1080, height: 9000 });
  assert(long.width >= 850 && long.width < 1080, JSON.stringify(long));
  assert.equal(shrinkPlan({ type: 'image/png', size: 2_000_000, width: 1080, height: 6000 }), null);
  // A heavy screenshot with short sides is redrawn at the same size.
  assert.deepEqual(shrinkPlan({ type: 'image/png', size: 5_000_000, width: 1600, height: 1200 }),
    { width: 1600, height: 1200, type: 'image/png', quality: 0.86 });
  assert.equal(MAX_BYTES, 10 * 1024 * 1024);
});

test('only picture files of a paste or drop are taken', () => {
  const files = [
    { name: 'Bildschirmfoto.png', type: 'image/png' },
    { name: 'foto.JPG', type: '' },
    { name: 'brief.pdf', type: 'application/pdf' },
    { name: 'notiz.txt', type: 'text/plain' },
  ];
  assert.deepEqual(imageFiles(files).map(file => file.name), ['Bildschirmfoto.png', 'foto.JPG']);
  assert.deepEqual(imageFiles(null), []);
});
