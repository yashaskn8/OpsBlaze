import { apiFetch } from "./transport.ts";

const decisions = ["REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS", "ABSTAIN"] as const;
const statuses = ["COMPLETED", "FAILED_CLOSED", "TURN_LIMIT"] as const;
const kinds = ["LOCAL_RULE_TRIAGE", "READ_ONLY_OPERATOR_TRIAGE"] as const;
export const dashboardRegions = ["US-East", "US-West", "EU-Central", "AP-South", "Other", "Unknown"] as const;
export type DashboardService = {
  slot: number; region: typeof dashboardRegions[number]; state: "ATTENTION" | "UNKNOWN" | "WITHIN_CONFIGURED_THRESHOLDS";
  firing: number; pending: number;
  p50_ms: number | null; p95_ms: number | null; p99_ms: number | null;
  error_ratio_1h: number | null; availability_7d: number | null;
  requests_per_second: number | null; saturation_ratio: number | null;
  slo_objective: number | null; slo_state: "BREACHED" | "WITHIN_THRESHOLD" | "UNAVAILABLE" | null;
  slo_burn_1h: number | null; slo_burn_6h: number | null;
};
export type MonitoringView = {
  source_id: string;
  snapshot_sha256: string;
  observed_at: string;
  summary: {
    firing: number; pending: number; unmatched: number; breached: number; incomplete: number;
    telemetry_complete: boolean; decision: typeof decisions[number]; status: typeof statuses[number];
    review_kind: typeof kinds[number]; promotion_eligible: false; dashboard?: DashboardService[];
  };
};

export function validSource(source: string): boolean {
  return /^[A-Za-z0-9_.-]{1,64}$/u.test(source);
}

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function parseDashboard(value: unknown, firing: number, pending: number, unmatched: number): DashboardService[] {
  if (!Array.isArray(value) || value.length < 1 || value.length > 8) throw new Error("Invalid dashboard inventory");
  const entries: DashboardService[] = value.map((entry, index) => {
    if (!object(entry) || entry.slot !== index + 1 || !dashboardRegions.some(region => region === entry.region)
        || !["ATTENTION", "UNKNOWN", "WITHIN_CONFIGURED_THRESHOLDS"].some(state => state === entry.state)) {
      throw new Error("Invalid dashboard service");
    }
    for (const key of ["firing", "pending"] as const) {
      const count = entry[key];
      if (typeof count !== "number" || !Number.isInteger(count) || count < 0 || count > 5000) throw new Error("Invalid service alerts");
    }
    function metric(key: string, maximum: number): number | null {
      const n = entry[key];
      if (n === null) return null;
      if (typeof n !== "number" || !Number.isFinite(n) || n < 0 || n > maximum) throw new Error("Invalid dashboard measurement");
      return n;
    }
    const p50 = metric("p50_ms", 1e9), p95 = metric("p95_ms", 1e9), p99 = metric("p99_ms", 1e9);
    const objective = metric("slo_objective", 1);
    const burn1 = metric("slo_burn_1h", Number.MAX_VALUE), burn6 = metric("slo_burn_6h", Number.MAX_VALUE);
    const slo = entry.slo_state;
    const observedLatency = [p50, p95, p99].filter(n => n !== null);
    if (observedLatency.some((n, i) => i > 0 && observedLatency[i - 1] > n)
        || (objective !== null && (objective === 0 || objective === 1))
        || (objective === null ? slo !== null || burn1 !== null || burn6 !== null
          : !["BREACHED", "WITHIN_THRESHOLD", "UNAVAILABLE"].some(state => state === slo))
        || ((entry.firing !== 0 || entry.pending !== 0) && entry.state !== "ATTENTION")) throw new Error("Inconsistent dashboard service");
    return { slot: index + 1, region: entry.region as DashboardService["region"], state: entry.state as DashboardService["state"],
      firing: entry.firing as number, pending: entry.pending as number,
      p50_ms: p50, p95_ms: p95, p99_ms: p99, error_ratio_1h: metric("error_ratio_1h", 1), availability_7d: metric("availability_7d", 1),
      requests_per_second: "requests_per_second" in entry ? metric("requests_per_second", 1e9) : null,
      saturation_ratio: "saturation_ratio" in entry ? metric("saturation_ratio", 1) : null,
      slo_objective: objective, slo_state: slo as DashboardService["slo_state"], slo_burn_1h: burn1, slo_burn_6h: burn6 };
  });
  const f = entries.reduce((total, entry) => total + entry.firing, 0), p = entries.reduce((total, entry) => total + entry.pending, 0);
  if (f > firing || p > pending || f + p + unmatched !== firing + pending) throw new Error("Dashboard totals disagree with monitoring");
  return entries;
}

function timestamp(value: unknown): value is string {
  return typeof value === "string" && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?(?:Z|[+-]\d{2}:\d{2})$/u.test(value)
    && Number.isFinite(Date.parse(value));
}

