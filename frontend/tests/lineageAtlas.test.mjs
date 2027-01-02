import assert from "node:assert/strict";
import { test } from "node:test";
import { lineageNeighborhood } from "../src/lineageAtlas.ts";
const a = { id: "incident:a", kind: "incident", status: "OPEN" };
const b = { id: "evidence:b", kind: "evidence", status: "UNKNOWN" };
const c = { id: "outcome:c", kind: "outcome", status: "DISPUTED" };
const link = (from, to, relation = "recorded_reference") => ({ from, to, relation });

test("preserves edge direction, parallel labels and self-links without a manufactured cause", () => {
  const edges = [link(b.id,a.id), link(a.id,b.id), link(a.id,b.id,"another"), link(a.id,a.id), link(b.id,c.id)];
  const m = lineageNeighborhood([b,c,a], edges, null);
  assert.equal(m.focus, a);
  assert.deepEqual(m.incoming, [b]); assert.deepEqual(m.outgoing, [b]);
  assert.equal(m.links.length, 4); assert.equal(m.links[2].edge.relation, "another");
  assert.equal(m.links[3].direction, "self");
  assert.ok(!m.links.some(({edge})=>edge.to === c.id));
});
test("a dangling endpoint remains an explicit reference, not an invented peer", () => {
  const m=lineageNeighborhood([a,a], [link(a.id,"missing"),link("other",a.id)], null);
  assert.equal(m.records.length,1); assert.equal(m.links.length,2);
  assert.deepEqual(m.incoming,[]); assert.deepEqual(m.outgoing,[]);
  assert.ok(m.links.every(l=>l.peer === undefined));
});
test("focus can reach records beyond the old twelve-record cutoff", () => {
  const many=Array.from({length:19},(_,i)=>({...b,id:"evidence:"+i}));
  const m=lineageNeighborhood([a,...many], many.map(n=>link(a.id,n.id)), many[18].id);
  assert.equal(m.focus?.id,many[18].id);assert.deepEqual(m.incoming,[a]);
});
test("a removed focus falls back to a loaded record; empty input stays empty", () => {
  assert.equal(lineageNeighborhood([c], [], a.id).focus,c);
  assert.equal(lineageNeighborhood([],[],a.id).focus,undefined);
});
