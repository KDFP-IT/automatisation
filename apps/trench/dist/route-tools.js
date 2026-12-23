import {uid,resolveEdge,atStation,validateProject} from './network-model.js';
import {nodeAngle,connectedRotationEdge,normalizeAngle,isPhysicalWell,rectangularPort} from './node-geometry.js';

const EPS=1e-8, rad=Math.PI/180;
const distance=(a,b)=>Math.hypot(b.x-a.x,b.y-a.y);
const direction=(a,b)=>Math.atan2(b.y-a.y,b.x-a.x)/rad;
const nodes=p=>new Map(p.wells.map(w=>[w.id,w]));
function copyName(list,name){
 const used=new Set(list.map(v=>v.name));
 for(let i=1;;i++){
  const suffix=' · копия'+(i===1?'':' '+i),candidate=name.slice(0,180-suffix.length)+suffix;
  if(!used.has(candidate))return candidate;
 }
}
function duplicateNode(p,original,xy){
 if(!original||![xy.x,xy.y].every(Number.isFinite))throw Error('Укажите точку на плане.');
 const w={...structuredClone(original),id:uid(),name:copyName(p.wells,original.name),x:xy.x,y:xy.y,ports:[],dataStatus:'preliminary'};
 w.rotationMode='manual';
 w.rotation=normalizeAngle(nodeAngle(p,original)-(original.zeroAngle||0));
 delete w.rotationEdge;
 return w;
}
export function copyWellAt(p,id,x,y){
 const original=nodes(p).get(id);
 if(!original||!isPhysicalWell(original))throw Error('Выберите колодец.');
 if(distance(original,{x,y})<.01)throw Error('Выберите другое место для копии.');
 const w=duplicateNode(p,original,{x,y});
 validateProject({...p,wells:[...p.wells,w]});
 p.wells.push(w);
 return w;
}

// Follow the selected pipe in both directions up to the nearest branch or terminal.
export function continuousBranch(p,id){
 const start=p.edges.find(e=>e.id===id);
 if(!start)throw Error('Выберите трубу.');
 const seen=new Set([id]);
 for(let node of [start.from.well,start.to.well]){
  while(true){
   const links=p.edges.filter(e=>e.from.well===node||e.to.well===node);
   const next=links.find(e=>!seen.has(e.id));
   if(links.length!==2||!next)break;
   seen.add(next.id);
   node=next.from.well===node?next.to.well:next.from.well;
  }
 }
 return [...seen];
}
export function orderBranch(p,ids){
 const links=new Map(),edges=ids.map(id=>p.edges.find(e=>e.id===id));
 if(!edges.length||edges.includes(undefined))throw Error('Выберите трубы одной ветки.');
 const error='Выберите одну непрерывную цепочку труб без развилок и замкнутых колец.';
 for(const e of edges)for(const id of [e.from.well,e.to.well]){
  if(!links.has(id))links.set(id,[]);
  if(links.get(id).push(e)>2)throw Error(error);
 }
 const ends=[...links.keys()].filter(id=>links.get(id).length===1);
 if(ends.length!==2)throw Error(error);
 let node=ends[0];
 const chain=[],used=new Set();
 while(true){
  const e=links.get(node).find(v=>!used.has(v));
  if(!e)break;
  used.add(e);
  const reverse=e.to.well===node;
  chain.push({e,reverse});
  node=reverse?e.from.well:e.to.well;
 }
 if(used.size!==edges.length)throw Error(error);
 // Left/right follows the direction of the first pipe the user selected.
 if(chain.find(v=>v.e===edges[0]).reverse){
  chain.reverse();
  for(const entry of chain)entry.reverse=!entry.reverse;
 }
 return chain;
}
export function offsetPath(points,offset){
 if(!Number.isFinite(offset)||!offset)throw Error('Укажите расстояние больше нуля.');
 const axes=points.slice(1).map((b,i)=>{
  const a=points[i],len=distance(a,b);
  if(!(len>=.001))throw Error('На исходной ветке совпадают соседние точки.');
  return {x:(b.x-a.x)/len,y:(b.y-a.y)/len};
 });
 const copy=points.map((v,i)=>{
  const a=axes[i-1]||axes[0],b=axes[i]||a;
  // Intersection of the two offset lines, including a straight continuation.
  const denominator=1+a.x*b.x+a.y*b.y;
  if(denominator<EPS)throw Error('Разворот на 180° нельзя сместить. Разделите ветку у поворота.');
  return {x:v.x-offset*(a.y+b.y)/denominator,y:v.y+offset*(a.x+b.x)/denominator};
 });
 axes.forEach((axis,i)=>{
  const a=copy[i],b=copy[i+1];
  if((b.x-a.x)*axis.x+(b.y-a.y)*axis.y<.001)
   throw Error('Смещение поглощает отрезок '+(i+1)+'. Уменьшите расстояние или смените сторону.');
 });
 return copy;
}

