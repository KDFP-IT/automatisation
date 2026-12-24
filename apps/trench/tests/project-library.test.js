import test from 'node:test';
import assert from 'node:assert/strict';
import {api,ProjectLibrary,SchemeSaver,legacyModels} from '../dist/project-library.js';
import {uid,seedProject} from '../dist/network-model.js';
const model=()=>seedProject();
test('save banner offers portal sign-in, and calculation errors do not hide confirmed saves',()=>{
 const previous=globalThis.document,elements={};
 globalThis.document={getElementById:id=>elements[id]??={dataset:{}}};
 try{
  const p=model(),library={active:{id:'s'},saver:{},checkStatus:()=>'errors',getModel:()=>p};
  ProjectLibrary.prototype.saveStatus.call(library,'error',{status:401});
  assert.equal(elements['server-save-login'].hidden,false);
  assert.equal(elements['server-save-retry'].hidden,false);
  assert.equal(elements['server-save-json'].hidden,false);
  assert.match(elements['server-save-message'].textContent,/Войдите/);
  ProjectLibrary.prototype.saveStatus.call(library,'saved');
  assert.equal(elements['server-save-banner'].hidden,true);
  assert.equal(elements['save-state'].textContent,'Сохранено в БД');
  assert.match(elements['save-state'].title,/расчёту/);
 }finally{if(previous===undefined)delete globalThis.document;else globalThis.document=previous}
});
test('portal HTML errors retain HTTP status for project creation and saving',async t=>{
 for(const [status,pattern] of [[401,/Войдите на портал/],[403,/Нет доступа/],[413,/слишком большая/],[502,/502/]]){
  const stub=t.mock.method(globalThis,'fetch',async()=>new Response('<html>nginx</html>',{status}));
  await assert.rejects(api('/projects','POST',{name:'Проект'}),{status,message:pattern});
  stub.mock.restore();
 }
 t.mock.method(globalThis,'fetch',async()=>Response.json({error:'Грунт отсутствует в справочнике.'},{status:400}));
 await assert.rejects(api('/schemes/s','PUT',{}),{status:400,message:'Грунт отсутствует в справочнике.'});
});
test('expired login pauses autosave, keeps latest draft and retries with the original revision',async t=>{
 const p=model(),sent=[],drafts=[],states=[];
 t.mock.method(globalThis,'fetch',async(path,options)=>{
  sent.push(JSON.parse(options.body));
  return sent.length===1?new Response('Unauthorized',{status:401}):Response.json({revision:8});
 });
 const saver=new SchemeSaver({onState:(state,detail)=>states.push([state,detail?.status]),recovery:(_,m)=>drafts.push(m.name)});
 saver.bind({id:'s',revision:7,model:p});
 p.name='Первая';saver.queue(p);
 assert.equal(await ProjectLibrary.prototype.leave.call({active:saver.active,beforeLeave:()=>true,saver}),false);
 assert.deepEqual(states.at(-1),['error',401]);
 p.name='Последняя';saver.queue(p);
 assert.deepEqual(states.at(-1),['error',401]);
 assert.equal(saver.dirty,true);assert.equal(drafts.at(-1),'Последняя');
 await new Promise(resolve=>setTimeout(resolve,750));
 assert.equal(sent.length,1);
 assert.equal(await saver.flush(),true);
 assert.deepEqual(sent.map(v=>[v.revision,v.model.name]),[[7,'Первая'],[7,'Последняя']]);
 assert.equal(saver.dirty,false);assert.equal(saver.active.revision,8);
});
test('a newer scheme after login still triggers version conflict',async t=>{
 const p=model();let calls=0;
 t.mock.method(globalThis,'fetch',async()=>++calls===1?new Response('',{status:401}):Response.json({error:'Конфликт'},{status:409}));
 const saver=new SchemeSaver();saver.bind({id:'s',revision:3,model:p});p.name='Правка';saver.queue(p);
 assert.equal(await saver.flush(),false);assert.equal(await saver.flush(),false);
 assert.equal(saver.conflict,true);assert.equal(saver.pending.name,'Правка');
 assert.equal(await saver.flush(),false);assert.equal(calls,2);
});
test('saves serialize concurrent edits with the acknowledged revision',async()=>{
 const sent=[];let release;const saver=new SchemeSaver({send:async(path,method,body)=>{sent.push(structuredClone(body));if(sent.length===1)await new Promise(r=>release=r);return {revision:body.revision+1}}});
 const p=model();saver.bind({id:'scheme',revision:1,model:p});saver.queue(p);assert.equal(saver.dirty,false);
 p.name='Edit 1';saver.queue(p);const saving=saver.flush();p.name='Edit 2';saver.queue(p);p.name='Edit 3';saver.queue(p);release();assert.equal(await saving,true);clearTimeout(saver.timer);
 assert.deepEqual(sent.map(v=>[v.revision,v.model.name]),[[1,'Edit 1'],[2,'Edit 3']]);assert.equal(saver.dirty,false);assert.equal(saver.active.revision,3);
});
test('conflict retains local changes and never retries over newer server version',async()=>{
 let calls=0;const saver=new SchemeSaver({send:async()=>{calls++;throw Object.assign(Error('conflict'),{status:409})}});const p=model();saver.bind({id:'s',revision:1,model:p});p.name='Local';saver.queue(p);assert.equal(await saver.flush(),false);assert.equal(saver.dirty,true);assert.throws(()=>saver.bind({id:'other'}));assert.equal(await saver.flush(),false);assert.equal(calls,1);assert.equal(saver.pending.name,'Local');saver.abandon();
});
test('network error can be retried without losing latest edit',async()=>{
 let fail=true;const saver=new SchemeSaver({send:async(_p,_m,b)=>{if(fail)throw Error('offline');return {revision:b.revision+1}}});const p=model();saver.bind({id:'s',revision:1,model:p});p.name='Keep';saver.queue(p);assert.equal(await saver.flush(),false);fail=false;assert.equal(await saver.flush(),true);assert.equal(saver.active.revision,2);assert.equal(saver.dirty,false);
});
test('migration prefers the constructor copy and never modifies browser storage',()=>{
 const old=model(),current=model();current.name='Latest';const map=new Map([['kdfp-network-v3',JSON.stringify(old)],['kdfp-network-v3-constructor-v4',JSON.stringify(current)]]);const before=[...map];const found=legacyModels({getItem:k=>map.get(k)});assert.equal(found.length,1);assert.equal(found[0].model.name,'Latest');assert.deepEqual([...map],before);
});

test('UUID creation works on an HTTP server without crypto.randomUUID',()=>{
 const original=Object.getOwnPropertyDescriptor(globalThis.crypto,'randomUUID');Object.defineProperty(globalThis.crypto,'randomUUID',{value:undefined,configurable:true});
 try{const a=uid(),b=uid();assert.match(a,/^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);assert.notEqual(a,b)}finally{if(original)Object.defineProperty(globalThis.crypto,'randomUUID',original);else delete globalThis.crypto.randomUUID}
});
