import { useEffect, useState } from "react";
import {
  fetchOmegaXAgents,
  fetchOmegaXStatus,
  toggleTenantSuspension,
  type OmegaXAgentRegistry,
  type OmegaXInvestigationResponse,
  type OmegaXStatusResponse,
  submitOmegaXInvestigation,
} from "./securityApi.ts";

type Props = {
  scope: object;
  authenticated: boolean;
  canOperate: boolean;
  headers: Record<string, string>;
};

type SectionTab = "overview" | "agents" | "collaboration" | "recommendations" | "governance";

export function DefensiveWorkbench({ scope, authenticated, canOperate, headers }: Props) {
  const [tab, setTab] = useState<SectionTab>("overview");
  const [registry, setRegistry] = useState<OmegaXAgentRegistry | null>(null);
  const [status, setStatus] = useState<OmegaXStatusResponse | null>(null);
  const [liveRun, setLiveRun] = useState<OmegaXInvestigationResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [revision, setRevision] = useState(0);

  useEffect(() => {
    if (!authenticated) {
      setRegistry(null);
      setStatus(null);
      setLiveRun(null);
      setError("");
      return;
    }
    const controller = new AbortController();
    const timer = window.setTimeout(() => controller.abort(), 10000);
    setLoading(true);
    setError("");
    Promise.all([
      fetchOmegaXAgents(headers, controller.signal),
      fetchOmegaXStatus(headers, controller.signal),
    ])
      .then(([reg, st]) => {
        if (!controller.signal.aborted) {
          setRegistry(reg);
          setStatus(st);
        }
      })
      .catch(() => {
        if (!controller.signal.aborted) {
          setError("Defensive control-plane status unavailable.");
        }
      })
      .finally(() => {
        window.clearTimeout(timer);
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => {
      window.clearTimeout(timer);
      controller.abort();
    };
  }, [scope, authenticated, headers, revision]);

  async function handleSuspension(nextSuspended: boolean) {
    if (!authenticated || !canOperate || busy) return;
    const controller = new AbortController();
    setBusy(true);
    setError("");
    try {
      await toggleTenantSuspension(
        headers,
        nextSuspended,
        nextSuspended ? "operator_emergency_suspension" : "operator_resumed_operations",
        controller.signal,
      );
      setRevision((n) => n + 1);
    } catch {
      setError("Failed to update durable investigation suspension.");
    } finally {
      setBusy(false);
    }
  }

  async function handleLiveDiagnosticRun() {
    if (!authenticated || !canOperate || busy || !status) return;
    const controller = new AbortController();
    setBusy(true);
    setError("");
    const now = new Date();
    const aligned = new Date(Math.floor(now.getTime() / 300000) * 300000);
    const obs = new Date(aligned.getTime() - 30000).toISOString();
    try {
      const result = await submitOmegaXInvestigation(
        headers,
        {
          as_of: aligned.toISOString(),
          freshness_report: { checked: true, missing_or_stale_sources: [] },
          events: [
            {
              version: 2,
              tenant: status.tenant_id,
              source: "workbench-health-check",
              event_id: `wb-ev-${aligned.getTime()}`,
              asset: "api-gateway",
              kind: "metric",
              observed: obs,
              action: "recovery",
              outcome: "success",
              latency_ms: 28.0,
            },
          ],
        },
        controller.signal,
      );
      setLiveRun(result);
      setTab("agents");
    } catch {
      setError("Live multi-agent diagnostic investigation could not complete.");
    } finally {
      setBusy(false);
    }
  }

  const blockerEntries = Object.entries(status?.production_blockers ?? {});
  const agentExecRows = Object.values(liveRun?.execution_accounting.per_agent ?? {});

  return (
    <section className="surface workspace-feature" aria-label="TITAN OMEGA X Defensive Operations Workbench">
      <div className="history-header">
        <h2>Defensive intelligence control plane</h2>
        <div className="workspace-controls">
          <button
            type="button"
            className="secondary"
            disabled={!authenticated || loading}
            onClick={() => setRevision((n) => n + 1)}
          >
            {loading ? "Refreshing…" : "Refresh state"}
          </button>
          {authenticated && canOperate && status && (
            <>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => void handleLiveDiagnosticRun()}
              >
                {busy ? "Running…" : "Run 19-agent check"}
              </button>
              <button
                type="button"
                className="secondary"
                disabled={busy}
                onClick={() => void handleSuspension(!status.suspension.tenant_suspended)}
              >
                {status.suspension.tenant_suspended ? "Resume tenant durable investigations" : "Suspend tenant durable investigations"}
              </button>
            </>
          )}
        </div>
      </div>

      {!authenticated ? (
        <p>Sign in to inspect the live 20-component defensive control plane, execution accounting, and production blockers.</p>
      ) : (
        <>
          {error && (
            <p role="alert" className="error">
              {error}
            </p>
          )}
          <div className="workspace-controls" role="tablist" aria-label="Defensive workbench sections">
            {(
              [
                ["overview", "Status & timeline"],
                ["agents", "Agents (20)"],
                ["collaboration", "Graph & hypotheses"],
                ["recommendations", "Impact & response"],
                ["governance", "Benchmarks & blockers"],
              ] as const
            ).map(([id, label]) => (
              <button
                key={id}
                type="button"
                role="tab"
                className="ov-control"
                aria-selected={tab === id}
                data-selected={tab === id}
                onClick={() => setTab(id)}
              >
                {label}
              </button>
            ))}
          </div>

          {status && (
            <dl className="record-facts">
              <div>
                <dt>Runtime responsibilities</dt>
                <dd>
                  {status.total_runtime_responsibilities} ({status.analytical_agent_count} read-only + 1 isolated executor)
                </dd>
              </div>
              <div>
                <dt>Durable investigation admission</dt>
                <dd>
                  {status.database_status !== "connected"
                    ? "Unknown (database unavailable)"
                    : status.suspension.global_suspended
                      ? "Globally suspended"
                      : status.suspension.tenant_suspended
                        ? "Tenant suspended"
                        : "Not suspended"}
                </dd>
                <dd>Read-only diagnostic checks and isolated sandbox controls are separate from this durable admission setting.</dd>
              </div>
              <div>
                <dt>Real-world mutations</dt>
                <dd>Disabled (effect_authorized = false)</dd>
              </div>
              <div>
                <dt>Model promotion</dt>
                <dd>Blocked (promotion_eligible = false)</dd>
              </div>
            </dl>
          )}

          {tab === "overview" && (
            <div>
              <h3>Live durable investigations</h3>
              {status && status.recent_durable_investigations.length > 0 ? (
                <div className="overview-table" role="region" aria-label="Durable defensive investigations" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">Investigation</th>
                        <th scope="col">Status</th>
                        <th scope="col">Executed agents</th>
                        <th scope="col">Verdict</th>
                        <th scope="col">Audit head</th>
                      </tr>
                    </thead>
                    <tbody>
                      {status.recent_durable_investigations.map((item) => (
                        <tr key={item.investigation_id}>
                          <td>{item.idempotency_key}</td>
                          <td>{item.status}</td>
                          <td>{item.agents_invoked}</td>
                          <td>{item.verdict}</td>
                          <td>
                            <code>{item.audit_head_hash.slice(0, 12)}</code>
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p>No persisted defensive investigations recorded yet for this tenant.</p>
              )}

              {liveRun && (
                <div>
                  <h3>Latest execution summary</h3>
                  <dl className="record-facts">
                    <div>
                      <dt>Investigation ID</dt>
                      <dd>{liveRun.investigation_id}</dd>
                    </div>
                    <div>
                      <dt>Actual agents executed</dt>
                      <dd>
                        {liveRun.execution_accounting.actually_executed_count} / {liveRun.execution_accounting.total_scheduled}
                      </dd>
                    </div>
                    <div>
                      <dt>Freshness</dt>
                      <dd>{liveRun.telemetry_integrity.freshness_status}</dd>
                    </div>
                    <div>
                      <dt>Uncertainty</dt>
                      <dd>
                        {liveRun.abstention.uncertainty_level} ({liveRun.abstention.reason})
                      </dd>
                    </div>
                    <div>
                      <dt>Independent verification</dt>
                      <dd>
                        {liveRun.independent_verification.verdict} · audit chain{" "}
                        {liveRun.independent_verification.audit_chain_valid ? "valid" : "invalid"}
                      </dd>
                    </div>
                  </dl>
                </div>
              )}
            </div>
          )}

          {tab === "agents" && (
            <div>
              <h3>Registered 20 defensive responsibilities & actual execution status</h3>
              {registry && (
                <div className="overview-table" role="region" aria-label="Defensive agent contracts" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">#</th>
                        <th scope="col">Role</th>
                        <th scope="col">Domain</th>
                        <th scope="col">Mutation authority</th>
                        <th scope="col">Latest run status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {registry.analytical_agents.map((a) => {
                        const exec = liveRun?.execution_accounting.per_agent[a.role_id];
                        return (
                          <tr key={a.role_id}>
                            <td>{a.agent_number}</td>
                            <td>{a.name}</td>
                            <td>{a.domain}</td>
                            <td>Read-only</td>
                            <td>{exec ? `${exec.status} (${exec.duration_ms} ms)` : "Not yet invoked in session"}</td>
                          </tr>
                        );
                      })}
                      <tr>
                        <td>{registry.isolated_executor_component.component_number}</td>
                        <td>{registry.isolated_executor_component.name}</td>
                        <td>Isolated deterministic executor</td>
                        <td>Sandbox only (signed human authz required)</td>
                        <td>
                          {liveRun?.recovery_outcome_verification?.lifecycle_stage ?? "Idle (no action authorized)"}
                        </td>
                      </tr>
                    </tbody>
                  </table>
                </div>
              )}
              {agentExecRows.length > 0 && (
                <p>
                  Executed {liveRun?.execution_accounting.actually_executed_count} of{" "}
                  {liveRun?.execution_accounting.total_scheduled} scheduled analytical agents with{" "}
                  {liveRun?.authenticated_handoffs.length ?? 0} cryptographically signed handoff(s).
                </p>
              )}
            </div>
          )}

          {tab === "collaboration" && (
            <div>
              <h3>Evidence graph, handoffs, causal dependencies & adversarial challenges</h3>
              {liveRun ? (
                <>
                  <dl className="record-facts">
                    <div>
                      <dt>Evidence nodes</dt>
                      <dd>{liveRun.evidence_graph.node_count}</dd>
                    </div>
                    <div>
                      <dt>Provenance edges</dt>
                      <dd>{liveRun.evidence_graph.edge_count}</dd>
                    </div>
                    <div>
                      <dt>Explicit disagreements</dt>
                      <dd>{liveRun.evidence_graph.disagreement_count}</dd>
                    </div>
                    <div>
                      <dt>Adversarial challenges</dt>
                      <dd>{liveRun.adversarial_verification?.challenged_assumptions_count ?? 0}</dd>
                    </div>
                    <div>
                      <dt>RCA state</dt>
                      <dd>{liveRun.rca.state}</dd>
                    </div>
                  </dl>
                  {liveRun.authenticated_handoffs.length > 0 && (
                    <div className="overview-table" role="region" aria-label="Authenticated inter-agent handoffs" tabIndex={0}>
                      <table>
                        <thead>
                          <tr>
                            <th scope="col">Handoff</th>
                            <th scope="col">Sender → Recipient</th>
                            <th scope="col">Auth scheme</th>
                            <th scope="col">Expires</th>
                          </tr>
                        </thead>
                        <tbody>
                          {liveRun.authenticated_handoffs.map((h) => (
                            <tr key={h.handoff_id}>
                              <td>
                                <code>{h.handoff_id}</code>
                              </td>
                              <td>
                                {h.sender_agent} → {h.recipient_agent}
                              </td>
                              <td>{h.auth_scheme}</td>
                              <td>{h.expires_at}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  )}
                </>
              ) : (
                <p>Run a 19-agent check above to inspect live evidence provenance, handoffs, and competing hypotheses.</p>
              )}
            </div>
          )}

          {tab === "recommendations" && (
            <div>
              <h3>Business impact, non-authorizing recommendations & recovery verification</h3>
              {liveRun ? (
                <>
                  <dl className="record-facts">
                    <div>
                      <dt>Overall availability risk</dt>
                      <dd>{liveRun.business_impact_intelligence?.overall_availability_risk ?? 0}</dd>
                    </div>
                    <div>
                      <dt>Recovery lifecycle</dt>
                      <dd>{liveRun.recovery_outcome_verification?.lifecycle_stage ?? "NO_ACTION_EXECUTED"}</dd>
                    </div>
                    <div>
                      <dt>Closure eligible</dt>
                      <dd>{liveRun.recovery_outcome_verification?.incident_closure_eligible ? "Yes" : "No"}</dd>
                    </div>
                  </dl>
                  {liveRun.recommendations.length > 0 ? (
                    <div className="overview-table" role="region" aria-label="Defensive recommendations" tabIndex={0}>
                      <table>
                        <thead>
                          <tr>
                            <th scope="col">Action</th>
                            <th scope="col">Target</th>
                            <th scope="col">Priority</th>
                            <th scope="col">Reversible</th>
                            <th scope="col">Citations</th>
                          </tr>
                        </thead>
                        <tbody>
                          {liveRun.recommendations.map((r) => (
                            <tr key={r.recommendation_id}>
                              <td>{r.action_type}</td>
                              <td>{r.target_asset}</td>
                              <td>{r.priority}</td>
                              <td>{r.reversible ? "Yes" : "Review"}</td>
                              <td>{r.evidence_citations.length}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    </div>
                  ) : (
                    <p>No defensive containment recommendations triggered for the latest healthy observation.</p>
                  )}
                </>
              ) : (
                <p>Run a 19-agent check to inspect impact-ranked recommendations and recovery verification state.</p>
              )}
            </div>
          )}

          {tab === "governance" && (
            <div>
              <h3>Production blockers (G1–G6 & G01–G15)</h3>
              {blockerEntries.length > 0 ? (
                <div className="overview-table" role="region" aria-label="Production release blockers" tabIndex={0}>
                  <table>
                    <thead>
                      <tr>
                        <th scope="col">Gate</th>
                        <th scope="col">Disposition</th>
                        <th scope="col">External prerequisite</th>
                      </tr>
                    </thead>
                    <tbody>
                      {blockerEntries.map(([gate, info]) => (
                        <tr key={gate}>
                          <td>{gate}</td>
                          <td>{info.status ?? "BLOCKED"}</td>
                          <td>{info.reason ?? "External independent qualification required"}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p>No production blocker registry loaded.</p>
              )}
              {status?.benchmark_evidence && (
                <p>
                  Verified benchmark evidence artifact loaded:{" "}
                  <code>{String(status.benchmark_evidence.schema_version ?? "titan-omega-x")}</code>.
                </p>
              )}
            </div>
          )}
        </>
      )}
    </section>
  );
}
