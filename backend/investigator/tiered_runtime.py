"""Opt-in assumption-gated 3-tier runtime intelligence router (strictly read-only).

Architecture:
- Tier 1 (lightweight synchronous): `analyze_operational_evidence` over compact,
  SHA-256-verified `ops.*` receipts (<1 ms, deterministic, default authority).
- Tier 2 (bounded opt-in shadow deep inference): validates explicit matrix
  dimensions, finiteness, declared DAG, wall-clock timeout, and sample counts
  before running `localize_scm(..., mode="bma_student_t", suppress_confounded_roots=True)`
  or `discover_latent_pag` strictly in **shadow** mode (never alters Tier 1
  decisions, never authorizes effects, falls back cleanly on unmet assumptions).
- Tier 3 (isolated offline research-only): `titan_temporal_fast`,
  `titan_causal_basis_guard`, `titan_resource_pareto`, and Backblaze survival
  models — explicitly blocked unless caller supplies externally verified
  contracts that live `ops.*` collectors do not emit.

Safety invariants (immutable in every tier):
  auto_execute=False, promotion_eligible=False, real_world_effect_authorized=False.
"""

from __future__ import annotations

import math
import time
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout
from datetime import datetime
from typing import Any, Literal

from backend.investigator.causal_engine import InvestigationReport, analyze_operational_evidence
from backend.investigator.evidence_model import OperationalEvidenceRecord

Tier3Kind = Literal["temporal_fast", "source_basis", "resource_pareto", "hardware_forecast"]


def evaluate_tiered_investigation(
    records: Sequence[OperationalEvidenceRecord],
    *,
    now: datetime | None = None,
    enable_tier2_shadow: bool = False,
    scm_inputs: dict[str, Any] | None = None,
    pag_inputs: dict[str, Any] | None = None,
    tier2_timeout_s: float = 2.0,
    tier3_request: Tier3Kind | None = None,
    tier3_contracts_verified: dict[str, bool] | None = None,
) -> dict[str, Any]:
    """Run Tier 1 synchronously, optional bounded Tier 2 shadow, and explicit Tier 3 gates."""
    if type(enable_tier2_shadow) is not bool:
        raise ValueError("enable_tier2_shadow must be boolean")
    if type(tier2_timeout_s) not in (int, float) or not math.isfinite(tier2_timeout_s) or not 0.05 <= tier2_timeout_s <= 10.0:
        raise ValueError("tier2_timeout_s must lie in [0.05, 10.0]")

    t0 = time.perf_counter()
    tier1_report: InvestigationReport = analyze_operational_evidence(records, now=now)
    tier1_ms = (time.perf_counter() - t0) * 1000.0

    result: dict[str, Any] = {
        "tier1": {
            "status": "ACTIVE_READ_ONLY",
            "decision": tier1_report.decision,
            "root_causes": list(tier1_report.root_causes),
            "abstention_reasons": list(tier1_report.abstention_reasons),
            "latency_ms": round(tier1_ms, 3),
        },
        "tier2_shadow": {
            "status": "DISABLED",
            "authoritative": False,
            "overrode_tier1": False,
        },
        "tier3_research": {
            "status": "NOT_REQUESTED" if tier3_request is None else "BLOCKED_MISSING_CONTRACT",
            "authoritative": False,
        },
        "auto_execute": False,
        "promotion_eligible": False,
        "real_world_effect_authorized": False,
    }

    if enable_tier2_shadow:
        result["tier2_shadow"] = _run_tier2_shadow(
            scm_inputs=scm_inputs,
            pag_inputs=pag_inputs,
            timeout_s=float(tier2_timeout_s),
        )

    if tier3_request is not None:
        result["tier3_research"] = _check_tier3_gate(tier3_request, tier3_contracts_verified or {})

    return result


