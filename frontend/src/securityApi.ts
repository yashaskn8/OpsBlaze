import { apiFetch } from "./transport.ts";

export type AnalyticalAgentContract = {
  agent_number: number;
  role_id: string;
  name: string;
  domain: string;
  service_identity: string;
  allowed_tools: string[];
  can_mutate: false;
  requires_independent_approval: true;
};

export type OmegaXAgentRegistry = {
  tenant_id: string;
  total_runtime_responsibilities: number;
  analytical_agent_count: number;
  analytical_agents: AnalyticalAgentContract[];
  isolated_executor_component: {
    component_number: number;
    component_id: string;
    name: string;
    is_analytical_agent: false;
    allowed_environments: string[];
    real_world_effect_authorized: false;
    requires_independent_signed_authorization: true;
    supports_rollback: true;
  };
  effect_authorized: false;
  promotion_eligible: false;
};

export type OmegaXStatusResponse = {
  tenant_id: string;
  database_status: string;
  total_runtime_responsibilities: number;
  analytical_agent_count: number;
  suspension: {
    global_suspended: boolean;
    tenant_suspended: boolean;
  };
  recent_durable_investigations: Array<{
    investigation_id: string;
    idempotency_key: string;
    status: string;
    steps_used: number;
    audit_head_hash: string;
    created_at: string;
    agents_invoked: number;
    verdict: string;
  }>;
  benchmark_evidence: Record<string, unknown> | null;
  production_blockers: Record<string, { status?: string; reason?: string }>;
  effect_authorized: false;
  real_world_effect_authorized: false;
  promotion_eligible: false;
};

export type OmegaXInvestigationResponse = {
  investigation_id: string;
  tenant: string;
  until: string;
  agents_invoked: number;
  execution_accounting: {
    total_scheduled: number;
    actually_executed_count: number;
    actually_executed_agents: string[];
    status_counts: Record<string, number>;
    per_agent: Record<
      string,
      {
        agent_id: string;
        status: string;
        duration_ms: number;
        tool_calls: string[];
        reason: string | null;
      }
    >;
  };
  telemetry_integrity: {
    freshness_status: string;
    monitoring_impairment: boolean;
    freshness_unknown: boolean;
    quarantined_untrusted_inputs: number;
    missing_or_stale_sources: string[];
  };
  abstention: {
    abstained: boolean;
    uncertainty_level: string;
    reason: string;
    freshness_status: string;
  };
  evidence_graph: {
    node_count: number;
    edge_count: number;
    disagreement_count: number;
    disagreements: Array<{ asset: string; disagreement_type: string; resolution: string }>;
    edges: Array<{ source: string; target: string; relation: string; agent: string }>;
  };
  authenticated_handoffs: Array<{
    handoff_id: string;
    sender_agent: string;
    recipient_agent: string;
    auth_scheme: string;
    expires_at: string;
  }>;
  rca: {
    state: string;
    ranked: Array<{ service: string; hypothesis?: string; support?: number; dependency_consistency?: string }>;
  };
  incident_correlation: {
    incident_count: number;
    incidents: Array<{
      incident_id: string;
      deterministic_incident_id?: string;
      assets: string[];
      sources: string[];
      start: string;
      end: string;
      confidence: number;
    }>;
  };
  adversarial_verification?: {
    challenged_assumptions_count: number;
    challenges: Array<{ target_agent: string; challenge_type: string; asset?: string }>;
    alternative_hypotheses: Array<{ hypothesis_id: string; asset: string; alternative_explanation: string }>;
  };
  business_impact_intelligence?: {
    overall_availability_risk: number;
    highest_impact_asset: string | null;
    assessments: Array<{
      asset: string;
      service_criticality_tier: number;
      dependency_blast_radius: number;
      availability_risk_score: number;
      response_blast_radius_level: string;
      business_continuity_posture: string;
    }>;
  };
  recommendations: Array<{
    recommendation_id: string;
    action_type: string;
    target_asset: string;
    priority: string;
    reversible?: boolean;
    expires_at?: string;
    rationale: string;
    evidence_citations: string[];
    effect_authorized: false;
    requires_independent_approval: true;
  }>;
  independent_verification: {
    verdict: string;
    investigation_rejected: boolean;
    verified_citation_ratio?: number;
    handoff_verified: boolean;
    audit_chain_valid: boolean;
    rejection_reasons?: string[];
  };
  recovery_outcome_verification?: {
    lifecycle_stage: string;
    independently_verified: boolean;
    rollback_verified: boolean;
    incident_closure_eligible: boolean;
    residual_risk: string;
  };
  audit_head_hash: string;
  audit_steps: number;
  effect_authorized: false;
  promotion_eligible: false;
};

async function readJson<T>(path: string, init: RequestInit): Promise<T> {
  const response = await apiFetch(path, init);
  if (!response.ok) {
    throw new Error(`Security API request failed (${response.status})`);
  }
  return (await response.json()) as T;
}

export function fetchOmegaXAgents(headers: Record<string, string>, signal: AbortSignal): Promise<OmegaXAgentRegistry> {
  return readJson<OmegaXAgentRegistry>("/v1/security/omega-x/agents", { headers, signal });
}

export function fetchOmegaXStatus(headers: Record<string, string>, signal: AbortSignal): Promise<OmegaXStatusResponse> {
  return readJson<OmegaXStatusResponse>("/v1/security/omega-x/status", { headers, signal });
}

export function toggleTenantSuspension(
  headers: Record<string, string>,
  suspended: boolean,
  reason: string,
  signal: AbortSignal,
): Promise<{ scope_key: string; suspended: boolean; reason: string; updated_at: string }> {
  return readJson("/v1/security/suspension", {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify({ suspended, reason }),
    signal,
  });
}

export function submitOmegaXInvestigation(
  headers: Record<string, string>,
  payload: Record<string, unknown>,
  signal: AbortSignal,
): Promise<OmegaXInvestigationResponse> {
  return readJson<OmegaXInvestigationResponse>("/v1/security/omega-x/investigate", {
    method: "POST",
    headers: { ...headers, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
    signal,
  });
}
