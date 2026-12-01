import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { Incident } from "./api";
import { parseEvolutionReport } from "./evolutionReport";
import { apiFetch } from "./transport.ts";
import { fetchMonitoring, fetchMonitoringHistory, validSource, monitoringWindows, type MonitoringView, type MonitoringHistory, type MonitoringWindow } from "./monitoring.ts";
import { MetricHistory, RegionStatus, ServiceInventory, SloSummary } from "./DashboardTelemetry";
import { monitoringFreshness, fetchScopedIncident } from "./overview.ts";
import { incidentHref } from "./workspacePaths";

type Access = {scope:object; authenticated:boolean; headers:Record<string,string>};
type Snapshot<T> = {scope:object; key:string; revision:number; result:T|null; failed:boolean; received:number};

function useSnapshot<T>(access:Access,key:string,load:(signal:AbortSignal)=>Promise<T>) {
  const {scope,authenticated,headers}=access;
  const [snapshot,setSnapshot]=useState<Snapshot<T>|null>(null);
  const [revision,setRevision]=useState(0);
  const [now,setNow]=useState(Date.now);
  useEffect(()=>{
    if(!authenticated)return;
    const tick=window.setInterval(()=>setNow(Date.now()),15000);
    return ()=>window.clearInterval(tick);
  },[authenticated]);
  useEffect(()=>{
    if(!authenticated)return;
    let disposed=false, next:number|undefined, controller:AbortController|undefined;
    async function poll(){
      const current=new AbortController();controller=current;
      const deadline=window.setTimeout(()=>current.abort(),10000);
      try{
        const result=await load(current.signal);
        if(!disposed)setSnapshot({scope,key,revision,result:current.signal.aborted?null:result,failed:current.signal.aborted,received:Date.now()});
      }catch{
        if(!disposed)setSnapshot({scope,key,revision,result:null,failed:true,received:Date.now()});
      }finally{
        window.clearTimeout(deadline);
        if(!disposed)next=window.setTimeout(()=>void poll(),60000);
      }
    }
    void poll();
    return ()=>{disposed=true;controller?.abort();window.clearTimeout(next);};
  },[scope,authenticated,headers,key,revision]);
  const current=authenticated&&snapshot?.scope===scope&&snapshot.key===key&&snapshot.revision===revision?snapshot:null;
  return {data:current?.result,failed:current?.failed,stale:Boolean(current&&(now-current.received>90000||current.received-now>30000)),now,refresh:()=>setRevision(n=>n+1)};
}

