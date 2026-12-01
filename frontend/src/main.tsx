import { useEffect, useLayoutEffect, useMemo, useRef, useState, type FormEvent } from "react";
import { createRoot } from "react-dom/client";
import "./style.css";
import { apiFetch } from "./transport.ts";
import { fetchMonitoring, validSource, type MonitoringView, type MonitoringWindow } from "./monitoring.ts";
import { evidenceProjectionWarning, replaceLineagePage, type EvidenceProjectionStatus } from "./lineagePages";
import { authManager, oidcConfigError, usingOidc } from "./auth";
import { consumeIncidentStream } from "./incidentStream";
import { InvestigationPanel } from "./InvestigationPanel";
import { useWorkspace, WorkbenchNavigation } from "./WorkbenchNavigation";
import { IncidentRegister } from "./IncidentRegister";
import { OperationsOverview } from "./OperationsOverview";
import { IncidentCommand } from "./IncidentCommand.tsx";
import { MonitoringWorkspace, RunbookCatalog, MemoryWorkspace } from "./WorkspaceFeatures";
import { OverviewLighting } from "./overviewArt";
import { fetchScopedIncident, parseIncidents } from "./overview.ts";
import { incidentHref, type IncidentWorkspace } from "./workspacePaths";
import { StreamDiagnostics } from "./StreamDiagnostics";
import { emptyDiagnostics, type ClientDiagnostics } from "./clientDiagnostics";
import {
  detail, fetchQueueHealth, fetchDeadLetters, fetchEvidencePage,
  fetchInvestigation, fetchLineageRecordDetail, finishReview, handoffIncident,
  type EvidenceItem, type HandoffReasonCode, type Incident, type Investigation,
  type LineageDiagnostics, type LineageRecordDetail, type QueueHealth,
  type ExperienceDeadLetter, type ExperienceDeadLetterPage,
} from "./api";

type AuthIdentity = {
  tenant_id: string;
  actor_id: string;
  roles: string[];
};

type Plan = {
  id: string;
  action_id: string;
  target_id: string;
  status: string;
  version: number;
  plan_digest: string;
  expected_version: number;
  evidence_ids: string[];
};

type Approval = {
  id: string;
  state: "APPROVED" | "REJECTED" | "REVOKED" | "CONSUMED";
  version: number;
  expires_at: string;
  decision: "APPROVE" | "REJECT";
  decided_at: string;
  reviewer: string;
  scope: string;
  reason: string;
};

type PlanDetail = Plan & {
  incident_id: string;
  approval: Approval | null;
  review: {
    state: "DRAFT" | "PENDING" | "EXPIRED" | "INVALIDATED" | Approval["state"];
    pending_since: string | null;
    evaluated_at: string;
  };
  policy_id: string | null;
  policy_version?: string | null;
  postcondition: { healthy: boolean; version: number } | null;
};

type Evidence = EvidenceItem;

type Effect = {
  id: string;
  state: string;
  adapter_id: string;
  observed_version: number | null;
};

type TraceRef = { node_id: string; trace_id: string; span_id: string; collector_verified: false };

type Lineage = {
  projection: "COMPLETE" | "PARTIAL_LINKS";
  evidence_projection?: EvidenceProjectionStatus;
  diagnostics?: LineageDiagnostics;
  trace_spans_available: boolean;
  trace_refs: TraceRef[];
  links_truncated: boolean;
  truncated_sources: string[];
  nodes: { id: string; kind: string; status: string }[];
  edges: { from: string; to: string; relation: string }[];
  missing_refs: { source: string; missing_target: string; relation: string }[];
};

type LineagePage = {
  evidence_projection?: EvidenceProjectionStatus;
  diagnostics?: LineageDiagnostics;
  incident_id: string;
  kind: string;
  nodes: Lineage["nodes"];
  trace_refs: TraceRef[];
  edges: Lineage["edges"];
  missing_refs: Lineage["missing_refs"];
  links_truncated: boolean;
  next_cursor: string | null;
};

type UIEvent = {
  id: number;
  kind: string;
  projection_version: number;
  created_at: string;
};

type UIEventPage = { events: UIEvent[]; last_id: number };

type ReplayFixture = "recoverable-v1" | "false-ack-v1" | "already-healthy-v1";
type ReplayReport = {
  id: string;
  fixture_id: ReplayFixture;
  status: string;
  seed: number;
  measured_ai_comparison: boolean;
  arms: {
    kind: string;
    outcome: string;
    probe_cost: number;
    oracle_passed: boolean;
    virtual_time: number;
  }[];
};

