import assert from "node:assert/strict";
import { test } from "node:test";
import { fetchCommandRegister, parseCommandRegister, parseCommandDetail, parseCoordination, saveCoordination } from "../src/incidentCommand.ts";

const id = "12345678-1234-1234-1234-123456789abc";
const other = "22345678-1234-1234-1234-123456789abc";
const stamp = "2026-12-01T00:00:00Z";
const pageCursor = `2026-12-01T00:00:00+00:00!-!${"a".repeat(64)}`;
const nextCursor = pageCursor.replace("!-!", `!${id}!`);
const coordination = () => ({revision:0,severity:null,owner_team:null,ack_target_minutes:null,resolve_target_minutes:null,acknowledged_at:null,ack_target:null,resolve_target:null});
const row = () => ({ id, target_id:"db", status_projection:"INVESTIGATING", status_version:2, created_at:stamp, phase_entered_at:stamp,coordination:coordination() });
const register = () => ({ observed_at:stamp, counts:{total:1, active:1, review_acknowledged:0, investigating:1, acknowledged_active:0, awaiting_approval:0, verified_24h:0},
  rows:[row()], truncated:false, page_cursor:pageCursor, next_cursor:null, active_target_groups:[{target:"db",count:1}] });
const detail = () => ({ incident_id:id, status_version:2, observed_at:stamp, events:[{id:"9007199254740993",kind:"CREATED",created_at:stamp,projection_version:1}],
  timeline_partial:false, evidence_count:0, evidence_sources:[], evidence_targets:[], evidence_targets_partial:false, trace_ref_count:0, plan:null, coordination:coordination(),coordination_history:[],coordination_history_partial:false });
test("register projects only recognized fields and rejects invalid counts and duplicate records", () => {
  assert.deepEqual(parseCommandRegister({...register(),private:"secret"}, "ACTIVE"), register());
  for (const change of [
    {counts:{...register().counts,active:2}}, {rows:[row(),row()]}, {rows:[{...row(),id:"../bad"}]},
    {rows:[{...row(),status_projection:"VERIFIED"}]}, {active_target_groups:[{target:"db",count:2}]},
    {rows:Array.from({length:51},row)}, {rows:[{...row(),created_at:"2026-12-01T00:00:00"}]},
    {page_cursor:"invalid"}, {next_cursor:nextCursor}, {truncated:true},
  ]) assert.throws(()=>parseCommandRegister({...register(),...change}, "ACTIVE"));
});
test("detail requires matching incident, ordered lossless event identifiers and evidence totals", () => {
  assert.deepEqual(parseCommandDetail(detail(),id),detail());
  for (const change of [{incident_id:other},{events:[detail().events[0],detail().events[0]]},
    {events:[{...detail().events[0],id:"9223372036854775808"}]},
    {evidence_sources:[{source:"metrics",count:1}]},{plan:{action_id:"restart",status:"PROPOSED",version:-1}}]) {
    assert.throws(()=>parseCommandDetail({...detail(),...change},id));
  }
});
test("bounded search uses authenticated same-origin requests", async t => {
  const fetch=t.mock.method(globalThis,"fetch",async()=>Response.json(register()));
  const signal=new AbortController().signal;
  assert.deepEqual(await fetchCommandRegister({Authorization:"Bearer fixture"},signal,"24h","ACTIVE","db%&"),register());
  const [path,init]=fetch.mock.calls[0].arguments;
  assert.equal(path,"/v1/operations/incidents?window=24h&status=ACTIVE&query=db%25%26&severity=ALL&owner=&limit=12");
  assert.equal(init.signal,signal);
  assert.equal(init.redirect,"error");
  assert.equal(init.headers.Authorization,"Bearer fixture");
});

test("sends only a validated cursor and rejects inconsistent page boundaries", async t => {
  const page = { ...register(), truncated:true, next_cursor:nextCursor };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(page));
  const signal = new AbortController().signal;
  assert.deepEqual(await fetchCommandRegister({}, signal, "all", "ACTIVE", "", "ALL", "", pageCursor), page);
  assert.equal(new URL(fetch.mock.calls[0].arguments[0], "http://test").searchParams.get("cursor"), pageCursor);
  await assert.rejects(fetchCommandRegister({}, signal, "all", "ACTIVE", "", "ALL", "", "../bad"));
  assert.throws(() => parseCommandRegister({ ...page, next_cursor:nextCursor.replace(id, other) }, "ACTIVE"));
});

test("coordination targets and revision zero are internally consistent", () => {
  assert.deepEqual(parseCoordination(coordination()),coordination());
  for(const change of [{revision:0,severity:"SEV1"},{revision:1001},{severity:"P0"},
    {revision:1,ack_target_minutes:15},{revision:1,owner_team:"<invalid>"},
    {revision:1,resolve_target_minutes:0}]) {
    assert.throws(()=>parseCoordination({...coordination(),...change}));
  }
});
test("detail rejects impossible evidence targets and invalid trace counts",()=>{
  for(const change of [{evidence_targets:[{target:"db",count:1}]},{trace_ref_count:-1},
    {evidence_targets_partial:"true"},{coordination:{...coordination(),revision:1}}]) {
    assert.throws(()=>parseCommandDetail({...detail(),...change},id));
  }
});
test("coordination write uses version precondition and rejects conflict",async t=>{
  const updated={...coordination(),revision:1,severity:"SEV1"};
  const mock=t.mock.method(globalThis,"fetch",async()=>Response.json(updated));
  const edit={severity:"SEV1",owner_team:null,ack_target_minutes:null,resolve_target_minutes:null,acknowledge:false};
  const signal=new AbortController().signal;
  assert.deepEqual(await saveCoordination({},signal,id,0,edit),updated);
  const [path,init]=mock.mock.calls[0].arguments;
  assert.equal(path,"/v1/operations/incidents/"+id+"/coordination");
  assert.equal(init.method,"PUT");assert.equal(init.headers["If-Match"],"0");
  mock.mock.mockImplementation(async()=>new Response("",{status:409}));
  await assert.rejects(saveCoordination({},signal,id,0,edit),/changed or is closed/);
});