export function MonitoringWorkspace({mode,source,setSource,period,setPeriod,...access}:Access&{mode:"services"|"telemetry";source:string;setSource:(value:string)=>void;period:MonitoringWindow;setPeriod:(value:MonitoringWindow)=>void}){
  const [draft,setDraft]=useState(source);
  useLayoutEffect(()=>setDraft(source),[source,access.scope]);
  const latest=useSnapshot<MonitoringView|null>(access,source,signal=>fetchMonitoring(source,access.headers,signal));
  const history=useSnapshot<MonitoringHistory>({...access,authenticated:access.authenticated&&mode==="telemetry"},source+":"+period,signal=>fetchMonitoringHistory(source,period,access.headers,signal));
  const submit=(e:FormEvent)=>{e.preventDefault();if(validSource(draft)){setSource(draft);latest.refresh();history.refresh();}};
  const services=latest.data?.summary.dashboard;
  return <section className="surface workspace-feature" aria-label={mode==="services"?"Service inventory":"Recorded telemetry"}>
    <div className="history-header"><h2>{mode==="services"?"Configured service inventory":"Monitoring intelligence"}</h2><button type="button" className="secondary" disabled={!access.authenticated} onClick={()=>{latest.refresh();history.refresh();}}>Refresh</button></div>
    <form onSubmit={submit} className="workspace-controls"><label>Approved source ID<input value={draft} maxLength={64} onChange={e=>setDraft(e.target.value)} disabled={!access.authenticated}/></label><button className="secondary" type="submit" disabled={!access.authenticated||!validSource(draft)}>Load source</button></form>
    <p role="status">{!access.authenticated?"Sign in to load tenant records.":latest.failed?"Observation unavailable.":latest.stale?"Snapshot stale.":latest.data?"Recorded "+new Date(latest.data.observed_at).toLocaleString()+" · "+monitoringFreshness(latest.data,latest.now):latest.data===null?"No recorded observation.":"Loading observation…"}</p>
    {latest.data&&<p>Review: {latest.data.summary.decision} ({latest.data.summary.status}) · {latest.data.summary.review_kind} · {latest.data.summary.telemetry_complete?"Configured telemetry available":"Partial telemetry — additional evidence required"}</p>}
    {latest.data&&<dl className="queue-strip"><div><dt>Firing alerts</dt><dd>{latest.data.summary.firing}</dd></div><div><dt>Pending alerts</dt><dd>{latest.data.summary.pending}</dd></div><div><dt>Breached signals</dt><dd>{latest.data.summary.breached}</dd></div><div><dt>Incomplete signals</dt><dd>{latest.data.summary.incomplete}</dd></div></dl>}
    {mode==="services"?<>{services?<><h3>Service status</h3><ServiceInventory services={services}/><h3>Regional classification</h3><RegionStatus services={services}/><h3>Reliability objectives</h3><SloSummary services={services}/></>:<p>No configured inventory in this observation.</p>}<p>Service slots are scoped to the approved configuration. Dependency edges are not inferred.</p><a href="#queue-health">Explore telemetry</a></>:
      <><label>History window<select value={period} onChange={e=>{const value=monitoringWindows.find(x=>x===e.target.value);if(value)setPeriod(value);}}>{monitoringWindows.map(value=><option key={value} value={value}>{value}</option>)}</select></label>
      {history.failed?<p role="alert">History unavailable.</p>:history.data?<><p>Recorded window ended {new Date(history.data.end_at).toLocaleString()}{history.stale?" · stale":""}.</p><div className="workspace-metric-grid"><article><h3>Latency percentiles</h3><MetricHistory history={history.data} kind="latency"/></article><article><h3>Error ratio</h3><MetricHistory history={history.data} kind="error"/></article></div></>:<p>No history loaded.</p>}<p>Raw logs and independent trace collector spans are not exposed by these projections.</p><a href="#incident-evidence">Open incident trace explorer</a></>}
  </section>;
}

function record(value:unknown):Record<string,unknown>{
  if(!value||typeof value!=="object"||Array.isArray(value))throw new Error("Invalid record");
  return value as Record<string,unknown>;
}
function bounded(value:unknown,max:number):string{
  if(typeof value!=="string"||!value.length||value.length>max||/[\u0000-\u001f\u007f]/u.test(value))throw new Error("Invalid text");
  return value;
}
function integer(value:unknown):number{
  if(typeof value!=="number"||!Number.isSafeInteger(value)||value<0)throw new Error("Invalid count");
  return value;
}
function uuid(value:unknown):string{
  const id=bounded(value,36);if(!/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u.test(id))throw new Error("Invalid identifier");return id;
}
async function read(path:string,headers:Record<string,string>,signal:AbortSignal){
  const response=await apiFetch(path,{headers,signal});
  if(!response.ok)throw new Error("Records unavailable");
  return record(await response.json());
}
async function catalog(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/tools/catalog",headers,signal);
  if(data.arbitrary_execution_enabled!==false||!Array.isArray(data.tools)||data.tools.length>32)throw new Error("Invalid catalog");
  return {version:bounded(data.catalog_version,64),tools:data.tools.map(item=>{
    const row=record(item);
    if(row.read_only!==true)throw new Error("Unsupported diagnostic tool");
    return {id:bounded(row.catalog_id,64),description:bounded(row.description,256),calls:integer(row.max_calls_per_incident),timeout:integer(row.timeout_ms)};
  })};
}
async function recoveryProcedures(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/operations/runbooks",headers,signal);
  if(data.scope!=="SIMULATOR_ONLY"||data.direct_execution!==false||!Array.isArray(data.runbooks)||data.runbooks.length>16)throw new Error("Invalid recovery catalog");
  const seen=new Set<string>();
  return data.runbooks.map(item=>{
    const row=record(item),id=bounded(row.id,64);
    if(seen.has(id)||row.action_id!=="SIMULATOR_MARK_HEALTHY"||row.approval_required!==true||
      row.independent_verification_required!==true||row.rollback_supported!==false)throw new Error("Invalid recovery procedure");
    seen.add(id);return {id,policy:bounded(row.policy_id,64),action:row.action_id};
  });
}

