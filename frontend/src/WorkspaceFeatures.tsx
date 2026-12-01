import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { Incident } from "./api";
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
    <form onSubmit={submit} className="workspace-controls"><label>Approved source ID<input value={draft} maxLength={64} onChange={e=>setDraft(e.target.value)} disabled={!access.authenticated}/></label><button disabled={!access.authenticated||!validSource(draft)}>Load source</button></form>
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
export function RunbookCatalog(access:Access){
  const snapshot=useSnapshot(access,"catalog",signal=>catalog(access.headers,signal));
  return <section className="surface workspace-feature"><h2>Approved diagnostic catalog</h2><p>Read-only diagnostic tools, not executable recovery runbooks. Arbitrary execution is disabled.</p><button className="secondary" type="button" disabled={!access.authenticated} onClick={snapshot.refresh}>Refresh catalog</button>
    {snapshot.failed?<p role="alert">Catalog unavailable.</p>:snapshot.data?<><p>Version {snapshot.data.version}{snapshot.stale?" · stale":""}</p><div className="overview-table"><table><thead><tr><th scope="col">Tool</th><th scope="col">Purpose</th><th scope="col">Calls / incident</th><th scope="col">Timeout (ms)</th></tr></thead><tbody>{snapshot.data.tools.map(tool=><tr key={tool.id}><td>{tool.id}</td><td>{tool.description}</td><td>{tool.calls}</td><td>{tool.timeout}</td></tr>)}</tbody></table></div></>:<p>No catalog loaded.</p>}
    <p>Recovery execution remains bound to an incident plan and independent approval. No direct run action is provided here.</p><a href="#approvals">Review pending approvals</a></section>;
}
async function experiences(headers:Record<string,string>,signal:AbortSignal){
  const data=await read("/v1/experiences?limit=50",headers,signal);
  if(data.redacted!==true||!Array.isArray(data.records)||data.records.length>50)throw new Error("Invalid experience page");
  return {more:data.next_cursor!==null,records:data.records.map(item=>{
    const row=record(item);const expires=bounded(row.expires_at,64);if(!Number.isFinite(Date.parse(expires)))throw new Error("Invalid expiry");
    return {id:uuid(row.id),incident:uuid(row.incident_id),expires,epoch:integer(row.consent_epoch)};
  })};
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
    {message&&<p role="alert">{message}</p>}<a href="#replay-lab">Open replay laboratory</a></section>;
}
