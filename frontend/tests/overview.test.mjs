import assert from "node:assert/strict";
import { test } from "node:test";
import { activeIncidents, affectedTargets, currentMonitoring, fetchScopedIncident, loadOverview, monitoringFreshness, parseIncidents, parseQueue, queueKeys, snapshotState } from "../src/overview.ts";
import { workspaceLocation } from "../src/workspacePaths.ts";

const id = n => `00000000-0000-0000-0000-${String(n).padStart(12, "0")}`;
const incident = (n, target = "checkout", status = "INVESTIGATING") => ({id: id(n), target_id: target, status_projection: status, status_version: 1, created_at: "2026-11-30T00:00:00Z"});
const queue = () => Object.fromEntries(queueKeys.map(key => [key, 0]));
const monitor = () => ({source_id:"monitor",snapshot_sha256:"a".repeat(64),observed_at:"2026-11-30T00:00:00Z",summary:{firing:1,pending:0,unmatched:0,breached:1,incomplete:0,telemetry_complete:true,decision:"REVIEW_FIRING",status:"COMPLETED",review_kind:"LOCAL_RULE_TRIAGE",promotion_eligible:false}});

test("overview address preserves existing incident default", () => {
  assert.deepEqual(workspaceLocation("#operations-overview"), {workspace:"operations-overview",target:"operations-overview"});
  assert.equal(workspaceLocation("").workspace,"incident-snapshot");
});
test("queue counts require integers and never coerce missing data to zero", () => {
  assert.deepEqual(parseQueue({...queue(),private:"secret"}),queue());
  for (const value of [null,{}, {...queue(),active_incidents:-1}, {...queue(),active_incidents:true}, {...queue(),active_incidents:Number.MAX_SAFE_INTEGER+1}]) assert.throws(()=>parseQueue(value));
});
test("incident register validates identity, state, count and fields", () => {
  assert.deepEqual(parseIncidents([{...incident(1),secret:"not projected"}]),[incident(1)]);
  for (const value of [[incident(1),incident(1)], [incident(1,"a","UNKNOWN")], [{...incident(1),created_at:"bad"}], [{...incident(1),id:"../bad"}], Array.from({length:51},(_,i)=>incident(i)), [{...incident(1),status_version:0.5}]]) assert.throws(()=>parseIncidents(value));
});
test("active filter and affected-target totals use only recent active records", () => {
  const items = [incident(1),incident(2,"db"),incident(3,"db","AWAITING_APPROVAL"),incident(4,"db","VERIFIED")];
  assert.deepEqual(activeIncidents(items,"DB","ALL").map(x=>x.id),[id(2),id(3)]);
  assert.deepEqual(activeIncidents(items,"","AWAITING_APPROVAL").map(x=>x.id),[id(3)]);
  assert.deepEqual(affectedTargets(items),[{target:"db",incidents:2},{target:"checkout",incidents:1}]);
});
test("local SQLite timestamps enter the same UTC window as explicit UTC timestamps", () => {
  const items = parseIncidents([{ ...incident(1), created_at: "2026-11-30T00:00:00" },
    { ...incident(2), created_at: "2026-11-30T05:30:00+05:30" }]);
  assert.equal(items[0].created_at, "2026-11-30T00:00:00Z");
  assert.deepEqual(activeIncidents(items, "", "ALL", "1h", Date.parse("2026-11-30T01:00:00Z")).map(item => item.id), [id(1), id(2)]);
});
test("old or future timestamps are not labeled recent", () => {
  const now = Date.parse(monitor().observed_at);
  assert.equal(monitoringFreshness(monitor(),now),"recent");
  assert.equal(monitoringFreshness(monitor(),now+300001),"stale");
  assert.equal(monitoringFreshness(monitor(),now-30001),"clock mismatch");
});
test("all reads use same-origin authenticated transport and project data",async t=>{
  const fetch=t.mock.method(globalThis,"fetch",async path=>Response.json(path.includes("queues")?queue():path.includes("monitoring")?monitor():[incident(1)]));
  const signal=new AbortController().signal;
  const data=await loadOverview({Authorization:"Bearer fixture"},"monitor",signal);
  assert.equal(data.queue.active_incidents,0); assert.equal(data.incidents.length,1); assert.equal(data.monitoringState,"available");
  assert.equal(fetch.mock.calls.length,3);
  for(const call of fetch.mock.calls){ assert.equal(call.arguments[1].signal,signal); assert.equal(call.arguments[1].redirect,"error");assert.equal(call.arguments[1].headers.Authorization,"Bearer fixture"); }
});
test("partial failures are unavailable, not successful zero values",async t=>{
  t.mock.method(globalThis,"fetch",async path=>path.includes("monitoring")?new Response(null,{status:404}):path.includes("queues")?Response.json({active_incidents:0}):Response.json([]));
  const data=await loadOverview({},"monitor",new AbortController().signal);
  assert.equal(data.queue,null); assert.deepEqual(data.incidents,[]); assert.equal(data.monitoringState,"empty");
});
test("aborted requests cannot return a snapshot",async t=>{
  t.mock.method(globalThis,"fetch",async()=>Response.json([]));
  const controller=new AbortController(); controller.abort();
  await assert.rejects(loadOverview({},"monitor",controller.signal),/cancelled/);
});

