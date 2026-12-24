import assert from 'node:assert/strict';
import test from 'node:test';
import {MAX_ANSWERS, createOpenChats} from '../myai/web/js/myaiOpenChats.js';
import {ChatRun, openAnswer} from '../myai/web/js/myaiChatRun.js';

function storage() {
  const items = new Map();
  return {getItem: key => items.get(key) ?? null, setItem: (key, value) => items.set(key, value)};
}

const names = chats => chats.list().map(chat => chats.label(chat));

test('the open chats come back after loading the page again', () => {
  const kept = storage();
  const chats = createOpenChats({storage: kept});
  chats.show(chats.open('a', 'Urlaub'));
  chats.show(chats.open('b', 'Steuer'));
  chats.show(chats.fresh());
  assert.deepEqual(names(chats), ['Urlaub', 'Steuer', 'Neuer Chat']);
  const again = createOpenChats({storage: kept});
  assert.deepEqual(again.restore(), ['a', 'b'], 'an empty new chat is not remembered');
  assert.deepEqual(names(again), ['Urlaub', 'Steuer']);
  const broken = createOpenChats({storage: {getItem: () => '{"not":"a list"}', setItem() { throw new Error('full'); }}});
  assert.deepEqual(broken.restore(), []);
  broken.show(broken.open('a'));
  assert.deepEqual(names(broken), ['Chat'], 'storage that refuses to write breaks nothing');
});

test('closing only removes the tab and names the chat shown next', () => {
  const chats = createOpenChats();
  const [a, b, c] = ['a', 'b', 'c'].map(id => chats.open(id, id.toUpperCase()));
  chats.show(b);
  assert.equal(chats.close(a), b, 'closing another chat keeps the shown one');
  assert.equal(chats.close(b), c, 'the neighbour follows');
  chats.show(c);
  assert.equal(chats.close(c), null, 'the last one makes room for a new chat');
  assert.deepEqual(names(chats), []);
  assert.equal(chats.open('a'), a, 'a closed chat opens as the same chat');
});

test('an empty new chat exists once; one that is answering stays while the next is begun', () => {
  const chats = createOpenChats();
  const first = chats.fresh();
  chats.show(first);
  assert.equal(chats.fresh(), first);
  first.run = new ChatRun(first);
  first.question = 'Erste Frage';
  const second = chats.fresh();
  assert.notEqual(second, first);
  chats.show(second);
  assert.deepEqual(names(chats), ['Erste Frage', 'Neuer Chat']);
  chats.adopt(first, 'a');
  chats.show(chats.byId('a'));
  assert.deepEqual(names(chats), ['Erste Frage'], 'the empty new chat goes when another is shown');
  chats.rename([{id: 'a', name: 'Titel'}]);
  assert.deepEqual(names(chats), ['Titel']);
});

test('what happens in a chat stands at its tab until one looks', () => {
  let changes = 0;
  const chats = createOpenChats({onChange: () => { changes++; }});
  const [a, b] = ['a', 'b'].map(id => chats.open(id));
  chats.show(b);
  a.run = new ChatRun(a);
  assert.equal(chats.stateOf('a'), 'running');
  a.run = null;
  chats.mark(a, 'waiting');
  assert.equal(chats.stateOf('a'), 'waiting');
  chats.show(a);
  assert.equal(chats.stateOf('a'), '');
  assert.equal(chats.stateOf('unknown'), '');
  assert(changes > 3);
});

test('a fifth answer at once is refused, and a deleted chat ends its answer', () => {
  const chats = createOpenChats();
  const running = Array.from({length: MAX_ANSWERS}, (_, index) => chats.open('c' + index));
  running.forEach(chat => { assert.equal(chats.full(), false); chat.run = new ChatRun(chat); });
  assert.equal(chats.full(), true);
  const {run} = running[0];
  chats.forget('c0');
  assert.equal(run.signal.aborted, true);
  assert.equal(run.dropped, true);
  assert.equal(chats.full(), false);
  assert.equal(chats.list().length, MAX_ANSWERS - 1);
});

