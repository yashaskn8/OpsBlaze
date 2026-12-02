import { useState } from "react";
import { dashboardRegions, type DashboardService, type MonitoringHistory } from "./monitoring.ts";

const format = (value: number | null | undefined, suffix = "") => value == null ? "Unavailable" : value.toLocaleString(undefined, { maximumFractionDigits: 4 }) + suffix;
const percent = (value: number | null) => format(value == null ? null : value * 100, "%");
const state = (value: string | null) => value == null ? "Unavailable" : value.toLowerCase().replaceAll("_", " ");
const latencyKeys = ["p50_ms", "p95_ms", "p99_ms"] as const;
const historyMetrics = {
  error: { key: "error_ratio_1h", unit: "%", scale: 100, description: "Configured one-hour error-ratio query, shown as percent." },
  traffic: { key: "requests_per_second", unit: " req/s", scale: 1, description: "Configured request rate in requests per second." },
  saturation: { key: "saturation_ratio", unit: "%", scale: 100, description: "Configured resource saturation ratio, shown as percent." },
} as const;

export function ServiceInventory({ services, selected, onSelect }: {
  services: DashboardService[]; selected?: number; onSelect?: (slot: number) => void;
}) {
  return <div className="overview-table" tabIndex={0} role="region" aria-label="Configured service inventory">
    <table><thead><tr><th scope="col">Service slot</th><th scope="col">Region</th><th scope="col">Evidence status</th><th scope="col">7-day availability</th><th scope="col">Firing / pending</th></tr></thead>
      <tbody>{services.map(item => <tr key={item.slot} data-selected={selected === item.slot || undefined}>
        <td>{onSelect ? <button type="button" className="record-select" aria-pressed={selected === item.slot}
          onClick={() => onSelect(item.slot)}>Service {item.slot}</button> : `Service ${item.slot}`}</td>
        <td>{item.region}</td><td>{state(item.state)}</td><td>{percent(item.availability_7d)}</td><td>{item.firing} / {item.pending}</td></tr>)}</tbody>
    </table></div>;
}

export function RegionStatus({ services }: { services: DashboardService[] }) {
  const regions = dashboardRegions.map(region => {
    const items = services.filter(service => service.region === region);
    return { region, total: items.length, attention: items.filter(item => item.state === "ATTENTION").length,
      unknown: items.filter(item => item.state === "UNKNOWN").length };
  }).filter(item => item.total);
  const positions = [{region:"US-West",x:68,y:65},{region:"US-East",x:112,y:65},{region:"EU-Central",x:189,y:52},{region:"AP-South",x:254,y:89}];
  return <>
    <svg viewBox="0 0 340 145" role="img" aria-label="Schematic region positions; status and service counts in list below" className="overview-region-map">
      <g fill="#34373c" stroke="#656971" strokeWidth=".7">
        <path d="M25 33 45 19 89 19 114 30 130 49 109 72 86 83 70 72 55 60 38 51Z"/>
        <path d="M99 85 120 88 137 103 123 127 108 137 104 116 93 98Z"/>
        <path d="M157 29 178 23 197 29 212 42 195 64 170 65 155 53Z"/>
        <path d="M166 70 196 67 218 82 209 109 187 128 175 110 167 90Z"/>
        <path d="M211 29 242 24 283 29 316 45 307 63 290 76 266 77 251 98 237 85 222 63 200 54Z"/>
        <path d="M273 109 303 104 322 117 312 135 281 132Z"/>
      </g>
      {positions.map(pos => {
        const region = regions.find(item => item.region === pos.region);
        return region ? <g key={pos.region}><circle cx={pos.x} cy={pos.y} r="7" fill={region.attention ? "#ff9b57" : region.unknown ? "#b9a1ff" : "#75d5a0"} stroke="#111" strokeWidth="2"/><title>{pos.region}: {region.total} configured services</title></g> : null;
      })}
    </svg>
    <ul className="overview-targets">{regions.map(region => <li key={region.region}><strong>{region.region}</strong><span>{region.total} configured · {region.attention} attention · {region.unknown} unknown</span></li>)}</ul>
    <p>Configured regions only; not global uptime or independent regional availability.</p>
  </>;
}

