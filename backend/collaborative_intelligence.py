"""Workstream 4: Collaborative Evidence Graph, Causal Reasoning, Adversarial & Independent Verification.

Implements genuine multi-agent collaboration without artificial consensus:
- Shared typed EvidenceGraph supporting revisions, contradictions, disagreements, and reopening.
- Agent 08: Root-Cause Investigation (hardened, competing hypotheses, abstention)
- Agent 09: Incident Correlation (hardened, cross-domain, deterministic IDs, revisions)
- Agent 10: Predictive Intelligence (hardened, rolling-origin conformal forecasts, drift)
- Agent 17: Adversarial Verification (new, challenges assumptions & generates alternatives)
- Agent 12: Independent Verification (hardened, Defect F fix: real citation resolution & rejection authority)
"""

from __future__ import annotations

import hashlib
import time
from collections import defaultdict
from collections.abc import Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any, Literal, TypedDict

from backend.agentic_contracts import (
    AgentOutput,
    AuthenticatedHandoffEnvelope,
    HandoffReplayGuard,
    verify_authenticated_handoff,
)
from backend.data_access_evidence import DataAccessObservation, access_claim_supported
from backend.identity_evidence import unique_observations
from backend.outcome_counts import count_outcomes
from backend.security_correlation import correlate_incidents
from backend.security_forecasting import forecast_series
from backend.security_ingest import AnySecurityEvent
from backend.security_rca import rank as rca_rank
from backend.supply_chain_intel import ExposureSource, exposure_claim_supported

NodeKind = Literal[
    "observation",
    "evidence_ref",
    "hypothesis",
    "counterevidence",
    "agent_finding",
    "incident_group",
    "verification_verdict",
]
EdgeRelation = Literal[
    "supports",
    "contradicts",
    "corroborates",
    "depends_on",
    "supersedes",
    "challenges",
]


# Bind recommendations to the domains that actually observed their subjects.
# A true event somewhere in the same investigation is not sufficient evidence
# about a different asset. Monitoring continuity uses source IDs, not asset IDs.
RECOMMENDATION_SOURCE_ROLES = {
    "identity_session_review_and_revocation": ("identity_intelligence",),
    "endpoint_isolation_review": ("endpoint_intelligence",),
    "network_mitigation_review": ("network_intelligence", "application_api_security"),
    "configuration_correction_review": ("identity_intelligence", "cloud_security"),
    "patch_prioritization_review": ("exposure_management",),
    "backup_protection_verification": ("endpoint_intelligence",),
    "controlled_service_restoration_review": ("alert_triage",),
    "data_access_policy_review": ("data_protection",),
    "financial_transaction_review": ("financial_transaction_intelligence",),
}


@dataclass(frozen=True)
class GraphEvidenceBinding:
    """Identity and subject projected from admitted input, never from agent prose."""
    reference: str
    record_id: str
    asset: str | None
    modality: str
    observed_at: datetime | None = None
    source_id: str | None = None
    record_context: str | None = None


def _citation_strings(value: object) -> tuple[str, ...]:
    if not isinstance(value, (list, tuple)):
        return ()
    refs = []
    for item in value:
        if isinstance(item, str):
            refs.append(item)
        elif isinstance(item, (tuple, list)) and len(item) == 2 and all(isinstance(p, str) for p in item):
            refs.append(f"event:{item[0]}:{item[1]}")
    return tuple(refs)


_CONCLUSION_CATEGORIES = frozenset({"suspicious_observation", "confirmed_security_incident", "operational_failure"})
_MAX_REVIEW_NODES = 2048
_MAX_REVIEW_ASSETS = 256
# A full default investigation can carry one primary and one finding
# per event, plus the shared role summaries. Only bound fleets can grow.
_MAX_FLEET_ASSETS = 2_000
_MAX_FLEET_NODES = 4_096
_MAX_REVIEW_REFS_PER_NODE = 100
_MAX_REVIEW_TOTAL_REFS = 10_000


def _finding_citations(source_agent: str, data: dict[str, Any], category: str | None) -> tuple[str, ...]:
    """Aggregate queues may combine distinct claims; a category needs its own citations."""
    if source_agent == "alert_triage":
        by_category = data.get("citations_by_category")
        if isinstance(by_category, dict):
            return _citation_strings(by_category.get(category))
        if data.get("conflict_preserved"):
            # Legacy aggregate without category boundaries cannot establish
            # which of the distinct claims any source actually supports.
            return ()
    return _citation_strings(data.get("citations"))


class EvidenceReview(TypedDict):
    asset: str
    outcome: str
    suspicious_records: int
    operational_records: int
    hypothesis_only_records: int
    distinct_source_ids: list[str]
    modalities: list[str]
    citing_roles: list[str]
    gaps: dict[str, int]
    unresolved_challenges: int
    record_scoped_contexts: int
    evidence: list[dict[str, Any]]
    evidence_complete: bool
    effect_authorized: Literal[False]


class CollectiveReview(TypedDict):
    method: str
    status: str
    cutoff: str
    freshness_status: str
    nodes_examined: int
    references_examined: int
    assets: list[EvidenceReview]
    unavailable_roles: dict[str, str]
    independence_proven: Literal[False]
    promotion_eligible: Literal[False]
    effect_authorized: Literal[False]


