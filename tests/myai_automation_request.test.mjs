import test from 'node:test';
import assert from 'node:assert/strict';

// A tiny page: just enough tree to see what the bubble ends up showing.
class Node {
  constructor(tag) { this.tag = tag; this.children = []; this.style = {}; this.textContent = ''; this.className = ''; }
  append(...items) { this.children.push(...items); }
  replaceChildren(...items) { this.children = items; }
  querySelector(selector) { return selector === '.body' ? this.bodyNode : null; }
}
globalThis.document = {createElement: tag => new Node(tag)};
const {plannedRequestParts, foldPlannedRequest} = await import('../myai/web/js/myaiPlannedRequest.js');

const TASK = 'Nur Neues: Vergleiche mit den früheren Ergebnissen. Gibt es nichts Neues, antworte nur mit „Nichts Neues.“ – genau diese zwei Wörter.';
const SAVED = `Geplanter Auftrag „Postfach zusammenfassen“ (automatisch gestartet):\nFasse mein Postfach zusammen.\n${TASK}`;

test('the saved request is split into the title and the instruction', () => {
  assert.deepEqual(plannedRequestParts(SAVED), {title: 'Postfach zusammenfassen', task: `Fasse mein Postfach zusammen.\n${TASK}`});
  assert.equal(plannedRequestParts('Wie spät ist es?'), null);
  assert.equal(plannedRequestParts('Geplanter Auftrag „X“ in der Mitte'), null);
});

test('the bubble shows the title and keeps the instruction folded under „Auftrag anzeigen“', () => {
  const wrap = new Node('div');
  wrap.bodyNode = new Node('div');
  foldPlannedRequest(wrap, SAVED);
  const [head, details] = wrap.bodyNode.children;
  assert.equal(head.textContent, 'Die Automation „Postfach zusammenfassen“ hat diesen Chat gestartet.');
  assert.equal(details.tag, 'details');
  const [summary, task] = details.children;
  assert.equal(summary.textContent, 'Auftrag anzeigen');
  assert.equal(task.textContent, `Fasse mein Postfach zusammen.\n${TASK}`);
  const plain = new Node('div');
  plain.bodyNode = new Node('div');
  foldPlannedRequest(plain, 'Hallo');
  assert.equal(plain.bodyNode.children.length, 0, 'an ordinary message stays as it is');
});
