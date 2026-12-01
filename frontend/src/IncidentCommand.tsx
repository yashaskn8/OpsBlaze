import { useEffect, useState, type FormEvent } from "react";
import type { Incident, Investigation } from "./api";
import { fetchCommandRegister, fetchCommandDetail, incidentStates, incidentRanges, type IncidentState, type IncidentRange, type CommandRegister, type CommandDetail } from "./incidentCommand.ts";
import "./overview.css";

type Props = { scope: object; authenticated: boolean; headers: Record<string,string>; selected: Incident | null;
  investigation: Investigation | null; chooseIncident: (incident: Incident) => void };
const label = (v: string) => v.toLowerCase().replaceAll("_", " ");
const timestamp = (v: string) => new Date(v).toLocaleString();
function age(from: string, to: string) {
  const seconds = Math.floor((Date.parse(to) - Date.parse(from)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return "Unavailable";
  return seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds/60) + " min" : Math.floor(seconds/3600) + " h";
}
type Scoped<T> = { scope: object; key: string; data: T | null; failed: boolean; receivedAt: number };
const kpis = [["active","Active incidents","overview-red"],["review_acknowledged","Review acknowledged","overview-green"],
  ["investigating","Investigating","overview-blue"],["verified_24h","Verified (24h)","overview-gold"]] as const;
const tabs = ["Overview","Evidence","Timeline","Recovery"] as const;

export function IncidentCommand({scope, authenticated, headers, selected, investigation, chooseIncident}: Props) {
  const [range, setRange] = useState<IncidentRange>("all");
  const [status, setStatus] = useState<IncidentState>("ACTIVE");
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [revision, setRevision] = useState(0);
  const [tab, setTab] = useState<typeof tabs[number]>("Overview");
  const [register, setRegister] = useState<Scoped<CommandRegister> | null>(null);
  const [detail, setDetail] = useState<Scoped<CommandDetail> | null>(null);
  const [now,setNow] = useState(Date.now);
  const registerKey = JSON.stringify([range,status,query,revision]);
  const selectedId = authenticated ? selected?.id : undefined;
  const detailKey = JSON.stringify([selectedId,selected?.status_version,revision]);
  useEffect(() => {
    if (!authenticated) return;
    const interval = window.setInterval(()=>setNow(Date.now()),15000);
    return ()=>window.clearInterval(interval);
  },[authenticated]);
  useEffect(() => {
    if (!authenticated) return;
    let disposed = false, timer: number | undefined, controller: AbortController | undefined;
    async function refresh() {
      const current = new AbortController(); controller = current;
      const timeout = window.setTimeout(()=>current.abort(),10000);
      try {
        const data = await fetchCommandRegister(headers,current.signal,range,status,query);
        if (!disposed) setRegister({scope,key:registerKey,data,failed:false,receivedAt:Date.now()});
      } catch {
        if (!disposed) setRegister({scope,key:registerKey,data:null,failed:true,receivedAt:Date.now()});
      } finally {
        window.clearTimeout(timeout);
        if (!disposed) timer = window.setTimeout(()=>void refresh(),30000);
      }
    }
    void refresh();
    return ()=>{disposed=true;controller?.abort();window.clearTimeout(timer);};
  },[authenticated,scope,headers,registerKey,range,status,query]);
  useEffect(() => {
    if (!selectedId) return;
    let disposed = false, timer: number | undefined, controller: AbortController | undefined;
    const id = selectedId;
    async function refresh() {
      const current = new AbortController(); controller = current;
      const timeout = window.setTimeout(()=>current.abort(),10000);
      try {
        const data = await fetchCommandDetail(headers,current.signal,id);
        if (!disposed) setDetail({scope,key:detailKey,data,failed:false,receivedAt:Date.now()});
      } catch {
        if (!disposed) setDetail({scope,key:detailKey,data:null,failed:true,receivedAt:Date.now()});
      } finally {
        window.clearTimeout(timeout);
        if (!disposed) timer=window.setTimeout(()=>void refresh(),30000);
      }
    }
    void refresh();
    return ()=>{disposed=true;controller?.abort();window.clearTimeout(timer);};
  },[selectedId,scope,headers,detailKey]);
  const current = authenticated && register?.scope===scope && register.key===registerKey ? register : null;
  const data = current?.data;
  const selectedDetail = selectedId && detail?.scope===scope && detail.key===detailKey ? detail : null;
  const report = selectedDetail?.data;
  const stale = Boolean(current && (now-current.receivedAt>75000 || current.receivedAt-now>30000));
  const detailStale = Boolean(selectedDetail && (now-selectedDetail.receivedAt>75000 || selectedDetail.receivedAt-now>30000 || report?.status_version!==selected?.status_version));
  const investigationCurrent = investigation && investigation.incident.id===selectedId && investigation.incident.status_version===selected?.status_version ? investigation : null;
  const lastStep = investigationCurrent?.steps.at(-1);
  const hypotheses = lastStep?.competing_hypotheses ?? [];
  const search = (event: FormEvent) => {event.preventDefault();setQuery(draft.trim());};
  return <section className="operations-overview incident-command" aria-label="Incident command center">
    <div className="overview-toolbar"><div><strong>Incident command center</strong><p role="status">{!authenticated?"Sign in to load incident data":current?.failed?"Register unavailable":stale?"Stale snapshot":data?"Recorded snapshot · "+timestamp(data.observed_at):"Loading register"} · polls every 30 seconds</p></div>
      <button type="button" disabled={!authenticated} onClick={()=>setRevision(n=>n+1)}>Refresh</button></div>
    <div className="incident-command-grid">
      <div className="incident-command-left">
        <div className="overview-grid overview-kpis">{kpis.map(([key,title,color])=><article key={key} className={"overview-card "+color}><h2>{title}</h2><strong className="overview-number">{data?.counts[key]??"—"}</strong><p>{key==="verified_24h"?"Currently verified; entered state in last 24h":"Current tenant-wide state"}</p></article>)}</div>
        <article className="overview-card"><h2>Incident register</h2><p>Server-side search and filters. Tenant totals are independent of register filters.</p>
          <form className="overview-filters" onSubmit={search}><label>Target or full incident ID<input value={draft} maxLength={256} onChange={e=>setDraft(e.target.value)} disabled={!authenticated}/></label>
            <button type="submit" disabled={!authenticated}>Search</button>
            <label>Status<select value={status} disabled={!authenticated} onChange={e=>{const item=incidentStates.find(x=>x===e.target.value);if(item)setStatus(item);}}>{incidentStates.map(x=><option key={x} value={x}>{label(x)}</option>)}</select></label>
            <label>Created within<select value={range} disabled={!authenticated} onChange={e=>{const item=incidentRanges.find(x=>x===e.target.value);if(item)setRange(item);}}>{incidentRanges.map(x=><option key={x} value={x}>{x==="all"?"All time":x}</option>)}</select></label></form>
          <p>Severity, assignment and SLA policy are not recorded in the current incident model.</p>
          {data && <><p>{data.rows.length} records shown{data.truncated?" · additional matches omitted; narrow filters":""} · {data.counts.total} tenant incidents</p><div className="overview-table" role="region" aria-label="Incident register" tabIndex={0}><table><thead><tr><th scope="col">Target / incident ID</th><th scope="col">Status</th><th scope="col">Age at snapshot</th><th scope="col">Current phase age</th></tr></thead>
            <tbody>{data.rows.map(row=><tr key={row.id} className={selectedId===row.id?"incident-command-selected":undefined}><td><button type="button" className="overview-incident" aria-pressed={selectedId===row.id} onClick={()=>{setTab("Overview");chooseIncident(row);}}>{row.target_id}<small>{row.id}</small></button></td><td><span className="overview-status">{label(row.status_projection)}</span></td><td>{age(row.created_at,data.observed_at)}</td><td>{age(row.phase_entered_at,data.observed_at)}</td></tr>)}</tbody></table></div>{!data.rows.length&&<p>No matching incidents.</p>}</>}
          {!data && <p>{current?.failed?"Could not load register. Retry with Refresh.":"No register snapshot loaded."}</p>}
        </article>
        <article className="overview-card"><h2>Active incidents by target</h2><p>Actual tenant-wide incident counts, not correlated alert groups or customer impact.</p>{data?.active_target_groups.length?<ul className="overview-targets">{data.active_target_groups.map(item=><li key={item.target}><div className="overview-target-label"><span>{item.target}</span><strong>{item.count}</strong></div><meter min={0} max={Math.max(1,data.counts.active)} value={item.count} aria-label={item.target+" active incidents"}/></li>)}</ul>:<p>{data?"No active target groups.":"Unavailable."}</p>}</article>
      </div>
      <div className="incident-command-right">
        <article className="overview-card"><h2>{selectedId?selected?.target_id:"Selected incident"}</h2>{selectedId&&selected?<><p className="mono">{selectedId}</p><p><span className="overview-status">{label(selected.status_projection)}</span> · version {selected.status_version}</p><div className="overview-actions" role="group" aria-label="Incident detail views">{tabs.map(item=><button key={item} type="button" aria-pressed={tab===item} onClick={()=>setTab(item)}>{item}</button>)}</div>
          <p role="status">{selectedDetail?.failed?"Detail unavailable":detailStale?"Detail stale or version mismatch":report?"Recorded "+timestamp(report.observed_at):"Loading detail"}</p>
          {tab==="Overview"&&<><dl className="overview-signals"><div><dt>Created</dt><dd>{timestamp(selected.created_at)}</dd></div><div><dt>Severity</dt><dd>Not recorded</dd></div><div><dt>Assignee</dt><dd>Not recorded</dd></div><div><dt>SLA</dt><dd>Not configured</dd></div></dl><h3>Blast radius &amp; customer impact</h3><p>Direct target: {selected.target_id}. Dependency relationships and customer impact are not measured.</p><h3>Root cause hypotheses</h3>{hypotheses.length?<ul>{hypotheses.map(item=><li key={item.cause}>{label(item.cause)} · {label(item.status)} (investigation claim)</li>)}</ul>:<p>No current competing hypothesis recorded.</p>}</>}
          {tab==="Evidence"&&<><h3>Recorded evidence</h3><strong className="overview-number">{report?.evidence_count??"—"}</strong>{report&&<dl className="overview-signals">{report.evidence_sources.map(item=><div key={item.source}><dt>{item.source}</dt><dd>{item.count}</dd></div>)}</dl>}<p>Counts include retained evidence records, not necessarily fresh or valid evidence.</p><a href="#incident-evidence">Open evidence and trace explorer</a></>}
          {tab==="Timeline"&&<><h3>Operational timeline</h3>{report?.timeline_partial&&<p>Partial history: earlier records may be trimmed or omitted.</p>}{report?.events.length?<ol className="incident-command-timeline">{report.events.map(item=><li key={item.id}><time dateTime={item.created_at}>{timestamp(item.created_at)}</time><strong>{label(item.kind)}</strong><small>Projection version {item.projection_version}</small></li>)}</ol>:<p>No retained events loaded.</p>}</>}
          {tab==="Recovery"&&<><h3>Controlled recovery</h3>{report?.plan?<><p>{report.plan.action_id} · {label(report.plan.status)} · version {report.plan.version}</p><p>Metadata only; review the live version, evidence and authorization in the incident snapshot.</p></>:<p>No plan recorded in this snapshot.</p>}<a href="#incident-snapshot" className="overview-primary">Review simulator recovery</a></>}
        </>:<p>Choose an incident from the register.</p>}</article>
        <article className="overview-card"><h2>Investigation progress</h2>{investigationCurrent?<><p>{investigationCurrent.steps.length} recorded steps{investigationCurrent.steps_truncated?" (partial)":""}</p><p>{investigationCurrent.probe_budget.used} / {investigationCurrent.probe_budget.limit} probes used</p><p>{investigationCurrent.latest_assessment?label(investigationCurrent.latest_assessment.outcome):"No assessment recorded"}</p></>:<p>No current investigation snapshot.</p>}<p>No inferred completion percentage or calibrated confidence.</p></article>
      </div>
    </div>
    <p>Simulator only. No new mutation or approval authority. Independent source reads may represent different instants.</p>
  </section>;
}
