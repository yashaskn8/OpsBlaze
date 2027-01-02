import { useEffect, useRef, useState, type CSSProperties, type FormEvent, type ReactNode } from "react";
import type { Incident, Investigation } from "./api";
import { fetchMonitoringHistory, monitoringWindows, validSource, type MonitoringHistory, type MonitoringWindow } from "./monitoring.ts";
import { MetricHistory, RegionStatus, ServiceInventory, SloSummary } from "./DashboardTelemetry";
import { activeIncidents, affectedTargets, currentMonitoring, loadOverview, monitoringFreshness, snapshotState, incidentWindows, type IncidentWindow, type OverviewData } from "./overview.ts";
import { OverviewFlame, OverviewIcon, OverviewLighting, type OverviewIconName } from "./overviewArt";
import { OverviewMetric } from "./OverviewMetric";
import { WorkspaceLinks } from "./WorkbenchNavigation";
import { incidentHref, type WorkspaceId } from "./workspacePaths";
import { WorkspaceSwitcher } from "./WorkspaceSwitcher";
import "./overview.css";
import "./commandDesk.css";

type Props = {
  scope: object; authenticated: boolean; headers: Record<string, string>;
  chooseIncident: (item: Incident) => void; investigation: Investigation | null; investigationStale: boolean; tenant?: string;
  workspace: WorkspaceId;
  workspaceLabel: string;
  source: string; setSource: (value: string) => void;
  historyWindow: MonitoringWindow; setHistoryWindow: (value: MonitoringWindow) => void;
  query: string; setQuery: (query: string) => void;
  reviewSelected?: () => void; children: ReactNode;
};
type Sample = { active: number | undefined; investigating: number | undefined; approvals: number | undefined };
type Snapshot = { scope: object; source: string; revision: number; data: OverviewData | null; error: boolean; samples: Sample[] };
const filters = ["ALL", "INVESTIGATING", "AWAITING_APPROVAL", "DISPATCH_PENDING", "EXECUTING", "PLAN_DECIDED", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED"];
const label = (value: string) => value.toLowerCase().replaceAll("_", " ");
const number = (value: number | null | undefined) => value == null ? "—" : value.toLocaleString(undefined, { minimumIntegerDigits: 2 });
const investigatingCount = (data: OverviewData) => data.incidents?.filter(item => item.status_projection === "INVESTIGATING").length;
const relativeTime = (value: string, now: number) => {
  const minutes = Math.max(0, Math.floor((now - Date.parse(value)) / 60000));
  return minutes < 1 ? "Just now" : minutes < 60 ? minutes + " min ago" :
    minutes < 1440 ? Math.floor(minutes / 60) + " hr ago" : Math.floor(minutes / 1440) + " d ago";
};

function Heading({ icon, title, children }: { icon: OverviewIconName; title: string; children?: ReactNode }) {
  return <div className="ov-panel-title"><OverviewIcon name={icon} /><div><h2>{title}</h2>{children && <p>{children}</p>}</div></div>;
}

type HistorySnapshot = { scope: object; source: string; window: MonitoringWindow; revision: number; data: MonitoringHistory | null; failed: boolean };
const historyMetrics = [["firing", "Firing alerts"], ["breached", "Breached signals"]] as const;

function RecordedHistory({ history }: { history: MonitoringHistory }) {
  if (!history.observations.length) return <p>No recorded observations in this window. Missing data is not zero.</p>;
  const start = Date.parse(history.start_at), end = Date.parse(history.end_at);
  return <>
    <p>{history.observations.length} recorded observations{history.truncated ? " · limited to the latest 120" : ""}. Points are actual observations, not interpolated measurements.</p>
    <div className="overview-history-charts">{historyMetrics.map(([key, title]) => {
      const max = Math.max(1, ...history.observations.map(item => item.summary[key]));
      return <div key={key} className="overview-history-chart">
        <h3>{title}</h3>
        <svg viewBox="0 0 320 110" role="img" aria-label={title + " by observation time; exact values in table below"}>
          <path d="M 25 10 V 90 H 310" fill="none" stroke="#858890" strokeWidth="1" />
          <text x="20" y="14" textAnchor="end" fill="currentColor" fontSize="10">{max}</text>
          <text x="20" y="93" textAnchor="end" fill="currentColor" fontSize="10">0</text>
          {history.observations.map(item => <circle key={item.snapshot_sha256}
            cx={25 + (Date.parse(item.observed_at) - start) / (end - start) * 285}
            cy={90 - item.summary[key] / max * 80} r="3" fill={key === "firing" ? "#ff9b57" : "#b9a1ff"} />)}
        </svg>
        <div className="overview-history-axis"><span>{new Date(start).toLocaleString()}</span><span>{new Date(end).toLocaleString()}</span></div>
      </div>;
    })}</div>
    <details><summary>View recorded values</summary><div className="overview-table" tabIndex={0} role="region" aria-label="Monitoring history values">
      <table><thead><tr><th scope="col">Observed</th><th scope="col">Firing</th><th scope="col">Pending</th><th scope="col">Breached</th><th scope="col">Incomplete</th></tr></thead>
        <tbody>{history.observations.map(item => <tr key={item.snapshot_sha256}><td>{new Date(item.observed_at).toLocaleString()}</td><td>{item.summary.firing}</td><td>{item.summary.pending}</td><td>{item.summary.breached}</td><td>{item.summary.incomplete}</td></tr>)}</tbody>
      </table></div></details>
  </>;
}

export function OperationsOverview({ scope, authenticated, headers, chooseIncident, investigation, investigationStale, tenant,
  workspace, workspaceLabel, source, setSource, historyWindow, setHistoryWindow, query, setQuery, reviewSelected, children }: Props) {
  const overview = workspace === "operations-overview";
  const dashboard = overview || workspace === "incident-snapshot";
  const [draft, setDraft] = useState(source);
  useEffect(() => setDraft(source), [source, scope]);
  const [status, setStatus] = useState("ALL");
  const [period, setPeriod] = useState<IncidentWindow>("1h");
  const [collapsed, setCollapsed] = useState(false);
  const [showAllRows, setShowAllRows] = useState(false);
  const [now, setNow] = useState(() => Date.now());
  const searchRef = useRef<HTMLInputElement>(null);
  const resultsRef = useRef<HTMLHeadingElement>(null);
  const workspaceRef = useRef<HTMLElement>(null);
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [historySnapshot, setHistorySnapshot] = useState<HistorySnapshot | null>(null);
  useEffect(() => {
    if (!authenticated) return;
    const tick = dashboard ? window.setInterval(() => setNow(Date.now()), 15000) : undefined;
    const shortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k" && !event.defaultPrevented) {
        event.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", shortcut);
    return () => { window.clearInterval(tick); window.removeEventListener("keydown", shortcut); };
  }, [authenticated, dashboard]);
  useEffect(() => {
    if (!authenticated || !dashboard) {
      setRefreshing(false);
      return;
    }
    let disposed = false;
    let timer: number | undefined;
    let controller: AbortController | undefined;
    async function refresh() {
      controller = new AbortController();
      const current = controller;
      setRefreshing(true);
      const deadline = window.setTimeout(() => current.abort(), 15000);
      try {
        const data = await loadOverview(headers, source, current.signal);
        if (!disposed) {
          setNow(Date.now());
          setSnapshot(previous => ({
            scope, source, revision, data, error: false,
            samples: [...(previous?.scope === scope && previous.source === source ? previous.samples : []), {
              active: data.queue?.active_incidents, investigating: investigatingCount(data), approvals: data.queue?.pending_approvals,
            }].slice(-12),
          }));
        }
      } catch {
        if (!disposed) setSnapshot({ scope, source, revision, data: null, error: true, samples: [] });
      } finally {
        window.clearTimeout(deadline);
        if (!disposed) {
          setRefreshing(false);
          timer = window.setTimeout(() => void refresh(), 60000);
        }
      }
    }
    void refresh();
    return () => { disposed = true; controller?.abort(); window.clearTimeout(timer); };
  }, [scope, authenticated, dashboard, headers, source, revision]);
  useEffect(() => {
    if (!authenticated || !overview) return;
    let disposed = false;
    let timer: number | undefined;
    let controller: AbortController | undefined;
    async function refreshHistory() {
      const current = new AbortController();
      controller = current;
      const deadline = window.setTimeout(() => current.abort(), 15000);
      try {
        const data = await fetchMonitoringHistory(source, historyWindow, headers, current.signal);
        if (!disposed && !current.signal.aborted) setHistorySnapshot({ scope, source, window: historyWindow, revision, data, failed: false });
      } catch {
        if (!disposed) setHistorySnapshot({ scope, source, window: historyWindow, revision, data: null, failed: true });
      } finally {
        window.clearTimeout(deadline);
        if (!disposed) timer = window.setTimeout(() => void refreshHistory(), 60000);
      }
    }
    void refreshHistory();
    return () => { disposed = true; controller?.abort(); window.clearTimeout(timer); };
  }, [scope, authenticated, overview, headers, source, historyWindow, revision]);
  const history = authenticated && historySnapshot?.scope === scope && historySnapshot.source === source
    && historySnapshot.window === historyWindow && historySnapshot.revision === revision ? historySnapshot : null;

  const current = authenticated && dashboard && snapshot?.scope === scope && snapshot.source === source && snapshot.revision === revision ? snapshot : null;
  const data = current?.data;
  const queue = data?.queue;
  const incidents = data?.incidents;
  const monitoring = data?.monitoring;
  const freshness = monitoring && monitoringFreshness(monitoring, now);
  const currentObservation = currentMonitoring(monitoring, now);
  const services = currentObservation?.summary.dashboard;
  const recordedServices = monitoring?.summary.dashboard;
  const serviceHealthy = services?.filter(item => item.state === "WITHIN_CONFIGURED_THRESHOLDS").length ?? 0;
  const serviceAttention = services?.filter(item => item.state === "ATTENTION").length ?? 0;
  const serviceUnknown = (services?.length ?? 0) - serviceHealthy - serviceAttention;
  const healthPercent = services?.length ? Math.round(100 * serviceHealthy / services.length) : null;
  const healthStops = services?.length ? [100 * serviceHealthy / services.length,
    100 * (serviceHealthy + serviceAttention) / services.length] : null;
  const hasLatencyHistory = history?.data?.observations.some(item => item.summary.dashboard?.length);
  const health = snapshotState(data, now);
  const rows = incidents && activeIncidents(incidents, query, status, period, now);
  const visibleRows = showAllRows ? rows : rows?.slice(0, 3);
  const targets = incidents && affectedTargets(incidents);
  const activity = incidents?.slice(0, 4);
  const selected = authenticated ? investigation : null;
  const selectedBudget = selected?.probe_budget;
  const timeline = selected?.steps.slice(-3);
  const queueWarnings = queue && queue.aged_active_incidents + queue.aged_pending_approvals + queue.aged_pending_outbox
    + queue.aged_unresolved_effects + queue.experience_dead_letters_unreviewed;
  const stateText = !authenticated ? "Access required" : refreshing ? "Refreshing" : health === "current" ? "Current snapshot" :
    health === "partial" ? "Partial snapshot" : health === "stale" ? "Stale snapshot" : "Snapshot unavailable";
  const snapshotTitle = data ? "Fetched " + new Date(data.receivedAt).toLocaleString() + " · Polls every minute" : stateText;
  function showApprovals() {
    setQuery("");
    setPeriod("all");
    setStatus("AWAITING_APPROVAL");
    if (overview) resultsRef.current?.focus();
    else window.location.hash = "operations-overview";
  }
  function changeSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (validSource(draft)) { setSource(draft); setRevision(value => value + 1); }
  }
  function submitSearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (overview) resultsRef.current?.focus();
    else if (!dashboard) window.location.hash = "incident-snapshot";
    else document.getElementById("incident-command-results")?.focus();
  }
  return <div className={"ov-shell desk-shell" + (collapsed ? " ov-shell-collapsed" : "")}>
    <OverviewLighting />
    <a className="skip-link ov-skip" href={"#" + workspace} onClick={event => {
      event.preventDefault();
      workspaceRef.current?.focus();
    }}>Skip to workspace content</a>
    <aside className="ov-rail">
      <div className="ov-brand-row"><div className="desk-lockup"><a href="#operations-overview" className="ov-brand" aria-label="OpsBlaze overview">
        <OverviewFlame /><span>Ops<span>Blaze</span></span>
      </a><small className="desk-product-role">Operations console</small></div><button className="ov-icon-button ov-collapse" type="button" aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
        aria-expanded={!collapsed} aria-controls="overview-navigation" onClick={() => setCollapsed(value => !value)}><OverviewIcon name="collapse" /></button></div>
      <WorkspaceSwitcher active={workspace} />
      <p className="desk-rail-index" aria-hidden="true">WORKBENCH</p>
      <nav id="overview-navigation" aria-label="Workbench sections">
        <WorkspaceLinks active={workspace} incidentCount={queue?.active_incidents} approvalCount={queue?.pending_approvals} />
        <a href="#replay-lab" aria-current={workspace === "replay-lab" ? "location" : undefined}><OverviewIcon name="repeat" /><span>Replay lab</span></a>
        <a href="#recent-incidents"><OverviewIcon name="files" /><span>Recent incidents</span></a>
      </nav>
      <a className="desk-tour" href="#welcome" target="_blank" rel="noopener noreferrer" aria-label="Product tour (opens in a new tab)" title="Product tour (opens in a new tab)">
        <OverviewIcon name="layers" /><span>Product tour</span><OverviewIcon name="arrow" />
      </a>
      <section className="ov-panel ov-agent" aria-label={dashboard ? "Simulator workload" : "Simulator scope"}>
        <Heading icon="spark" title="Simulator workload">Simulator recovery only</Heading>
        {dashboard && <dl className="ov-lines">
          <div><dt>Investigating</dt><dd>{number(data ? investigatingCount(data) : undefined)}</dd></div>
          <div><dt>Pending outbox</dt><dd>{number(queue?.pending_outbox)}</dd></div>
          <div><dt>Unresolved effects</dt><dd>{number(queue?.unresolved_effects)}</dd></div>
        </dl>}
      </section>
    </aside>

    <main className="ov-main"><section data-authenticated={authenticated} id={workspace} ref={workspaceRef} tabIndex={-1} className="operations-overview"
      aria-label={overview ? "Operations overview" : workspaceLabel + " workspace"}>
      <div className="ov-top">
        <form className="ov-search" onSubmit={submitSearch}>
          <OverviewIcon name="search" /><label className="sr-only" htmlFor="overview-search">Search incidents</label>
          <input id="overview-search" ref={searchRef} disabled={!authenticated} value={query} type="search" maxLength={256}
            onChange={e => setQuery(e.target.value)} placeholder="Search incidents by target or ID…" aria-keyshortcuts="Control+k Meta+k" />
          <kbd aria-hidden="true">Ctrl K</kbd>
        </form>
        <div className="ov-top-actions">
          {(dashboard || !authenticated) && <span className="ov-health-pill" data-state={authenticated ? health : "unavailable"} title={snapshotTitle}><i />{stateText}</span>}
          {dashboard &&
          <button className="ov-icon-button" type="button" title="Refresh snapshot" aria-label="Refresh snapshot"
            disabled={!authenticated || refreshing} onClick={() => setRevision(value => value + 1)}><OverviewIcon name="repeat" /></button>}
          <a className="ov-icon-button" href="#incident-attention" aria-label="Incident attention inbox" title="Incident attention inbox"><OverviewIcon name="bell"/></a>
          <a className="ov-account" href="#workspace-access" aria-label={authenticated && tenant ? "Workspace access for " + tenant : "Workspace access"}><span className="ov-avatar"><OverviewIcon name="person" /></span><span>{authenticated ? tenant || "Tenant access" : "Workspace access"}</span></a>
        </div>
      </div>
      {overview ? <><header className="ov-header">
        <div><span className="ov-eyebrow"><span>WORKBENCH</span><span aria-hidden="true"> / </span> OVERVIEW</span><h1 id="ov-title">Operations Overview</h1>
          <p>Incident coordination and service reliability, from recorded evidence.</p></div>
        <div className="ov-head-actions">
          <label className="ov-period"><OverviewIcon name="calendar" /><span className="sr-only">Created within</span>
            <select value={period} onChange={e => { const value = incidentWindows.find(item => item === e.target.value); if (value) setPeriod(value); }}>
              <option value="all">All recent</option><option value="1h">Last 1 hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option>
            </select>
          </label><a className="ov-primary" href={!authenticated ? "#workspace-access" : queue?.pending_approvals ? "#approvals" : "#incident-snapshot"}>{!authenticated ? "Connect workspace" : queue?.pending_approvals ? "Review approvals" : "Review incidents"}<OverviewIcon name="arrow" /></a>
        </div>
      </header>
      <aside className="desk-operational-context" aria-label="Operational context">
        <div className="desk-context-signal" data-state={authenticated ? health : "unavailable"}>
          <span className="desk-context-symbol"><OverviewIcon name={authenticated ? "shield" : "layers"} /></span>
          <div><span className="desk-context-label">{authenticated ? "Workspace snapshot" : "Workspace access"}</span>
            <strong>{authenticated ? health === "current" ? "Current" : health === "partial" ? "Partial" : health === "stale" ? "Stale" : "Unavailable" : "Not connected"}</strong>
            {!authenticated && <p>Sign in to load tenant-scoped records.</p>}
          </div>
        </div>
        <dl className="desk-context-facts">
          <div><dt>Scope</dt><dd>{authenticated ? tenant || "Tenant workspace" : "No session"}</dd></div>
          <div><dt>Recorded source</dt><dd>{authenticated ? monitoring ? source : "No observation" : "Unavailable"}</dd></div>
          <div><dt>Snapshot receipt</dt><dd title={snapshotTitle}>{authenticated ? data ? <span>Fetched {new Date(data.receivedAt).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</span> : refreshing ? "Loading" : "No snapshot" : "Not connected"}</dd></div>
          <div><dt>Recovery scope</dt><dd><OverviewIcon name="shield" /> Simulator only</dd></div>
        </dl>
      </aside>
      {current?.error && <p role="alert" className="ov-notice">Snapshot unavailable. Use Refresh snapshot to retry.</p>}
      <div className="ov-kpis" data-active-incidents={typeof queue?.active_incidents === "number" && queue.active_incidents > 0} aria-label="Operations indicators">
        <OverviewMetric tone="red" icon="alert" title="Active Incidents" value={queue?.active_incidents} samples={current?.samples.map(s => s.active)}>Tenant queue</OverviewMetric>
        <OverviewMetric tone="green" icon="check" title="Healthy Services" value={services?.length ? serviceHealthy + " / " + services.length : undefined}>
          {services?.length ? "Within configured thresholds · " + freshness : monitoring && !currentObservation ? "Observation " + freshness : "Inventory unavailable"}
        </OverviewMetric>
        <OverviewMetric tone="blue" icon="spark" title="Investigating" value={data ? investigatingCount(data) : undefined} samples={current?.samples.map(s => s.investigating)}>Latest 50 records</OverviewMetric>
        <OverviewMetric tone="gold" icon="timer" title="Pending Approvals" value={queue?.pending_approvals} samples={current?.samples.map(s => s.approvals)}>
          <button className="ov-text-button" type="button" onClick={showApprovals} disabled={!incidents}>Filter incidents</button>
        </OverviewMetric>
      </div>

      <div className="ov-lower">
        <div className="desk-incident-stack"><article className="ov-panel ov-incidents">
          <div className="ov-between">
            <div className="ov-panel-title"><OverviewIcon name="layers" /><div><h2 ref={resultsRef} tabIndex={-1}>Active Incidents</h2><p>Active incidents in the latest 50 tenant records</p></div></div>
            <div className="ov-table-actions">
              <button className="ov-control" data-selected={status === "ALL"} type="button" onClick={() => setStatus("ALL")}>All{rows && status === "ALL" ? " (" + rows.length + ")" : ""}</button>
              <label><span className="sr-only">Status</span><select value={status} onChange={e => setStatus(e.target.value)}>
                {filters.map(item => <option key={item} value={item}>{item === "ALL" ? "All statuses" : label(item)}</option>)}
              </select></label>
              <a className="ov-control" href="#incident-snapshot">View All <OverviewIcon name="arrow" /></a>
            </div>
          </div>
          <div id="overview-incident-results" className="ov-table" role="region" tabIndex={0} aria-label="Active incident results">
            <table><thead><tr><th scope="col">ID</th><th scope="col">Incident target</th><th scope="col">Status</th><th scope="col">Opened</th><th scope="col"><span className="sr-only">Details</span></th></tr></thead>
              <tbody>{visibleRows?.length ? visibleRows.map(item => <tr key={item.id}>
                <td><button className="ov-text-button" type="button" aria-haspopup="dialog" title={item.id} aria-label={"Open incident " + item.id} onClick={() => chooseIncident(item)}>{item.id.slice(0, 8).toUpperCase()}</button></td>
                <td><strong title={item.target_id}>{item.target_id}</strong></td><td><span className="ov-status-chip" data-status={item.status_projection}><i />{label(item.status_projection)}</span></td>
                <td><time dateTime={item.created_at} title={new Date(item.created_at).toLocaleString()}>{relativeTime(item.created_at, now)}</time></td>
                <td><button className="ov-text-button" aria-haspopup="dialog" aria-label={"Inspect " + item.target_id + " " + item.id} type="button" onClick={() => chooseIncident(item)}><OverviewIcon name="arrow" /></button></td>
              </tr>) : <tr><td colSpan={5} className="ov-table-empty">{!authenticated ? <a href="#workspace-access">Set up workspace access to load incidents</a> :
                rows ? "No matching active records." : "Incident register unavailable."}</td></tr>}</tbody>
            </table>
          </div>
          {rows && rows.length > 3 && <button className="ov-text-button ov-show-incidents" type="button" aria-expanded={showAllRows}
            aria-controls="overview-incident-results" onClick={() => setShowAllRows(value => !value)}>
            {showAllRows ? "Show fewer incidents" : "Show all " + rows.length + " matching incidents"}
          </button>}
          {rows && <p className="sr-only" role="status">{rows.length} matching active incidents</p>}
        </article>
        <article className="ov-panel ov-activity">
          <Heading icon="bolt" title="Operational Activity">Recent incident admissions</Heading>
          {activity?.length ? <ul className="ov-timeline">{activity.map((item, index) => <li key={item.id} data-index={index}>
            <button type="button" aria-haspopup="dialog" onClick={() => chooseIncident(item)} title={item.target_id}>{item.target_id}</button>
            <time dateTime={item.created_at} title={new Date(item.created_at).toLocaleString()}>{relativeTime(item.created_at, now)}</time>
          </li>)}</ul> : <p className="ov-empty">{activity ? "No recent incident activity." : "Recent activity unavailable."}</p>}
        </article>
        </div>
        <article className="ov-panel ov-investigation">
          <Heading icon="spark" title="AI Investigation">Recorded evidence, assessments and probe budget</Heading>
          <div className="ov-inv-summary"><OverviewIcon name="layers" /><div><strong>{selected ? selected.incident.target_id : "No selected investigation"}</strong>
            <p>{selected ? label(selected.incident.status_projection) : "Choose an incident to inspect its evidence."}</p></div>

          </div>
          {selected && investigationStale && <p role="status">Last fetched investigation only; current evidence and conclusions are unconfirmed.</p>}
          {selectedBudget && <div className="desk-probe">
            <span>Probe budget</span><strong>{selectedBudget.used} / {selectedBudget.limit}</strong>
            {selectedBudget.limit > 0 && <meter min={0} max={selectedBudget.limit} value={Math.min(selectedBudget.limit, selectedBudget.used)} aria-label="Recorded probe budget usage">{selectedBudget.used} of {selectedBudget.limit}</meter>}
          </div>}
          {selected ? <ul className="ov-step-list">
            {timeline?.map(step => <li key={step.step_no}><i /><span>{label(step.decision)}</span><small>Step {step.step_no}</small></li>)}
            <li><i /><span>{investigationStale ? "Last fetched assessment" : "Latest assessment"}</span><small>{selected.latest_assessment ? label(selected.latest_assessment.outcome) : "Unavailable"}</small></li>
            <li><i /><span>Effect receipt</span><small>{selected.latest_effect_state ? label(selected.latest_effect_state) : "None recorded"}</small></li>
          </ul> : <p className="desk-investigation-next"><a href={authenticated ? "#incident-snapshot" : "#workspace-access"}>
            {authenticated ? "Browse incident records" : "Connect to incident records"} <OverviewIcon name="arrow" />
          </a></p>}
          <div className="ov-inv-footer">{selected && <a className="ov-control" href={incidentHref("incident-evidence",selected.incident.id)}>Inspect evidence <OverviewIcon name="arrow" /></a>}
            <details className="ov-details"><summary>Monitoring source</summary>
              <form className="ov-source" onSubmit={changeSource}><label>Approved source ID<input value={draft} maxLength={64} onChange={e => setDraft(e.target.value)} /></label><button className="ov-control" disabled={!authenticated || !validSource(draft)} type="submit">Load</button></form>
              <p>{monitoring ? label(monitoring.summary.decision) + " · " + freshness + " · " + (monitoring.summary.telemetry_complete ? "Telemetry complete" : "Partial telemetry")
                : data?.monitoringState === "empty" ? "No observation for this source." : "Monitoring data unavailable."}</p>
              {monitoring && <p>Observed {new Date(monitoring.observed_at).toLocaleString()} · {label(monitoring.summary.status)}</p>}
            </details>
          </div>
        </article>

      </div>
      <div className="ov-telemetry">
        <article className="ov-panel ov-latency">
          <div className="ov-between"><Heading icon="pulse" title="Service Latency">Recorded latency percentiles by service</Heading><a className="ov-control" href="#queue-health">Queue health <OverviewIcon name="arrow" /></a></div>
          {hasLatencyHistory && history?.data ? <MetricHistory history={history.data} kind="latency" /> : <div className="desk-chart-empty"><OverviewIcon name="pulse" /><div><strong>{!authenticated ? "Monitoring not connected" : history?.failed ? "Latency history unavailable" : history?.data ? "No measured latency" : "Loading recorded latency…"}</strong><p>{!authenticated ? "Connect your workspace to query approved sources." : history?.failed ? "Refresh the snapshot to retry the recorded history query." : history?.data ? "There are no measured service observations in this time window." : "Waiting for the configured history source."}</p></div><a className="desk-inline-link" href={authenticated ? "#queue-health" : "#workspace-access"}>{authenticated ? "Telemetry" : "Source access"}<OverviewIcon name="arrow" /></a></div>}
        </article>
        <article className="ov-panel ov-service">
          <Heading icon="layers" title="Service Health" />
          <div className="ov-health-body">
            {healthStops !== null ? <div className="ov-donut" data-measured={healthStops !== null} style={healthStops ? {
              "--ov-healthy-stop": healthStops[0] + "%", "--ov-attention-stop": healthStops[1] + "%",
            } as CSSProperties : undefined}>
              <strong>{healthPercent === null ? "—" : healthPercent + "%"}</strong><span>{healthPercent === null ? monitoring && !currentObservation ? "Observation " + freshness : "Health inventory" : "Within thresholds"}</span>
            </div> : <div className="desk-no-inventory"><OverviewIcon name="pulse"/><strong>No current inventory</strong><span>{monitoring && !currentObservation ? "Observation " + freshness : "Awaiting recorded measurements"}</span></div>}
            {services?.length ? <dl className="ov-lines ov-legend ov-health-legend">
              <div><dt><i />Within limits</dt><dd>{number(serviceHealthy)}</dd></div>
              <div><dt><i />Attention</dt><dd>{number(serviceAttention)}</dd></div>
              <div><dt><i />Unknown</dt><dd>{number(serviceUnknown)}</dd></div>
            </dl> : <dl className="ov-lines ov-legend">
              <div><dt><i />Firing alerts</dt><dd>{number(currentObservation?.summary.firing)}</dd></div>
              <div><dt><i />Pending alerts</dt><dd>{number(currentObservation?.summary.pending)}</dd></div>
              <div><dt><i />Unmatched</dt><dd>{number(currentObservation?.summary.unmatched)}</dd></div>
            </dl>}
          </div>
        </article>
      </div>

        <div className="ov-bottom">
          <article className="ov-panel ov-bottom-card"><Heading icon="target" title="SLOs &amp; Reliability">Service objectives and queue age</Heading>
            <div className="ov-bottom-value"><strong>{number(queueWarnings)}</strong><span>Aged queue items</span></div>
            <details className="ov-details ov-backlog"><summary>Queue and affected targets</summary>
              {queue && <dl className="ov-lines"><div><dt>Aged incidents</dt><dd>{queue.aged_active_incidents}</dd></div><div><dt>Aged approvals</dt><dd>{queue.aged_pending_approvals}</dd></div>
                <div><dt>Aged outbox</dt><dd>{queue.aged_pending_outbox}</dd></div><div><dt>Aged effects</dt><dd>{queue.aged_unresolved_effects}</dd></div><div><dt>Unreviewed dead letters</dt><dd>{queue.experience_dead_letters_unreviewed}</dd></div></dl>}
              {targets?.length ? <ul className="ov-targets">{targets.map(item => <li key={item.target}><span>{item.target}</span><strong>{item.incidents}</strong></li>)}</ul> : <p>{targets ? "No active targets in recent records." : "Target data unavailable."}</p>}
              <a href="#queue-health">Inspect queue health</a>
            </details>
          </article>
          <article className="ov-panel ov-bottom-card"><Heading icon="anomaly" title="Anomaly Detection">Configured threshold signals</Heading>
            <div className="ov-bottom-value"><strong>{number(monitoring?.summary.breached)}</strong><span>Breached signals</span></div>
            {monitoring && <p className="ov-bottom-note">{monitoring.summary.incomplete} incomplete · {freshness}</p>}
          </article>
          <article className="ov-panel ov-bottom-card ov-recovery"><Heading icon="bolt" title="Recovery Suggestion" />
            <p>{selected ? "Review the simulator plan for " + selected.incident.target_id + "." : "Recovery needs a selected incident and an approved simulator action."}</p>
            <div className="ov-between"><span className="ov-safety-tag"><OverviewIcon name="shield" />Approval required</span>
              <a className="ov-primary" href={reviewSelected && selected ? incidentHref("operations-overview", selected.incident.id, true) : "#approvals"} onClick={event => {
                if (!selected || !reviewSelected || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
                event.preventDefault();
                reviewSelected();
              }}>Review recovery plan <OverviewIcon name="arrow" /></a></div>
          </article>
        </div>
      {authenticated && <details className="ov-panel ov-monitoring-details">
        <summary>Monitoring history and service inventory</summary>
        <label className="ov-history-window">Monitoring window <select value={historyWindow}
          onChange={event => { const value = monitoringWindows.find(item => item === event.target.value); if (value) setHistoryWindow(value); }}>
          <option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option>
        </select></label>
        <p>Approved source {source}{freshness ? " · Observation " + freshness : ""}.</p>
        {history?.failed ? <p role="alert">Monitoring history unavailable. Refresh to retry.</p>
          : history?.data ? <><p>Window ended {new Date(history.data.end_at).toLocaleString()}{now - Date.parse(history.data.end_at) > 90000 || Date.parse(history.data.end_at) - now > 30000 ? " · stale or clock mismatch" : ""}.</p>
            <RecordedHistory history={history.data} /><h3>Error ratio</h3><MetricHistory history={history.data} kind="error" /></>
            : <p role="status">Loading recorded history…</p>}
        {recordedServices?.length ? <><h3>Configured service inventory</h3><ServiceInventory services={recordedServices} />
          <h3>Regional service status</h3><RegionStatus services={recordedServices} />
          <h3>Service SLO and error budget</h3><SloSummary services={recordedServices} /></> : <p>No configured service inventory or SLO observation.</p>}
      </details>}
      </> : null}
      {children}
    </section></main>
  </div>;
}
