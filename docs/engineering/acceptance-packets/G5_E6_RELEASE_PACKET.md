# G5 Independent Acceptance Packet — Signed Human-Controlled E6 Release

- **Gate ID**: `G5` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `TESTED` offline release verifier; live promotion disabled)
- **Independent Owners Required**: Evaluation Owner + Security Reviewer + Release Owner (3 distinct externally pinned Ed25519 keys)

## 1. Local Engineering Evidence Verified
- **Staging Release Lifecycle, Concurrency & Abort Drills** ([`g5_release_governance_drill.py`](../../../scripts/g5_release_governance_drill.py) -> [`g5_release_governance_evidence.json`](../g5_release_governance_evidence.json)):
  - Verifies synthetic-key 3-authority Ed25519 signature integrity + 4 tamper/reuse/replay rejections (`external_role_custody_certified=false`), capability-expansion rejections (`validate_change`), 4-way concurrent `register_bundle` uniqueness (`1` row), simultaneous `pause`/`rollback` CAS (`[202, 409]`), `1000`-UUID cohort determinism (`0.003` at 1%, `0.055` at 5%), active `PolicyAssignment` pin invariance across API restart, `/approve` fail-closed (`409`), and live `rehearse_simulator_canary` aborting to `ROLLED_BACK` on both `inject_unsafe=True` and unresolved `EffectReceipt(state="UNKNOWN")` (fixed in [`backend/policy/registry.py`](../../../backend/policy/registry.py)).
- **Code & Verifier**: [`backend/policy/release_evidence.py`](../../../backend/policy/release_evidence.py), `backend/policy/`, `tests/test_release_evidence.py`, `tests/test_policy_drafts.py`, `tests/test_release_profiles.py`.
- Recomputes full sealed E5 outcomes from raw files, enforces exact digest binding across `policy_digest`, `evaluation_digest`, `tool_manifest_digest`, and `source_commit`, and keeps `POST /v1/rollouts/{id}/approve` fail-closed (`promotion_eligible = false`, `Settings.live_policy_promotion` rejected by validator).

## 2. Required External Actions Before G5 Can Leave `BLOCKED`
1. Complete prerequisites **G1**, **G2**, **G3**, **G4 / E4-07**, and **G6**.
2. Collect three independent human Ed25519 signatures (Evaluation Owner, Security Reviewer, Release Owner) over the exact candidate Git SHA, frozen policy, E5 report, and tool manifest.
3. Verify staged shadow -> bounded canary -> active rollout transition with abort/kill-switch, concurrent admission/rollback, controller restart, cohort skew, and `UNKNOWN`-abort drills before authorizing any promotion.
