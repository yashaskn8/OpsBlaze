import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import type { Incident, Investigation } from "./api";
import { fetchCommandRegister, fetchCommandDetail, saveCoordination, severities, incidentStates, incidentRanges, type IncidentState, type IncidentRange, type CommandRegister, type CommandDetail, type Coordination, type SeverityFilter, type Severity } from "./incidentCommand.ts";
import { IncidentDrawer } from "./IncidentDrawer";
import { OverviewIcon } from "./overviewArt";
import { OverviewMetric } from "./OverviewMetric";
import { incidentTimestamp } from "./overview.ts";
import { observationScopeNotice, recordedClaimFreshnessNotice } from "./investigationGuidance";
import { incidentHref } from "./workspacePaths";
import "./overview.css";
import "./incidents.css";

type Props = { scope: object; authenticated: boolean; canOperate: boolean; headers: Record<string,string>; selected: Incident | null;
  investigation: Investigation | null; investigationStale: boolean; chooseIncident: (incident: Incident) => void;
  shown: boolean; query: string; clearQuery?: () => void; drawerId: string | null; recovery: boolean; detailError: string;
  initialStatus?: IncidentState; initialTab?: typeof tabs[number]; showHeading?: boolean;
  close: () => void; children: ReactNode };
const label = (v: string) => v.toLowerCase().replaceAll("_", " ");
const timestamp = (v: string) => new Date(incidentTimestamp(v)).toLocaleString();
function age(from: string, to: string) {
  const seconds = Math.floor((Date.parse(to) - Date.parse(from)) / 1000);
  if (!Number.isFinite(seconds) || seconds < 0) return "Unavailable";
  return seconds < 60 ? seconds + " s" : seconds < 3600 ? Math.floor(seconds/60) + " min" : Math.floor(seconds/3600) + " h";
}
type Scoped<T> = { scope: object; key: string; data: T | null; failed: boolean; receivedAt: number };
const kpis = [["active","Active incidents","red","alert"],["acknowledged_active","Acknowledged active","green","check"],
  ["investigating","Investigating","blue","spark"],["verified_24h","Verified (24h)","gold","timer"]] as const;
const tabs = ["Overview","Evidence","Timeline","Recovery"] as const;

function targetText(target: Coordination["ack_target"]) {
  return target ? label(target.state)+" · "+timestamp(target.due_at) : "Not configured";
}

