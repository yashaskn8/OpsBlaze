import { useEffect, useLayoutEffect, useRef, useState, type FormEvent } from "react";
import type { Incident, Investigation } from "./api";
import { fetchCommandRegister, fetchCommandDetail, saveCoordination, severities, incidentStates, incidentRanges, type IncidentState, type IncidentRange, type CommandRegister, type CommandDetail, type Coordination, type SeverityFilter, type Severity } from "./incidentCommand.ts";
import { incidentHref, type IncidentWorkspace } from "./workspacePaths";
import "./overview.css";

type Props = { scope: object; authenticated: boolean; canOperate: boolean; headers: Record<string,string>; selected: Incident | null;
  investigation: Investigation | null; chooseIncident: (incident: Incident) => void; initialStatus?: IncidentState; initialTab?: typeof tabs[number]; linkedIncidentId?:string; workspaceId:IncidentWorkspace };
const label = (v: string) => v.toLowerCase().replaceAll("_", " ");
const timestamp = (v: string) => new Date(v).toLocaleString();
function age(from: string, to: string) {
  const seconds = Math.floor((Date.parse(to) - Date.parse(from)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return "Unavailable";
  return seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds/60) + " min" : Math.floor(seconds/3600) + " h";
}
type Scoped<T> = { scope: object; key: string; data: T | null; failed: boolean; receivedAt: number };
const kpis = [["active","Active incidents","overview-red"],["acknowledged_active","Acknowledged active","overview-green"],
  ["investigating","Investigating","overview-blue"],["verified_24h","Verified (24h)","overview-gold"]] as const;
const tabs = ["Overview","Evidence","Timeline","Recovery"] as const;

function targetText(target: Coordination["ack_target"]) {
  return target ? label(target.state)+" · "+timestamp(target.due_at) : "Not configured";
}
function CoordinationForm({value, selected, headers, refresh, disabled}: {value:Coordination;selected:string;
  headers:Record<string,string>;refresh:()=>void;disabled:boolean}) {
  const [severity,setSeverity]=useState<Severity|null>(value.severity);
  const [owner,setOwner]=useState(value.owner_team??"");
  const [ack,setAck]=useState(String(value.ack_target_minutes??""));
  const [resolve,setResolve]=useState(String(value.resolve_target_minutes??""));
  const [acknowledge,setAcknowledge]=useState(false);
  const [busy,setBusy]=useState(false);
  const [message,setMessage]=useState("");
  const [blocked,setBlocked]=useState(false);
  const request=useRef<AbortController|null>(null);
  useEffect(()=>()=>{request.current?.abort();request.current=null;},[]);
  async function submit(event:FormEvent) {
    event.preventDefault();
    if(disabled||busy||blocked)return;
    const parse=(text:string)=>text.trim()===""?null:Number(text);
    const ackMinutes=parse(ack),resolveMinutes=parse(resolve);
    if([ackMinutes,resolveMinutes].some(n=>n!==null&&(!Number.isInteger(n)||n<1||n>43200))
      ||(ackMinutes!==null&&resolveMinutes!==null&&ackMinutes>resolveMinutes)
      ||(owner.trim()&&!/^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$/u.test(owner.trim()))) {
      setMessage("Enter valid targets and a team label.");return;
    }
    const controller=new AbortController();request.current=controller;
    const timer=window.setTimeout(()=>controller.abort(),10000);
    setBusy(true);setMessage("");
    try {
      await saveCoordination(headers,controller.signal,selected,value.revision,{severity,owner_team:owner.trim()||null,
        ack_target_minutes:ackMinutes,resolve_target_minutes:resolveMinutes,acknowledge});
      if(!controller.signal.aborted){setBlocked(true);refresh();}
    } catch {
      if(request.current===controller){setMessage("Save could not be confirmed. Reload before editing again.");setBlocked(true);}
    } finally {
      window.clearTimeout(timer);
      if(request.current===controller){request.current=null;setBusy(false);}
    }
  }
  return <form onSubmit={submit} className="incident-coordination-form">
    <h3>Operator coordination</h3><p>Team label is routing metadata, not a permission or verified identity. Targets are measured from admission, not contractual SLAs.</p>
    <fieldset disabled={disabled||busy||blocked}>
      <label>Severity<select value={severity??""} onChange={e=>setSeverity((severities.slice(2).find(x=>x===e.target.value) as Severity|undefined)??null)}>
        <option value="">Unset</option>{severities.slice(2).map(x=><option key={x} value={x}>{x}</option>)}</select></label>
      <label>Owner team<input maxLength={64} value={owner} onChange={e=>setOwner(e.target.value)} /></label>
      <label>Acknowledge target (minutes)<input type="number" min={1} max={43200} step={1} value={ack} onChange={e=>setAck(e.target.value)}/></label>
      <label>Resolve target (minutes)<input type="number" min={1} max={43200} step={1} value={resolve} onChange={e=>setResolve(e.target.value)}/></label>
      {!value.acknowledged_at&&<label className="incident-ack-check"><input type="checkbox" checked={acknowledge} onChange={e=>setAcknowledge(e.target.checked)}/>Record incident acknowledgement</label>}
      <button type="submit">{busy?"Saving…":"Save coordination"}</button>
    </fieldset>
    {message&&<p role="alert">{message} <button type="button" onClick={refresh}>Reload</button></p>}
  </form>;
}

export function IncidentCommand({scope, authenticated, canOperate, headers, selected, investigation, chooseIncident, initialStatus="ACTIVE", initialTab="Overview", linkedIncidentId, workspaceId}: Props) {
  const [range, setRange] = useState<IncidentRange>("all");
  const [status, setStatus] = useState<IncidentState>(initialStatus);
  const [draft, setDraft] = useState("");
  const [query, setQuery] = useState("");
  const [severityFilter,setSeverityFilter]=useState<SeverityFilter>("ALL");
  const [ownerDraft,setOwnerDraft]=useState("");
  const [ownerFilter,setOwnerFilter]=useState("");
  const [revision, setRevision] = useState(0);
  const [tab, setTab] = useState<typeof tabs[number]>(initialTab);
  const [expanded,setExpanded]=useState(false);
  const drawerRef=useRef<HTMLDialogElement>(null);
  const openerRef=useRef<HTMLButtonElement|null>(null);
  const [register, setRegister] = useState<Scoped<CommandRegister> | null>(null);
  const [detail, setDetail] = useState<Scoped<CommandDetail> | null>(null);
  const [now,setNow] = useState(Date.now);
  const registerKey = JSON.stringify([range,status,query,severityFilter,ownerFilter,revision]);
  const selectedId = authenticated ? selected?.id : undefined;
  const detailKey = JSON.stringify([selectedId,selected?.status_version,revision]);
  const drawerOpen=Boolean(selectedId&&linkedIncidentId===selectedId);
  useLayoutEffect(()=>{
    const dialog=drawerRef.current;
    if(!dialog)return;
    if(drawerOpen&&!dialog.open)dialog.showModal();
    else if(!drawerOpen&&dialog.open)dialog.close();
    if(!drawerOpen)setExpanded(false);
  },[drawerOpen,selectedId]);
  function closeDrawer(){
    if(selectedId&&window.location.hash===incidentHref(workspaceId,selectedId))window.location.hash=workspaceId;
  }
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
        const data = await fetchCommandRegister(headers,current.signal,range,status,query,severityFilter,ownerFilter);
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
  },[authenticated,scope,headers,registerKey,range,status,query,severityFilter,ownerFilter]);
  useEffect(() => {
    if (!selectedId||!drawerOpen) return;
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
  },[selectedId,scope,headers,detailKey,drawerOpen]);
  const current = authenticated && register?.scope===scope && register.key===registerKey ? register : null;
  const data = current?.data;
  const selectedDetail = selectedId && detail?.scope===scope && detail.key===detailKey ? detail : null;
  const report = selectedDetail?.data;
  const stale = Boolean(current && (now-current.receivedAt>75000 || current.receivedAt-now>30000));
  const detailStale = Boolean(selectedDetail && (now-selectedDetail.receivedAt>75000 || selectedDetail.receivedAt-now>30000 || report?.status_version!==selected?.status_version));
  const investigationCurrent = investigation && investigation.incident.id===selectedId && investigation.incident.status_version===selected?.status_version ? investigation : null;
  const lastStep = investigationCurrent?.steps.at(-1);
  const hypotheses = lastStep?.competing_hypotheses ?? [];
  const search = (event: FormEvent) => {event.preventDefault();setQuery(draft.trim());setOwnerFilter(ownerDraft.trim());};
  const refresh = ()=>setRevision(n=>n+1);
  const coord=report?.coordination;
  return <section className="operations-overview incident-command" aria-label="Incident command center">
    <div className="overview-toolbar"><div><strong>Incident command center</strong><p role="status">{!authenticated?"Sign in to load incident data":current?.failed?"Register unavailable":stale?"Stale snapshot":data?"Recorded snapshot · "+timestamp(data.observed_at):"Loading register"} · polls every 30 seconds</p></div>
      <div className="overview-actions">{selectedId&&selected&&!drawerOpen&&<button type="button" onClick={event=>{openerRef.current=event.currentTarget;setTab(initialTab);chooseIncident(selected);}}>Open selected incident</button>}<button type="button" disabled={!authenticated} onClick={()=>setRevision(n=>n+1)}>Refresh</button></div></div>
    <div className="incident-command-grid">
      <div className="incident-command-left">
        <div className="overview-grid overview-kpis">{kpis.map(([key,title,color])=><article key={key} className={"overview-card "+color}><h2>{title}</h2><strong className="overview-number">{data?.counts[key]??"—"}</strong><p>{key==="verified_24h"?"Currently verified; entered state in last 24h":"Current tenant-wide state"}</p></article>)}</div>
        <article className="overview-card"><h2>Incident register</h2><p>Server-side search and filters. Tenant totals are independent of register filters.</p>
          <form className="overview-filters" onSubmit={search}><label>Target or full incident ID<input value={draft} maxLength={256} onChange={e=>setDraft(e.target.value)} disabled={!authenticated}/></label>
            <label>Owner team<input value={ownerDraft} maxLength={64} disabled={!authenticated} onChange={e=>setOwnerDraft(e.target.value)}/></label><button type="submit" disabled={!authenticated}>Search</button>
            <label>Severity<select value={severityFilter} disabled={!authenticated} onChange={e=>{const item=severities.find(x=>x===e.target.value);if(item)setSeverityFilter(item);}}>{severities.map(x=><option key={x} value={x}>{x}</option>)}</select></label>
            <label>Status<select value={status} disabled={!authenticated} onChange={e=>{const item=incidentStates.find(x=>x===e.target.value);if(item)setStatus(item);}}>{incidentStates.map(x=><option key={x} value={x}>{label(x)}</option>)}</select></label>
            <label>Created within<select value={range} disabled={!authenticated} onChange={e=>{const item=incidentRanges.find(x=>x===e.target.value);if(item)setRange(item);}}>{incidentRanges.map(x=><option key={x} value={x}>{x==="all"?"All time":x}</option>)}</select></label></form>
          <p>Severity, team assignment and time targets come from explicit operator coordination. Unset values are not inferred.</p>
          {data && <><p>{data.rows.length} records shown{data.truncated?" · additional matches omitted; narrow filters":""} · {data.counts.total} tenant incidents</p><div className="overview-table" role="region" aria-label="Incident register" tabIndex={0}><table><thead><tr><th scope="col">Target / incident ID</th><th scope="col">Severity</th><th scope="col">Status</th><th scope="col">Owner team</th><th scope="col">Age at snapshot</th><th scope="col">Resolve target</th></tr></thead>
            <tbody>{data.rows.map(row=><tr key={row.id} className={selectedId===row.id?"incident-command-selected":undefined}><td><button type="button" className="overview-incident" aria-pressed={selectedId===row.id} disabled={stale} onClick={event=>{openerRef.current=event.currentTarget;setTab(initialTab);chooseIncident(row);}}>{row.target_id}<small>{row.id}</small></button></td><td>{row.coordination.severity??"Unset"}</td><td><span className="overview-status">{label(row.status_projection)}</span></td><td>{row.coordination.owner_team??"Unassigned"}</td><td>{age(row.created_at,data.observed_at)}</td><td>{targetText(row.coordination.resolve_target)}</td></tr>)}</tbody></table></div>{!data.rows.length&&<p>No matching incidents.</p>}</>}
          {!data && <p>{current?.failed?"Could not load register. Retry with Refresh.":"No register snapshot loaded."}</p>}
        </article>
        <article className="overview-card"><h2>Active incidents by target</h2><p>Actual tenant-wide incident counts, not correlated alert groups or customer impact.</p>{data?.active_target_groups.length?<ul className="overview-targets">{data.active_target_groups.map(item=><li key={item.target}><div className="overview-target-label"><span>{item.target}</span><strong>{item.count}</strong></div><meter min={0} max={Math.max(1,data.counts.active)} value={item.count} aria-label={item.target+" active incidents"}/></li>)}</ul>:<p>{data?"No active target groups.":"Unavailable."}</p>}</article>
      </div>
      <dialog ref={drawerRef} className={"incident-command-right incident-overlay"+(expanded?" incident-overlay-expanded":"")} aria-label="Incident details" onCancel={event=>{event.preventDefault();closeDrawer();}} onClose={()=>{if(window.location.hash==="#"+workspaceId&&openerRef.current?.isConnected)openerRef.current.focus();}}>
        <div className="incident-overlay-header"><strong>Incident details</strong><div className="overview-actions"><button type="button" aria-pressed={expanded} onClick={()=>setExpanded(value=>!value)}>{expanded?"Restore drawer":"Expand"}</button><button type="button" onClick={closeDrawer}>Close</button></div></div>
        <article className="overview-card"><h2>{selectedId?selected?.target_id:"Selected incident"}</h2>{selectedId&&selected?<><p className="mono">{selectedId}</p><p><span className="overview-status">{label(selected.status_projection)}</span> · version {selected.status_version}</p><div className="overview-actions" role="group" aria-label="Incident detail views">{tabs.map(item=><button key={item} type="button" aria-pressed={tab===item} onClick={()=>setTab(item)}>{item}</button>)}</div>
          <p role="status">{selectedDetail?.failed?"Detail unavailable":detailStale?"Detail stale or version mismatch":report?"Recorded "+timestamp(report.observed_at):"Loading detail"}</p>
          {tab==="Overview"&&<><dl className="overview-signals"><div><dt>Created</dt><dd>{timestamp(selected.created_at)}</dd></div><div><dt>Severity</dt><dd>{coord?.severity??"Unset"}</dd></div><div><dt>Owner team</dt><dd>{coord?.owner_team??"Unassigned"}</dd></div><div><dt>Acknowledged</dt><dd>{coord?.acknowledged_at?timestamp(coord.acknowledged_at):"Not recorded"}</dd></div><div><dt>Acknowledge target</dt><dd>{coord?targetText(coord.ack_target):"Unavailable"}</dd></div><div><dt>Resolve target</dt><dd>{coord?targetText(coord.resolve_target):"Unavailable"}</dd></div></dl>{coord&&canOperate&&incidentStates.slice(2,9).some(x=>x===selected.status_projection)&&<CoordinationForm key={selected.id+":"+coord.revision+":"+revision} value={coord} selected={selected.id} headers={headers} refresh={refresh} disabled={detailStale}/>}<h3>Blast radius &amp; customer impact</h3><p>Direct target: {selected.target_id}. Other observed evidence targets are not proof of dependencies or customer impact.</p>{report?.evidence_targets.length?<ul className="overview-targets">{report.evidence_targets.map(item=><li key={item.target}>{item.target} · {item.count} retained evidence records</li>)}</ul>:<p>No evidence-target observations loaded.</p>}{report?.evidence_targets_partial&&<p>Top eight observed targets only.</p>}<p>Customer impact and dependency direction: unavailable.</p><h3>Root cause hypotheses</h3>{hypotheses.length?<ul>{hypotheses.map(item=><li key={item.cause}>{label(item.cause)} · {label(item.status)} (investigation claim)</li>)}</ul>:<p>No current competing hypothesis recorded.</p>}</>}
          {tab==="Evidence"&&<><h3>Recorded evidence</h3><strong className="overview-number">{report?.evidence_count??"—"}</strong>{report&&<dl className="overview-signals">{report.evidence_sources.map(item=><div key={item.source}><dt>{item.source}</dt><dd>{item.count}</dd></div>)}</dl>}<p>Recorded trace references: {report?.trace_ref_count??"—"}. Counts include retained records, not necessarily fresh or valid evidence or verified correlations.</p><a href={incidentHref("incident-evidence",selectedId)}>Open evidence and trace explorer</a></>}
          {tab==="Timeline"&&<><h3>Operational timeline</h3>{report?.timeline_partial&&<p>Partial history: earlier records may be trimmed or omitted.</p>}{report?.events.length?<ol className="incident-command-timeline">{report.events.map(item=><li key={item.id}><time dateTime={item.created_at}>{timestamp(item.created_at)}</time><strong>{label(item.kind)}</strong><small>Projection version {item.projection_version}</small></li>)}</ol>:<p>No retained events loaded.</p>}<h3>Coordination audit</h3>{report?.coordination_history_partial&&<p>Latest 20 revisions only.</p>}{report?.coordination_history.length?<ol className="incident-command-timeline">{report.coordination_history.map(row=><li key={row.revision}><time dateTime={row.changed_at}>{timestamp(row.changed_at)}</time><strong>Revision {row.revision} · {row.severity??"Unset"} · {row.owner_team??"Unassigned"}</strong><small>Operator {row.changed_by} · Ack target {row.ack_target_minutes??"unset"} min · Resolve target {row.resolve_target_minutes??"unset"} min{row.acknowledged_at?" · Acknowledged "+timestamp(row.acknowledged_at):""}</small></li>)}</ol>:<p>No coordination revisions recorded.</p>}</>}
          {tab==="Recovery"&&<><h3>Controlled recovery</h3>{report?.plan?<><p>{report.plan.action_id} · {label(report.plan.status)} · version {report.plan.version}</p><p>Metadata only; review the live version, evidence and authorization in the incident snapshot.</p></>:<p>No plan recorded in this snapshot.</p>}<a href="#incident-snapshot" className="overview-primary" onClick={()=>{openerRef.current=null;}}>Review simulator recovery</a></>}
        </>:<p>Choose an incident from the register.</p>}</article>
        <article className="overview-card"><h2>Investigation progress</h2>{investigationCurrent?<><p>{investigationCurrent.steps.length} recorded steps{investigationCurrent.steps_truncated?" (partial)":""}</p><p>{investigationCurrent.probe_budget.used} / {investigationCurrent.probe_budget.limit} probes used</p><p>{investigationCurrent.latest_assessment?label(investigationCurrent.latest_assessment.outcome):"No assessment recorded"}</p></>:<p>No current investigation snapshot.</p>}<p>No inferred completion percentage or calibrated confidence.</p></article>
      </dialog>
    </div>
    <p>Simulator only. No new mutation or approval authority. Independent source reads may represent different instants.</p>
  </section>;
}