test("incident time windows include exact boundaries, reject future dates and compose with search", () => {
  const now = Date.parse("2026-12-01T00:00:00Z");
  const at = (n, age, target = "db", status = "INVESTIGATING") => ({ ...incident(n, target, status), created_at: new Date(now-age).toISOString() });
  const items = [at(1, 0), at(2, 3600000), at(3, 3600001), at(4, -1), at(5, 86400001), at(6, 10, "other"), at(7, 0, "db", "VERIFIED")];
  assert.deepEqual(activeIncidents(items, "DB", "ALL", "1h", now).map(x=>x.id), [id(1),id(2)]);
  assert.deepEqual(activeIncidents(items, "DB", "ALL", "24h", now).map(x=>x.id), [id(1),id(2),id(3)]);
  assert.deepEqual(activeIncidents(items, "DB", "ALL", "7d", now).map(x=>x.id), [id(1),id(2),id(3),id(5)]);
  assert.deepEqual(activeIncidents(items, "DB", "ALL", "1h", NaN), []);
});
test("snapshot status distinguishes fresh data, partial reads, stale clocks and complete failures", () => {
  const now = Date.parse(monitor().observed_at);
  const data = {queue:queue(),incidents:[],monitoring:monitor(),monitoringState:"available",receivedAt:now};
  assert.equal(snapshotState(data,now),"current");
  assert.equal(snapshotState({...data,queue:null},now),"partial");
  assert.equal(snapshotState({...data,monitoring:null,monitoringState:"empty"},now),"partial");
  assert.equal(snapshotState(data,now+90001),"stale");
  assert.equal(snapshotState(data,now-30001),"stale");
  assert.equal(snapshotState({...data,monitoring:{...monitor(),observed_at:new Date(now-300001).toISOString()}},now),"stale");
  assert.equal(snapshotState({...data,queue:null,incidents:null,monitoring:null},now),"unavailable");
  assert.equal(snapshotState(null,now),"unavailable");
});


test("deep-linked incident lookup is authenticated and rejects mismatched records",async t=>{
  const signal=new AbortController().signal;
  const mock=t.mock.method(globalThis,"fetch",async()=>Response.json(incident(1)));
  assert.deepEqual(await fetchScopedIncident(id(1),{Authorization:"Bearer fixture"},signal),incident(1));
  assert.equal(mock.mock.calls[0].arguments[0],"/v1/incidents/"+id(1));
  assert.equal(mock.mock.calls[0].arguments[1].signal,signal);
  assert.equal(mock.mock.calls[0].arguments[1].headers.Authorization,"Bearer fixture");
  assert.equal(mock.mock.calls[0].arguments[1].redirect,"error");
  await assert.rejects(fetchScopedIncident(id(2),{},signal));
  await assert.rejects(fetchScopedIncident("../bad",{},signal));
  assert.equal(mock.mock.calls.length,2);
  mock.mock.mockImplementation(async()=>new Response(null,{status:404}));
  await assert.rejects(fetchScopedIncident(id(1),{},signal),/unavailable/);
});
test("deep-link lookup does not publish records after cancellation",async t=>{
  const controller=new AbortController();
  t.mock.method(globalThis,"fetch",async()=>{controller.abort();return Response.json(incident(1));});
  await assert.rejects(fetchScopedIncident(id(1),{},controller.signal),/mismatch/);
  await assert.rejects(fetchScopedIncident(id(1),{},controller.signal),/Invalid incident request/);
});

test("invalid observation or browser clocks cannot be classified as recent", () => {
  const report = monitor();
  const now = Date.parse(report.observed_at);
  assert.equal(monitoringFreshness({ ...report, observed_at: "bad" }, now), "clock mismatch");
  assert.equal(monitoringFreshness(report, Number.NaN), "clock mismatch");
});


test("current health uses only recent monitoring and keeps the recorded observation intact", () => {
  const report = monitor();
  const now = Date.parse(report.observed_at);
  assert.equal(currentMonitoring(report, now + 300000), report);
  assert.equal(currentMonitoring(report, now + 300001), null);
  assert.equal(currentMonitoring(report, now - 30001), null);
  assert.equal(currentMonitoring(null, now), null);
  assert.equal(report.summary.firing, 1);
});
