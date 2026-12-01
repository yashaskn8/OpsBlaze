import { apiFetch } from "./transport.ts";
import type { Incident } from "./api";

export const incidentStates = ["ALL", "ACTIVE", "DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL", "PLAN_DECIDED", "EXECUTING", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED", "VERIFIED", "FAILED", "NEEDS_REVIEW", "CANCELLED"] as const;
export const incidentRanges = ["1h", "24h", "7d", "all"] as const;
export type IncidentState = typeof incidentStates[number];
export type IncidentRange = typeof incidentRanges[number];
const countKeys = ["total", "active", "review_acknowledged", "investigating", "awaiting_approval", "verified_24h"] as const;
const activeStates: readonly string[] = incidentStates.slice(2, 9);
type CountKey = typeof countKeys[number];
export type CommandIncident = Incident & { phase_entered_at: string };
export type CommandRegister = {
  observed_at: string; counts: Record<CountKey, number>; rows: CommandIncident[]; truncated: boolean;
  active_target_groups: { target: string; count: number }[];
};
export type CommandDetail = {
  incident_id: string; status_version: number; observed_at: string;
  events: { id: string; kind: string; created_at: string; projection_version: number }[];
  timeline_partial: boolean; evidence_count: number; evidence_sources: { source: string; count: number }[];
  plan: { action_id: string; status: string; version: number } | null;
};
function obj(v: unknown): v is Record<string, unknown> { return v !== null && typeof v === "object" && !Array.isArray(v); }
function count(v: unknown): number {
  if (typeof v !== "number" || !Number.isSafeInteger(v) || v < 0) throw new Error("Invalid incident count");
  return v;
}
function string(v: unknown, max: number): string {
  if (typeof v !== "string" || !v.length || v.length > max || /[\u0000-\u001f\u007f]/u.test(v)) throw new Error("Invalid incident text");
  return v;
}
function stamp(v: unknown): string {
  if (typeof v !== "string" || !/T.*(?:Z|[+-]\d\d:\d\d)$/u.test(v) || !Number.isFinite(Date.parse(v))) throw new Error("Invalid incident timestamp");
  return v;
}
function uuid(v: unknown): string {
  if (typeof v !== "string" || !/^[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}$/u.test(v)) throw new Error("Invalid incident ID");
  return v;
}
export function parseCommandRegister(v: unknown, status: IncidentState): CommandRegister {
  if (!obj(v) || !obj(v.counts) || !Array.isArray(v.rows) || v.rows.length > 50 || !Array.isArray(v.active_target_groups)
      || v.active_target_groups.length > 8 || typeof v.truncated !== "boolean") throw new Error("Invalid incident register");
  const observed = stamp(v.observed_at);
  const counts = Object.fromEntries(countKeys.map(key => [key, count((v.counts as Record<string, unknown>)[key])])) as Record<CountKey, number>;
  if (counts.active > counts.total || counts.verified_24h > counts.total || counts.review_acknowledged + counts.investigating + counts.awaiting_approval > counts.active) throw new Error("Inconsistent incident counts");
  const seen = new Set<string>();
  const rows = v.rows.map(item => {
    if (!obj(item)) throw new Error("Invalid incident row");
    const id = uuid(item.id), state = string(item.status_projection, 32);
    if (seen.has(id) || !incidentStates.slice(2).some(s => s === state)
        || (status === "ACTIVE" && !activeStates.includes(state)) || (status !== "ALL" && status !== "ACTIVE" && status !== state)) throw new Error("Invalid incident row identity");
    seen.add(id);
    return { id, target_id: string(item.target_id, 256), status_projection: state, status_version: count(item.status_version),
      created_at: stamp(item.created_at), phase_entered_at: stamp(item.phase_entered_at) };
  });
  const targets = new Set<string>();
  const active_target_groups = v.active_target_groups.map(item => {
    if (!obj(item)) throw new Error("Invalid target group");
    const target = string(item.target, 256), n = count(item.count);
    if (!n || targets.has(target)) throw new Error("Invalid target group count");
    targets.add(target);
    return { target, count: n };
  });
  if (active_target_groups.reduce((total, item) => total + item.count, 0) > counts.active) throw new Error("Inconsistent target groups");
  return { observed_at: observed, counts, rows, truncated: v.truncated, active_target_groups };
}
export function parseCommandDetail(v: unknown, selected: string): CommandDetail {
  if (!obj(v) || uuid(v.incident_id) !== selected || !Array.isArray(v.events) || v.events.length > 50
      || !Array.isArray(v.evidence_sources) || v.evidence_sources.length > 8 || typeof v.timeline_partial !== "boolean") throw new Error("Invalid incident detail");
  let last = 0n;
  const events = v.events.map(item => {
    if (!obj(item) || typeof item.id !== "string" || !/^[1-9][0-9]{0,18}$/u.test(item.id)) throw new Error("Invalid incident event");
    const id = BigInt(item.id);
    if (id <= last || id > 9223372036854775807n) throw new Error("Invalid incident event order");
    last = id;
    return { id: item.id, kind: string(item.kind, 32), created_at: stamp(item.created_at), projection_version: count(item.projection_version) };
  });
  const evidence_count = count(v.evidence_count), seen = new Set<string>();
  const evidence_sources = v.evidence_sources.map(item => {
    if (!obj(item)) throw new Error("Invalid evidence source");
    const source = string(item.source, 64), n = count(item.count);
    if (!n || seen.has(source)) throw new Error("Invalid evidence source count");
    seen.add(source);
    return { source, count: n };
  });
  if (evidence_sources.reduce((n, item) => n + item.count, 0) > evidence_count) throw new Error("Inconsistent evidence count");
  let plan: CommandDetail["plan"] = null;
  if (v.plan !== null) {
    if (!obj(v.plan)) throw new Error("Invalid plan metadata");
    plan = { action_id: string(v.plan.action_id, 64), status: string(v.plan.status, 24), version: count(v.plan.version) };
  }
  return { incident_id: selected, status_version: count(v.status_version), observed_at: stamp(v.observed_at),
    events, timeline_partial: v.timeline_partial, evidence_count, evidence_sources, plan };
}
export async function fetchCommandRegister(headers: Record<string,string>, signal: AbortSignal, range: IncidentRange, status: IncidentState, query: string) {
  if (!incidentRanges.includes(range) || !incidentStates.includes(status) || query.length > 256) throw new Error("Invalid incident filters");
  const params = new URLSearchParams({ window: range, status, query, limit: "50" });
  const response = await apiFetch("/v1/operations/incidents?" + params.toString(), { headers, signal });
  if (!response.ok) throw new Error("Incident register unavailable");
  const result = parseCommandRegister(await response.json(), status);
  if (signal.aborted) throw new Error("Incident request cancelled");
  return result;
}
export async function fetchCommandDetail(headers: Record<string,string>, signal: AbortSignal, selected: string) {
  const response = await apiFetch("/v1/operations/incidents/" + uuid(selected), { headers, signal });
  if (!response.ok) throw new Error("Incident detail unavailable");
  const result = parseCommandDetail(await response.json(), selected);
  if (signal.aborted) throw new Error("Incident request cancelled");
  return result;
}
