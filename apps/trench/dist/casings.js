import {uid,crossSection} from './network-model.js';

export function casingRanges(e,res){
 const ranges=[];
 for(const s of e.sections){
  if(!s.casing&&s.casingWall>=0)continue;
  const last=ranges.at(-1),start=s.a*res.length,end=s.b*res.length;
  if(last&&last.end===start&&last.diameter===s.casing*1000&&last.wall===s.casingWall*1000)last.end=end;
  else ranges.push({start,end,diameter:s.casing*1000,wall:s.casingWall*1000});
 }
 return ranges;
}
export function uncoveredRange(ranges,length){
 const gaps=[];
 let start=0;
 for(const r of ranges){if(r.start>start)gaps.push([start,r.start]);start=r.end}
 if(length>start)gaps.push([start,length]);
 return gaps.sort((a,b)=>(b[1]-b[0])-(a[1]-a[0]))[0];
}

// Stations are in plan metres. The persisted cross-section model uses ratios and SI units.
export function setCasings(e,res,ranges){
 if(!(res.length>=.01))throw Error('Сначала задайте длину трубы.');
 let last=0;
 const sorted=[...ranges].sort((a,b)=>a.start-b.start);
 for(const {start,end,diameter,wall} of sorted){
  if(![start,end,diameter,wall].every(Number.isFinite))throw Error('Заполните границы, диаметр и стенку.');
  if(start<0||end>res.length+1e-7||end-start<.001-1e-9)throw Error('Задайте начало и конец в пределах трубы. Конец должен быть дальше начала.');
  if(start<last-1e-8)throw Error('Футляры перекрываются. Разнесите границы.');
  if(diameter<=0||wall<0||diameter>1e11)throw Error('Диаметр должен быть положительным, стенка — от нуля.');
  if(diameter-2*wall<e.diameter*1000-1e-7)
   throw Error('Увеличьте наружный диаметр минимум до '+(e.diameter*1000+2*wall).toLocaleString('ru-RU',{maximumFractionDigits:6})+' мм или уменьшите стенку.');
  last=end;
 }
 const result=[];
 let boundary=0;
 for(const source of e.sections){
  if(Math.abs(source.a-boundary)>1e-8||source.b<=source.a||source.b>1)throw Error('Сначала исправьте границы зон траншеи.');
  boundary=source.b;
  const cuts=[source.a,source.b];
  for(const r of sorted)for(const x of [r.start/res.length,r.end/res.length])
   if(x>source.a+1e-10&&x<source.b-1e-10&&!cuts.some(v=>Math.abs(v-x)<1e-10))cuts.push(x);
  cuts.sort((a,b)=>a-b);
  for(let i=1;i<cuts.length;i++){
   const a=cuts[i-1],b=cuts[i],mid=(a+b)*res.length/2,range=sorted.find(r=>mid>=r.start&&mid<r.end);
   const s={...source,a,b,casing:range?range.diameter/1000:0,casingWall:range?range.wall/1000:Math.max(0,source.casingWall)};
   if(i>1){s.id=uid();s.casingSplit=true}
   // A cut must not reset the slope on the untouched downstream part of a top-width zone.
   if(source.slopeMode==='top'&&(a!==source.a||source.casingSplit&&source.casing!==s.casing)){
    const c=crossSection(e,res,source,a*res.length);
    if(!Number.isFinite(c.top))throw Error('Сначала проверьте глубину траншеи.');
    const updated=crossSection(e,res,s,a*res.length);
    s.topWidth=s.width+(c.left+c.right)*updated.depth;
   }
   const previous=result.at(-1);
   if(previous&&s.casingSplit&&compatible(previous,s,e,res))previous.b=s.b;
   else result.push(s);
  }
 }
 if(Math.abs(boundary-1)>1e-8)throw Error('Исправьте конец последней зоны траншеи.');
 if(result.length>100)throw Error('Получается больше 100 зон. Объедините соседние зоны.');
 e.sections=result;
}
function compatible(a,b,e,res){
 for(const key of new Set([...Object.keys(a),...Object.keys(b)])){
  if(['id','a','b','casingSplit'].includes(key)||key==='casingWall'&&!a.casing||key==='topWidth'&&a.slopeMode==='top')continue;
  if(a[key]!==b[key])return false;
 }
 if(a.slopeMode==='top')return Math.abs(crossSection(e,res,a,b.a*res.length).top-b.topWidth)<1e-8;
 return true;
}
