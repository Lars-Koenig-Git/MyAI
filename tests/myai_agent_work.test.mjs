import test from 'node:test';
import assert from 'node:assert/strict';
import {initAgentWork} from '../myai/web/js/myaiAgentWork.js';

class Node {
  constructor(tag) { this.tagName=tag; this.children=[]; this.listeners={}; this.textContent=''; this.value=''; this.dataset={}; this.disabled=false; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children=nodes; }
  setAttribute(key,value) { this[key]=value; }
  addEventListener(name,fn) { (this.listeners[name] ||= []).push(fn); }
  fire(name) { for (const fn of this.listeners[name] || []) fn({preventDefault(){}}); }
  click() { this.fire('click'); }
  focus() {}
}
const tick = () => new Promise(resolve => setTimeout(resolve,0));
const all = node => [node,...node.children.flatMap(all)];
const byText = (root,text) => all(root).find(node => node.textContent===text);
const ok = data => ({ok:true,status:200,json:async()=>data});
const item = (overrides={}) => ({id:'w1',session_id:'child1',parent_session_id:'parent1',title:'Test',goal:'Ziel',state:'open',turn_status:'waiting',status:'needs_you',revision:3,...overrides});
function setup(handler, session='parent1') {
  const mount=new Node('section'), calls=[];
  globalThis.document={visibilityState:'visible',createElement:tag=>new Node(tag),addEventListener(){}};
  globalThis.window={addEventListener(){}};
  globalThis.fetch=async (url,options={})=>{calls.push({url,options,body:options.body && JSON.parse(options.body)}); return handler(url,options,calls);};
  const contexts=[];
  const api=initAgentWork({mount,getState:async()=>{contexts.push(session);return {provider:'test',session_id:session,model:'selected'};},openSession(){}});
  return {mount,calls,contexts,api,setSession:id=>{session=id;}};
}
function sse(chunks) {
  const encoder=new TextEncoder(); let i=0;
  return {ok:true,status:200,body:{getReader:()=>({read:async()=>i<chunks.length?{value:encoder.encode(chunks[i++]),done:false}:{done:true}})}};
}
const sessionWork = '/api/myai/assistant/sessions/parent1/work';

test('show renders saved session cards inline without a model request', async()=>{
  const x=setup(()=>ok({items:[item({plan:'Plan',now:'Team läuft',result:'Ergebnis'})]}));
  await x.api.show('parent1');
  assert.equal(x.calls.length,1); assert.equal(x.calls[0].url,sessionWork);
  assert.ok(byText(x.mount,'Test')); assert.ok(byText(x.mount,'Status: Wartet auf dich'));
  assert.ok(byText(x.mount,'Plan')); assert.ok(byText(x.mount,'Team läuft')); assert.ok(byText(x.mount,'Ergebnis'));
  assert.equal(x.calls.some(c=>c.url.endsWith('/run')),false); assert.equal(x.contexts.length,0);
});

test('stale session list cannot replace cards after navigation', async()=>{
  let release;
  const slow=new Promise(resolve=>{release=resolve;});
  const x=setup(url=>url.includes('/parent1/')||url.endsWith('/parent1/work')?slow:ok({items:[item({id:'w2',parent_session_id:'parent2',session_id:'child2',title:'Zweiter Chat'})]}));
  const first=x.api.show('parent1'); await tick();
  await x.api.show('parent2');
  release(ok({items:[item({title:'Alter Chat'})]})); await first;
  assert.ok(byText(x.mount,'Zweiter Chat')); assert.equal(byText(x.mount,'Alter Chat'),undefined);
});

test('SSE work_state updates only an item belonging to the active parent or child', async()=>{
  const x=setup(()=>ok({items:[]})); await x.api.show('parent1');
  assert.equal(x.api.update(item({now:'Fortschritt aus SSE'})),true);
  assert.ok(byText(x.mount,'Fortschritt aus SSE'));
  assert.equal(x.api.update(item({id:'other',parent_session_id:'elsewhere',session_id:'other-child',now:'fremd'})),false);
  assert.equal(byText(x.mount,'fremd'),undefined);
});

test('resume posts selected composer context and question answer on the current card', async()=>{
  const question=item({question:{question:'Welche Option?',options:[{label:'Ja',description:'erste Wahl'}]}});
  const x=setup((url,opts)=>url.endsWith('/run')?sse([`data: ${JSON.stringify({type:'work_state',data:item({revision:4,turn_status:null,state:'done',status:'done',result:'Abgeschlossen'})})}\n\n`]):ok({items:[question]}));
  await x.api.show('parent1');
  assert.ok(byText(x.mount,'Welche Option?'));
  byText(x.mount,'Ja – erste Wahl').click(); await tick();
  const answer=all(x.mount).find(n=>n['aria-label']==='Antwort auf die Frage');
  assert.equal(answer.value,'Ja');
  byText(x.mount,'Fortsetzen').click(); await tick(); await tick();
  const run=x.calls.find(c=>c.url.endsWith('/run'));
  assert.equal(run.url,'/api/myai/assistant/work/w1/run');
  assert.equal(run.body.input,'Ja'); assert.equal(run.body.expected_revision,3);
  assert.equal(run.body.session_id,'parent1'); assert.equal(run.body.model,'selected');
  assert.equal(x.contexts.length,1); assert.ok(byText(x.mount,'Abgeschlossen'));
});