def _run_tier2_shadow(
    *,
    scm_inputs: dict[str, Any] | None,
    pag_inputs: dict[str, Any] | None,
    timeout_s: float,
) -> dict[str, Any]:
    import numpy as np

    if scm_inputs is None and pag_inputs is None:
        return {
            "status": "FALLBACK_NO_CONTINUOUS_TELEMETRY",
            "reason": "live_ops_snapshots_lack_history_matrices",
            "authoritative": False,
            "overrode_tier1": False,
        }

    def _compute() -> dict[str, Any]:
        payload: dict[str, Any] = {"authoritative": False, "overrode_tier1": False}
        if scm_inputs is not None:
            from backend.investigator.scm_solver import localize_scm, summarize_scm_diagnostics

            if not isinstance(scm_inputs, dict):
                return {**payload, "status": "FALLBACK_INVALID_INPUT", "reason": "scm_inputs_not_dict"}
            fit = scm_inputs.get("fit")
            cal = scm_inputs.get("calibration")
            obs = scm_inputs.get("observed")
            edges = scm_inputs.get("edges")
            alpha = scm_inputs.get("alpha", 0.025)
            if (
                not isinstance(fit, np.ndarray)
                or not isinstance(cal, np.ndarray)
                or not isinstance(obs, np.ndarray)
                or type(alpha) not in (int, float)
                or not math.isfinite(alpha)
                or not 0.001 <= alpha <= 0.25
                or edges is None
            ):
                return {**payload, "status": "FALLBACK_INVALID_INPUT", "reason": "invalid_scm_contract"}
            if fit.ndim != 2 or cal.ndim != 3 or obs.ndim != 2 or fit.shape[0] < 32 or cal.shape[0] < 19 or obs.shape[0] < 4:
                return {**payload, "status": "FALLBACK_INSUFFICIENT_HISTORY", "reason": "minimum_sample_contract_unmet"}
            if fit.shape[1] > 16:
                return {**payload, "status": "FALLBACK_BOUNDED_COST", "reason": "dimension_exceeds_tier2_limit"}
            if not (np.isfinite(fit).all() and np.isfinite(cal).all() and np.isfinite(obs).all()):
                return {**payload, "status": "FALLBACK_NON_FINITE", "reason": "non_finite_telemetry"}
            res = localize_scm(
                fit, cal, obs, edges,
                mode="bma_student_t", alpha=float(alpha), suppress_confounded_roots=True,
            )
            payload["scm_shadow"] = summarize_scm_diagnostics(res)
            payload["status"] = "SHADOW_COMPLETE"

        if pag_inputs is not None:
            from backend.investigator.latent_discovery import discover_latent_pag

            if not isinstance(pag_inputs, dict):
                return {**payload, "status": "FALLBACK_INVALID_INPUT", "reason": "pag_inputs_not_dict"}
            data = pag_inputs.get("data")
            if not isinstance(data, np.ndarray) or data.ndim != 2 or data.shape[0] < 20 or not 2 <= data.shape[1] <= 16:
                return {**payload, "status": "FALLBACK_INSUFFICIENT_HISTORY", "reason": "invalid_pag_matrix"}
            if not np.isfinite(data).all():
                return {**payload, "status": "FALLBACK_NON_FINITE", "reason": "non_finite_pag_data"}
            pag = discover_latent_pag(data, variables=pag_inputs.get("variables"))
            payload["pag_shadow"] = {
                "ambiguity_status": pag.ambiguity_status,
                "bidirected_latent_edges": [list(e) for e in pag.bidirected_latent_edges],
                "directed_edges": [list(e) for e in pag.directed_edges],
            }
            payload["status"] = "SHADOW_COMPLETE"
        return payload

    t0 = time.perf_counter()
    # One worker, strictly bounded wall-clock wait; never blocks Tier 1 return.
    pool = ThreadPoolExecutor(max_workers=1)
    try:
        fut = pool.submit(_compute)
        out = fut.result(timeout=timeout_s)
        out["latency_ms"] = round((time.perf_counter() - t0) * 1000.0, 3)
        return out
    except FutureTimeout:
        return {
            "status": "FALLBACK_TIMEOUT",
            "reason": f"exceeded_{timeout_s}s_bound",
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "authoritative": False,
            "overrode_tier1": False,
        }
    except (ValueError, TypeError, KeyError, np.linalg.LinAlgError, FloatingPointError) as exc:
        return {
            "status": "FALLBACK_ERROR",
            "reason": type(exc).__name__,
            "latency_ms": round((time.perf_counter() - t0) * 1000.0, 3),
            "authoritative": False,
            "overrode_tier1": False,
        }
    finally:
        pool.shutdown(wait=False, cancel_futures=True)


_TIER3_REQUIRED_CONTRACTS: dict[Tier3Kind, tuple[str, ...]] = {
    "temporal_fast": (
        "stationary_linear_gaussian",
        "calibrated_replicate_drivers",
        "noninformative_missingness",
        "history_250_to_1800",
    ),
    "source_basis": (
        "grounded_dag_family",
        "authorized_active_stimulus",
        "verified_restoration_design",
        "integer_error_bounds",
    ),
    "resource_pareto": (
        "integer_susceptibility_bounds",
        "integer_spill_and_drift_bounds",
        "nonexposed_calibrated_reference",
    ),
    "hardware_forecast": (
        "untouched_chronological_holdout",
        "precursor_signal_qualified",
    ),
}


def _check_tier3_gate(kind: Tier3Kind, verified: dict[str, bool]) -> dict[str, Any]:
    required = _TIER3_REQUIRED_CONTRACTS.get(kind)
    if required is None:
        return {"status": "BLOCKED_UNKNOWN_TIER3_KIND", "authoritative": False}
    missing = [key for key in required if verified.get(key) is not True]
    if missing:
        return {
            "status": "BLOCKED_MISSING_CONTRACT",
            "kind": kind,
            "missing_contracts": missing,
            "authoritative": False,
        }
    # Even when contracts are attested, live production promotion remains gated off.
    return {
        "status": "ELIGIBLE_FOR_OFFLINE_RESEARCH_ONLY",
        "kind": kind,
        "missing_contracts": [],
        "authoritative": False,
        "promotion_eligible": False,
    }