function App() {
  const workspace = useWorkspace();
  const [tenant, setTenant] = useState("demo");
  const [token, setToken] = useState("");
  const [reviewToken, setReviewToken] = useState("");
  const [accessToken, setAccessToken] = useState("");
  const [identity, setIdentity] = useState<AuthIdentity | null>(null);
  const [signInError, setSignInError] = useState("");
  const [authLoading, setAuthLoading] = useState(usingOidc);

  const [target, setTarget] = useState("checkout");
  const [key, setKey] = useState(() => crypto.randomUUID());
  const [selectedIncident, setIncident] = useState<Incident | null>(null);
  const [openIntakeFor, setOpenIntakeFor] = useState<string | null>(null);
  const [selectionScope, setSelectionScope] = useState<object | null>(null);
  const [routeLookup,setRouteLookup]=useState<{scope:object;hash:string;failed:boolean}|null>(null);
  const [routeRetry,setRouteRetry]=useState(0);
  const [reviewSnapshot, setReviewSnapshot] = useState<{
    scope: object; incidentId: string; plan: PlanDetail | null; expiresAt: number | null;
  } | null>(null);
  const [expiredReview, setExpiredReview] = useState<typeof reviewSnapshot>(null);
  const [reviewStale, setReviewStale] = useState(false);
  const reviewStatus = useRef<HTMLParagraphElement>(null);
  const revocationControls = useRef<HTMLDivElement>(null);
  const [decisionReason, setDecisionReason] = useState(
    "Reviewed simulator evidence and expected target version"
  );
  const [revocationReason, setRevocationReason] = useState(
    "Reviewer withdrew permission before simulator dispatch"
  );
  const [evidence, setEvidence] = useState<Evidence[]>([]);
  const [evidenceCursor, setEvidenceCursor] = useState<string | null>(null);
  const [evidencePaging, setEvidencePaging] = useState(false);
  const [effects, setEffects] = useState<Effect[]>([]);
  const [clientDiag, setClientDiag] = useState<ClientDiagnostics>(emptyDiagnostics);
  const [lineage, setLineage] = useState<Lineage | null>(null);
  const [lineagePages, setLineagePages] = useState<{
    incidentId: string; pages: Record<string, LineagePage>;
  }>({ incidentId: "", pages: {} });
  const [selectedRecord, setSelectedRecord] = useState<{
    scope: object; incidentId: string; record: LineageRecordDetail;
  } | null>(null);
  const [recordBusy, setRecordBusy] = useState(false);
  const [recordError, setRecordError] = useState("");
  const recordRequestVersion = useRef(0);
  const [recent, setRecent] = useState<{ scope: object; items: Incident[] } | null>(null);
  const [registerRequest, setRegisterRequest] = useState<{ scope: object; error?: string } | null>(null);
  const [queueHealth, setQueueHealth] = useState<QueueHealth | null>(null);
  const [queueBusy, setQueueBusy] = useState(false);
  const [queueError, setQueueError] = useState("");
  const queueRequestVersion = useRef(0);
  const [monitorSource, setMonitorSource] = useState("monitor");
  const [workspaceSource,setWorkspaceSource]=useState("monitor");
  const [workspaceHistoryWindow,setWorkspaceHistoryWindow]=useState<MonitoringWindow>("1h");
  const [monitorRequest, setMonitorRequest] = useState<{
    scope: object; source: string; state: "loading" | "loaded" | "error"; report?: MonitoringView | null;
  } | null>(null);
  const monitorRequestVersion = useRef(0);
  const [deadLetterPage, setDeadLetterPage] = useState<ExperienceDeadLetterPage | null>(null);
  const [deadLetterBusy, setDeadLetterBusy] = useState(false);
  const [deadLetterError, setDeadLetterError] = useState("");
  const [redriveReason, setRedriveReason] = useState<
    "STORE_RESTORED" | "TRANSIENT_FIX_VERIFIED"
  >("STORE_RESTORED");
  const deadLetterRequestVersion = useRef(0);
  const [events, setEvents] = useState<UIEvent[]>([]);
  const [connection, setConnection] = useState<"SYNCING" | "LIVE" | "STALE">("SYNCING");
  const rolesKey=identity?.roles.slice().sort().join(",");
  const authScope = useMemo(() => ({}), [tenant, token, accessToken, identity?.tenant_id, identity?.actor_id, rolesKey]);
  const incident = selectionScope === authScope && (!workspace.incidentId || workspace.incidentId===selectedIncident?.id) ? selectedIncident : null;
  const authRequests = useRef(new AbortController());
  const incidentRequests = useRef(new AbortController());
  const selectedReview = reviewSnapshot?.scope === authScope && reviewSnapshot.incidentId === incident?.id
    ? reviewSnapshot : null;
  const plan = selectedReview?.plan ?? null;
  const approval = plan?.approval ?? null;
  const reviewState = selectedReview && expiredReview === selectedReview ? "EXPIRED" : plan?.review.state;
  const [investigation, setInvestigation] = useState<{ scope: object; report: Investigation } | null>(null);
  const [replayFixture, setReplayFixture] = useState<ReplayFixture>("recoverable-v1");
  const [replaySeed, setReplaySeed] = useState("42");
  const [replay, setReplay] = useState<ReplayReport | null>(null);
  const [replayError, setReplayError] = useState("");
  const [replayBusy, setReplayBusy] = useState(false);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const [handoffReason, setHandoffReason] = useState<HandoffReasonCode>("OPERATOR_REQUESTED");
  const [handoffInfo, setHandoffInfo] = useState<Investigation["operator_handoff"]>(null);

  const headers = (): Record<string, string> => usingOidc
    ? { Authorization: "Bearer " + accessToken }
    : { "X-Tenant-Id": tenant, "X-OpsBlaze-Token": token };
  const authenticated = usingOidc
    ? Boolean(accessToken && identity)
    : Boolean(token && tenant);
  const overviewHeaders = useMemo(() => headers(), [authScope]);
  const activeInvestigation = authenticated && investigation?.scope === authScope
    && investigation.report.incident.id === incident?.id ? investigation.report : null;
  const activeMonitor = authenticated && monitorRequest && monitorRequest.scope === authScope
    && monitorRequest.source === monitorSource ? monitorRequest : null;
  const canOperate = authenticated && (!usingOidc || Boolean(identity?.roles.includes("operator")));
  const canRedrive = authenticated && usingOidc && Boolean(
    identity?.roles.includes("security_admin")
    && !identity.roles.includes("operator")
    && !identity.roles.includes("reviewer")
  );
  const canReview = authenticated && (usingOidc
    ? Boolean(
        identity?.roles.includes("reviewer")
        && !identity.roles.includes("operator")
        && !identity.roles.includes("security_admin")
      )
    : Boolean(reviewToken));

  useEffect(() => {
    const expiresAt = selectedReview?.expiresAt;
    if (expiresAt == null) return;
    const timer = window.setTimeout(() => {
      if (revocationControls.current?.contains(document.activeElement)) reviewStatus.current?.focus();
      setExpiredReview(selectedReview);
    }, expiresAt - performance.now());
    return () => window.clearTimeout(timer);
  }, [selectedReview]);

  useEffect(() => {
    if (!usingOidc) return;
    if (!authManager) {
      setAuthLoading(false);
      setSignInError(oidcConfigError);
      return;
    }
    let active = true;
    const manager = authManager;
    async function loadOidcSession() {
      try {
        const user = window.location.pathname === "/auth/callback"
          ? await manager.signinRedirectCallback()
          : await manager.getUser();
        if (!active) return;
        if (user && !user.expired && user.access_token) {
          setAccessToken(user.access_token);
        } else {
          setAccessToken("");
          setIdentity(null);
        }
      } catch (cause) {
        if (active) setSignInError(
          cause instanceof Error ? cause.message : "Sign-in failed"
        );
      } finally {
        if (window.location.pathname === "/auth/callback") {
          // Remove the authorization code and state from browser history.
          window.history.replaceState(null, "", "/");
        }
        if (active) setAuthLoading(false);
      }
    }
    void loadOidcSession();
    const expired = () => { setAccessToken(""); setIdentity(null); };
    manager.events.addAccessTokenExpired(expired);
    return () => {
      active = false;
      manager.events.removeAccessTokenExpired(expired);
    };
  }, []);

  useEffect(() => {
    if (!usingOidc || !accessToken) {
      setIdentity(null);
      return;
    }
    const controller = new AbortController();
    async function verifyIdentity() {
      try {
        const response = await apiFetch("/v1/auth/me", {
          headers: { Authorization: "Bearer " + accessToken },
          signal: controller.signal,
        });
        if (!response.ok) throw new Error("Access token rejected by OpsBlaze API");
        const actor = await response.json() as AuthIdentity;
        if (!controller.signal.aborted) {
          setTenant(actor.tenant_id);
          setIdentity(actor);
          setSignInError("");
        }
      } catch (cause) {
        if (!controller.signal.aborted) {
          setIdentity(null);
          setAccessToken("");
          setSignInError(cause instanceof Error ? cause.message : "Identity check failed");
        }
      }
    }
    void verifyIdentity();
    return () => controller.abort();
  }, [accessToken]);

  async function signIn() {
    if (!authManager) return;
    setSignInError("");
    try {
      await authManager.signinRedirect();
    } catch (cause) {
      setSignInError(cause instanceof Error ? cause.message : "Sign-in failed");
    }
  }

  async function signOut() {
    await authManager?.removeUser();
    setAccessToken("");
    setIdentity(null);
  }

  async function admit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const { signal } = incidentRequests.current;
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch("/v1/incidents", {
        method: "POST",
        signal,
        headers: { ...headers(), "Content-Type": "application/json", "Idempotency-Key": key },
        body: JSON.stringify({ target_id: target.trim() })
      });
      const data: unknown = await response.json();
      if (!response.ok) throw new Error(detail(data));
      if (!signal.aborted) openIncidentIn(parseIncidents([data])[0],"incident-snapshot");
    } catch (cause) {
      if (signal.aborted) return;
      setClientDiag(prev => ({ ...prev, clientErrors: prev.clientErrors + 1 }));
      setError(cause instanceof Error ? cause.message : "Request failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function refresh(signal = incidentRequests.current.signal) {
    // Viewer and reviewer roles may inspect authoritative evidence.
    // Only the API grants mutation rights; this is read-only.
    if (!incident || !authenticated || signal.aborted) return;
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch("/v1/incidents/" + incident.id, { headers: headers(), signal });
      const data: unknown = await response.json();
      if (!response.ok) throw new Error(detail(data));
      if (signal.aborted) return;
      acceptIncident(data as Incident);
      const getList = async <T,>(kind: string): Promise<T[]> => {
        const res = await apiFetch("/v1/incidents/" + incident.id + "/" + kind, {
          headers: headers(), signal,
        });
        const body: unknown = await res.json();
        if (!res.ok) throw new Error(detail(body));
        return body as T[];
      };
      const [plans, proofPage, receipts] = await Promise.all([
        getList<Plan>("plans"),
        fetchEvidencePage(incident.id, headers(), null, undefined, signal),
        getList<Effect>("effects")
      ]);
      let preview: PlanDetail | null = null;
      let expiresAt: number | null = null;
      if (plans[0]) {
        const planResponse = await apiFetch("/v1/plans/" + plans[0].id, {
          headers: headers(), signal,
        });
        const receivedAt = performance.now();
        const detailBody: unknown = await planResponse.json();
        if (!planResponse.ok) throw new Error(detail(detailBody));
        preview = detailBody as PlanDetail;
        if (preview.id !== plans[0].id || preview.incident_id !== incident.id) {
          throw new Error("Plan preview did not match the selected incident");
        }
        if (preview.review.state === "APPROVED" && preview.approval) {
          const remaining = Date.parse(preview.approval.expires_at) - Date.parse(preview.review.evaluated_at);
          expiresAt = receivedAt + remaining;
        }
      }
      if (signal.aborted) return;
      setReviewSnapshot({ scope: authScope, incidentId: incident.id, plan: preview, expiresAt });
      setReviewStale(false);
      setEvidence(proofPage.items);
      setEvidenceCursor(proofPage.next_cursor);
      setEffects(receipts);
      const lineageResponse = await apiFetch(
        "/v1/incidents/" + incident.id + "/lineage", { headers: headers(), signal }
      );
      const lineageBody: unknown = await lineageResponse.json();
      if (!lineageResponse.ok) throw new Error(detail(lineageBody));
      if (signal.aborted) return;
      setLineage(lineageBody as Lineage);
      setLineagePages({ incidentId: "", pages: {} });
      setClientDiag(prev => ({ ...prev, lastSnapshotAtMs: Date.now() }));
    } catch (cause) {
      if (signal.aborted) return;
      setClientDiag(prev => ({ ...prev, clientErrors: prev.clientErrors + 1 }));
      setError(cause instanceof Error ? cause.message : "Request failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function loadMoreEvidence() {
    if (!incident || !authenticated || !evidenceCursor || evidencePaging) return;
    const { signal } = incidentRequests.current;
    setEvidencePaging(true);
    setError("");
    try {
      const page = await fetchEvidencePage(incident.id, headers(), evidenceCursor, undefined, signal);
      if (signal.aborted) return;
      setEvidence(previous => {
        const seen = new Set(previous.map(item => item.id));
        const merged = [...previous, ...page.items.filter(item => !seen.has(item.id))];
        return merged.slice(-100);
      });
      setEvidenceCursor(page.next_cursor);
    } catch (cause) {
      if (signal.aborted) return;
      setClientDiag(prev => ({ ...prev, clientErrors: prev.clientErrors + 1 }));
      setError(cause instanceof Error ? cause.message : "Could not load evidence page");
    } finally {
      if (!signal.aborted) setEvidencePaging(false);
    }
  }



  async function loadMoreLineage(kind: string) {
    if (!incident || !authenticated || !lineage || busy) return;
    const previous = lineagePages.incidentId === incident.id
      ? lineagePages.pages[kind] : undefined;
    if (previous && previous.next_cursor === null) return;
    const firstPageLast = lineage.nodes.filter(node => node.kind === kind).at(-1);
    const cursor = previous?.next_cursor ?? firstPageLast?.id.split(":")[1];
    if (!cursor) return;
    const { signal } = incidentRequests.current;
    setBusy(true);
    setError("");
    try {
      const query = new URLSearchParams({ kind, cursor, limit: "50" });
      const response = await apiFetch(
        "/v1/incidents/" + incident.id + "/lineage/records?" + query.toString(),
        { headers: headers(), signal }
      );
      const result: unknown = await response.json();
      if (!response.ok) throw new Error(detail(result));
      if (signal.aborted) return;
      const page = result as LineagePage;
      if (page.incident_id !== incident.id || page.kind !== kind) {
        throw new Error("Lineage page did not match the selected incident");
      }
      setLineagePages(current => replaceLineagePage(current, page));
    } catch (cause) {
      if (signal.aborted) return;
      setError(cause instanceof Error ? cause.message : "Could not load lineage page");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  useLayoutEffect(() => {
    // Clear scoped views before paint without remounting the credential inputs.
    const auth = new AbortController();
    authRequests.current = auth;
    resetIncident(null);
    setRouteLookup(null);
    setWorkspaceSource("monitor");
    setWorkspaceHistoryWindow("1h");
    setMonitorSource("monitor");
    setKey(crypto.randomUUID());
    setRecent(null);
    setRegisterRequest(null);
    setReplay(null);
    setReplayError("");
    setReplayBusy(false);
    queueRequestVersion.current += 1;
    monitorRequestVersion.current += 1;
    setMonitorRequest(null);
    deadLetterRequestVersion.current += 1;
    setQueueHealth(null);
    setQueueError("");
    setQueueBusy(false);
    setDeadLetterPage(null);
    setDeadLetterError("");
    setDeadLetterBusy(false);
    return () => {
      auth.abort();
      incidentRequests.current.abort();
    };
  }, [authScope]);

  async function inspectLineageNode(kind: string, recordId: string) {
    if (!incident || !authenticated || kind === "incident") return;
    const requestVersion = ++recordRequestVersion.current;
    const incidentId = incident.id;
    const scope = authScope;
    setRecordBusy(true);
    setRecordError("");
    try {
      const record = await fetchLineageRecordDetail(incidentId, kind, recordId, headers());
      if (recordRequestVersion.current === requestVersion) {
        setSelectedRecord({ scope, incidentId, record });
      }
    } catch (cause) {
      if (recordRequestVersion.current === requestVersion) {
        setSelectedRecord(null);
        setRecordError(cause instanceof Error ? cause.message : "Could not load record detail");
      }
    } finally {
      if (recordRequestVersion.current === requestVersion) setRecordBusy(false);
    }
  }

  async function loadQueueHealth() {
    if (!authenticated) return;
    const requestVersion = ++queueRequestVersion.current;
    setQueueBusy(true);
    setQueueError("");
    setQueueHealth(null);
    try {
      const data = await fetchQueueHealth(headers());
      if (queueRequestVersion.current === requestVersion) {
        setQueueHealth(data);
      }
    } catch (cause) {
      if (queueRequestVersion.current === requestVersion) {
        setQueueError(
          cause instanceof Error ? cause.message : "Queue health unavailable"
        );
      }
    } finally {
      if (queueRequestVersion.current === requestVersion) setQueueBusy(false);
    }
  }

  async function loadMonitoring() {
    if (!authenticated || !validSource(monitorSource)) return;
    const scope = authScope;
    const source = monitorSource;
    const requestVersion = ++monitorRequestVersion.current;
    setMonitorRequest({ scope, source, state: "loading" });
    try {
      const report = await fetchMonitoring(source, headers(), authRequests.current.signal);
      if (monitorRequestVersion.current === requestVersion) {
        setMonitorRequest({ scope, source, state: "loaded", report });
      }
    } catch {
      if (monitorRequestVersion.current === requestVersion) {
        setMonitorRequest({ scope, source, state: "error" });
      }
    }
  }

  async function loadDeadLetters(more = false) {
    if (!authenticated || deadLetterBusy) return;
    const cursor = more ? deadLetterPage?.next_cursor : 0;
    if (cursor === null || cursor === undefined) return;
    const requestVersion = ++deadLetterRequestVersion.current;
    setDeadLetterBusy(true);
    setDeadLetterError("");
    try {
      const page = await fetchDeadLetters(headers(), cursor);
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterPage(previous => ({
          ...page,
          records: more
            ? [...(previous?.records ?? []), ...page.records]
            : page.records,
        }));
      }
    } catch (cause) {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterError(
          cause instanceof Error ? cause.message : "Dead-letter history unavailable"
        );
      }
    } finally {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterBusy(false);
      }
    }
  }

  async function acknowledgeDeadLetter(record: ExperienceDeadLetter) {
    if (!canOperate || deadLetterBusy || record.reviewed) return;
    const requestVersion = ++deadLetterRequestVersion.current;
    setDeadLetterBusy(true);
    setDeadLetterError("");
    try {
      const response = await apiFetch(
        "/v1/operations/dead-letters/" + record.id + "/acknowledge",
        { method: "POST", headers: {
          ...headers(), "If-Match": String(record.attempts),
        }},
      );
      const result: unknown = await response.json();
      if (!response.ok) throw new Error(detail(result));
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterPage(previous => previous && ({
          ...previous,
          records: previous.records.map(item =>
            item.id === record.id ? { ...item, reviewed: true } : item
          ),
        }));
        setQueueHealth(previous => previous && ({
          ...previous,
          experience_dead_letters_unreviewed: Math.max(
            0, previous.experience_dead_letters_unreviewed - 1
          ),
        }));
      }
    } catch (cause) {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterError(
          cause instanceof Error ? cause.message : "Review acknowledgment failed"
        );
      }
    } finally {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterBusy(false);
      }
    }
  }

  async function redriveDeadLetter(record: ExperienceDeadLetter) {
    if (
      !canRedrive || deadLetterBusy || !record.reviewed
      || record.redriven_to !== null || record.code !== "RETRY_EXHAUSTED"
    ) return;
    const requestVersion = ++deadLetterRequestVersion.current;
    setDeadLetterBusy(true);
    setDeadLetterError("");
    try {
      const response = await apiFetch(
        "/v1/operations/dead-letters/" + record.id + "/redrive",
        { method: "POST", headers: {
          ...headers(), "Content-Type": "application/json",
          "If-Match": String(record.attempts),
        }, body: JSON.stringify({ reason: redriveReason }) },
      );
      const data: unknown = await response.json();
      if (!response.ok) throw new Error(detail(data));
      const submitted = data as {
        id: number; source_id: number; state: string;
      };
      if (submitted.source_id !== record.id || submitted.state !== "PENDING_PROJECTION") {
        throw new Error("Unexpected projection redrive response");
      }
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterPage(previous => previous && ({
          ...previous,
          records: previous.records.map(item =>
            item.id === record.id
              ? { ...item, redriven_to: submitted.id }
              : item,
          ),
        }));
      }
    } catch (cause) {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterError(
          cause instanceof Error ? cause.message : "Redrive request rejected",
        );
      }
    } finally {
      if (deadLetterRequestVersion.current === requestVersion) {
        setDeadLetterBusy(false);
      }
    }
  }

  async function loadRecent() {
    const { signal } = authRequests.current;
    setRegisterRequest({ scope: authScope });
    try {
      const response = await apiFetch("/v1/incidents", { headers: headers(), signal });
      const data: unknown = await response.json();
      if (!response.ok) throw new Error(detail(data));
      if (!signal.aborted) {
        setRecent({ scope: authScope, items: parseIncidents(data) });
        setRegisterRequest(null);
      }
    } catch (cause) {
      if (!signal.aborted) setRegisterRequest({
        scope: authScope, error: cause instanceof Error ? cause.message : "Could not list incidents",
      });
    }
  }

  function acceptIncident(incoming: Incident) {
    setIncident(previous =>
      previous?.id === incoming.id && previous.status_version <= incoming.status_version
        ? incoming : previous
    );
  }

  function chooseIncident(item: Incident) {
    if (incident?.id === item.id) acceptIncident(item);
    else resetIncident(item);
    if (workspace.id === "incident-snapshot") document.getElementById("incident-snapshot")?.focus();
  }

  function openIncidentIn(item:Incident,destination:IncidentWorkspace){
    chooseIncident(item);
    window.location.hash=incidentHref(destination,item.id);
  }

  function resetIncident(item: Incident | null) {
    incidentRequests.current.abort();
    incidentRequests.current = new AbortController();
    recordRequestVersion.current += 1;
    setSelectionScope(item ? authScope : null);
    setIncident(item);
    setOpenIntakeFor(null);
    setReviewSnapshot(null);
    setExpiredReview(null);
    setReviewStale(false);
    setEvidence([]);
    setEvidenceCursor(null);
    setEvidencePaging(false);
    setEffects([]);
    setLineage(null);
    setLineagePages({ incidentId: "", pages: {} });
    setSelectedRecord(null);
    setRecordError("");
    setRecordBusy(false);
    setHandoffInfo(null);
    setInvestigation(null);
    setEvents([]);
    setClientDiag(emptyDiagnostics());
    setConnection("SYNCING");
    setError("");
    setBusy(false);
  }

  useLayoutEffect(()=>{
    const id=workspace.incidentId;
    if(!id||!authenticated||incident?.id===id||window.location.hash!==workspace.hash)return;
    const hash=workspace.hash, controller=new AbortController();
    let disposed=false;
    const timeout=window.setTimeout(()=>controller.abort(),10000);
    resetIncident(null);
    setRouteLookup({scope:authScope,hash,failed:false});
    void fetchScopedIncident(id,overviewHeaders,controller.signal).then(item=>{
      if(!disposed&&!controller.signal.aborted&&window.location.hash===hash){resetIncident(item);setRouteLookup(null);}
    }).catch(()=>{
      if(!disposed&&window.location.hash===hash)setRouteLookup({scope:authScope,hash,failed:true});
    }).finally(()=>window.clearTimeout(timeout));
    return ()=>{disposed=true;controller.abort();window.clearTimeout(timeout);};
  },[workspace.hash,workspace.incidentId,authenticated,authScope,overviewHeaders,incident?.id,routeRetry]);

  useLayoutEffect(() => {
    const selectedId = incident?.id;
    if (!selectedId || !authenticated) return;
    const incidentId = selectedId;

    const controller = new AbortController();
    const auth = headers();
    const url = "/v1/incidents/" + selectedId;
    let cursor = 0;
    let activeStream: AbortController | undefined;
    setConnection("SYNCING");
    setClientDiag(emptyDiagnostics());

    async function refreshSnapshot() {
      const snapshot = await fetchInvestigation(incidentId, auth, controller.signal);
      if (controller.signal.aborted) return;
      setClientDiag(prev => ({ ...prev, lastSnapshotAtMs: Date.now() }));
      const incoming = snapshot.incident;
      acceptIncident(incoming);
      setInvestigation(previous =>
        previous?.scope === authScope && previous.report.incident.id === incoming.id
          && previous.report.incident.status_version > incoming.status_version
          ? previous : { scope: authScope, report: snapshot }
      );
    }

    async function recordEvents(incoming: UIEvent[]) {
      const unseen = incoming.filter(event => event.id > cursor);
      if (unseen.length === 0 || controller.signal.aborted) return;
      // An event cannot advance the cursor until its authoritative snapshot
      // has been fetched; failed fetches must be retried on reconnect.
      await refreshSnapshot();
      if (controller.signal.aborted) return;
      cursor = unseen[unseen.length - 1].id;
      setEvents(previous => [...previous, ...unseen].slice(-20));
    }

    async function resyncAfterGap(response: Response): Promise<boolean> {
      if (response.status !== 410) return false;
      const payload: unknown = await response.json();
      const minimum = (payload as { detail?: { min_after_id?: number } })
        ?.detail?.min_after_id;
      if (!Number.isSafeInteger(minimum) || minimum === undefined || minimum < 0) {
        throw new Error("invalid event retention watermark");
      }
      setClientDiag(prev => ({ ...prev, eventGaps: prev.eventGaps + 1 }));
      setConnection("SYNCING");
      await refreshSnapshot();
      if (controller.signal.aborted) return true;
      cursor = Math.max(cursor, minimum);
      setEvents([]);
      return true;
    }

    async function pollFallback() {
      const response = await apiFetch(url + "/events?after_id=" + cursor, {
        headers: auth, signal: controller.signal
      });
      if (await resyncAfterGap(response)) return;
      const body: unknown = await response.json();
      if (!response.ok) throw new Error(detail(body));
      const page = body as UIEventPage;
      const hasNewEvents = page.events.some(event => event.id > cursor);
      await recordEvents(page.events);
      // An empty event page does not prove the cached incident is current.
      if (!hasNewEvents) await refreshSnapshot();
      if (controller.signal.aborted) return;
      cursor = Math.max(cursor, page.last_id);
      if (navigator.onLine) setConnection("LIVE");
    }

    async function subscribe() {
      while (!controller.signal.aborted) {
        activeStream = new AbortController();
        const streamSignal = AbortSignal.any([controller.signal, activeStream.signal]);
        let closeRecorded = false;
        try {
          const response = await apiFetch(url + "/stream?after_id=" + cursor, {
            headers: { ...auth, "Accept": "text/event-stream" },
            signal: streamSignal
          });
          if (await resyncAfterGap(response)) continue;
          if (!response.ok || !response.body) throw new Error("stream unavailable");
          await consumeIncidentStream(response.body, streamSignal, {
            async onOpen() {
              setConnection("SYNCING");
              await refreshSnapshot();
              if (!streamSignal.aborted && navigator.onLine) setConnection("LIVE");
            },
            async onFrame(lines) {
              const data = lines.find(line => line.startsWith("data: "));
              if (data && lines.includes("event: gap")) {
                const gap = JSON.parse(data.slice(6)) as { min_after_id: number };
                if (!Number.isSafeInteger(gap.min_after_id) || gap.min_after_id < 0) {
                  throw new Error("invalid gap notification");
                }
                setClientDiag(prev => ({ ...prev, eventGaps: prev.eventGaps + 1 }));
                setConnection("SYNCING");
                await refreshSnapshot();
                if (controller.signal.aborted) return;
                cursor = Math.max(cursor, gap.min_after_id);
                setEvents([]);
              } else if (data) {
                const event = JSON.parse(data.slice(6)) as UIEvent;
                if (Number.isSafeInteger(event.id) && event.id > cursor) {
                  await recordEvents([event]);
                }
              }
            },
            onClose() {
              closeRecorded = true;
              setClientDiag(prev => ({ ...prev, disconnects: prev.disconnects + 1 }));
              setConnection("STALE");
            },
          });
        } catch {
          if (controller.signal.aborted) break;
          if (!streamSignal.aborted && navigator.onLine) {
            setClientDiag(prev => ({
              ...prev,
              disconnects: prev.disconnects + (closeRecorded ? 0 : 1),
              clientErrors: prev.clientErrors + 1,
            }));
          }
          setConnection("STALE");
          try {
            if (navigator.onLine) await pollFallback();
          } catch {
            if (controller.signal.aborted) break;
            setClientDiag(prev => ({ ...prev, clientErrors: prev.clientErrors + 1 }));
            setConnection("STALE");
          }
        }
        if (!controller.signal.aborted) {
          // Jitter prevents multiple operator tabs reconnecting in lockstep.
          await new Promise(resolve => window.setTimeout(
            resolve, 1500 + Math.floor(Math.random() * 1500),
          ));
        }
      }
    }

    function markOffline() {
      setConnection("STALE");
      activeStream?.abort();
      setClientDiag(prev => ({ ...prev, disconnects: prev.disconnects + 1 }));
    }

    window.addEventListener("offline", markOffline);
    void subscribe();
    return () => {
      window.removeEventListener("offline", markOffline);
      controller.abort();
    };
  }, [incident?.id, authScope, authenticated]);

  async function decide(action: "cancel" | "acknowledge") {
    if (!incident) return;
    const { signal } = incidentRequests.current;
    setBusy(true);
    setError("");
    try {
      const response = await apiFetch("/v1/incidents/" + incident.id + "/" + action, {
        method: "POST",
        signal,
        headers: { ...headers(), "If-Match": String(incident.status_version) }
      });
      const data: unknown = await response.json();
      if (!response.ok) throw new Error(detail(data));
      if (!signal.aborted) acceptIncident(data as Incident);
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Request failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }


  async function escalateHandoff() {
    if (!incident || !canOperate || connection !== "LIVE") return;
    const { signal } = incidentRequests.current;
    setBusy(true);
    setError("");
    try {
      const result = await handoffIncident(
        incident.id,
        incident.status_version,
        handoffReason,
        `Operator escalation (${handoffReason})`,
        headers(),
        signal,
      );
      if (signal.aborted) return;
      acceptIncident({
        ...incident,
        status_projection: result.status_projection,
        status_version: result.status_version,
      });
      setHandoffInfo({ reason_code: result.reason_code, next_steps: result.next_steps });
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Handoff failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function decidePlan(choice: "APPROVE" | "REJECT") {
    if (!plan || !incident || !canReview || reviewStale || connection !== "LIVE") return;
    if (choice === "APPROVE" && (!plan.policy_id || !plan.postcondition)) return;
    const { signal } = incidentRequests.current;
    reviewStatus.current?.focus();
    setBusy(true);
    setReviewStale(true);
    setError("");
    try {
      const response = await apiFetch("/v1/plans/" + plan.id + "/decisions", {
        method: "POST",
        signal,
        headers: {
          ...headers(),
          "Content-Type": "application/json",
          "If-Match": String(plan.version),
          ...(usingOidc ? {} : { "X-OpsBlaze-Reviewer-Token": reviewToken }),
        },
        body: JSON.stringify({
          decision: choice, reason: decisionReason.trim()
        })
      });
      await finishReview(response, () => refresh(signal));
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Request failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }



  async function revokeApproval() {
    if (!approval || reviewState !== "APPROVED" || !canReview || reviewStale || connection !== "LIVE") return;
    if (revocationReason.trim().length < 8) {
      setError("Revocation reason must be at least 8 characters.");
      return;
    }
    const { signal } = incidentRequests.current;
    reviewStatus.current?.focus();
    setBusy(true);
    setReviewStale(true);
    setError("");
    try {
      const response = await apiFetch(
        "/v1/approvals/" + approval.id + "/revoke", {
          method: "POST",
          signal,
          headers: {
            ...headers(),
            ...(usingOidc ? {} : { "X-OpsBlaze-Reviewer-Token": reviewToken }),
            "If-Match": String(approval.version),
            "Content-Type": "application/json",
          },
          body: JSON.stringify({ reason: revocationReason.trim() })
        }
      );
      await finishReview(response, () => refresh(signal));
    } catch (cause) {
      if (!signal.aborted) setError(cause instanceof Error ? cause.message : "Approval revocation failed");
    } finally {
      if (!signal.aborted) setBusy(false);
    }
  }

  async function runReplay(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const seed = Number(replaySeed);
    if (!Number.isInteger(seed) || seed < 0 || seed > 1000000) {
      setReplayError("Seed must be an integer from 0 to 1,000,000.");
      return;
    }
    const { signal } = authRequests.current;
    setReplayBusy(true);
    setReplayError("");
    setReplay(null);
    try {
      const created = await apiFetch("/v1/experiments", {
        method: "POST",
        signal,
        headers: { ...headers(), "Content-Type": "application/json" },
        body: JSON.stringify({ fixture_id: replayFixture, seed })
      });
      const started: unknown = await created.json();
      if (!created.ok) throw new Error(detail(started));
      const id = (started as { id: string }).id;
      const response = await apiFetch("/v1/experiments/" + id + "/results", {
        headers: headers(), signal,
      });
      const result: unknown = await response.json();
      if (!response.ok) throw new Error(detail(result));
      if (!signal.aborted) setReplay(result as ReplayReport);
    } catch (cause) {
      if (!signal.aborted) setReplayError(cause instanceof Error ? cause.message : "Replay failed");
    } finally {
      if (!signal.aborted) setReplayBusy(false);
    }
  }

  const additionalLineagePages = incident && lineagePages.incidentId === incident.id
    ? Object.values(lineagePages.pages) : [];
  const allLineageEdges = lineage
    ? [...lineage.edges, ...additionalLineagePages.flatMap(page => page.edges)]
    : [];

  const incidentWorkspace = workspace.id === "incident-snapshot";
  const intakeVisible = !incident || openIntakeFor === incident.id;
  const workspaceTenant = usingOidc ? identity?.tenant_id : tenant.trim();
  const identityLabel = usingOidc
    ? identity?.roles.join(", ") || "Sign in required"
    : authenticated ? "Local credentials entered" : "Local access required";
  const registerItems = recent?.scope === authScope ? recent.items : null;
  const activeRegisterRequest = registerRequest?.scope === authScope ? registerRequest : null;
  const registerBusy = Boolean(activeRegisterRequest && !activeRegisterRequest.error);

  if (workspace.id === "operations-overview") {
    return <OperationsOverview scope={authScope} authenticated={authenticated} headers={overviewHeaders}
      chooseIncident={chooseIncident} investigation={activeInvestigation} tenant={workspaceTenant}
      source={workspaceSource} setSource={setWorkspaceSource} historyWindow={workspaceHistoryWindow} setHistoryWindow={setWorkspaceHistoryWindow} />;
  }

  return (
    <div className="workbench workspace-unified">
      <OverviewLighting />
      <a className="skip-link" href="#workspace-content" onClick={event=>{event.preventDefault();document.getElementById("workspace-content")?.focus();}}>Skip to workspace content</a>
      <WorkbenchNavigation active={workspace.id} />
      <main className="workbench-main" id="workspace-content" tabIndex={-1}>
        <header className="workbench-header">
          <span>{workspace.label}</span>
          <div className="workspace-context">
            <span>Tenant <strong>{workspaceTenant || "Not selected"}</strong></span>
            <span>{identityLabel}</span>
          </div>
        </header>
        <div className="workbench-canvas">
          <div className="intro">
            <h1>{workspace.title}</h1>
            <p>{workspace.description}</p>
          </div>
          {!incidentWorkspace && !authenticated && <p className="workspace-notice">
            <a href="#workspace-access">Set up workspace access</a> to load tenant records.
          </p>}
          {workspace.incidentId&&!incident&&<p className="workspace-notice" role="status">{!authenticated?"Sign in through Settings to open this incident.":routeLookup?.scope===authScope&&routeLookup.hash===workspace.hash&&routeLookup.failed?"Incident unavailable or access denied.":"Loading requested incident…"} {authenticated&&routeLookup?.scope===authScope&&routeLookup.hash===workspace.hash&&routeLookup.failed&&<button type="button" onClick={()=>setRouteRetry(n=>n+1)}>Retry</button>} <a href="#settings">Settings</a></p>}
          {incidentWorkspace && <IncidentCommand scope={authScope} authenticated={authenticated} canOperate={canOperate}
            headers={overviewHeaders} selected={incident} investigation={activeInvestigation} chooseIncident={item=>openIncidentIn(item,"incident-snapshot")} linkedIncidentId={workspace.incidentId} workspaceId="incident-snapshot" />}
          {(["investigations","approvals","runbooks","audit-logs"] as const).map(id=>workspace.id===id&&
            <section key={id} id={id} tabIndex={-1} aria-label={workspace.label}>
              {id==="runbooks"&&<RunbookCatalog scope={authScope} authenticated={authenticated} headers={overviewHeaders}/>}
              {id==="approvals"&&<p className="workspace-notice">Select an incident, inspect its recorded plan, then open the existing incident snapshot to make an authorized independent review.</p>}
              {id==="audit-logs"&&<p className="workspace-notice">Incident-scoped retained operational events and coordination revisions; not a complete tenant security audit.</p>}
              <IncidentCommand scope={authScope} authenticated={authenticated} canOperate={canOperate}
                headers={overviewHeaders} selected={incident} investigation={activeInvestigation} chooseIncident={item=>openIncidentIn(item,id)} linkedIncidentId={workspace.incidentId} workspaceId={id}
                initialStatus={id==="investigations"?"INVESTIGATING":id==="approvals"?"AWAITING_APPROVAL":"ALL"}
                initialTab={id==="audit-logs"?"Timeline":id==="approvals"||id==="runbooks"?"Recovery":"Overview"}/>
              {incident&&<div className="workspace-controls"><a href="#incident-snapshot">Open incident and authorized recovery controls</a><a href={incidentHref("incident-evidence",incident.id)}>Open evidence and trace</a></div>}
            </section>)}
          {workspace.id==="services"&&<section id="services" tabIndex={-1}><MonitoringWorkspace mode="services" scope={authScope} authenticated={authenticated} headers={overviewHeaders} source={workspaceSource} setSource={setWorkspaceSource} period={workspaceHistoryWindow} setPeriod={setWorkspaceHistoryWindow}/></section>}
          {workspace.id==="queue-health"&&<MonitoringWorkspace mode="telemetry" scope={authScope} authenticated={authenticated} headers={overviewHeaders} source={workspaceSource} setSource={setWorkspaceSource} period={workspaceHistoryWindow} setPeriod={setWorkspaceHistoryWindow}/>}
          {workspace.id==="experience-review"&&<MemoryWorkspace scope={authScope} authenticated={authenticated} headers={overviewHeaders} chooseIncident={chooseIncident}/>}
          {workspace.id==="settings"&&<section id="settings" tabIndex={-1} className="surface workspace-feature" aria-label="Workspace settings">
            <h2>Session and workspace access</h2><p>Tenant: {workspaceTenant||"Not selected"} · {identityLabel}</p>
            {usingOidc?<><p>Identity and roles are managed by your configured identity provider.</p>
              {authLoading&&<p role="status">Checking sign-in…</p>}{signInError&&<p role="alert">{signInError}</p>}
              {identity?<button className="secondary" type="button" onClick={()=>void signOut()}>Clear browser session</button>:!authLoading&&authManager&&<button type="button" onClick={()=>void signIn()}>Sign in with identity provider</button>}</>
              :<><p>Development credentials stay in this browser session; entering them does not prove server authorization.</p>
                <label>Tenant ID<input autoComplete="off" spellCheck={false} maxLength={64} value={tenant} onChange={e=>setTenant(e.target.value)}/></label>
                <label>Local API token<input type="password" autoComplete="off" value={token} onChange={e=>setToken(e.target.value)}/></label>
                <label>Local reviewer token<input type="password" autoComplete="off" value={reviewToken} onChange={e=>setReviewToken(e.target.value)}/></label>
                <button type="button" className="secondary" onClick={()=>{setToken("");setReviewToken("");}}>Clear local credentials</button></>}
            <p>Simulator recovery only. Production policies, identity provisioning and monitoring source configuration remain administrator-managed outside this screen.</p>
            <div className="workspace-controls"><a href="#services">Service monitoring</a><a href="#queue-health">Telemetry and queues</a><a href="#incident-snapshot">Incident workspace</a></div>
          </section>}
          <div className="layout" hidden={!incidentWorkspace}>
            <section id="workspace-access" tabIndex={-1} className="intake surface" aria-labelledby="intake-title">
              <div className="history-header intake-heading">
                <h2 id="intake-title">New incident</h2>
                {incident && <button type="button" className="secondary"
                  aria-controls="intake-controls" aria-expanded={intakeVisible}
                  onClick={() => setOpenIntakeFor(intakeVisible ? null : incident.id)}>
                  {intakeVisible ? "Hide intake" : "Open intake"}
                </button>}
              </div>
              <div id="intake-controls" hidden={!intakeVisible}>
              <p className="muted">{usingOidc ? "Sign in to access your tenant." : "Enter your local credentials for this session."}</p>
          {usingOidc && <div className="auth-session" aria-live="polite">
            {authLoading && <p>Checking sign-in…</p>}
            {signInError && <p role="alert" className="error">{signInError}</p>}
            {identity ? <>
              <p>Signed in to <strong>{identity.tenant_id}</strong></p>
              <p className="muted">Roles: {identity.roles.join(", ")}</p>
              <p className="muted mono">{identity.actor_id}</p>
              <button className="secondary" type="button" onClick={() => void signOut()}>
                Clear browser session
              </button>
            </> : !authLoading && authManager && <button type="button" className="action-label"
              onClick={() => void signIn()}>Sign in with identity provider</button>}
          </div>}
          <form onSubmit={admit}>
            {!usingOidc && <>
              <label>Tenant ID<input name="tenant" autoComplete="off" spellCheck={false} required maxLength={64} value={tenant} onChange={e => setTenant(e.target.value)} /></label>
              <label>Local API token<input name="operator-credential" type="password" autoComplete="off" required value={token} onChange={e => setToken(e.target.value)} /></label>
              <label>Local reviewer token<input name="reviewer-credential" type="password" autoComplete="off"
                value={reviewToken} onChange={e => setReviewToken(e.target.value)} /></label>
            </>}
            <label>Target ID<input name="target" autoComplete="off" spellCheck={false} required maxLength={256} value={target} onChange={e => setTarget(e.target.value)} /></label>
            <details className="key"><summary>Idempotency key</summary><code>{key}</code></details>
            <div className="actions">
              <button type="submit" disabled={busy || !canOperate}>{busy ? "Working…" : "Admit incident"}</button>
              <button type="button" className="secondary" disabled={busy} onClick={() => { setKey(crypto.randomUUID()); resetIncident(null); }}>New request key</button>
            </div>
          </form>
        </div>
        </section>
        <section id="incident-snapshot" tabIndex={-1} className="surface incident-snapshot" aria-labelledby="incident-snapshot-title">
          <div className="history-header">
            <h2 id="incident-snapshot-title">Incident snapshot</h2>
            {incident && <p role="status" aria-live="polite" aria-atomic="true"
              className={"connection " + connection.toLowerCase()}>
              {connection === "LIVE" ? "Live updates"
                : connection === "STALE" ? "Connection stale. Actions paused"
                : "Synchronizing incident events"}
            </p>}
          </div>
          {error && <p className="error" role="alert">{error}</p>}
          {incident ? <>
            <div className="incident-identity">
              <h3>{incident.target_id}</h3>
              <span className="status" data-state={incident.status_projection}>{incident.status_projection.toLowerCase().replaceAll("_", " ")}</span>
            </div>
            <dl className="incident-facts">
              <dt>Incident ID</dt><dd className="mono">{incident.id}</dd>
              <dt>Version</dt><dd>{incident.status_version}</dd>
              <dt>Created</dt><dd>{new Date(incident.created_at).toLocaleString()}</dd>
            </dl>
            <div className="actions">
              <button type="button" className="secondary" disabled={busy} onClick={() => void refresh()}>Refresh status</button>
              {incident.status_projection === "AWAITING_APPROVAL" && (
                <>
                  {selectedReview && !plan && <button type="button" disabled={busy || reviewStale || !canOperate || connection !== "LIVE"} onClick={() => decide("acknowledge")}>Acknowledge review</button>}
                </>
              )}
              {["DISPATCH_PENDING", "INVESTIGATING", "AWAITING_APPROVAL"].includes(incident.status_projection) && (
                <>
                  <button type="button" className="secondary" disabled={busy || !canOperate || connection !== "LIVE"} onClick={() => decide("cancel")}>Request cancellation</button>
                  <label aria-label="Handoff reason">
                    <select value={handoffReason} onChange={e => setHandoffReason(e.target.value as HandoffReasonCode)}>
                      <option value="OPERATOR_REQUESTED">Operator requested</option>
                      <option value="LOW_CONFIDENCE">Low confidence</option>
                      <option value="STALE_EVIDENCE">Stale evidence</option>
                      <option value="UNRESOLVED_EFFECT">Unresolved effect</option>
                      <option value="POLICY_BOUNDARY">Policy boundary</option>
                    </select>
                  </label>
                  <button type="button" className="secondary" disabled={busy || !canOperate || connection !== "LIVE"} onClick={() => escalateHandoff()}>Escalate handoff</button>
                </>
              )}
            </div>
            {plan && <section className="plan" aria-labelledby="simulator-plan-title">
              <h3 id="simulator-plan-title">Proposed simulator plan</h3>
              <p><strong>{plan.action_id}</strong> for {plan.target_id}</p>
              <p ref={reviewStatus} tabIndex={-1} role="status">Review status: {reviewState}</p>
              <dl className="plan-facts">
                <dt>Plan state</dt><dd>{plan.status.toLowerCase().replaceAll("_", " ")}</dd>
                <dt>Expected target version</dt><dd>{plan.expected_version}</dd>
                <dt>Expected postcondition</dt><dd>{plan.postcondition
                  ? `Simulator target healthy at version ${plan.postcondition.version}` : "Unavailable"}</dd>
                {plan.review.pending_since && <><dt>Pending since</dt>
                  <dd>{new Date(plan.review.pending_since).toLocaleString()}</dd></>}
              </dl>
              {reviewStale && <p role="status" className="muted">Refresh the plan before reviewing it again.</p>}
              <details className="plan-identity">
                <summary>Policy and plan digest</summary>
                <p>{plan.policy_id ? `${plan.policy_id}${plan.policy_version ? ` (${plan.policy_version})` : ""}` : "Policy unavailable"}</p>
                <code>{plan.plan_digest}</code>
              </details>
              {plan.status === "PROPOSED" && incident.status_projection === "AWAITING_APPROVAL" &&
                <label className="review-reason">Review reason
                  <textarea minLength={8} maxLength={256}
                    value={decisionReason}
                    onChange={event => setDecisionReason(event.target.value)}
                    placeholder="What evidence did you review?" />
                </label>}
              {plan.status === "PROPOSED" && incident.status_projection === "AWAITING_APPROVAL" &&
                <div className="actions">
                  <button type="button" disabled={busy || reviewStale || connection !== "LIVE" || !canReview || !plan.policy_id || !plan.postcondition || decisionReason.trim().length < 8} onClick={() => decidePlan("APPROVE")}>Approve simulator plan</button>
                  <button type="button" className="secondary" disabled={busy || reviewStale || connection !== "LIVE" || !canReview || decisionReason.trim().length < 8} onClick={() => decidePlan("REJECT")}>Reject</button>
                </div>
              }
              {approval && <div className="approval-review">
                <h4>Durable reviewer decision</h4>
                <p className="muted">Recorded decision: {approval.decision}, Version {approval.version}</p>
                <p className="muted">Decided: {new Date(approval.decided_at).toLocaleString()}</p>
                <p className="muted">Reviewer ID: {approval.reviewer}</p>
                <p className="muted">Scope: {approval.scope}</p>
                <p className="muted">Expires: {new Date(approval.expires_at).toLocaleString()}</p>
                <p className="muted">Reason: {approval.reason}</p>
                {reviewState === "APPROVED" && <div ref={revocationControls}>
                  <label>Revocation reason
                    <textarea minLength={8} maxLength={256}
                      value={revocationReason}
                      onChange={event => setRevocationReason(event.target.value)}
                    />
                  </label>
                  <button type="button" className="secondary action-label"
                    disabled={busy || reviewStale || connection !== "LIVE" || !canReview || revocationReason.trim().length < 8}
                    onClick={revokeApproval}>
                    Revoke unconsumed approval
                  </button>
                </div>}
              </div>}
            </section>}
            {activeInvestigation && <InvestigationPanel report={activeInvestigation}
              submittedHandoff={incident.status_projection === "NEEDS_REVIEW" ? handoffInfo : null}
              stale={connection !== "LIVE" || activeInvestigation.incident.status_version !== incident.status_version} />}
            {incidentWorkspace && <StreamDiagnostics key={incident.id} diagnostics={clientDiag} />}
            <p className="inline-nav"><a href="#incident-evidence">Open evidence and trace</a></p>
          </> : !error && <div className="empty">
            <strong>No incident selected</strong>
            <p>Admit a simulator incident or open one from the recent register.</p>
          </div>}
        </section>
          <IncidentRegister items={registerItems} incidentId={incident?.id} events={events}
            error={activeRegisterRequest?.error} loading={registerBusy}
            canLoad={authenticated && !busy} loadRecent={loadRecent} chooseIncident={item=>openIncidentIn(item,"incident-snapshot")} />
        </div>
        <section id="incident-evidence" className="surface workspace-sheet" tabIndex={-1}
          aria-labelledby="evidence-workspace-title" hidden={workspace.id !== "incident-evidence"}>
          <div className="history-header">
            <h2 id="evidence-workspace-title">{incident ? incident.target_id : "Selected incident"}</h2>
            <a href="#incident-snapshot">Open incident snapshot</a>
          </div>
          {incident ? <>
            <code className="record-id">{incident.id}</code>
            {error && workspace.id === "incident-evidence" && <p className="error" role="alert">{error}</p>}
            {evidence.length > 0 && <div className="audit">
              <h3>Evidence ({evidence.length})</h3>
              {evidence.map(item => <div className="audit-item" key={item.id}>
                <strong>{item.source}</strong><span>{item.validity}{item.freshness ? `, ${item.freshness}` : ""}</span>
                <code>{item.redacted_excerpt}</code>
              </div>)}
              {evidenceCursor && <button type="button" className="secondary" disabled={evidencePaging}
                onClick={() => void loadMoreEvidence()}>
                {evidencePaging ? "Loading evidence…" : "Load more evidence"}
              </button>}
            </div>}
            {lineage && <div className="audit">
              <h3>Evidence-to-effect trace</h3>
              <p className="muted">{lineage.projection.replaceAll("_", " ")}, {lineage.nodes.length} durable records, {lineage.edges.length} links</p>
              {lineage.diagnostics && <p className="muted">
                Diagnostics: {lineage.diagnostics.missing_edge_count} missing link(s), {lineage.diagnostics.context_loss_count} missing span context(s), projection lag {lineage.diagnostics.projection_lag_seconds ?? "unknown"}s
              </p>}
              {evidenceProjectionWarning([lineage.evidence_projection, ...additionalLineagePages.map(page => page.evidence_projection)]) && <p className="error" role="status">{evidenceProjectionWarning([lineage.evidence_projection, ...additionalLineagePages.map(page => page.evidence_projection)])}</p>}
              {!lineage.trace_spans_available && <p className="muted">Collector delivery is not verified. Durable records remain authoritative; recorded span references are diagnostic only.</p>}
              <details>
                <summary>Recorded span references (incident and outcome records)</summary>
                {[...lineage.trace_refs, ...additionalLineagePages.flatMap(page => page.trace_refs)].length === 0
                  ? <p className="muted">No recorded references in the displayed pages.</p>
                  : [...lineage.trace_refs, ...additionalLineagePages.flatMap(page => page.trace_refs)].map(ref =>
                    <div className="trace-node" key={ref.node_id}>
                      <strong>{ref.node_id}</strong><code>Trace {ref.trace_id}</code><code>Span {ref.span_id}</code>
                    </div>)}
                <p className="muted">Other or missing links are not inferred. A reference does not establish recovery or collector retention.</p>
              </details>
              {lineage.truncated_sources.length > 0 && <>
                <p className="error">Incomplete forensic graph: over 50 records in {lineage.truncated_sources.join(", ")}. Do not treat this view as complete.</p>
                <p className="muted">Only the initial records and the current additional page per kind are retained. Loading the next page replaces the previous additional page.</p>
                {lineage.truncated_sources.map(kind => {
                  const page = lineagePages.incidentId === incident.id
                    ? lineagePages.pages[kind] : undefined;
                  return <button type="button" className="secondary" key={kind}
                    disabled={busy || page?.next_cursor === null}
                    onClick={() => loadMoreLineage(kind)}>
                    {page?.next_cursor === null ? "End of " + kind + " records" : "Next " + kind + " page"}
                  </button>;
                })}
              </>}
              {lineage.links_truncated &&
                <p className="error">The initial graph exceeds the evidence-reference limit. Some links were omitted; this view is incomplete.</p>}
              {lineage.missing_refs.length > 0 &&
                <p className="error">{lineage.missing_refs.length} missing durable link(s). Do not infer the omitted evidence.</p>}
              {additionalLineagePages.some(page => page.links_truncated) &&
                <p className="error">One or more record pages have over 200 references. Some links were intentionally omitted; this is not a complete trace.</p>}
              {additionalLineagePages.some(page => page.missing_refs.length > 0) &&
                <p className="error">Additional record pages contain {additionalLineagePages.reduce((n, page) => n + page.missing_refs.length, 0)} out-of-scope or missing references.</p>}
              <div className="trace-inspector">
              <div>
              <h4>Durable records</h4>
              <div className="trace-records">
                {[...lineage.nodes, ...additionalLineagePages.flatMap(page => page.nodes)].map((node, index) => {
                  const recordId = node.id.split(":")[1];
                  return <div className="trace-node" key={node.id}>
                    <strong>{node.kind}{index >= lineage.nodes.length && " (additional)"}</strong><span>{node.status}</span>
                    <code>{recordId}</code>
                    {node.kind !== "incident" && recordId &&
                      <button type="button" className="secondary" disabled={recordBusy}
                        aria-label={`Inspect ${node.kind} record ${recordId}`}
                        onClick={() => void inspectLineageNode(node.kind, recordId)}>
                        Inspect record
                      </button>}
                    {node.id === "outcome:" + activeInvestigation?.recovery?.latest_outcome_id &&
                      <a href="#investigation-outcome">View latest outcome record</a>}
                  </div>;
                })}
              </div>
              </div>
              <section className="source-inspector" aria-labelledby="source-inspector-title" aria-busy={recordBusy}>
              <h4 id="source-inspector-title">Source record</h4>
              {recordError && <p role="alert" className="error">{recordError}</p>}
              {recordBusy && <p role="status">Loading the source record…</p>}
              {!recordError && !recordBusy && !selectedRecord &&
                <p className="muted">Choose Inspect record to read the authoritative details available for that record.</p>}
              {selectedRecord && selectedRecord.scope === authScope && selectedRecord.incidentId === incident.id &&
                <div className="audit-item" aria-live="polite">
                  <h5>Source record: {selectedRecord.record.id}</h5>
                  <p className="muted">
                    Authority: {selectedRecord.record.authority_kind === "MODEL_OR_INVESTIGATION_CLAIM"
                      ? "Model or investigation claim only: not an independently verified outcome"
                      : selectedRecord.record.authority_kind === "INDEPENDENT_OUTCOME"
                        ? "Independently witnessed outcome"
                        : selectedRecord.record.authority_kind.replaceAll("_", " ")}
                    {", "}Status: {selectedRecord.record.status}
                  </p>
                  {selectedRecord.record.unresolved_or_failed &&
                    <p role="status" className="error">Unresolved, adverse, or non-verified record state: review authoritative details before acting.</p>}
                  <dl>
                    {Object.entries(selectedRecord.record.details).map(([field, value]) => (
                      <div key={field}>
                        <dt>{field.replaceAll("_", " ")}</dt>
                        <dd className="mono">{typeof value === "object" && value !== null ? JSON.stringify(value) : String(value ?? "none")}</dd>
                      </div>
                    ))}
                  </dl>
                </div>}
              </section>
              </div>
              <h3>Causal links ({allLineageEdges.length})</h3>
              {allLineageEdges.length > 80 &&
                <p className="muted">Showing 80 of {allLineageEdges.length} links. Page records remain available above.</p>}
              <div className="trace-records">
                {allLineageEdges.slice(0, 80).map((edge, index) =>
                  <div className="trace-node" key={edge.from + edge.to + edge.relation + index}>
                    <strong>{edge.relation.replaceAll("_", " ")}</strong>
                    <code>{edge.from} → {edge.to}</code>
                  </div>
                )}
              </div>
            </div>}
            {effects.length > 0 && <div className="audit">
              <h3>Effect receipts</h3>
              {effects.map(effect => <div className="audit-item" key={effect.id}>
                <strong>{effect.adapter_id}</strong><span>{effect.state}</span>
                <code>Observed version: {effect.observed_version ?? "unknown"}</code>
              </div>)}
            </div>}
            {!lineage && evidence.length === 0 && effects.length === 0 && !error &&
              <p className="empty">No evidence or effect records loaded for this incident.</p>}
          </> : <div className="empty"><strong>No incident selected</strong><p>Choose an incident to inspect its evidence and causal links.</p></div>}
        </section>
      <section id="queue-health" tabIndex={-1} className="surface workspace-sheet" aria-label="Tenant queue health" hidden={workspace.id !== "queue-health"}>
        <div className="history-header">
          <h2>Queue health</h2>
          <button type="button" className="secondary"
            disabled={!authenticated || queueBusy} onClick={() => void loadQueueHealth()}>
            {queueBusy ? "Checking queues…" : "Refresh queue health"}
          </button>
        </div>
        {!queueHealth && !queueError && <p className="empty">{queueBusy ? "Loading queue health…" : "Refresh queue health to load the latest tenant snapshot."}</p>}
        {queueError && <p role="alert" className="error">{queueError}</p>}
        {queueHealth && <div aria-live="polite">
          <dl className="queue-strip">
            <div><dt>Active incidents</dt><dd>{queueHealth.active_incidents}</dd></div>
            <div><dt>Pending approvals</dt><dd>{queueHealth.pending_approvals}</dd></div>
            <div><dt>Pending outbox intents</dt><dd>{queueHealth.pending_outbox}</dd></div>
            <div><dt>Unresolved effects</dt><dd>{queueHealth.unresolved_effects}</dd></div>
          </dl>
          <p className="muted">Pending approval age p95: {queueHealth.pending_approval_age_p95_seconds}s, Oldest pending approval: {queueHealth.oldest_pending_approval_seconds}s</p>
          <p className="muted">Pending age p95: {queueHealth.pending_age_p95_seconds}s, Oldest pending: {queueHealth.oldest_pending_seconds}s, Oldest active phase: {queueHealth.oldest_active_phase_seconds}s</p>
          <p className="muted">Maximum pending delivery attempts: {queueHealth.max_pending_attempts}, Stuck threshold: {queueHealth.stuck_after_seconds}s</p>
          {queueHealth.experience_dead_letters_unreviewed > 0 &&
            <p role="alert" className="error">
              {queueHealth.experience_dead_letters_unreviewed} experience projection dead letter(s) need operator review. These are excluded from the pending queue.
            </p>}
          {(queueHealth.aged_active_incidents > 0 || queueHealth.aged_pending_approvals > 0 || queueHealth.aged_pending_outbox > 0 || queueHealth.aged_unresolved_effects > 0) &&
            <p role="alert" className="error">
              Backlog requires review: {queueHealth.aged_active_incidents} aged active incidents, {queueHealth.aged_pending_approvals} aged pending approvals, {queueHealth.aged_pending_outbox} aged outbox intents and {queueHealth.aged_unresolved_effects} aged unresolved effects. Inspect receipts and worker health before admitting more work.
            </p>}
        </div>}
        <div>
          <h3>Monitoring intelligence (read-only)</h3>
          <p className="muted">Latest recorded observation; not live health or recovery authorization.</p>
          <label>Monitoring source ID
            <input value={monitorSource} maxLength={64} onChange={event => {
              monitorRequestVersion.current += 1;
              setMonitorSource(event.target.value);
              setMonitorRequest(null);
            }} />
          </label>
          <button type="button" className="secondary"
            disabled={!authenticated || !validSource(monitorSource) || activeMonitor?.state === "loading"}
            onClick={() => void loadMonitoring()}>Load monitoring observation</button>
          <div aria-live="polite">
            {activeMonitor?.state === "loading" && <p>Loading observation…</p>}
            {activeMonitor?.state === "error" && <p role="alert" className="error">Monitoring observation unavailable.</p>}
            {activeMonitor?.state === "loaded" && !activeMonitor.report && <p>No recorded observation for this source.</p>}
            {activeMonitor?.report && <>
              <p>Observed at: {activeMonitor.report.observed_at}</p>
              <p>Review: {activeMonitor.report.summary.decision} ({activeMonitor.report.summary.status})</p>
              <p>Review kind: {activeMonitor.report.summary.review_kind}</p>
              <p>{activeMonitor.report.summary.telemetry_complete ? "Configured telemetry available" : "Partial telemetry — additional evidence required"}</p>
              <dl className="queue-strip">
                <div><dt>Firing alerts</dt><dd>{activeMonitor.report.summary.firing}</dd></div>
                <div><dt>Pending alerts</dt><dd>{activeMonitor.report.summary.pending}</dd></div>
                <div><dt>Breached signals</dt><dd>{activeMonitor.report.summary.breached}</dd></div>
                <div><dt>Incomplete signals</dt><dd>{activeMonitor.report.summary.incomplete}</dd></div>
              </dl>
            </>}
          </div>
        </div>
      </section>
      <section id="experience-review" tabIndex={-1} className="surface workspace-sheet" aria-label="Experience projection dead-letter review" hidden={workspace.id !== "experience-review"}>
        <div className="history-header">
          <h2>Experience projection review</h2>
          <button type="button" className="secondary"
            disabled={!authenticated || deadLetterBusy}
            onClick={() => void loadDeadLetters()}>
            {deadLetterBusy ? "Loading…" : "Load dead letters"}
          </button>
        </div>
        <p className="muted">
          Review and redrive are separate actions. Redrive requires an independent
          security administrator and creates one new local-only projection intent.
          Neither action changes infrastructure or promotes an AI policy.
        </p>
        {canRedrive &&
          <label>
            Redrive remediation reason
            <select value={redriveReason} disabled={deadLetterBusy}
              onChange={event => setRedriveReason(
                event.target.value as "STORE_RESTORED" | "TRANSIENT_FIX_VERIFIED"
              )}>
              <option value="STORE_RESTORED">Storage restored</option>
              <option value="TRANSIENT_FIX_VERIFIED">Transient issue independently verified fixed</option>
            </select>
          </label>}
        {deadLetterError && <p className="error" role="alert">{deadLetterError}</p>}
        {!deadLetterPage && !deadLetterError && <p className="empty">{deadLetterBusy ? "Loading dead letters…" : "Load dead letters to see projections awaiting review."}</p>}
        {deadLetterPage && <div aria-live="polite">
          {deadLetterPage.records.length === 0 &&
            <p className="muted">No experience dead letters for this tenant.</p>}
          {deadLetterPage.records.map(record =>
            <div className="audit-item" key={record.id}>
              <strong>Projection #{record.id}: {record.code.replaceAll("_", " ")}</strong>
              <span>Incident {record.incident_id}, {record.attempts} attempt(s)</span>
              <span>{record.reviewed ? "Reviewed" : "Needs review"}</span>
              {record.redriven_to !== null &&
                <span>Redrive queued as projection #{record.redriven_to}</span>}
              {canOperate && !record.reviewed &&
                <button type="button" className="secondary"
                  aria-label={"Acknowledge review for projection " + record.id}
                  disabled={deadLetterBusy}
                  onClick={() => void acknowledgeDeadLetter(record)}>
                  Acknowledge review
                </button>}
              {canRedrive && record.reviewed &&
                record.code === "RETRY_EXHAUSTED" &&
                record.redriven_to === null &&
                <button type="button" className="secondary"
                  aria-label={"Authorize single redrive for projection " + record.id}
                  disabled={deadLetterBusy}
                  onClick={() => void redriveDeadLetter(record)}>
                  Authorize single redrive
                </button>}
            </div>
          )}
          {deadLetterPage.next_cursor !== null &&
            <button type="button" className="secondary"
              disabled={deadLetterBusy}
              onClick={() => void loadDeadLetters(true)}>
              Load more dead letters
            </button>}
        </div>}
      </section>
      <section id="replay-lab" tabIndex={-1} className="surface workspace-sheet replay-lab" aria-labelledby="replay-lab-title" hidden={workspace.id !== "replay-lab"}>
        <h2 id="replay-lab-title">Isolated replay laboratory</h2>
        <p className="muted">
          Both strategies use the same fixture, virtual-time evidence release, and independent postcondition.
        </p>
        <form className="replay-form" onSubmit={runReplay}>
          <label>Fixture
            <select name="fixture" value={replayFixture} onChange={event => setReplayFixture(event.target.value as ReplayFixture)}>
              <option value="recoverable-v1">Recoverable fault</option>
              <option value="false-ack-v1">False success acknowledgment</option>
              <option value="already-healthy-v1">Healthy target</option>
            </select>
          </label>
          <label>Seed
            <input name="seed" type="number" min="0" max="1000000" step="1"
              value={replaySeed} onChange={event => setReplaySeed(event.target.value)} />
          </label>
          <button type="submit" disabled={!canOperate || replayBusy}>
            {replayBusy ? "Running…" : "Run paired replay"}
          </button>
        </form>
        {replayError && <p role="alert" className="error">{replayError}</p>}
        {replay && <>
          <p className="muted">Experiment {replay.id}, {replay.status}, Seed {replay.seed}</p>
          <div className="table-scroll" tabIndex={0} role="region" aria-label="Paired replay results">
            <table className="comparison-table">
              <caption className="sr-only">Results for each simulator strategy</caption>
              <thead><tr><th scope="col">Strategy</th><th scope="col">Outcome</th><th scope="col">Oracle passed</th><th scope="col">Read probes</th><th scope="col">Virtual time</th></tr></thead>
              <tbody>{replay.arms.map(arm => (
                <tr key={arm.kind}>
                  <th scope="row">{arm.kind.toLowerCase().replaceAll("_", " ")}</th>
                  <td>{arm.outcome}</td><td>{arm.oracle_passed ? "Yes" : "No"}</td>
                  <td>{arm.probe_cost}</td><td>{arm.virtual_time}</td>
                </tr>
              ))}</tbody>
            </table>
          </div>
          {!replay.measured_ai_comparison &&
            <p className="muted">Deterministic baseline only; no production or model performance claim.</p>
          }
        </>}
      </section>
      <footer>Simulator recovery only. Enterprise operations require independent qualification.</footer>
      </div>
      </main>
    </div>
  );
}

createRoot(document.getElementById("root")!).render(<App />);
