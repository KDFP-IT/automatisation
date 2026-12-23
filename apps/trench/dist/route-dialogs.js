import {copyBranch,continuousBranch,orderBranch,legs,setTurn} from './route-tools.js';
import {setCasings,casingRanges,uncoveredRange} from './casings.js';
import {resolveEdge,validateProject} from './network-model.js';
import {esc,fmt} from './network-views.js';
import {isPhysicalWell} from './node-geometry.js';

const $=id=>document.getElementById(id);
const value=n=>Number.isFinite(n)?Number(n.toFixed(4)):'';
const meters=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:3})+' м';
const numeric=(id,label,v)=>`<label>${label}<input type="number" step="any" id="${id}" value="${value(v)}" data-exact="${v}"></label>`;
function read(id){
 const input=$(id);
 if(input.value==='')return NaN;
 const actual=Number(input.dataset.exact);
 return Number(input.value)===value(actual)?actual:Number(input.value);
}
function dialog(title,content,submit,preview,apply){
 const modal=$('modal'),host=$('modal-content');
 host.innerHTML=`<form class="route-form" novalidate>
 <div class="modal-heading"><h2>${title}</h2><button type="button" class="icon-button" aria-label="Закрыть" id="route-close">×</button></div>
 ${content}
 <div id="route-preview"></div><div role="alert" id="route-error"></div>
 <div class="route-footer"><button type="button" class="button" id="route-cancel">Отмена</button><button type="submit" class="button orange-button" id="route-apply">${submit}</button></div></form>`;
 const form=host.querySelector('form');
 function update(){
  try{
   const draft=preview();
   $('route-preview').innerHTML=draft.html;
   $('route-error').textContent='';
   $('route-apply').disabled=!!draft.incomplete;
   return draft;
  }catch(error){
   $('route-preview').replaceChildren();$('route-error').textContent=error.message;$('route-apply').disabled=true;
  }
 }
 $('route-cancel').onclick=$('route-close').onclick=()=>modal.close();
 form.oninput=update;
 form.onsubmit=event=>{
  event.preventDefault();const draft=update();
  if(draft&&!draft.incomplete){modal.close();apply(draft)}
 };
 update();modal.showModal();
 return update;
}
function plot(a,b,label){
 const points=[...a,...b],xs=points.map(v=>v.x),ys=points.map(v=>v.y);
 const x=Math.min(...xs),y=Math.min(...ys),w=Math.max(...xs)-x,h=Math.max(...ys)-y;
 const scale=Math.min(384/(w||.001),126/(h||.001));
 const X=v=>210+(v.x-x-w/2)*scale,Y=v=>78-(v.y-y-h/2)*scale;
 function line(path,color,dash){
  return `<polyline points="${path.map(v=>X(v)+','+Y(v)).join(' ')}" fill="none" stroke="${color}" stroke-width="3" stroke-linejoin="round" stroke-dasharray="${dash}"/>`+
   path.map(v=>`<circle cx="${X(v)}" cy="${Y(v)}" r="4" fill="white" stroke="${color}" stroke-width="2"/>`).join('');
 }
 return `<div class="route-plot"><svg viewBox="0 0 420 156" role="img" aria-label="План до и после">${line(a,'#7793a9','5 4')}${line(b,'#ed5c13','none')}</svg>
 <div><span>┄ Исходная трасса</span><strong>━ ${label}</strong></div></div>`;
}
export function branchDialog(p,ids,fromGroup,apply){
 const entire=fromGroup?ids:continuousBranch(p,ids[0]);
 const zones=p.edges.some(e=>entire.includes(e.id)&&e.sections.length>1)?
  '<label>Границы зон и футляров<select id="copy-zones"><option value="fixed">От начала в метрах</option><option value="proportional">Пропорционально длине</option></select></label>':'';
 const choices=!fromGroup&&entire.length>1?`<label>Что скопировать<select id="copy-scope"><option value="all">Всю ветку · ${entire.length} уч.</option><option value="one">Только выбранную трубу</option></select></label>`:'';
 dialog('Параллельная ветка',choices+`
 <div class="route-pair">${numeric('copy-offset','Между осями, м',5)}
 <label>Сторона<select id="copy-side"><option value="1">Слева</option><option value="-1">Справа</option></select></label></div>
 <div class="route-pair"><label>Узлы на новой ветке<select id="copy-nodes"><option value="wells">С колодцами</option><option value="points">Без колодцев</option></select></label>${zones}</div>`,
 'Создать копию',()=>{
  const selected=$('copy-scope')?.value==='one'?ids:entire,chain=orderBranch(p,selected);
  const first=chain[0],last=chain.at(-1),start=first.e[first.reverse?'to':'from'].well,finish=last.e[last.reverse?'from':'to'].well;
  const name=id=>esc(p.wells.find(w=>w.id===id).name);
  const d=read('copy-offset');if(!(d>0))throw Error('Укажите расстояние между осями больше нуля.');
  const model=structuredClone(p);
  const c=copyBranch(model,selected,d*Number($('copy-side').value),{withWells:$('copy-nodes').value==='wells',zoneMode:$('copy-zones')?.value});
  return {model,id:c.first.id,html:`<p>По ходу от <b>${name(start)}</b> к <b>${name(finish)}</b> · участков ${selected.length}</p>`+
   plot(c.path,c.shifted,'Копия')+`<p>Колодцев в копии — ${c.wells.filter(isPhysicalWell).length}. Копия редактируется отдельно.</p>`};
 },apply);
}
export function turnDialog(p,e,index,apply){
 const res=resolveEdge(p,e),parts=legs(res),isNew=index===undefined;
 const longest=parts.reduce((a,b)=>a.length>b.length?a:b);
 const start=isNew?(longest.start+longest.end)/2:parts[index].end,angle=isNew?0:parts[index+1].turn;
 dialog(isNew?'Поворот без колодца':'Поворот '+(index+1),
 `<p>${esc(res.from.name)} → ${esc(res.to.name)} · ${meters(res.length)} в плане</p>
 ${numeric('turn-at','От начала трубы по плану, м',start)}
 <div class="route-pair">${numeric('turn-angle','Угол поворота, °',Math.abs(angle))}
 <label>Направление<select id="turn-side"><option value="1">Влево</option><option value="-1" ${angle<0?'selected':''}>Вправо</option></select></label></div>
 <p>0° — прямо. Ромб можно перетащить на плане.</p>`,isNew?'Добавить точку':'Применить',()=>{
  const degrees=read('turn-angle'),station=read('turn-at');
  if(!(degrees>=0&&degrees<180))throw Error('Введите угол от 0° до 180°, не включая 180°.');
  const model=structuredClone(p),change=setTurn(model,e.id,{index,angle:degrees*Number($('turn-side').value),station});
  const after=resolveEdge(model,model.edges.find(v=>v.id===e.id));
  const move=Math.hypot(after.to.x-res.to.x,after.to.y-res.to.y);
  const effects=move>1e-7?`<b>${esc(res.to.name)}</b> сместится на ${meters(move)}.${change.affected.length?' Изменятся также '+change.affected.map(v=>esc(v.name)).join(', ')+'.':''}`:'Концы трубы останутся на месте.';
  return {model,id:e.id,ratio:station/after.length,html:plot(res.points,after.points,'После поворота')+'<p>'+effects+'</p>'};
 },apply);
}

