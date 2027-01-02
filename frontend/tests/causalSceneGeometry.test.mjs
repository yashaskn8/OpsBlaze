import assert from "node:assert/strict";
import { test } from "node:test";
import {createInstrumentGeometry,stride,lookAt,perspective,multiply} from "../src/causalSceneGeometry.ts";

test("native instrument emits finite opaque and translucent triangles with unit surface normals",()=>{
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
  assert.equal(g.opaque.length/stride/3,18360);
  assert.equal(g.translucent.length/stride/3,2280);
});
test("every explanatory stage has its own opaque emitter and transparent optical detail",()=>{
  const g=createInstrumentGeometry();
  for(const vertices of [g.opaque,g.translucent]){
    const seen=new Set();
    for(let i=0;i<vertices.length;i+=stride)if(vertices[i+11]>0)seen.add(vertices[i+12]);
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
