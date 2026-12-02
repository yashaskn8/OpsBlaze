import { apiFetch } from "./transport.ts";
import type { Incident } from "./api";

export const incidentStates = ["ALL", "ACTIVE", "DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL", "PLAN_DECIDED", "EXECUTING", "CANCEL_REQUESTED", "REVIEW_ACKNOWLEDGED", "VERIFIED", "FAILED", "NEEDS_REVIEW", "CANCELLED"] as const;
export const incidentRanges = ["1h", "24h", "7d", "all"] as const;
export type IncidentState = typeof incidentStates[number];
export type IncidentRange = typeof incidentRanges[number];
const countKeys = ["total", "active", "review_acknowledged", "investigating", "acknowledged_active", "awaiting_approval", "verified_24h"] as const;
export const severities = ["ALL","UNSET","SEV1","SEV2","SEV3","SEV4"] as const;
export type SeverityFilter = typeof severities[number];
export type Severity = Exclude<SeverityFilter,"ALL"|"UNSET">;
export type CoordinationEdit = { severity: Severity|null; owner_team: string|null; ack_target_minutes: number|null; resolve_target_minutes: number|null; acknowledge: boolean };
type Target = { due_at: string; state: "MET"|"MISSED"|"CLOSED_UNMET"|"OVERDUE"|"OPEN" };
export type Coordination = Omit<CoordinationEdit,"acknowledge"> & {revision: number; acknowledged_at: string|null; ack_target: Target|null; resolve_target: Target|null};
const activeStates: readonly string[] = incidentStates.slice(2, 9);
type CountKey = typeof countKeys[number];
export type CommandIncident = Incident & { phase_entered_at: string; coordination: Coordination };
export type CommandRegister = {
  observed_at: string; counts: Record<CountKey, number>; rows: CommandIncident[]; truncated: boolean;
  page_cursor: string; next_cursor: string | null;
  active_target_groups: { target: string; count: number }[];
};
export type CommandDetail = {
  incident_id: string; status_version: number; observed_at: string;
  events: { id: string; kind: string; created_at: string; projection_version: number }[];
  timeline_partial: boolean; evidence_count: number; evidence_sources: { source: string; count: number }[];
  evidence_targets: {target:string;count:number}[]; evidence_targets_partial:boolean; trace_ref_count:number;
  plan: { action_id: string; status: string; version: number } | null;
  coordination: Coordination;
  coordination_history: { revision:number; severity:Severity|null; owner_team:string|null; changed_at:string; changed_by:string;
    ack_target_minutes:number|null; resolve_target_minutes:number|null; acknowledged_at:string|null }[];
  coordination_history_partial: boolean;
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
function registerCursor(value: unknown) {
  const token = string(value, 150);
  const pieces = token.split("!");
  if (pieces.length !== 3 || !/^[a-f0-9]{64}$/u.test(pieces[2])) throw new Error("Invalid incident cursor");
  const [snapshot, boundary, digest] = pieces;
  stamp(snapshot);
  if (boundary !== "-") uuid(boundary);
  return { token, snapshot, boundary, digest };
}
function severity(v: unknown): Severity|null {
  if(v===null)return null;
  if(v==="SEV1"||v==="SEV2"||v==="SEV3"||v==="SEV4")return v;
  throw new Error("Invalid severity");
}
function ownerTeam(v: unknown): string|null {
  if(v===null)return null;
  const value=string(v,64);
  if(!/^[A-Za-z0-9][A-Za-z0-9 ._-]*$/u.test(value))throw new Error("Invalid owner team");
  return value;
}
function minutes(v: unknown): number|null {
  if(v===null)return null;
  const n=count(v);
  if(n<1||n>43200)throw new Error("Invalid time target");
  return n;
}
function target(v: unknown): Target|null {
  if(v===null)return null;
  if(!obj(v)||!["MET","MISSED","CLOSED_UNMET","OVERDUE","OPEN"].some(state=>state===v.state))throw new Error("Invalid target state");
  return {due_at:stamp(v.due_at),state:v.state as Target["state"]};
}
export function parseCoordination(v: unknown): Coordination {
  if(!obj(v))throw new Error("Invalid coordination");
  const result={revision:count(v.revision),severity:severity(v.severity),owner_team:ownerTeam(v.owner_team),
    ack_target_minutes:minutes(v.ack_target_minutes),resolve_target_minutes:minutes(v.resolve_target_minutes),
    acknowledged_at:v.acknowledged_at===null?null:stamp(v.acknowledged_at),ack_target:target(v.ack_target),resolve_target:target(v.resolve_target)};
  if(result.revision>1000 || (result.ack_target_minutes===null)!==(result.ack_target===null)
    || (result.resolve_target_minutes===null)!==(result.resolve_target===null)
    || (result.ack_target_minutes!==null&&result.resolve_target_minutes!==null&&result.ack_target_minutes>result.resolve_target_minutes)
    || (result.revision===0&&Object.entries(result).some(([k,value])=>k!=="revision"&&value!==null)))throw new Error("Inconsistent coordination");
  return result;
}
export function parseCommandRegister(v: unknown, status: IncidentState): CommandRegister {
  if (!obj(v) || !obj(v.counts) || !Array.isArray(v.rows) || v.rows.length > 50 || !Array.isArray(v.active_target_groups)
      || v.active_target_groups.length > 8 || typeof v.truncated !== "boolean") throw new Error("Invalid incident register");
  const observed = stamp(v.observed_at);
  const counts = Object.fromEntries(countKeys.map(key => [key, count((v.counts as Record<string, unknown>)[key])])) as Record<CountKey, number>;
  if (counts.active > counts.total || counts.verified_24h > counts.total || counts.acknowledged_active > counts.active || counts.review_acknowledged + counts.investigating + counts.awaiting_approval > counts.active) throw new Error("Inconsistent incident counts");
  const seen = new Set<string>();
  const rows = v.rows.map(item => {
    if (!obj(item)) throw new Error("Invalid incident row");
    const id = uuid(item.id), state = string(item.status_projection, 32);
    if (seen.has(id) || !incidentStates.slice(2).some(s => s === state)
        || (status === "ACTIVE" && !activeStates.includes(state)) || (status !== "ALL" && status !== "ACTIVE" && status !== state)) throw new Error("Invalid incident row identity");
    seen.add(id);
    return { id, target_id: string(item.target_id, 256), status_projection: state, status_version: count(item.status_version),
      created_at: stamp(item.created_at), phase_entered_at: stamp(item.phase_entered_at), coordination:parseCoordination(item.coordination) };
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
  const page = registerCursor(v.page_cursor);
  const next = v.next_cursor === null ? null : registerCursor(v.next_cursor);
  if (Boolean(next) !== v.truncated || Date.parse(page.snapshot) > Date.parse(observed) ||
      (next && (next.boundary !== rows.at(-1)?.id || next.boundary === page.boundary ||
                next.snapshot !== page.snapshot || next.digest !== page.digest))) throw new Error("Inconsistent incident page");
  return { observed_at: observed, counts, rows, truncated: v.truncated, page_cursor: page.token,
    next_cursor: next?.token ?? null, active_target_groups };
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
  if(!Array.isArray(v.evidence_targets)||v.evidence_targets.length>8||typeof v.evidence_targets_partial!=="boolean")throw new Error("Invalid evidence targets");
  const targetNames=new Set<string>();
  const evidence_targets=v.evidence_targets.map(item=>{
    if(!obj(item))throw new Error("Invalid evidence target");
    const name=string(item.target,256), n=count(item.count);
    if(!n||targetNames.has(name))throw new Error("Invalid evidence target count");
    targetNames.add(name);return {target:name,count:n};
  });
  if(evidence_targets.reduce((n,item)=>n+item.count,0)>evidence_count)throw new Error("Inconsistent evidence targets");
  const trace_ref_count=count(v.trace_ref_count);
  let plan: CommandDetail["plan"] = null;
  if (v.plan !== null) {
    if (!obj(v.plan)) throw new Error("Invalid plan metadata");
    plan = { action_id: string(v.plan.action_id, 64), status: string(v.plan.status, 24), version: count(v.plan.version) };
  }
  const coordination=parseCoordination(v.coordination);
  if(!Array.isArray(v.coordination_history)||v.coordination_history.length>20||typeof v.coordination_history_partial!=="boolean")throw new Error("Invalid coordination history");
  let revision=0;
  const coordination_history=v.coordination_history.map(row=>{
    if(!obj(row))throw new Error("Invalid coordination audit row");
    const n=count(row.revision);
    if(n<=revision||n>coordination.revision)throw new Error("Invalid coordination audit order");
    revision=n;
    return {revision:n,severity:severity(row.severity),owner_team:ownerTeam(row.owner_team),changed_at:stamp(row.changed_at),changed_by:string(row.changed_by,48),
      ack_target_minutes:minutes(row.ack_target_minutes),resolve_target_minutes:minutes(row.resolve_target_minutes),
      acknowledged_at:row.acknowledged_at===null?null:stamp(row.acknowledged_at)};
  });
  if(revision!==coordination.revision)throw new Error("Coordination revision mismatch");
  return { incident_id: selected, status_version: count(v.status_version), observed_at: stamp(v.observed_at),
    events, timeline_partial: v.timeline_partial, evidence_count, evidence_sources, evidence_targets,
    evidence_targets_partial:v.evidence_targets_partial,trace_ref_count,plan,coordination,coordination_history,coordination_history_partial:v.coordination_history_partial };
}
export async function fetchCommandRegister(headers: Record<string,string>, signal: AbortSignal, range: IncidentRange,
  status: IncidentState, query: string, severityFilter: SeverityFilter = "ALL", owner = "", cursor?: string) {
  if (!incidentRanges.includes(range) || !incidentStates.includes(status) || query.length > 256 || !severities.includes(severityFilter) || owner.length>64) throw new Error("Invalid incident filters");
  const params = new URLSearchParams({ window: range, status, query, severity:severityFilter, owner, limit: "12" });
  if (cursor !== undefined) params.set("cursor", registerCursor(cursor).token);
  const response = await apiFetch("/v1/operations/incidents?" + params.toString(), { headers, signal });
  if (!response.ok) throw new Error("Incident register unavailable");
  const result = parseCommandRegister(await response.json(), status);
  if (cursor !== undefined && result.page_cursor !== cursor) throw new Error("Incident page cursor changed");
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

export async function saveCoordination(headers:Record<string,string>,signal:AbortSignal,selected:string,revision:number,edit:CoordinationEdit) {
  if(!Number.isSafeInteger(revision)||revision<0||revision>1000)throw new Error("Invalid coordination revision");
  const response=await apiFetch("/v1/operations/incidents/"+uuid(selected)+"/coordination",{
    method:"PUT",headers:{...headers,"Content-Type":"application/json","If-Match":String(revision)},signal,body:JSON.stringify(edit)});
  if(response.status===409)throw new Error("Coordination changed or is closed. Reload before retrying.");
  if(!response.ok)throw new Error("Coordination update unavailable");
  const result=parseCoordination(await response.json());
  if(signal.aborted||result.revision!==revision+1)throw new Error("Coordination response mismatch");
  return result;
}
