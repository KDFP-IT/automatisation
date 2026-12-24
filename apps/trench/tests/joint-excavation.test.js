import test from 'node:test';import assert from 'node:assert/strict';
import {emptyProject,addEndpointAt,connectWells} from '../dist/constructor-core.js';
import {seedProject,calculateNetwork} from '../dist/network-model.js';
const near=(a,b,eps=.02)=>assert.ok(Math.abs(a-b)<eps,`${a} != ${b} (±${eps})`);
function project(){const p=emptyProject();p.soils=seedProject().soils;return p}
function edge(p,a,b,depth=2){const x=addEndpointAt(p,...a,{ground:0,invert:-depth}),y=addEndpointAt(p,...b,{ground:0,invert:-depth}),e=connectWells(p,x.id,y.id,{fromPort:x.ports[0].id,toPort:y.ports[0].id});Object.assign(e,{diameter:.2,pipeWall:.01});Object.assign(e.sections[0],{width:2,left:90,right:90,bedding:0,around:false,protection:0});e.layers=[{soil:p.soils[0].id,start:20,end:20}];return e}
const options={step:.1,crossSamples:256};
test('perpendicular grade-separated pipes share one excavation volume, while pipe clashes remain errors',()=>{const p=project();edge(p,[-10,0],[10,0],2);const b=edge(p,[0,-10],[0,10],3);const r=calculateNetwork(p,options);assert.deepEqual(r.errors,[]);near(r.total.excavation,192);near(r.joints.reduce((n,v)=>n+v.excavation,0),8);near(r.total.pipe,2*Math.PI*.1**2*20,.01);near(r.total.excavation,r.total.pipe+r.total.fill+r.total.backfill,1e-7);near(Object.values(r.total.soils).reduce((a,b)=>a+b,0),r.total.excavation,1e-7);for(const w of p.wells.filter(w=>[b.from.well,b.to.well].includes(w.id)))w.ports[0].invert=-2;assert.ok(calculateNetwork(p,options).issues.some(v=>v.code==='pipe-clash'&&v.severity==='error'))});
test('parallel bedding and excavation are unions, with no duplicate fill and no negative edge quantities',()=>{const p=project();for(const y of [0,1])edge(p,[-10,y],[10,y]).sections[0].bedding=.2;const r=calculateNetwork(p,options);assert.deepEqual(r.errors,[]);near(r.total.excavation,132);near(Object.values(r.edges).reduce((n,v)=>n+v.bedding,0)+r.joints.reduce((n,v)=>n+v.bedding,0),12);near(r.total.excavation,r.total.pipe+r.total.fill+r.total.backfill,1e-7);for(const v of [...Object.values(r.edges),...r.joints])for(const key of ['excavation','pipe','fill','backfill'])assert.ok(v[key]>=0)});
test('triple overlap is counted once and results do not depend on edge array order',()=>{const p=project();for(const y of [0,.5,1])edge(p,[-10,y],[10,y]);const r=calculateNetwork(p,options);assert.deepEqual(r.errors,[]);near(r.total.excavation,120);assert.ok(r.joints.some(v=>v.edgeIds.length===3));p.edges.reverse();const reversed=calculateNetwork(p,options);near(reversed.total.excavation,r.total.excavation,1e-7);near(reversed.total.backfill,r.total.backfill,1e-7)});
test('sloping walls agree with an independent analytic union and converge with refinement',()=>{const p=project();for(const y of [0,1]){const e=edge(p,[-10,y],[10,y]);e.sections[0].left=e.sections[0].right=45}const coarse=calculateNetwork(p,{step:.2,crossSamples:64}),fine=calculateNetwork(p,{step:.1,crossSamples:256});assert.deepEqual(fine.errors,[]);near(fine.total.excavation,200,.04);assert.ok(Math.abs(fine.total.excavation-200)<=Math.abs(coarse.total.excavation-200)+.005)});
test('contradictory soil types in the same overlap prevent an authoritative total',()=>{const p=project();edge(p,[-10,0],[10,0]);edge(p,[-10,1],[10,1]).layers[0].soil=p.soils[1].id;const r=calculateNetwork(p,options);assert.equal(r.valid,false);assert.ok(r.issues.some(v=>v.code==='joint-soil-conflict'));assert.ok(r.errors.some(v=>v.includes('разные грунты')))});
test('missing soil remains an input error, not an unsupported overlap, and disjoint trenches keep legacy values',()=>{const p=project();edge(p,[-10,0],[10,0]);edge(p,[-10,1],[10,1]).layers=[];const r=calculateNetwork(p,options);assert.equal(r.valid,false);assert.equal(r.joints.length,0);assert.ok(r.issues.some(v=>v.jointStatus==='pending'));const q=project();edge(q,[-10,0],[10,0]);edge(q,[-10,8],[10,8]);const a=calculateNetwork(q);assert.deepEqual(a.errors,[]);near(a.total.excavation,160);assert.equal(a.joints.length,0)});
import {makeWell,makeEdge} from '../dist/network-model.js';
function bend(){
 const p=project(),a=addEndpointAt(p,-6.06,0,{ground:123.555,invert:121}),
  b=addEndpointAt(p,0,0,{ground:123.49,invert:121}),c=addEndpointAt(p,0,62.7,{ground:123.941,invert:121});
 const first=makeEdge(p,a.id,b.id),second=makeEdge(p,b.id,c.id);
 p.edges.push(first,second);
 for(const e of p.edges){
  Object.assign(e.sections[0],{width:2,left:90,right:90,bedding:0,around:false,protection:0});
  e.layers=[.5,1.5,4.08].map((start,i)=>({soil:p.soils[i].id,start,end:e===first?start:[1,2,4.83][i]}));
 }
 return p;
}
test('a bend with matching node profiles shares a single soil surface without changing volumes or inputs',()=>{
 const p=bend(),initial=structuredClone(p),r=calculateNetwork(p);
 assert.deepEqual(r.errors,[]);assert.ok(r.valid);assert.deepEqual(p,initial);
 const info=r.issues.find(i=>i.code==='joint-soil-aligned');
 assert.equal(info.severity,'warning');assert.ok(info.maxSpread>0);assert.ok(info.guidance.facts[0].includes('мм'));
 assert.deepEqual(info.guidance.repairs.map(v=>v.path.split('.').at(-1)).sort(),['end','start']);
 assert.equal(r.joints.length,1);
 const j=r.joints[0];
 // In the 1x1 overlap the mean of two linear contacts is exact at its centroid.
 const levelA=123.49+.065*.5/6.06,levelB=123.49+.451*.5/62.7;
 const contact=(levelA-.5+levelB-(.5+.5*.5/62.7))/2;
 // The middle layer is 1 m thick, so its volume gives the sampled plan area.
 const sampledArea=j.soils[p.soils[1].id];
 near(sampledArea,1,.01);
 near(j.soils[p.soils[2].id]/sampledArea,contact-1-121,.0001);
 for(const row of [r.total,...r.joints,...Object.values(r.edges)])near(Object.values(row.soils).reduce((a,b)=>a+b,0),row.excavation,1e-7);
 const single=structuredClone(p);
 for(const edge of single.edges)edge.layers=[{soil:single.soils[0].id,start:6,end:6}];
 const ref=calculateNetwork(single);
 for(const k of ['excavation','backfill','pipe','fill'])near(r.total[k],ref.total[k],1e-7);
 p.edges.reverse();assert.deepEqual(calculateNetwork(p).total.soils,r.total.soils);
});
test('unmatched depths or soil identities at the bend stay actionable blocking errors',()=>{
 for(const change of [{start:.8},{soil:seedProject().soils[2].id}]){
  const p=bend();Object.assign(p.edges[1].layers[0],change);
  const r=calculateNetwork(p),conflict=r.issues.find(i=>i.code==='joint-soil-conflict');
  assert.equal(r.valid,false);assert.equal(conflict.severity,'error');
  assert.ok(conflict.guidance.title.includes('слой 1'));
  assert.deepEqual(conflict.guidance.repairs.map(t=>t.path.split('.').at(-1)),change.start?['end','start']:['soil','soil']);
 }
});
import {networkReport,reportTable} from '../dist/network-linked.js';
test('well pit is excluded from shared trench volume and all report rows reconcile exactly',()=>{const p=project(),well=makeWell('Узел',0,0,p);Object.assign(well,{ground:0,workingHeight:4,neckHeight:.5,slab:.2,base:.2,wall:.1,diameter:1,baseProjection:0,pitMargin:0,pitSlope:0,pad:0,padMargin:0});well.layers=[{soil:p.soils[0].id,bottom:20}];p.wells.push(well);
 for(const [xy,depth]of [[[-10,0],2],[[10,0],2],[[0,-10],3],[[0,10],3]]){const end=addEndpointAt(p,...xy,{ground:0,invert:-depth}),e=makeEdge(p,end.id,well.id);end.ports.at(-1).invert=well.ports.at(-1).invert=-depth;Object.assign(e,{diameter:.2,pipeWall:.01});Object.assign(e.sections[0],{width:2,left:90,right:90,bedding:0,around:false,protection:0});e.layers=[{soil:p.soils[0].id,start:20,end:20}];p.edges.push(e)}
 const r=calculateNetwork(p,options);assert.deepEqual(r.errors,[]);near(r.total.excavation,192-1.2*1.2*3+1.2*1.2*4.9,.03);near(r.joints.reduce((n,v)=>n+v.excavation,0),(4-1.2*1.2)*2,.03);const report=networkReport(p,r);near(report.edges.excavation+report.wells.excavation+report.joints.excavation,r.total.excavation,1e-7);near(report.edges.backfill+report.wells.backfill+report.joints.backfill,r.total.backfill,1e-7);assert.ok(reportTable(p,r).includes('joint-report-row'));assert.ok(reportTable(p,r).includes('Итого стыки'))});
test('different bottom depths and asymmetric slopes use a 3D union, not a surface-area subtraction',()=>{const p=project(),a=edge(p,[-10,0],[10,0],2);p.wells.find(w=>w.id===a.to.well).ports[0].invert=-4;edge(p,[-10,1],[10,1],3);const r=calculateNetwork(p,options);assert.deepEqual(r.errors,[]);near(r.total.excavation,185,.03);const q=project();for(const y of [0,1]){const e=edge(q,[-10,y],[10,y]);e.sections[0].left=Math.atan2(1,.5)*180/Math.PI;e.sections[0].right=45}const asymmetric=calculateNetwork(q,options);assert.deepEqual(asymmetric.errors,[]);near(asymmetric.total.excavation,180,.05)});
