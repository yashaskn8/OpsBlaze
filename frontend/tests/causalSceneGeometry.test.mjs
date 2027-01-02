import assert from "node:assert/strict";
import { test } from "node:test";
import {createInstrumentGeometry,evidenceStageVisible,stride,lookAt,perspective,multiply} from "../src/causalSceneGeometry.ts";

test("native topology emits finite opaque and translucent triangles with unit surface normals",()=>{
  const g=createInstrumentGeometry();
  for(const vertices of [g.opaque,g.translucent]){
    assert(vertices.length>0);
    assert.equal(vertices.length%(3*stride),0);
    for(let i=0;i<vertices.length;i+=stride){
      for(let j=0;j<stride;j++)assert(Number.isFinite(vertices[i+j]));
      assert(Math.abs(Math.hypot(vertices[i+3],vertices[i+4],vertices[i+5])-1)<1e-5);
      assert(vertices[i+13]>0&&vertices[i+13]<=1);
    }
  }
  assert(g.opaque.length/stride/3<7000,"native topology remains below one third of the previous total triangle count");
  assert(g.translucent.length/stride/3<500,"only small translucent accents are rendered");
});
test("every explanatory stage has its own opaque emitter and transparent edge accent",()=>{
  const g=createInstrumentGeometry();
  for(const vertices of [g.opaque,g.translucent]){
    const seen=new Set();
    for(let i=0;i<vertices.length;i+=stride)if(vertices[i+11]>0&&vertices[i+12]>=0&&vertices[i+12]<=2)seen.add(vertices[i+12]);
    assert.deepEqual([...seen].sort(),[0,1,2]);
  }
});
test("projection keeps a camera's target at the normalized screen center",()=>{
  const t=[0,-.52,0],eye=[4.2,2.52,5.6];
  const vp=multiply(perspective(39*Math.PI/180,1.5,.1,40),lookAt(eye,t));
  const p=[...t,1],out=[];
  for(let r=0;r<4;r++)out[r]=p.reduce((sum,v,j)=>sum+v*vp[j*4+r],0);
  assert(Math.abs(out[0]/out[3])<1e-6);
  assert(Math.abs(out[1]/out[3])<1e-6);
  assert(out[3]>0&&out[2]/out[3]>-1&&out[2]/out[3]<1);
});

test("host and control evidence visibility changes only after its corresponding stage",()=>{
  for(const [stage,expected] of [[-1,[true,true,true]],[0,[true,true,true]],[1,[true,true,true]],[2,[true,true,true]],[-2,[true,false,false]],[-3,[true,true,false]],[3,[false,true,true]],[4,[false,false,true]]]){
    assert.deepEqual([0,1,2].map(step=>evidenceStageVisible(stage,step)),expected);
  }
  const g=createInstrumentGeometry().opaque;
  const codes=new Set();
  for(let i=0;i<g.length;i+=stride)codes.add(g[i+12]);
  for(const code of [-3,-2,3,4])assert(codes.has(code),"geometry includes gated evidence: "+code);
});
test("hypothesis route has five separated segments and never becomes a solid edge",()=>{
  const g=createInstrumentGeometry().opaque;
  const z=[];
  for(let i=0;i<g.length;i+=stride){
    const [x,y,zz]=[g[i],g[i+1],g[i+2]];
    if(g[i+12]===1&&Math.abs(y+.078)<1e-5&&Math.abs(x-1.18)<.03)z.push(zz);
  }
  const segments=[...new Set(z.map(v=>Math.round((v+.39)/.182)))].sort();
  assert.deepEqual(segments,[0,1,2,3,4]);
  assert(z.every(v=>Math.abs(v-(-.39+Math.round((v+.39)/.182)*.182))<=.043));
});