// All construction is staged. No references from a copy point back into the original branch.
export function copyBranch(p,ids,offset,{withWells=true,zoneMode='proportional'}={}){
 const chain=orderBranch(p,ids),source=nodes(p),path=[];
 for(const {e,reverse} of chain){
  const points=[source.get(e.from.well),...e.waypoints,source.get(e.to.well)];
  if(reverse)points.reverse();
  path.push(...points.slice(path.length?1:0));
 }
 const shifted=offsetPath(path,offset),positions=new Map(path.map((v,i)=>[v.id,shifted[i]]));
 const next={...p,wells:[...p.wells],edges:[...p.edges]},copies=new Map(),newEdges=new Map();
 for(const v of path){
  if(!source.has(v.id))continue;
  const w=duplicateNode(next,v,positions.get(v.id));
  if(!withWells&&isPhysicalWell(v)){
   w.kind='endpoint';w.layers=[];
   let i=1;while(next.wells.some(q=>q.name==='Точка '+i))i++;
   w.name='Точка '+i;
  }
  copies.set(v.id,w);next.wells.push(w);
 }
 for(const {e} of chain){
  const c=structuredClone(e);c.id=uid();c.dataStatus='preliminary';
  for(const side of ['from','to']){
   const ref=e[side],w=copies.get(ref.well);
   const port={...source.get(ref.well).ports.find(v=>v.id===ref.port),id:uid()};
   if(!isPhysicalWell(w))delete port.wall;
   port.name=side==='from'?'Выход → '+copies.get(e.to.well).name:'Вход ← '+copies.get(e.from.well).name;
   w.ports.push(port);c[side]={well:w.id,port:port.id};
  }
  c.name=(copies.get(e.from.well).name+' → '+copies.get(e.to.well).name).slice(0,180);
  if(next.edges.some(v=>v.name===c.name))c.name=copyName(next.edges,c.name);
  for(const v of c.waypoints){Object.assign(v,positions.get(v.id));v.id=uid();delete v.autoPort}
  for(const s of c.sections)s.id=uid();
  if(zoneMode==='fixed'&&c.sections.length>1){
   const ratio=resolveEdge(p,e).length/resolveEdge(next,c).length;
   for(const zone of c.sections){
    zone.a*=ratio;
    if(zone.b!==1){
     zone.b*=ratio;
     if(zone.b>=1-EPS)throw Error('На копии «'+e.name+'» граница зоны выйдет за конец трубы. Смените сторону или выберите пропорциональный перенос.');
    }
   }
  }
  newEdges.set(e.id,c);next.edges.push(c);
 }
 for(const [id,w] of copies){
  const original=source.get(id),ref=connectedRotationEdge(p,original);
  if(isPhysicalWell(w)&&original.rotationMode==='pipe'&&newEdges.has(ref?.id)){
   w.rotationMode='pipe';w.rotation=original.rotation??0;w.rotationEdge=newEdges.get(ref.id).id;
  }
 }
 validateProject(next);
 p.wells=next.wells;p.edges=next.edges;
 return {path,shifted,edges:[...newEdges.values()],first:newEdges.get(ids[0]),wells:[...copies.values()]};
}

