import test from 'node:test';
import assert from 'node:assert/strict';
import {emptyProject,addEndpointAt,connectWells} from '../dist/constructor-core.js';
import {seedProject,makeWell,resolveEdge,crossSection,wellGeometry,pitInterval} from '../dist/network-model.js';
import {integrateJointTrenches} from '../dist/joint-excavation.js';

test('one trench column keeps the right soils, fill and imported backfill above and below a rotated pit',()=>{
 const p=emptyProject();p.soils=seedProject().soils;
 const a=addEndpointAt(p,0,0,{ground:10,invert:7}),b=addEndpointAt(p,20,0,{ground:10,invert:7});
 const edge=connectWells(p,a.id,b.id,{fromPort:a.ports[0].id,toPort:b.ports[0].id});
 Object.assign(edge,{diameter:.4,backfillSource:'imported',backfillMaterial:'Песок'});
 Object.assign(edge.sections[0],{width:2,bedding:.2,left:90,right:90,around:true,protection:.3});
 edge.layers=[.5,1.5,4].map((depth,i)=>({soil:p.soils[i].id,start:depth,end:depth}));
 const pit={...makeWell(),x:10,y:0,shape:'rect',width:2,length:6,rotation:90,
  ground:9,wall:0,baseProjection:0,pitMargin:0,pitSlope:0,workingHeight:1,neckHeight:0,slab:0,base:0,pad:0};
 const calculate=wells=>integrateJointTrenches({...p,wells:[a,b,...wells]},[edge],{resolveEdge,crossSection,wellGeometry,pitInterval});
 const single=calculate([pit]),r=single.edges[edge.id];
 const near=(a,b,tol=1e-8)=>assert.ok(Math.abs(a-b)<tol,`${a} vs ${b}`);
 // 20 × 2 × 3.2 m minus a 6 × 2 × 1 m cut through layers 2 and 3.
 near(r.excavation,116);
 near(r.soils.ige1,20);near(r.soils.ige3,34);near(r.soils.ige5,62);
 near(r.pipe,Math.PI*.2**2*20,.02);
 near(r.bedding,8);near(r.around+r.pipe,16);near(r.protection,12);
 near(r.nativeBackfill,0);near(r.importedBackfill,80);near(r.backfill,80);
 assert.deepEqual(single,calculate([pit,{...pit,x:50,rotation:31,pitSlope:1}]));
});