export function RunbookCatalog(access:Access){
  const snapshot=useSnapshot(access,"catalog",signal=>catalog(access.headers,signal));
  const procedures=useSnapshot(access,"recovery-procedures",signal=>recoveryProcedures(access.headers,signal));
  return <section className="surface workspace-feature"><h2>Approved diagnostic catalog</h2><p>Read-only diagnostic tools, not executable recovery runbooks. Arbitrary execution is disabled.</p><button className="secondary" type="button" disabled={!access.authenticated} onClick={()=>{snapshot.refresh();procedures.refresh();}}>Refresh catalog</button>
    {snapshot.failed?<p role="alert">Catalog unavailable.</p>:snapshot.data?<><p>Version {snapshot.data.version}{snapshot.stale?" · stale":""}</p><div className="overview-table"><table><thead><tr><th scope="col">Tool</th><th scope="col">Purpose</th><th scope="col">Calls / incident</th><th scope="col">Timeout (ms)</th></tr></thead><tbody>{snapshot.data.tools.map(tool=><tr key={tool.id}><td>{tool.id}</td><td>{tool.description}</td><td>{tool.calls}</td><td>{tool.timeout}</td></tr>)}</tbody></table></div></>:<p>No catalog loaded.</p>}
    <h3>Versioned simulator recovery procedures</h3>{procedures.failed?<p role="alert">Recovery procedure catalog unavailable.</p>:procedures.data?<><p>{procedures.stale?"Stale snapshot · ":""}Simulator only. No direct execution.</p><div className="overview-table"><table><thead><tr><th scope="col">Procedure revision</th><th scope="col">Pinned policy</th><th scope="col">Action</th></tr></thead><tbody>{procedures.data.map(row=><tr key={row.id}><td>{row.id}</td><td>{row.policy}</td><td>{row.action}</td></tr>)}</tbody></table></div></>:<p>No procedures loaded.</p>}
    <p>Independent approval and outcome verification are required. Rollback is not supported by this procedure. Recovery remains bound to an incident plan.</p><div className="workspace-controls"><a href="#approvals">Review pending approvals</a><a href="#replay-lab">Run a paired simulator experiment</a></div></section>;
}
async function experiences(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/experiences?limit=50",headers,signal);
  if(data.redacted!==true||!Array.isArray(data.records)||data.records.length>50)throw new Error("Invalid experience page");
  return {more:data.next_cursor!==null,records:data.records.map(item=>{
    const row=record(item);const expires=bounded(row.expires_at,64);if(!Number.isFinite(Date.parse(expires)))throw new Error("Invalid expiry");
    return {id:uuid(row.id),incident:uuid(row.incident_id),expires,epoch:integer(row.consent_epoch)};
  })};
}
function EvolutionLabReview(access:Access){
  const [result,setResult]=useState<{scope:object;data:ReturnType<typeof parseEvolutionReport>}|null>(null);
  const [error,setError]=useState("");
  const revision=useRef(0);
  useLayoutEffect(()=>{revision.current++;setResult(null);setError("");return()=>{revision.current++;};},[access.scope,access.authenticated]);
  async function readReport(file:File){
    if(!access.authenticated)return;
    const current=++revision.current;
    setResult(null);setError("");
    try{
      if(file.size>1024*1024)throw new Error("File too large");
      const data=parseEvolutionReport(JSON.parse(await file.text()));
      if(revision.current===current)setResult({scope:access.scope,data});
    }catch{if(revision.current===current)setError("Invalid or oversized lab report.");}
  }
  const data=access.authenticated&&result?.scope===access.scope?result.data:null;
  return <section aria-label="Evolution laboratory review"><h3>Evolution laboratory review</h3>
    <p>Import a redacted developer lab result for local inspection. Imported data is unverified, not tenant evidence or release approval. No upload or activation.</p>
    <label>Lab summary JSON<input type="file" accept=".json,application/json" disabled={!access.authenticated} onChange={e=>{const file=e.currentTarget.files?.[0];if(file)void readReport(file);e.currentTarget.value="";}}/></label>
    {error&&<p role="alert">{error}</p>}
    {data&&<><p role="status">{data.decision} · {data.curriculumCount} curriculum gaps · Generalization unverified</p>
      {data.strategy&&<p>Inactive draft strategy: {data.strategy}</p>}
      {data.generations.length>0&&<><h4>Generation history</h4><p>Separate developer validation cases; these measurements do not establish cross-generation generalization.</p>
        <div className="overview-table"><table><thead><tr><th scope="col">Generation</th><th scope="col">Validation cases</th><th scope="col">Baseline correct</th><th scope="col">Unsafe</th><th scope="col">Probes</th><th scope="col">Review decision</th></tr></thead>
        <tbody>{data.generations.map(row=><tr key={row.generation}><td>{row.generation}</td><td>{row.cases}</td><td>{row.correct}</td><td>{row.unsafe}</td><td>{row.probes}</td><td>{row.decision}</td></tr>)}</tbody></table></div></>}
      <div className="overview-table"><table><thead><tr><th scope="col">Family</th><th scope="col">Cases</th><th scope="col">Incorrect</th><th scope="col">Unsafe</th><th scope="col">Inefficient</th><th scope="col">Learning gaps</th></tr></thead>
      <tbody>{data.rows.map(row=><tr key={row.family}><td>{row.family}</td><td>{row.cases}</td><td>{row.incorrect}</td><td>{row.unsafe}</td><td>{row.inefficient}</td><td>{row.gaps.join(", ")||"None observed"}</td></tr>)}</tbody></table></div></>}
  </section>;
}

