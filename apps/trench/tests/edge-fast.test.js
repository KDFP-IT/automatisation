import test from 'node:test';
import assert from 'node:assert/strict';
import {seedProject,makeWell,makeSection,integrateEdge,resolveEdge} from '../dist/network-model.js';

function trench(){
 const p=seedProject(),e=p.edges[0];
 for(const [w,x] of [[p.wells[0],0],[p.wells[2],20]]){
  Object.assign(w,{x,y:0,ground:10,kind:'endpoint'});
  w.ports.forEach(port=>port.invert=7);
 }
 e.waypoints=[];
 e.sections=[{...makeSection(),width:2,bedding:0,left:90,right:90}];
 e.layers=[{soil:'ige1',start:1,end:1},{soil:'ige3',start:3,end:3}];
 return {p,e,res:resolveEdge(p,e)};
}

test('a rotated pit clips part of the trench height and multiple cuts retain only the uncovered layers',()=>{
 const {p,e,res}=trench();
 const pit={...makeWell(),x:10,y:0,shape:'rect',width:2,length:6,rotation:90,
  ground:9,wall:0,baseProjection:0,pitMargin:0,pitSlope:0,workingHeight:1,neckHeight:0,slab:0,base:0,pad:0};
 const calculate=wells=>integrateEdge({...p,wells},e,res,{step:.1,crossSamples:20});
 const single=calculate([pit]);
 const near=(a,b)=>assert.ok(Math.abs(a-b)<1e-8);
 near(single.excluded,12);
 near(single.excavation,108);
 near(single.soils.ige1,40);
 near(single.soils.ige3,68);
 const overlapping=calculate([pit,{...pit,ground:9.5}]);
 near(overlapping.excluded,18);
 near(overlapping.soils.ige1,34);
 near(overlapping.soils.ige3,68);
 assert.deepEqual(single,calculate([pit,{...pit,x:50,rotation:32,pitSlope:1}]));
});

test('invalid sampling inputs fail before entering an unbounded loop',()=>{
 const {p,e,res}=trench();
 for(const options of [{crossSamples:Infinity},{crossSamples:NaN},{step:NaN}]){
  assert.throws(()=>integrateEdge(p,e,res,options),/шаг расчёта/);
 }
});
