import { useEffect, useState } from "react";
import { primaryWorkspaces, workspaces, workspaceLocation, type WorkspaceId } from "./workspacePaths";
import { OverviewFlame, OverviewIcon } from "./overviewArt";

export function useWorkspace() {
  const [hash, setHash] = useState(() => window.location.hash);
  const { workspace, target, incidentId, recovery } = workspaceLocation(hash);
  useEffect(() => {
    const update = () => setHash(window.location.hash);
    window.addEventListener("hashchange", update);
    window.addEventListener("popstate", update);
    update();
    return () => {
      window.removeEventListener("hashchange", update);
      window.removeEventListener("popstate", update);
    };
  }, []);
  useEffect(() => {
    if (!target || (incidentId && workspace !== "incident-evidence")) return;
    const section = document.getElementById(target);
    if (!section || section.closest("[hidden]")) return;
    section.focus({ preventScroll: true });
    if (workspace === target) {
      window.scrollTo({ top: 0 });
      if (section.getBoundingClientRect().top < window.innerHeight) return;
    }
    section.scrollIntoView({ block: "start" });
  }, [target, workspace]);
  return { ...(workspaces.find(item => item.id === workspace) ?? primaryWorkspaces[1]), incidentId, recovery, hash };
}

export function WorkspaceLinks({active,incidentCount,approvalCount}:{
  active:WorkspaceId;incidentCount?:number;approvalCount?:number;
}) {
  return <>{primaryWorkspaces.map(item => {
    const count = item.id === "incident-snapshot" ? incidentCount : item.id === "approvals" ? approvalCount : undefined;
    return <a key={item.id} href={"#"+item.id} aria-current={active===item.id?"location":undefined}>
      <OverviewIcon name={item.icon}/><span>{item.label}</span>
      {typeof count==="number"&&count>0&&<strong className={"ov-nav-count"+(item.id==="approvals"?" ov-nav-count-orange":"")} aria-hidden="true">{count}</strong>}
    </a>;
  })}</>;
}

export function WorkbenchNavigation({ active }: { active: WorkspaceId }) {
  return <aside className="workbench-rail">
    <a className="workbench-brand" href="#operations-overview">
      <span className="workspace-flame" aria-hidden="true"><OverviewFlame/></span>
      <span><strong>OpsBlaze</strong><small>Operations console</small></span>
    </a>
    <nav aria-label="Workbench sections"><WorkspaceLinks active={active}/><a href="#replay-lab"><OverviewIcon name="repeat"/><span>Replay lab</span></a></nav>
    <div className="rail-scope">
      <strong>AI Agent</strong>
      <small>Community Edition</small><small>Simulator recovery only</small>
    </div>
  </aside>;
}