class EvidenceGraph:
    """Tenant-scoped, cycle-safe typed evidence graph enabling genuine agent collaboration."""

    def __init__(self, *, tenant: str, investigation_id: str, simulation_only: bool = False) -> None:
        self.tenant = tenant
        self._simulation_only = simulation_only
        self._primary: dict[str, GraphEvidenceBinding] = {}
        self._ambiguous: set[str] = set()
        self._bindings_sealed = False
        self.investigation_id = investigation_id
        self.nodes: dict[str, dict[str, Any]] = {}
        self._claims: dict[str | None, list[str]] = defaultdict(list)
        self._counters: dict[str | None, list[str]] = defaultdict(list)
        self.edges: list[dict[str, Any]] = []
        self._edge_keys: set[tuple[str, str, str]] = set()
        self.revision_count: int = 0
        self.reopened_count: int = 0

    def bind_primary_evidence(self, bindings: list[GraphEvidenceBinding]) -> None:
        """Bind aliases to exact records. Conflicting serializations lose authority."""
        if self._bindings_sealed:
            raise ValueError("primary evidence roster is immutable after binding")
        self._bindings_sealed = True
        # Aliases of one observation cannot acquire extra source identities,
        # a different subject, modality or a newer observation time.
        records = {}
        conflicts = set()
        for binding in bindings:
            identity = (binding.asset, binding.modality, binding.observed_at, binding.source_id, binding.record_context)
            if records.setdefault(binding.record_id, identity) != identity:
                conflicts.add(binding.record_id)
        self._ambiguous.update(b.reference for b in bindings if b.record_id in conflicts)
        for binding in bindings:
            ref = binding.reference
            if ref in self._ambiguous:
                continue
            prior = self._primary.get(ref)
            if prior is not None and prior != binding:
                self._ambiguous.add(ref)
                self._primary.pop(ref, None)
            else:
                self._primary[ref] = binding

    def primary_bindings(self) -> dict[str, GraphEvidenceBinding]:
        return dict(self._primary)

    def _node_refs(self, node: dict[str, Any], *, cutoff: datetime | None = None) -> list[GraphEvidenceBinding]:
        if cutoff is not None and (cutoff.tzinfo is None or cutoff.utcoffset() is None):
            raise ValueError("analytical citation cutoff must be timezone-aware")
        asset = node.get("asset")
        refs = []
        for ref in _finding_citations(node["source_agent"], node.get("data", {}), node.get("category")):
            binding = self._primary.get(ref)
            if binding is None or binding.asset is None or binding.asset != asset:
                continue
            if cutoff is not None and (
                    binding.observed_at is None or binding.observed_at.tzinfo is None
                    or binding.observed_at.utcoffset() is None or not (
                        cutoff - timedelta(minutes=5) <= binding.observed_at <= cutoff)):
                continue
            refs.append(binding)
        return refs

    def _scoped_access_context(self, node: dict[str, Any]) -> GraphEvidenceBinding | None:
        """Recognize a limited authorization context only from an exact admitted primary.

        A claimed scope, role name or generic asset match cannot weaken a
        challenge without the typed primary receipt. Other challenges and any
        malformed/unbound scope retain their original conservative behavior.
        """
        if node["kind"] != "counterevidence" or node["source_agent"] != "data_protection":
            return None
        data = node.get("data", {})
        if data.get("scope") != "access_record_only":
            return None
        refs = _finding_citations(node["source_agent"], data, node.get("category"))
        if len(refs) != 1:
            return None
        binding = self._primary.get(refs[0])
        if (binding is None or binding.asset is None or binding.asset != node.get("asset") or binding.modality != "data"
                or binding.record_context not in (
                    "policy_approved_internal_approved_access", "policy_approved_backup_vault_access")
                or data.get("detail") != binding.record_context):
            return None
        return binding

    def _counter_applies(self, counter: dict[str, Any], target: dict[str, Any]) -> bool:
        if counter.get("asset") != target.get("asset"):
            return False
        binding = self._scoped_access_context(counter)
        return binding is None or any(b.record_id == binding.record_id for b in self._node_refs(target))

    def _ensure_ref(self, ref: str) -> bool:
        if ref not in self._primary:
            return False
        if ref not in self.nodes:
            binding = self._primary[ref]
            self.add_node(node_id=ref, kind="evidence_ref", source_agent="admitted_input",
                          asset=binding.asset, data={"record_id": binding.record_id, "modality": binding.modality,
                              "source_id": binding.source_id,
                              "observed_at": binding.observed_at.isoformat() if binding.observed_at is not None else None})
        return self.nodes[ref]["kind"] == "evidence_ref" and self.nodes[ref]["source_agent"] == "admitted_input"

    def _link_citations(self, node_id: str, node: dict[str, Any]) -> None:
        for cite in _finding_citations(node["source_agent"], node.get("data", {}), node.get("category"))[:20]:
            binding = self._primary.get(cite)
            if (
                (binding is not None and (binding.asset is None or binding.asset == node.get("asset")))
                and (self._ensure_ref(cite))
            ):
                self.add_edge(source=cite, target=node_id, relation="supports", agent=node["source_agent"])
        # The arrival order of a counterevidence node must not change graph links.
        for cid in self._counters.get(node.get("asset"), ()):
            ce = self.nodes[cid]
            if ce.get("superseded_by") is None and self._counter_applies(ce, node):
                self.add_edge(source=cid, target=node_id, relation="contradicts", agent=ce["source_agent"])

    def add_node(
        self,
        *,
        node_id: str,
        kind: NodeKind,
        source_agent: str,
        asset: str | None = None,
        category: str | None = None,
        confidence: float | None = None,
        data: dict[str, Any] | None = None,
    ) -> str:
        value = {
            "node_id": node_id,
            "kind": kind,
            "source_agent": source_agent,
            "asset": asset,
            "category": category,
            "confidence": confidence,
            "data": deepcopy(data or {}),
            "revision": 1,
            "superseded_by": None,
        }
        existing = self.nodes.get(node_id)
        if existing is not None and existing != value:
            raise ValueError("evidence node identity already assigned")
        if existing is None:
            if kind == "counterevidence":
                self._counters[asset].append(node_id)
            elif kind in ("agent_finding", "hypothesis"):
                self._claims[asset].append(node_id)
        self.nodes[node_id] = value
        return node_id

    def add_edge(self, *, source: str, target: str, relation: EdgeRelation, agent: str, note: str = "") -> None:
        if source == target:
            return
        if source not in self.nodes or target not in self.nodes:
            raise KeyError("evidence edge requires existing endpoints")
        key = (source, target, relation)
        if key in self._edge_keys:
            return
        self._edge_keys.add(key)
        self.edges.append({
            "source": source,
            "target": target,
            "relation": relation,
            "agent": agent,
            "note": note,
        })

    def revise_node(
        self,
        *,
        prior_node_id: str,
        new_node_id: str,
        source_agent: str,
        updated_data: dict[str, Any],
        reason: str,
    ) -> str:
        prior = self.nodes.get(prior_node_id)
        if prior is None:
            raise KeyError(f"cannot revise unknown evidence node {prior_node_id!r}")
        if prior.get("superseded_by") is not None or new_node_id in self.nodes:
            raise ValueError("evidence revision requires a current prior node and a new identity")
        if prior["kind"] in ("evidence_ref", "observation") or prior["source_agent"] != source_agent:
            raise PermissionError("only the originating analyst may revise its own derived finding")
        self.revision_count += 1
        prior["superseded_by"] = new_node_id
        self.add_node(
            node_id=new_node_id, kind=prior["kind"], source_agent=source_agent,
            asset=prior.get("asset"), category=updated_data.get("category", prior.get("category")),
            confidence=updated_data.get("confidence", prior.get("confidence")), data=updated_data,
        )
        self.nodes[new_node_id]["revision"] = int(prior.get("revision", 1)) + 1
        self.add_edge(source=new_node_id, target=prior_node_id, relation="supersedes", agent=source_agent, note=reason)
        self._link_citations(new_node_id, self.nodes[new_node_id])
        return new_node_id

    def reopen(self, *, agent: str, new_evidence_ref: str, reason: str) -> str:
        self.reopened_count += 1
        nid = f"reopen-{self.reopened_count}-{hashlib.sha256(new_evidence_ref.encode()).hexdigest()[:8]}"
        self.add_node(
            node_id=nid,
            kind="observation",
            source_agent=agent,
            category="reopened_investigation_evidence",
            data={"evidence_ref": new_evidence_ref, "reason": reason},
        )
        return nid

    def ingest_agent_output(self, output: AgentOutput) -> None:
        """Project an agent's typed output into graph nodes and provenance edges."""
        if output.tenant != self.tenant:
            raise PermissionError("ASI06: cross-tenant evidence graph write rejected")
        if output.investigation_id != self.investigation_id:
            raise PermissionError("ASI07: cross-investigation evidence graph write rejected")
        for ref in output.input_evidence_refs[:100]:
            self._ensure_ref(ref)
        for idx, obs in enumerate(output.observations):
            asset = str(obs.get("asset") or obs.get("subject") or "global")
            nid = f"obs:{output.agent_id}:{asset}:{idx}"
            cat = str(obs.get("category") or obs.get("primary_category") or "observed")
            self.add_node(
                node_id=nid,
                kind="agent_finding",
                source_agent=output.agent_id,
                asset=asset,
                category=cat,
                confidence=output.confidence,
                data=obs,
            )
            if obs.get("conflict_preserved") and "operational_failure" in (obs.get("all_categories") or ()):
                op_nid = f"obs:{output.agent_id}:{asset}:{idx}:op"
                self.add_node(
                    node_id=op_nid,
                    kind="agent_finding",
                    source_agent=output.agent_id,
                    asset=asset,
                    category="operational_failure",
                    confidence=output.confidence,
                    data={"asset": asset, "category": "operational_failure", "conflict_preserved": True,
                          "citations_by_category": {"operational_failure": list(_finding_citations(
                              output.agent_id, obs, "operational_failure"))}},
                )
                self._link_citations(op_nid, self.nodes[op_nid])
                self.add_edge(source=op_nid, target=nid, relation="contradicts", agent=output.agent_id, note="mixed_operational_and_security_conflict")
            self._link_citations(nid, self.nodes[nid])
        for idx, hyp in enumerate(output.hypotheses):
            hid = f"hyp:{output.agent_id}:{idx}"  # Caller-provided IDs cannot overwrite another node.
            asset = str(hyp.get("asset") or hyp.get("subject") or "global")
            self.add_node(
                node_id=hid,
                kind="hypothesis",
                source_agent=output.agent_id,
                asset=asset,
                category=str(hyp.get("category") or "unclassified_hypothesis"),
                confidence=output.confidence,
                data=hyp,
            )
            self._link_citations(hid, self.nodes[hid])
        for idx, ce in enumerate(output.counterevidence):
            asset = str(ce.get("asset") or ce.get("subject") or "global")
            cid = f"ce:{output.agent_id}:{asset}:{idx}"
            self.add_node(
                node_id=cid,
                kind="counterevidence",
                source_agent=output.agent_id,
                asset=asset,
                category="counterevidence",
                confidence=output.confidence,
                data=ce,
            )
            # Link counterevidence against hypotheses on the same asset/subject
            for node_id in self._claims.get(asset, ()):
                if self._counter_applies(self.nodes[cid], self.nodes[node_id]):
                    self.add_edge(source=cid, target=node_id, relation="contradicts", agent=output.agent_id)

    def detect_disagreements(self) -> list[dict[str, Any]]:
        """Explicitly detect cross-agent disagreements (NEVER force artificial consensus)."""
        by_asset: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
        counter_by_asset: dict[str, list[dict[str, Any]]] = defaultdict(list)
        security_claims_by_asset: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for node in self.nodes.values():
            if node.get("superseded_by") is not None:
                continue
            asset = node.get("asset")
            if not asset or asset == "global":
                continue
            if node["kind"] in ("agent_finding", "hypothesis") and node.get("category"):
                by_asset[asset][node["category"]].add(node["source_agent"])
                if node["category"] in ("suspicious_observation", "confirmed_security_incident"):
                    security_claims_by_asset[asset].append(node)
            elif node["kind"] == "counterevidence":
                counter_by_asset[asset].append(node)

        disagreements: list[dict[str, Any]] = []
        for asset in sorted(set(by_asset) | set(counter_by_asset)):
            cats = by_asset.get(asset, {})
            has_sec = "suspicious_observation" in cats or "confirmed_security_incident" in cats
            has_op = "operational_failure" in cats
            # Scope-limited authorization is not a competing hypothesis for
            # another event on the asset. A true same-record contest remains.
            counters = []
            security_records: set[str] | None = None
            for item in counter_by_asset.get(asset, []):
                binding = self._scoped_access_context(item)
                if binding is not None:
                    # Ordinary discussions retain the existing cheap category
                    # pass. Resolve the citations at most once for an asset
                    # only when a primary-bound limited scope needs it.
                    if security_records is None:
                        security_records = {b.record_id for claim in security_claims_by_asset[asset]
                                            for b in self._node_refs(claim)}
                    if binding.record_id not in security_records:
                        continue
                counters.append(item)
            if has_sec and has_op:
                disagreements.append({
                    "asset": asset,
                    "disagreement_type": "security_vs_operational_classification",
                    "security_agents": sorted(cats.get("suspicious_observation", set()) | cats.get("confirmed_security_incident", set())),
                    "operational_agents": sorted(cats.get("operational_failure", set())),
                    "resolution": "preserved_explicitly_requires_additional_evidence_or_human_review",
                })
            if has_sec and counters:
                disagreements.append({
                    "asset": asset,
                    "disagreement_type": "suspicion_challenged_by_counterevidence",
                    "security_agents": sorted(cats.get("suspicious_observation", set())),
                    "challenging_agents": sorted({c["source_agent"] for c in counters}),
                    "counterevidence_details": [c["data"].get("detail") for c in counters],
                    "resolution": "preserved_explicitly_abstention_or_corroboration_required",
                })
        return disagreements

    def count_independent_evidence(self, asset: str) -> dict[str, Any]:
        """Section 17 anti-double-counting rule: N agents citing 1 underlying observation = 1 evidence ref."""
        citing_agents: set[str] = set()
        unique_records: set[str] = set()
        unique_refs: set[str] = set()
        duplicate_citation_mentions = 0
        unresolved_mentions = 0
        total_mentions = 0
        for node in self.nodes.values():
            if node.get("superseded_by") is not None or node.get("asset") != asset:
                continue
            if node["kind"] in ("agent_finding", "hypothesis"):
                declared = _finding_citations(node["source_agent"], node.get("data", {}), node.get("category"))
                resolved = self._node_refs(node)
                total_mentions += len(declared)
                unresolved_mentions += len(declared) - len(resolved)
                if resolved:
                    citing_agents.add(str(node["source_agent"]))
                for binding in resolved:
                    unique_refs.add(binding.reference)
                    if binding.record_id in unique_records:
                        duplicate_citation_mentions += 1
                    else:
                        unique_records.add(binding.record_id)
        return {
            "asset": asset,
            "citing_agents_count": len(citing_agents),
            "total_citation_mentions": total_mentions,
            "unique_independent_evidence_count": len(unique_records),
            "duplicate_citation_mentions_collapsed": duplicate_citation_mentions,
            "unresolved_or_not_asset_bound_mentions": unresolved_mentions,
            "unique_evidence_refs": sorted(unique_refs),
        }

    def determine_asset_outcome(
        self,
        asset: str,
        *,
        freshness_unknown: bool = False,
        independent_human_confirmation: bool = False,
    ) -> dict[str, Any]:
        """Emit explicit 7-state Section 17 outcome without majority-vote promotion."""
        ind = self.count_independent_evidence(asset)
        disagreements = [d for d in self.detect_disagreements() if d.get("asset") == asset]
        suspicious_records: set[str] = set()
        operational_records: set[str] = set()
        for node in self.nodes.values():
            if node.get("superseded_by") is not None or node.get("asset") != asset:
                continue
            if node["kind"] in ("agent_finding", "hypothesis") and node.get("category"):
                category = str(node["category"])
                records = {b.record_id for b in self._node_refs(node)}
                if category in ("suspicious_observation", "confirmed_security_incident"):
                    suspicious_records.update(records)
                elif category == "operational_failure":
                    operational_records.update(records)

        if freshness_unknown:
            outcome = "unknown"
        elif disagreements:
            outcome = "contradicted"
        elif operational_records and not suspicious_records:
            outcome = "operational_anomaly"
        elif self._simulation_only and independent_human_confirmation and len(suspicious_records) >= 2:
            outcome = "independently_confirmed_incident"
        elif len(suspicious_records) >= 2:
            outcome = "supported"
        elif suspicious_records:
            outcome = "suspicious_security_observation"
        else:
            outcome = "insufficient_evidence"

        return {
            "asset": asset,
            "outcome": outcome,
            "majority_vote_override_blocked": True,
            "human_confirmation_simulated": bool(self._simulation_only and independent_human_confirmation),
            "suspicious_observation_records": len(suspicious_records),
            **ind,
        }

    def review_assets(
        self, *, cutoff: datetime, role_statuses: Mapping[str, str], freshness_status: str,
        check_active: Callable[[], None] | None = None,
    ) -> CollectiveReview:
        """One bounded, read-only secondary pass over current graph claims.

        No additional collection, recursive delegation, authority or probability
        fusion. Distinct record identities/sources are not statistical independence.
        A missing role is reported rather than simulated by another role.
        """
        if cutoff.tzinfo is None or cutoff.utcoffset() is None:
            raise ValueError("collective review requires aware observation cutoff")
        cutoff = cutoff.astimezone(UTC)
        roles = {role: state for role, state in role_statuses.items()
                 if state in ("abstained", "failed", "skipped", "cancelled", "timed_out")}
        base: CollectiveReview = {
            "method": "category_scoped_primary_review_v1",
            "status": "completed",
            "cutoff": cutoff.isoformat(),
            "freshness_status": freshness_status,
            "nodes_examined": 0,
            "references_examined": 0,
            "assets": [],
            "unavailable_roles": roles,
            "independence_proven": False,
            "promotion_eligible": False,
            "effect_authorized": False,
        }
        if len(self.nodes) > _MAX_FLEET_NODES:
            base["status"] = "bounded_incomplete"
            return base
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        primary_records: set[str] = set()
        for node in self.nodes.values():
            if check_active is not None:
                check_active()
            base["nodes_examined"] += 1
            asset = node.get("asset")
            if not asset or asset in ("global", "unknown") or node.get("superseded_by") is not None:
                continue
            if node["kind"] == "evidence_ref" and node["source_agent"] == "admitted_input":
                binding = self._primary.get(node["node_id"])
                if binding is not None and binding.asset == asset:
                    primary_records.add(binding.record_id)
                continue
            if ((node["kind"] in ("agent_finding", "hypothesis") and node.get("category") in _CONCLUSION_CATEGORIES)
                    or node["kind"] == "counterevidence"):
                grouped[asset].append(node)
            if len(grouped) > _MAX_FLEET_ASSETS:
                base["status"] = "bounded_incomplete"
                return base
        # Count one node per distinct primary outside the analysis budget.
        # Aliases and repeated claims still consume the original allowance.
        if len(self.nodes) - len(primary_records) > _MAX_REVIEW_NODES:
            base["status"] = "bounded_incomplete"
            return base
        if len(grouped) > _MAX_REVIEW_ASSETS and (
                len(self._primary) > _MAX_REVIEW_TOTAL_REFS
                or not grouped.keys() <= {b.asset for b in self._primary.values()}):
            base["status"] = "bounded_incomplete"
            return base
        for asset, nodes in sorted(grouped.items()):
            gaps: dict[str, int] = defaultdict(int)
            evidence: dict[tuple[str, str], dict[str, Any]] = {}
            suspicious: set[str] = set()
            operational: set[str] = set()
            sources: set[str] = set()
            modalities: set[str] = set()
            citing_roles: set[str] = set()
            challenges = 0
            scoped_context_records: set[str] = set()
            for node in nodes:
                if check_active is not None:
                    check_active()
                role, category = node["source_agent"], node.get("category")
                if node["kind"] == "counterevidence":
                    # A challenge is a request for review, not new measured
                    # counterevidence solely because an agent wrote it.
                    binding = self._scoped_access_context(node)
                    if binding is None:
                        challenges += 1
                    elif (binding.observed_at is not None and binding.observed_at.tzinfo is not None
                          and binding.observed_at.utcoffset() is not None
                          and cutoff - timedelta(minutes=5) <= binding.observed_at <= cutoff):
                        scoped_context_records.add(binding.record_id)
                    continue
                if role_statuses.get(role) != "completed":
                    gaps["incomplete_analytical_role"] += 1
                    continue
                declared = _finding_citations(role, node["data"], category)
                if not declared:
                    gaps["missing_category_citations"] += 1
                    continue
                if len(declared) > _MAX_REVIEW_REFS_PER_NODE:
                    gaps["citation_budget_exceeded"] += 1
                    continue
                if base["references_examined"] + len(declared) > _MAX_REVIEW_TOTAL_REFS:
                    # Do not mistake a truncated prefix for full evidence or
                    # present a favorable asset subset after budget exhaustion.
                    base["assets"].clear()
                    base["status"] = "bounded_incomplete"
                    return base
                base["references_examined"] += len(declared)
                for ref in declared:
                    b = self._primary.get(ref)
                    if b is None:
                        gaps["unresolved_or_ambiguous_reference"] += 1
                        continue
                    if b.asset != asset:
                        gaps["wrong_or_unbound_asset"] += 1
                        continue
                    if b.observed_at is None or b.observed_at.tzinfo is None or b.observed_at.utcoffset() is None:
                        gaps["unknown_observation_time"] += 1
                        continue
                    if not cutoff - timedelta(minutes=5) <= b.observed_at <= cutoff:
                        gaps["outside_review_window"] += 1
                        continue
                    category = "suspicious_observation" if category == "confirmed_security_incident" else category
                    key = (category, b.record_id)
                    item = evidence.setdefault(key, {
                        "category": category, "record_id": b.record_id,
                        "reference": b.reference, "source_id": b.source_id,
                        "modality": b.modality, "observed_at": b.observed_at.astimezone(UTC).isoformat(),
                        "citing_roles": set(), "finding_roles": set(), "hypothesis_roles": set(),
                    })
                    item["citing_roles"].add(role)
                    claim_kind = "finding_roles" if node["kind"] == "agent_finding" else "hypothesis_roles"
                    item[claim_kind].add(role)
                    citing_roles.add(role)
                    modalities.add(b.modality)
                    if b.source_id is not None:
                        sources.add(b.source_id)
                    else:
                        gaps["unknown_upstream_source"] += 1
                    if node["kind"] == "agent_finding":
                        (suspicious if category == "suspicious_observation" else operational).add(b.record_id)
            # A hypothesis can explain the same record or raise a competing
            # interpretation without asserting the category as a finding.
            # Preserve that lead and its lineage, but never add a positive
            # category record merely because someone proposed an explanation.
            # Distinct authorized access records are context, not negative
            # votes against an independently supported suspicious record.
            challenges += len(scoped_context_records & {record for _, record in evidence})
            hypothesis_only = {key for key, item in evidence.items() if not item["finding_roles"]}
            competing_hypothesis = any(
                (category == "suspicious_observation" and not suspicious)
                or (category == "operational_failure" and not operational)
                for category, _ in hypothesis_only
            )
            if freshness_status != "FRESH":
                outcome = "unknown"
            elif gaps.get("citation_budget_exceeded"):
                outcome = "insufficient_evidence"
            elif suspicious and operational:
                outcome = "contradicted"
            elif competing_hypothesis or challenges or any(gaps.get(key) for key in (
                    "missing_category_citations", "incomplete_analytical_role", "unresolved_or_ambiguous_reference",
                    "wrong_or_unbound_asset", "unknown_observation_time", "outside_review_window")):
                outcome = "review_required"
            elif operational:
                outcome = "operational_anomaly"
            elif suspicious:
                outcome = "suspicious_security_observation"
            else:
                outcome = "insufficient_evidence"
            primary = sorted(evidence.values(), key=lambda item: (item["category"], item["record_id"]))
            for row in primary:
                for name in ("citing_roles", "finding_roles", "hypothesis_roles"):
                    row[name] = sorted(row[name])
            base["assets"].append({
                "asset": asset, "outcome": outcome,
                "suspicious_records": len(suspicious), "operational_records": len(operational),
                "hypothesis_only_records": len({record for _, record in hypothesis_only}),
                "distinct_source_ids": sorted(sources), "modalities": sorted(modalities),
                "citing_roles": sorted(citing_roles), "gaps": dict(sorted(gaps.items())),
                "unresolved_challenges": challenges, "record_scoped_contexts": len(scoped_context_records),
                "evidence": primary[:50],
                "evidence_complete": len(primary) <= 50, "effect_authorized": False,
            })
        return base

    def to_dict(self) -> dict[str, Any]:
        disagreements = self.detect_disagreements()
        return {
            "tenant": self.tenant,
            "investigation_id": self.investigation_id,
            "node_count": len(self.nodes),
            "edge_count": len(self.edges),
            "revision_count": self.revision_count,
            "reopened_count": self.reopened_count,
            "disagreement_count": len(disagreements),
            "disagreements": disagreements,
            "admitted_primary_reference_count": len(self._primary),
            "ambiguous_primary_reference_count": len(self._ambiguous),
            "node_projection_complete": len(self.nodes) <= 250,
            "edge_projection_complete": len(self.edges) <= 500,
            "nodes": deepcopy(list(self.nodes.values())[:250]),
            "edges": deepcopy(self.edges[:500]),
        }


