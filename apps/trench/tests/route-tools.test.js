import test from 'node:test';
import assert from 'node:assert/strict';
import {seedProject,makeSection,resolveEdge,crossSection,integrateEdge,validateProject,sectionAt,calculateNetwork} from '../dist/network-model.js';
import {emptyProject,addWellAt,addEndpointAt,connectWells,ProjectHistory} from '../dist/constructor-core.js';
import {nodeAngle,rectangularPort} from '../dist/node-geometry.js';
import {copyBranch,continuousBranch,orderBranch,offsetPath,copyWellAt,legs,setTurn} from '../dist/route-tools.js';
import {setCasings,casingRanges,uncoveredRange} from '../dist/casings.js';
import {drawPlan,drawSection,drawProfile} from '../dist/network-views.js';

const near=(a,b,tol=1e-7)=>assert.ok(Math.abs(a-b)<tol,a+' != '+b);
function route(){
 const p=emptyProject(),a=addWellAt(p,0,0),b=addWellAt(p,20,0),c=addEndpointAt(p,20,15);
 const e=connectWells(p,a.id,b.id),f=connectWells(p,c.id,b.id,{fromPort:c.ports[0].id});
 Object.assign(b,{shape:'rect',rotationMode:'pipe',rotationEdge:f.id,rotation:0,zeroAngle:19});
 b.ports[0].wall=1;b.ports[1].wall=0;
 return {p,a,b,c,e,f};
}
function straight(){
 const p=emptyProject(),a=addEndpointAt(p,0,0),b=addEndpointAt(p,20,0);
 const e=connectWells(p,a.id,b.id,{fromPort:a.ports[0].id,toPort:b.ports[0].id});
 p.soils=seedProject().soils;e.layers=[{soil:'ige1',start:10,end:10}];
 return {p,e,a,b,res:resolveEdge(p,e)};
}
test('offset of mixed direction branch preserves wall orientation, shared ports, history and independence',()=>{
 const {p,e,f,b}=route(),before=structuredClone(p);
 assert.deepEqual(continuousBranch(p,e.id),[e.id,f.id]);
 const copy=copyBranch(p,[e.id,f.id],3),[a1,b1,c1]=copy.wells;
 assert.deepEqual(copy.shifted,[{x:0,y:3},{x:17,y:3},{x:17,y:15}]);
 assert.equal(copy.edges[0].to.well,copy.edges[1].to.well);
 assert.equal(b1.ports.length,2);assert.equal(c1.kind,'endpoint');
 assert.equal(b1.rotationEdge,copy.edges[1].id);near(nodeAngle(p,b1),nodeAngle(p,b));
 for(const edge of copy.edges)assert.ok(rectangularPort(p,b1,edge).valid);
 copy.edges[0].sections[0].width=4;b1.ports[0].invert=110;a1.x=-10;
 assert.deepEqual(p.edges.slice(0,2),before.edges);assert.deepEqual(p.wells.slice(0,3),before.wells);
 validateProject(JSON.parse(JSON.stringify(p)));
 const history=new ProjectHistory();history.record(before,p);assert.deepEqual(history.undo(),before);assert.deepEqual(history.redo(),p);
});
test('copy without wells follows reversed selection and excludes unselected branches',()=>{
 const {p,e,f,b}=route(),d=addWellAt(p,40,0);connectWells(p,b.id,d.id);
 assert.deepEqual(continuousBranch(p,e.id),[e.id]);
 const c=copyBranch(p,[f.id,e.id],2,{withWells:false});
 assert.equal(c.wells.length,3);assert.ok(c.wells.every(w=>w.kind==='endpoint'&&w.ports.every(v=>v.wall===undefined)));
 assert.equal(c.wells[1].x,22);assert.equal(c.wells[1].y,-2);
 validateProject(p);
});
test('incompatible selections, foldbacks and excessive inside offsets are rejected before creating objects',()=>{
 const {p,e,f,b,c,a}=route(),g=connectWells(p,a.id,c.id);
 assert.throws(()=>orderBranch(p,[e.id,f.id,g.id]),/цепочку/);
 const h=connectWells(p,b.id,addWellAt(p,40,0).id);
 assert.throws(()=>orderBranch(p,[e.id,f.id,h.id]),/цепочку/);
 const initial=structuredClone(p);
 assert.throws(()=>copyBranch(p,[e.id,f.id],16),/отрезок/);
 assert.throws(()=>offsetPath([a,b,a],1),/180/);
 assert.deepEqual(initial,p);
});
test('standalone copy keeps materials, heights, layers and orientation but has no live ports',()=>{
 const {p,b}=route();b.layers=[{soil:'s1',bottom:10}];b.backfillSource='imported';b.backfillMaterial='ЩПС';
 const w=copyWellAt(p,b.id,6,7);
 assert.deepEqual(w.ports,[]);assert.equal(w.rotationEdge,undefined);near(nodeAngle(p,w),nodeAngle(p,b));
 assert.equal(w.height,b.height);assert.equal(w.backfillMaterial,'ЩПС');w.layers[0].bottom=12;assert.equal(b.layers[0].bottom,10);
 assert.notEqual(w.name,b.name);assert.notEqual(w.id,b.id);
});
test('adding and editing a turn preserves downstream legs, levels and a single pipe without artificial wells',()=>{
 const {p,e,b}=straight();
 setTurn(p,e.id,{station:10,angle:90});near(b.x,10);near(b.y,10);
 setTurn(p,e.id,{station:14,angle:-45});
 const ref=e.waypoints[1].id;
 setTurn(p,e.id,{index:0,angle:30,station:8});
 const parts=legs(resolveEdge(p,e));
 near(parts[0].length,8);near(parts[1].length,4);near(parts[2].length,6);
 near(parts[1].turn,30);near(parts[2].turn,-45);assert.equal(e.waypoints[1].id,ref);
 assert.equal(p.wells.length,2);assert.equal(p.edges.length,1);near(b.ports[0].invert,118.5);
 const before=structuredClone(p);
 for(const opts of [{angle:180,station:4},{angle:10,station:8},{angle:45,station:0}])assert.throws(()=>setTurn(p,e.id,opts));
 assert.deepEqual(p,before);
});
test('inserted turn respects manually set profile and keeps the original fixed levels',()=>{
 const p=seedProject(),e=p.edges[0],original=e.waypoints[0].invert;
 setTurn(p,e.id,{angle:0,station:7.09});near(e.waypoints[0].invert,(p.wells[0].ports[0].invert+original)/2);
 near(e.waypoints[1].invert,original);
});
test('turn cannot silently break a rectangular connection and partial branch keeps manual orientation',()=>{
 const {p,e,b}=route(),before=structuredClone(p);
 assert.throws(()=>setTurn(p,e.id,{angle:40,station:7}),/90/);assert.deepEqual(p,before);
 const copy=copyBranch(p,[e.id],4);near(nodeAngle(p,copy.wells[1]),nodeAngle(p,b));
 assert.equal(copy.wells[1].rotationMode,'manual');
});
const range={start:3,end:9,diameter:710,wall:42.1};
test('millimetre casing covers only the chosen stations, changes quantities and is rendered on plan, section and profile',()=>{
 const {p,e,res}=straight();e.sections[0].left=e.sections[0].right=90;
 const before=integrateEdge(p,e,res,{crossSamples:512});
 setCasings(e,res,[range]);
 assert.equal(e.sections.length,3);assert.equal(sectionAt(e,res,2).casing,0);near(sectionAt(e,res,3).casing,.71);near(sectionAt(e,res,8).casingWall,.0421);assert.equal(sectionAt(e,res,9).casing,0);
 const result=calculateNetwork(p,{crossSamples:512}),after=result.edges[e.id];assert.deepEqual(result.errors,[]);
 near(after.excavation-before.excavation,6*.9*.155,.00001);
 near(after.pipe-before.pipe,6*Math.PI*(.71**2-.4**2)/4,.002);
 assert.match(drawPlan(p,result).html,/#596a77/);assert.match(drawProfile(p,e,res),/#566d7d/);
 assert.match(drawSection(p,e,res,.3),/#a3b0ba99/);assert.doesNotMatch(drawSection(p,e,res,.8),/#a3b0ba99/);
 setCasings(e,res,[]);assert.equal(e.sections.length,1);near(integrateEdge(p,e,res,{crossSamples:512}).excavation,before.excavation);
});
test('several sleeves across independent trench and support zones preserve original sections on removal',()=>{
 const {p,e,res}=straight();e.sections=[makeSection(0,.3),makeSection(.3,.55),makeSection(.55,1)];
 e.sections[1].method='supports';e.sections[2].width=2;
 const original=e.sections.map(v=>v.id);
 const two={...range,start:12,end:20};
 setCasings(e,res,[two,range]);assert.equal(casingRanges(e,res).length,2);
 assert.equal(sectionAt(e,res,7).method,'supports');assert.equal(sectionAt(e,res,15).width,2);
 validateProject(p);
 assert.deepEqual(uncoveredRange(casingRanges(e,res),20),[0,3]);
 setCasings(e,res,[]);assert.deepEqual(e.sections.map(v=>v.id),original);
});
test('partial casing preserves untouched downstream slope in top width mode and supports repeat edits',()=>{
 const {p,e,res}=straight();Object.assign(e.sections[0],{slopeMode:'top',topWidth:6});p.wells[1].ground=123;
 const r=resolveEdge(p,e),old=crossSection(e,r,e.sections[0],19);
 setCasings(e,r,[range]);near(crossSection(e,r,e.sections.at(-1),19).top,old.top);
 setCasings(e,r,[{...range,start:2,end:8}]);near(crossSection(e,r,e.sections.at(-1),19).top,old.top);
 setCasings(e,r,[]);assert.equal(e.sections.length,1);near(e.sections[0].topWidth,6);
});
test('bad intervals and wall dimensions never partially apply',()=>{
 const {e,res}=straight(),before=structuredClone(e);
 for(const list of [[range,range],[{...range,start:-1}],[{...range,end:21}],[{...range,wall:200}],[{...range,start:9}],[{...range,end:NaN}]])assert.throws(()=>setCasings(e,res,list));
 assert.deepEqual(e,before);
});
test('fixed or proportional transfer of internal zone boundaries and casing on a bend',()=>{
 const {p,e,res}=straight();setTurn(p,e.id,{angle:90,station:10});setCasings(e,res,[range]);
 const fixed=copyBranch(p,[e.id],2,{zoneMode:'fixed'}).first;
 near(casingRanges(fixed,resolveEdge(p,fixed))[0].end,9);
 const scaled=copyBranch(p,[e.id],2).first;near(casingRanges(scaled,resolveEdge(p,scaled))[0].end,7.2);
 const before=structuredClone(p);
 assert.throws(()=>copyBranch(p,[e.id],6,{zoneMode:'fixed'}),/граница/);
 assert.deepEqual(p,before);
});
