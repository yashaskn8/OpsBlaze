import { useEffect, useRef, useState, type FormEvent } from "react";
import type { Incident, Investigation } from "./api";
import { fetchMonitoringHistory, monitoringWindows, validSource, type MonitoringHistory, type MonitoringWindow } from "./monitoring.ts";
import { activeIncidents, affectedTargets, loadOverview, monitoringFreshness, snapshotState, incidentWindows, type IncidentWindow, type OverviewData } from "./overview.ts";
import { MetricHistory, RegionStatus, ServiceInventory, SloSummary } from "./DashboardTelemetry";
import "./overview.css";

type Props = {
  scope: object; authenticated: boolean; headers: Record<string, string>;
  chooseIncident: (item: Incident) => void; investigation: Investigation | null;
};
type Snapshot = { scope: object; source: string; revision: number; data: OverviewData | null; error: boolean };
const filters = ["ALL", "INVESTIGATING", "AWAITING_APPROVAL", "DISPATCH_PENDING", "EXECUTING", "PLAN_DECIDED", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED"];
const label = (value: string) => value.toLowerCase().replaceAll("_", " ");
const number = (value: number | null | undefined) => value == null ? "—" : value.toLocaleString();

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

export function OperationsOverview({ scope, authenticated, headers, chooseIncident, investigation }: Props) {
  const [source, setSource] = useState("monitor");
  const [draft, setDraft] = useState("monitor");
  const [query, setQuery] = useState("");
  const [status, setStatus] = useState("ALL");
  const [period, setPeriod] = useState<IncidentWindow>("all");
  const [now, setNow] = useState(() => Date.now());
  const searchRef = useRef<HTMLInputElement>(null);
  const resultsRef = useRef<HTMLHeadingElement>(null);
  const [revision, setRevision] = useState(0);
  const [snapshot, setSnapshot] = useState<Snapshot | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [historyWindow, setHistoryWindow] = useState<MonitoringWindow>("1h");
  const [historySnapshot, setHistorySnapshot] = useState<HistorySnapshot | null>(null);
  useEffect(() => {
    if (!authenticated) return;
    const tick = window.setInterval(() => setNow(Date.now()), 15000);
    const shortcut = (event: KeyboardEvent) => {
      if ((event.ctrlKey || event.metaKey) && !event.altKey && !event.shiftKey && event.key.toLowerCase() === "k" && !event.defaultPrevented) {
        event.preventDefault();
        searchRef.current?.focus();
      }
    };
    window.addEventListener("keydown", shortcut);
    return () => { window.clearInterval(tick); window.removeEventListener("keydown", shortcut); };
  }, [authenticated]);
  useEffect(() => {
    if (!authenticated) { setRefreshing(false); return; }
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
        if (!disposed) { setNow(Date.now()); setSnapshot({ scope, source, revision, data, error: false }); }
      } catch {
        if (!disposed) setSnapshot({ scope, source, revision, data: null, error: true });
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
  }, [scope, authenticated, headers, source, revision]);
  useEffect(() => {
    if (!authenticated) return;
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
  }, [scope, authenticated, headers, source, historyWindow, revision]);
  const history = authenticated && historySnapshot?.scope === scope && historySnapshot.source === source
    && historySnapshot.window === historyWindow && historySnapshot.revision === revision ? historySnapshot : null;
  const current = authenticated && snapshot?.scope === scope && snapshot.source === source && snapshot.revision === revision ? snapshot : null;
  const data = current?.data;
  const queue = data?.queue;
  const incidents = data?.incidents;
  const monitoring = data?.monitoring;
  const freshness = monitoring && monitoringFreshness(monitoring, now);
  const services = monitoring?.summary.dashboard;
  const serviceHealthy = services?.filter(item => item.state === "WITHIN_CONFIGURED_THRESHOLDS").length;
  const health = snapshotState(data, now);
  const rows = incidents && activeIncidents(incidents, query, status, period, now);
  const targets = incidents && affectedTargets(incidents);
  const activeRecent = incidents && activeIncidents(incidents, "", "ALL");
  const investigating = incidents?.filter(item => item.status_projection === "INVESTIGATING").length;
  const monitorNote = !data ? "Not loaded" : data.monitoringState === "empty" ? "No recorded observation for this source" : data.monitoringState === "unavailable" ? "Monitoring unavailable" : "Recorded observation";
  const queueWarning = queue && (queue.aged_active_incidents + queue.aged_pending_approvals + queue.aged_pending_outbox + queue.aged_unresolved_effects + queue.experience_dead_letters_unreviewed > 0);
  function showApprovals() {
    setQuery(""); setPeriod("all"); setStatus("AWAITING_APPROVAL");
    resultsRef.current?.focus();
    resultsRef.current?.scrollIntoView({ block: "start" });
  }
  function changeSource(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (validSource(draft)) { setSource(draft); setRevision(value => value + 1); }
  }
  return <section id="operations-overview" tabIndex={-1} className="operations-overview" aria-label="Operations overview">
    <div className="overview-toolbar">
      <div><strong>Tenant operations</strong><p role="status">{!authenticated ? "Not signed in" : refreshing ? "Refreshing" : health === "current" ? "Current snapshot" : health === "partial" ? "Partial snapshot" : health === "stale" ? "Stale snapshot" : "Snapshot unavailable"} · {data ? `Fetched ${new Date(data.receivedAt).toLocaleString()}` : "No current snapshot"} · polls every minute</p></div>
      <div className="overview-actions"><button type="button" disabled={!authenticated || refreshing} onClick={() => setRevision(value => value + 1)}>Refresh</button><a className="overview-primary" href="#workspace-access">Investigate incident</a></div>
    </div>
    {!authenticated && <p className="overview-warning">Sign in or enter credentials in <a href="#workspace-access">incident access</a>. No tenant data is displayed.</p>}
    {current?.error && <p role="alert" className="overview-warning">Snapshot request unavailable. Refresh to retry.</p>}
    <div className="overview-grid overview-kpis" aria-label="Operations indicators">
      <article className="overview-card overview-red"><h2>Active incidents</h2><strong className="overview-number">{number(queue?.active_incidents)}</strong><p>Tenant queue count</p></article>
      <article className="overview-card overview-green"><h2>Service health</h2><strong className="overview-number">{services ? `${serviceHealthy}/${services.length}` : "—"}</strong><p>{services ? `Within configured thresholds · observation ${freshness}` : "Health inventory not available"}</p></article>
      <article className="overview-card overview-blue"><h2>Investigating</h2><strong className="overview-number">{number(investigating)}</strong><p>Within latest 50 incidents</p></article>
      <article className="overview-card overview-gold"><h2>Pending approvals</h2><strong className="overview-number">{number(queue?.pending_approvals)}</strong><button type="button" disabled={!incidents} onClick={showApprovals}>Find recent pending approvals</button></article>
    </div>
    <div className="overview-grid overview-telemetry">
      <article className="overview-card"><h2>Service latency</h2>{history?.data ? <MetricHistory history={history.data} kind="latency" /> : <p>Recorded latency history unavailable or loading.</p>}<a href="#queue-health">Monitoring evidence</a></article>
      <article className="overview-card"><h2>Error rate</h2>{history?.data ? <MetricHistory history={history.data} kind="error" /> : <p>Recorded error ratio history unavailable or loading.</p>}</article>
      <article className="overview-card"><h2>Service health</h2><p>{monitorNote}. {freshness && `Observation ${freshness}.`}</p><p>{monitoring ? `${monitoring.summary.firing} firing alerts · ${monitoring.summary.breached} breached signals` : "No health measurement"}</p>{monitoring && <dl className="overview-signals"><div><dt>Firing alerts</dt><dd>{number(monitoring.summary.firing)}</dd></div><div><dt>Pending alerts</dt><dd>{number(monitoring.summary.pending)}</dd></div><div><dt>Unmatched alerts</dt><dd>{number(monitoring.summary.unmatched)}</dd></div><div><dt>Breached signals</dt><dd>{number(monitoring.summary.breached)}</dd></div><div><dt>Incomplete signals</dt><dd>{number(monitoring.summary.incomplete)}</dd></div></dl>}{services ? <RegionStatus services={services} /> : <p>No approved regional service inventory available.</p>}</article>
    </div>
    <article className="overview-card">
      <div className="overview-card-heading"><h2>Recorded monitoring history</h2><label>Monitoring window <select disabled={!authenticated} value={historyWindow}
        onChange={event => { const value = monitoringWindows.find(item => item === event.target.value); if (value) setHistoryWindow(value); }}>
        <option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option>
      </select></label></div>
      <p>Approved source: {source}. Stored observations, not continuous measurements; configured metrics appear above.</p>
      {!authenticated ? <p>Sign in to inspect monitoring history.</p> : history?.failed ? <p role="alert">Monitoring history unavailable. Refresh to retry.</p>
        : history?.data ? <><p>Window ended {new Date(history.data.end_at).toLocaleString()}{now - Date.parse(history.data.end_at) > 90000 || Date.parse(history.data.end_at) - now > 30000 ? " · stale or clock mismatch" : ""}.</p><RecordedHistory history={history.data} /></> : <p role="status">Loading recorded history…</p>}
    </article>
    <article className="overview-card"><h2>Configured service inventory</h2>{services ? <><p>Observation {freshness}. Anonymous slots are local to the approved configuration.</p><ServiceInventory services={services} /></> : <p>No configured service projection in the latest observation.</p>}</article>
    <article className="overview-card"><h2>Service SLO and error budget</h2>{services ? <><p>Observation {freshness}.</p><SloSummary services={services} /></> : <p>No recorded SLO projection.</p>}</article>
    <div className="overview-grid overview-middle">
      <article className="overview-card"><div className="overview-card-heading"><h2 ref={resultsRef} tabIndex={-1}>Active incidents</h2><a href="#recent-incidents">View register</a></div>
        <p>Active subset of the latest 50 tenant records; not the full incident inventory.</p>
        <div className="overview-filters"><label>Search recent incidents<input ref={searchRef} disabled={!authenticated} value={query} maxLength={256} onChange={e => setQuery(e.target.value)} placeholder="Target or incident ID" aria-keyshortcuts="Control+k Meta+k" /></label><label>Status<select value={status} onChange={e => setStatus(e.target.value)}>{filters.map(item => <option key={item} value={item}>{item === "ALL" ? "All active" : label(item)}</option>)}</select></label><label>Created within<select value={period} onChange={e => { const value = incidentWindows.find(item => item === e.target.value); if (value) setPeriod(value); }}><option value="all">All recent records</option><option value="1h">Last hour</option><option value="24h">Last 24 hours</option><option value="7d">Last 7 days</option></select></label></div>
        {!rows ? <p>Incident register unavailable or not loaded.</p> : rows.length === 0 ? <p>No matching active records.</p> : <div className="overview-table" tabIndex={0} role="region" aria-label="Active incident results"><table><thead><tr><th scope="col">Target / ID</th><th scope="col">Status</th><th scope="col">Created</th></tr></thead><tbody>{rows.map(item => <tr key={item.id}><td><button className="overview-incident" type="button" onClick={() => { window.location.hash = "incident-snapshot"; chooseIncident(item); }}>{item.target_id}<small>{item.id}</small></button></td><td><span className="overview-status">{label(item.status_projection)}</span></td><td>{new Date(item.created_at).toLocaleString()}</td></tr>)}</tbody></table></div>}
        {activeRecent && <p role="status">{activeRecent.length} active recent records · {rows?.length ?? 0} matching. Time filter applies to creation date, not tenant totals.</p>}
      </article>
      <article className="overview-card"><h2>AI investigation</h2><p>Recorded evidence and assessment, not estimated progress.</p>{authenticated && investigation ? <><strong>{investigation.incident.target_id}</strong><p>{investigation.steps.length} recorded steps · {investigation.probe_budget.used}/{investigation.probe_budget.limit} probes used</p><p>{investigation.steps_truncated ? "Step list truncated" : investigation.latest_assessment ? label(investigation.latest_assessment.outcome) : "No assessment recorded"}</p><a href="#incident-evidence">Inspect evidence and traces</a></> : <p>No selected investigation. Choose an incident to inspect its evidence.</p>}<h3>Operational monitoring</h3><form onSubmit={changeSource} className="overview-source"><label>Approved source ID<input value={draft} maxLength={64} onChange={e => setDraft(e.target.value)} /></label><button disabled={!authenticated || !validSource(draft)} type="submit">Load</button></form>{monitoring && <><p>Observed {new Date(monitoring.observed_at).toLocaleString()} · {freshness}</p><p>{label(monitoring.summary.decision)} · {label(monitoring.summary.status)}</p><p>{monitoring.summary.telemetry_complete ? "Configured telemetry available" : "Partial telemetry"}</p></>}</article>
    </div>
    <div className="overview-grid overview-bottom">
      <article className="overview-card"><h2>SLOs &amp; reliability</h2><p>Configured availability and SLO burn rates are shown in the service sections above.</p>{queue && <dl className="overview-signals"><div><dt>Aged incidents</dt><dd>{number(queue.aged_active_incidents)}</dd></div><div><dt>Aged approvals</dt><dd>{number(queue.aged_pending_approvals)}</dd></div><div><dt>Aged outbox</dt><dd>{number(queue.aged_pending_outbox)}</dd></div><div><dt>Aged effects</dt><dd>{number(queue.aged_unresolved_effects)}</dd></div><div><dt>Unreviewed dead letters</dt><dd>{number(queue.experience_dead_letters_unreviewed)}</dd></div></dl>}<p>{queueWarning ? "Durable backlog requires review." : queue ? "No aged queue warnings reported; not a service health claim." : "Queue snapshot unavailable."}</p><a href="#queue-health">Inspect queue health</a></article>
      <article className="overview-card"><h2>Anomaly detection</h2><strong className="overview-number">—</strong><p>Historical anomaly reports are not published to this API. Breached threshold signals are not anomaly counts.</p></article>
      <article className="overview-card"><h2>Recovery suggestion</h2><p>Simulator plans require evidence and authorized human review. No model confidence percentage is available.</p><a className="overview-primary" href="#incident-snapshot">Review recovery plan</a></article>
      <article className="overview-card"><h2>Top affected targets</h2><p>Active incidents within recent records, not measured impact. Bar scale is the total active recent records.</p>{targets?.length ? <ul className="overview-targets">{targets.map(item => <li key={item.target}><div className="overview-target-label"><span>{item.target}</span><strong>{item.incidents}</strong></div><meter min={0} max={Math.max(1, activeRecent?.length ?? 0)} value={item.incidents} aria-label={`${item.target}: active recent incidents`} /></li>)}</ul> : <p>{targets ? "No active targets in recent records." : "Target data unavailable."}</p>}</article>
    </div>
    <p className="overview-foot">Separate API reads may reflect different instants. Simulator recovery only. No global operational, model-quality, or production-health claim.</p>
  </section>;
}