export function parseMonitoring(value: unknown, source: string): MonitoringView {
  if (!validSource(source) || !object(value) || value.source_id !== source || typeof value.snapshot_sha256 !== "string"
      || !/^[a-f0-9]{64}$/u.test(value.snapshot_sha256) || !timestamp(value.observed_at) || !object(value.summary)) {
    throw new Error("Invalid monitoring observation");
  }
  const s = value.summary;
  for (const [key, max] of [["firing", 5000], ["pending", 5000], ["unmatched", 5000], ["breached", 48], ["incomplete", 48]] as const) {
    const count = s[key];
    if (typeof count !== "number" || !Number.isInteger(count) || count < 0 || count > max) {
      throw new Error("Invalid monitoring counts");
    }
  }
  if (s.telemetry_complete !== (s.incomplete === 0) || s.promotion_eligible !== false
      || !decisions.some(decision => decision === s.decision) || !statuses.some(status => status === s.status)
      || !kinds.some(kind => kind === s.review_kind) || (s.status !== "COMPLETED" && s.decision !== "ABSTAIN")) {
    throw new Error("Invalid monitoring review");
  }
  const firing = s.firing as number, pending = s.pending as number;
  const expected = firing ? decisions[0] : s.breached ? decisions[1] : pending ? decisions[2] : s.incomplete ? decisions[3] : decisions[4];
  if (firing + pending > 5000 || (s.unmatched as number) > firing + pending
      || (s.review_kind === "LOCAL_RULE_TRIAGE" && (s.status !== "COMPLETED" || s.decision !== expected))
      || (s.review_kind === "READ_ONLY_OPERATOR_TRIAGE" && s.status === "COMPLETED"
          && s.decision !== expected && s.decision !== "ABSTAIN")) {
    throw new Error("Inconsistent monitoring summary");
  }
  return { source_id: source, snapshot_sha256: value.snapshot_sha256, observed_at: value.observed_at,
    summary: { firing: s.firing as number, pending: s.pending as number, unmatched: s.unmatched as number,
      breached: s.breached as number, incomplete: s.incomplete as number, telemetry_complete: s.telemetry_complete as boolean,
      decision: s.decision as MonitoringView["summary"]["decision"], status: s.status as MonitoringView["summary"]["status"],
      review_kind: s.review_kind as MonitoringView["summary"]["review_kind"], promotion_eligible: false,
      ...(s.dashboard == null ? {} : { dashboard: parseDashboard(s.dashboard, firing, pending, s.unmatched as number) }) } };
}

export async function fetchMonitoring(source: string, headers: Record<string, string>, signal: AbortSignal): Promise<MonitoringView | null> {
  if (!validSource(source)) throw new Error("Invalid monitoring source ID");
  const response = await apiFetch(`/v1/monitoring/latest?source_id=${encodeURIComponent(source)}`, { headers, signal });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("Monitoring observation unavailable");
  return parseMonitoring(await response.json(), source);
}

export const monitoringWindows = ["1h", "24h", "7d"] as const;
export type MonitoringWindow = typeof monitoringWindows[number];
const duration: Record<MonitoringWindow, number> = { "1h": 3600000, "24h": 86400000, "7d": 604800000 };
export type MonitoringHistory = {
  source_id: string; window: MonitoringWindow; start_at: string; end_at: string;
  observations: MonitoringView[]; truncated: boolean;
};

export function parseMonitoringHistory(value: unknown, source: string, window: MonitoringWindow): MonitoringHistory {
  if (!validSource(source) || !monitoringWindows.includes(window) || !object(value)
      || value.source_id !== source || value.window !== window || !timestamp(value.start_at)
      || !timestamp(value.end_at) || !Array.isArray(value.observations) || value.observations.length > 120
      || typeof value.truncated !== "boolean" || (value.truncated && value.observations.length !== 120)) {
    throw new Error("Invalid monitoring history");
  }
  const start = Date.parse(value.start_at), end = Date.parse(value.end_at);
  if (end - start !== duration[window]) throw new Error("Invalid monitoring history window");
  const seen = new Set<string>();
  let previous = start;
  const observations = value.observations.map(item => {
    const report = parseMonitoring(item, source);
    const at = Date.parse(report.observed_at);
    if (seen.has(report.snapshot_sha256) || at < previous || at > end) throw new Error("Invalid history observation");
    seen.add(report.snapshot_sha256);
    previous = at;
    return report;
  });
  return { source_id: source, window, start_at: value.start_at, end_at: value.end_at,
    observations, truncated: value.truncated };
}

export async function fetchMonitoringHistory(source: string, window: MonitoringWindow, headers: Record<string, string>,
  signal: AbortSignal): Promise<MonitoringHistory> {
  if (!validSource(source) || !monitoringWindows.includes(window)) throw new Error("Invalid monitoring history request");
  const params = new URLSearchParams({ source_id: source, window, limit: "120" });
  const response = await apiFetch("/v1/monitoring/history?" + params.toString(), { headers, signal });
  if (!response.ok) throw new Error("Monitoring history unavailable");
  return parseMonitoringHistory(await response.json(), source, window);
}