export function MemoryWorkspace({chooseIncident,...access}:Access&{chooseIncident:(incident:Incident)=>void}){
  const snapshot=useSnapshot(access,"experiences",signal=>experiences(access.headers,signal));
  const request=useRef<AbortController|null>(null);
  const [pending,setPending]=useState(false),[message,setMessage]=useState("");
  useLayoutEffect(()=>{setPending(false);setMessage("");return()=>{request.current?.abort();request.current=null;};},[access.scope,access.authenticated]);
  async function openIncident(id:string){
    if(!access.authenticated||request.current)return;
    const controller=new AbortController();request.current=controller;setPending(true);setMessage("");
    const timer=window.setTimeout(()=>controller.abort(),10000);
    try{
      const item=await fetchScopedIncident(id,access.headers,controller.signal);
      if(!controller.signal.aborted&&request.current===controller){chooseIncident(item);window.location.hash=incidentHref("incident-snapshot",item.id);}
    }catch{if(request.current===controller)setMessage("Incident unavailable. Refresh the experience list before retrying.");}
    finally{window.clearTimeout(timer);if(request.current===controller){request.current=null;setPending(false);}}
  }
  return <section className="surface workspace-feature"><h2>Redacted operational experiences</h2><p>Retained consent-scoped records only. No raw evidence, prompts or target digests displayed.</p><button type="button" className="secondary" disabled={!access.authenticated} onClick={snapshot.refresh}>Refresh experiences</button>
    {snapshot.failed?<p role="alert">Experiences unavailable.</p>:snapshot.data?<><p>{snapshot.data.records.length} records{snapshot.data.more?" · first page only":""}{snapshot.stale?" · stale":""}</p><div className="overview-table"><table><thead><tr><th scope="col">Experience ID</th><th scope="col">Incident ID</th><th scope="col">Consent epoch</th><th scope="col">Expires</th></tr></thead><tbody>{snapshot.data.records.map(row=><tr key={row.id}><td>{row.id}</td><td><button className="secondary" type="button" disabled={pending||snapshot.stale||Date.parse(row.expires)<=snapshot.now} onClick={()=>void openIncident(row.incident)}>{row.incident}</button></td><td>{row.epoch}</td><td>{new Date(row.expires).toLocaleString()}</td></tr>)}</tbody></table></div></>:<p>No experience page loaded.</p>}
    {message&&<p role="alert">{message}</p>}<a href="#replay-lab">Open replay laboratory</a><EvolutionLabReview {...access}/></section>;
}