export function legs(res){
 return res.points.slice(1).map((b,i)=>{
  const a=res.points[i];
  return {start:a.s,end:b.s,length:b.s-a.s,turn:i?normalizeAngle(direction(a,b)-direction(res.points[i-1],a)):0};
 });
}
// Positive deflection is a left turn from the incoming direction, zero continues straight.
export function setTurn(p,id,{index,station,angle}){
 const e=p.edges.find(v=>v.id===id),res=resolveEdge(p,e);
 if(!Number.isFinite(angle)||Math.abs(angle)>=180)throw Error('Задайте угол от 0° до 180°, не включая 180°.');
 const ways=structuredClone(e.waypoints),end={...res.to};
 if(index===undefined){
  if(ways.length>=100)throw Error('В трубе уже 100 поворотов.');
  if(!Number.isFinite(station)||station<=0||station>=res.length)throw Error('Укажите расстояние внутри трубы от её начала.');
  if(res.points.some(v=>Math.abs(v.s-station)<.001))throw Error('Здесь уже есть точка. Выберите другой отступ или измените существующий поворот.');
  index=res.points.findIndex(v=>v.s>station)-1;
  const point=atStation(res,station);
  ways.splice(index,0,{id:uid(),x:point.x,y:point.y,ground:ways.some(v=>v.ground!==null)?point.ground:null,invert:ways.some(v=>v.invert!==null)?point.invert:null});
 }
 if(!Number.isInteger(index)||!ways[index])throw Error('Выберите точку поворота.');
 const centre=ways[index],prev=ways[index-1]||res.from,tail=[...ways.slice(index+1),end];
 if(station!==undefined&&ways.length===e.waypoints.length){
  const ds=station-res.points[index+1].s;
  if(!Number.isFinite(ds)||distance(prev,centre)+ds<.001)throw Error('Укажите расстояние после предыдущей точки.');
  const heading=direction(prev,centre)*rad;
  for(const v of [centre,...tail]){v.x+=ds*Math.cos(heading);v.y+=ds*Math.sin(heading)}
 }
 if(distance(centre,prev)<.001||distance(centre,tail[0])<.001)throw Error('Разнесите совпадающие точки трассы.');
 const delta=(angle+direction(prev,centre)-direction(centre,tail[0]))*rad;
 for(const v of tail){
  const x=v.x-centre.x,y=v.y-centre.y;
  v.x=centre.x+x*Math.cos(delta)-y*Math.sin(delta);
  v.y=centre.y+x*Math.sin(delta)+y*Math.cos(delta);
 }
 if(distance(res.from,end)<.001)throw Error('Конец совпадает с началом трубы. Измените отступ или угол.');
 const next={...p,edges:p.edges.map(v=>v===e?{...e,waypoints:ways}:v),wells:p.wells.map(v=>v===res.to?end:v)};
 validateProject(next);
 for(const w of next.wells.filter(v=>isPhysicalWell(v)&&v.shape==='rect')){
  for(const link of next.edges.filter(v=>v.from.well===w.id||v.to.well===w.id)){
   const original=p.edges.find(q=>q.id===link.id),old=rectangularPort(p,w===end?res.to:w,original),now=rectangularPort(next,w,link);
   if(old.valid&&(!now.valid||old.wall!==now.wall))throw Error('У «'+w.name+'» нарушится выход под 90°. Смените угол или настройте стену колодца.');
  }
 }
 e.waypoints=ways;res.to.x=end.x;res.to.y=end.y;
 return {index,centre,affected:p.edges.filter(v=>v!==e&&[v.from.well,v.to.well].includes(end.id))};
}