test('too many tabs close the one unused longest, never one that is answering or has news', () => {
  const chats = createOpenChats();
  const all = Array.from({length: 20}, (_, index) => chats.open('c' + index));
  all[0].run = new ChatRun(all[0]);
  chats.mark(all[1], 'new');
  chats.show(all[19]);
  chats.open('more');
  assert.equal(chats.list().length, 20);
  assert(all[0].open && all[1].open && !all[2].open);
});

test('stopping one answer leaves the others alone', async () => {
  const chats = createOpenChats();
  const calls = [];
  const request = async (url, options) => { calls.push([url, JSON.parse(options.body)]); return {ok: true}; };
  const [a, b] = ['a', 'b'].map(id => {
    const chat = chats.open(id);
    chat.run = new ChatRun(chat, {request});
    Object.assign(chat.run, {sessionId: id, token: 't-' + id});
    return chat.run;
  });
  await Promise.all([a.stop(), a.stop()]);
  assert.deepEqual(calls, [['/api/myai/assistant/sessions/a/stop', {run_token: 't-a'}]], 'asked once, with its own token');
  assert.equal(b.stopped, false);
  assert.equal(b.signal.aborted, false);
  const unknown = new ChatRun(chats.fresh(), {request});
  await unknown.stop();
  assert.equal(unknown.signal.aborted, true, 'an answer without a conversation yet just ends');
  assert.equal(calls.length, 1);
});

test('stopping tells whether the answer was cut off, already done, or nobody knows', async () => {
  const stopWith = async (body, finished = false) => {
    const run = new ChatRun({}, {request: async () => new Response(body)});
    Object.assign(run, {sessionId: 'a', token: 't', finished});
    return run.stop();
  };
  assert.equal(await stopWith('{"stopped": true}'), 'stopped');
  assert.equal(await stopWith('{"stopped": false}', true), 'finished');
  assert.equal(await stopWith('{"stopped": false}'), 'unknown', 'HTTP 200 alone proves nothing');
  assert.equal(await stopWith('kein JSON'), 'unknown');
});

test('a running answer replaces its own stored question, so nothing stands twice', () => {
  const run = new ChatRun({});
  const messages = [{id: 1}, {id: 2}, {id: 3}];
  assert.deepEqual(run.before(messages), messages, 'nothing to show yet');
  run.turn = {answerOnly: false};
  run.messageId = 3;
  assert.deepEqual(run.before(messages), [{id: 1}, {id: 2}]);
  run.replaces = 2;
  assert.deepEqual(run.before(messages), [{id: 1}]);
});

test('a message for a chat that is being answered in another window waits for its turn', async () => {
  const busy = () => new Response(JSON.stringify({detail: {code: 'CHAT_BUSY', message: 'x'}}), {status: 409});
  const busyInside = () => new Response('data: {"error": "x", "code": "CHAT_BUSY"}\n\ndata: [DONE]\n\n');
  const answer = () => new Response('data: {"type": "run_started", "run_id": "a"}\n\n');
  const replies = [busy, busyInside, busy, answer];
  let waited = 0;
  const opened = await openAnswer(async () => replies.shift()(), {onWait: () => waited++, time: 1});
  assert.equal(waited, 3);
  assert.match(new TextDecoder().decode(opened.first.value), /run_started/, 'nothing of the answer is lost');
  assert.equal((await opened.reader.read()).done, true);
  // Another refusal is shown as it is, and a job is not sent twice.
  const refused = await openAnswer(async () => new Response('{"detail":"Nein"}', {status: 409}), {time: 1});
  assert.equal((await refused.result.json()).detail, 'Nein');
  const job = await openAnswer(async () => busy(), {waits: false});
  assert.equal(job.result.status, 409);
  // „Stopp“ while it waits ends the waiting.
  const stop = new AbortController();
  const waiting = openAnswer(async () => busy(), {signal: stop.signal, onWait: () => setTimeout(() => stop.abort(), 5), time: 60000});
  await assert.rejects(waiting, {name: 'AbortError'});
});