export function casingDiagram(ranges,length){
 const pct=x=>Math.min(100,Math.max(0,x/length*100));
 return `<div class="case-diagram"><div>${ranges.map(r=>`<i style="left:${pct(r.start)}%;width:${pct(r.end-r.start)}%"></i>`).join('')}</div>
 <span>0 м</span><b>В футляре · ${meters(ranges.reduce((n,r)=>n+r.end-r.start,0))}</b><span>${meters(length)}</span></div>`;
}
export function casingDialog(p,e,apply,focus){
 const res=resolveEdge(p,e),initial=casingRanges(e,res);
 const fresh=(start,end)=>({start,end,diameter:NaN,wall:NaN});
 function cards(list){
  return list.map((r,i)=>`<section class="case-card">
  <div class="case-head"><b>Футляр ${i+1}</b><button type="button" data-remove="${i}">Убрать</button></div>
  <div class="route-pair">${numeric('case-d'+i,'Наружный Ø, мм',r.diameter)}${numeric('case-w'+i,'Стенка, мм',r.wall)}</div>
  <div class="route-pair">${numeric('case-a'+i,'Начало, м',r.start)}${numeric('case-b'+i,'Конец, м',r.end)}</div>
  ${list.length===1?'<button type="button" data-full>На всю длину</button>':''}</section>`).join('');
 }
 const get=()=>Array.from($('case-list').children,(_,i)=>({start:read('case-a'+i),end:read('case-b'+i),diameter:read('case-d'+i),wall:read('case-w'+i)}));
 const update=dialog('Футляры трубы',`<p>Отсчёт от ${esc(res.from.name)} по плану · ${meters(res.length)}. Диаметр трубы ${fmt(e.diameter*1000,1)} мм.</p>
 <div id="case-list">${cards(initial.length?initial:[fresh(0,res.length)])}</div><button type="button" id="case-add">+ Добавить футляр</button>`,'Применить',()=>{
  const model=structuredClone(p),route=model.edges.find(v=>v.id===e.id),ranges=get();
  if(ranges.some(r=>!Number.isFinite(r.wall)||!Number.isFinite(r.diameter))){
   $('case-add').hidden=true;$('route-apply').disabled=true;
   return {incomplete:true,html:'<p>Введите наружный диаметр и толщину стенки футляра в мм.</p>'};
  }
  setCasings(route,res,ranges);validateProject(model);
  const gap=uncoveredRange([...ranges].sort((a,b)=>a.start-b.start),res.length);
  $('case-add').hidden=!gap;
  return {model,id:e.id,ratio:ranges.length?(ranges[0].start+ranges[0].end)/2/res.length:0.5,html:ranges.length?casingDiagram(ranges,res.length)+'<p>При изменении длины границы сдвигаются пропорционально зонам трубы.</p>':'Труба без футляра.'};
 },apply);
 $('case-list').onclick=event=>{
  const button=event.target.closest('button');if(!button)return;
  if(button.hasAttribute('data-full')){$('case-a0').value=0;$('case-b0').value=value(res.length);$('case-b0').dataset.exact=res.length}
  else {const list=get();list.splice(Number(button.dataset.remove),1);$('case-list').innerHTML=cards(list)}
  update();
 };
 $('case-add').onclick=()=>{
  const draft=update();if(!draft||draft.incomplete)return;
  const list=get(),gap=uncoveredRange([...list].sort((a,b)=>a.start-b.start),res.length);
  if(!gap)return;
  $('case-list').innerHTML=cards([...list,fresh(...gap)]);update();$('case-d'+list.length).select();
 };
 const i=focus?initial.findIndex(r=>focus.station>=r.start&&focus.station<r.end):0;
 const node=$((focus?.wall?'case-w':'case-d')+Math.max(i,0));node?.select();
}