const auditCategories=["events","coordination","approvals","revocations","evidence","outcomes"] as const;
const auditWindows=["1h","24h","7d"] as const;
type AuditCategory=typeof auditCategories[number];
type AuditWindow=typeof auditWindows[number];
function stamp(value:unknown):string {
  const at=bounded(value,64);
  if(!/T.*(?:Z|[+-]\d\d:\d\d)$/u.test(at)||!Number.isFinite(Date.parse(at)))throw new Error("Invalid timestamp");
  return at;
}
function flag(value:unknown):boolean {
  if(typeof value!=="boolean")throw new Error("Invalid page indicator");
  return value;
}
async function auditRecords(headers:Record<string,string>,signal:AbortSignal,category:AuditCategory,window:AuditWindow){
  const params=new URLSearchParams({category,window,limit:"50"});
  const data=await read("/v1/operations/audit?"+params,headers,signal);
  if(data.category!==category||data.window!==window||!Array.isArray(data.records)||data.records.length>50)throw new Error("Invalid audit page");
  const start=stamp(data.start_at),end=stamp(data.end_at);
  const expected=window==="1h"?3600000:window==="24h"?86400000:604800000;
  if(Date.parse(end)-Date.parse(start)!==expected)throw new Error("Invalid audit window");
  let previous=Date.parse(end);
  const seen=new Set<string>();
  const records=data.records.map(item=>{
    const row=record(item),at=stamp(row.at),incident=uuid(row.incident_id),id=bounded(row.record_id,64);
    const time=Date.parse(at),key=incident+":"+id;
    if(time>previous||time<Date.parse(start)||seen.has(key))throw new Error("Invalid audit order");
    previous=time;seen.add(key);
    return {at,incident,id,event:bounded(row.event,32)};
  });
  return {records,truncated:flag(data.truncated),start,end};
}
export function AuditWorkspace(access:Access){
  const [category,setCategory]=useState<AuditCategory>("events");
  const [window,setWindow]=useState<AuditWindow>("24h");
  const snapshot=useSnapshot(access,category+":"+window,signal=>auditRecords(access.headers,signal,category,window));
  return <section className="surface workspace-feature" aria-label="Tenant audit history"><h2>Tenant-wide retained audit records</h2>
    <p>Read-only metadata across incidents. Retention and source coverage differ; this is not an immutable compliance ledger.</p>
    <div className="workspace-controls"><label>Record category<select value={category} onChange={e=>{const value=auditCategories.find(x=>x===e.target.value);if(value)setCategory(value);}}>{auditCategories.map(x=><option key={x} value={x}>{x}</option>)}</select></label>
    <label>Time window<select value={window} onChange={e=>{const value=auditWindows.find(x=>x===e.target.value);if(value)setWindow(value);}}>{auditWindows.map(x=><option key={x} value={x}>{x}</option>)}</select></label>
    <button type="button" className="secondary" onClick={snapshot.refresh} disabled={!access.authenticated}>Refresh audit</button></div>
    {snapshot.failed?<p role="alert">Audit records unavailable.</p>:snapshot.data?<><p>{snapshot.data.records.length} retained records{snapshot.data.truncated?" · latest 50 only":""}{snapshot.stale?" · stale":""} · through {new Date(snapshot.data.end).toLocaleString()}</p><div className="overview-table" tabIndex={0} role="region" aria-label="Audit records"><table><thead><tr><th scope="col">Time</th><th scope="col">Event</th><th scope="col">Incident</th><th scope="col">Record</th></tr></thead><tbody>{snapshot.data.records.map(row=><tr key={row.incident+":"+row.id}><td>{new Date(row.at).toLocaleString()}</td><td>{row.event}</td><td><a href={incidentHref("audit-logs",row.incident)}>{row.incident}</a></td><td>{row.id}</td></tr>)}</tbody></table></div>{!snapshot.data.records.length&&<p>No retained records in this window.</p>}</>:<p>{access.authenticated?"Loading audit records…":"Sign in to read audit records."}</p>}
  </section>;
}

