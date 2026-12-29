import {copyWellAt,legs} from './route-tools.js';
import {casingRanges} from './casings.js';
import {branchDialog,turnDialog,casingDialog,casingDiagram} from './route-dialogs.js';
import {wellPartsSketch,wellPitSketch,rotationSketch,pipeParametersSketch,trenchParametersSketch} from './parameter-sketches.js';
import {backfillName} from './backfill.js';
import {preserveWallConnections} from './wall-connections.js';
import {selectionKey,selectionNodes,translateSelection,selectionInBox} from './plan-selection.js';
import {zoomPlanView} from './plan-viewport.js';
import {isPhysicalWell,nodeAngle,normalizeAngle,pipeExitBearing,rotateWellTo,quarterTurnWell,junctionAngles,rectangularPort} from './node-geometry.js';
import {clampCameraZoom} from './scene3d.js';
import {issueButton,diagnosticsHTML,markValidationFields,uniqueIssues,issueKey,isCalculationLimit,isSoilCoverage,soilRequirement,soilTasksHTML} from './validation-ui.js';
import {ProjectLibrary,legacyModels} from './project-library.js';
import {setWellNeckHeight,setWellFloor,setWellHeight,setWellWorkingHeight,clone,ProjectHistory,addWellAt,addEndpointAt,setPipeLength,setPipeExitAngle,setRectangularPortWall,reconcileRectangularPorts,removeGeneratedLeads,alignWellToPipe,straightenPipe,connectWells,transformEdge,copyEdgeSoilsToWells,emptyProject} from './constructor-core.js';
import {beddingColor} from './bedding-style.js';
import {moveLayer,setLayerThickness,layerThicknesses} from './layer-editing.js';
import {kulkoD13} from './kulko-example.js';
import {linkedViews,nearestStationRatio,profileRatio,clampRatio,stationInfo,reportTable} from './network-linked.js';
import {calculateNetwork,VERSION,uid,seedProject,makeWell,makeEdge,makeSection,wellGeometry,resolveEdge,atStation,crossSection,sectionAt,validateProject,degrees,setSlopeMode} from './network-model.js';
import {CalculationQueue,calculationKey,pendingGeometry} from './calculation-queue.js';
import {esc,fmt,drawPlan,drawEdge3d,drawProfile,drawSection,drawWell,bearing,planObjectFrame,planRegionFrame} from './network-views.js';
const $=id=>document.getElementById(id),referenceExample=new URLSearchParams(location.search).get('project')==='kulko-d13',OLDSTORE=referenceExample?'kdfp-kulko-d13-v1':'kdfp-network-v3',STORE=OLDSTORE+'-constructor-v4';let p=referenceExample?kulkoD13():emptyProject(),loadMessage='';
try{const saved=localStorage.getItem(STORE)||localStorage.getItem(OLDSTORE);if(saved)p=validateProject(JSON.parse(saved))}catch(e){loadMessage='Не удалось открыть сохранённый проект: '+e.message+' Открыта новая трасса; исходное хранилище сохранено.'}
let state={scale:'network',edgeId:p.edges[0]?.id,wellId:p.wells[0]?.id,object:'well',view:'plan',section:0,ratio:.5,yaw:-35,pitch:30,showSoils:true,inspectorTab:'geometry',layerMode:'thickness',inspectorOpen:true,zoom:1,zoom3d:1,pan3dX:0,pan3dY:0,tool:'select',connectFrom:null,page:'scene',selection:[],groupMode:false,issueFocus:null,resultsScope:'selection'},result,planTransform,planFrame,pending,linkedPlanUnmap,layerUndo=null,layerDrag=null,planProject=null,lastPlanHTML='',editSession=null;const history=new ProjectHistory();let projectLibrary=null;
function recordChange(before,label){p.version=4;history.record(before,p,label);layerUndo=null;renderBuilderState()}
function beginEdit(node){if(!node.dataset||node.readOnly||(!node.dataset.path&&!node.dataset.command&&node.id!=='project-name'))return;if(editSession?.node===node)return;flushEdit();editSession={node,before:clone(p),label:node.getAttribute('aria-label')||node.closest('label')?.textContent?.trim()||'Изменение параметра'}}
function flushEdit(){if(!editSession)return;const edit=editSession;editSession=null;recordChange(edit.before,edit.label)}
function normalizeSelection(){state.selection=state.selection.filter(k=>k.startsWith('well:')?p.wells.some(w=>'well:'+w.id===k):p.edges.some(e=>'edge:'+e.id===k));if(!p.edges.some(e=>e.id===state.edgeId))state.edgeId=p.edges[0]?.id;if(!p.wells.some(w=>w.id===state.wellId))state.wellId=p.wells[0]?.id;if(state.object==='pipe'&&!state.edgeId||state.object==='well'&&!state.wellId)state.scale='network';syncStationSection()}
function undoProject(){flushEdit();const restored=history.undo();if(!restored)return;clearTimeout(pending);p=restored;layerUndo=null;state.tool='select';state.connectFrom=null;normalizeSelection();persist();render();notify('Отменено')}
function redoProject(){flushEdit();const restored=history.redo();if(!restored)return;clearTimeout(pending);p=restored;layerUndo=null;normalizeSelection();persist();render();notify('Повторено')}
function selectedEdges(){return state.selection.filter(v=>v.startsWith('edge:')).map(v=>v.slice(5))}
function flushRefresh(){
 if(!pending)return;
 clearTimeout(pending);
 pending=null;
 refresh();
}
function editRoute(kind,ids=[],index,focus){
 flushEdit();flushRefresh();
 if(document.querySelector('[data-invalid-draft]'))return notify('Сначала завершите ввод значения.');
 const before=clone(p),label={copy:'Параллельная ветка',turn:'Поворот трубы',case:'Футляры трубы'}[kind];
 const apply=({model,id,ratio})=>{
  p=model;recordChange(before,label);
  state.groupMode=false;state.tool='select';state.selection=[];state.issueFocus=null;state.inspectorTab='geometry';
  if(kind!=='case'){planFrame=null;state.zoom=1;state.view='plan'}
  if(ratio!==undefined)state.ratio=ratio;
  showEdge(id);persist();
  if(kind==='copy')notify('Создана отдельная ветка. Перемещайте её узлы и ромбы на плане.');
 };
 try{
  validateProject(p);
  if(kind==='copy')branchDialog(p,ids.length?ids:[edge().id],ids.length>0,apply);
  if(kind==='turn')turnDialog(p,edge(),index,apply);
  if(kind==='case')casingDialog(p,edge(),apply,focus);
 }catch(error){notify(error.message)}
}
function renderBuilderState(){
 $('copy-group').hidden=!selectedEdges().length;
 if($('group-select')){$('group-select').classList.toggle('active',state.groupMode);$('group-select').setAttribute('aria-pressed',String(state.groupMode));$('selection-count').textContent=state.selection.length?'Выбрано: '+state.selection.length:'';$('clear-selection').hidden=!state.selection.length}
 const report=state.page==='report';document.querySelector('.studio-layout').hidden=report;$('sections-report').hidden=!report;document.querySelector('.constructor-toolbar').hidden=report;$('show-report').textContent=report?'← К схеме':'Ведомость';
 for(const [id,tool]of [['tool-select','select'],['add-well','well'],['add-edge','pipe']])$(id).classList.toggle('active',state.tool===tool);
 $('undo').disabled=!history.undoLabel&&!editSession;$('redo').disabled=!history.redoLabel;$('undo').title=history.undoLabel||'Ctrl+Z';$('redo').title=history.redoLabel||'Ctrl+Y';
 $('tool-hint').textContent=state.tool==='copy-well'?'Укажите место для копии на плане · Esc — отмена':state.tool==='well'?'Щёлкните на плане, чтобы поставить колодец':['connect','pipe'].includes(state.tool)?(state.connectFrom?'Укажите конец трубы · колодец или точка на плане':'Укажите начало трубы · колодец или точка на плане'):(state.selection.length?'Тяните выбранный объект — перенос группы · Ctrl/Shift + щелчок — выбор':'Вне группы колодцы неподвижны · Ctrl/Shift — выбор · Shift + фон — рамка');$('cancel-tool').hidden=state.tool==='select';$('network-scene').setAttribute('data-tool',state.tool);
 $('fit-plan').disabled=state.view!=='plan';$('focus-object').disabled=state.view!=='plan'||state.scale==='network';
}
function setTool(tool,redraw=true){state.groupMode=false;state.selection=[];flushEdit();state.tool=tool;state.connectFrom=null;state.page='scene';if(tool!=='select')state.view='plan';if(redraw)render();else renderBuilderState()}
function finishConnection(a,b){
 const existing=p.edges.find(e=>(e.from.well===a&&e.to.well===b)||(e.from.well===b&&e.to.well===a));if(existing){setTool('select',false);showEdge(existing.id);return notify('Такое соединение уже есть. Для отдельной трубы используйте «Новое подключение» в карточке колодца.')}
 const free=id=>{const w=p.wells.find(w=>w.id===id);return w.ports.filter(port=>!linkedPort(w,port))},pa=free(a),pb=free(b);
 if(pa.length>1||pb.length>1){openEdgeModal(a);$('new-to').value=b;$('new-to').onchange();return}
 const before=clone(p);try{const e=connectWells(p,a,b,{fromPort:pa[0]?.id,toPort:pb[0]?.id});reconcileRectangularPorts(p,before,{onlyEdge:e.id,force:true});recordChange(before,'Соединить колодцы');setTool('select',false);persist();showEdge(e.id);notify('')}catch(error){p=before;notify(error.message)}
}
function openTransform(){
 const e=edge();if(!e)return;flushEdit();const before=clone(p),res=resolveEdge(p,e),fixed=e.waypoints.some(v=>v.invert!==null),degree=bearing(res,'from');let proposal=null;
 $('modal-content').innerHTML=`<div class="modal-heading"><h2>Геометрия участка</h2><button id="close-modal" class="icon-button">×</button></div><p class="compact-note">Начальный колодец ${esc(res.from.name)} фиксирован. Конечный ${esc(res.to.name)} перемещается. Способ изменения границ зон выбирается ниже.</p><label>Длина в плане, м<input id="transform-length" type="number" min="0.01" step="any" value="${number(res.length)}"></label><label>Направление от оси X, °<input id="transform-bearing" type="number" step="any" value="${number(degree)}"></label><label>Границы зон<select id="transform-zones"><option value="proportional">Масштабировать с длиной</option><option value="fixed">Сохранить расстояния от начала</option></select></label><label>Высотные отметки<select id="transform-mode"><option value="levels">Сохранить отметки</option><option value="grade">Задать уклон</option></select></label><label id="transform-grade-field" hidden>Уклон, ‰<input id="transform-grade" type="number" step="any" value="${(res.portA.invert-res.portB.invert)/res.length*1000}"></label><label id="transform-fixed-field" class="check-field" hidden><input id="transform-fixed" type="checkbox">Разрешить замену фиксированных отметок промежуточных точек</label><div id="transform-preview" role="status"></div><button id="apply-transform" class="button orange-button">Применить</button>`;
 const previewQueue=new CalculationQueue(),applyButton=$('apply-transform'),output=$('transform-preview');
 let timer;
 $('modal').addEventListener('close',()=>{clearTimeout(timer);previewQueue.close()},{once:true});
 const preview=()=>{
  clearTimeout(timer);
  proposal=null;
  applyButton.disabled=true;
  try{
   const candidate=clone(before);const mode=$('transform-mode').value==='grade',length=Number($('transform-length').value),bearingValue=Number($('transform-bearing').value);if(!$('transform-length').value||!$('transform-bearing').value)throw Error('Заполните длину и направление.');$('transform-grade-field').hidden=!mode;$('transform-fixed-field').hidden=!mode||!fixed;if(mode&&!$('transform-grade').value)throw Error('Заполните уклон.');const affected=transformEdge(candidate,e.id,{...(Math.abs(length-res.length)>1e-6?{length}:{}),...(Math.abs(bearingValue-degree)>1e-6?{bearing:bearingValue}:{}),zoneMode:$('transform-zones').value,...(mode?{grade:Number($('transform-grade').value),replaceFixed:$('transform-fixed').checked}:{})});reconcileRectangularPorts(candidate,before);
   proposal=candidate;
   output.textContent='Расчёт объёмов…';
   const ready=r=>{
    if(proposal!==candidate||!output.isConnected)return;
    output.textContent=(affected.length?'Также изменятся: '+affected.join(', ')+'. ':'Соседние участки не перемещаются. ')+(r.valid?'Выемка проекта: '+fmt(r.total.excavation,3)+' м³.':'Ошибки после изменения: '+r.errors.slice(0,2).join(' ')+' Изменение будет черновиком.');
    applyButton.disabled=false;
   };
   timer=setTimeout(()=>{
    const r=previewQueue.request(candidate,ready);
    if(r)ready(r);
   },150);
  }catch(error){output.textContent=error.message}
 };
 for(const id of ['transform-length','transform-bearing','transform-zones','transform-mode','transform-grade','transform-fixed'])$(id).oninput=preview;
 $('close-modal').onclick=()=>{$('modal').close()};$('apply-transform').onclick=()=>{if(!proposal||applyButton.disabled)return;p=proposal;recordChange(before,'Геометрия участка');$('modal').close();persist();render()};preview();$('modal').showModal();
}
function initializeConstructor(){
 const group=document.createElement('div');group.className='group-selection-tools';group.innerHTML='<button id="group-select" aria-pressed="false" title="Выбор нескольких объектов щелчками и рамкой">▧ Группа</button><span id="selection-count" aria-live="polite"></span><button id="copy-group" hidden>Копировать ветку</button><button id="clear-selection" hidden title="Снять выделение">×</button>';$('tool-select').parentElement.after(group);
 $('copy-group').onclick=()=>editRoute('copy',selectedEdges());
 $('group-select').onclick=()=>{state.groupMode=!state.groupMode;state.tool='select';state.view='plan';render()};$('clear-selection').onclick=()=>{state.selection=[];renderCanvas();renderBuilderState()};
const jointButton=document.createElement('button');jointButton.id='joint-info';jointButton.className='joint-info';jointButton.hidden=true;$('data-status').before(jointButton);jointButton.onclick=()=>{flushEdit();state.page='report';render()};
 state.view='plan';state.tool='select';state.inspectorOpen=true;if(p.edges.length){state.scale='edge';state.object='pipe'}else{state.scale='network';if(!p.wells.length)state.tool='well'}
 const zoomBar=document.createElement('div');zoomBar.id='scene-zoom3d';zoomBar.className='scene-zoom3d';zoomBar.title='Колесо — масштаб · Shift + перетаскивание — сдвиг';zoomBar.hidden=true;zoomBar.innerHTML='<button id="zoom3d-out" aria-label="Отдалить 3D" title="Отдалить">−</button><output id="zoom3d-value" aria-label="Масштаб 3D">100%</output><button id="zoom3d-in" aria-label="Приблизить 3D" title="Приблизить">+</button>';document.querySelector('.canvas-panel').append(zoomBar);$('zoom3d-out').onclick=()=>setZoom3d(state.zoom3d/1.25);$('zoom3d-in').onclick=()=>setZoom3d(state.zoom3d*1.25);
 const validation=document.createElement('section');validation.id='object-validation';validation.setAttribute('aria-live','polite');$('inspector').before(validation);validation.addEventListener('click',action);
 const toolbar=document.querySelector('.constructor-toolbar');toolbar.before($('notice'));$('notice').textContent='';
 $('tool-select').onclick=()=>setTool('select');$('undo').onclick=undoProject;$('redo').onclick=redoProject;$('cancel-tool').onclick=()=>setTool('select');$('fit-plan').onclick=()=>{planFrame=null;state.zoom=1;renderCanvas()};
 $('focus-object').onclick=()=>{try{planFrame=planObjectFrame(p,{kind:state.object==='well'?'well':'edge',id:state.object==='well'?state.wellId:state.edgeId});state.zoom=1;renderCanvas()}catch(error){notify(error.message)}};$('show-report').onclick=()=>{flushEdit();state.page=state.page==='report'?'scene':'report';render()};$('results-scope').onchange=ev=>{state.resultsScope=ev.target.value;renderResults()};
 $('project-info').onclick=()=>{$('project-details').hidden=!$('project-details').hidden;$('project-menu').open=false};
 document.addEventListener('focusin',ev=>beginEdit(ev.target));document.addEventListener('focusout',ev=>{if(editSession?.node===ev.target){flushEdit();setTimeout(syncInputs,0)}});
 document.addEventListener('keydown',ev=>{if(projectLibrary?.isOpen||$('library-dialog')?.open)return;if(ev.key==='Escape'){if(editSession){ev.preventDefault();const edit=editSession;editSession=null;p=clone(edit.before);clearTimeout(pending);if(edit.node.dataset.path){const value=pathGet(edit.node.dataset.path);if(edit.node.type==='checkbox')edit.node.checked=value;else edit.node.value=number(value)}persist();render();notify('Ввод отменён');return}if($('modal').open)return;if(drag){if(drag.before)p=drag.before;if(drag.kind==='box')state.selection=drag.base;drag=null;render();return}state.selection=[];state.groupMode=false;setTool('select');return}if(ev.ctrlKey||ev.metaKey){if($('modal').open)return;if(ev.key.toLowerCase()==='z'){if(['INPUT','TEXTAREA'].includes(ev.target.tagName))return;ev.preventDefault();ev.shiftKey?redoProject():undoProject()}else if(ev.key.toLowerCase()==='y'){if(['INPUT','TEXTAREA'].includes(ev.target.tagName))return;ev.preventDefault();redoProject()}}});
 const extra=document.createElement('details');extra.className='view-options';extra.innerHTML='<summary aria-label="Настройки вида">⋯</summary><div><button id="compare-views">Сравнить виды</button><div id="view-extra-controls"></div></div>';document.querySelector('.canvas-heading').append(extra);$('view-extra-controls').append($('show-soils').closest('label'),$('toggle-help'));$('compare-views').onclick=()=>{if(!edge())return;state.view='linked';state.tool='select';state.inspectorOpen=false;extra.open=false;render()};
 document.querySelectorAll('#project-menu button').forEach(button=>button.addEventListener('click',()=>{$('project-menu').open=false}));
}
const wi=()=>p.wells.findIndex(w=>w.id===state.wellId),ei=()=>p.edges.findIndex(e=>e.id===state.edgeId),well=()=>p.wells[wi()],edge=()=>p.edges[ei()];
let noticeTimer;function notify(s){clearTimeout(noticeTimer);$('notice').textContent=s;if(s)noticeTimer=setTimeout(()=>{$('notice').textContent=''},5000)}
function persist(){try{if(document.querySelector('[data-invalid-draft]'))throw Error('Незавершённый ввод');validateProject(p);if(projectLibrary?.active)projectLibrary.schedule(p);else $('save-state').textContent='Выберите схему'}catch(e){$('save-state').textContent='Есть незаполненные поля';}}
function number(value){return Number.isNaN(value)?'':typeof value==='number'&&Number.isFinite(value)?Number(value.toFixed(6)):value}
function field(label,path,value,{unit='',step='any',min,optional=false,readonly=false,type='number',command='',index='',part='',hint=''}={}){
 return `<label>${label}<div class="input-wrap"><input type="${type}" ${path?`data-path="${path}"`:''} ${command?`data-command="${command}" data-index="${index}" data-part="${part}"`:''} ${optional?'data-optional="true" placeholder="Авто"':''} ${readonly?'readonly':''} ${type==='number'?`step="${step}" ${min!==undefined?`min="${min}"`:''}`:'maxlength="180"'} value="${esc(value===null?'':number(value))}" aria-label="${esc(label)}">${unit?`<span>${unit}</span>`:''}</div>${hint?`<small class="field-hint">${hint}</small>`:''}</label>`;
}
function select(label,path,value,options){return `<label>${label}<select data-path="${path}" aria-label="${esc(label)}">${options.map(([v,l])=>`<option value="${esc(v)}" ${v===value?'selected':''}>${esc(l)}</option>`).join('')}</select></label>`}
function checkbox(label,path,value){return `<label class="check-field"><input type="checkbox" data-path="${path}" ${value?'checked':''}>${label}</label>`}
function block(title,body,open=true){return `<details class="inspector-block" ${open?'open':''}><summary>${title}</summary><div>${body}</div></details>`}
function linkedPort(w,port){return p.edges.find(e=>(e.from.well===w.id&&e.from.port===port.id)||(e.to.well===w.id&&e.to.port===port.id))}
function allSoils(){return p.soils.map(s=>[s.id,s.name])}
function pathGet(path){let target=p;for(const key of path.split('.'))target=target?.[key];return target}
function rememberLayers(path){const target=pathGet(path);layerUndo={target,data:structuredClone(target)}}
function replaceLayers(path,layers){const target=pathGet(path);target.splice(0,target.length,...layers)}
function moveLayerAt(path,from,to){flushEdit();const before=clone(p);try{const target=pathGet(path),next=moveLayer(target,from,to,path.startsWith('wells'));rememberLayers(path);replaceLayers(path,next);recordChange(before,'Порядок грунтов');persist();render()}catch(error){notify(error.message)}}
function layersEditor(layers,path,isWell=false){
 if(!layers.length)return `<div class="empty-soil-actions"><button class="button orange-button" data-action="add-layer" data-target="${path}">+ Добавить первый слой</button><button class="inline-add" data-action="catalog">Справочник грунтов</button></div>`;
 const thicknessMode=state.layerMode==='thickness';let thickness;try{thickness=layerThicknesses(layers,isWell)}catch{thickness=null}
 const thicknessField=(label,i,key)=>field(label,'',thickness?.[i]?.[key]??0,{unit:'м',command:'layer-thickness',index:i,part:key,min:.001}).replace('data-command=',`data-target="${path}" data-command=`);
 return `<div class="layer-tools"><div class="layer-mode" aria-label="Способ задания слоёв"><button data-action="layer-mode" data-id="thickness" class="${thicknessMode?'active':''}">Толщины</button><button data-action="layer-mode" data-id="depth" class="${!thicknessMode?'active':''}">Глубины</button></div><button class="text-button" data-action="undo-layers" data-target="${path}" ${history.undoLabel?'':'disabled'}>↶ Отменить</button></div><div class="soil-commands"><button data-action="catalog">Справочник грунтов</button>${!isWell?'<button data-action="apply-soils">Передать в колодцы</button>':''}</div><p class="layer-order-note">Сверху вниз · при переносе толщина сохраняется</p><div class="layer-stack">${layers.map((l,i)=>{const soil=p.soils.find(s=>s.id===l.soil),top=isWell?(layers[i-1]?.bottom||0):(layers[i-1]?.start||0);return `<article class="layer-row" data-layer-index="${i}" data-layer-path="${path}" style="--soil-color:${soil?.color||'#aaa'}"><div class="row-top"><button draggable="false" class="layer-handle" aria-label="Перетащить слой ${i+1}" title="Перетащить слой">⠿</button><span class="layer-dot" style="background:${soil?.color||'#aaa'}"></span><b>Слой ${i+1}</b><div class="layer-order-actions"><button data-action="move-layer" data-target="${path}" data-index="${i}" data-to="${i-1}" aria-label="Поднять слой ${i+1}" ${i===0?'disabled':''}>↑</button><button data-action="move-layer" data-target="${path}" data-index="${i}" data-to="${i+1}" aria-label="Опустить слой ${i+1}" ${i===layers.length-1?'disabled':''}>↓</button><button data-action="remove-layer" data-index="${i}" data-target="${path}" aria-label="Удалить слой ${i+1}" class="remove-layer">×</button></div></div>${select('Грунт',`${path}.${i}.soil`,l.soil,allSoils())}<div class="two">${isWell?(thicknessMode?thicknessField('Толщина',i,'bottom'):field('Нижняя граница',`${path}.${i}.bottom`,l.bottom,{unit:'м'})):(thicknessMode?thicknessField('В начале',i,'start')+thicknessField('В конце',i,'end'):field('Граница в начале',`${path}.${i}.start`,l.start,{unit:'м'})+field('Граница в конце',`${path}.${i}.end`,l.end,{unit:'м'}))}</div><p class="layer-depth" data-layer-depth="${i}">${isWell?'Глубина '+fmt(top)+'–'+fmt(l.bottom):'Низ слоя: '+fmt(l.start)+' → '+fmt(l.end)} м</p></article>`}).join('')}</div><button class="inline-add layer-add" data-action="add-layer" data-target="${path}">+ Добавить слой</button>`;
}
function renderTree(){
 $('tree-count').textContent=String(p.edges.length);
 $('tree').innerHTML=p.edges.map(e=>`<button class="tree-item ${state.scale!=='network'&&state.object==='pipe'&&state.edgeId===e.id?'selected':''}" data-action="edge" data-id="${esc(e.id)}"><span class="tree-edge-icon">↗</span><span>${esc(e.name)}<small>${fmt(result.edges[e.id]?.res?.length)} м · Ø ${fmt(e.diameter*1000,0)} мм</small></span>${result.edges[e.id]?.errors.length?'<i class="error-dot"></i>':''}</button>`).join('')+(!p.edges.length?'<p class="empty-hint">Нарисуйте трубу или поставьте колодцы.</p>':'')+`<details class="wells-group" ${p.edges.length?'':'open'}><summary>Узлы <span>${p.wells.length}</span></summary>${p.wells.map(w=>`<button class="tree-item ${state.scale==='object'&&state.object==='well'&&state.wellId===w.id?'selected':''}" data-action="well" data-id="${esc(w.id)}"><span class="tree-node-icon">${isPhysicalWell(w)?'○':'•'}</span><span>${esc(w.name)}<small>${fmt(w.ground,3)} м</small></span>${result.wells[w.id]?.errors.length?'<i class="error-dot"></i>':''}</button>`).join('')}</details>`;
}
function showNetwork(){flushEdit();state.scale='network';state.inspectorOpen=true;render()}
function showEdge(id){state.selection=[];flushEdit();if(state.edgeId!==id)state.ratio=.5;state.edgeId=id;state.object='pipe';state.scale='edge';state.inspectorOpen=true;state.page='scene';syncStationSection();render();$('inspector').scrollTop=0}
function showWell(id){state.selection=[];flushEdit();if(p.wells.find(w=>w.id===id)?.kind==='endpoint')state.view='plan';state.wellId=id;state.scale='object';state.object='well';state.inspectorOpen=true;state.inspectorTab='geometry';state.page='scene';const adjacent=p.edges.filter(e=>e.from.well===id||e.to.well===id);if(!adjacent.some(e=>e.id===state.edgeId))state.edgeId=adjacent[0]?.id;render();$('inspector').scrollTop=0}
function showPipe(){if(edge())showEdge(edge().id)}
function syncStationSection(){const e=edge(),res=e&&result?.edges[e.id]?.res;if(res)state.section=stationInfo(e,res,state.ratio).index}
function setStationRatio(ratio){state.ratio=clampRatio(ratio);const before=state.section;syncStationSection();renderCanvas();if(before!==state.section)renderInspector()}
function renderLinked(){
 const e=edge(),res=e&&result.edges[e.id]?.res;
 linkedPlanUnmap=null;
 if(!res||!Number.isFinite(res.length)||res.length<=0){for(const id of ['linked-plan','linked-profile','linked-section'])$(id).innerHTML='<text x="450" y="250" text-anchor="middle">Проверьте геометрию участка</text>';$('linked-metrics').textContent='Нет корректной геометрии.';return}
 try{const v=linkedViews(p,result,e,res,state.ratio,state.showSoils);$('linked-plan').innerHTML=v.plan;$('linked-profile').innerHTML=v.profile;$('linked-section').innerHTML=v.section;$('linked-metrics').innerHTML=v.metrics;linkedPlanUnmap=v.unmap;
 $('linked-distance').max=String(res.length);if(document.activeElement!==$('linked-distance'))$('linked-distance').value=number(state.ratio*res.length);$('linked-station').value=String(Math.round(state.ratio*1000));$('linked-position-value').textContent=fmt(state.ratio*res.length)+' / '+fmt(res.length)+' м';$('linked-section-title').textContent=fmt(state.ratio*res.length)+' м от '+res.from.name;
 }catch(error){$('linked-metrics').textContent=error.message;for(const id of ['linked-plan','linked-profile','linked-section'])$(id).innerHTML='<text x="450" y="250" text-anchor="middle">Проверьте параметры участка</text>'}
}
function renderCanvas(){
 const e=edge(),w=well(),isWell=state.scale==='object'&&state.object==='well';
 for(const name of ['network','edge','object'])$('scale-'+name).classList.toggle('active',state.scale===name);
 $('scale-edge').disabled=!e;$('scale-object').disabled=!e&&!w;
 const crumbs=['<button data-action="network">Трасса</button>'];if(state.scale!=='network'){if(!isWell&&e)crumbs.push(`<button data-action="edge" data-id="${esc(e.id)}">${esc(e.name)}</button>`);if(state.scale==='object')crumbs.push(`<span>${isWell?esc(w?.name||'Узел'):'Труба Ø '+fmt((e?.diameter||0)*1000,0)}</span>`)}
 $('breadcrumbs').innerHTML=crumbs.join('<i>/</i>');$('canvas-title').textContent=state.view==='plan'?'План трассы':isWell&&isPhysicalWell(w)&&state.view==='3d'?w?.name||'Колодец':e?.name||'Выберите участок';
 if(!e&&['profile','section','linked'].includes(state.view))state.view='plan';const views=[['plan','План'],...(e?[['profile','Профиль'],['section','Сечение']]:[]),...((e||isWell&&isPhysicalWell(w))?[['3d','3D']]:[])];
 $('view-buttons').innerHTML=views.map(([id,label])=>`<button data-action="view" data-id="${id}" class="${state.view===id?'active':''}">${label}</button>`).join('');
 $('context-actions').innerHTML=state.scale==='network'?'<span>Выберите участок или колодец на схеме</span>':isWell?`<span>${w?.ports.length||0} входов / выходов</span>`:e?`<button data-action="well" data-id="${esc(e.from.well)}">○ ${esc(p.wells.find(w=>w.id===e.from.well)?.name||'')}</button><button data-action="pipe">↗ Труба Ø ${fmt(e.diameter*1000,0)}</button><button data-action="well" data-id="${esc(e.to.well)}">○ ${esc(p.wells.find(w=>w.id===e.to.well)?.name||'')}</button>`:'';
 $('scene-zoom3d').hidden=state.view!=='3d';$('zoom3d-value').textContent=Math.round(state.zoom3d*100)+'%';$('zoom3d-out').disabled=state.zoom3d<=.5;$('zoom3d-in').disabled=state.zoom3d>=6;
 if(document.activeElement!==$('zoom'))$('zoom').value=Number((state.zoom*100).toPrecision(7));$('station-control').hidden=state.view!=='section';$('orbit-controls').hidden=state.view!=='3d';$('zoom-control').hidden=state.view!=='plan';$('station').value=String(Math.round(state.ratio*1000));
 $('angle').value=String(state.yaw);$('pitch').value=String(state.pitch);$('yaw-value').textContent=Math.round(state.yaw)+'°';$('pitch-value').textContent=Math.round(state.pitch)+'°';$('show-soils').checked=state.showSoils;
 const linked=state.scale!=='network'&&!isWell&&state.view==='linked';$('linked-views').hidden=!linked;$('network-scene').hidden=linked;document.querySelector('.studio-layout').classList.toggle('linked-layout',linked);document.querySelector('.studio-layout').classList.toggle('inspector-open',state.inspectorOpen);
 $('display-options').hidden=true;$('display-options').querySelector('[data-action="edit-bedding"]').hidden=isWell;
 $('network-scene').classList.toggle('orbit-scene',state.view==='3d');
 $('canvas-legend').innerHTML=state.view!=='plan'&&state.scale!=='network'&&state.showSoils?p.soils.map(s=>`<span><i style="background:${s.color}"></i>${esc(s.name.split(' · ')[0])}</span>`).join(''):'<span><i style="background:#fd6017"></i>Труба</span><span><i style="background:#8297a7"></i>Колодец / футляр</span><span><i style="background:#decaa4"></i>Подготовка</span>';
 let html='',caption='';
 try{
  validateProject(p);
  if(state.view!=='plan'){const problems=(result.issues||[]).filter(v=>v.severity==='error'&&v.code!=='rect-port-normal'&&v.tab!=='soils'&&v.kind===(isWell?'well':'edge')&&v.objectId===(isWell?w?.id:e?.id));if(problems.length)throw Error('Исправьте геометрию объекта — подробности в параметрах.')}
  if(state.view==='plan'){const plan=drawPlan(p,movingGeometry()?{edges:{}}:result,state.scale==='network'?null:{kind:state.object==='well'?'well':'edge',id:state.object==='well'?state.wellId:state.edgeId,issueFocus:state.issueFocus},state.zoom,drag?.frame||planFrame);html=plan.html;const groupNodes=selectionNodes(p,state.selection);for(const e of p.edges.filter(e=>state.selection.includes(selectionKey('edge',e.id)))){const pts=[p.wells.find(w=>w.id===e.from.well),...e.waypoints,p.wells.find(w=>w.id===e.to.well)].map(v=>plan.project(v.x,v.y).join(',')).join(' ');html+=`<polyline points="${pts}" fill="none" stroke="#1689b9" stroke-width="3" stroke-dasharray="7 4" pointer-events="none"/>`}for(const w of p.wells.filter(w=>groupNodes.has(w.id))){const q=plan.project(w.x,w.y);html+=`<circle cx="${q[0]}" cy="${q[1]}" r="22" fill="none" stroke="#1689b9" stroke-width="2.5" stroke-dasharray="5 3" pointer-events="none"/>`}lastPlanHTML=html;planTransform=plan.unmap;planFrame=plan.frame;planProject=plan.project;caption='Колесо — масштаб к курсору; фон — перемещение. Координаты в метрах. Перемещение узла меняет длины связанных участков; отметки высоты сохраняются.'}
  else if(isWell&&w&&isPhysicalWell(w)&&state.view==='3d'){html=drawWell(p,w,{yaw:state.yaw,pitch:state.pitch,showSoils:state.showSoils,zoom:state.zoom3d,panX:state.pan3dX,panY:state.pan3dY},state.view==='plan');caption='Вращайте мышью или ползунками. Цветные полосы — грунты котлована; оранжевым показаны подключения.'}
  else if(linked){renderLinked();caption='Оранжевые маркеры связывают одну точку на плане, профиле и сечении. Выбирайте точку щелчком по плану или профилю, ползунком или расстоянием в метрах.'}
  else if(e){const res=result.edges[e.id]?.res;if(!res)throw Error('Проверьте связи участка.');html=state.view==='profile'?drawProfile(p,e,res,state.showSoils,state.ratio):state.view==='section'?drawSection(p,e,res,state.ratio,state.showSoils):drawEdge3d(p,e,res,{yaw:state.yaw,pitch:state.pitch,showSoils:state.showSoils,ratio:state.ratio,zoom:state.zoom3d,panX:state.pan3dX,panY:state.pan3dY});$('station-value').textContent=fmt(state.ratio*res.length)+' м';caption=state.view==='3d'?'Вращение мышью: влево/вправо — поворот, вверх/вниз — наклон. Колесо — масштаб, Shift + перетаскивание — сдвиг. Продольная длина условная.':state.view==='profile'?'Сплошная линия — поверхность; пунктир — дно траншеи; оранжевым — труба. Высоты имеют отдельный масштаб.':'Сечение по вертикальной плоскости. Грунты показаны по заданным границам; привозные материалы выделены отдельно.'}
 }catch(error){if(linked){$('linked-views').hidden=true;$('network-scene').hidden=false}html=state.view==='plan'&&lastPlanHTML?lastPlanHTML+'<text x="450" y="28" text-anchor="middle" class="axis-note" pointer-events="none">Незавершённый ввод — показан предыдущий план</text>':`<text x="450" y="250" text-anchor="middle">${esc(error.message)}</text>`}
 $('network-scene').innerHTML=html;$('network-scene').setAttribute('aria-label',$('canvas-title').textContent+' · '+state.view);$('canvas-caption').textContent=caption;renderSoilSummary();$('bedding-shortcut').hidden=true;renderBuilderState();
}
function selectedResult(){return state.resultsScope==='project'||state.scale==='network'?{r:result.total,errors:result.errors,label:'Весь проект'}:state.scale==='object'&&state.object==='well'&&isPhysicalWell(well())?{r:result.wells[state.wellId],errors:result.wells[state.wellId]?.errors||[],label:well()?.name}:{r:result.edges[state.edgeId],errors:result.edges[state.edgeId]?.errors||[],label:edge()?.name}}
function renderReport(){
 $('sections-report').innerHTML=result.pending?'<p role="status">Расчёт объёмов…</p>':reportTable(p,result,state.scale!=='network'&&!(state.scale==='object'&&state.object==='well')?state.edgeId:null);
}
function showPendingVolumes(message){
 $('data-status').textContent=message;
 $('data-status').classList.remove('invalid');
 $('joint-info').hidden=true;
 $('volume-details').replaceChildren();
 $('volume-cards').innerHTML='<article class="volume-card orange"><span>Выемка грунта</span><strong>— <small>м³</small></strong></article><article class="volume-card dark"><span>Обратная засыпка</span><strong>— <small>м³</small></strong></article>';
}
function renderResults(){
 if(state.page==='report')renderReport();
 if(result.pending){
  showPendingVolumes('Расчёт объёмов…');
  $('diagnostics').replaceChildren();
  $('results-scope').querySelector('[value="selection"]').disabled=state.scale==='network';
  $('results-scope').value=state.scale==='network'?'project':state.resultsScope;
  return;
 }
 const {r,errors,label}=selectedResult(),valid=r&&!errors.length&&p.wells.length>0;$('results-scope').querySelector('[value="selection"]').disabled=state.scale==='network';$('results-scope').value=state.scale==='network'?'project':state.resultsScope;$('data-status').textContent=!p.wells.length?'Добавьте трубу или колодец':valid?(result.valid?'Предварительный расчёт':'Есть замечания по проекту'):'Нужны исходные данные';$('data-status').classList.toggle('invalid',p.wells.length>0&&(!valid||!result.valid));const checks=uniqueIssues(result.issues||[]),missing=checks.filter(isSoilCoverage),inputErrors=checks.filter(v=>v.severity==='error'&&!isCalculationLimit(v));if(missing.length)$('data-status').textContent='Заполните грунты · '+missing.length;else if(!inputErrors.length&&checks.some(isCalculationLimit))$('data-status').textContent='Общая выемка пока не рассчитывается';$('data-status').classList.toggle('invalid',inputErrors.length>0);if(result.preview)$('data-status').textContent='Предпросмотр · отпустите для точного расчёта';
 const shared=state.scale!=='network'&&state.object!=='well'?result.edges[state.edgeId]?.sharedExcavation||0:0;const jointVolume=(result.joints||[]).reduce((n,v)=>n+v.excavation,0);$('volume-cards').innerHTML=`<article class="volume-card orange"><span>Выемка грунта</span><strong>${valid?fmt(r.excavation,3):'—'} <small>м³</small></strong><p>${esc(label||'')}${shared?' · без общей части стыков':''}</p></article><article class="volume-card dark"><span>Обратная засыпка</span><strong>${valid?fmt(r.backfill,3):'—'} <small>м³</small></strong><p>После вычета конструкций и материалов</p></article>`;
 const joinButton=$('joint-info');joinButton.hidden=!(result.joints||[]).length;joinButton.textContent='Стыки: '+(result.joints||[]).length;joinButton.title='Общая выемка '+fmt(jointVolume,3)+' м³ учтена один раз в ведомости.'+(shared?' Для выбранного участка общая часть показана отдельно.':'');const issuesOpen=$('diagnostics').querySelector('details')?.open||false;$('diagnostics').innerHTML=diagnosticsHTML(p,result.issues||[]);const issueDetails=$('diagnostics').querySelector('details');if(issueDetails)issueDetails.open=issuesOpen;
 $('volume-details').innerHTML=valid?`<dl class="detail-metrics"><div><dt>Вытеснение конструкциями / трубами</dt><dd>${fmt(r.pipe||r.occupied,3)} м³</dd></div><div><dt>Привозные материалы</dt><dd>${fmt(r.fill,3)} м³</dd></div>${r.excluded!==undefined?`<div><dt>Исключено в пределах котлованов</dt><dd>${fmt(r.excluded,3)} м³</dd></div>`:''}${r.bedding!==undefined?`<div><dt>Подушка</dt><dd>${fmt(r.bedding,3)} м³</dd></div><div><dt>Боковая засыпка</dt><dd>${fmt(r.around,3)} м³</dd></div><div><dt>Защитный слой</dt><dd>${fmt(r.protection,3)} м³</dd></div>`:''}<div><dt>Невязка баланса</dt><dd>${fmt(r.excavation-r.backfill-(r.pipe||r.occupied||0)-r.fill,6)} м³</dd></div></dl><div class="soil-volume-list">${p.soils.map(s=>`<div><span><i style="background:${s.color}"></i>${esc(s.name)} <small>${esc(s.group)} гр.</small></span><strong>${fmt(r.soils?.[s.id]||0,3)} м³</strong></div>`).join('')}</div><p class="input-hint">Объёмы получены численно. Общая часть траншей учтена один раз в строках стыков ведомости.</p>`:'<p class="input-hint">Исправьте параметры, чтобы получить подтверждённые объёмы.</p>';
}
function renderValidation(){
 const kind=state.scale==='object'&&state.object==='well'?'well':'edge',id=kind==='well'?state.wellId:state.edgeId;
 const all=uniqueIssues(result.issues||[]),issues=all.filter(v=>v.kind===kind&&v.objectId===id||v.related?.includes(id)),errors=issues.filter(v=>v.severity==='error'&&!isCalculationLimit(v)&&!isSoilCoverage(v)),limits=issues.filter(isCalculationLimit),warnings=issues.filter(v=>v.severity==='warning');
 $('object-validation').innerHTML=state.scale==='network'?'':soilTasksHTML(p,issues.filter(v=>v.kind===kind&&v.objectId===id))+errors.slice(0,2).map(v=>v.code==='rect-port-normal'?portIssueCard(v):issueButton(p,v)).join('')+(errors.length>2?`<details><summary>Другие ошибки: ${errors.length-2}</summary>${errors.slice(2).map(v=>issueButton(p,v)).join('')}</details>`:'')+(limits.length?`<details class="calculation-limits"><summary>Ограничение расчёта · ${limits.length}</summary>${limits.map(v=>issueButton(p,v)).join('')}</details>`:'')+(warnings.length?`<details><summary>Замечания: ${warnings.length}</summary>${warnings.map(v=>issueButton(p,v)).join('')}</details>`:'');
 markValidationFields($('inspector'),p,state,result.issues||[]);
 const guidance=$('inspector').querySelector('.soil-guidance');
 if(guidance){
  const issue=result.issues.find(v=>isSoilCoverage(v)&&v.kind===kind&&v.objectId===id);
  const required=issue&&soilRequirement(p,issue);
  guidance.hidden=!required;
  if(required)guidance.querySelector('strong').textContent='Нужны грунты до '+fmt(required.depth)+' м';
 }
 const e=edge(),res=e&&result.edges[e.id]?.res,s=e?.sections[state.section],node=$('section-relationships');
 if(node&&res&&s){const a=crossSection(e,res,s,s.a*res.length),b=crossSection(e,res,s,s.b*res.length);node.textContent=s.method==='trench'?'Поверху: '+fmt(a.top)+' → '+fmt(b.top)+' м · глубина: '+fmt(a.depth)+' → '+fmt(b.depth)+' м':''}
 const grade=$('inspector').querySelector('[data-derived="grade"]');if(grade&&res)grade.textContent=fmt(res.length)+' м / '+fmt((res.portA.invert-res.portB.invert)/res.length*1000,2)+' ‰';
}
function renderInspector(){const title=$('inspector-title').textContent,open=new Map([...$('inspector').querySelectorAll('details.inspector-block')].map(v=>[v.querySelector('summary').textContent,v.open]));renderInspectorContent();if(title===$('inspector-title').textContent)for(const v of $('inspector').querySelectorAll('details.inspector-block')){const key=v.querySelector('summary').textContent;if(open.has(key))v.open=open.get(key)}renderValidation()}
function renderInspectorContent(){
 const isWell=state.scale==='object'&&state.object==='well',target=isWell?well():edge(),count=target?.layers.length||0;if(isWell&&target&&!isPhysicalWell(target)){renderEndpointInspector();return}
 const tabs=isWell?[['geometry','Колодец'],['excavation','Котлован'],['bedding','Засыпка'],['soils','Грунты']]:[['geometry','Труба'],['trench','Траншея'],['bedding','Засыпка'],['soils','Грунты']];if(!tabs.some(v=>v[0]===state.inspectorTab))state.inspectorTab='geometry';
 $('inspector-tabs').innerHTML=tabs.map(([id,label])=>`<button data-action="inspector-tab" data-id="${id}" aria-pressed="${state.inspectorTab===id}" class="${state.inspectorTab===id?'active':''}">${label}${id==='soils'?` <span>${count}</span>`:''}</button>`).join('');
 if(state.scale!=='network'&&state.inspectorTab==='bedding'&&target){if(isWell)renderWellBackfill();else renderBeddingInspector();return}
 if(state.scale!=='network'&&isWell&&state.inspectorTab==='excavation'){renderWellPit();return}
 if(state.scale!=='network'&&state.inspectorTab==='soils'&&target){
  $('inspector-title').textContent=target.name;$('inspector-kind').textContent='СЛОИ ГРУНТА';
  const path=isWell?'wells.'+wi()+'.layers':'edges.'+ei()+'.layers';
  $('inspector').innerHTML='<div class="soil-guidance" hidden><strong></strong><p>Добавьте слои и задайте толщину по данным геологии.</p></div>'+layersEditor(target.layers,path,isWell)+(isWell?'':'<div class="soil-view-actions"><button data-action="view" data-id="section">Показать сечение</button><button data-action="view" data-id="profile">Показать профиль</button></div>');return;
 }
 if(state.scale==='network'){$('inspector-title').textContent='Свойства';$('inspector-kind').textContent='';$('inspector-tabs').innerHTML='';$('inspector').innerHTML='<p class="empty-properties">Выберите элемент на плане или поставьте колодец.</p>';return}
 if(state.scale==='object'&&state.object==='well'){renderWellInspector();return}
 renderEdgeInspector();
}
function syncLayerDepths(){
 const target=state.scale==='object'&&state.object==='well'?well():edge();if(!target)return;const isWell=state.scale==='object'&&state.object==='well';
 for(const node of $('inspector').querySelectorAll('[data-layer-depth]')){const i=Number(node.dataset.layerDepth),l=target.layers[i];if(l)node.textContent=isWell?'Глубина '+fmt(target.layers[i-1]?.bottom||0)+'–'+fmt(l.bottom)+' м':'Низ слоя: '+fmt(l.start)+' → '+fmt(l.end)+' м'}
 const undo=$('inspector').querySelector('[data-action="undo-layers"]');if(undo)undo.disabled=!history.undoLabel;
}
function sectionChips(e,res){return `<div class="section-chips bedding-chips">${e.sections.map((s,i)=>`<button data-action="section" data-index="${i}" class="${state.section===i?'active':''}">${i+1}<small>${fmt(s.a*res.length,1)}–${fmt(s.b*res.length,1)} м</small></button>`).join('')}</div>`}
function beddingMetricsHTML(){const r=result.edges[edge()?.id];return `<h3>Материалы по участку, м³</h3><dl><div><dt>Подушка</dt><dd>${fmt(r?.bedding,3)}</dd></div><div><dt>Боковая обсыпка</dt><dd>${fmt(r?.around,3)}</dd></div><div><dt>Защитный слой</dt><dd>${fmt(r?.protection,3)}</dd></div></dl>`}
function renderBeddingMetrics(){const pipeSketch=$('pipe-parameters-sketch'),route=edge(),resolved=route&&result.edges[route.id]?.res;if(pipeSketch&&resolved)pipeSketch.innerHTML=pipeParametersSketch(route,resolved);const trenchSketch=$('trench-parameters-sketch'),zone=route?.sections[state.section];if(trenchSketch&&resolved&&zone)trenchSketch.innerHTML=trenchParametersSketch(route,zone,crossSection(route,resolved,zone,state.ratio*resolved.length));const sketch=$('well-parts-sketch');if(sketch&&well())sketch.innerHTML=wellPartsSketch(well(),wellGeometry(well(),p));const pitSketch=$('well-pit-sketch');if(pitSketch&&well())pitSketch.innerHTML=wellPitSketch(well(),wellGeometry(well(),p));const pitNote=$('inspector').querySelector('[data-pit-dimensions]');if(pitNote&&well())pitNote.textContent=pitSizeNote(wellGeometry(well(),p));const total=$('fill-totals'),isWell=state.object==='well'&&state.scale==='object',r=isWell?result.wells[well()?.id]:result.edges[edge()?.id];if(total)total.innerHTML=fillTotals(r,!!r&&!r.errors.length);const neck=$('inspector').querySelector('[data-derived="neck-auto"]');if(neck&&well())neck.textContent=fmt(wellGeometry(well(),p).neckHeight)+' м';const node=$('bedding-metrics');if(node)node.innerHTML=beddingMetricsHTML();const e=edge(),res=e&&result.edges[e.id]?.res,s=e?.sections[state.section];if(e&&res&&s&&$('bedding-detail'))$('bedding-detail').innerHTML=beddingDetail(e,res,s)}
function beddingDetail(e,res,s){
 const c=crossSection(e,res,s,state.ratio*res.length),radius=c.radius,th=s.bedding,scale=Math.min(220/Math.max(c.width,2*radius+.4),155/Math.max(.3,2*radius+th)),cx=160,base=210,axis=base-(th+radius)*scale,yTop=base-th*scale,bedTop=(c.width+(c.left+c.right)*th)*scale;
 return `<svg viewBox="0 0 320 280" aria-label="Узел основания трубы" role="img"><defs><pattern id="bedding-hatch" width="9" height="9" patternUnits="userSpaceOnUse"><rect width="9" height="9" fill="${beddingColor(s)}"/><path d="M0 9L9 0" stroke="#ae8137" stroke-width="1"/></pattern></defs><path d="M30 ${base}H290" stroke="#89939e" stroke-width="2"/><polygon points="${cx-c.width*scale/2},${base} ${cx+c.width*scale/2},${base} ${cx+bedTop/2},${yTop} ${cx-bedTop/2},${yTop}" fill="url(#bedding-hatch)" stroke="#a97725"/><circle cx="160" cy="${axis}" r="${radius*scale}" fill="${s.casing?'#d9e2e9':'#f97316'}" stroke="#465c6a" stroke-width="2"/>${s.casing?`<circle cx="160" cy="${axis}" r="${e.diameter/2*scale}" fill="#f97316" stroke="#b94d13"/>`:''}<path d="M40 ${yTop}H20V${base}H40" fill="none" stroke="#aa641b" stroke-width="2"/><text x="22" y="${yTop-10}" class="bed-thickness-label">h = ${fmt(th,2)} м</text><text x="160" y="245" text-anchor="middle">${th>0?esc(s.beddingMaterial||'ЩПС'):'Без искусственной подушки'} · b = ${fmt(c.width)} м</text></svg>`;
}
const taskCard=(title,body)=>`<section class="task-card"><h3>${title}</h3>${body}</section>`;
function backfillControls(target,base){return select('Чем засыпать',base+'.backfillSource',target.backfillSource||'excavated',[['excavated','Вынутый грунт'],['imported','Привозной материал']])+(target.backfillSource==='imported'?field('Материал засыпки',base+'.backfillMaterial',target.backfillMaterial||'Песок',{type:'text',hint:'Например: песок или песчано-гравийная смесь.'}):'')}
function fillTotals(r,valid){const n=v=>valid&&!result.pending?fmt(v,2):'—';return `<section class="fill-totals" aria-label="Объёмы засыпки"><h3>Потребуется для засыпки</h3><dl><div><dt>Всего заполнения</dt><dd>${n((r?.backfill||0)+(r?.fill||0))} м³</dd></div><div><dt>Из вынутого грунта</dt><dd>${n(r?.nativeBackfill)} м³</dd></div><div><dt>Привозной материал</dt><dd>${n((r?.fill||0)+(r?.importedBackfill||0))} м³<small>${r?.pad!==undefined?'с подготовкой':'с подушкой и обсыпкой'}</small></dd></div></dl><p>В общих стыках объёмы показаны отдельно в ведомости.</p></section>`}
function fillSketch(well=false){return `<div class="fill-sketch" role="img" aria-label="Зоны обратной засыпки: подушка, обсыпка и оставшаяся засыпка"><svg viewBox="0 0 320 160"><path d="M25 15L110 145H210L295 15Z" fill="#dfd0b5" stroke="#9faeae"/><path d="M90 114L110 145H210L230 114Z" fill="#dbb56c"/>${well?'<rect x="125" y="35" width="70" height="97" fill="#f6f8fa" stroke="#5b788c" stroke-width="2"/><rect x="145" y="15" width="30" height="25" fill="#f6f8fa" stroke="#5b788c"/>':'<path d="M72 88L105 136H215L248 88Z" fill="#f4e5bd"/><circle cx="160" cy="113" r="20" fill="#f96a22" stroke="#375269" stroke-width="3"/>'}<text x="160" y="${well?65:48}" text-anchor="middle" fill="${well?'#375269':'#6c5d42'}" font-size="13">${well?'Колодец':'3 · Засыпка'}</text><text x="${well?260:260}" y="105" text-anchor="middle" fill="#6c5d42" font-size="12">${well?'Засыпка':'2'}</text><text x="160" y="155" text-anchor="middle" font-size="12" fill="#92651e">1 · Подушка</text></svg></div>`}
function renderBeddingInspector(){
 const e=edge(),res=e&&result.edges[e.id]?.res;if(!e||!res)return;const i=Math.min(state.section,e.sections.length-1),s=e.sections[i],base='edges.'+ei()+'.sections.'+i,r=result.edges[e.id];
 $('inspector-title').textContent=e.name;$('inspector-kind').textContent='ЗАСЫПКА ТРУБЫ';
 const bed=`<div class="two">${select('Материал',base+'.beddingMaterial',s.beddingMaterial||'ЩПС',[['ЩПС','ЩПС'],['Песок','Песок'],['Щебень','Щебень'],['Другой материал','Другой материал']])}${field('Толщина подушки',base+'.bedding',s.bedding,{unit:'м',min:0})}</div>`;
 const around=checkbox('Привозная обсыпка вокруг трубы',base+'.around',s.around)+(s.around?field('Материал обсыпки',base+'.aroundMaterial',s.aroundMaterial||'Песок',{type:'text'})+field('Слой над верхом '+(s.casing?'футляра':'трубы'),base+'.protection',s.protection,{unit:'м',min:0}):'');
 $('inspector').innerHTML=(e.sections.length>1?sectionChips(e,res):'')+(s.method!=='trench'?'<p class="model-warning">На этой зоне труба на опорах. Подушка и обсыпка не учитываются.</p>':taskCard('Засыпка до поверхности',backfillControls(e,'edges.'+ei()))+fillSketch()+block('1. Подушка · '+(s.bedding?esc(s.beddingMaterial||'ЩПС')+', '+fmt(s.bedding)+' м':'без подушки'),bed,false)+block('2. Обсыпка · '+(s.around?esc(s.aroundMaterial||'Песок')+', над трубой '+fmt(s.protection)+' м':'не задана'),around,false))+`<div id="fill-totals">${fillTotals(r,!r?.errors.length)}</div>`+block('Расчёт по материалам',`<section id="bedding-metrics" class="bedding-metrics">${beddingMetricsHTML()}</section>`,false);
}
function renderWellBackfill(){const w=well(),r=result.wells[w.id],base='wells.'+wi();$('inspector-title').textContent=w.name;$('inspector-kind').textContent='ЗАСЫПКА КОЛОДЦА';$('inspector').innerHTML=taskCard('Засыпка вокруг колодца',backfillControls(w,base))+fillSketch(true)+block('Подготовка под днищем · '+fmt(w.pad)+' м',`<div class="two">${field('Толщина подготовки',base+'.pad',w.pad,{unit:'м',min:0})}${field('Выпуск за днище',base+'.padMargin',w.padMargin,{unit:'м',min:0})}</div>`,false)+`<div id="fill-totals">${fillTotals(r,!r?.errors.length)}</div><button class="inline-add" data-action="inspector-tab" data-id="excavation">Размеры котлована →</button>`}
function pitSizeNote(g){return `Внизу ${fmt(g.width)} × ${fmt(g.length)} м · поверху ${fmt(g.topW)} × ${fmt(g.topL)} м`}
function renderWellPit(){const w=well(),g=wellGeometry(w,p),base='wells.'+wi();$('inspector-title').textContent=w.name;$('inspector-kind').textContent='КОТЛОВАН';$('inspector').innerHTML=`<div id="well-pit-sketch" class="parameter-sketch">${wellPitSketch(w,g)}</div>`+taskCard('Сколько места оставить вокруг колодца',field('Зазор для работ с каждой стороны',base+'.pitMargin',w.pitMargin,{unit:'м',min:0,hint:'Расстояние от края днища до стенки котлована внизу.'})+field('Наклон стенок котлована',base+'.pitSlope',w.pitSlope,{unit:'м/м',min:0,hint:'0 — вертикально. 0,5 — отступ на 0,5 м на каждый метр глубины.'})+`<div class="derived"><span>Глубина с подготовкой</span><strong data-derived="pit-depth">${fmt(g.depth)} м</strong></div><p class="task-note" data-pit-dimensions>${pitSizeNote(g)}</p>`)+block('Координаты колодца на плане',`<div class="two">${field('Координата X',base+'.x',w.x,{unit:'м'})}${field('Координата Y',base+'.y',w.y,{unit:'м'})}</div><p class="task-note">То же, что перенос колодца мышью на плане.</p>`,false)}
function wallPicker(e,w){const port=rectangularPort(p,w,e),angle=nodeAngle(p,w),segments=[[143,40,143,110,158,75],[57,40,143,40,100,26],[57,40,57,110,42,75],[57,110,143,110,100,130]],bearing=pipeExitBearing(p,e,w.id)*Math.PI/180;return `<section class="wall-picker" data-port-picker="${esc(w.id)}" data-port-edge="${esc(e.id)}"><h4>${esc(w.name)} · стена выхода</h4><p class="port-selection-note">${port.valid?'Стена '+(port.wall+1)+' · выход под 90°':'Нажмите стену — труба встанет под 90°'}</p><svg viewBox="0 0 200 150" aria-label="Выбор стены ${esc(w.name)}"><g transform="rotate(${-angle} 100 75)"><rect x="57" y="40" width="86" height="70" fill="#fff" stroke="#9db0be"/>${segments.map(([x1,y1,x2,y2,tx,ty],i)=>`<g data-action="choose-wall" data-well-id="${esc(w.id)}" data-edge-id="${esc(e.id)}" data-wall="${i}" role="button" tabindex="0" aria-label="Стена ${i+1} колодца ${esc(w.name)}" class="wall-pick"><line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="transparent" stroke-width="24"/><line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="${port.valid&&port.wall===i?'#f97316':'#7590a6'}" stroke-width="6"/><text x="${tx}" y="${ty}" text-anchor="middle" font-size="14" fill="#31536c" transform="rotate(${angle} ${tx} ${ty})">${i+1}</text></g>`).join('')}</g><line x1="100" y1="75" x2="${100+70*Math.cos(bearing)}" y2="${75-70*Math.sin(bearing)}" stroke="${port.valid?'#f97316':'#d34f3d'}" stroke-width="3" pointer-events="none"/><circle cx="100" cy="75" r="4" fill="#31536c"/></svg><div class="wall-buttons">${[0,1,2,3].map(i=>`<button data-action="choose-wall" data-well-id="${esc(w.id)}" data-edge-id="${esc(e.id)}" data-wall="${i}" aria-pressed="${port.wall===i&&port.valid}" class="${port.wall===i&&port.valid?'active':''}">Стена ${i+1}<small>90°</small></button>`).join('')}</div><p class="port-selection-note">Выбор стены выпрямит и повернёт всю трубу. Её второй конец переместится.</p></section>`}
function portIssueCard(issue){const w=p.wells.find(v=>v.id===(issue.kind==='well'?issue.objectId:issue.related?.[0])),e=p.edges.find(v=>v.id===(issue.kind==='edge'?issue.objectId:issue.related?.[0]));if(!w||!e)return issueButton(p,issue);const port=rectangularPort(p,w,e);return `<div class="port-repair"><b>${esc(w.name)} · подключение трубы</b><p>${esc(e.name)}: труба входит наискосок (отклонение ${fmt(port.error,1)}°). Можно повернуть колодец или всю прямую трубу.</p><div class="port-repair-actions"><button data-action="pick-wall" data-well-id="${esc(w.id)}" data-edge-id="${esc(e.id)}">Выбрать стену</button><button data-action="align-well" data-well-id="${esc(w.id)}" data-edge-id="${esc(e.id)}" data-wall="${port.wall}">Повернуть колодец к трубе</button></div></div>`}
function exitAngleField(e,w,label='Направление трубы от X'){
 if(isPhysicalWell(w)&&w.shape==='rect')return wallPicker(e,w);

 let angle;try{angle=pipeExitBearing(p,e,w.id)}catch{angle=0}return field(label,'',angle,{unit:'°',command:'pipe-exit',index:w.id,part:e.id,hint:'В плане, против часовой стрелки от X. Другой конец поворачивается.'});
}
function junctionAnglesHTML(w){const pairs=junctionAngles(p,w);return pairs.length?'<dl class="junction-pairs">'+pairs.map(v=>`<div><dt>${esc(v.a.edge.name)}<br>${esc(v.b.edge.name)}</dt><dd>${fmt(v.angle,1)}°</dd></div>`).join('')+'</dl>':'<p class="compact-note">Угол появится после подключения двух труб.</p>'}
function renderEndpointInspector(){const w=well(),base='wells.'+wi();$('inspector-tabs').innerHTML='';$('inspector-title').textContent=w.name;$('inspector-kind').textContent='СВОБОДНЫЙ КОНЕЦ';$('inspector').innerHTML=block('Положение',field('Обозначение',base+'.name',w.name,{type:'text'})+field('Земля',base+'.ground',w.ground,{unit:'м'})+field('X',base+'.x',w.x,{unit:'м'})+field('Y',base+'.y',w.y,{unit:'м'}))+block('Трубы',w.ports.map((v,i)=>field('Наружный низ трубы',base+'.ports.'+i+'.invert',v.invert,{unit:'м'})+(linkedPort(w,v)?`<button data-action="edge" data-id="${esc(linkedPort(w,v).id)}" class="inline-add">Открыть трубу →</button>`:'')).join(''))+'<button class="button delete-button" data-action="delete-well">Удалить точку</button>'}
function rotationEditor(w,base){return `<div class="parameter-sketch">${rotationSketch(nodeAngle(p,w))}</div>`+'<div class="two"><button class="inline-add" data-action="quarter-turn" data-direction="-1">↶ На 90° влево</button><button class="inline-add" data-action="quarter-turn" data-direction="1">↷ На 90° вправо</button></div>'+select('Как поворачивать',base+'.rotationMode',w.rotationMode||'manual',[['manual','Угол задаю вручную'],['pipe','Подстраивать под трубу']])+(w.rotationMode==='pipe'?select('К какой трубе привязать',base+'.rotationEdge',w.rotationEdge||p.edges.find(e=>e.from.well===w.id||e.to.well===w.id)?.id||'',[['','Выбрать автоматически'],...p.edges.filter(e=>e.from.well===w.id||e.to.well===w.id).map(e=>[e.id,e.name])])+block('Точный угол относительно трубы',field('Доворот от трубы',base+'.rotation',w.rotation||0,{unit:'°'}),false):field('Угол колодца на плане','',nodeAngle(p,w),{unit:'°',command:'well-direction',hint:'0° — стороны параллельны осям X и Y.'}))+'<p class="task-note">Поворачивается колодец. Выход трубы — через центр выбранной стены под 90°.</p>'}
function renderWellInspector(){
 const w=well(),base='wells.'+wi(),g=wellGeometry(w,p);if(!w)return;$('inspector-title').textContent=w.name;$('inspector-kind').textContent='КОЛОДЕЦ';
 const size=field('Название колодца',base+'.name',w.name,{type:'text'})+select('Форма в плане',base+'.shape',w.shape,[['round','Круглый'],['rect','Прямоугольный']])+(w.shape==='round'?field('Диаметр внутри',base+'.diameter',w.diameter,{unit:'м',hint:'Чистый размер, без толщины стенок.'}):`<div class="two">${field('Ширина внутри',base+'.width',w.width,{unit:'м'})}${field('Длина внутри',base+'.length',w.length,{unit:'м'})}</div>`);
 const heights=`<div id="well-parts-sketch" class="parameter-sketch">${wellPartsSketch(w,g)}</div>`+field('Общая высота','',g.height,{unit:'м',command:'well-height',hint:'От земли до нижней поверхности днища.'})+`<div class="two">${field('Рабочая часть','',g.workingHeight,{unit:'м',command:'well-working-height',min:.01})}${field('Горловина','',g.neckHeight,{unit:'м',command:'well-neck-height',min:0})}</div><div class="height-rule">Измените общую высоту — пересчитается горловина.<br>Измените горловину — пересчитается общая высота.</div><button class="standard-value" data-action="standard-working">Рабочая часть по умолчанию · 1,8 м</button>`;
 const structure=field('Толщина стенок рабочей части',base+'.wall',w.wall,{unit:'м',hint:'Увеличивает наружный размер и ширину котлована.'})+field('Толщина верхней плиты',base+'.slab',w.slab,{unit:'м',hint:'Плита над рабочей частью, под горловиной.'})+field('Толщина днища',base+'.base',w.base,{unit:'м',hint:'Нижняя плита колодца. Входит в общую высоту.'})+'<p class="height-rule">При той же общей высоте более толстые плиты уменьшают горловину.</p>'+field('Выступ днища за стенки',base+'.baseProjection',w.baseProjection,{unit:'м',hint:'Расширяет нижнюю плиту и дно котлована.'});
 const neck=field('Диаметр горловины внутри',base+'.neckDiameter',w.neckDiameter,{unit:'м'})+field('Толщина стенки горловины',base+'.neckWall',w.neckWall,{unit:'м'})+block('Сместить горловину от центра',`<p class="task-note">0 / 0 — горловина по центру колодца.</p><div class="two">${field('Сдвиг вдоль X',base+'.neckX',w.neckX,{unit:'м'})}${field('Сдвиг вдоль Y',base+'.neckY',w.neckY,{unit:'м'})}</div>`,false);
 const ports=w.ports.map((v,j)=>{const e=linkedPort(w,v);return block(e?.name||'Свободное подключение',field('Отметка низа трубы снаружи',base+'.ports.'+j+'.invert',v.invert,{unit:'м'})+(e?exitAngleField(e,w)+`<button data-action="edge" data-id="${esc(e.id)}" class="inline-add">Открыть трубу →</button>`:''),false)}).join('')+'<button data-action="add-port" class="inline-add">+ Подключение</button>';
 const dimension=w.shape==='round'?'Ø '+fmt(w.diameter)+' м':fmt(w.width)+' × '+fmt(w.length)+' м';
 $('inspector').innerHTML='<div class="route-tools"><button data-action="copy-well">Копировать колодец</button></div>'+taskCard('Из чего складывается высота',heights)+block('Диаметр и форма · '+dimension,size,false)+block('Стенки и плиты',structure,false)+block('Диаметр и смещение горловины',neck,false)+block('Отметки земли и пола',field('Отметка земли',base+'.ground',w.ground,{unit:'м',hint:'Уровень поверхности относительно общего нуля проекта.'})+field('Отметка пола внутри','',g.floor,{unit:'м',command:'floor',hint:'Меняет общую глубину; рабочая часть сохраняется.'}),false)+block('Подключённые трубы · '+w.ports.length,ports,false)+(w.shape==='rect'?block('Поворот колодца на плане',rotationEditor(w,base),false):block('Углы между трубами',junctionAnglesHTML(w),false))+block('Удаление','<button class="button delete-button" data-action="delete-well">Удалить колодец</button>',false);
}
function renderEdgeInspector(){
 const e=edge(),res=e&&result.edges[e.id]?.res;if(!e||!res){$('inspector').innerHTML='<p class="empty-properties">Выберите участок.</p>';return}const i=ei(),base='edges.'+i;$('inspector-title').textContent=e.name;$('inspector-kind').textContent='УЧАСТОК';
 const a=p.wells.findIndex(w=>w.id===e.from.well),b=p.wells.findIndex(w=>w.id===e.to.well),pa=p.wells[a].ports.findIndex(v=>v.id===e.from.port),pb=p.wells[b].ports.findIndex(v=>v.id===e.to.port);
 const directions=exitAngleField(e,res.from,'Угол выхода в начале')+exitAngleField(e,res.to,'Угол выхода в конце');const body=`<div id="pipe-parameters-sketch" class="parameter-sketch">${pipeParametersSketch(e,res)}</div>`+field('Длина трубы','',res.actualLength,{unit:'м',command:'pipe-length',hint:'По оси с учётом уклона. Начало фиксировано, конец перемещается.'})+field('Диаметр трубы','',e.diameter*1000,{unit:'мм',command:'diameter-mm',hint:'Меняет объём, занятый трубой, и оставшуюся засыпку.'})+`<div class="two">${field('Отметка низа в начале','wells.'+a+'.ports.'+pa+'.invert',res.portA.invert,{unit:'м',hint:'Наружный низ трубы: задаёт глубину и уклон.'})}${field('Отметка низа в конце','wells.'+b+'.ports.'+pb+'.invert',res.portB.invert,{unit:'м',hint:'Наружный низ трубы: задаёт глубину и уклон.'})}</div><div class="derived"><span>Длина / уклон</span><strong data-derived="grade">${fmt(res.length)} м / ${fmt((res.portA.invert-res.portB.invert)/res.length*1000,2)} ‰</strong></div><button data-action="transform" class="inline-add">Длина, направление, уклон →</button>`;
 const idx=Math.min(state.section,e.sections.length-1),s=e.sections[idx],sp=base+'.sections.'+idx;
 let trench=(e.sections.length>1?sectionChips(e,res):'')+`<div id="trench-parameters-sketch" class="parameter-sketch">${trenchParametersSketch(e,s,crossSection(e,res,s,state.ratio*res.length))}</div>`+select('Как проложена труба',sp+'.method',s.method,[['trench','Открытая траншея'],['supports','На опорах']]);
 if(s.method==='trench')trench+=field('Ширина по дну',sp+'.width',s.width,{unit:'м',hint:'Расстояние между стенками траншеи внизу. Больше ширина — больше выемка и засыпка.'})+select('Как задать наклон стенок',sp+'.slopeMode',s.slopeMode,[['angles','Углами левой и правой стенки'],['top','Шириной траншеи поверху']])+(s.slopeMode==='angles'?`<div class="two">${field('Угол слева',sp+'.left',s.left,{unit:'°'})}${field('Угол справа',sp+'.right',s.right,{unit:'°'})}</div>`:field('Ширина поверху в начале зоны',sp+'.topWidth',s.topWidth,{unit:'м',hint:'Задаётся в начале зоны. Дальше ширина меняется с глубиной; углы стенок одинаковые.'}));if(s.method==='trench'&&s.slopeMode==='angles')trench+='<p class="task-note">Углы от горизонтали: 90° — вертикально. Меньше угол — шире выемка поверху.</p>';
 trench+=`<div id="section-relationships"></div><p class="task-note">Глубина зависит от отметок трубы и толщины подушки.</p><button class="inline-add" data-action="inspector-tab" data-id="geometry">Изменить глубину через отметки трубы →</button>`;
 const boundaries=`<div class="two">${field('Начало зоны','',s.a*res.length,{unit:'м',command:'boundary',index:idx,part:'a',readonly:idx===0})}${field('Конец зоны','',s.b*res.length,{unit:'м',command:'boundary',index:idx,part:'b',readonly:idx===e.sections.length-1})}</div><div class="section-actions"><button class="inline-add" data-action="split-section">Разделить в точке</button>${e.sections.length>1?'<button class="inline-add" data-action="remove-section">Объединить</button>':''}</div>`;
 const ways=e.waypoints.map((v,j)=>block('Точка '+(j+1)+' · координаты и отметки',`<div class="two">${field('X точки',base+'.waypoints.'+j+'.x',v.x,{unit:'м'})}${field('Y точки',base+'.waypoints.'+j+'.y',v.y,{unit:'м'})}</div>${field('Земля точки',base+'.waypoints.'+j+'.ground',v.ground,{unit:'м',optional:true})}${field('Низ трубы в точке',base+'.waypoints.'+j+'.invert',v.invert,{unit:'м',optional:true})}<button class="inline-add" data-action="remove-point" data-index="${j}">Удалить точку</button>`,false)).join('');
 const extra=field('Название',base+'.name',e.name,{type:'text'})+field('Толщина стенки трубы','',e.pipeWall*1000,{unit:'мм',command:'wall-mm'});
 $('inspector').innerHTML=state.inspectorTab==='trench'?taskCard('Размеры траншеи',trench)+block('Разные условия вдоль участка',boundaries,false):
 '<div id="route-actions">'+routeActions(e,res)+'</div>'+taskCard('Труба и отметки',body)+block('Подключения к колодцам',directions,false)+block('Название и стенка трубы',extra,false)+ways+block('Удаление','<button class="button delete-button" data-action="delete-edge">Удалить участок</button>',false);
}
function routeActions(e,res){
 const ranges=casingRanges(e,res),parts=legs(res);
 const meters=n=>n.toLocaleString('ru-RU',{maximumFractionDigits:3})+' м';
 return `<div class="route-tools"><button data-action="add-point">+ Поворот</button><button data-action="casings">Футляр${ranges.length?' · '+ranges.length:''}</button><button data-action="copy-branch">Копировать ветку</button></div>`+
 (ranges.length?`<button class="case-summary" data-action="casings">${casingDiagram(ranges,res.length)}${ranges.map(r=>`<span>${meters(r.start)} – ${meters(r.end)} <b>Ø ${number(r.diameter).toLocaleString('ru-RU')} × ${number(r.wall).toLocaleString('ru-RU')} мм</b></span>`).join('')}</button>`:'')+
 (parts.length>1?`<div class="route-legs"><div class="legs-title">Отрезки в плане <button data-action="straighten-pipe">Выпрямить</button></div>${parts.map((v,j)=>`<div><span>${j+1} · ${meters(v.length)}</span>${j?`<button data-action="edit-turn" data-index="${j-1}">${v.turn>0?'↶ Влево':v.turn<0?'↷ Вправо':'Прямо'} ${fmt(Math.abs(v.turn),1)}°</button>`:'<small>Начало</small>'}</div>`).join('')}</div>`:'');
}
const calculations=new CalculationQueue();
function calculate(){
 result=calculations.request(p,finishCalculation)??pendingGeometry(p);
}
function finishCalculation(value,key){
 // A number can already be changing while its input debounce is running.
 if(key!==calculationKey(p)||movingGeometry())return;
 result=value;
 // Never rebuild the input form here: the user may be typing in it.
 for(const item of $('tree').querySelectorAll('.tree-item')){
  const row=(item.dataset.action==='well'?result.wells:result.edges)[item.dataset.id];
  const dot=item.querySelector('.error-dot');
  if(!row?.errors.length)dot?.remove();
  else if(!dot)item.insertAdjacentHTML('beforeend','<i class="error-dot"></i>');
 }
 if(state.view==='plan'||state.view==='linked'||result.errors.length)renderCanvas();
 else renderSoilSummary();
 renderResults();
 renderBeddingMetrics();
 renderValidation();
}
function render(){$('reference-source').hidden=!referenceExample||p.id!=='kulko-d13-reference';calculate();syncStationSection();$('project-name').value=p.name;$('project-notes').textContent=p.notes||'Параметры проекта заданы пользователем.';renderTree();renderCanvas();renderResults();renderInspector()}
function refresh(){clearTimeout(pending);pending=null;calculate();syncStationSection();const tools=$('route-actions'),geometry=result.edges[edge()?.id]?.res;if(tools&&geometry)tools.innerHTML=routeActions(edge(),geometry);renderTree();renderCanvas();renderResults();const w=well(),e=edge();if(w){const parts=$('inspector').querySelector('[data-derived="well-parts"]');if(parts){const g=wellGeometry(w,p);parts.textContent=fmt(g.workingHeight)+' / '+fmt(g.neckHeight)+' м'}const v=$('inspector').querySelector('[data-derived="pit-depth"]');if(v)v.textContent=fmt(wellGeometry(w).depth)+' м'}if(e&&result.edges[e.id]?.res){const res=result.edges[e.id].res;const v=$('inspector').querySelector('[data-derived="length"]');if(v)v.textContent=fmt(res.length)+' / '+fmt(res.actualLength,3)+' м';const section=e.sections[state.section];if(section){const c=crossSection(e,res,section,(section.a+section.b)/2*res.length),node=$('inspector').querySelector('[data-derived="section"]');if(node)node.textContent=fmt(c.top)+' / '+fmt(c.depth)+' м'}}syncInputs();syncLayerDepths();renderBeddingMetrics();highlightParameterSketches();renderValidation();persist()}
function syncInputs(){
 for(const node of $('inspector').querySelectorAll('[data-path]')){
  if(node===document.activeElement)continue;let value=p;
  for(const key of node.dataset.path.split('.'))value=value?.[key];
  if(value===undefined){const key=node.dataset.path.split('.').at(-1);if(key==='backfillSource')value='excavated';if(['backfillMaterial','aroundMaterial'].includes(key))value='Песок'}if(node.readOnly&&well()?.heightMode==='total'){if(node.dataset.path.endsWith('.neckHeight'))value=wellGeometry(well(),p).neckHeight;if(node.dataset.path.endsWith('.workingHeight'))value=wellGeometry(well(),p).workingHeight}if(node.type==='checkbox')node.checked=!!value;else node.value=value===null?'':number(value);
 }
 for(const node of $('inspector').querySelectorAll('[data-command]')){
  if(node===document.activeElement)continue;const command=node.dataset.command;
  if(command==='layer-thickness'){const list=pathGet(node.dataset.target);try{node.value=number(layerThicknesses(list,node.dataset.target.startsWith('wells'))[Number(node.dataset.index)][node.dataset.part])}catch{}continue}
  if(command==='well-direction'&&well())node.value=number(nodeAngle(p,well()));if(command==='well-height'&&well())node.value=number(wellGeometry(well(),p).height);if(command==='well-working-height'&&well())node.value=number(wellGeometry(well(),p).workingHeight);if(command==='pipe-length'&&edge()&&!node.dataset.invalidDraft)node.value=number(resolveEdge(p,edge()).actualLength);if(command==='well-neck-height'&&well())node.value=number(wellGeometry(well(),p).neckHeight);if(command==='floor'&&well())node.value=number(wellGeometry(well()).floor);
  const e=edge(),res=e&&result.edges[e.id]?.res;if(!res)continue;
  if(command==='diameter-mm')node.value=number(e.diameter*1000);
  if(command==='wall-mm')node.value=number(e.pipeWall*1000);
  if(command==='grade')node.value=number((res.portA.invert-res.portB.invert)/res.length*1000);
  if(command==='length')node.value=number(res.length);
  if(command==='bearing')node.value=number(bearing(res,'from'));if(command==='pipe-exit'&&!node.dataset.invalidDraft){const route=p.edges.find(v=>v.id===node.dataset.part),origin=p.wells.find(v=>v.id===node.dataset.index);if(route&&origin)try{node.value=number(normalizeAngle(pipeExitBearing(p,route,origin.id)))}catch{}}
  if(command==='boundary'){const sec=e.sections[Number(node.dataset.index)];if(sec)node.value=number(sec[node.dataset.part]*res.length)}
 }
}
function pathSet(path,value){const parts=path.split('.');if(!['wells','edges','soils'].includes(parts[0])||parts.some(v=>['__proto__','constructor','prototype'].includes(v)))return;let target=p;for(const k of parts.slice(0,-1)){if(!Object.hasOwn(target,k))return;target=target[k]}if(Object.hasOwn(target,parts.at(-1))||['beddingMaterial','heightMode','height','rotationMode','rotation','zeroAngle','rotationEdge','backfillSource','backfillMaterial','aroundMaterial'].includes(parts.at(-1)))target[parts.at(-1)]=value}
function removeEdge(id){const e=p.edges.find(x=>x.id===id);if(!e)return;for(const end of [e.from,e.to]){const w=p.wells.find(x=>x.id===end.well);if(w)w.ports=w.ports.filter(x=>x.id!==end.port)}p.edges=p.edges.filter(x=>x.id!==id);for(const w of p.wells)if(w.rotationEdge===id)delete w.rotationEdge;if(state.edgeId===id)state.edgeId=p.edges[0]?.id}
function inputChanged(ev){
 const node=ev.target,path=node.dataset.path,command=node.dataset.command;if(!path&&!command)return;if(['pipe-length','pipe-exit'].includes(command)){node.dataset.invalidDraft='true';return}beginEdit(node);
 const val=node.type==='checkbox'?node.checked:node.type==='number'?(node.value===''?(node.dataset.optional?null:NaN):Number(node.value)):node.value;
 if(!Number.isFinite(val)&&node.type==='number')node.setAttribute('aria-invalid','true');else{node.removeAttribute('aria-invalid');delete node.dataset.invalidDraft}
 if(command==='well-neck-height'&&(!Number.isFinite(val)||val<0)){node.dataset.invalidDraft='true';node.setAttribute('aria-invalid','true');$('save-state').textContent='Укажите высоту горловины от нуля';return}if(['well-height','well-working-height'].includes(command)&&(!Number.isFinite(val)||val<=0)){node.dataset.invalidDraft='true';node.setAttribute('aria-invalid','true');$('save-state').textContent='Укажите положительную высоту';return}if(command==='layer-thickness'&&!Number.isFinite(val)){node.dataset.invalidDraft='true';$('save-state').textContent='Есть незаполненные поля';return}
 if(command==='diameter-mm'&&edge())edge().diameter=val/1000;
 if(command==='wall-mm'&&edge())edge().pipeWall=val/1000;
 if(command==='length'&&val<=0){notify('Длина участка должна быть больше нуля.');return}
 if(path?.includes('.layers.'))rememberLayers(path.split('.layers.')[0]+'.layers');
 if(command==='layer-thickness'){try{const target=node.dataset.target;const next=setLayerThickness(pathGet(target),Number(node.dataset.index),node.dataset.part,val,target.startsWith('wells'));rememberLayers(target);replaceLayers(target,next);node.removeAttribute('aria-invalid');notify('')}catch(error){node.setAttribute('aria-invalid','true');node.dataset.invalidDraft='true';notify(error.message);return}}
 if(path?.endsWith('.slopeMode')){const e=edge(),section=e.sections[Number(path.split('.')[3])];try{setSlopeMode(e,resolveEdge(p,e),section,val)}catch(error){node.value=section.slopeMode;notify(error.message);return}}else if(path){if(path.endsWith('.zeroAngle')){const w=well(),angle=nodeAngle(p,w);pathSet(path,val);if(w.rotationMode!=='pipe')w.rotation=normalizeAngle(angle-val)}else if(path.endsWith('.rotationMode')&&val==='manual'){const w=well(),angle=nodeAngle(p,w);pathSet(path,val);w.rotation=normalizeAngle(angle-(w.zeroAngle||0))}else {pathSet(path,val);if(path.endsWith('.rotationMode')&&val==='pipe')well().rotation=0}if(path.endsWith('.shape')&&val==='rect'){well().rotationMode='pipe';well().rotation=0}}
 if(command==='well-direction'&&well()){well().rotationMode='manual';well().rotation=normalizeAngle(val-(well().zeroAngle||0))}if(command==='well-height'&&well()){setWellHeight(well(),val)}if(command==='well-working-height'&&well())setWellWorkingHeight(well(),val);if(command==='well-neck-height'&&well())setWellNeckHeight(well(),val);if(command==='floor'&&well()&&Number.isFinite(val))setWellFloor(well(),val);
 if(command==='grade'&&edge()){const res=resolveEdge(p,edge());res.portB.invert=res.portA.invert-val/1000*res.length;for(const v of edge().waypoints)v.invert=null}
 if((command==='length'||command==='bearing')&&edge()){
  const e=edge(),res=resolveEdge(p,e),origin=res.from;
  if(command==='length'&&res.length>0){const factor=val/res.length;for(const point of [...e.waypoints,res.to]){point.x=origin.x+(point.x-origin.x)*factor;point.y=origin.y+(point.y-origin.y)*factor}}
  if(command==='bearing'){const radians=(val-bearing(res,'from'))*Math.PI/180;for(const point of [...e.waypoints,res.to]){const x=point.x-origin.x,y=point.y-origin.y;point.x=origin.x+x*Math.cos(radians)-y*Math.sin(radians);point.y=origin.y+x*Math.sin(radians)+y*Math.cos(radians)}}
 }
 if(command==='boundary'&&edge()){const i=Number(node.dataset.index),res=resolveEdge(p,edge()),ratio=val/res.length,part=node.dataset.part;edge().sections[i][part]=ratio;if(part==='a'&&i>0)edge().sections[i-1].b=ratio;if(part==='b'&&i<edge().sections.length-1)edge().sections[i+1].a=ratio}
 if(path&&/^wells\.\d+\.(x|y)$/.test(path)&&editSession?.before){try{preserveWallConnections(p,editSession.before,[p.wells[Number(path.split('.')[1])].id])}catch(error){p=clone(editSession.before);notify(error.message);render();return}}if(path&&/\.(x|y|rotation|rotationMode|shape)$/.test(path)||command==='well-direction')reconcileRectangularPorts(p,editSession?.before);clearTimeout(pending);pending=setTimeout(()=>{refresh();if(node.tagName==='SELECT'||node.type==='checkbox'||path?.endsWith('.casing')||command==='boundary'){flushEdit();renderInspector()}},160);
}
$('inspector').addEventListener('input',ev=>{if(ev.target.tagName!=='SELECT'&&ev.target.dataset.command!=='rect-wall')inputChanged(ev)});$('inspector').addEventListener('change',ev=>{const node=ev.target;if(node.dataset.command!=='rect-wall')return;flushEdit();const before=clone(p);try{const affected=setRectangularPortWall(p,node.dataset.part,node.dataset.index,Number(node.value));recordChange(before,'Стена выхода трубы');persist();render();if(affected.length)notify('Также изменились: '+affected.join(', '))}catch(error){p=before;notify(error.message)}});$('inspector').addEventListener('change',ev=>{if(ev.target.tagName==='SELECT'&&ev.target.dataset.command!=='rect-wall'){inputChanged(ev);clearTimeout(pending);refresh();flushEdit();renderInspector()}});
function commitPipeLength(node){if(!['pipe-length','pipe-exit'].includes(node.dataset.command)||!node.dataset.invalidDraft)return;flushEdit();const before=clone(p);try{const value=node.value===''?NaN:Number(node.value),affected=node.dataset.command==='pipe-exit'?setPipeExitAngle(p,node.dataset.part,node.dataset.index,value):setPipeLength(p,edge().id,value);reconcileRectangularPorts(p,before);delete node.dataset.invalidDraft;node.removeAttribute('aria-invalid');recordChange(before,node.dataset.command==='pipe-exit'?'Угол выхода трубы':'Длина трубы');persist();render();if(affected?.length)notify('Также изменились: '+affected.join(', '))}catch(error){p=before;node.dataset.invalidDraft='true';node.setAttribute('aria-invalid','true');notify(error.message)}}
$('inspector').addEventListener('change',ev=>commitPipeLength(ev.target));
$('inspector').addEventListener('focusout',ev=>commitPipeLength(ev.target));
$('inspector').addEventListener('keydown',ev=>{const wall=ev.target.closest('[data-action=choose-wall],[data-action=focus-parameter]');if(wall&&['Enter',' '].includes(ev.key)){ev.preventDefault();wall.click();return}if(ev.key==='Enter'&&['pipe-length','pipe-exit'].includes(ev.target.dataset.command)){ev.preventDefault();commitPipeLength(ev.target)}});
$('inspector').addEventListener('focusout',ev=>{const node=ev.target;if(node.dataset.command!=='layer-thickness')return;try{const layers=pathGet(node.dataset.target),value=layerThicknesses(layers,node.dataset.target.startsWith('wells'))[Number(node.dataset.index)][node.dataset.part];node.value=number(value);node.removeAttribute('aria-invalid');delete node.dataset.invalidDraft}catch{}});
function clearLayerDrag(){layerDrag=null;for(const row of $('inspector').querySelectorAll('.dragging,.drop-target'))row.classList.remove('dragging','drop-target')}
$('inspector').addEventListener('pointerdown',ev=>{const handle=ev.target.closest('.layer-handle'),row=handle?.closest('[data-layer-index]');if(!row||ev.button!==0)return;ev.preventDefault();layerDrag={path:row.dataset.layerPath,index:Number(row.dataset.layerIndex),to:Number(row.dataset.layerIndex),x:ev.clientX,y:ev.clientY,moved:false};row.classList.add('dragging');handle.setPointerCapture(ev.pointerId)});
$('inspector').addEventListener('pointermove',ev=>{if(!layerDrag)return;if(Math.hypot(ev.clientX-layerDrag.x,ev.clientY-layerDrag.y)>5)layerDrag.moved=true;const area=$('inspector'),rect=area.getBoundingClientRect();if(ev.clientY<rect.top+35)area.scrollTop-=12;if(ev.clientY>rect.bottom-35)area.scrollTop+=12;const row=document.elementFromPoint(ev.clientX,ev.clientY)?.closest('[data-layer-index]');for(const item of area.querySelectorAll('.drop-target'))item.classList.remove('drop-target');if(row?.dataset.layerPath===layerDrag.path){layerDrag.to=Number(row.dataset.layerIndex);row.classList.add('drop-target')}});
$('inspector').addEventListener('pointerup',()=>{const d=layerDrag;if(!d)return;clearLayerDrag();if(d.moved&&d.to!==d.index)moveLayerAt(d.path,d.index,d.to)});
$('inspector').addEventListener('pointercancel',clearLayerDrag);
function openLayers(){state.inspectorOpen=true;

 if(state.scale==='network'){if(edge()){state.scale='edge';state.object='pipe'}else if(well()){state.scale='object';state.object='well'}else{notify('Добавьте участок или колодец, чтобы задать слои грунта.');return}}
 state.inspectorTab='soils';state.showSoils=true;render();$('inspector').scrollTop=0;
}
function renderSoilSummary(){
 const selected=selectedResult(),r=selected.r,valid=!result.pending&&r&&!selected.errors.length;
 const soils=p.soils.filter(s=>(r?.soils?.[s.id]||0)>1e-8);
 $('soil-summary').innerHTML=`<div class="soil-summary-heading"><h2>Слои грунта · ${esc(selected.label||'проект')}</h2><button data-action="edit-layers">Настроить слои ↗</button></div><div class="soil-cards">${(soils.length?soils:p.soils).map(s=>`<button data-action="edit-layers" class="soil-card"><i style="background:${s.color}"></i><span>${esc(s.name)}<small>${esc(s.group)} группа разработки</small></span><strong>${valid?fmt(r.soils?.[s.id]||0,3):'—'} м³</strong></button>`).join('')}</div><p>${state.scale==='network'?'На общем плане показана сеть. Для границ слоёв откройте участок — «Сечение» или «Объём».':'Цвета и штриховка на схеме соответствуют грунтам. Глубины границ доступны во вкладке «Слои грунта» справа.'}</p>`;
}
function action(ev){const el=ev.target.closest('[data-action],[data-report-edge]');if(!el)return;const a=el.dataset.action||'edge',id=el.dataset.id||el.dataset.reportEdge,i=Number(el.dataset.index),e=edge(),w=well();flushEdit();const actionBefore=clone(p);
 if(a==='copy-well'){
  if(document.querySelector('[data-invalid-draft]'))return notify('Сначала завершите ввод значения.');
  if(!w||!isPhysicalWell(w))return;
  state.copySource=w.id;setTool('copy-well');notify('Щёлкните на плане, чтобы поставить копию без подключений.');return;
 }
 if(a==='copy-branch')return editRoute('copy',selectedEdges());
 if(a==='add-point'||a==='edit-turn')return editRoute('turn',[],a==='edit-turn'?i:undefined);
 if(a==='casings')return editRoute('case');
 if(a==='move-layer')return moveLayerAt(el.dataset.target,i,Number(el.dataset.to));
 if(a==='undo-layers')return undoProject();
 if(a==='focus-parameter'){
 const param=el.dataset.param,route=edge(),section=route?.sections[state.section],prefix='edges.'+ei()+'.sections.'+state.section;
 if(param.startsWith('pipe-')||param==='trench-depth'){if(state.inspectorTab!=='geometry'){state.inspectorTab='geometry';renderInspector()}}
 const endSelector=side=>{if(!route)return '';const ref=route[side],index=p.wells.findIndex(w=>w.id===ref.well),port=p.wells[index]?.ports.findIndex(v=>v.id===ref.port);return `[data-path="wells.${index}.ports.${port}.invert"]`};
 const selectors={height:'[data-command=well-height]',neck:'[data-command=well-neck-height]',work:'[data-command=well-working-height]',base:'[data-path$=".base"]',slab:'[data-path$=".slab"]','pipe-length':'[data-command=pipe-length]','pipe-diameter':'[data-command=diameter-mm]','pipe-from':endSelector('from'),'pipe-to':endSelector('to'),'trench-depth':endSelector('from'),'trench-width':`[data-path="${prefix}.width"]`,'trench-top':`[data-path="${prefix}.${section?.slopeMode==='top'?'topWidth':'slopeMode'}"]`,'trench-left':`[data-path="${prefix}.${section?.slopeMode==='angles'?'left':'slopeMode'}"]`,'trench-right':`[data-path="${prefix}.${section?.slopeMode==='angles'?'right':'slopeMode'}"]`},selector=selectors[param],node=selector&&$('inspector').querySelector(selector);
 if(node){for(let parent=node.parentElement;parent&&parent!==$('inspector');parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;node.focus({preventScroll:true});node.scrollIntoView({block:'nearest'})}return;
 }if(a==='catalog')return $('soil-catalog').click();
 if(a==='transform')return openTransform();
 if(a==='repair-issue'){
  if(el.dataset.repairTab==='soils'&&/\.layers\.\d+\.(start|end)$/.test(el.dataset.repairPath))state.layerMode='depth';
 if(el.dataset.kind==='well')showWell(id);else showEdge(id);
 const section=Number(el.dataset.repairSection),station=Number(el.dataset.repairStation),route=edge(),resolved=route&&result.edges[route.id]?.res;
 if(el.dataset.repairSection!==''&&route?.sections[section]){state.section=section;state.ratio=(route.sections[section].a+route.sections[section].b)/2}
 if(el.dataset.repairStation!==''&&resolved?.length>0){state.ratio=clampRatio(station/resolved.length);syncStationSection()}
 if(el.dataset.repairSection!==''&&route?.sections[section]){const zone=route.sections[section],eps=Math.min(1e-7,(zone.b-zone.a)/4);state.section=section;state.ratio=Math.max(zone.a+eps,Math.min(zone.b-eps,state.ratio))}state.inspectorTab=el.dataset.repairTab||'geometry';state.inspectorOpen=true;renderInspector();renderCanvas();let path=el.dataset.repairPath;
 if(el.dataset.repairEnd&&route){const ref=route[el.dataset.repairEnd],i=p.wells.findIndex(w=>w.id===ref.well),j=p.wells[i]?.ports.findIndex(port=>port.id===ref.port);path=`wells.${i}.ports.${j}.invert`}
 if(path.endsWith('.casing')||path.endsWith('.casingWall'))return editRoute('case',[],undefined,{wall:path.endsWith('Wall'),station:state.ratio*resolved.length});
 const node=[...$('inspector').querySelectorAll('[data-validation-paths]')].find(n=>n.dataset.validationPaths===path)||[...$('inspector').querySelectorAll('[data-path]')].find(n=>n.dataset.path===path);
 if(node){for(let parent=node.parentElement;parent&&parent!==$('inspector');parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;node.focus({preventScroll:true});node.scrollIntoView({block:'nearest'});node.classList.add('repair-focus');setTimeout(()=>node.classList.remove('repair-focus'),2500)}else $('inspector').scrollTop=0;$('object-validation').scrollTop=0;return;
 }
 if(a==='show-problem'){const issue=(result.issues||[]).find(v=>issueKey(v)===el.dataset.issueKey);if(!issue)return;state.view='plan';state.tool='select';if(issue.kind==='well')showWell(issue.objectId);else showEdge(issue.objectId);state.issueFocus=el.dataset.issueKey;try{planFrame=issue.location&&!issue.polygon?planRegionFrame([issue.location.slice(0,2)]):issue.polygon?planRegionFrame([...issue.polygon,...p.edges.filter(e=>[issue.objectId,...(issue.related||[])].includes(e.id)).flatMap(e=>(result.edges[e.id]?.res?.points||[]).map(v=>[v.x,v.y]))]):planObjectFrame(p,{kind:issue.kind==='well'?'well':'edge',id:issue.objectId});state.zoom=1}catch{}renderCanvas();$('object-validation').scrollTop=0;return}
 if(a==='issue'){
  if(el.dataset.kind==='well')showWell(id);else if(el.dataset.kind==='edge')showEdge(id);else{showNetwork();return}
  state.inspectorTab=el.dataset.issueTab||'geometry';const issuePath=el.dataset.issuePath||'';if(state.inspectorTab==='geometry'&&/\.sections|\.pitMargin|\.pitSlope/.test(issuePath))state.inspectorTab=state.object==='well'?'excavation':'trench';renderInspector();if(el.dataset.issueCode==='trench-overlap'){const zone=Number(el.dataset.issueSection),route=edge();if(el.dataset.issueSection!==''&&route?.sections[zone]){state.section=zone;state.ratio=(route.sections[zone].a+route.sections[zone].b)/2;renderInspector()}const target=[...$('inspector').querySelectorAll('details')].find(v=>v.querySelector('summary')?.textContent.startsWith('Траншея'));if(target){target.open=true;target.scrollIntoView({block:'start'})}return}const path=el.dataset.issuePath,node=[...$('inspector').querySelectorAll('[data-validation-paths]')].find(n=>n.dataset.validationPaths===path||n.dataset.validationPaths.startsWith(path+'.'));
  if(state.inspectorTab==='soils'){$('inspector').scrollTop=0;return}if(node){for(let parent=node.parentElement;parent&&parent!==$('inspector');parent=parent.parentElement)if(parent.tagName==='DETAILS')parent.open=true;node.focus({preventScroll:true});node.scrollIntoView({block:'nearest'})}return;
 }
 if(a==='pick-wall'){showEdge(el.dataset.edgeId);state.inspectorTab='geometry';renderInspector();const picker=[...$('inspector').querySelectorAll('[data-port-picker]')].find(v=>v.dataset.portPicker===el.dataset.wellId);if(picker){for(let v=picker.parentElement;v&&v!==$('inspector');v=v.parentElement)if(v.tagName==='DETAILS')v.open=true;picker.scrollIntoView({block:'start',behavior:'auto'});picker.querySelector('[role=button]')?.focus({preventScroll:true})}return}
 if(a==='choose-wall'){try{const affected=setRectangularPortWall(p,el.dataset.edgeId,el.dataset.wellId,Number(el.dataset.wall));recordChange(actionBefore,'Стена подключения');persist();render();notify('Труба прямая. Второй конец перемещён; соседние участки перепроверены.')}catch(error){p=actionBefore;notify(error.message)}return}
 if(a==='align-well'){alignWellToPipe(p,el.dataset.edgeId,el.dataset.wellId,Number(el.dataset.wall));recordChange(actionBefore,'Поворот колодца к трубе');persist();render();return}if(a==='straighten-pipe'){straightenPipe(p,e.id);recordChange(actionBefore,'Прямая труба');persist();render();return}if(a==='apply-soils'){try{copyEdgeSoilsToWells(p,e.id);recordChange(actionBefore,'Грунты колодцев');persist();render()}catch(error){notify(error.message)}return}
 if(a==='quarter-turn'&&w){quarterTurnWell(p,w,Number(el.dataset.direction));reconcileRectangularPorts(p,actionBefore);recordChange(actionBefore,'Поворот колодца на 90°');persist();render();return}if(a==='layer-mode'){state.layerMode=id;renderInspector();return}
 if(a==='close-inspector'){state.inspectorOpen=false;renderCanvas();return}
 if(a==='standard-working'){setWellWorkingHeight(well(),1.8);recordChange(actionBefore,'Рабочая часть 1,8 м');persist();render();return}if(a==='edit-bedding'){state.inspectorTab='bedding';state.inspectorOpen=true;state.scale='edge';state.object='pipe';render();return}
 if(a==='edit-geometry'){if(state.scale==='object'&&state.object==='well'){state.inspectorTab='geometry';state.inspectorOpen=true;render();return}state.inspectorTab='geometry';state.inspectorOpen=true;state.scale='edge';state.object='pipe';render();return}
 if(a==='edit-layers')return openLayers();if(a==='inspector-tab'){if(id==='soils')return openLayers();state.inspectorTab=id;state.inspectorOpen=true;renderInspector();$('inspector').scrollTop=0;return}
 if(a==='network')return showNetwork();if(a==='well'){showWell(id);if(el.dataset.issueTab){state.inspectorTab=el.dataset.issueTab;renderInspector()}return}if(a==='edge'){const fromTable=!!el.closest('#sections-report');showEdge(id);if(el.dataset.issueTab){state.inspectorTab=el.dataset.issueTab;renderInspector()}if(fromTable)$('canvas-title').scrollIntoView({block:'start',behavior:'smooth'});return}if(a==='pipe')return showPipe();if(a==='view'){setTool('select',false);state.view=id;render();return}if(a==='section'){state.section=i;const s=e?.sections[i];if(s)state.ratio=(s.a+s.b)/2;renderCanvas();renderInspector();return}

 if(a==='remove-point'&&e)e.waypoints.splice(i,1);
 if(a==='split-section'&&e){if(e.sections.length>=100)return notify('На участке уже 100 зон.');const s=e.sections[state.section],middle=state.ratio>s.a+1e-6&&state.ratio<s.b-1e-6?state.ratio:(s.a+s.b)/2,newS={...s,id:uid(),a:middle};delete newS.casingSplit;s.b=middle;e.sections.splice(state.section+1,0,newS);state.section++}
 if(a==='remove-section'&&e){const i=state.section,s=e.sections[i],neighbor=e.sections[i?i-1:1];
  if(neighbor&&(s.casing!==neighbor.casing||s.casing&&s.casingWall!==neighbor.casingWall))return notify('Здесь проходит граница футляра. Сначала измените её в разделе «Труба → Футляр».');
  if(i){e.sections[i-1].b=s.b;e.sections.splice(i,1);state.section--}else if(e.sections.length>1){e.sections[1].a=0;e.sections.shift()}}
 if(a==='add-layer'||a==='remove-layer'){const path=el.dataset.target;rememberLayers(path);const parts=path.split('.');let target=p;for(const part of parts)target=target[part];if(a==='remove-layer')target.splice(i,1);else{const last=target.at(-1),soil=p.soils[(target.length)%Math.max(1,p.soils.length)]?.id;if(!soil){notify('Сначала добавьте грунт в справочник.');return}target.push(parts[0]==='wells'?{soil,bottom:(last?.bottom||0)+5}:{soil,start:(last?.start||0)+5,end:(last?.end||0)+5})}}
 if(a==='add-port'&&w)w.ports.push({id:uid(),name:'Подключение '+(w.ports.length+1),invert:wellGeometry(w).floor+.15,bearing:null});
 if(a==='remove-port'&&w&&!linkedPort(w,w.ports[i]))w.ports.splice(i,1);
 if(a==='connect-well')return openEdgeModal(w?.id);
 if(a==='delete-edge'&&e){if(!confirm('Удалить участок «'+e.name+'» и его подключения?'))return;removeEdge(e.id);state.scale='network';state.view='plan'}
 if(a==='delete-well'&&w){const connected=p.edges.filter(e=>e.from.well===w.id||e.to.well===w.id);if(!confirm('Удалить узел «'+w.name+'» и связанные участки ('+connected.length+')?'))return;for(const e of connected)removeEdge(e.id);p.wells=p.wells.filter(v=>v.id!==w.id);state.wellId=p.wells[0]?.id;state.scale='network';state.view='plan'}
 if(['add-point','remove-point'].includes(a))reconcileRectangularPorts(p,actionBefore);recordChange(actionBefore,'Изменение объекта');persist();render();
}
for(const id of ['tree','inspector','inspector-tabs','soil-summary','view-buttons','context-actions','breadcrumbs','sections-report','display-options','inspector-heading','bedding-shortcut','diagnostics'])$(id).addEventListener('click',action);
$('scale-network').onclick=showNetwork;$('scale-edge').onclick=()=>edge()&&showEdge(edge().id);$('scale-object').onclick=()=>{if(state.object==='well'&&well())showWell(well().id);else showPipe()};
$('station').oninput=ev=>setStationRatio(Number(ev.target.value)/1000);
$('linked-station').oninput=ev=>setStationRatio(Number(ev.target.value)/1000);
$('linked-distance').oninput=ev=>{const res=result.edges[edge()?.id]?.res;if(!res)return;const n=Number(ev.target.value);if(ev.target.value!==''&&Number.isFinite(n))setStationRatio(n/res.length)};
$('linked-distance').onblur=ev=>{const res=result.edges[edge()?.id]?.res;if(res)ev.target.value=number(state.ratio*res.length)};
$('linked-parameters').onclick=()=>{state.inspectorTab='geometry';state.inspectorOpen=true;render()};
$('angle').oninput=e=>{state.yaw=Number(e.target.value);renderCanvas()};$('zoom').oninput=e=>{const value=Number(e.target.value);if(Number.isFinite(value)&&value>0)setPlanZoom(value/100)};$('zoom').onchange=e=>{const value=Number(e.target.value);if(Number.isFinite(value)&&value>0)setPlanZoom(value/100);else e.target.value=Number((state.zoom*100).toPrecision(7))};$('plan-zoom-in').onclick=()=>setPlanZoom(state.zoom*1.25);$('plan-zoom-out').onclick=()=>setPlanZoom(state.zoom/1.25);
$('pitch').oninput=e=>{state.pitch=Number(e.target.value);renderCanvas()};
$('show-soils').onchange=e=>{state.showSoils=e.target.checked;renderCanvas()};
$('edit-layers').onclick=openLayers;$('focus-layers').onclick=openLayers;
$('reset-camera').onclick=()=>{state.yaw=-35;state.pitch=30;state.zoom3d=1;state.pan3dX=state.pan3dY=0;renderCanvas()};
$('project-name').oninput=e=>{beginEdit(e.target);p.name=e.target.value;persist()};
$('add-well').onclick=()=>setTool('well');
function openEdgeModal(fromId){
 if(p.wells.length<2){notify('Сначала добавьте два узла.');return}
 const opts=p.wells.map(w=>`<option value="${esc(w.id)}">${esc(w.name)}</option>`).join('');
 $('modal-content').innerHTML=`<div class="modal-heading"><h2>Новый участок</h2><button id="close-modal" class="icon-button">×</button></div><p class="input-hint">Выберите узлы и подключения. Можно создать новые входы/выходы автоматически.</p><label>Начальный узел<select id="new-from">${opts}</select></label><label>Выход<select id="new-from-port"></select></label><label>Конечный узел<select id="new-to">${opts}</select></label><label>Вход<select id="new-to-port"></select></label><p id="modal-error" class="modal-error"></p><button id="create-edge" class="button orange-button">Создать участок</button>`;
 $('new-from').value=fromId||p.wells[0].id;$('new-to').value=p.wells.find(w=>w.id!==$('new-from').value).id;
 const fill=()=>{for(const side of ['from','to']){const w=p.wells.find(w=>w.id===$('new-'+side).value);$('new-'+side+'-port').innerHTML='<option value="">Создать новое подключение</option>'+w.ports.filter(port=>!linkedPort(w,port)).map(port=>`<option value="${esc(port.id)}">${esc(port.name)} · ${fmt(port.invert,3)}</option>`).join('')}};fill();$('new-from').onchange=fill;$('new-to').onchange=fill;
 $('create-edge').onclick=()=>{try{flushEdit();const before=clone(p);const e=makeEdge(p,$('new-from').value,$('new-to').value);for(const side of ['from','to']){const chosen=$('new-'+side+'-port').value;if(chosen){const w=p.wells.find(w=>w.id===e[side].well);w.ports=w.ports.filter(port=>port.id!==e[side].port);e[side].port=chosen}}p.edges.push(e);recordChange(before,'Соединить колодцы');$('modal').close();setTool('select',false);persist();showEdge(e.id)}catch(error){$('modal-error').textContent=error.message}};$('close-modal').onclick=()=>$('modal').close();$('modal').showModal();
}
$('add-edge').onclick=()=>setTool('pipe');
$('soil-catalog').onclick=()=>{
 function catalog(){ $('modal-content').innerHTML=`<div class="modal-heading"><h2>Грунты проекта</h2><button id="close-modal" class="icon-button">×</button></div><p class="input-hint">Название, группа разработки и цвет общие для всех слоёв. Группа не определяет угол откоса автоматически.</p>${p.soils.map((s,i)=>`<div class="catalog-row">${field('Название грунта',`soils.${i}.name`,s.name,{type:'text'})}<div class="two">${select('Группа',`soils.${i}.group`,s.group,['I','II','III','IV','V','VI'].map(v=>[v,v]))}<label>Цвет<input type="color" data-path="soils.${i}.color" value="${s.color}"></label></div></div>`).join('')}<button id="add-soil" class="inline-add">+ Вид грунта</button>`;$('close-modal').onclick=()=>{$('modal').close();persist();render()};$('add-soil').onclick=()=>{flushEdit();const before=clone(p);p.soils.push({id:uid(),name:'Новый грунт',group:'II',color:'#c4b595'});recordChange(before,'Добавить грунт');catalog()}}
 catalog();$('modal').showModal();
};$('modal-content').addEventListener('input',ev=>{if(ev.target.dataset.path){pathSet(ev.target.dataset.path,ev.target.value);persist();clearTimeout(pending);pending=setTimeout(refresh,160)}});
$('new-project').onclick=()=>{if(!confirm('Создать пустой проект? Сохраните текущий проект в JSON, если он нужен.'))return;flushEdit();const before=clone(p);p={version:VERSION,id:uid(),name:'Новая трасса',notes:'Предварительная модель. Конструкции новых объектов требуют проверки. Геология задаётся пользователем.',soils:[],wells:[],edges:[]};state.edgeId=null;state.wellId=null;state.scale='network';state.view='plan';state.tool='well';state.connectFrom=null;planFrame=null;recordChange(before,'Новый проект');persist();render()};
function download(name,content){const url=URL.createObjectURL(new Blob([content],{type:'application/json'})),link=document.createElement('a');link.href=url;link.download=name;link.click();setTimeout(()=>URL.revokeObjectURL(url),1000)}
$('save-file').onclick=()=>{try{validateProject(p);download('kdfp-network.json',JSON.stringify(p,null,2));notify('Проект сохранён в JSON. В файле — геометрия, подключения, отрезки и грунты.')}catch(e){notify('Не удалось сохранить файл: '+e.message)}};
$('open-file').onchange=async ev=>{const file=ev.target.files[0];if(!file)return;try{if(file.size>8e6)throw Error('Файл больше 8 МБ.');const incoming=validateProject(JSON.parse(await file.text()));if(!confirm('Открыть проект «'+incoming.name+'» вместо текущего?'))return;flushEdit();const before=clone(p);p=incoming;recordChange(before,'Открыть проект');planFrame=null;if(removed){history.record(beforeCleanup,p,'Убрать автоматические изгибы');setTimeout(()=>{persist();notify('Автоматические изгибы убраны. Точки, заданные вручную, сохранены.')},0)}state.selection=[];state.groupMode=false;state.issueFocus=null;state.edgeId=p.edges[0]?.id;state.wellId=p.wells[0]?.id;state.scale='network';state.view='plan';state.section=0;persist();render();notify('Проект открыт.')}catch(error){notify('Файл не открыт: '+error.message)}finally{ev.target.value=''}};
$('toggle-help').onclick=ev=>{const active=document.body.classList.toggle('show-help');ev.currentTarget.setAttribute('aria-pressed',String(active))};
$('print-project').onclick=()=>{
 flushRefresh();
 if(result.pending||movingGeometry())return notify('Подождите завершения расчёта перед печатью.');
 window.print();
};
window.addEventListener('beforeprint',()=>{
 // Browser keyboard printing cannot wait for an async callback.
 flushRefresh();
 if(result.pending||movingGeometry()){
  try{result=calculateNetwork(p);renderResults()}catch{return $('sections-report').textContent='Расчёт недоступен. Проверьте параметры.'}
 }
 renderReport();
});
let drag=null;
function movingGeometry(){
 return drag?.moved&&['node','point','rotate','zero','group'].includes(drag.kind);
}
let dragFrame=null;
function previewMove(){
 if(!drag.preview){
  drag.preview=true;
  showPendingVolumes('Объёмы обновятся после перемещения');
 }
 if(dragFrame!==null)return;
 dragFrame=requestAnimationFrame(()=>{
  dragFrame=null;
  if(drag?.preview)renderCanvas();
 });
}
function svgPoint(event,svg=$('network-scene')){const rect=svg.getBoundingClientRect();const scale=Math.min(rect.width/900,rect.height/520),left=rect.left+(rect.width-900*scale)/2,top=rect.top+(rect.height-520*scale)/2;return [(event.clientX-left)/scale,(event.clientY-top)/scale]}
function selectLinkedPoint(ev){
 const e=edge(),res=e&&result.edges[e.id]?.res;if(!res||ev.button>0)return;ev.preventDefault();
 const svg=ev.currentTarget,[x,y]=svgPoint(ev,svg);
 if(svg.id==='linked-profile'){if(y<55||y>415||x<70||x>830)return;setStationRatio(profileRatio(x));return}
 const hit=ev.target.closest('[data-edge]');if(hit&&hit.dataset.edge!==e.id){showEdge(hit.dataset.edge);return}
 if(linkedPlanUnmap){const world=linkedPlanUnmap([x,y]);setStationRatio(nearestStationRatio(res,...world))}
}
$('linked-plan').onclick=selectLinkedPoint;$('linked-profile').onclick=selectLinkedPoint;
$('network-scene').addEventListener('click',ev=>{if(state.view!=='profile'||state.scale==='network')return;const [x,y]=svgPoint(ev);if(x>=70&&x<=830&&y>=55&&y<=415)setStationRatio(profileRatio(x))});
function setPlanZoom(value,anchor=[450,260]){if(drag)return;const view=zoomPlanView(planFrame,state.zoom,value/state.zoom,anchor);planFrame=view.frame;state.zoom=view.zoom;renderCanvas()}
function setZoom3d(value){state.zoom3d=clampCameraZoom(value);renderCanvas()}
let zoom3dFrame=null;
$('network-scene').addEventListener('wheel',ev=>{if(!['plan','3d'].includes(state.view)||ev.ctrlKey)return;ev.preventDefault();if(state.view==='plan'){const delta=ev.deltaY*(ev.deltaMode===1?16:ev.deltaMode===2?200:1);setPlanZoom(state.zoom*Math.exp(-Math.max(-300,Math.min(300,delta))*.0015),svgPoint(ev));return}const delta=ev.deltaY*(ev.deltaMode===1?16:ev.deltaMode===2?200:1);state.zoom3d=clampCameraZoom(state.zoom3d*Math.exp(-Math.max(-300,Math.min(300,delta))*.0015));if(zoom3dFrame===null)zoom3dFrame=requestAnimationFrame(()=>{zoom3dFrame=null;if(state.view==='3d')renderCanvas()})},{passive:false});
$('network-scene').onpointerdown=ev=>{
 if(ev.button!==0)return;ev.preventDefault();
 if(state.view==='3d'&&ev.shiftKey){const point=svgPoint(ev);drag={kind:'pan3d',x:point[0],y:point[1],panX:state.pan3dX,panY:state.pan3dY,moved:false};$('network-scene').setPointerCapture(ev.pointerId);return}
 if(state.view==='3d'){drag={kind:'camera',x:ev.clientX,y:ev.clientY,yaw:state.yaw,pitch:state.pitch,moved:false,hit:ev.target.closest('[data-pipe],[data-edge]')?.dataset};$('network-scene').setPointerCapture(ev.pointerId);return}
 if(state.view!=='plan'||state.tool!=='select')return;
 const hitNode=ev.target.closest('[data-well]'),hitEdge=ev.target.closest('[data-edge]'),key=hitNode?selectionKey('well',hitNode.dataset.well):hitEdge?selectionKey('edge',hitEdge.dataset.edge):null;
 if(!ev.target.closest('[data-waypoint]')&&(ev.ctrlKey||ev.metaKey||ev.shiftKey||state.groupMode||state.selection.length)){
  if(key){flushEdit();const toggle=ev.ctrlKey||ev.metaKey||ev.shiftKey||(state.groupMode&&!state.selection.includes(key));if(toggle){state.selection=state.selection.includes(key)?state.selection.filter(v=>v!==key):[...state.selection,key]}else if(!state.selection.includes(key)&&!(hitNode&&selectionNodes(p,state.selection).has(hitNode.dataset.well)))state.selection=[key];
   drag={kind:'group',x:ev.clientX,y:ev.clientY,start:planTransform(svgPoint(ev)),keys:[...state.selection],before:clone(p),frame:planFrame,moved:false};renderCanvas();renderBuilderState();$('network-scene').setPointerCapture(ev.pointerId);return;
  }else if(ev.shiftKey||state.groupMode){flushEdit();drag={kind:'box',x:ev.clientX,y:ev.clientY,start:planTransform(svgPoint(ev)),base:(ev.ctrlKey||ev.metaKey||ev.shiftKey)?[...state.selection]:[],moved:false};$('network-scene').setPointerCapture(ev.pointerId);return}
 }
 if(hitEdge&&!hitNode&&!ev.target.closest('[data-waypoint]')){flushEdit();drag={kind:'group',x:ev.clientX,y:ev.clientY,start:planTransform(svgPoint(ev)),keys:[selectionKey('edge',hitEdge.dataset.edge)],singleEdge:hitEdge.dataset.edge,before:clone(p),frame:planFrame,moved:false};$('network-scene').setPointerCapture(ev.pointerId);return}
 const rotation=ev.target.closest('[data-rotate-well],[data-zero-well]');if(rotation){drag={kind:rotation.dataset.zeroWell?'zero':'rotate',id:rotation.dataset.zeroWell||rotation.dataset.rotateWell,x:ev.clientX,y:ev.clientY,before:clone(p),frame:planFrame,moved:false};$('network-scene').setPointerCapture(ev.pointerId);return}const vertex=ev.target.closest('[data-waypoint]'),node=ev.target.closest('[data-well]');
 if(vertex)drag={kind:'point',edge:vertex.dataset.edge,id:vertex.dataset.waypoint,x:ev.clientX,y:ev.clientY,moved:false,frame:planFrame,before:clone(p)};
 else if(node)drag={kind:'node',id:node.dataset.well,x:ev.clientX,y:ev.clientY,moved:false,frame:planFrame,before:clone(p)};
 else if(!ev.target.closest('[data-edge]'))drag={kind:'pan',x:ev.clientX,y:ev.clientY,frame:planFrame,moved:false};
 if(drag)$('network-scene').setPointerCapture(ev.pointerId);
};
$('network-scene').onpointermove=ev=>{
 if(!drag&&state.view==='plan'&&state.tool==='copy-well'){
  const [x,y]=svgPoint(ev);
  $('copy-preview')?.remove();
  $('network-scene').insertAdjacentHTML('beforeend',`<g id="copy-preview" pointer-events="none"><circle cx="${x}" cy="${y}" r="15" fill="#ffeadf" stroke="#ef6017" stroke-width="2" stroke-dasharray="4 3"/><text x="${x+20}" y="${y+4}" class="map-name">Копия</text></g>`);
  return;
 }
 if(!drag){if(state.view==='plan'&&['connect','pipe'].includes(state.tool)&&state.connectFrom){const w=p.wells.find(w=>w.id===state.connectFrom);if(w&&planProject){const a=planProject(w.x,w.y),b=svgPoint(ev);$('connection-preview')?.remove();$('network-scene').insertAdjacentHTML('beforeend',`<g id="connection-preview" pointer-events="none"><line x1="${a[0]}" y1="${a[1]}" x2="${b[0]}" y2="${b[1]}" stroke="#e95b16" stroke-width="3" stroke-dasharray="8 5"/></g>`)}}return}
 if(drag.kind==='pan3d'){const point=svgPoint(ev);if(Math.hypot(point[0]-drag.x,point[1]-drag.y)>3)drag.moved=true;state.pan3dX=drag.panX+point[0]-drag.x;state.pan3dY=drag.panY+point[1]-drag.y;renderCanvas();return}
 if(Math.hypot(ev.clientX-drag.x,ev.clientY-drag.y)<4&&!drag.moved)return;drag.moved=true;
 if(drag.kind==='box'){const end=planTransform(svgPoint(ev));state.selection=[...new Set([...drag.base,...selectionInBox(p,drag.start,end)])];renderCanvas();renderBuilderState();const a=planProject(...drag.start),b=svgPoint(ev);$('network-scene').insertAdjacentHTML('beforeend',`<rect x="${Math.min(a[0],b[0])}" y="${Math.min(a[1],b[1])}" width="${Math.abs(a[0]-b[0])}" height="${Math.abs(a[1]-b[1])}" fill="#1689b920" stroke="#1689b9" stroke-dasharray="5 3" pointer-events="none"/>`);return}
 if(drag.kind==='group'){const q=planTransform(svgPoint(ev));state.selection=drag.keys;const last=clone(p);try{translateSelection(p,drag.before,drag.keys,Math.round((q[0]-drag.start[0])*100)/100,Math.round((q[1]-drag.start[1])*100)/100);drag.wallMoved=preserveWallConnections(p,drag.before,selectionNodes(p,drag.keys))}catch(error){p=last;notify(error.message);return}previewMove();return}
 if(drag.kind==='camera'){state.yaw=((drag.yaw+(ev.clientX-drag.x)*.45+540)%360)-180;state.pitch=Math.max(10,Math.min(80,drag.pitch-(ev.clientY-drag.y)*.35));renderCanvas();return}
 if(drag.kind==='pan'){const rect=$('network-scene').getBoundingClientRect(),scale=Math.min(rect.width/900,rect.height/520),dx=(ev.clientX-drag.x)/scale/state.zoom,dy=(ev.clientY-drag.y)/scale/state.zoom,f=drag.frame;planFrame={scale:f.scale,map:v=>{const q=f.map(v);return[q[0]+dx,q[1]+dy]},unmap:v=>f.unmap([v[0]-dx,v[1]-dy])};const old=drag.frame;drag.frame=planFrame;renderCanvas();drag.frame=old;return}
 if(!planTransform)return;const [x,y]=planTransform(svgPoint(ev));if(['rotate','zero'].includes(drag.kind)){const w=p.wells.find(w=>w.id===drag.id),angle=Math.atan2(y-w.y,x-w.x)*180/Math.PI;if(drag.kind==='zero'){const old=nodeAngle(p,w);w.zeroAngle=normalizeAngle(angle);if(w.rotationMode!=='pipe')w.rotation=normalizeAngle(old-angle)}else{rotateWellTo(p,w,angle)}previewMove();return}const target=drag.kind==='node'?p.wells.find(w=>w.id===drag.id):p.edges.find(e=>e.id===drag.edge)?.waypoints.find(v=>v.id===drag.id);if(!target)return;const last=clone(p);target.x=Math.round(x*100)/100;target.y=Math.round(y*100)/100;if(drag.kind==='node'){try{drag.wallMoved=preserveWallConnections(p,drag.before,[drag.id])}catch(error){p=last;notify(error.message);return}}reconcileRectangularPorts(p,drag.before);previewMove();$('tool-hint').textContent='Перемещение · отпустите для применения · Esc — отмена';
};
$('network-scene').onpointerup=ev=>{
 if(drag){const d=drag;drag=null;if(d.kind==='box'){renderCanvas();renderBuilderState();return}if(d.kind==='group'){if(d.moved){recordChange(d.before,'Перемещение группы');persist();render();const selected=selectionNodes(p,d.keys),affected=p.edges.filter(e=>selected.has(e.from.well)!==selected.has(e.to.well));if(d.wallMoved?.length)notify('Выходы 90° сохранены. Подстроены свободные концы: '+d.wallMoved.join(', '));else if(affected.length)notify('Группа перемещена. Проверьте соседние трубы: '+affected.map(e=>e.name).join(', '))}else if(d.singleEdge)showEdge(d.singleEdge);else{renderCanvas();renderBuilderState()}return}if(['rotate','zero'].includes(d.kind)){if(d.moved){recordChange(d.before,'Поворот колодца');persist()}render();return}if(d.kind==='node'||d.kind==='point'){if(d.moved){recordChange(d.before,'Перемещение '+(d.kind==='node'?'колодца':'вершины'));persist();render();if(d.wallMoved?.length)notify('Выходы 90° сохранены. Подстроены свободные концы: '+d.wallMoved.join(', '))}else if(d.kind==='node')showWell(d.id);else {state.inspectorTab='geometry';showEdge(d.edge);const i=edge().waypoints.findIndex(v=>v.id===d.id);if(i>=0)editRoute('turn',[],i)}return}if(d.moved)return;if(d.kind==='camera'&&d.hit){showEdge(d.hit.pipe||d.hit.edge);return}}
 if(state.view!=='plan'){const hit=ev.target.closest('[data-pipe],[data-edge]');if(hit)showEdge(hit.dataset.pipe||hit.dataset.edge);return}
 if(state.tool==='copy-well'){
  const before=clone(p);
  try{
   const w=copyWellAt(p,state.copySource,...planTransform(svgPoint(ev)));
   recordChange(before,'Копия колодца');setTool('select',false);showWell(w.id);persist();
   notify('Колодец скопирован без труб. Проверьте отметку земли и грунты.');
  }catch(error){p=before;notify(error.message)}
  return;
 }
 if(state.tool==='well'){const xy=planTransform(svgPoint(ev));const before=clone(p);try{const w=addWellAt(p,...xy);recordChange(before,'Поставить колодец');persist();showWell(w.id)}catch(error){p=before;notify(error.message)}return}
 let node=ev.target.closest('[data-well]');if(state.tool==='pipe'&&!node){const before=clone(p),xy=planTransform(svgPoint(ev)),w=addEndpointAt(p,...xy);recordChange(before,'Свободный конец трубы');persist();node={dataset:{well:w.id}}}if(['connect','pipe'].includes(state.tool)){if(!node)return notify('Выберите колодец на плане.');const id=node.dataset.well;if(!state.connectFrom){state.connectFrom=id;showWell(id);renderCanvas();return}if(state.connectFrom===id)return;finishConnection(state.connectFrom,id);return}
 if(node)return showWell(node.dataset.well);const hit=ev.target.closest('[data-edge]');if(hit)return showEdge(hit.dataset.edge);state.selection=[];state.scale='network';render();
};
$('network-scene').onpointercancel=()=>{if(drag?.before)p=drag.before;drag=null;render()};
if(referenceExample){state.scale='edge';state.object='pipe';state.view='plan';state.inspectorOpen=true;$('reference-source').hidden=false;$('reference-source').innerHTML='<strong>Участок из проекта «Кулько»: Д13 → Д13′</strong><p>Лист 3, изменение 4 от 16.09.2026. По чертежу: 28,06 м · КОРСИС ПРО Ø400 SN16 · футляр Ø710×42,1, 27,06 м · подушка ЩПС 0,15 м. Отметки земли: 121,605 → 121,607; низа/лотка: 117,756 → 117,196.</p><p><b>Предварительная модель.</b> Ширина/откосы траншеи, привязка футляра и конструктивные размеры колодцев заданы условно. Отметки низа/лотка приняты за наружный низ. Геология не оцифрована; объёмы требуют уточнения. Полный перечень — «Исходные данные и границы расчёта».</p><details><summary>Показать исходный профиль ↗</summary><img src="assets/kulko-profile3-reference.png" alt="Исходный профиль Д13 — Д13′ — КК2-13, лист 3"><p>Оцифрован первый участок Д13 → Д13′, 28,06 м. Соседний участок на изображении в модель не включён.</p></details><a href="?">Вернуться к основному проекту</a> · <a href="examples/kulko-d13.json" download>Скачать модель JSON</a>';}else{$('reference-source').hidden=true}
if(referenceExample){const source=$('reference-source');source.innerHTML='<details><summary>Кулько · Д13 → Д13′ <span>По чертежу · есть допущения</span></summary><div>'+source.innerHTML+'</div></details>'}
initializeConstructor();render();if(loadMessage)notify(loadMessage);
window.addEventListener('beforeunload',ev=>{if(document.querySelector('[data-invalid-draft]')){ev.preventDefault();ev.returnValue=''}});
projectLibrary=new ProjectLibrary({getModel:()=>p,checkStatus:()=>!p.wells.length||result?.valid?'':uniqueIssues(result?.issues||[]).some(v=>v.severity==='error'&&!isCalculationLimit(v))?'errors':'limited',legacyCandidates:legacyModels(),beforeLeave:()=>{flushEdit();flushRefresh();try{if(document.querySelector('[data-invalid-draft]'))throw Error('Незавершённый ввод');validateProject(p);if(projectLibrary?.active)projectLibrary.schedule(p);return true}catch(error){notify('Перед переходом исправьте незаполненные поля.');return false}},activate:(model,item)=>{
 clearTimeout(pending);editSession=null;p=validateProject(model);const beforeCleanup=clone(p),removed=removeGeneratedLeads(p);history.past=[];history.future=[];layerUndo=null;planFrame=null;lastPlanHTML='';drag=null;
 if(removed){history.record(beforeCleanup,p,'Убрать автоматические изгибы');setTimeout(()=>{persist();notify('Автоматические изгибы убраны. Точки, заданные вручную, сохранены.')},0)}state.selection=[];state.groupMode=false;state.issueFocus=null;state.edgeId=p.edges[0]?.id;state.wellId=p.wells[0]?.id;state.scale=p.edges.length?'edge':'network';state.object=p.edges.length?'pipe':'well';state.view='plan';state.section=0;state.ratio=.5;state.tool=p.wells.length?'select':'well';state.connectFrom=null;state.inspectorTab='geometry';state.inspectorOpen=true;state.page='scene';state.zoom=1;state.zoom3d=1;state.pan3dX=state.pan3dY=0;render();
}});
$('new-project').onclick=()=>projectLibrary.createProject();$('open-file').onchange=ev=>{const file=ev.target.files[0];if(file)projectLibrary.importFile(file);ev.target.value=''};
projectLibrary.start();

function highlightParameterSketches(){const node=document.activeElement,cmd=node?.dataset?.command,path=node?.dataset?.path;let part=cmd==='well-height'?'height':cmd==='well-neck-height'?'neck':cmd==='well-working-height'?'work':cmd==='pipe-length'?'pipe-length':cmd==='diameter-mm'?'pipe-diameter':path?.endsWith('.base')?'base':path?.endsWith('.slab')?'slab':null;
 if(path?.includes('.sections.')){const key=path.split('.').at(-1);part={width:'trench-width',topWidth:'trench-top',left:'trench-left',right:'trench-right',slopeMode:'trench-top'}[key]||part}
 const route=edge();if(route&&path?.endsWith('.invert'))for(const [side,label]of [['from','pipe-from'],['to','pipe-to']]){const i=p.wells.findIndex(w=>w.id===route[side].well),j=p.wells[i]?.ports.findIndex(v=>v.id===route[side].port);if(path===`wells.${i}.ports.${j}.invert`)part=label}
 for(const item of $('inspector').querySelectorAll('[data-dimension]'))item.classList.toggle('part-active',item.dataset.dimension===part)
}
$('inspector').addEventListener('focusin',highlightParameterSketches);