function CommandTimeline({ events }: { events: CommandDetail["events"] }) {
  return events.length ? <ol className="incident-command-timeline">{events.map(item =>
    <li key={item.id}><time dateTime={item.created_at}>{timestamp(item.created_at)}</time>
      <strong>{label(item.kind)}</strong><small>Projection version {item.projection_version}</small></li>)}</ol>
    : <p>No retained events loaded.</p>;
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

export function IncidentCommand({scope, authenticated, canOperate, headers, selected, investigation, investigationStale, chooseIncident,
  shown, query, clearQuery, drawerId, recovery, detailError, initialStatus = "ACTIVE", initialTab = "Overview", showHeading = true, close, children}: Props) {
  const [range, setRange] = useState<IncidentRange>("all");
  const [status, setStatus] = useState<IncidentState>(initialStatus);
  const [searchQuery, setSearchQuery] = useState("");
  const [targetDraft, setTargetDraft] = useState("");
  const [severityFilter,setSeverityFilter]=useState<SeverityFilter>("ALL");
  const [ownerDraft,setOwnerDraft]=useState("");
  const [ownerFilter,setOwnerFilter]=useState("");
  const [revision, setRevision] = useState(0);
  const [pagination, setPagination] = useState<{scope:object;key:string;cursors:string[]}|null>(null);
  const [view, setView] = useState<{ context: string; tab: typeof tabs[number] }>();
  const context = JSON.stringify([drawerId, recovery]);
  const tab = view?.context === context ? view.tab : recovery ? "Recovery" : initialTab;
  const setTab = (next: typeof tabs[number]) => setView({ context, tab: next });
  const [register, setRegister] = useState<Scoped<CommandRegister> | null>(null);
  const [detail, setDetail] = useState<Scoped<CommandDetail> | null>(null);
  const [now,setNow] = useState(Date.now);
  const filtersKey = JSON.stringify([range,status,searchQuery,severityFilter,ownerFilter,revision]);
  const cursors = pagination?.scope === scope && pagination.key === filtersKey ? pagination.cursors : [];
  const cursor = cursors.at(-1);
  const registerKey = JSON.stringify([filtersKey,cursor]);
  const selectedId = authenticated && selected?.id === drawerId ? selected.id : undefined;
  const detailKey = JSON.stringify([selectedId,selected?.status_version,revision]);
  useEffect(() => {
    if (!authenticated) return;
    const interval = window.setInterval(()=>setNow(Date.now()),15000);
    return ()=>window.clearInterval(interval);
  },[authenticated]);
  useEffect(() => {
    const timer = window.setTimeout(() => setSearchQuery(query.trim()), 250);
    return () => window.clearTimeout(timer);
  }, [query]);
  useEffect(() => {
    if (!authenticated || !shown) return;
    let disposed = false, timer: number | undefined, controller: AbortController | undefined;
    async function refresh() {
      const current = new AbortController(); controller = current;
      const timeout = window.setTimeout(()=>current.abort(),10000);
      try {
        const data = await fetchCommandRegister(headers,current.signal,range,status,searchQuery,severityFilter,ownerFilter,cursor);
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
  },[authenticated,shown,scope,headers,registerKey,range,status,searchQuery,severityFilter,ownerFilter,cursor]);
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
  const search = (event: FormEvent) => {
    event.preventDefault();
    if (!showHeading) setSearchQuery(targetDraft.trim());
    setOwnerFilter(ownerDraft.trim());
  };
  const refresh = ()=>setRevision(n=>n+1);
  function clearFilters() {
    clearQuery?.();
    setSearchQuery("");
    setTargetDraft("");
    setOwnerDraft("");
    setOwnerFilter("");
    setRange("all");
    setStatus(initialStatus);
    setSeverityFilter("ALL");
    setPagination(null);
  }
  const coord=report?.coordination;
  return <><section className="incident-command" aria-label="Incident command center" hidden={!shown}>
    {showHeading && <header className="ov-header"><div><span className="ov-eyebrow">Operations</span><h1>Incidents</h1>
      <p>Detect, investigate and coordinate recovery for simulator incidents.</p></div>
      <a className="ov-primary" href="#workspace-access"><OverviewIcon name="spark" />New incident</a>
    </header>}
        <div className="ov-kpis">{kpis.map(([key,title,tone,icon])=><OverviewMetric key={key} tone={tone} icon={icon} title={title} value={data?.counts[key]}>
          {key==="verified_24h"?"Verified in the last 24 hours":"Tenant-wide count"}
        </OverviewMetric>)}</div>
        <div className="overview-card incident-filterbar">
          <form className="overview-filters" onSubmit={search}>
            {!showHeading && <label>Target or incident ID<input value={targetDraft} maxLength={256} disabled={!authenticated}
              onChange={event => setTargetDraft(event.target.value)} /></label>}
            <label>Owner team<input value={ownerDraft} maxLength={64} disabled={!authenticated} onChange={e=>setOwnerDraft(e.target.value)}/></label><button type="submit" disabled={!authenticated}>Apply owner</button>
            <label>Severity<select value={severityFilter} disabled={!authenticated} onChange={e=>{const item=severities.find(x=>x===e.target.value);if(item)setSeverityFilter(item);}}>{severities.map(x=><option key={x} value={x}>{x}</option>)}</select></label>
            <label>Status<select aria-label="Status" value={status} disabled={!authenticated} onChange={e=>{const item=incidentStates.find(x=>x===e.target.value);if(item)setStatus(item);}}>{incidentStates.map(x=><option key={x} value={x}>{label(x)}</option>)}</select></label>
            <label>Created within<select value={range} disabled={!authenticated} onChange={e=>{const item=incidentRanges.find(x=>x===e.target.value);if(item)setRange(item);}}>{incidentRanges.map(x=><option key={x} value={x}>{x==="all"?"All time":x}</option>)}</select></label>
            <button type="button" className="secondary" disabled={!authenticated} onClick={clearFilters}>Clear filters</button>
            <button type="button" disabled={!authenticated} onClick={refresh} aria-label="Refresh incident register"><OverviewIcon name="repeat" /></button>
          </form>
        </div>
        <article className="overview-card"><h2 id={showHeading ? "incident-command-results" : undefined} tabIndex={showHeading ? -1 : undefined}><OverviewIcon name="layers" />Incident register</h2>
          <p role="status">{!authenticated ? "Sign in to load incident data" : current?.failed ? "Register unavailable" : stale ? "Stale snapshot" : data ? "Recorded snapshot · " + timestamp(data.observed_at) : "Loading register"}</p>

          <p>Severity, team assignment and time targets come from explicit operator coordination. Unset values are not inferred.</p>
          {data && <><p>{data.rows.length} records on this page · {data.counts.total} tenant incidents</p><div className="overview-table" role="region" aria-label="Incident register" tabIndex={0}><table><thead><tr><th scope="col">Target / incident ID</th><th scope="col">Severity</th><th scope="col">Status</th><th scope="col">Owner team</th><th scope="col">Age at snapshot</th><th scope="col">Acknowledgment</th><th scope="col">Resolve target</th></tr></thead>
            <tbody>{data.rows.map(row=><tr key={row.id} className={selected?.id===row.id?"incident-command-selected":undefined}><td><button type="button" className="overview-incident" aria-haspopup="dialog" onClick={()=>{setView(undefined);chooseIncident(row);}}>{row.target_id}<small>{row.id}</small></button></td><td>{row.coordination.severity??"Unset"}</td><td><span className="ov-status-chip" data-status={row.status_projection}><i />{label(row.status_projection)}</span></td><td>{row.coordination.owner_team??"Unassigned"}</td><td><time dateTime={row.created_at} title={timestamp(row.created_at)}>{age(row.created_at,data.observed_at)}</time></td><td>{row.coordination.acknowledged_at ? <time dateTime={row.coordination.acknowledged_at}>{timestamp(row.coordination.acknowledged_at)}</time> : targetText(row.coordination.ack_target)}</td><td>{targetText(row.coordination.resolve_target)}</td></tr>)}</tbody></table></div>
            {!data.rows.length&&<p>No matching incidents.</p>}</>}
          {(cursors.length>0||data?.next_cursor)&&<nav className="record-pager" aria-label="Incident register pages">
            <span role="status">Page {Math.max(1,cursors.length)}{cursor?" · Refresh for newer admissions":""}</span>
            <button type="button" className="secondary" disabled={cursors.length<2}
              onClick={()=>setPagination({scope,key:filtersKey,cursors:cursors.slice(0,-1)})}>Previous page</button>
            <button type="button" className="secondary" disabled={!data?.next_cursor||stale} onClick={()=>{
              if(data?.next_cursor)setPagination({scope,key:filtersKey,cursors:[...(cursors.length?cursors:[data.page_cursor]),data.next_cursor]});
            }}>Next page</button>
          </nav>}
          {!data && <p>{current?.failed?"Could not load register. Retry with Refresh.":"No register snapshot loaded."}</p>}
        </article>
        <article className="overview-card"><h2>Active incidents by target</h2><p>Actual tenant-wide incident counts, not correlated alert groups or customer impact.</p>{data?.active_target_groups.length?<ul className="overview-targets">{data.active_target_groups.map(item=><li key={item.target}><div className="overview-target-label"><span>{item.target}</span><strong>{item.count}</strong></div><meter min={0} max={Math.max(1,data.counts.active)} value={item.count} aria-label={item.target+" active incidents"}/></li>)}</ul>:<p>{data?"No active target groups.":"Unavailable."}</p>}</article>
    </section>
    <IncidentDrawer open={Boolean(drawerId)} title={selectedId && selected ? selected.target_id : "Incident details"} close={close}
      context={selectedId && selected && <div className="incident-drawer-meta">
        <span className="ov-status-chip" data-status={selected.status_projection}><i />{label(selected.status_projection)}</span>
        {coord?.severity && <span>{coord.severity}</span>}
        {coord?.owner_team && <span>{coord.owner_team}</span>}
        <code>{selectedId.slice(0, 8).toUpperCase()}</code>
      </div>}
      views={selectedId && <div className="overview-actions" role="group" aria-label="Incident detail views">
        {tabs.map(item => <button key={item} type="button" aria-pressed={tab === item}
          onClick={() => setTab(item)}>{item}</button>)}
      </div>}>
      <div className="incident-drawer-body">
        {selectedId && selected ? <>
        <p className="incident-drawer-freshness" role="status">{selectedDetail?.failed ? "Detail unavailable" : detailStale ? "Detail stale or version mismatch"
          : report ? "Recorded " + timestamp(report.observed_at) : "Loading detail"}</p>
        <article className="overview-card">
          {tab === "Overview" && <>
            <dl className="overview-signals">
              <div><dt>Created</dt><dd>{timestamp(selected.created_at)}</dd></div>
              <div><dt>Severity</dt><dd>{coord?.severity ?? "Unset"}</dd></div>
              <div><dt>Owner team</dt><dd>{coord?.owner_team ?? "Unassigned"}</dd></div>
              <div><dt>Acknowledged</dt><dd>{coord?.acknowledged_at ? timestamp(coord.acknowledged_at) : "Not recorded"}</dd></div>
              <div><dt>Acknowledge target</dt><dd>{coord ? targetText(coord.ack_target) : "Unavailable"}</dd></div>
              <div><dt>Resolve target</dt><dd>{coord ? targetText(coord.resolve_target) : "Unavailable"}</dd></div>
            </dl>
            <div className="incident-insights">
              <section><h3><OverviewIcon name="trace" />Blast radius &amp; customer impact</h3>
                <p>Direct target <strong>{selected.target_id}</strong></p>
                {report?.evidence_targets.length ? <ul className="overview-targets">{report.evidence_targets.map(item =>
                  <li key={item.target}>{item.target} · {item.count} retained evidence records</li>)}</ul> : <p>No evidence-target observations loaded.</p>}
                {report?.evidence_targets_partial && <p>Top eight observed targets only.</p>}
                <p>Customer impact and dependency direction are unavailable.</p>
              </section>
              <section><h3><OverviewIcon name="target" />Recorded investigation claims</h3>
                {hypotheses.length > 0 && <p className="muted">Recorded roles and statuses do not independently certify the incident root cause.</p>}
                {investigationCurrent && investigationStale && <p role="status">Last fetched hypotheses only; current evidence and conclusions are unconfirmed.</p>}
                {lastStep?.incomplete_evidence && <p>Evidence references are incomplete; review the detailed investigation.</p>}
                {hypotheses.length ? <ul>{hypotheses.map(item => {
                  const scopeNotice = observationScopeNotice(item);
                  const freshnessNotice = recordedClaimFreshnessNotice(item, lastStep?.evidence ?? []);
                  return <li key={`${item.service ?? ""}:${item.cause}`}>{item.service ? `${item.service}: ` : ""}{label(item.cause)}{item.role ? ` · ${label(item.role)}` : ""} · {label(item.status)} (investigation claim)
                    {scopeNotice && <p className="muted">{scopeNotice}</p>}
                    {freshnessNotice && <p className="muted">{freshnessNotice}</p>}
                  </li>;
                })}</ul>
                  : <p>{!investigationCurrent ? "Waiting for the authoritative investigation snapshot." : investigationStale ? "No competing hypothesis in the last fetched investigation." : "No competing hypothesis recorded."}</p>}
              </section>
            </div>
            {coord && canOperate && incidentStates.slice(2, 9).some(state => state === selected.status_projection) &&
              <details className="incident-coordination"><summary>Edit operator coordination</summary>
                <CoordinationForm key={selected.id + ":" + coord.revision + ":" + revision} value={coord} selected={selected.id}
                  headers={headers} refresh={refresh} disabled={detailStale} />
              </details>}
          </>}
          {tab==="Evidence"&&<><h3>Recorded evidence</h3><strong className="overview-number">{report?.evidence_count??"—"}</strong>{report&&<dl className="overview-signals">{report.evidence_sources.map(item=><div key={item.source}><dt>{item.source}</dt><dd>{item.count}</dd></div>)}</dl>}<p>Recorded trace references: {report?.trace_ref_count??"—"}. Counts include retained evidence records.</p><a href={incidentHref("incident-evidence", selected.id)}>Open evidence and trace explorer</a></>}
          {tab==="Timeline"&&<><h3>Operational timeline</h3>{report?.timeline_partial&&<p>Partial history: earlier records may be trimmed or omitted.</p>}<CommandTimeline events={report?.events ?? []} /><h3>Coordination audit</h3>{report?.coordination_history_partial&&<p>Latest 20 revisions only.</p>}{report?.coordination_history.length?<ol className="incident-command-timeline">{report.coordination_history.map(row=><li key={row.revision}><time dateTime={row.changed_at}>{timestamp(row.changed_at)}</time><strong>Revision {row.revision} · {row.severity??"Unset"} · {row.owner_team??"Unassigned"}</strong><small>Operator {row.changed_by} · Ack target {row.ack_target_minutes??"unset"} min · Resolve target {row.resolve_target_minutes??"unset"} min{row.acknowledged_at?" · Acknowledged "+timestamp(row.acknowledged_at):""}</small></li>)}</ol>:<p>No coordination revisions recorded.</p>}</>}
          {tab === "Recovery" && <><h3>Controlled recovery</h3>
            {report?.plan ? <p>{report.plan.action_id} · {label(report.plan.status)} · version {report.plan.version}</p>
              : <p>No plan recorded in this snapshot.</p>}
            <span className="ov-safety-tag"><OverviewIcon name="shield" />Approval required</span>
          </>}
        </article>
        {tab === "Overview" && <>
          <article className="overview-card incident-drawer-section">
            <header><h3><OverviewIcon name="trace" />Operational timeline</h3>
              {report && report.events.length > 4 && <button type="button" onClick={() => setTab("Timeline")}>View full timeline</button>}
            </header>
            <CommandTimeline events={report?.events.slice(-4) ?? []} />
          </article>
          <article className="overview-card incident-drawer-section">
            <header><h3><OverviewIcon name="bolt" />Recovery plan</h3>
              <span className="ov-safety-tag"><OverviewIcon name="shield" />Approval required</span>
            </header>
            <div className="ov-between"><p>{report?.plan ? report.plan.action_id + " · " + label(report.plan.status) : "No plan recorded for this incident."}</p>
              <button className="ov-primary" type="button" onClick={() => setTab("Recovery")}>Review recovery<OverviewIcon name="arrow" /></button>
            </div>
          </article>
        </>}
        {investigationCurrent && <article className="overview-card incident-drawer-section">
          <h3><OverviewIcon name="spark" />Investigation progress</h3>
          <dl className="overview-signals">
            <div><dt>Recorded steps</dt><dd>{investigationCurrent.steps.length}{investigationCurrent.steps_truncated ? " (partial)" : ""}</dd></div>
            <div><dt>Probes used</dt><dd>{investigationCurrent.probe_budget.used} / {investigationCurrent.probe_budget.limit}</dd></div>
            <div><dt>{investigationStale ? "Last fetched assessment" : "Latest assessment"}</dt><dd>{investigationCurrent.latest_assessment ? label(investigationCurrent.latest_assessment.outcome) : "Not recorded"}</dd></div>
          </dl>
          {initialTab !== "Recovery" && <a href={incidentHref("investigations",selected.id)}>Open incident investigation</a>}
        </article>}
        {children}
        </> : <p role={detailError ? "alert" : "status"}>{!authenticated ? "Enter workspace credentials to view this incident." : detailError || "Loading incident details…"}</p>}
      </div>
    </IncidentDrawer>
  </>;
}