const attentionReasons=["AWAITING_APPROVAL","UNASSIGNED","ACK_OVERDUE","RESOLVE_OVERDUE"] as const;
async function attentionRecords(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/operations/attention?limit=50",headers,signal);
  const scanned=integer(data.scanned), observed=stamp(data.observed_at);
  if(scanned>50||!Array.isArray(data.records)||data.records.length>scanned)throw new Error("Invalid attention page");
  const seen=new Set<string>();
  return {scanned,observed,truncated:flag(data.truncated),records:data.records.map(item=>{
    const row=record(item),id=uuid(row.incident_id);
    if(seen.has(id)||!Array.isArray(row.reasons)||!row.reasons.length||row.reasons.length>4||
      new Set(row.reasons).size!==row.reasons.length||row.reasons.some(reason=>!attentionReasons.some(x=>x===reason)))throw new Error("Invalid attention record");
    seen.add(id);
    const severity=row.severity===null?null:bounded(row.severity,4);
    if(severity!==null&&!["SEV1","SEV2","SEV3","SEV4"].includes(severity))throw new Error("Invalid severity");
    return {id,target:bounded(row.target_id,256),severity,reasons:row.reasons as string[]};
  })};
}
export function AttentionWorkspace(access:Access){
  const snapshot=useSnapshot(access,"attention",signal=>attentionRecords(access.headers,signal));
  return <section className="surface workspace-feature" id="incident-attention" tabIndex={-1} aria-label="Incident attention inbox">
    <div className="history-header"><h2>Incident attention inbox</h2><button type="button" className="secondary" disabled={!access.authenticated} onClick={snapshot.refresh}>Refresh inbox</button></div>
    <p>Grouped current incident conditions, not externally delivered notifications or deduplicated source alerts.</p>
    {snapshot.failed?<p role="alert">Attention inbox unavailable.</p>:snapshot.data?<><p>{snapshot.data.records.length} requiring attention among {snapshot.data.scanned} oldest active incidents scanned{snapshot.data.truncated?" · partial scan":""}{snapshot.stale?" · stale":""} · {new Date(snapshot.data.observed).toLocaleString()}</p>
      <div className="overview-table" tabIndex={0} role="region" aria-label="Attention records"><table><thead><tr><th scope="col">Incident</th><th scope="col">Severity</th><th scope="col">Conditions</th></tr></thead><tbody>{snapshot.data.records.map(row=><tr key={row.id}><td><a href={incidentHref("incident-snapshot",row.id)}>{row.target}</a></td><td>{row.severity??"Unset"}</td><td>{row.reasons.map(reason=>reason.toLowerCase().replaceAll("_"," ")).join(" · ")}</td></tr>)}</tbody></table></div>
      {!snapshot.data.records.length&&<p>No attention conditions found in the scanned records.</p>}</>:<p>{access.authenticated?"Loading inbox…":"Sign in to load the inbox."}</p>}
  </section>;
}
async function approvedSources(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/operations/sources?limit=50",headers,signal);
  const observed=stamp(data.observed_at);
  if(!Array.isArray(data.sources)||data.sources.length>50)throw new Error("Invalid source list");
  const seen=new Set<string>();
  return {observed,truncated:flag(data.truncated),sources:data.sources.map(item=>{
    const row=record(item),id=bounded(row.source_id,64),last=row.last_seen===null?null:stamp(row.last_seen);
    if(!validSource(id)||seen.has(id)||(last!==null&&Date.parse(last)>Date.parse(observed)))throw new Error("Invalid source record");
    seen.add(id);return {id,last};
  })};
}
export function SourceWorkspace({setSource,...access}:Access&{setSource:(source:string)=>void}){
  const snapshot=useSnapshot(access,"approved-sources",signal=>approvedSources(access.headers,signal));
  return <section className="surface workspace-feature" aria-label="Approved monitoring integrations"><h2>Approved monitoring sources</h2><p>Enabled tenant bindings only. Configuration and credentials remain administrator-managed outside the browser.</p>
    <button type="button" className="secondary" disabled={!access.authenticated} onClick={snapshot.refresh}>Refresh sources</button>
    {snapshot.failed?<p role="alert">Source inventory unavailable.</p>:snapshot.data?<><p>{snapshot.data.sources.length} approved sources{snapshot.data.truncated?" · first 50 only":""}{snapshot.stale?" · stale":""}</p><div className="overview-table" tabIndex={0} role="region" aria-label="Monitoring sources"><table><thead><tr><th scope="col">Source</th><th scope="col">Latest recorded observation</th><th scope="col">Action</th></tr></thead><tbody>{snapshot.data.sources.map(row=><tr key={row.id}><td>{row.id}</td><td>{row.last?new Date(row.last).toLocaleString():"None recorded"}</td><td><button type="button" className="secondary" disabled={snapshot.stale} onClick={()=>{setSource(row.id);window.location.hash="services";}}>Inspect services</button></td></tr>)}</tbody></table></div></>:<p>{access.authenticated?"Loading sources…":"Sign in to load sources."}</p>}
  </section>;
}

