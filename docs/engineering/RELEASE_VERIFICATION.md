# Release Verification & Decision Summary

## Community candidate 0.1.0

The source checkpoint `77f182b0ad2f4b91b315b00486d657a1214c81d6` passed all ten Linux CI jobs, including native PostgreSQL, Temporal replay, dependency checks and production artifact assembly. The simulator workbench supports incident admission, read-only investigation, human review, evidence inspection and replay. This checkpoint added pinned model tool calls, evidence validation before spend, accounting for rejected model responses and deadline enforcement on the final probe. [Exact source and CI evidence](https://github.com/yashaskn8/OpsBlaze/actions/runs/46240109764)

External effects and live policy promotion are disabled. Provider-assisted recovery efficacy, multi-host recovery and independent qualification remain open. The Community manual accessibility item requires spoken approvals, rejections, expiry and conflicts. The checklist in subsequent candidate archives records the scope, evidence freshness and acceptance criterion for each of the 268 in-scope rows. [External gates](../production-acceptance-gates.md) · [Model authority and data disclosure](ADVISORY_REGISTER.md)

### Blueprint traceability

On November 29, 2026, the local source PDF matched the SHA-256 in the original audit. Its 112 pages include the 20 capability sections on pages 12–80. Direct comparison confirmed each section heading on the cited opening page. The repository links 176 audit anchors to 193 unique original Omega rows. The appendix material, cross-volume constraints and semantic completeness of the decomposition still require reviewer judgment.

With `pypdf` installed in a verification environment, run `python scripts/check_blueprint_trace.py PATH_TO_ORIGINAL_PDF` to reproduce the digest, section and identity checks. The report prints page ranges and the individual child IDs. The PDF is supplied separately.

Generate the candidate checklist with `python scripts/release_requirements.py --checklist --source-commit FULL_GIT_SHA`. The packaged copy is `OPSBLAZE_CHECKLIST.md`. Engineering evidence can advance verification. Formal acceptance and external G1–G6 predicates have their own fields.

Candidate archives also include `OPSBLAZE_EXECUTED_TESTS.json`. It links ledger references to executed tests and records each test report’s source commit and digest. A file reference can contain several unrelated tests. Use the row’s engineering evidence for reviewed assertions and the checklist criterion to identify remaining coverage.

The full checklist includes the source anchor, both evidence criteria, implementation and runtime references, reviewer requirements, and residual evidence for every in-scope row. To include the exact candidate’s Python test index, pass `--executed-tests PATH_TO_INDEX` with `--source-commit FULL_GIT_SHA`. The command rejects an index for a different commit or scope. The license row remains in the JSON inventory with its exclusion status.

The clean-runner job verifies the GitHub provenance and checksums, installs the wheel and hashed dependencies from the archive, and uses native PostgreSQL and Temporal. It checks migrations, health, readiness, anonymous denial, separate reviewer credentials and the independent simulator postcondition. Its evidence reports the archive digest, source commit, environment and checks under `candidate-install-evidence`. Linux systemd supervision, spoken-output acceptance and external production evidence retain their separate criteria.

The decisions governing the candidate’s persistence, service isolation, approval authority and model egress are recorded in the Community architecture decisions. [Architecture decisions](ARCHITECTURE_DECISIONS.md)

The `temporal-test-evidence` artifact includes the pinned history replay timing for the approve, reject and cancel cases. The offline command measures elapsed time around each SDK replay after archive validation. The first case can include SDK startup time. The measurements describe the synthetic fixtures on that runner.

The incident worker replaces exception messages and details before reporting activity failures to Temporal. The native retry regression verifies that the three-attempt ceiling and a non-retryable denial survive the boundary. Evidence views record the authenticated reader's pseudonym and scoped record IDs. Coverage returned by the lifecycle endpoint counts investigation-step and plan records whose citations all resolve inside the incident. When a bounded read is incomplete, the coverage counts are null.

Manual investigation requests use an incident version and one reserved step. The dispatcher starts a separate read-only Temporal workflow under the outbox intent identity. A superseded request cannot spend a probe, and a duplicate dispatch resolves to the original workflow. Results remain scoped to the incident's evidence and investigation history. Requests queued before step fencing was added require a fresh operator request.

Native PostgreSQL serializes rate decisions by tenant and tool, and holds one of the target's observation slots until the probe transaction ends. The contention and timeout tests use disposable data. A denied request does not extend the rate window. The incident metrics endpoint reports the durable advisory reservation and provider-reported usage separately from hypothesis step counters.

The operator handoff action moves a pre-decision incident to `NEEDS_REVIEW` and commits its signal intent in the same transaction. The durable intent records the scoped evidence IDs, authenticated actor and typed reason. A start or signal retry is resolved against the original workflow. The action never authorizes a simulator effect and is refused once a review decision or effect execution has started.

Migration 0057 retains the typed handoff reason on the incident and backfills recognized reasons from existing intents. The scoped workbench uses that code to restore read-only guidance after reload. Free-form operator notes and custom steps stay in the original action response. The packaged browser regression verifies this reload, keyboard evidence citations, and offline write controls at 320 and 1280 CSS pixels.

The bounded Windows SQLite/ASGI workbench workload measured snapshot p95 at 24.885 ms and notification endpoint p95 at 49.318 ms across 36 samples per endpoint and concurrency steps 1, 2 and 4. These measurements cover the controlled in-process workload. Trusted HTTPS proxies, deployed streaming and multi-replica latency still require deployment evidence.

The native restore rehearsal takes a backup while a synthetic experience capsule is eligible, then records incident and tenant revocations on the source. On the isolated restore, the verifier confirms the original capsule was eligible and replays both recorded revocations before starting the Temporal worker. It checks the scrubbed capsule fields and verifies that the normal reuse query excludes the capsule. The rehearsal covers the synthetic snapshot and its recorded revocations.

Learning health reports whether a typed simulator witness has been recorded and the age of its latest record. A human dispute alone leaves the witness status unobserved. This metric describes recorded observations in the simulator.

Learning health aggregates the authenticated tenant's records. `reuse_eligibility` counts candidates that passed current consent and outcome checks, then shows how many passed the same evidence checks used for reuse. Each page examines up to 50 candidates. Supply the returned `next_cursor` as `eligibility_cursor` to continue. Stored-valid capsules and denied consent are reported separately.

The simulator canary accepts up to 25 distinct incidents. Treat `rehearsal_elapsed_ms` as the duration of the explicit rehearsal. The legacy `added_admission_latency_ms` field carries the same value for existing clients. Admission latency requires separate workload measurement.

The fresh-runner install also tests an overload burst with the dispatcher stopped. At the configured four-incident cap, it requires four durable admissions and eight HTTP 429 responses from twelve requests. It measures admission p95 and the time to drain the burst after dispatch restarts. It verifies safe handoff on the healthy target and confirms admission recovers. The Windows run against signed archive `77f182b` measured 362 ms admission p95 and 5.53 s to drain the burst with zero unexpected effects. This profile covers a bounded loopback workload. Sustained capacity and service-level objectives need separate measurement.

### Candidate support and retirement

The support window for a Community candidate begins with its recorded release and ends when a newer Community candidate supersedes it. The current main branch and latest recorded candidate are eligible for security triage. A security fix normally ships on main and in the next candidate. Planned removals of a documented operator workflow or API receive release-note notice at least 30 days before removal. A security or data-integrity fix can require earlier withdrawal. The release notes name the replacement or recovery path and the maintenance end date when known. [Security policy](../../SECURITY.md)

The Linux CI candidate runs on Ubuntu 24.04 with Python 3.12 and Node 22 and exercises native PostgreSQL and Temporal. The Windows lab uses Python 3.12, PostgreSQL 16.16 and Temporal CLI 1.10.1 with embedded server 1.32.2 for local verification. The locked artifact pins the Temporal Python SDK. Package installation ranges express dependency compatibility. Clean-host verification and version-specific release qualification are still pending. [Python runtime lock](../../requirements-runtime.lock)

## TITAN-20 v2.0 dual-profile architecture

Design baseline `c88065af312e2d2ea52150e6b47e1e69c9baaed8` passed [all ten Linux CI jobs](https://github.com/yashaskn8/OpsBlaze/actions/runs/46041260659). The original 112-page blueprint and its SHA-256 remain the historical source. The release profile is a statement of supported scope. The existing authentication, tenant isolation, approval grant, adapter and policy-promotion checks remain their own authorities.

Community Edition uses the existing native single-host simulator, PostgreSQL, Temporal and React application. The runtime accepts the `community` profile and serves its scope at `/release-profile`. The artifact manifest is generated from the same backend module. The existing `development` and `production` environment settings still govern their current authentication and operational checks, including production-mode refusal when IdP configuration is missing. Enterprise selection fails at settings validation. Enterprise requirements and gates retain the existing external acceptance contract.

Run `python scripts/release_requirements.py --summary` for the record-derived totals. The full report includes the 176 historical blueprint anchors and the [269 OpsBlaze Omega records](../requirements-omega.json), including all 193 original children and their traceability. Each Omega row preserves the historical source and shows applicability, verification and dependencies by profile. The import checked all 269 requirement texts, acceptance criteria, classifications, priorities and verification methods against the companion checklist. The JSON records the SHA-256 of both inputs.

Record-level Community applicability after the sole authorized exclusion is 224 mandatory, 13 conditional, 8 recommended and 23 outside scope. The source's project summary listed 12 conditional and 24 outside scope. `AI-EVAL-07` is conditional and currently inactive because the grader is deterministic. Seven Enterprise-mandatory rows are recommended in Community. Historical G1–G6 dependencies remain in Enterprise. Community uses the capability references and retains explicit local/manual acceptance conditions on the corresponding atomic rows.

`SH-REL-01` remains visible as `USER_AUTHORIZED_SCOPE_EXCLUSION` and contributes no verification or acceptance credit. The candidate carries no redistribution claim. For an artifact-bound decision, run `python scripts/release_requirements.py --decision --source-commit <full-sha> --artifact <candidate.tar.gz>`. The command checks the archive's source marker and hashes the completed archive. CI uploads the decision beside the archive and checksum. The inventory assembled inside the archive is historical verification context. Zero Omega requirements have formal acceptance recorded.

New engineering evidence records include the verified commit and covered repository paths. When assembling an exact-commit inventory, the release workflow checks the history between the verified and candidate commits. A later change to a covered path, including a reverted change, marks the record `STALE`. A missing verifiable history also marks it stale. The report retains stale records for traceability and withholds their current verification credit. Use `--source-commit` with a checkout that includes the relevant history to run the same check locally.

| Community gate | Current evidence and decision |
|---|---|
| C1 Local identity and authorization | Local API, tenant isolation, distinct review credentials and refusal tests. Community acceptance pending validation of the packaged installation and operator session procedure. |
| C2 Simulator conformance | Native conformance and effect/reconciliation integration evidence. Candidate evidence is generated in the existing native CI job. |
| C3 Native reliability | Native PostgreSQL migrations, paired PostgreSQL and Temporal cold restore, Temporal worker restart and history replay. A fresh packaged installation under native supervision still requires acceptance evidence. |
| C4 AI evaluation | The deterministic comparisons and native memory ablation retain negative and inconclusive results. Model-assisted end-to-end measurement requires separate model-run evidence. |
| C5 Shadow rollout governance | Shadow assignment, simulator canary and rollback have repository tests. Live promotion is disabled. |
| C6 Community release quality | Existing automated build, security, dependency and browser gates apply. Actual spoken output for approval, rejection, expiry and conflict remains pending manual acceptance. |

Community decision remains **pending qualification**. Enterprise decision remains **blocked** under the six gates below. The build produces a candidate archive, profile and requirement reports, Python and npm dependency inputs, source commit, SHA-256 manifest and GitHub build provenance. The release artifact applies the same prerequisites as the existing simulator candidate job.

### Executed candidate evidence and limitations

- GitHub's private vulnerability reporting setting was enabled and read back as enabled for `yashaskn8/OpsBlaze`. The [security policy](../../SECURITY.md) links to that channel and defines supported versions, the acknowledgement target and coordinated disclosure. A report-delivery exercise remains pending.
- The Python 3.12 candidate uses the [build lock](../../requirements-build.lock) for the build frontend and backend and the [runtime lock](../../requirements-runtime.lock) for transitive runtime and observability packages. The optional provider SDK is available through the explicit `ai` extra. The historical audit below predates this separation. CI requires SHA-256 matches and wheels for both installations, builds with the locked backend and checks the installed candidate. A fresh Windows environment built the distribution, installed the wheel and reported no broken requirements. The negative control refused an intentionally incorrect SHA-256. The combined locked-package audit reported no known vulnerabilities. Regenerate the lockfiles using the commands in their headers.
- The release build creates a CycloneDX 1.6 `SBOM.cdx.json` from the Python runtime pins and npm's production dependency inventory. It preserves Python platform markers, checks the npm component list against `package-lock.json`, validates the final document against the CycloneDX schema, and adds its digest to `SHA256SUMS`. The downloaded [Linux CI candidate for `459e237bf73f0348f312e8d081dac6f1ae322e3f`](https://github.com/yashaskn8/OpsBlaze/actions/runs/46052769245) passed all ten jobs. Its archive and separately downloadable 61-component SBOM matched the checksum manifest, and the archived SBOM matched the sidecar byte for byte.
- The native workbench and API send a Content Security Policy on normal and error responses. The API sends HSTS on HTTPS responses. The reference documentation retains its existing assets with route-specific source rules and hashes for its inline scripts. The built workbench supports the exact OIDC callback path, and its policy permits browser connections to the configured HTTPS issuer origin. Real IdP qualification still requires G1 evidence.
- The [Omega Linux CI candidate for `01afb3656d7acec8ad096fd1bf9130e07e79538d`](https://github.com/yashaskn8/OpsBlaze/actions/runs/46049377476) passed all ten jobs. The downloaded archive SHA-256 `843c8026babb21054c2e9519d07ee6aa6ce8b80a3bc6bec23b3f8dcbeb1c91fb` matched both `SHA256SUMS` and `RELEASE_DECISION.json`. The downloaded native restore record named the same source commit and confirmed Temporal history and outbox recovery.
- Verify an exact GitHub-hosted candidate with `gh attestation verify <candidate.tar.gz> --repo yashaskn8/OpsBlaze --signer-workflow yashaskn8/OpsBlaze/.github/workflows/ci.yml --source-ref refs/heads/main --source-digest <full-commit> --deny-self-hosted-runners`. This command passed for the Omega archive above.
- The Windows Community runtime tests verified startup refusal of both excluded configurations, generation of distinct tokens in owner-only files, refusal to overwrite a credential file, and rejection of the old operator token after rotation. Playwright exercised the built workbench on loopback, confirmed keyboard focus at the incident snapshot, checked the simulator-only metadata and verified refusal of an unauthenticated API request.
- The local Windows archive smoke used source `556088d0391d608f6f191150b20b82c492e9f504`. The archive SHA-256 was `f0e4395df98d75d11195de99229d641eed8637a087ade723a657fd947232458b`. A clean extraction and isolated wheel install started the loopback launcher, served the built frontend and profile manifest, and refused an unauthenticated incident request. The archive digest belongs to that local build. GitHub generates separate provenance for its exact artifact.
- The [test evidence ledger](TEST_EVIDENCE.md) records native PostgreSQL restore, Temporal replay and Windows regressions. The [performance ledger](PERFORMANCE_BASELINE.md) records the synthetic workload and model comparison limitations.
- The paired restore ran on Windows with PostgreSQL 16.16 and Temporal CLI 1.10.1 on the Omega working tree based on `49b8a4c8470f0ecf019ff98dc0ceb8bc248588f2`. It restored both stores into separate destinations, retained the original workflow run and start history, and acknowledged the restored outbox without creating another workflow. Restored projector isolation and denied capsule insertion passed. Linux systemd execution, release-specific load objectives, measured optional model costs and spoken-output acceptance still need evidence.
- Community shared tokens support a trusted single-host lab. Rotate local credentials and clear browser sessions as needed. Individual remote identity revocation remains an Enterprise concern. The npm lockfile fixes the frontend dependency resolution.
- The 20-capability [CodeGraph runtime review](FEATURE_UPGRADE_LEDGER.md#codegraph-runtime-review) and the [architecture gap ledger](ARCHITECTURE_GAP_LEDGER.md) record targeted runtime and fault-path reviews. A fresh file-by-file audit and independent qualification remain open.

## Historical simulator verification

- **Repository**: `https://github.com/yashaskn8/OpsBlaze` (`main`)
- **Authoritative Blueprint**: `TITAN20_MASTER_PRODUCTION_ARCHITECTURE_AGENTIC_AI_BLUEPRINT_2027.pdf` (SHA-256 `135aa2b7333a1d6869193372f29ae24cae4d995705b6540e679f4b32cfd5ad87`, 112 pages)
- **Evaluated Commits**: `7c2d567` (reconciled audit/ledger CI [45848362323](https://github.com/yashaskn8/OpsBlaze/actions/runs/45848362323) — all 10 Linux jobs `success`), `b0984ad` (HTTP security headers middleware, B2 canonical lock order + lease renewal, test fixes), and the Phase 3–4 documentation/constraint commit at HEAD.

## 1. Local Release Gate Status ([CONSTRAINTS.md](../../CONSTRAINTS.md))

| Gate | Status | Evidence |
|---|---|---|
| Migrations (`0054_evidence_lifecycle`) & zero drift | `PASS` | `scripts/check_migrations.py`, PG16 `alembic check` + downgrade/upgrade |
| Tracked secrets & supply-chain deps | `PASS` | `scripts/check_secrets.py` (`288` paths), `pip check`, `npm audit --omit=dev` (`0` vulns), Bandit `-ll` (exit `0`) |
| Python & TS architecture boundaries | `PASS` | `lint-imports` (`6 kept, 0 broken`), `depcruise` (`0` violations), `codegraph cycles` (`[OK] No circular imports`) |
| HTTP auth matrix, OpenAPI & B2 fencing | `PASS` | `73 passed in 15.58s` across Phase 1 suite including `test_openapi_contract.py` & `test_b2_reservation_invariants.py` |
| Native PG16 restore drill & Temporal replay | `PASS` (lab) | `pg_restore_smoke.py verify` (`PASS`), `9 passed` Temporal suite |
| Frontend tests & production build | `PASS` | `17/17` Node tests, `tsc --noEmit && vite build` |
| Full Windows backend suite + Linux CI | Executed in Phase 4 | Verified locally (minus 9 POSIX exclusions) & reconciled against exact-commit Linux CI |

## 2. Production Release Gates (`G1`–`G6`)

| Gate | Status | Blocking Requirement |
|---|---|---|
| **G1** IdP integration & governance | `BLOCKED` | Real external OIDC IdP, live PKCE callback, real multi-replica revocation |
| **G2** External target adapter | `BLOCKED` | External provider qualification, real fencing, real retention TTL (`>= G2`) |
| **G3** Multi-host HA & restore | `BLOCKED` | Physically separate hosts, fault campaign, real RPO/RTO witness |
| **G4** Independent held-out E5/E4 | `BLOCKED` | Independent sealed oracle custody, real model/provider costs |
| **G5** Signed human E6 rollout | `BLOCKED` | Separate evaluator, security reviewer, and release owner Ed25519 sign-off |
| **G6** Cross-cutting & manual AT | `BLOCKED` | External pentest, privacy sign-off, manual Narrator spoken-output AT (`P2-08`) |

## 3. Final Engineering Verdict

- **Local Automatable Software Completeness**: **`VERIFIED` / `154 VERIFIED`, `2 PARTIAL` (`P2-08` manual AT, `E4-07` external G4 efficacy), `20 EXTERNALLY BLOCKED`** (`176` total in [docs/requirements-audit.json](../requirements-audit.json)).
- **Production Release Decision**: **`BLOCKED`** — Simulator-only controls, local development tokens, and non-promotable evaluation gates remain strictly enforced until externally witnessed G1–G6 evidence is supplied.


### Stages 1–5 Engineering Qualification Update (`b599185` -> `2c3a0b7`)

- Verified engineering improvements across RCA ranking (`re1-ob` Service AC@1 `0.728 -> 0.928`), native PG16 + Temporal throughput (`104.89 -> 128.76 incidents/min` with tuned pool/slots), probability calibration & selective risk metrics, deterministic alert storm deduplication (`99.4%` noise reduction, `100%` critical recall), paired PG16+Temporal DR (`4,844 ms` RTO) and worker failover (`10.728 s` RTO, `0` duplicates), critical-path coverage + `24/24` mutation testing, Ruff style hygiene (`1,073 -> 519`), and Vite vendor chunk splitting (`480.46 -> 186.62 kB` app JS).
- See [Engineering Qualification Summary](ENGINEERING_QUALIFICATION_SUMMARY.md) and [Optimization Ledger](OPTIMIZATION_LEDGER.json) for full metrics.
- All formal Community C1–C6 and Enterprise `G1–G6` external release boundaries remain intact and un-bypassed.


### Phases A–F Final Campaign Update (`4b33dc8` -> `fcbab89`)

- **RCA Ranking (`4b33dc8`)**: Single-shot frozen holdouts (`re1-ss` `0.944` Service AC@1, `0.9824` Avg@5; `re1-tt` `0.784` Service AC@1, `0.9280` Avg@5 vs BARO `0.560` / `0.7792`; macro across 375 cases `0.8853` vs BARO `0.7147`).
- **SQL & Throughput (`52a6436`)**: Healthy flow SQL reduced `52 -> 45` (`216.8 -> 164.4 ms`, `-24.2%`); tuned single-worker PG16 + disk Temporal `106.5/min` (mean of `[102.64, 110.36]`), in-memory Temporal `901.19/min` (`0` deadlines, `1.547 s` e2e p95), pure PG16 `1,759.1/min`.
- **Telemetry, Calibration & Alert Correlation (`7fa87df`)**: `batch_10pct` OTel overhead `+0.97%` SQLite / `+0.04%` projected PG16 (`+0.99%` at 100% batch); 5-fold OOF `re1-ob` calibration `ECE 0.18151 -> 0.01668` (Platt) / `0.02301` (Isotonic); 9-scenario alert correlation `1.0` F1 / `1.0` critical recall / `0` false suppressions (`43.9%` duplicate grouping + `50.81%` noise suppression).
- **Coverage, Mutations & Hygiene (`6aceec1`)**: `85.83%` stmts / `75.17%` branches / `83.11%` combined across `1,558` non-PG + `58` PG16 tests; `60/63 = 95.24%` mutant kill rate across 14 modules; `0` Ruff correctness issues; `6/6` `lint-imports` contracts kept.
- **Frontend & V1 Candidate (`fcbab89`)**: Initial JS transfer `479,731 -> 405,237 B` (`-15.5%`), FCP/LCP `201.33 -> 154.67 ms` (`-23.2%`), `CLS = 0`, `packaged-accessibility.mjs` PASS; `verify_community_candidate.py --measure-restart` **`PASS`** (`20.779 s`, `restart_to_drained_ms: 3,290 ms`, `unexpected_effects: 0`).
- **Closure Matrices**: See [V1 Community Acceptance Matrix](V1_COMMUNITY_ACCEPTANCE_MATRIX.md), [G1–G6 Closure & Handoff](G1_G6_CLOSURE_AND_HANDOFF.md), and [Resume Achievements](RESUME_ACHIEVEMENTS.md).
