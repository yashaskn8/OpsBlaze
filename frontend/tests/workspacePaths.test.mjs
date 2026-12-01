import assert from "node:assert/strict";
import { test } from "node:test";
import { workspaceLocation, primaryWorkspaces, workspaces, incidentHref, incidentWorkspaces } from "../src/workspacePaths.ts";

test("incident deep links retain the originating workspace", () => {
  for (const workspace of ["operations-overview", "incident-snapshot"]) {
    assert.deepEqual(workspaceLocation(`#${workspace}/749d197e-aaf0-4381-9b4d-cc3950ae9802/recovery`),
      { workspace, target: workspace, incidentId: "749d197e-aaf0-4381-9b4d-cc3950ae9802", recovery: true });
  }
});

test("each workspace address has a matching focus destination", () => {
  for (const { id } of workspaces) {
    assert.deepEqual(workspaceLocation(`#${id}`), { workspace: id, target: id });
  }
});

test("legacy and nested links open the incident workspace without losing their target", () => {
  for (const id of ["recent-incidents", "investigation-outcome", "workspace-access", "incident-attention"]) {
    assert.deepEqual(workspaceLocation(`#${id}`), { workspace: "incident-snapshot", target: id });
  }
});

test("empty and unrecognized fragments leave the default workspace unfocused", () => {
  for (const hash of ["", "#", "#unknown", "#approvals?"]) {
    assert.deepEqual(workspaceLocation(hash), { workspace: "incident-snapshot", target: null });
  }
});

test("primary navigation has exactly eleven unique stable destinations", () => {
  assert.equal(primaryWorkspaces.length, 11);
  assert.equal(new Set(primaryWorkspaces.map(x=>x.id)).size, 11);
  assert.deepEqual(primaryWorkspaces.map(x=>x.label), ["Overview","Incidents","Investigations","Services","Telemetry","Approvals","Runbooks","Trace Explorer","Operational Memory","Audit Logs","Settings"]);
  assert.equal(workspaces.length,12);
});
test("malformed and ambiguous fragments cannot select a workspace",()=>{
  for(const hash of ["#settings/","##services","#approvals?status=all","#%73ettings","#audit-logs%00"]){
    assert.deepEqual(workspaceLocation(hash),{workspace:"incident-snapshot",target:null});
  }
});


const incidentId = "12345678-1234-1234-1234-123456789abc";
test("incident-aware routes preserve canonical incident identity and focus target",()=>{
  for(const workspace of incidentWorkspaces){
    assert.deepEqual(workspaceLocation(incidentHref(workspace,incidentId)),{workspace,target:workspace,incidentId});
    assert.deepEqual(workspaceLocation("#"+workspace),{workspace,target:workspace});
  }
});
test("deep links reject unknown workspaces, extra path segments and encoded identifiers",()=>{
  for(const hash of ["#services/"+incidentId,"#incidents/"+incidentId,"#incident-snapshot/"+incidentId+"/recovery/unknown",
    "#approvals/"+incidentId+"?x=1","#approvals/%31"+incidentId.slice(1),"#approvals/../"+incidentId,
    "#approvals/"+incidentId.toUpperCase(),"#incident-snapshot/"]){
    assert.deepEqual(workspaceLocation(hash),{workspace:"incident-snapshot",target:null});
  }
  assert.throws(()=>incidentHref("services",incidentId));
  assert.throws(()=>incidentHref("incident-snapshot","../bad"));
});
