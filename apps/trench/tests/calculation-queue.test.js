import test from 'node:test';
import assert from 'node:assert/strict';
import {CalculationQueue,calculationKey,pendingGeometry} from '../dist/calculation-queue.js';
import {seedProject,calculateNetwork} from '../dist/network-model.js';

function harness(){
 const sent=[],received=[],fallback=[];
 const worker={
  postMessage(data){sent.push(structuredClone(data))},
  finish(index){this.onmessage({data:{id:sent[index].id,result:sent[index].model.wells[0].x}})},
  terminate(){this.stopped=true}
 };
 const queue=new CalculationQueue(()=>worker,p=>{fallback.push(p.wells[0].x);return p.wells[0].x});
 const p=seedProject();
 const ask=x=>{p.wells[0].x=x;return queue.request(p,v=>received.push(v))};
 return {p,worker,queue,ask,sent,received,fallback};
}

test('rapid edits keep only the latest waiting snapshot, selections reuse results',()=>{
 const {p,worker,ask,sent,received}=harness();
 assert.equal(ask(1),null);
 for(let i=2;i<=50;i++)ask(i);
 ask(50);
 p.wells[0].x=100;
 assert.equal(sent.length,1);
 worker.finish(0);
 assert.deepEqual(received,[]);
 assert.equal(sent[1].model.wells[0].x,50);
 worker.finish(1);
 p.name='Rename';
 assert.equal(ask(50),50);
 assert.deepEqual(received,[50]);
 assert.equal(sent.length,2);
});

test('undo to a cached model cancels a queued edit and ignores stale work',()=>{
 const {worker,ask,received,sent}=harness();
 ask(1);worker.finish(0);
 ask(2);ask(3);
 assert.equal(ask(1),1);
 worker.finish(1);
 assert.equal(ask(1),1);
 assert.deepEqual(received,[1]);
 assert.equal(sent.length,2);
});

test('fallback computes only the latest edit, including on missing worker support',()=>{
 const {worker,ask,fallback,received}=harness();
 ask(1);ask(2);worker.onerror();
 assert.deepEqual(fallback,[2]);
 assert.deepEqual(received,[2]);
 assert.equal(ask(3),3);
 assert.equal(worker.stopped,true);
 const queue=new CalculationQueue(()=>{throw Error('disabled')},()=>42);
 assert.equal(queue.request(seedProject(),assert.fail),42);
});

test('fallback cache is independent of changes to live wells during undo',()=>{
 const model=seedProject(),queue=new CalculationQueue(null);
 const original=structuredClone(model);
 const result=queue.request(model,assert.fail);
 const expected=structuredClone(result);
 for(const w of model.wells)w.ground+=5;
 assert.deepEqual(queue.request(original,assert.fail),expected);
});

test('failure uses original snapshot, idle error and closed preview are harmless',()=>{
 const a=harness();
 a.ask(4);a.p.wells[0].x=8;a.worker.onerror();
 assert.deepEqual(a.received,[4]);
 const b=harness();
 b.ask(7);b.worker.finish(0);b.worker.onmessageerror();
 assert.equal(b.ask(8),8);
 const c=harness();
 c.ask(5);c.ask(6);c.queue.close();c.worker.finish(0);c.worker.onerror();
 assert.deepEqual(c.received,[]);
});

test('pending geometry has no stale totals and keys distinguish invalid numbers from null',()=>{
 const p=seedProject(),preview=pendingGeometry(p);
 assert.equal(preview.total,null);
 assert.ok(preview.edges[p.edges[0].id].res);
 p.wells[0].x=null;
 const key=calculationKey(p);
 p.wells[0].x=NaN;
 assert.notEqual(calculationKey(p),key);
});

test('worker returns the same transferable calculation as the direct model',async t=>{
 let reply;
 globalThis.self={postMessage(data){reply=structuredClone(data)}};
 t.after(()=>{delete globalThis.self});
 await import('../dist/calculation-worker.js');
 const model=seedProject();
 self.onmessage({data:{id:1,model:structuredClone(model)}});
 assert.deepEqual(reply,{id:1,result:calculateNetwork(model)});
});
