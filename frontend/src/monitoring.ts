import { apiFetch } from "./transport.ts";

const decisions = ["REVIEW_FIRING", "REVIEW_METRICS", "REVIEW_PENDING", "INSUFFICIENT_TELEMETRY", "NO_ACTIVE_ALERTS", "ABSTAIN"] as const;
const statuses = ["COMPLETED", "FAILED_CLOSED", "TURN_LIMIT"] as const;
const kinds = ["LOCAL_RULE_TRIAGE", "READ_ONLY_OPERATOR_TRIAGE"] as const;
export type MonitoringView = {
  source_id: string;
  snapshot_sha256: string;
  observed_at: string;
  summary: {
    firing: number; pending: number; unmatched: number; breached: number; incomplete: number;
    telemetry_complete: boolean; decision: typeof decisions[number]; status: typeof statuses[number];
    review_kind: typeof kinds[number]; promotion_eligible: false;
  };
};

export function validSource(source: string): boolean {
  return /^[A-Za-z0-9_.-]{1,64}$/u.test(source);
}

function object(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function parseMonitoring(value: unknown, source: string): MonitoringView {
  if (!object(value) || value.source_id !== source || typeof value.snapshot_sha256 !== "string"
      || !/^[a-f0-9]{64}$/u.test(value.snapshot_sha256) || typeof value.observed_at !== "string"
      || !Number.isFinite(Date.parse(value.observed_at)) || !object(value.summary)) {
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
  return { source_id: source, snapshot_sha256: value.snapshot_sha256, observed_at: value.observed_at,
    summary: { firing: s.firing as number, pending: s.pending as number, unmatched: s.unmatched as number,
      breached: s.breached as number, incomplete: s.incomplete as number, telemetry_complete: s.telemetry_complete as boolean,
      decision: s.decision as MonitoringView["summary"]["decision"], status: s.status as MonitoringView["summary"]["status"],
      review_kind: s.review_kind as MonitoringView["summary"]["review_kind"], promotion_eligible: false } };
}

export async function fetchMonitoring(source: string, headers: Record<string, string>, signal: AbortSignal): Promise<MonitoringView | null> {
  if (!validSource(source)) throw new Error("Invalid monitoring source ID");
  const response = await apiFetch(`/v1/monitoring/latest?source_id=${encodeURIComponent(source)}`, { headers, signal });
  if (response.status === 404) return null;
  if (!response.ok) throw new Error("Monitoring observation unavailable");
  return parseMonitoring(await response.json(), source);
}