export function SloSummary({ services }: { services: DashboardService[] }) {
  const configured = services.filter(item => item.slo_objective !== null);
  return configured.length ? <div className="overview-table" tabIndex={0} role="region" aria-label="Service SLO and burn rates">
    <table><thead><tr><th scope="col">Service</th><th scope="col">Objective</th><th scope="col">Allowed error ratio</th><th scope="col">1h burn</th><th scope="col">6h burn</th><th scope="col">Status</th></tr></thead>
    <tbody>{configured.map(item => <tr key={item.slot}><td>Service {item.slot}</td><td>{percent(item.slo_objective)}</td><td>{percent(item.slo_objective == null ? null : 1 - item.slo_objective)}</td><td>{format(item.slo_burn_1h,"×")}</td><td>{format(item.slo_burn_6h,"×")}</td><td>{state(item.slo_state)}</td></tr>)}</tbody></table>
    <p>30-day objective; burn is measured over configured windows, not remaining 30-day budget.</p></div> : <p>No SLO objective configured for these services.</p>;
}

export function MetricHistory({ history, kind, serviceSlot }: { history: MonitoringHistory; kind: "latency" | keyof typeof historyMetrics; serviceSlot?: number }) {
  const [selected, setSelected] = useState(1);
  const [percentile, setPercentile] = useState<typeof latencyKeys[number]>("p95_ms");
  const available = [...new Set(history.observations.flatMap(item => (item.summary.dashboard ?? []).map(service => service.slot)))].sort((a,b)=>a-b);
  if (!available.length) return <p>No configured measurements in this observation window.</p>;
  const slot = serviceSlot ?? (available.includes(selected) ? selected : available[0]);
  const definition = kind === "latency" ? { key: percentile, unit: " ms", scale: 1, description: "Configured percentile queries in milliseconds." } : historyMetrics[kind];
  const values = history.observations.map(item => {
    const value = item.summary.dashboard?.find(service => service.slot === slot)?.[definition.key] ?? null;
    return { id: item.snapshot_sha256, at: item.observed_at, value: value === null ? null : value * definition.scale };
  });
  const points = values.filter((point): point is {id:string; at:string; value:number} => point.value !== null);
  const start = Date.parse(history.start_at), end = Date.parse(history.end_at);
  const max = kind === "error" ? Math.max(.001,...points.map(point=>point.value)) : Math.max(1,...points.map(point=>point.value));
  const unit = definition.unit;
  return <>
    <div className="overview-filters">{serviceSlot === undefined && <label>Service slot<select value={slot} onChange={e=>setSelected(Number(e.target.value))}>
      {available.map(id=><option key={id} value={id}>Service {id}</option>)}</select></label>}
      {kind === "latency" && <label>Percentile<select value={percentile} onChange={e=>{const key=latencyKeys.find(item=>item===e.target.value);if(key)setPercentile(key);}}>
        {latencyKeys.map(key=><option key={key} value={key}>{key.replace("_ms","")}</option>)}</select></label>}</div>
    {points.length ? <><strong className="overview-number">{format(values.at(-1)?.value,unit)}</strong>
      <svg viewBox="0 0 320 120" role="img" aria-label="Recorded measurements by observation time; values in table below" className="overview-region-map">
        <path d="M 52 12 V 96 H 310" fill="none" stroke="#858890" strokeWidth="1"/>
        <text x="48" y="15" textAnchor="end" fill="currentColor" fontSize="9">{format(max)}</text>
        <text x="48" y="98" textAnchor="end" fill="currentColor" fontSize="9">0</text>
        {points.map(point=><circle key={point.id} cx={52+(Date.parse(point.at)-start)/(end-start)*258}
          cy={96-point.value/max*84} r="3" fill={kind==="latency"?"#ff9b57":"#b9a1ff"}><title>{new Date(point.at).toLocaleString()}: {format(point.value,unit)}</title></circle>)}
      </svg><div className="overview-history-axis"><span>{new Date(start).toLocaleString()}</span><span>{new Date(end).toLocaleString()}</span></div>
      <details><summary>Recorded values</summary><div className="overview-table" tabIndex={0} role="region" aria-label="Metric observations"><table><thead><tr><th scope="col">Time</th><th scope="col">Value</th></tr></thead><tbody>{values.map(point=><tr key={point.id}><td>{new Date(point.at).toLocaleString()}</td><td>{format(point.value,unit)}</td></tr>)}</tbody></table></div></details>
    </> : <p>No measurement recorded for this service and metric.</p>}
    <p>{points.length} measured / {values.length} observations · no interpolation or zero fill{history.truncated ? " · latest 120 observations only" : ""}.</p>
    <p>{definition.description}</p>
  </>;
}
