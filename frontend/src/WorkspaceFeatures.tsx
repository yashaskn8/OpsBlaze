import "./casebook.css";
import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { Incident } from "./api";
import { parseEvolutionReport } from "./evolutionReport";
import { parseExperiencePage } from "./experiencePage";
import { apiFetch } from "./transport.ts";
import { fetchMonitoring, fetchMonitoringHistory, validSource, monitoringWindows, type MonitoringView, type MonitoringHistory, type MonitoringWindow } from "./monitoring.ts";
import { MetricHistory, RegionStatus, ServiceInventory, SloSummary } from "./DashboardTelemetry";
import { monitoringFreshness, fetchScopedIncident } from "./overview.ts";
import { incidentHref } from "./workspacePaths";
import { RecordPager, recordsPerPage } from "./RecordPager";
import { OverviewIcon } from "./overviewArt";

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
  const [selection,setSelection]=useState<{scope:object;source:string;slot:number}|null>(null);
  useLayoutEffect(()=>setDraft(source),[source,access.scope]);
  const latest=useSnapshot<MonitoringView|null>(access,source,signal=>fetchMonitoring(source,access.headers,signal));
  const history=useSnapshot<MonitoringHistory>(access,source+":"+period,signal=>fetchMonitoringHistory(source,period,access.headers,signal));
  const submit=(e:FormEvent)=>{e.preventDefault();if(validSource(draft)){setSource(draft);latest.refresh();history.refresh();}};
  const services=latest.data?.summary.dashboard;
  const slot=selection?.scope===access.scope&&selection.source===source?selection.slot:undefined;
  const selected=services?.find(service=>service.slot===slot)??services?.[0];
  const historyControls=<label>History window<select value={period} disabled={!access.authenticated}
    onChange={e=>{const value=monitoringWindows.find(x=>x===e.target.value);if(value)setPeriod(value);}}>{monitoringWindows.map(value=><option key={value} value={value}>{value}</option>)}</select></label>;
  const recordedHistory=history.data;
  const charts=history.failed?<p role="alert">History unavailable.</p>:recordedHistory?<>
    <p>Recorded window ended <time dateTime={recordedHistory.end_at}>{new Date(recordedHistory.end_at).toLocaleString()}</time>{history.stale?" · stale":""}.</p>
    <div className="workspace-metric-grid">{([["latency", "Latency percentiles"], ["error", "Error ratio"],
      ["traffic", "Request rate"], ["saturation", "Resource saturation"]] as const).map(([kind, label]) =>
      <article key={kind} aria-label={label}><h3>{label}</h3><MetricHistory history={recordedHistory} kind={kind} serviceSlot={mode==="services"?selected?.slot:undefined}/></article>)}</div>
  </>:<p>{access.authenticated?"Loading observation history…":"Sign in to view recorded history."}</p>;
  return <section className="surface workspace-feature" aria-label={mode==="services"?"Service inventory":"Recorded telemetry"}>
    <div className="history-header"><h2>{mode==="services"?"Configured service inventory":"Monitoring intelligence"}</h2><button type="button" className="secondary" disabled={!access.authenticated} onClick={()=>{latest.refresh();history.refresh();}}>Refresh</button></div>
    <form onSubmit={submit} className="workspace-controls"><label>Approved source ID<input value={draft} maxLength={64} onChange={e=>setDraft(e.target.value)} disabled={!access.authenticated}/></label><button className="secondary" type="submit" disabled={!access.authenticated||!validSource(draft)}>Load source</button>{historyControls}</form>
    <p role="status">{!access.authenticated?"Sign in to load tenant records.":latest.failed?"Observation unavailable.":latest.stale?"Snapshot stale.":latest.data?"Recorded "+new Date(latest.data.observed_at).toLocaleString()+" · "+monitoringFreshness(latest.data,latest.now):latest.data===null?"No recorded observation.":"Loading observation…"}</p>
    {latest.data&&<p>Review: {latest.data.summary.decision} ({latest.data.summary.status}) · {latest.data.summary.review_kind} · {latest.data.summary.telemetry_complete?"Configured telemetry available":"Partial telemetry — additional evidence required"}</p>}
    {latest.data&&<dl className="record-facts"><div><dt>Unique firing alerts</dt><dd>{latest.data.summary.firing}</dd></div><div><dt>Unique pending alerts</dt><dd>{latest.data.summary.pending}</dd></div><div><dt>Unmatched alerts</dt><dd>{latest.data.summary.unmatched}</dd></div><div><dt>Breached signals</dt><dd>{latest.data.summary.breached}</dd></div><div><dt>Incomplete signals</dt><dd>{latest.data.summary.incomplete}</dd></div></dl>}
    {mode==="services"?<div className="records-split records-split-detail"><section className="record-panel" aria-label="Service status">
      <h3><OverviewIcon name="apps"/>Service inventory</h3>
      {services?<><ServiceInventory services={services} selected={selected?.slot} onSelect={slot=>setSelection({scope:access.scope,source,slot})}/>
        <details><summary>Regional classification</summary><RegionStatus services={services}/></details></>:<p>{!access.authenticated?"Sign in to load approved service inventory.":latest.failed?"Service inventory unavailable. Refresh to retry.":latest.data===undefined?"Loading approved service inventory…":latest.data===null?"No recorded observation for this source.":"No configured inventory in this observation."}</p>}
      <p>Trusted dependency and incident mappings are unavailable for these service slots.</p><a href="#queue-health">Explore telemetry</a>
    </section><section className="record-panel" aria-label="Service details">
      <h3><OverviewIcon name="pulse"/>{selected?`Service ${selected.slot}`:"Service details"}</h3>
      {selected?<><dl className="record-facts"><div><dt>Source</dt><dd>{source}</dd></div><div><dt>Region</dt><dd>{selected.region}</dd></div>
        <div><dt>Evidence status</dt><dd>{selected.state.toLowerCase().replaceAll("_"," ")}</dd></div></dl>{charts}<SloSummary services={[selected]}/></>:<p>Select a service when an approved observation is available.</p>}
    </section></div>:<>{charts}{services&&<SloSummary services={services}/>}
      <p>Raw logs and independent trace collector receipts are unavailable in this projection.</p><a href="#incident-evidence">Open incident trace explorer</a></>}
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
  const [query,setQuery]=useState("");
  const [selection,setSelection]=useState<{scope:object;id:string}|null>(null);
  const term=query.trim().toLowerCase();
  const visible=procedures.data?.filter(row=>[row.id,row.policy,row.action].some(value=>value.toLowerCase().includes(term)))??[];
  const selected=visible.find(row=>selection?.scope===access.scope&&row.id===selection.id)??visible[0];
  return <section className="surface workspace-feature"><div className="history-header"><h2>Runbook catalog</h2>
    <button className="secondary" type="button" disabled={!access.authenticated} onClick={()=>{snapshot.refresh();procedures.refresh();}}>Refresh catalog</button></div>
    <div className="records-split records-split-detail"><div className="record-panel">
      <label>Search runbooks<input type="search" value={query} disabled={!access.authenticated} maxLength={64} onChange={e=>setQuery(e.target.value)}/></label>
      {procedures.failed?<p role="alert">Recovery procedure catalog unavailable.</p>:procedures.data?<>
        <p role="status">{visible.length} simulator procedures{procedures.stale?" · stale":""}</p>
        <div className="overview-table" role="region" aria-label="Simulator procedures" tabIndex={0}><table><thead><tr><th scope="col">Procedure revision</th><th scope="col">Pinned policy</th></tr></thead>
          <tbody>{visible.map(row=><tr key={row.id} data-selected={row===selected||undefined}><td><button type="button" className="record-select" aria-pressed={row===selected}
            onClick={()=>setSelection({scope:access.scope,id:row.id})}>{row.id}</button></td><td>{row.policy}</td></tr>)}</tbody></table></div>
        {!visible.length&&<p>No matching runbooks.</p>}</>:<p>{access.authenticated?"Loading procedures…":"Sign in to load procedures."}</p>}
    </div><section className="record-panel" aria-label="Procedure detail">
      <h3><OverviewIcon name="files"/>{selected?.id??"Procedure details"}</h3>
      {selected?<><dl className="record-facts"><div><dt>Scope</dt><dd>Simulator only</dd></div><div><dt>Action</dt><dd>{selected.action}</dd></div>
        <div><dt>Policy</dt><dd>{selected.policy}</dd></div></dl>
        <ol className="record-workflow"><li>Incident plan</li><li>Independent approval</li><li>Simulator execution</li><li>Independent verification</li></ol>
        <p>The incident plan supplies the evidence and preconditions. This catalog provides no direct execution or rollback.</p>
        <div className="workspace-controls"><a href="#approvals">Review pending approvals</a><a href="#replay-lab">Run a paired simulator experiment</a></div>
      </>:<p>Select a procedure to inspect its scope and approval requirements.</p>}
    </section></div>
    <details><summary>Approved read-only diagnostic tools</summary>
      {snapshot.failed?<p role="alert">Catalog unavailable.</p>:snapshot.data?<><p>Version {snapshot.data.version}{snapshot.stale?" · stale":""}</p><div className="overview-table" tabIndex={0} role="region" aria-label="Diagnostic tool catalog"><table><thead><tr><th scope="col">Tool</th><th scope="col">Purpose</th><th scope="col">Calls / incident</th><th scope="col">Timeout (ms)</th></tr></thead><tbody>{snapshot.data.tools.map(tool=><tr key={tool.id}><td>{tool.id}</td><td>{tool.description}</td><td>{tool.calls}</td><td>{tool.timeout}</td></tr>)}</tbody></table></div></>:<p>No diagnostic catalog loaded.</p>}
    </details></section>;
}
async function experiences(headers:Record<string,string>,signal:AbortSignal,cursor?:string){
  const params=new URLSearchParams({limit:"50"});
  if(cursor)params.set("cursor",cursor);
  return parseExperiencePage(await read("/v1/experiences?"+params,headers,signal),cursor);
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
  const [paging,setPaging]=useState<{scope:object;cursors:string[]}|null>(null);
  const cursors=paging?.scope===access.scope?paging.cursors:[];
  const cursor=cursors.at(-1);
  const snapshot=useSnapshot(access,JSON.stringify(["experiences",cursor]),signal=>experiences(access.headers,signal,cursor));
  const [query,setQuery]=useState("");
  const [page,setPage]=useState(0);
  const [selection,setSelection]=useState<{scope:object;id:string}|null>(null);
  const search=query.trim().toLowerCase();
  const matches=(snapshot.data?.records??[]).filter(row=>Date.parse(row.expires)>snapshot.now&&[row.id,row.incident,row.outcome].some(id=>id.includes(search)));
  const currentPage=Math.min(page,Math.max(0,Math.ceil(matches.length/recordsPerPage)-1));
  const selected=snapshot.stale?undefined:matches.find(row=>selection?.scope===access.scope&&row.id===selection.id);
  const lessons=useSnapshot({...access,authenticated:access.authenticated&&!!selected},selected?.id??"",async signal=>{
    if(!selected)throw new Error("Select a retained experience");
    const source=await fetchScopedIncident(selected.incident,access.headers,signal);
    const response=await apiFetch("/v1/lessons?"+new URLSearchParams({target_id:source.target_id}),{headers:access.headers,signal});
    if(!response.ok)throw new Error("Lessons unavailable");
    const data:unknown=await response.json();
    if(!Array.isArray(data)||data.length>4)throw new Error("Invalid lesson list");
    return data.map(item=>{
      const row=record(item);
      return {id:uuid(row.id),summary:bounded(row.summary_redacted,2048),outcome:uuid(row.source_outcome_id)};
    });
  });
  const request=useRef<AbortController|null>(null);
  const [pending,setPending]=useState(false),[message,setMessage]=useState("");
  useLayoutEffect(()=>{setPending(false);setMessage("");setPage(0);setSelection(null);return()=>{request.current?.abort();request.current=null;};},[access.scope,access.authenticated,cursor]);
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
    <label className="record-search">Search loaded experiences<input type="search" maxLength={64} value={query} disabled={!access.authenticated}
      onChange={event=>{setQuery(event.target.value);setPage(0);setSelection(null);}} placeholder="Experience, incident or outcome ID"/></label>
    {snapshot.failed?<p role="alert">Experiences unavailable.</p>:snapshot.data?<><p role="status">{matches.length} records on server page {cursors.length+1}{snapshot.stale?" · stale":""}</p>
      <div className="records-split"><div className="record-panel"><div className="overview-table" tabIndex={0} role="region" aria-label="Retained experiences"><table>
        <thead><tr><th scope="col">Experience ID</th><th scope="col">Consent epoch</th><th scope="col">Expires</th></tr></thead>
        <tbody>{matches.slice(currentPage*recordsPerPage,(currentPage+1)*recordsPerPage).map(row=><tr key={row.id} data-selected={selected===row||undefined}><td>
          <button className="record-select" aria-pressed={selected===row} type="button" disabled={snapshot.stale} onClick={()=>setSelection({scope:access.scope,id:row.id})}>{row.id}</button>
        </td><td>{row.epoch}</td><td>{new Date(row.expires).toLocaleString()}</td></tr>)}</tbody></table></div>
        {!matches.length&&<p>No accessible experiences match.</p>}<RecordPager page={currentPage} total={matches.length} onPage={setPage}/>
      </div><section className="record-panel" aria-label="Experience details"><h3><OverviewIcon name="memory"/>Experience details</h3>
        {selected?<><dl className="record-facts"><div><dt>Outcome revision</dt><dd>{selected.outcome}</dd></div>
          <div><dt>Incident consent epoch</dt><dd>{selected.epoch}</dd></div><div><dt>Tenant consent epoch</dt><dd>{selected.tenantEpoch}</dd></div>
          <div><dt>Evidence references</dt><dd>{selected.evidenceCount}</dd></div><div><dt>Retention expires</dt><dd>{new Date(selected.expires).toLocaleString()}</dd></div></dl>
          <p>Open the source incident for recorded decisions and independent outcome evidence.</p>
          <button className="secondary" type="button" disabled={pending} onClick={()=>void openIncident(selected.incident)}>Open source incident</button>
          <a href={incidentHref("incident-evidence",selected.incident)}>Open incident lineage</a>
          <h4>Validated lessons for this target</h4>
          {lessons.failed?<p role="alert">Target lessons unavailable.</p>:lessons.stale?<p>Lesson snapshot is stale.</p>:lessons.data?
            lessons.data.length?<ul>{lessons.data.map(lesson=><li key={lesson.id}>{lesson.summary}<small>Source outcome {lesson.outcome}</small></li>)}</ul>:<p>No active lessons returned for this target.</p>
            :<p>Loading target lessons…</p>}
        </>:<p>Select a currently accessible experience.</p>}
      </section></div></>:<p>{access.authenticated?"Loading experiences…":"Sign in to view experiences."}</p>}
    {(cursors.length>0||snapshot.data?.next)&&<nav className="record-pager" aria-label="Experience server pages">
      <button type="button" className="secondary" disabled={!access.authenticated||!cursors.length||pending}
        onClick={()=>setPaging({scope:access.scope,cursors:cursors.slice(0,-1)})}>Previous experience page</button>
      <button type="button" className="secondary" disabled={!access.authenticated||!snapshot.data?.next||snapshot.stale||pending}
        onClick={()=>{const next=snapshot.data?.next;if(next)setPaging({scope:access.scope,cursors:[...cursors,next]});}}>Next experience page</button>
    </nav>}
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
function auditCursor(value:unknown, end:string) {
  const token=bounded(value,180);
  const [stampValue,incident,recordId,signature,...extra]=token.split("!");
  if(extra.length||stamp(stampValue)!==end||!/^[a-f0-9]{64}$/u.test(signature))throw new Error("Invalid audit page cursor");
  if(incident!=="-"||recordId!=="-"){
    uuid(incident);
    if(!/^[1-9][0-9]{0,18}$/u.test(recordId))uuid(recordId);
  }
  return token;
}
async function auditRecords(headers:Record<string,string>,signal:AbortSignal,category:AuditCategory,window:AuditWindow,query:string,cursor?:string){
  const params=new URLSearchParams({category,window,query,limit:"12"});
  if(cursor)params.set("cursor",cursor);
  const data=await read("/v1/operations/audit?"+params,headers,signal);
  if(data.category!==category||data.window!==window||!Array.isArray(data.records)||data.records.length>12)throw new Error("Invalid audit page");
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
    const actor=row.actor==null?null:bounded(row.actor,37);
    if(actor!==null&&!/^(?:DEV_(?:OPERATOR|REVIEWER)_CREDENTIAL|oidc:[0-9a-f]{32})$/u.test(actor))throw new Error("Invalid audit actor");
    return {at,incident,id,actor,event:bounded(row.event,32)};
  });
  const current=auditCursor(data.page_cursor,end),next=data.next_cursor===null?null:auditCursor(data.next_cursor,end);
  const last=records.at(-1);
  if((cursor&&current!==cursor)||flag(data.truncated)!==Boolean(next)||
     (next&&(!last||next===current||!next.startsWith(`${end}!${last.incident}!${last.id}!`))))throw new Error("Inconsistent audit page");
  return {records,current,next,end};
}
export function AuditWorkspace({approvalHistory=false,...access}:Access&{approvalHistory?:boolean}){
  const [category,setCategory]=useState<AuditCategory>(approvalHistory?"approvals":"events");
  const [window,setWindow]=useState<AuditWindow>("24h");
  const [search,setSearch]=useState("");
  const [term,setTerm]=useState("");
  const [paging,setPaging]=useState<{scope:object;key:string;cursors:string[]}|null>(null);
  const [inspected,setInspected]=useState<{scope:object; key:string}|null>(null);
  useEffect(()=>{
    const timer=globalThis.setTimeout(()=>setTerm(search.trim()),250);
    return ()=>globalThis.clearTimeout(timer);
  },[search]);
  const filtersKey=JSON.stringify([category,window,term]);
  const cursors=paging?.scope===access.scope&&paging.key===filtersKey?paging.cursors:[];
  const cursor=cursors.at(-1);
  const snapshot=useSnapshot(access,JSON.stringify([filtersKey,cursor]),signal=>auditRecords(access.headers,signal,category,window,term,cursor));
  const records=snapshot.data?.records??[];
  const rowKey=(row:typeof records[number])=>[filtersKey,row.incident,row.id].join(":");
  const selected=inspected?.scope===access.scope?records.find(row=>rowKey(row)===inspected.key):undefined;
  const title=approvalHistory?"Recorded approval decisions":"Tenant-wide retained audit records";
  return <section className="surface workspace-feature ledger-workspace" aria-label={title}><header className="ledger-head"><div><span className="casebook-kicker">{approvalHistory ? "Decision history" : "Audit register"}</span><h2>{title}</h2></div><span className="ledger-mode">Read only</span></header>
    <p>Read-only metadata across incidents. Retention and source coverage differ; this is not an immutable compliance ledger.</p>
    <div className="workspace-controls"><label>Record category<select value={category} onChange={e=>{const value=auditCategories.find(x=>x===e.target.value);if(value){setCategory(value);setPaging(null);setInspected(null);}}}>{(approvalHistory?["approvals","revocations"]:auditCategories).map(x=><option key={x} value={x}>{x}</option>)}</select></label>
    <label>Time window<select value={window} onChange={e=>{const value=auditWindows.find(x=>x===e.target.value);if(value){setWindow(value);setPaging(null);setInspected(null);}}}>{auditWindows.map(x=><option key={x} value={x}>{x}</option>)}</select></label>
    <label className="record-search">Search audit records<input type="search" maxLength={128} value={search} disabled={!access.authenticated}
      onChange={e=>{setSearch(e.target.value);setPaging(null);setInspected(null);}} placeholder="Record ID, incident ID, exact actor or event"/></label>
    <button type="button" className="secondary" onClick={()=>{setPaging(null);setInspected(null);snapshot.refresh();}} disabled={!access.authenticated}>Refresh audit</button></div>
    {snapshot.failed ? <p role="alert">Audit records unavailable.</p> : snapshot.data ? <>
      <p role="status">{records.length} records on this page{snapshot.stale?" · stale":""} · through {new Date(snapshot.data.end).toLocaleString()}</p>
      <div className="records-split"><div className="record-panel">
        <div className="overview-table" tabIndex={0} role="region" aria-label="Audit records"><table>
          <thead><tr><th scope="col">Time</th><th scope="col">Event</th><th scope="col">Incident</th><th scope="col">Record</th><th scope="col">Actor</th></tr></thead>
          <tbody>{records.map(row=><tr key={rowKey(row)} data-selected={row===selected||undefined}>
            <td><time dateTime={row.at}>{new Date(row.at).toLocaleString()}</time></td><td>{row.event.replaceAll("_"," ")}</td>
            <td><a href={incidentHref(approvalHistory?"approvals":"audit-logs",row.incident,approvalHistory)}>{row.incident}</a></td>
            <td><button className="record-select" type="button" aria-pressed={row===selected} onClick={()=>setInspected({scope:access.scope,key:rowKey(row)})}>{row.id}</button></td>
            <td>{row.actor??"Unknown"}</td>
          </tr>)}</tbody></table></div>
        {!records.length&&<p>{term?"No audit records match this search.":"No retained records in this window."}</p>}
      </div><section className="record-panel" aria-label="Audit event details"><h3><OverviewIcon name="files"/>Event details</h3>
        {selected?<><dl className="record-facts"><div><dt>Record</dt><dd>{selected.id}</dd></div><div><dt>Event</dt><dd>{selected.event.replaceAll("_"," ")}</dd></div>
          <div><dt>Recorded</dt><dd>{new Date(selected.at).toLocaleString()}</dd></div><div><dt>Actor</dt><dd>{selected.actor??"Unknown"}</dd></div></dl>
          <a href={incidentHref("incident-evidence",selected.incident)}>Open incident trace</a></>:<p>Select a record to inspect its retained metadata.</p>}
      </section></div>
    </> : <p>{access.authenticated?"Loading audit records…":"Sign in to read audit records."}</p>}
    {(cursors.length>0||snapshot.data?.next)&&<nav className="record-pager" aria-label="Audit record pages">
      <span role="status">Page {Math.max(1,cursors.length)}</span>
      <button type="button" className="secondary" disabled={cursors.length<2}
        onClick={()=>setPaging({scope:access.scope,key:filtersKey,cursors:cursors.slice(0,-1)})}>Previous page</button>
      <button type="button" className="secondary" disabled={!snapshot.data?.next||snapshot.stale}
        onClick={()=>{const data=snapshot.data;if(data?.next)setPaging({scope:access.scope,key:filtersKey,cursors:[...(cursors.length?cursors:[data.current]),data.next]});}}>Next page</button>
    </nav>}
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

export function GovernanceSettings(access:Access){
  const consent=useSnapshot(access,"consent",async signal=>{
    const data=await read("/v1/privacy/experience-consent",access.headers,signal);
    if(data.policy!=="PER_INCIDENT_LEGACY"&&data.policy!=="TENANT_OVERRIDE")throw new Error("Unrecognized consent policy");
    const epoch=integer(data.epoch);
    if(data.policy==="PER_INCIDENT_LEGACY"&&(data.allowed!==null||epoch!==0))throw new Error("Invalid per-incident consent policy");
    const allowed=data.policy==="PER_INCIDENT_LEGACY"?null:flag(data.allowed);
    return {epoch,allowed};
  });
  const release=useSnapshot({...access,authenticated:true},"release-profile",async signal=>{
    const response=await fetch("/release-profile",{signal,mode:"same-origin",credentials:"omit",cache:"no-store",redirect:"error",referrerPolicy:"no-referrer"});
    if(!response.ok)throw new Error("Release profile unavailable");
    const data=record(await response.json());
    if(data.profile!=="community"||data.effect_scope!=="simulator_only"||data.live_policy_promotion!==false)throw new Error("Unexpected release profile");
    return {version:bounded(data.architecture_version,16),acceptance:bounded(data.enterprise_acceptance,32)};
  });
  return <div className="records-split governance-desk">
    <section className="surface workspace-feature" aria-label="Consent and privacy"><header className="ledger-head"><div><span className="casebook-kicker">Tenant policy</span><h2>Consent and privacy</h2></div></header>
      {consent.failed?<p role="alert">Tenant consent unavailable.</p>:consent.data?<dl className="record-facts">
        <div><dt>Experience policy</dt><dd>{consent.data.allowed===null?"Per-incident consent":consent.data.allowed?"Tenant policy allows capture":"Tenant policy blocks capture"}</dd></div>
        <div><dt>Policy epoch</dt><dd>{consent.data.epoch}</dd></div><div><dt>Snapshot</dt><dd>{consent.stale?"Stale":"Current read"}</dd></div>
      </dl>:<p>{access.authenticated?"Loading tenant consent…":"Sign in to view tenant consent."}</p>}
      <a href="#experience-review">Review retained experiences</a>
    </section>
    <section className="surface workspace-feature" aria-label="Release information"><header className="ledger-head"><div><span className="casebook-kicker">Runtime boundaries</span><h2>Release information</h2></div></header>
      {release.failed?<p role="alert">Release profile unavailable.</p>:release.data?<>
        <dl className="record-facts"><div><dt>Edition</dt><dd>Community</dd></div><div><dt>Architecture</dt><dd>{release.data.version}</dd></div>
          <div><dt>Effect scope</dt><dd>Simulator only</dd></div><div><dt>Enterprise acceptance</dt><dd>{release.data.acceptance.replaceAll("_"," ").toLowerCase()}</dd></div></dl>
        <p>Live policy promotion is disabled.</p></>:<p>Loading release profile…</p>}
    </section>
  </div>;
}

export function ReplayHistory({version,onSelect,...access}:Access&{version:string|undefined;onSelect:(id:string)=>void}){
  const [navigation,setNavigation]=useState<{scope:object;cursors:string[]}|null>(null);
  const cursors=navigation?.scope===access.scope?navigation.cursors:[];
  const cursor=cursors.at(-1);
  const snapshot=useSnapshot(access,JSON.stringify([version,cursor]),async signal=>{
    const params=new URLSearchParams({limit:"12"});
    if(cursor)params.set("cursor",cursor);
    const data=await read("/v1/experiments?"+params,access.headers,signal);
    if(data.measured_ai_comparison!==false||!Array.isArray(data.records)||data.records.length>12)throw new Error("Invalid replay history");
    return {next:data.next_cursor===null?null:uuid(data.next_cursor),records:data.records.map(item=>{
      const row=record(item);
      return {id:uuid(row.id),fixture:bounded(row.fixture_id,64),seed:integer(row.seed),status:bounded(row.status,32)};
    })};
  });
  return <section className="record-panel replay-ledger" aria-label="Replay history"><header className="ledger-head"><div><span className="casebook-kicker">Retained simulator runs</span><h3><OverviewIcon name="repeat"/>Experiment history</h3></div></header>
    {snapshot.failed?<p role="alert">Replay history unavailable.</p>:snapshot.data?<>
      <p role="status">{snapshot.data.records.length} experiments on this page{snapshot.stale?" · stale":""}</p>
      <div className="overview-table" tabIndex={0} role="region" aria-label="Replay experiments"><table>
        <thead><tr><th scope="col">Experiment</th><th scope="col">Fixture</th><th scope="col">Seed</th><th scope="col">Status</th></tr></thead>
        <tbody>{snapshot.data.records.map(row=><tr key={row.id}><td><button className="record-select" type="button" disabled={snapshot.stale}
          onClick={()=>onSelect(row.id)}>{row.id}</button></td><td>{row.fixture}</td><td>{row.seed}</td><td>{row.status}</td></tr>)}</tbody>
      </table></div>
      {!snapshot.data.records.length&&<p>No experiments on this page.</p>}
      <div className="record-pager"><button type="button" className="secondary" disabled={!cursor}
        onClick={()=>setNavigation({scope:access.scope,cursors:cursors.slice(0,-1)})}>Previous experiments</button>
        <button type="button" className="secondary" disabled={!snapshot.data.next||snapshot.stale}
          onClick={()=>{const next=snapshot.data?.next;if(next)setNavigation({scope:access.scope,cursors:[...cursors,next]});}}>Next experiments</button></div>
    </>:<p>{access.authenticated?"Loading replay history…":"Sign in to view replay history."}</p>}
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
