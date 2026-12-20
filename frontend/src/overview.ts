import { apiFetch } from "./transport.ts";
import { fetchMonitoring, type MonitoringView } from "./monitoring.ts";
import type { Incident } from "./api";

const active = new Set(["DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL", "PLAN_DECIDED", "EXECUTING", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED"]);
const states = new Set([...active, "VERIFIED", "FAILED", "NEEDS_REVIEW", "CANCELLED"]);
export const queueKeys = ["active_incidents", "pending_approvals", "pending_outbox", "unresolved_effects", "aged_active_incidents", "aged_pending_approvals", "aged_pending_outbox", "aged_unresolved_effects", "experience_dead_letters_unreviewed"] as const;
export type OverviewQueue = Record<typeof queueKeys[number], number>;
export type OverviewData = { queue: OverviewQueue | null; incidents: Incident[] | null; monitoring: MonitoringView | null; monitoringState: "available" | "empty" | "unavailable"; receivedAt: number };

function record(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}
function count(value: unknown): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0;
}

export function incidentTimestamp(value: string): string {
  // SQLite removes the offset from UTC database timestamps in the local simulator.
  return /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?$/u.test(value) ? value + "Z" : value;
}
export function parseQueue(value: unknown): OverviewQueue {
  if (!record(value)) throw new Error("Invalid queue snapshot");
  const result = {} as OverviewQueue;
  for (const key of queueKeys) {
    const n = value[key];
    if (!count(n)) throw new Error("Invalid queue count");
    result[key] = n;
  }
  // Queue health is assembled by separate reads. Do not assume atomic cross-count invariants.
  return result;
}
export function parseIncidents(value: unknown): Incident[] {
  if (!Array.isArray(value) || value.length > 50) throw new Error("Invalid incident register");
  const seen = new Set<string>();
  return value.map(item => {
    if (!record(item) || typeof item.id !== "string" || !/^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/iu.test(item.id)
      || seen.has(item.id.toLowerCase()) || typeof item.target_id !== "string" || item.target_id.length < 1 || item.target_id.length > 256
      || typeof item.status_projection !== "string" || !states.has(item.status_projection)
      || !count(item.status_version) || typeof item.created_at !== "string" || !Number.isFinite(Date.parse(incidentTimestamp(item.created_at)))) {
      throw new Error("Invalid incident record");
    }
    seen.add(item.id.toLowerCase());
    return { id: item.id, target_id: item.target_id, status_projection: item.status_projection,
      status_version: item.status_version, created_at: incidentTimestamp(item.created_at) };
  });
}
export async function fetchScopedIncident(id: string, headers: Record<string,string>, signal: AbortSignal): Promise<Incident> {
  if (!/^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/u.test(id) || signal.aborted) throw new Error("Invalid incident request");
  const response = await apiFetch("/v1/incidents/" + id, { headers, signal });
  if (!response.ok) throw new Error("Incident unavailable");
  const item = parseIncidents([await response.json()])[0];
  if (signal.aborted || item.id !== id) throw new Error("Incident response mismatch");
  return item;
}
export const incidentWindows = ["all", "1h", "24h", "7d"] as const;
export type IncidentWindow = typeof incidentWindows[number];
const windowMs: Record<Exclude<IncidentWindow, "all">, number> = {
  "1h": 3600000, "24h": 86400000, "7d": 604800000,
};
export function activeIncidents(items: Incident[], query: string, status: string,
  window: IncidentWindow = "all", now = Date.now()): Incident[] {
  const needle = query.trim().toLowerCase();
  return items.filter(item => {
    const created = Date.parse(item.created_at);
    const inWindow = window === "all" || (Number.isFinite(now) && Number.isFinite(created)
      && created <= now && created >= now - windowMs[window]);
    return inWindow && active.has(item.status_projection) && (status === "ALL" || item.status_projection === status)
      && (!needle || item.target_id.toLowerCase().includes(needle) || item.id.toLowerCase().includes(needle));
  });
}
export function snapshotState(data: OverviewData | null | undefined, now: number): "unavailable" | "partial" | "stale" | "current" {
  if (!data || (!data.queue && !data.incidents && !data.monitoring)) return "unavailable";
  const age = now - data.receivedAt;
  if (!Number.isFinite(age) || age < -30000 || age > 90000) return "stale";
  if (!data.queue || !data.incidents || data.monitoringState !== "available" || !data.monitoring) return "partial";
  if (monitoringFreshness(data.monitoring, now) !== "recent") return "stale";
  return "current";
}
export function affectedTargets(items: Incident[]) {
  const counts = new Map<string, number>();
  for (const item of activeIncidents(items, "", "ALL")) counts.set(item.target_id, (counts.get(item.target_id) ?? 0) + 1);
  return [...counts].map(([target, incidents]) => ({ target, incidents }))
    .sort((a, b) => b.incidents - a.incidents || a.target.localeCompare(b.target)).slice(0, 5);
}
export function monitoringFreshness(report: MonitoringView, now: number): "recent" | "stale" | "clock mismatch" {
  const age = now - Date.parse(report.observed_at);
  return !Number.isFinite(age) || age < -30000 ? "clock mismatch" : age > 300000 ? "stale" : "recent";
}
export function currentMonitoring(report: MonitoringView | null | undefined, now: number): MonitoringView | null {
  return report && monitoringFreshness(report, now) === "recent" ? report : null;
}
async function read(path: string, headers: Record<string, string>, signal: AbortSignal): Promise<unknown> {
  const response = await apiFetch(path, { headers, signal });
  if (!response.ok) throw new Error("Overview data unavailable");
  return response.json();
}
export async function loadOverview(headers: Record<string, string>, source: string, signal: AbortSignal): Promise<OverviewData> {
  const [queue, incidents, monitoring] = await Promise.allSettled([
    read("/v1/operations/queues", headers, signal).then(parseQueue),
    read("/v1/incidents", headers, signal).then(parseIncidents),
    fetchMonitoring(source, headers, signal),
  ]);
  if (signal.aborted) throw new Error("Overview request cancelled");
  return { queue: queue.status === "fulfilled" ? queue.value : null,
    incidents: incidents.status === "fulfilled" ? incidents.value : null,
    monitoring: monitoring.status === "fulfilled" ? monitoring.value : null,
    monitoringState: monitoring.status === "rejected" ? "unavailable" : monitoring.value ? "available" : "empty",
    receivedAt: Date.now() };
}
