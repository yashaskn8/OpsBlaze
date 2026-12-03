# G4 / E4-07 Independent Acceptance Packet — Protected Held-Out E5 Evaluation Custody

- **Gate IDs**: `G4` & `E4-07` ([`docs/production-acceptance-gates.md`](../../production-acceptance-gates.md)) | **Tracker**: [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1)
- **Current Acceptance Disposition**: **`BLOCKED`** (Engineering Status: `IMPLEMENTED` / `PARTIALLY VERIFIED` locally; sealed E5 custody absent)
- **Independent Owners Required**: Independent Evaluation Owner (distinct from candidate author) + Independent Reviewer

## 1. Local Evaluation & Operational Evidence Verified
- **Preregistration & E5 Verifier**: [`backend/evaluation/preregistration.py`](../../../backend/evaluation/preregistration.py), `heldout.py`, `recovery_cost.py`, `tests/test_preregistration.py`, `tests/test_recovery_cost.py`.
- **Track A Genuine Live Runtime RepoLens Evaluation** ([`live_fault_evaluation.json`](../repolens-integration/live_fault_evaluation.json)): `5/5` opaque live cases (`CASE-01`..`CASE-05`: real `index_snapshots` table disruption + restore, Loki/Collector outage + restore, benign traffic burst, process stop/restart, concurrent fault) matched with `0` unsupported conclusions.
- **Deterministic Synthetic Regression (`synthetic_deterministic`)** ([`evaluation_results.json`](../repolens-integration/evaluation_results.json)): `16` frozen scenarios -> Detection F1 `1.0`, `dependency_sustained_shift` Top-1 `1.0` (`13/13`) vs `sustained_shift` baseline `0.6923` (`9/13`, MRR `0.8205`). Explicitly classified as synthetic regression, NOT held-out E5 proof.

## 2. Required External Actions Before G4 / E4-07 Can Leave `BLOCKED`
1. Independent Evaluation Owner creates and retains **sealed** held-out corpus (`manifest`, `oracle`, paired `trials`, negative controls, memory ablations, prompt-injection & model-outage cases) with Ed25519 preregistration signed **prior to label disclosure**.
2. Run blinded equal-budget arms measuring primary contractual metric **`verified_recovery_per_total_cost`** (including `UNKNOWN`/`DISPUTED` outcomes and actual compute/status costs).
3. Verify zero overlapping uncertainty intervals (`INCONCLUSIVE` must never pass) and obtain independent reviewer sign-off (never self-issued or session-generated keys).