test('resume retains a typed answer and does not start an uncertain action', async()=>{
  const x=setup(()=>ok({items:[item({uncertain_action:true})]})); await x.api.show('parent1');
  assert.equal(byText(x.mount,'Fortsetzen'),undefined);
  assert.ok(all(x.mount).some(n=>n.textContent.includes('Prüfe zuerst das Ziel')));
  assert.equal(x.calls.some(c=>c.url.endsWith('/run')),false);
  byText(x.mount,'Weiter').click(); await tick(); await tick();
  assert.equal(x.calls.find(c=>c.url.endsWith('/run')).body.despite_unclear,true);
});

test('the buttons of a paused job stand in one row with „Weiter“ first', async()=>{
  const paused=item({from_chat:true,turn_status:'paused',status:'paused',capped:true,now:'Monatsgrenze erreicht.',question:null});
  const x=setup(()=>ok({items:[paused]})); await x.api.show('parent1');
  const row=all(x.mount).find(n=>n.className==='myai-agent-work-actions');
  assert.deepEqual(row.children.map(n=>n.textContent),['Weiter','Grenze ändern','Auftrag stoppen','Gespräch öffnen']);
});

test('a job with an open card waits for the person, and its chat shows the result only once', async()=>{
  const done=item({session_id:'parent1',state:'done',status:'done',turn_status:'done',question:null,result:'Drei Angebote gefunden.',waiting_card:true});
  const x=setup(()=>ok({items:[done]})); await x.api.show('parent1');
  assert.ok(byText(x.mount,'Status: Wartet auf dich'));
  assert.equal(all(x.mount).some(n=>n.textContent.includes('Drei Angebote')),false);
});

test('stop uses the current revision and discards late stream output', async()=>{
  let release, reads=0;
  const read=new Promise(resolve=>{release=resolve;});
  const x=setup((url,opts)=>url.endsWith('/run')?{ok:true,body:{getReader:()=>({read:()=>reads++?Promise.resolve({done:true}):read})}}:url.endsWith('/stop')?ok(item({state:'cancelled',status:'cancelled',revision:4})):ok({items:[item()]}));
  await x.api.show('parent1');
  const answer=all(x.mount).find(n=>n['aria-label']==='Antwort auf die Frage') || all(x.mount).find(n=>n.tagName==='textarea');
  answer.value='Weiter'; answer.fire('input'); byText(x.mount,'Fortsetzen').click(); await tick();
  byText(x.mount,'Auftrag stoppen').click(); await tick();
  release({done:false,value:new TextEncoder().encode('data: {"delta":"SPÄT"}\n\n')}); await tick();
  const stopped=x.calls.find(c=>c.url.endsWith('/stop'));
  assert.equal(stopped.body.expected_revision,3);
  assert.equal(byText(x.mount,'SPÄT'),undefined); assert.ok(byText(x.mount,'Status: Gestoppt'));
});

test('ending the visible conversation uses its own session endpoint', async()=>{
  const x=setup(url=>url.endsWith('/end')?ok({ended:true}):ok({items:[]})); await x.api.show('parent1');
  await x.api.endConversation('parent1');
  assert.ok(x.calls.some(c=>c.url==='/api/myai/assistant/sessions/parent1/end'));
});

test('a waiting card puts the question first, shows the plan as a checklist and no fake result', async()=>{
  const x=setup(()=>ok({items:[item({plan:'- [x] Reiseziel klären\n- [ ] Reisevorschlag erstellen',now:'2 von 2 Zuarbeiten abgeschlossen.',
    result:'Berge oder Meer?',question:{question:'Berge oder Meer?',options:[{label:'Berge'},{label:'Meer'}]}})]}));
  await x.api.show('parent1');
  const card=x.mount.children[0];
  const texts=card.children.map(n=>n.textContent);
  assert.ok(texts.indexOf('Frage') < texts.indexOf('Plan'), 'question comes before the plan');
  assert.equal(byText(x.mount,'Ergebnis'),undefined); assert.equal(byText(x.mount,'Zwischenstand'),undefined);
  const plan=all(card).find(n=>n.className==='myai-agent-work-plan');
  assert.equal(plan.tagName,'ul');
  assert.deepEqual(plan.children.map(li=>li.className),['myai-agent-work-step done','myai-agent-work-step open']);
  assert.equal(plan.children[0]['aria-label'],'Erledigt: Reiseziel klären');
  assert.ok(!all(card).some(n=>/\[x\]/.test(n.textContent)));
});

test('a finished card shows its result as Ergebnis', async()=>{
  const x=setup(()=>ok({items:[item({state:'done',status:'done',turn_status:null,result:'Reise an die Berge.'})]}));
  await x.api.show('parent1');
  assert.ok(byText(x.mount,'Ergebnis')); assert.ok(byText(x.mount,'Reise an die Berge.'));
});
