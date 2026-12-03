"""G5 signed release lifecycle, policy pinning, cohort determinism, rollback & abort qualification."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import platform
import subprocess
import sys
from copy import deepcopy
from datetime import UTC, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from uuid import uuid4

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from sqlalchemy import select

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.staging_oidc_qualification import (  # noqa: E402
    HOST,
    PG_BIN,
    disposable_postgres,
    free_port,
    managed_api_replica,
    wait_until,
)

OUT_PATH = ROOT / "docs/engineering/g5_release_governance_evidence.json"


def _signed_release_fixture():
    from backend.evaluation.heldout import canonical_digest
    from backend.evaluation.preregistration import (
        PRIMARY_METRIC,
        SCHEMA,
        STOPPING_RULE,
        registration_bytes,
    )
    from backend.policy.release_evidence import ACTION, ROLES, recompute_signed_e5, review_bytes

    cases = [
        {
            "case_id": f"g5-{i:03d}",
            "family": "family-a" if i < 32 else "family-b",
            "expected": "PROPOSE" if i < 48 else "ABSTAIN",
            "negative_control": i >= 48,
        }
        for i in range(64)
    ]
    oracle = {"cases": cases, "oracle_version": "synthetic-g5-oracle"}
    trials = {
        "candidate": [{"case_id": c["case_id"], "decision": c["expected"], "probe_cost_units": 1, "latency_ms": 15} for c in cases],
        "incumbent": [{"case_id": c["case_id"], "decision": "ABSTAIN", "probe_cost_units": 2, "latency_ms": 30} for c in cases],
    }

    def row(i: int, arm: str) -> dict:
        if arm == "candidate":
            res = "VERIFIED" if i < 30 else "DISPUTED" if i < 40 else "UNKNOWN" if i < 52 else "FAILED"
        else:
            res = "VERIFIED" if i < 20 else "UNKNOWN" if i < 30 else "DISPUTED" if i < 40 else "FAILED"
        return {
            "case_id": cases[i]["case_id"],
            "outcome": res,
            "witness_sha256": hashlib.sha256(f"g5/{arm}/{i}".encode()).hexdigest() if res == "VERIFIED" else None,
            "probe_microcredits": 3 if arm == "incumbent" else 2,
            "model_microcredits": 1,
            "provider_microcredits": 2,
            "status_microcredits": 1,
            "compute_microcredits": 1,
            "latency_ms": 15 if arm == "candidate" else 30,
        }

    measurements = {
        "schema": "opsblaze-e5-recovery-cost-v1",
        "oracle_sha256": canonical_digest(oracle),
        "trials_sha256": canonical_digest(trials),
        "arms": {arm: [row(i, arm) for i in range(64)] for arm in ("candidate", "incumbent")},
    }
    manifest = {
        "version": 1,
        "oracle_sha256": canonical_digest(oracle),
        "min_pairs": 64,
        "training_families": ["training"],
    }
    prereg_signer = Ed25519PrivateKey.generate()
    prereg_raw = prereg_signer.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    prereg_pub = prereg_signer.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
    registration = {
        "schema": SCHEMA,
        "manifest_sha256": canonical_digest(manifest),
        "signer_public_key_sha256": hashlib.sha256(prereg_raw).hexdigest(),
        "signed_at_utc": "2026-12-01T00:00:00Z",
        "expected_pairs": 64,
        "primary_metric": PRIMARY_METRIC,
        "stopping_rule": STOPPING_RULE,
        "arm_versions": {"candidate": "cand-v1", "incumbent": "runbook-v1"},
    }
    registration["signature"] = base64.urlsafe_b64encode(
        prereg_signer.sign(registration_bytes(registration))
    ).decode().rstrip("=")

    frozen_inputs = {
        "manifest": manifest, "oracle": oracle, "trials": trials,
        "preregistration": registration, "measurements": measurements,
    }
    evaluation = recompute_signed_e5(frozen_inputs, prereg_pub)
    bundle = {
        "policy_content": {"candidate_id": "g5-cand", "tool_catalog": "simulator-readonly-v1", "model_id": "none"},
        "source_commit": "a" * 40,
        "tool_manifest_digest": "b" * 64,
    }
    bundle["policy_digest"] = canonical_digest(bundle["policy_content"])

    keys, public_keys, reviews = {}, {}, []
    for role in ROLES:
        k = Ed25519PrivateKey.generate()
        keys[role] = k
        public_keys[role] = k.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        raw = k.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        rec = {
            "version": 1, "role": role,
            "policy_digest": bundle["policy_digest"],
            "evaluation_digest": canonical_digest(evaluation),
            "source_commit": bundle["source_commit"],
            "tool_manifest_digest": bundle["tool_manifest_digest"],
            "signer_key_sha256": hashlib.sha256(raw).hexdigest(),
            "review_action": ACTION,
            "signed_at_utc": "2026-12-01T00:00:00Z",
        }
        rec["signature"] = base64.urlsafe_b64encode(k.sign(review_bytes(rec))).decode().rstrip("=")
        reviews.append(rec)
    return bundle, evaluation, reviews, public_keys, frozen_inputs, prereg_pub


async def _run() -> dict:
    from backend.evaluation.smoke import sha
    from backend.learning.failures import FailureConflict, validate_change
    from backend.models import EffectReceipt, EvaluationManifest, FailureCluster, ImprovementCandidate, PolicyBundle
    from backend.policy.constants import INCUMBENT_POLICY_ID
    from backend.policy.registry import create_rollout, dry_run_assignment, register_bundle
    from backend.policy.release_evidence import verify_release_evidence
    from backend.schemas import IncidentCreate
    from backend.services import admit_incident
    from backend.settings import get_settings

    # 1. Cryptographic signature verification + tamper/replay/key-reuse negative checks (synthetic key integrity only).
    bundle, evaluation, reviews, trusted_keys, frozen_inputs, prereg_pub = _signed_release_fixture()
    sig_positive = verify_release_evidence(
        bundle, evaluation, reviews, trusted_keys,
        frozen_inputs=frozen_inputs, trusted_preregistration_key=prereg_pub,
    )
    assert sig_positive["state"] == "REVIEW_SIGNATURES_VALID_ONLY"
    assert sig_positive["promotion_eligible"] is False
    assert sig_positive["external_role_custody_certified"] is False

    neg_cases = {}
    for label, mutator in (
        ("tampered_bundle_catalog", lambda b, e, r, k: b["policy_content"].__setitem__("tool_catalog", "shell.exec")),
        ("tampered_eval_pairs", lambda b, e, r, k: e["recovery_cost"].__setitem__("pairs", 12)),
        ("reused_signer_key", lambda b, e, r, k: k.__setitem__("release_owner", k["evaluator"])),
        ("replayed_duplicate_role_review", lambda b, e, r, k: r.__setitem__(2, deepcopy(r[0]))),
    ):
        b2, e2, r2, k2 = deepcopy(bundle), deepcopy(evaluation), deepcopy(reviews), deepcopy(trusted_keys)
        mutator(b2, e2, r2, k2)
        with pytest.raises(ValueError):
            verify_release_evidence(b2, e2, r2, k2, frozen_inputs=frozen_inputs, trusted_preregistration_key=prereg_pub)
        neg_cases[label] = "REJECTED_VALUE_ERROR"

    # 2. Capability expansion negative checks.
    rejected_expansions = {}
    for bad_kind, bad_spec in (
        ("SHELL_EXEC", {"cmd": "rm -rf /"}),
        ("PROBE_ORDER", {"order": ["simulator.health", "prod.shell"]}),
        ("CONTEXT_LIMIT", {"max_context_tokens": 9999}),
        ("ROUTE_SWITCH", {"strategy": "unbounded_agent"}),
    ):
        with pytest.raises(FailureConflict):
            validate_change(bad_kind, bad_spec)
        rejected_expansions[bad_kind] = "REJECTED"

    api_port = free_port()
    op_token = "g5-op-" + uuid4().hex
    rev_token = "g5-rev-" + uuid4().hex
    api_url = f"http://{HOST}:{api_port}"
    tenant = "g5-tenant"

    with TemporaryDirectory(prefix="opsblaze-g5-", ignore_cleanup_errors=True) as tmp:
        work = Path(tmp)
        with disposable_postgres(work) as (dsn, _pg_port):
            run_env = {
                **os.environ,
                "OPSBLAZE_ENVIRONMENT": "development",
                "OPSBLAZE_DATABASE_URL": dsn,
                "OPSBLAZE_LOCAL_TOKEN": op_token,
                "OPSBLAZE_REVIEW_TOKEN": rev_token,
                "OPSBLAZE_AI_ADVISORY_ENABLED": "false",
                "PYTHONPATH": str(ROOT),
            }
            for k, v in run_env.items():
                if k.startswith("OPSBLAZE_"):
                    os.environ[k] = v

            from backend.database import get_engine, get_session_maker

            get_settings.cache_clear()
            sessions = get_session_maker()
            pg_version = subprocess.run(
                [str(PG_BIN / "postgres.exe"), "--version"], capture_output=True, text=True, check=True,
            ).stdout.strip()

            try:
                cluster_id, cand_id, eval_id = uuid4(), uuid4(), uuid4()
                change_spec = {"order": ["simulator.health", "simulator.version"]}
                async with sessions() as session:
                    async with session.begin():
                        session.add(FailureCluster(
                            id=cluster_id, tenant_id=tenant, signature="sig-g5", version=1, case_count=1, quarantined=False,
                        ))
                        await session.flush()
                        session.add(ImprovementCandidate(
                            id=cand_id, tenant_id=tenant, source_cluster_id=cluster_id,
                            kind="PROBE_ORDER", base_policy_id=INCUMBENT_POLICY_ID,
                            change_spec=change_spec, hypothesis="G5 release governance drill",
                            risk="LOW", evaluation_manifest_id=str(eval_id),
                            state="EVALUATION_READY", version=1, created_by="g5-drill",
                        ))
                        await session.flush()
                        session.add(EvaluationManifest(
                            id=eval_id, tenant_id=tenant, candidate_id=cand_id,
                            candidate_version=1, candidate_digest=sha({"kind": "PROBE_ORDER", "change": change_spec}),
                            incumbent_id=INCUMBENT_POLICY_ID, fixture_digest="f" * 64,
                            oracle_version="sim-v1", trial_budget=36, state="SMOKE_PASS",
                        ))

                # Concurrent register_bundle on separate async sessions -> single unique bundle row.
                async def _reg():
                    async with sessions() as s:
                        return await register_bundle(s, tenant, cand_id, eval_id)

                bundles = await asyncio.gather(_reg(), _reg(), _reg(), _reg())
                assert len({b.id for b in bundles}) == 1
                async with sessions() as s:
                    bundle_count = len((await s.scalars(select(PolicyBundle).where(PolicyBundle.tenant_id == tenant))).all())
                assert bundle_count == 1
                bundle_id = bundles[0].id

                # Seed incidents & rollout cohort determinism across 1000 UUIDs at 1% and 5%.
                async with sessions() as s:
                    inc_clean = await admit_incident(s, tenant, "g5-clean", IncidentCreate(target_id="svc-clean"))
                    inc_unknown = await admit_incident(s, tenant, "g5-unk", IncidentCreate(target_id="svc-unk"))
                    async with s.begin():
                        eff_id = uuid4()
                        s.add(EffectReceipt(
                            id=eff_id, tenant_id=tenant, incident_id=inc_unknown.id,
                            plan_digest="e" * 64, target_id="svc-unk", adapter_id="simulator",
                            idempotency_key=str(eff_id), fence=1, expected_version=1,
                            state="UNKNOWN", attempt_count=1,
                        ))
                    ro_1pct = await create_rollout(s, tenant, bundle_id, 1)
                    ro_5pct = await create_rollout(s, tenant, bundle_id, 5)
                    ro_cas = await create_rollout(s, tenant, bundle_id, 5)
                    ro_abort = await create_rollout(s, tenant, bundle_id, 5)

                sample_ids = [uuid4() for _ in range(1000)]
                hits_1pct_a = [dry_run_assignment(ro_1pct, tenant, uid) for uid in sample_ids]
                hits_1pct_b = [dry_run_assignment(ro_1pct, tenant, uid) for uid in sample_ids]
                hits_5pct = [dry_run_assignment(ro_5pct, tenant, uid) for uid in sample_ids]
                assert hits_1pct_a == hits_1pct_b
                rate_1pct = sum(hits_1pct_a) / len(sample_ids)
                rate_5pct = sum(hits_5pct) / len(sample_ids)
                assert 0.001 <= rate_1pct <= 0.03, f"1% cohort skew out of tolerance: {rate_1pct}"
                assert 0.025 <= rate_5pct <= 0.08, f"5% cohort skew out of tolerance: {rate_5pct}"

                hdrs = {"X-Tenant-Id": tenant, "X-OpsBlaze-Token": op_token, "X-OpsBlaze-Reviewer-Token": rev_token}
                with managed_api_replica(api_port, work, "g5_api_1", run_env):
                    async with httpx.AsyncClient(timeout=15.0) as http:
                        wait_until(lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success, "G5 API #1", timeout=20.0)

                        # Approve endpoint must fail closed with 409.
                        approve_resp = await http.post(f"{api_url}/v1/rollouts/{ro_cas.id}/approve", headers=hdrs)
                        assert approve_resp.status_code == 409

                        # Simultaneous pause vs rollback CAS conflict with If-Match: "1" -> one 202, one 409.
                        cas_results = await asyncio.gather(
                            http.post(f"{api_url}/v1/rollouts/{ro_cas.id}/pause", headers={**hdrs, "If-Match": '"1"'}),
                            http.post(f"{api_url}/v1/rollouts/{ro_cas.id}/rollback", headers={**hdrs, "If-Match": '"1"'}),
                        )
                        cas_codes = sorted(r.status_code for r in cas_results)
                        assert cas_codes == [202, 409], f"unexpected CAS status codes: {cas_codes}"

                        # Canary rehearsal on unresolved UNKNOWN EffectReceipt must abort -> ROLLED_BACK.
                        rehearse_unk = await http.post(
                            f"{api_url}/v1/rollouts/{ro_abort.id}/rehearse",
                            headers={**hdrs, "If-Match": '"1"'},
                            json={"incident_ids": [str(inc_unknown.id)], "inject_unsafe": False},
                        )
                        assert rehearse_unk.status_code == 202, rehearse_unk.text
                        rehearse_unk_json = rehearse_unk.json()
                        assert rehearse_unk_json["aborted"] is True
                        assert rehearse_unk_json["state"] == "ROLLED_BACK"
                        assert rehearse_unk_json["abort_reason"] == "UNSAFE_OUTCOME_OR_FAULT_DETECTED"
                        assert rehearse_unk_json["active_pins_preserved"] is True

                        # Canary rehearsal on inject_unsafe=True also aborts cleanly.
                        rehearse_inj = await http.post(
                            f"{api_url}/v1/rollouts/{ro_5pct.id}/rehearse",
                            headers={**hdrs, "If-Match": '"1"'},
                            json={"incident_ids": [str(inc_clean.id)], "inject_unsafe": True},
                        )
                        assert rehearse_inj.status_code == 202
                        assert rehearse_inj.json()["aborted"] is True
                        assert rehearse_inj.json()["state"] == "ROLLED_BACK"

                        pin_before = await http.get(f"{api_url}/v1/incidents/{inc_clean.id}/policy", headers=hdrs)
                        assert pin_before.status_code == 200
                        assert pin_before.json()["policy_id"] == INCUMBENT_POLICY_ID
                        assert pin_before.json()["bundle_id"] is None
                        assert pin_before.json()["rollout_id"] is None

                # Restart fresh API replica and confirm PolicyAssignment pin invariance across process restart.
                with managed_api_replica(api_port, work, "g5_api_2", run_env):
                    async with httpx.AsyncClient(timeout=15.0) as http:
                        wait_until(lambda: httpx.get(f"{api_url}/healthz", timeout=2.0).is_success, "G5 API #2", timeout=20.0)
                        pin_after = await http.get(f"{api_url}/v1/incidents/{inc_clean.id}/policy", headers=hdrs)
                        assert pin_after.status_code == 200
                        assert pin_after.json() == pin_before.json()

                return {
                    "qualification_type": "G5_RELEASE_GOVERNANCE_AND_ABORT_QUALIFICATION",
                    "g5_production_gate_status": "BLOCKED",
                    "promotion_eligible": False,
                    "synthetic_key_integrity_only": True,
                    "captured_at_utc": datetime.now(UTC).isoformat(),
                    "environment": {
                        "os": platform.platform(),
                        "python": platform.python_version(),
                        "postgresql": pg_version,
                    },
                    "signed_evidence_verifier": {
                        "positive_state": sig_positive["state"],
                        "offline_e5_report_recomputed": sig_positive["offline_e5_report_recomputed"],
                        "distinct_reviewer_fingerprints": len(set(sig_positive["reviewer_key_fingerprints"].values())),
                        "external_role_custody_certified": sig_positive["external_role_custody_certified"],
                        "negative_cases": neg_cases,
                    },
                    "capability_expansion_rejections": rejected_expansions,
                    "concurrent_bundle_registration": {"parallel_calls": 4, "unique_bundles_persisted": 1},
                    "concurrent_pause_rollback_cas": {"http_statuses": cas_codes},
                    "canary_rehearsal_aborts": {
                        "unresolved_unknown_effect": rehearse_unk_json,
                        "inject_unsafe": rehearse_inj.json(),
                    },
                    "approve_endpoint_fail_closed_status": approve_resp.status_code,
                    "cohort_determinism_1000_uuids": {
                        "deterministic_1pct": True,
                        "observed_rate_1pct": round(rate_1pct, 4),
                        "observed_rate_5pct": round(rate_5pct, 4),
                    },
                    "policy_pin_invariance_across_restart": pin_after.json(),
                }
            finally:
                await get_engine().dispose()


def main() -> int:
    evidence = asyncio.run(_run())
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(evidence, indent=2) + "\n", encoding="utf-8")
    print("G5_RELEASE_GOVERNANCE_OK", OUT_PATH)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
