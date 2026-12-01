export const primaryWorkspaces = [
  {id:"operations-overview",label:"Overview",title:"Operations Overview",description:"Tenant-scoped operational intelligence.",icon:"home"},
  {id:"incident-snapshot",label:"Incidents",title:"Incident operations",description:"Admit incidents, coordinate investigations and review recovery.",icon:"pulse"},
  {id:"investigations",label:"Investigations",title:"Investigations",description:"Inspect recorded hypotheses, evidence and investigation progress.",icon:"layers"},
  {id:"services",label:"Services",title:"Services",description:"Configured inventory, observed health and reliability.",icon:"apps"},
  {id:"queue-health",label:"Telemetry",title:"Telemetry",description:"Recorded metrics, monitoring observations and queue health.",icon:"chart"},
  {id:"approvals",label:"Approvals",title:"Approvals",description:"Discover incidents awaiting independent recovery review.",icon:"shield"},
  {id:"runbooks",label:"Runbooks",title:"Runbooks",description:"Review bounded simulator plans and the approved diagnostic tool catalog.",icon:"files"},
  {id:"incident-evidence",label:"Trace Explorer",title:"Trace Explorer",description:"Follow the selected incident from evidence to durable effects.",icon:"trace"},
  {id:"experience-review",label:"Operational Memory",title:"Operational Memory",description:"Inspect retained redacted experiences and projection failures.",icon:"memory"},
  {id:"audit-logs",label:"Audit Logs",title:"Audit Logs",description:"Inspect retained incident events and coordination revisions.",icon:"files"},
  {id:"settings",label:"Settings",title:"Settings",description:"Inspect session identity and configure workspace access.",icon:"person"},
] as const;
const replay = {id:"replay-lab",label:"Replay lab",title:"Replay lab",description:"Compare deterministic strategies on the same simulator fixture.",icon:"repeat"} as const;
export const workspaces = [...primaryWorkspaces,replay] as const;
export type WorkspaceId = typeof workspaces[number]["id"];

export const incidentWorkspaces = ["operations-overview","incident-snapshot","investigations","approvals","runbooks","audit-logs","incident-evidence"] as const;
export type IncidentWorkspace = typeof incidentWorkspaces[number];
const uuid = /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/u;
export function incidentHref(workspace: IncidentWorkspace, id: string, recovery = false): string {
  if (!incidentWorkspaces.includes(workspace) || !uuid.test(id)) throw new Error("Invalid incident destination");
  return "#" + workspace + "/" + id + (recovery ? "/recovery" : "");
}
export type WorkspaceLocation = { workspace: WorkspaceId; target: string | null; incidentId?: string; recovery?: boolean };
export function workspaceLocation(hash: string): WorkspaceLocation {
  const target = hash.slice(1);
  const parts = target.split("/");
  if (parts.length === 2 || (parts.length === 3 && parts[2] === "recovery")) {
    const workspace = incidentWorkspaces.find(id => id === parts[0]);
    if (workspace && uuid.test(parts[1])) return {
      workspace, target: workspace, incidentId: parts[1], ...(parts.length === 3 ? { recovery: true } : {}),
    };
  }
  const found = workspaces.find(item => item.id === target);
  if (found) return { workspace: found.id, target: found.id };
  if (["workspace-access", "recent-incidents", "investigation-outcome", "incident-attention"].includes(target)) {
    return { workspace: "incident-snapshot", target };
  }
  return { workspace: "incident-snapshot", target: null };
}
