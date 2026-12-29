import {calculateNetwork,resolveEdge} from './network-model.js';

// Keep one calculation in flight and only the latest unstarted edit.
// The editor mutates objects in place, so object identity is not a cache key.
export function calculationKey({id,version,edges,wells,soils}){
 return JSON.stringify([id,version,edges,wells,soils],(_,v)=>
  typeof v==='number'&&!Number.isFinite(v)?{invalidNumber:String(v)}:v);
}

export function pendingGeometry(model){
 const edges={};
 for(const edge of model.edges){
  const row=edges[edge.id]={errors:[]};
  try{row.res=resolveEdge(model,edge)}catch(error){row.errors.push(error.message)}
 }
 return {pending:true,edges,wells:{},issues:[],errors:[],warnings:[],joints:[],jointRegions:[],total:null,valid:false};
}

const startWorker=()=>new Worker(new URL('./calculation-worker.js',import.meta.url),{type:'module'});

export class CalculationQueue{
 constructor(create=startWorker,compute=calculateNetwork){
  this.create=create;
  this.compute=compute;
  this.serial=0;
 }
 request(model,receive){
  const key=calculationKey(model);
  this.latest={key,receive};
  if(this.next?.key===key)return null;
  this.next=null;
  if(this.cache?.key===key)return this.cache.result;
  if(this.active?.key===key)return null;
  if(this.active){
   this.next={key,model:structuredClone(model)};
   return null;
  }
  return this.start({key,model});
 }
 start({key,model}){
  if(this.create&&model.edges.length){
   try{
    if(!this.worker){
     const worker=this.worker=this.create();
     worker.onmessage=({data})=>this.finish(data);
     worker.onerror=worker.onmessageerror=()=>{
      if(this.worker!==worker)return;
      const active=this.active;
      this.disable();
      if(active)this.finish({id:active.id,result:this.next||this.latest?.key!==active.key?null:this.run(active.snapshot)});
     };
    }
    const id=++this.serial;
    this.active={id,key,snapshot:structuredClone(model)};
    this.worker.postMessage({id,model});
    return null;
   }catch{
    this.disable();
    this.active=null;
   }
  }
  // resolveEdge keeps references to wells and ports. Never let a later
  // in-place edit mutate a cached result, even in synchronous fallback.
  const result=this.run(structuredClone(model));
  this.cache={key,result};
  return result;
 }
 run(model){
  try{return this.compute(model)}catch(error){return failed(error.message)}
 }
 finish({id,result,error}){
  if(this.active?.id!==id)return;
  const {key}=this.active;
  this.active=null;
  const next=this.next;
  this.next=null;
  if(next){
   const ready=this.start(next);
   if(ready)this.latest.receive(ready,next.key);
  }else if(this.latest?.key===key){
   if(error)result=failed(error);
   this.cache={key,result};
   this.latest.receive(result,key);
  }
 }
 disable(){
  this.worker?.terminate();
  this.worker=null;
  this.create=null;
 }
 close(){
  this.disable();
  this.active=this.next=this.latest=this.cache=null;
 }
}

function failed(message){
 return {edges:{},wells:{},total:null,joints:[],errors:[message],valid:false,warnings:[],
  issues:[{kind:'network',code:'calculation',severity:'error',message:'Проверьте исходные данные. '+message,paths:[],tab:'geometry'}]};
}
