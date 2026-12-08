# OpsBlaze Final Release Boundary (Community vs Enterprise)

## 1. Release Readiness Separation

| Release Tier | Status | What Is Qualified & Authorized | What Remains Prohibited / Blocked |
|---|---|---|---|
| **Community Edition (Read-Only + Simulator Lab)** | `PASSED` (subject to final CI pass on candidate SHA) | Local/self-hosted read-only operational investigation (`operational_gateway` + `causal_engine`), native PostgreSQL 16 + Temporal durable workflows, governed budgets/capabilities/redaction/SHA-256 provenance, human-review workbench (`NEEDS_REVIEW`, `auto_execute=false`), and disposable simulator recovery drills. | **No** external target mutations, **no** live policy promotion, **no** claim of independent third-party evaluation or production multi-host HA. |
| **Enterprise Production (Live Effects & Policy Promotion)** | `BLOCKED` | Offline verifiers, hardened runtime safety invariants, systemd unit templates, and acceptance packets prepared for independent review. | **G1–G6 remain `BLOCKED`** and **`P2-08` remains `MANUAL PENDING`**. External effects and live policy promotion stay hard-disabled (`external_effects_enabled=false`, `promotion_eligible=false`, `POST /v1/rollouts/{id}/approve` fail-closed). |

## 2. Independent Reviewer Prerequisites & Signing Instructions (G1–G6)

Never generate substitute keys or mark any gate `PASS` from CI output alone. Each gate requires externally witnessed evidence pinned to the exact candidate git commit SHA and Alembic head (`0062_route_risk_band_width`):

1. **G1 (Identity Provider — `BLOCKED`)**:
   - Local native OIDC lab verified via `scripts/g1_standalone_idp_qualification.py` (`oidc-provider@9.16.0`, Chromium PKCE `S256`, JWKS rotation, 2-replica PG16 revocation).
   - **External requirement**: Configure the organization's real HTTPS OIDC IdP (distinct API & security-event audiences, RS256, PKCE `S256`), execute live browser login + key rotation + signed revocation delivery across replicas, and obtain Identity Admin + Security Reviewer sign-off per `docs/engineering/acceptance-packets/G1_IDP_ACCEPTANCE_PACKET.md`.
2. **G2 (External Adapter — `BLOCKED`)**:
   - External effects remain disabled; only read-only authorized operational collection (`ops.*`) and disposable simulator conformance (`18/18`) are enabled.
   - **External requirement**: Execute the 14 external failure scenarios against an authorized disposable provider sandbox proving atomic provider-side fencing, verify raw trace digests with the offline G2 verifier, and collect 3 distinct externally pinned Ed25519 signatures (provider witness, security reviewer, release owner) per `docs/engineering/acceptance-packets/G2_ADAPTER_ACCEPTANCE_PACKET.md`.
3. **G3 (Multi-Host Reliability & Restore — `BLOCKED`)**:
   - Single-host native PG16 + persistent Temporal fault, load, recovery-audit, and paired restore drills pass locally and in GitHub Actions. No genuinely separate physical/virtual Linux hosts are available in this environment.
   - **External requirement**: Deploy across `>= 2` independently inventoried Linux hosts with PostgreSQL-backed Temporal HA and managed backups, run OS-kill & isolated-network restore drills, and record hardware/RPO/RTO/p99 sign-off per `docs/engineering/acceptance-packets/G3_MULTIHOST_RESTORE_PACKET.md`.
4. **G4 (Independent Held-Out Evaluation — `BLOCKED`)**:
   - Reproducible evaluation bundle: `OPSBLAZE_CAUSAL_ENGINE_EVALUATION.json`, `OPSBLAZE_DEFENSIVE_RUNTIME_QUALIFICATION.json`, `OPSBLAZE_ENGINE_FREEZE_MANIFEST.json`, and `scripts/causal_engine_r12_evaluation.py`. Independent generalization is explicitly `NOT_MEASURED`.
   - **External requirement**: An evaluation owner distinct from the candidate author must hold the sealed held-out oracle, sign the preregistration manifest with an externally pinned Ed25519 key **before** label disclosure, run blinded equal-budget & budget-sensitivity trials, and verify the aggregate report digest per `docs/engineering/acceptance-packets/G4_E407_EVALUATION_PACKET.md`.
5. **G5 (Signed E6 Policy Release — `BLOCKED`)**:
   - **External requirement**: Only after G1–G4 and G6 pass, pin the immutable policy bundle digest, verified E5 report digest, tool-manifest digest, and candidate commit SHA with **three distinct externally pinned Ed25519 keys** (evaluation owner, security reviewer, release owner) and validate via the offline G5 verifier before any shadow -> bounded canary transition (`docs/engineering/acceptance-packets/G5_E6_RELEASE_PACKET.md`).
6. **G6 (Cross-Cutting Production Security & Compliance — `BLOCKED`)**:
   - Local regression gates passed: `ruff`, `bandit -ll`, `lint-imports` (`6/6`), `depcruise` (`0`), migrations (`62`), secrets (`0`), qualification evidence consistency (`0`), `59/59` frontend contracts, `packaged-accessibility.mjs`, and `p208-approval-a11y.mjs`.
   - **External requirement**: Independent penetration testing, external privacy/retention/backup-purge audit, and final release owner sign-off per `docs/engineering/acceptance-packets/G6_CROSS_CUTTING_PACKET.md`.

## 3. P2-08 Manual Screen-Reader Checklist (Human Operator — `MANUAL PENDING`)

Build and start the packaged console (`npm --prefix frontend run build`, then serve built UI), launch **Windows Narrator** (`Win+Ctrl+Enter`) or **NVDA** in Edge/Chromium at `1280x900` and `320x680`, and record PASS/FAIL + spoken transcripts for each item:

1. **Landmarks & skip link**: Tab from page top -> confirm "Skip to snapshot" (or primary skip link) is announced and moves keyboard focus into the active workspace main landmark without scrolling horizontally.
2. **Navigation & workspace switching**: Arrow/Tab through all 11 primary navigation destinations -> confirm current page (`aria-current`) and workspace heading announcement on activation.
3. **Incident drawer focus & Escape**: Open an incident from the Incidents register -> confirm dialog title announcement, independent drawer scroll without moving the background workspace, `Escape` closes the drawer and restores focus to the triggering incident button.
4. **Competing hypotheses & evidence citations (R08/R09)**: In the Investigation panel, verify the screen reader explicitly distinguishes:
   - `supported` / `root cause` vs `candidate` / `symptom` vs `refuted (contradicted by observation)` vs `insufficient evidence (unconfirmed, not disproven)`.
   - Activating a supporting/counterevidence citation link expands the evidence `<details>` group and announces the focused evidence excerpt.
   - Read-only recovery recommendations announce as advisory only (no execute button present).
5. **Approval decision flow (`AWAITING_APPROVAL`, conflict `409`, expired grant)**: Trigger Approve/Reject and stale-version conflict -> confirm `role="status"` live region announces outcome/conflict clearly without losing keyboard focus.
6. **Stream loss & handoff**: Simulate SSE disconnection -> confirm status announcement states writes are disabled until authoritative snapshot reconnects, and operator handoff guidance remains readable after reload.

Record tester identity, OS/AT version, candidate SHA, and pass/fail notes in `docs/engineering/acceptance-packets/P2_08_SCREEN_READER_PACKET.md` before changing `P2-08` from `MANUAL PENDING`.