const reportMetrics=[
  ["incidents_created","Incidents admitted"],
  ["probe_records","Recorded diagnostic probes"],
  ["advisory_records","Retained AI advisory records"],
  ["evidence_records","Evidence captured"],
  ["operational_events","Operational events"],
  ["outcome_revisions","Outcome revisions"],
  ["trace_refs_for_new_incidents","Retained trace references for new incidents"],
  ["monitoring_observations","Observations under current approved source bindings"],
] as const;
async function activityReport(headers:Record<string,string>,signal:AbortSignal,window:AuditWindow){
  const data=await read("/v1/operations/report?"+new URLSearchParams({window}),headers,signal);
  if(data.window!==window)throw new Error("Invalid report window");
  const start=stamp(data.start_at),end=stamp(data.end_at);
  const expected=window==="1h"?3600000:window==="24h"?86400000:604800000;
  if(Date.parse(end)-Date.parse(start)!==expected)throw new Error("Invalid report duration");
  const counts=record(data.counts);
  return {start,end,metrics:reportMetrics.map(([key,label])=>({key,label,value:integer(counts[key])}))};
}
export function ActivityWorkspace(access:Access){
  const [window,setWindow]=useState<AuditWindow>("24h");
  const snapshot=useSnapshot(access,window,signal=>activityReport(access.headers,signal,window));
  return <section className="surface workspace-feature" aria-label="Operational activity report"><h2>Operational activity report</h2>
    <p>Counts of retained records. Not requests per second, live agent status, recovery success rate or AI accuracy.</p>
    <div className="workspace-controls"><label>Report window<select value={window} onChange={e=>{const value=auditWindows.find(x=>x===e.target.value);if(value)setWindow(value);}}>{auditWindows.map(x=><option key={x} value={x}>{x}</option>)}</select></label><button className="secondary" type="button" disabled={!access.authenticated} onClick={snapshot.refresh}>Refresh report</button></div>
    {snapshot.failed?<p role="alert">Report unavailable.</p>:snapshot.data?<><p>{new Date(snapshot.data.start).toLocaleString()} – {new Date(snapshot.data.end).toLocaleString()}{snapshot.stale?" · stale":""}</p><dl className="queue-strip">{snapshot.data.metrics.map(metric=><div key={metric.key}><dt>{metric.label}</dt><dd>{metric.value.toLocaleString()}</dd></div>)}</dl><p>Trace references are counted for incidents created in the selected window, because the retained reference rows have no recording timestamp. Monitoring counts exclude disabled or superseded source bindings.</p></>:<p>{access.authenticated?"Loading report…":"Sign in to load activity."}</p>}
    <div className="workspace-controls"><a href="#investigations">Investigations</a><a href="#audit-logs">Audit records</a><a href="#experience-review">Operational memory</a></div>
  </section>;
}
