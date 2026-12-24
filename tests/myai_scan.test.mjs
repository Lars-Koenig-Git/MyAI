import test from 'node:test';
import assert from 'node:assert/strict';
import { turnPage } from '../myai/web/js/myaiScan.js';

const near = (a, b) => Object.keys(b).forEach(key => assert(Math.abs(a[key] - b[key]) < 1e-9, `${key}: ${a[key]} != ${b[key]}`));

test('a quarter turn to the right takes the kept part of the page with it', () => {
  // The top-left quarter of an upright page lies in the top-right corner after one turn to the right.
  const page = {turns: 0, crop: {x: 0, y: 0, w: 0.5, h: 0.5}};
  turnPage(page);
  assert.equal(page.turns, 1);
  near(page.crop, {x: 0.5, y: 0, w: 0.5, h: 0.5});
  // A strip along the left edge becomes a strip along the top edge.
  const strip = {turns: 0, crop: {x: 0, y: 0.1, w: 0.2, h: 0.8}};
  turnPage(strip);
  near(strip.crop, {x: 0.1, y: 0, w: 0.8, h: 0.2});
});

test('four turns bring the page and its kept part back', () => {
  const page = {turns: 0, crop: {x: 0.1, y: 0.2, w: 0.3, h: 0.4}};
  for (let i = 0; i < 4; i++) turnPage(page);
  assert.equal(page.turns, 0);
  near(page.crop, {x: 0.1, y: 0.2, w: 0.3, h: 0.4});
});