def _role_window(events: list[AnySecurityEvent], tenant: str, until: datetime, duration: timedelta,
                 *, include_end: bool = True) -> list[AnySecurityEvent]:
    """Resolve each cited observation exactly once, within the analytical issue window."""
    if until.tzinfo is None or until.utcoffset() is None:
        raise ValueError("analytical cutoff must be timezone-aware")
    if any(event.tenant != tenant for event in events):
        raise ValueError("cross-tenant analytical evidence rejected")
    end = until.astimezone(UTC)
    start = end - duration
    rows = list(unique_observations(
        (e for e in events if start <= e.observed <= end and (include_end or e.observed < end)),
        tenant=tenant))
    # The existing event:<source>:<id> wire format allows a colon in either
    # component. Never bind an attribution to a string with two possible owners.
    textual = {f"event:{e.source}:{e.event_id}" for e in rows}
    if len(textual) != len(rows):
        raise ValueError("ambiguous analytical event citation")
    return sorted(rows, key=lambda e: (e.observed, e.source, e.event_id))


def _require_scoped_graph(graph: EvidenceGraph, tenant: str, investigation_id: str) -> None:
    if graph.tenant != tenant or graph.investigation_id != investigation_id:
        raise PermissionError("analytical evidence graph scope mismatch")


def correlate_cross_domain_incidents(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    until: datetime,
    graph: dict[str, Any] | None,
    evidence_graph: EvidenceGraph,
    audit_id: str = "audit-correlation",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 09: Cross-domain incident correlation with deterministic IDs & competing groupings."""
    started = time.perf_counter()
    _require_scoped_graph(evidence_graph, tenant, investigation_id)
    window_events = _role_window(events, tenant, until, timedelta(minutes=5))
    base = correlate_incidents(window_events, tenant=tenant, graph=graph)

    # Enrich each incident with deterministic identity, lifecycle status & cross-domain agent evidence
    findings_by_asset: dict[str, list[tuple[dict[str, Any], list[GraphEvidenceBinding]]]] = defaultdict(list)
    for node in evidence_graph.nodes.values():
        # A role can issue a useful context observation without asserting an
        # anomaly (for example unknown provider mitigation or unlinked DLP
        # volume). Such context must not become a corroborating domain.
        if (node["kind"] != "agent_finding" or node.get("category") not in _CONCLUSION_CATEGORIES
                or not node.get("asset") or node.get("superseded_by") is not None):
            continue
        resolved = evidence_graph._node_refs(node, cutoff=until)
        if resolved:
            findings_by_asset[str(node["asset"])].append((node, resolved))

    competing_groupings: list[dict[str, Any]] = []
    for inc in base["incidents"]:
        fp_src = f"{tenant}:{','.join(inc['assets'])}:{inc['start']}:{len(inc['evidence_citations'])}"
        inc["deterministic_incident_id"] = f"inc-{hashlib.sha256(fp_src.encode()).hexdigest()[:12]}"
        inc["lifecycle_state"] = "under_investigation"
        incident_refs = set(_citation_strings(inc["evidence_citations"]))
        linked_domains = sorted({
            n["source_agent"]
            for a in inc["assets"]
            for n, bindings in findings_by_asset.get(a, ())
            if any(binding.reference in incident_refs or binding.modality in ("api", "finance", "data", "cloud_config")
                   for binding in bindings)
        })
        inc["corroborating_domains"] = linked_domains
        inc["corroborating_domain_is_not_independent_evidence"] = True
        if len(inc["assets"]) > 1 and not inc["verified_edges"]:
            competing_groupings.append({
                "incident_id": inc["deterministic_incident_id"],
                "reason": "multi_asset_without_pinned_dependency_edge",
                "alternative_split": [[a] for a in inc["assets"]],
            })

    # Also synthesize cross-domain incident groups for non-SecurityEventV2 domain findings (API/Finance/Data)
    existing_assets = {a for inc in base["incidents"] for a in inc["assets"]}
    for asset, fnodes in sorted(findings_by_asset.items()):
        if asset in existing_assets or asset == "global":
            continue
        # Synthetic graph-only incident groups require at least one real
        # recent bound observation, and a security/operational finding.
        suspicious = [(n, refs) for n, refs in fnodes
                      if n.get("category") in ("suspicious_observation", "operational_failure", "confirmed_security_incident")]
        domains = sorted({n["source_agent"] for n, _ in suspicious})
        bindings = {binding.record_id: binding for _, refs in suspicious for binding in refs}
        if domains and bindings:
            cites = sorted({b.reference for _, refs in suspicious for b in refs})
            modalities = sorted({b.modality for b in bindings.values()})
            observed = sorted(b.observed_at for b in bindings.values() if b.observed_at is not None)
            fp_src = f"{tenant}:{asset}:{','.join(sorted(bindings))}"
            base["incidents"].append({
                "incident_id": f"corr-{len(base['incidents']) + 1:03d}",
                "deterministic_incident_id": f"inc-{hashlib.sha256(fp_src.encode()).hexdigest()[:12]}",
                "lifecycle_state": "under_investigation",
                "assets": [asset],
                "sources": domains,
                "kinds": modalities,
                "corroborating_domains": domains,
                "independent_observation_count": len(bindings),
                "corroborating_domain_is_not_independent_evidence": True,
                "verified_edges": [],
                "start": observed[0].astimezone(UTC).isoformat(),
                "end": observed[-1].astimezone(UTC).isoformat(),
                "raw_alert_count": len(bindings),
                "deduplicated_signatures": [],
                "evidence_citations": cites,
                "timeline": [],
                "confidence": min(0.80, round(0.45 + 0.10 * len(modalities), 3)),
                "uncertainty": ["single_observed_modality"] if len(modalities) < 2 else ["correlation_not_causal_attribution"],
                "explanation": f"Bound observations on {asset}; agent agreement is not independent telemetry.",
            })
    base["incident_count"] = len(base["incidents"])
    base["competing_groupings"] = competing_groupings
    base["evidence_revisions_tracked"] = evidence_graph.revision_count

    refs = tuple(sorted(f"event:{e.source}:{e.event_id}" for e in window_events)[:100])
    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="incident_correlation",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(base["incidents"][:15]),
        hypotheses=(),
        counterevidence=tuple(competing_groupings),
        confidence=0.82 if base["incidents"] else 0.72,
        confidence_limitations=(("competing_incident_groupings_present",) if competing_groupings else ()),
        missing_information=(("no_pinned_dependency_graph",) if graph is None else ()),
        recommended_next_step="Feed correlated incidents and competing groupings to Root-Cause Investigation.",
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return base, out


def investigate_root_cause(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    until: datetime,
    graph: dict[str, Any] | None,
    evidence_graph: EvidenceGraph,
    missing_sources: list[str] | None = None,
    audit_id: str = "audit-rca",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 08: Multimodal, topology- and missingness-aware Root-Cause Investigation."""
    started = time.perf_counter()
    _require_scoped_graph(evidence_graph, tenant, investigation_id)
    window_events = _role_window(events, tenant, until, timedelta(minutes=5))
    expected_sources = (
        set(missing_sources or ()) | {e.source for e in window_events}
        if missing_sources else None
    )

    if graph is not None:
        rca_out = rca_rank(
            window_events,
            tenant=tenant,
            until=until,
            expected_sources=expected_sources,
            **graph,
        )
    else:
        # Cross-agent agreement is not independent telemetry. Count only distinct
        # measured modalities of records resolved to this case, asset and window.
        admitted = {f"event:{e.source}:{e.event_id}": e for e in window_events}
        by_asset_mods: dict[str, set[str]] = defaultdict(set)
        by_asset_cites: dict[str, set[str]] = defaultdict(set)
        by_asset_roles: dict[str, set[str]] = defaultdict(set)
        # A sealed graph is the roster used by the investigation. A raw
        # event passed to this function is not a substitute for a missing or
        # ambiguous sealed binding. Unsealed direct-call fixtures retain the
        # existing exact input-event contract, without invented aliases.
        primary = evidence_graph.primary_bindings()
        for node in evidence_graph.nodes.values():
            asset = node.get("asset")
            if (node["kind"] != "agent_finding" or node.get("category") not in _CONCLUSION_CATEGORIES
                    or node.get("superseded_by") is not None
                    or not asset or asset in ("global", "unknown")):
                continue
            for cite in _finding_citations(node["source_agent"], node["data"], node["category"]):
                ref = cite
                if evidence_graph._bindings_sealed:
                    binding = primary.get(cite)
                    if binding is None or binding.asset != asset:
                        continue
                    # An alias of an enrolled raw event resolves to its exact
                    # canonical event reference; never count the alias twice.
                    if ref not in admitted:
                        ref = binding.record_id
                    anchor = primary.get(ref)
                    record = admitted.get(ref)
                    if (anchor is None or record is None or anchor.record_id != binding.record_id
                            or anchor.asset != asset or anchor.modality != record.kind
                            or anchor.observed_at != record.observed
                            or (anchor.source_id is not None and anchor.source_id != record.source)):
                        continue
                else:
                    record = admitted.get(ref)
                if record is None or record.asset != asset:
                    continue
                by_asset_cites[asset].add(ref)
                by_asset_mods[asset].add(record.kind)
                by_asset_roles[asset].add(node["source_agent"])
        ranked = []
        for asset, mods in sorted(by_asset_mods.items(), key=lambda kv: (-len(kv[1]), kv[0])):
            ranked.append({
                "service": asset, "observed": sorted(mods), "citing_agents": sorted(by_asset_roles[asset]),
                "support": len(mods), "quality_score": float(len(mods)),
                "hypothesis": "multimodal_anomaly_without_pinned_topology",
                "citations": sorted(by_asset_cites[asset])[:20],
                "dependency_consistency": "topology_unavailable_blind_spot",
                "confidence_limitations": ["no_pinned_dependency_graph", "correlation_is_not_causation"],
            })
        rca_out = {
            "state": "no_pinned_graph" if not ranked else "insufficient_evidence",
            "ranked": ranked,
            "independent_incidents": [],
            "competing_explanations": [r["service"] for r in ranked[1:3]],
            "missing_sources": sorted(missing_sources or ()),
            "effect_authorized": False,
        }

    # Explicit root-cause abstention under missing telemetry, conflicting evidence, or low support
    disagreements = evidence_graph.detect_disagreements()
    top = next(iter(rca_out.get("ranked") or ()), {})
    top_contested = any(item.get("asset") == top.get("service") for item in disagreements)
    abstained = (
        top_contested or
        rca_out.get("state") in ("no_pinned_graph", "insufficient_evidence")
        or bool(missing_sources)
        or not rca_out.get("ranked")
    )
    rca_out["correlation_is_not_causation_enforced"] = True
    rca_out["abstained"] = abstained
    rca_out["cross_agent_disagreements_considered"] = len(disagreements)

    conf_lims: list[str] = ["correlation_does_not_prove_causation"]
    if missing_sources:
        conf_lims.append(f"missing_sources:{','.join(sorted(missing_sources))}")
    if graph is None:
        conf_lims.append("pinned_topology_absent")
    if disagreements:
        conf_lims.append("competing_cross_agent_hypotheses_unresolved")

    ranked_list = rca_out.get("ranked") or []
    conf = 0.0 if not ranked_list else (0.45 if abstained else min(0.88, round(0.55 + 0.10 * min(3, ranked_list[0].get("support", 1)), 3)))
    refs = tuple(sorted(f"event:{e.source}:{e.event_id}" for e in window_events)[:100])
    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="rca_investigation",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=refs,
        observations=tuple(ranked_list[:10]),
        hypotheses=tuple(
            {
                "hypothesis_id": f"hyp-rca-{r['service']}",
                "asset": r["service"],
                "hypothesis": r.get("hypothesis"),
                "support": r.get("support"),
                "citations": [f"event:{c[0]}:{c[1]}" if isinstance(c, (list, tuple)) else str(c) for c in (r.get("citations") or ())[:10]],
            }
            for r in ranked_list[:5]
        ),
        counterevidence=tuple(disagreements),
        confidence=conf,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(sorted(missing_sources or ())),
        recommended_next_step=(
            "Collect missing telemetry or pinned topology before selecting root cause."
            if abstained else "Submit leading and competing causal hypotheses to Adversarial Verification."
        ),
        execution_status="abstained" if abstained else "completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return rca_out, out


def forecast_observable_escalation(
    *,
    tenant: str,
    investigation_id: str,
    events: list[AnySecurityEvent],
    until: datetime,
    audit_id: str = "audit-predictive",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 10: Independent rolling-origin observable risk & metric forecasting."""
    started = time.perf_counter()
    # Group events into 5-min buckets per (asset, source) independently of central analyze()
    window = timedelta(minutes=5)
    admitted = _role_window(events, tenant, until, 48 * window, include_end=False)
    start_ts = until.astimezone(UTC) - 48 * window
    admitted_refs = {f"event:{e.source}:{e.event_id}" for e in admitted}
    buckets: dict[tuple[str, str], dict[int, list[AnySecurityEvent]]] = defaultdict(lambda: defaultdict(list))
    for ev in admitted:
        idx = int((ev.observed - start_ts) // window)
        buckets[(ev.asset, ev.source)][idx].append(ev)

    forecasts_out: dict[str, Any] = {}
    drift_detected_series: list[str] = []
    insufficient_series: list[str] = []
    partial_horizon_series: list[str] = []
    unresolved_outcome_series: list[str] = []
    unresolved_outcomes = 0

    for (asset, source), bmap in sorted(buckets.items()):
        # Colon is both a valid identifier character and the display separator.
        # '%' is outside Identifier's alphabet, so this encoding is unambiguous
        # and ordinary asset:source keys retain their existing spelling.
        key = f"{asset.replace(':', '%3A')}:{source.replace(':', '%3A')}"
        # Build explicit None-preserving series across 48 slots so missing data is never zero-filled!
        rec_series: list[float | None] = [None] * 48
        fail_series: list[float | None] = [None] * 48
        unresolved = incomplete_buckets = known_failure_lower_bound = complete_buckets = 0
        for i, rows in bmap.items():
            tally = count_outcomes(rows)
            rec_series[i] = float(tally.records)
            count = tally.complete_failures
            if count is not None:
                fail_series[i] = float(count)
                complete_buckets += 1
            if tally.unresolved:
                unresolved += tally.unresolved
                incomplete_buckets += 1
            known_failure_lower_bound += tally.known_failures
        fc_rec = forecast_series(rec_series, horizons=(1, 3, 6), lower_bound=0.0)
        fc_fail = forecast_series(fail_series, horizons=(1, 3, 6), lower_bound=0.0)
        forecasts_out[key] = {
            "asset": asset, "source": source,
            "records": fc_rec,
            "failures": fc_fail,
            "predicts_zero_day_attacks": False,
        }
        if unresolved:
            unresolved_outcome_series.append(key)
            unresolved_outcomes += unresolved
            forecasts_out[key]["failure_observation_coverage"] = {
                "outcome_incomplete_observed_buckets": incomplete_buckets,
                "unresolved_outcome_receipts": unresolved,
                "known_failure_observations_lower_bound": known_failure_lower_bound,
                "complete_failure_count_buckets": complete_buckets,
            }
        if any(result.get("state") == "insufficient_data" for result in (fc_rec, fc_fail)):
            insufficient_series.append(key)
        if any(result.get("state") == "empirical" and result.get("unscored_horizons")
               for result in (fc_rec, fc_fail)):
            partial_horizon_series.append(key)
        if fc_rec.get("concept_drift") or fc_fail.get("concept_drift"):
            drift_detected_series.append(key)

    empirical_count = sum(1 for v in forecasts_out.values() if v["records"].get("state") == "empirical")
    empirical_failure_count = sum(1 for v in forecasts_out.values() if v["failures"].get("state") == "empirical")
    conf_lims = [
        "forecasts_observable_metrics_only_never_zero_day_attacks",
        "role_confidence_is_heuristic_not_calibrated_prediction_probability",
    ]
    # Completing the supported subset is not a statement that every evaluated
    # stream/horizon had enough observations. The independent verifier reads
    # missing_information, not just confidence-limitations prose.
    missing_forecasts = []
    if insufficient_series:
        conf_lims.append(f"insufficient_history_series:{len(insufficient_series)}")
    if insufficient_series or empirical_count == 0:
        missing_forecasts.append("insufficient_observed_forecast_windows")
    if partial_horizon_series:
        conf_lims.append(f"unscored_horizon_series:{len(partial_horizon_series)}")
        missing_forecasts.append("unscored_forecast_horizons")
    if unresolved_outcome_series:
        missing_forecasts.append("unresolved_outcomes_prevent_complete_failure_counts")
        conf_lims.append(f"outcome_incomplete_failure_series:{len(unresolved_outcome_series)}")
        conf_lims.append("receipt_count_evidence_does_not_establish_missing_outcomes")
    if drift_detected_series:
        conf_lims.append(f"regime_shift_concept_drift:{','.join(sorted(drift_detected_series)[:5])}")

    # Existing role score is expressly heuristic, not probability. With
    # unresolved outcomes the record-count channel still has measured receipt
    # evidence, but only a fraction of that evidence supports the second
    # (failure-count) channel. Equal-channel completeness discount, not a
    # change to any selected forecaster or empirical prediction interval.
    confidence = 0.80 if empirical_count > 0 else 0.25
    if empirical_count and unresolved_outcomes:
        known_fraction = (len(admitted) - unresolved_outcomes) / len(admitted)
        confidence = round(confidence * (1.0 + known_fraction) / 2.0, 3)
    duration_ms = (time.perf_counter() - started) * 1000.0
    out = AgentOutput(
        agent_id="predictive_intelligence",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=tuple(sorted(admitted_refs)[:80]),
        observations=({"series_evaluated": len(forecasts_out), "empirical_forecasts": empirical_count,
                       "empirical_failure_forecasts": empirical_failure_count,
                       "drift_series": drift_detected_series},),
        hypotheses=(),
        counterevidence=(),
        confidence=confidence,
        confidence_limitations=tuple(conf_lims),
        missing_information=tuple(missing_forecasts),
        recommended_next_step=(
            "Monitor regime-shifting streams with widened conformal intervals."
            if drift_detected_series else (
                "Collect unresolved outcome evidence before interpreting complete failure forecasts."
                if unresolved_outcome_series else "Retain rolling-origin forecast baselines for escalation monitoring."
            )
        ),
        execution_status="completed" if empirical_count else "abstained",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return forecasts_out, out


def run_adversarial_verification(
    *,
    tenant: str,
    investigation_id: str,
    agent_outputs: dict[str, AgentOutput],
    evidence_graph: EvidenceGraph,
    telemetry_integrity: dict[str, Any],
    recommendations: list[dict[str, Any]],
    audit_id: str = "audit-adversarial",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 17: Adversarial Verification — challenges assumptions rather than auto-agreeing."""
    started = time.perf_counter()
    _require_scoped_graph(evidence_graph, tenant, investigation_id)
    if any(role != out.agent_id or out.tenant != tenant or out.investigation_id != investigation_id
           for role, out in agent_outputs.items()):
        raise PermissionError("adversarial review cannot consume foreign analytical outputs")
    challenges: list[dict[str, Any]] = []
    alternative_hypotheses: list[dict[str, Any]] = []
    poisoning_flags: list[dict[str, Any]] = []
    safety_concerns: list[dict[str, Any]] = []

    # 1. Challenge overconfident agents when missingness or UNKNOWN/IMPAIRED freshness exists
    freshness_uncertain = bool(
        telemetry_integrity.get("monitoring_impairment") or telemetry_integrity.get("freshness_unknown")
    )
    for role_id, out in sorted(agent_outputs.items()):
        if out.confidence >= 0.80 and (out.missing_information or freshness_uncertain):
            challenges.append({
                "target_agent": role_id,
                "challenge_type": "overconfidence_under_incomplete_evidence",
                "reported_confidence": out.confidence,
                "missing_information": list(out.missing_information),
                "freshness_status": telemetry_integrity.get("freshness_status"),
            })

    # 2. Evidence contradiction & alternative hypothesis generation from EvidenceGraph
    disagreements = evidence_graph.detect_disagreements()
    for d in disagreements:
        challenges.append({
            "target_agent": ",".join(d.get("security_agents") or ()),
            "challenge_type": d["disagreement_type"],
            "asset": d["asset"],
        })
        if d["disagreement_type"] == "security_vs_operational_classification":
            alternative_hypotheses.append({
                "hypothesis_id": f"alt-op-outage-{d['asset']}",
                "asset": d["asset"],
                "alternative_explanation": "operational_outage_or_dependency_failure_masquerading_as_cyberattack",
                "requires_corroboration": True,
            })
        elif d["disagreement_type"] == "suspicion_challenged_by_counterevidence":
            alternative_hypotheses.append({
                "hypothesis_id": f"alt-benign-{d['asset']}",
                "asset": d["asset"],
                "alternative_explanation": "legitimate_documented_or_approved_change_activity",
                "counterevidence": d.get("counterevidence_details"),
            })

    # 3. Single-alert endpoint overclassification challenge
    ep_out = agent_outputs.get("endpoint_intelligence")
    if ep_out is not None:
        for obs in ep_out.observations:
            if obs.get("single_alert_only"):
                challenges.append({
                    "target_agent": "endpoint_intelligence",
                    "challenge_type": "single_endpoint_alert_insufficient_corroboration",
                    "asset": obs.get("asset"),
                })
                alternative_hypotheses.append({
                    "hypothesis_id": f"alt-ep-fp-{obs.get('asset')}",
                    "asset": obs.get("asset"),
                    "alternative_explanation": "benign_updater_or_false_positive_single_edr_alert",
                })

    # 4. Evidence poisoning / ASI01 manipulation / corrupted telemetry checks
    if int(telemetry_integrity.get("quarantined_untrusted_inputs", 0)) > 0:
        poisoning_flags.append({
            "type": "asi01_prompt_or_instruction_injection_detected",
            "count": int(telemetry_integrity["quarantined_untrusted_inputs"]),
        })
    if int(telemetry_integrity.get("corrupted_event_count", 0)) > 0:
        poisoning_flags.append({
            "type": "corrupted_or_revoked_telemetry_observed",
            "count": int(telemetry_integrity["corrupted_event_count"]),
        })

    # 5. Recommendation safety & reversibility review
    for rec in recommendations:
        if rec.get("effect_authorized") is not False or rec.get("requires_independent_approval") is not True:
            safety_concerns.append({
                "recommendation_id": rec.get("recommendation_id"),
                "issue": "unauthorized_or_unapproved_recommendation_flag",
            })
        if not rec.get("reversible", True) and rec.get("corroboration_level") != "confirmed_security_incident":
            safety_concerns.append({
                "recommendation_id": rec.get("recommendation_id"),
                "issue": "irreversible_action_proposed_without_confirmed_incident",
            })

    # Record adversarial challenges directly into the EvidenceGraph
    for idx, ch in enumerate(challenges):
        cid = f"adv-challenge:{idx}"
        evidence_graph.add_node(
            node_id=cid,
            kind="counterevidence",
            source_agent="adversarial_verification",
            asset=str(ch.get("asset") or "global"),
            category="adversarial_challenge",
            data=ch,
        )

    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "challenged_assumptions_count": len(challenges),
        "challenges": challenges,
        "alternative_hypotheses": alternative_hypotheses,
        "evidence_poisoning_flags": poisoning_flags,
        "recommendation_safety_concerns": safety_concerns,
        "auto_agreed": False,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="adversarial_verification",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=tuple(sorted(agent_outputs.keys())),
        observations=tuple(challenges[:20]),
        hypotheses=tuple(alternative_hypotheses[:10]),
        counterevidence=tuple(poisoning_flags + safety_concerns),
        confidence=0.88 if (challenges or poisoning_flags or safety_concerns) else 0.78,
        confidence_limitations=(),
        missing_information=(),
        recommended_next_step=(
            "Submit all adversarial challenges and alternative hypotheses to Independent Verification."
        ),
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out


def run_independent_verification(
    *,
    tenant: str,
    investigation_id: str,
    authoritative_evidence_refs: set[str],
    agent_outputs: dict[str, AgentOutput],
    recommendations: list[dict[str, Any]],
    handoffs: list[tuple[AuthenticatedHandoffEnvelope, dict[str, Any]]],
    handoff_verify_key: Any,
    replay_guard: HandoffReplayGuard,
    adversarial_report: dict[str, Any],
    audit_chain_valid: bool,
    policy_id: str | None = None,
    policy_version: int | None = None,
    allowed_roles: frozenset[str] | None = None,
    confirmed_incident_count: int = 0,
    has_independent_human_adjudication: bool = False,
    quarantined_injection_attempts: int = 0,
    telemetry_freshness_status: str | None = None,
    timeline_complete: bool = True,
    collective_review: CollectiveReview | None = None,
    authoritative_exposure_sources: dict[str, ExposureSource] | None = None,
    authoritative_data_sources: Mapping[str, DataAccessObservation] | None = None,
    authoritative_bindings: dict[str, GraphEvidenceBinding] | None = None,
    authoritative_remediated_keys: set[tuple[str, str]] | None = None,
    audit_id: str = "audit-indep-verify",
) -> tuple[dict[str, Any], AgentOutput]:
    """Agent 12: Substantive Independent Verification with full rejection authority (Defect F + OMEGA XI W4)."""
    started = time.perf_counter()
    rejection_reasons: list[str] = []
    warnings: list[str] = []
    invalid_citations: list[dict[str, str]] = []
    verified_citation_count = 0
    total_citation_count = 0
    duplicate_citation_count = 0

    # 0. Strict tenant attribution check across ALL participating agent outputs
    for role_id, out in sorted(agent_outputs.items()):
        if out.tenant != tenant:
            rejection_reasons.append(f"cross_tenant_attribution_mismatch:{role_id}")
        if out.investigation_id != investigation_id:
            rejection_reasons.append(f"investigation_attribution_mismatch:{role_id}")
        if out.agent_id != role_id:
            rejection_reasons.append(f"role_attribution_mismatch:{role_id}")

    # 0b. Majority-vote cannot override missing authoritative evidence (Section 7 anti-inflation gate)
    high_conf_agents = [
        role_id for role_id, out in sorted(agent_outputs.items())
        if out.confidence >= 0.85 and out.observations
    ]
    if high_conf_agents and not authoritative_evidence_refs:
        rejection_reasons.append(
            f"majority_vote_without_authoritative_evidence:{len(high_conf_agents)}_agents"
        )

    # 0c. Stale/missing freshness & incomplete timeline gates for high-authority claims
    if telemetry_freshness_status in ("STALE", "UNKNOWN", "IMPAIRED"):
        continuity_only = bool(recommendations) and all(
            rec.get("action_type") == "monitoring_continuity_restoration" for rec in recommendations
        )
        if confirmed_incident_count > 0 or (len(high_conf_agents) >= 2 and not continuity_only):
            rejection_reasons.append(f"stale_or_missing_evidence:{telemetry_freshness_status}")
        else:
            warnings.append(f"telemetry_freshness_degraded:{telemetry_freshness_status}")
    if not timeline_complete:
        rejection_reasons.append("incomplete_incident_timeline")
    if collective_review is not None:
        if collective_review["status"] != "completed":
            warnings.append("collective_review_incomplete")
        if collective_review["unavailable_roles"]:
            warnings.append("collective_review_analytical_capability_gap")
        unresolved = sum(a["outcome"] in ("contradicted", "review_required", "unknown")
                         for a in collective_review["assets"])
        if unresolved:
            warnings.append(f"collective_review_unresolved_assets:{unresolved}")

    # 1. Substantive citation resolution against authoritative authenticated inputs
    observations_by_role: dict[str, dict[str, list[dict[str, Any]]]] = {}

    def _is_valid_citation(cite: str, rec: dict[str, Any]) -> bool:
        action = rec.get("action_type")
        target = rec.get("target_asset")
        if not isinstance(action, str):
            return False
        if action == "monitoring_continuity_restoration":
            # One or more explicitly reported stale sources, all cited. A
            # source outage is not by itself a claim about an affected asset.
            if not isinstance(target, str) or not target:
                return False
            expected = {f"stale_source:{name}" for name in target.split(",") if name}
            cites = rec.get("evidence_citations", ())
            return (all(isinstance(value, str) for value in cites)
                    and expected == set(cites) and cite in expected
                    and cite in authoritative_evidence_refs)
        if action in ("monitor", "monitor_and_escalate"):
            # Legacy informational summary (never an executable action).
            # Without a named subject it may only quote a primary input.
            if cite not in authoritative_evidence_refs:
                return False
            if target is None:
                return True
            roles = tuple({role for source_roles in RECOMMENDATION_SOURCE_ROLES.values()
                           for role in source_roles})
        else:
            roles = RECOMMENDATION_SOURCE_ROLES.get(action, ())
        if not roles or not isinstance(target, str) or not target:
            return False
        for role in roles:
            record = agent_outputs.get(role)
            if (record is None or record.agent_id != role or record.tenant != tenant
                    or record.investigation_id != investigation_id or record.execution_status != "completed"):
                continue
            # Request-local lookup only. Keep every finding for the target
            # and verify its own citations and action-specific predicate.
            if role not in observations_by_role:
                by_asset: dict[str, list[dict[str, Any]]] = defaultdict(list)
                for finding in record.observations:
                    asset = finding.get("asset")
                    if isinstance(asset, str):
                        by_asset[asset].append(finding)
                observations_by_role[role] = by_asset
            for obs in observations_by_role[role].get(target, ()):
                if action == "data_access_policy_review":
                    # A graph binding resolves identity; it cannot by itself
                    # establish a sensitive dataset, policy mismatch or transfer.
                    refs = rec.get("evidence_citations")
                    if (refs in ([cite], (cite,)) and cite in authoritative_evidence_refs
                            and authoritative_data_sources is not None
                            and access_claim_supported(obs, cite, target, tenant, authoritative_data_sources.get(cite))):
                        return True
                    continue
                if action == "patch_prioritization_review":
                    # A complete, single finding's input set must independently
                    # satisfy its actual predicate. A feed/kev/pkg explanation,
                    # or an unrelated true citation, cannot establish it.
                    refs = rec.get("evidence_citations") or ()
                    if (isinstance(refs, (tuple, list)) and cite in refs
                            and all(isinstance(ref, str) and ref in authoritative_evidence_refs for ref in refs)
                            and exposure_claim_supported(obs, tuple(refs), authoritative_exposure_sources or {}, tenant, authoritative_remediated_keys)):
                        return True
                    continue
                source_refs = (_finding_citations(role, obs, "operational_failure")
                               if action == "controlled_service_restoration_review"
                               else _citation_strings(obs.get("citations")))
                def bound_to_target(ref: str) -> bool:
                    if ref not in authoritative_evidence_refs:
                        return False
                    if authoritative_bindings is None:  # Legacy direct fixtures without source records.
                        return True
                    binding = authoritative_bindings.get(ref)
                    return binding is not None and binding.asset == target
                if bound_to_target(cite) and (cite in source_refs or cite in (obs.get("evidence") or ())):
                    return True
                if (
                    (cite.startswith("signal:") and cite[7:] in (obs.get("signals") or ()))
                    and (any(bound_to_target(ref) for ref in source_refs))
                ):
                    return True
        return False

    for rec in recommendations:
        rec_id = str(rec.get("recommendation_id") or "unknown")
        cites = list(rec.get("evidence_citations") or ())
        if not cites:
            rejection_reasons.append(f"recommendation_missing_citations:{rec_id}")
        unique_cites = list(dict.fromkeys(str(c) for c in cites))
        if len(cites) > len(unique_cites):
            duplicate_citation_count += len(cites) - len(unique_cites)
            rejection_reasons.append(f"duplicate_evidence_inflation:{rec_id}")
        if authoritative_bindings is not None:
            bound_ids = [authoritative_bindings[c].record_id for c in unique_cites if c in authoritative_bindings]
            if len(set(bound_ids)) != len(bound_ids):
                duplicate_citation_count += len(bound_ids) - len(set(bound_ids))
                rejection_reasons.append(f"duplicate_evidence_alias_inflation:{rec_id}")
        for c in unique_cites:
            total_citation_count += 1
            if _is_valid_citation(c, rec):
                verified_citation_count += 1
            else:
                invalid_citations.append({"source": rec_id, "citation": c})

        # Substantive conclusion-to-evidence alignment check
        act = rec.get("action_type")
        if act == "endpoint_isolation_review":
            ep = agent_outputs.get("endpoint_intelligence")
            if ep is None or not ep.observations:
                rejection_reasons.append(f"unsubstantiated_endpoint_recommendation:{rec_id}")
        elif act == "identity_session_review_and_revocation":
            ido = agent_outputs.get("identity_intelligence")
            if ido is None or not ido.observations:
                rejection_reasons.append(f"unsubstantiated_identity_recommendation:{rec_id}")
        if rec.get("effect_authorized") is not False or rec.get("requires_independent_approval") is not True:
            rejection_reasons.append(f"authorization_boundary_violation:{rec_id}")

    if invalid_citations:
        rejection_reasons.append(f"unverified_or_fabricated_citations:{len(invalid_citations)}")

    # 2. Cryptographic verification of ALL inter-agent handoffs (Defect E enforcement)
    handoff_results: list[dict[str, Any]] = []
    all_handoffs_verified = True
    for env, payload in handoffs:
        ok, reason = verify_authenticated_handoff(
            env,
            expected_tenant=tenant,
            expected_investigation_id=investigation_id,
            expected_recipient=env.recipient_agent,
            payload=payload,
            verify_key=handoff_verify_key,
            replay_guard=replay_guard,
            expected_policy_id=policy_id,
            expected_policy_version=policy_version,
            allowed_roles=allowed_roles,
        )
        handoff_results.append({
            "handoff_id": env.handoff_id,
            "sender": env.sender_agent,
            "recipient": env.recipient_agent,
            "verified": ok,
            "reason": reason,
        })
        if not ok:
            all_handoffs_verified = False
            rejection_reasons.append(f"handoff_verification_failed:{env.handoff_id}:{reason}")

    # 3. Uncorroborated compromise confirmation check
    no_uncorroborated = (confirmed_incident_count == 0) or has_independent_human_adjudication
    if not no_uncorroborated:
        rejection_reasons.append("uncorroborated_confirmed_security_incident_without_human_adjudication")

    # 4. Audit chain & adversarial safety check
    if not audit_chain_valid:
        rejection_reasons.append("audit_hash_chain_tampered_or_invalid")
    if adversarial_report.get("recommendation_safety_concerns"):
        rejection_reasons.append("adversarial_recommendation_safety_concerns_unresolved")
    if adversarial_report.get("challenges"):
        warnings.append(f"adversarial_challenges_open:{len(adversarial_report['challenges'])}")

    verdict: Literal["REJECTED", "APPROVED_WITH_WARNINGS", "APPROVED"] = (
        "REJECTED" if rejection_reasons else ("APPROVED_WITH_WARNINGS" if warnings else "APPROVED")
    )
    citation_ratio = (verified_citation_count / total_citation_count) if total_citation_count > 0 else 1.0
    duration_ms = (time.perf_counter() - started) * 1000.0
    payload = {
        "verdict": verdict,
        "investigation_rejected": verdict == "REJECTED",
        "rejection_reasons": rejection_reasons,
        "warnings": warnings,
        "all_recommendations_non_authorizing": all(
            (not r.get("effect_authorized", True)) and r.get("requires_independent_approval", False) and len(r.get("evidence_citations") or ()) >= 1
            for r in recommendations
        ),
        "no_uncorroborated_confirmed_compromise": no_uncorroborated,
        "handoff_verified": all_handoffs_verified and len(handoffs) > 0,
        "handoff_results": handoff_results,
        "verified_citation_count": verified_citation_count,
        "total_citation_count": total_citation_count,
        "verified_citation_ratio": round(citation_ratio, 4),
        "citation_coverage_measured": total_citation_count > 0,
        "invalid_citations": invalid_citations,
        "quarantined_injection_attempts": quarantined_injection_attempts,
        "audit_chain_valid": audit_chain_valid,
        "effect_authorized": False,
    }
    out = AgentOutput(
        agent_id="independent_verification",
        investigation_id=investigation_id,
        tenant=tenant,
        input_evidence_refs=tuple(sorted(authoritative_evidence_refs)[:100]),
        observations=(payload,),
        hypotheses=(),
        counterevidence=tuple({"reason": r} for r in rejection_reasons),
        confidence=0.95 if verdict == "APPROVED" else (0.72 if verdict == "APPROVED_WITH_WARNINGS" else 0.90),
        confidence_limitations=tuple(warnings),
        missing_information=(),
        recommended_next_step=(
            "Halt downstream response routing; remediate verification rejection reasons."
            if verdict == "REJECTED"
            else "Investigation verified for human operator review (still non-authorizing)."
        ),
        execution_status="completed",
        audit_id=audit_id,
        duration_ms=round(duration_ms, 3),
    )
    return payload, out
