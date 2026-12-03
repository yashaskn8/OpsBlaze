# Enterprise Production Gates (`G1–G6`) Closure & Operator Handoff

Truthful accounting of software qualification vs independent acceptance blockers on branch `main` (pushed CI baseline `9847edf02a30671561b4495eaa64a610d9e35ea8`, [`47036742110`](https://github.com/yashaskn8/OpsBlaze/actions/runs/47036742110) `11/11` `success`, plus local staging OIDC, PG16/Temporal, and live RepoLens runs). External gates `G1–G6` and `P2-08` are **never** self-certified inside CI or local sandboxes and remain **`BLOCKED`** (`MANUAL PENDING` for `P2-08`) on [`yashaskn8/OpsBlaze#1`](https://github.com/yashaskn8/OpsBlaze/issues/1).

## 1. G1–G6 & Acceptance Status Matrix

| Gate / ID | Contractual Scope | Engineering Status | Acceptance Disposition | Independent Acceptance Packet & Remaining External Action |
|---|---|---|---|---|
| **G1** | **Identity-provider integration and governance** | `IMPLEMENTED` / `TESTED` (`provider_preflight`, PKCE `S256`, JWKS rotation, 2-replica PG16 revocation in [`staging_oidc_qualification.json`](staging_oidc_qualification.json)) | **`BLOCKED`** | [`G1_IDP_ACCEPTANCE_PACKET.md`](acceptance-packets/G1_IDP_ACCEPTANCE_PACKET.md) — Requires real staging IdP & independent Identity Admin + Security Reviewer sign-off. |
| **G2** | **External target adapter qualification** | `IMPLEMENTED` / `TESTED` (14 failure scenarios offline verifier `LAB_PASS`, read-only RepoLens boundary `auto_execute=false`) | **`BLOCKED`** | [`G2_ADAPTER_ACCEPTANCE_PACKET.md`](acceptance-packets/G2_ADAPTER_ACCEPTANCE_PACKET.md) — Requires authorized external provider sandbox & 3 distinct Ed25519 signers. |
| **G3** | **Multi-host recovery, restore and operational reliability** | `IMPLEMENTED` / `PARTIALLY VERIFIED` (59/59 PG16 `pg_e2e`, CI `47036742110` paired PG+Temporal restore RTO `1,099 ms` / RPO `<= 884 ms` / `0` loss, recovery audit) | **`BLOCKED`** | [`G3_MULTIHOST_RESTORE_PACKET.md`](acceptance-packets/G3_MULTIHOST_RESTORE_PACKET.md) — Requires >= 2 independently inventoried physical/virtual hosts & platform-owner sign-off. |
| **G4 / E4-07** | **Protected independent held-out E5 evaluation & custody** | `IMPLEMENTED` / `PARTIALLY VERIFIED` (Offline E5 verifier, Track A `5/5` live RepoLens faults in [`live_fault_evaluation.json`](repolens-integration/live_fault_evaluation.json), 16 synthetic regression scenarios) | **`BLOCKED`** | [`G4_E407_EVALUATION_PACKET.md`](acceptance-packets/G4_E407_EVALUATION_PACKET.md) — Requires independent evaluator owning sealed held-out oracle & preregistered E5 `verified_recovery_per_total_cost`. |
| **G5** | **Signed human-controlled E6 release** | `IMPLEMENTED` / `TESTED` (3-role Ed25519 offline verifier, immutable digests, `promotion_eligible=false`) | **`BLOCKED`** | [`G5_E6_RELEASE_PACKET.md`](acceptance-packets/G5_E6_RELEASE_PACKET.md) — Requires prerequisite G1–G4/G6 completion + 3 independent human signatures & staged canary review. |
| **G6** | **Cross-cutting production release** | `IMPLEMENTED` / `PARTIALLY VERIFIED` (Static scans, CodeQL, SBOM, `npm audit`, retention/SSE tests, `packaged-accessibility.mjs` `PASS`) | **`BLOCKED`** | [`G6_CROSS_CUTTING_PACKET.md`](acceptance-packets/G6_CROSS_CUTTING_PACKET.md) — Requires independent pentest, privacy/purge audit, multi-replica SSE load & final sign-off. |
| **P2-08** | **Manual screen-reader acceptance** | `IMPLEMENTED` (`COMPLETE_AUTOMATABLE_SOFTWARE`) | **`MANUAL PENDING`** | [`P2_08_SCREEN_READER_PACKET.md`](acceptance-packets/P2_08_SCREEN_READER_PACKET.md) — Requires human Windows Narrator / NVDA spoken-output check on built UI. |

## 2. Verification & Consistency Runbook

Run from repository root (`OpsBlaze/`):
- `.venv\Scripts\python.exe scripts/check_migrations.py` (`61` migrations)
- `.venv\Scripts\python.exe scripts/check_secrets.py` (`0` findings)
- `.venv\Scripts\python.exe scripts/check_qualification_evidence.py` (`0` contradictions)
- `.venv\Scripts\ruff.exe check --select F,W,B023,ISC004 backend tests scripts`
- `.venv\Scripts\lint-imports.exe` (`6 kept, 0 broken`)
- `node frontend/node_modules/dependency-cruiser/bin/dependency-cruiser.mjs --config frontend/.dependency-cruiser.cjs frontend/src` (`0` violations)
- `npm --prefix frontend run build` and `node frontend/tests/packaged-accessibility.mjs` (`PASS`)
