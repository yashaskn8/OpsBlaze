# OpsBlaze Genesis IX — Autonomous Causal Intelligence, Prediction, Recovery & Generalization

**Base commit (Genesis VIII):** `34138ad56d99f7c9c01bda038f6919ee2c45edb0`  
**Platform:** Windows-native only (no Linux/WSL, no Docker, no external AI/MCP dependencies)  
**Agent isolation:** Single primary agent only (no subagents). Procedural isolation — pre-frozen SHA-256 seed commitments in `design.json` prior to algorithm edits — is **not** equivalent to externally controlled independent evaluation.  
**UI freeze:** Zero modifications under `frontend/` (verified via `git diff 34138ad..HEAD -- frontend/`).

## Implemented Backend Capabilities

| Module | Purpose |
| --- | --- |
| `backend/investigator/scm_solver.py` | Adaptive Woodbury-GLS SCM multi-root localizer (`localize_scm`, `summarize_scm_diagnostics`): Huber IRLS, Prais-Winsten AR(1) whitening preserving constant mean-shift vectors, BIC basis selection (`linear` / `tanh` / `lag`), exact block predictive covariance removing parent-shift ghost residuals, symmetric heavy-tail clipping, matched-null conformal FWER control, residual partial-correlation latent checks. |
| `backend/investigator/latent_discovery.py` | FCI/RFCI-inspired PAG discovery (`discover_latent_pag`: Fisher-z CI skeleton, v-structures, Meek R1, bidirected `<->` residual edges) and 7-output structural geometry classifier (`classify_common_cause_structure`) with competing explanations and minimal discriminating evidence requests. |
| `backend/investigator/predictive_engine.py` | Strictly causal multi-task engine (`predict_incident_risks`, `_evaluate_regime_stream`) separating `new_incident_onset` (`y[t]==0 -> any(y[t+1..t+h]==1)`) from `incident_continuation` (`y[t]==1 -> y[t+h]==1`), combining 2-state sticky HMM, discrete survival hazard, onset-only online logistic regression, EVT tail risk, windowed Page-Hinkley drift detection, and regime-routed Brier Hedge ensemble. Wired via `backend/security_forecasting.py:predict_incident_onsets`. |
| `backend/investigator/domain_models.py` | Reusable domain causal invariant & evidence-obligation models (`evaluate_banking_domain`, `evaluate_telecom_domain`): transaction-symptom vs downstream-infra precedence (banking) and control-plane vs data-plane separation (telecom), injection-filtered, `auto_execute=False`. |
| `backend/investigator/recovery_planner.py` | Acyclic leaf-first dependency-ordered recovery planner (`build_recovery_plan`, `verify_recovery_plan_integrity`, `RECOVERY_TEMPLATES` canonical home): blast radius, idempotency keys, preconditions, postconditions, reversibility, retry/timeout bounds, canonical SHA-256 integrity, `auto_execute=False`, `requires_human_approval=True`. |
| `backend/investigator/calibration.py` | Pure-Python `fit_platt`, `fit_temperature`, `fit_beta`, `fit_isotonic` (PAVA), `conformal_threshold`, `compute_calibration_metrics` (ECE, ACE, Brier, NLL, reliability bins, risk-coverage, incorrect high-conf rate), and fail-closed `safe_calibrated_confidence` (`UNCALIBRATED` / `OOD_ABSTAIN` / `CALIBRATED_DEGRADED`). |
| `backend/investigator/causal_engine.py` | Added 7 domain-agnostic `FaultClass` entries + `run_unified_investigation` orchestrating VOI acquisition, cost-honest batched snapshots, latent classification, domain reasoning, fail-closed calibration, recovery planning, and SHA-256 receipts (`auto_execute=False`, `promotion_eligible=False`). Re-exports `RECOVERY_TEMPLATES` for compatibility. |

Also resolved the `causal_engine <-> recovery_planner` import cycle cleanly (`check_python_imports.py`: 0 cycles across 1,100 modules).

## Headline Qualification Results

> **Important provenance note:** Simulated synthetic benchmarks (`mech_v2/v3`, `stress_v2`, `latent_v1/v2`, `banking_eval_v2`, `telecom_eval_v2/v3`, `causal_ix_v1`, `cal_eval_v1`) are **never** presented as real enterprise incidents. Real public historical datasets (`RIPE Atlas 1001`, `Metro Interstate Traffic`, `Appliances Energy`, `Electricity Demand`) and the disposable loopback HTTP / native PG+Temporal labs are reported strictly separately. All scored seeds are now marked `EXPOSED_REGRESSION_ONLY` in `design.json`.

### 1. Continuous Multi-Root SCM (`scm_solver.py`)

Genesis VIII's `mechanism_v1` benchmark (`g3_max=396/1152`, `g8_beam=326/1152`) re-drew random DAG weight matrices independently across `fit`, `cal`, and `obs` (invalidating physical edge coefficients). Fixed-physics benchmarks `mech_v2`, `stress_v2`, and fresh unseen `mech_v3` keep per-system weights fixed across splits:

| Split / Version | Comparator | Exact | Precision | Recall | F1 | Null FP | Latent Hits | CPU (s) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `mech_v3` **FRESH** (`n=1152`) | `g3_max` | 770/1152 (66.84%) | 0.7104 | 0.9932 | 0.8283 | 9/192 | 0/32 | 2.03 |
| `mech_v3` **FRESH** (`n=1152`) | `g4_sparse` | 871/1152 (75.61%) | 0.9358 | 0.8818 | 0.9080 | 8/192 | 0/32 | 12.50 |
| `mech_v3` **FRESH** (`n=1152`) | `g5_sparse` | 809/1152 (70.23%) | 0.8456 | 0.8818 | 0.8633 | 9/192 | 0/32 | 10.05 |
| `mech_v3` **FRESH** (`n=1152`) | **`g9_woodbury_gls`** | **925/1152 (80.30%)** | 0.8731 | **1.0000** | **0.9322** | 10/192 | **29/32** | 31.30 |
| `mech_v2` initial (pre-tanh fix) | `g9_woodbury_gls` | 979/1152 (84.98%) | 0.8931 | 0.9993 | 0.9433 | 10/192 | 25/32 | 30.97 |
| `mech_v2` regression (post-tanh fix) | `g9_woodbury_gls` | 953/1152 (82.73%) | — | — | 0.9423 | — | — | — |
| `stress_v2` initial (pre-tanh fix, `n=768`) | `g9_woodbury_gls` | 737/768 (95.96%) | 0.9784 | 0.9993 | 0.9888 | 4/128 | — | 19.72 |
| `stress_v2` regression (post-tanh fix, `n=768`) | `g9_woodbury_gls` | 675/768 (87.89%) | 0.9299 | 0.9993 | 0.9634 | 4/128 | — | 20.02 |

**Root-cause failure analysis of the tanh tradeoff:** Replacing collinear `[1, x, tanh(x)]` with equal-df `[1, tanh(x)]` lifted `nonlinear_tanh` on `mech_v2` from `101/192 (fp=123)` to `133/192 (fp=66)` (`+32` exact) while introducing ~5% finite-sample `linear -> tanh` mis-selection on normal `n=240` history, increasing false positives under `extreme_10sd` (`fp: 17 -> 50`). We intentionally retain the simpler non-collinear `[1, tanh(x)]` without tuning on exposed splits; Bayesian model averaging over `{linear, tanh}` predictive variances is the clean next research step.

### 2. Adaptive Probe Acquisition (`causal_ix_v1`, `n=400`)

Separates artificial probe-count truncation (`max_probes=4`) from cost budget (`max_cost=8`, where `{H:1, D:1, P:3, Q:2, C:1}` sums to exactly `8`):

| Policy | Safe | Identifiable Exact | F1 | False Certs | CC | Mean Probes | Mean Cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `hint_rule_b4_c8` | 310/400 (77.50%) | 150/240 (62.50%) | 0.7969 | 0 | 80/80 | 4.00 | 5.16 |
| `static_pq_b4_c8` | 336/400 (84.00%) | 176/240 (73.33%) | 0.8528 | 0 | 80/80 | 4.00 | 7.00 |
| `g8_bayesian_b4_c8` | 336/400 (84.00%) | 176/240 (73.33%) | 0.8528 | 0 | 80/80 | 3.40 | 5.33 |
| `static_pq_b5_c8` | 400/400 (100.00%) | 240/240 (100.00%) | 1.0000 | 0 | 80/80 | 5.00 | 8.00 |
| `g9_batched_b5_c8` (cost-honest) | 400/400 (100.00%) | 240/240 (100.00%) | 1.0000 | 0 | 80/80 | 5.00 | 8.00 |
| **`g9_bayesian_b5_c8`** | **400/400 (100.00%)** | **240/240 (100.00%)** | **1.0000** | **0** | **80/80** | **4.03** | **6.16** |

At the identical cost budget `8`, removing the artificial `max_probes=4` cap achieves `100.00%` identifiable accuracy (`dual_blind=40/40`, `triple=40/40`) at **23.0% lower mean cost** than `static_pq_b5_c8` and cost-honest batched snapshots.

### 3. Latent Common-Cause, Banking & Telecom Generalization (Synthetic)

- `latent_v1` (initial): Continuous PAG `32/32 (100.00%)`, discrete 6-class `160/192 (83.33%)` (the 6th case supplied 1 service, which returned `SINGLE_OR_NONE`).
- `latent_v2` (**FRESH**, fixed 7-case input): Continuous PAG **`32/32 (100.00%)`**, discrete 7-class **`224/224 (100.00%)`**.
- `banking_eval_v2` (`n=320`): `domain_model` **`320/320 (100.00%)`**, `causal_engine_g9` **`320/320 (100.00%)`**, `fc=0`.
- `telecom_eval_v2` (initial `n=320`): `domain_model` `280/320 (87.50%)` (`tel_bgp=0/40` due to bare `"flap"` token matching `"bgp_route_flap"`), `causal_engine_g9` `320/320 (100.00%)`, `fc=0`.
- `telecom_eval_v3` (**FRESH**, post-fix `n=320`): `domain_model` **`320/320 (100.00%)`**, `causal_engine_g9` **`320/320 (100.00%)`**, `fc=0`. (`tel_eval_v2` regression: `320/320`.)
- Frozen G8 `domain_transfer_v1` remains honestly unchanged at `g8=116/256`, `hint=128/256`, `oracle=224/256` (due to missing `[gw, repl]` edge in that frozen generator).

### 4. Pre-Incident Onset Forecasting (Real Public Historical Data Only)

Separated `new_incident_onset` (`y[t]==0 -> any outage in (t, t+h]`) from chronic continuation across **RIPE Atlas 1001** (24 test probes, 185 true onsets), **Appliances Energy**, **Electricity Demand**, and **Metro Interstate Traffic** (zero synthetic data, zero NaN zero-fill):

- **RIPE Atlas 1001 onset** (exact numbers in `suite_results_v2_initial.json`):
  - `h=5m`: `trailing_prevalence` misses `185/185` (`PR-AUC=0.0672`, `ECE=0.00094`). `onset_logistic` catches `41/185` (`PR-AUC=0.0736`, lead `9.27m`), `evt_tail_risk` `PR-AUC=0.0740` (lead `10.0m`), `regime_ensemble` **`ECE=0.00048`** (`PR-AUC=0.0738`).
  - `h=15m`: `survival_hazard` **`PR-AUC=0.2111`**, `regime_ensemble` **`PR-AUC=0.2112`** vs `0.1959` prevalence (`miss=48/185`, lead `29.45m`).
  - `h=30m`: `evt_tail_risk` **`PR-AUC=0.3691`**, `regime_ensemble` `0.3636`, `survival_hazard` `0.3614` (`miss=34/185` vs `35`) vs `0.3457` prevalence.
  - `h=60m`: `survival_hazard` **`PR-AUC=0.5607`** (`miss=24/185` vs `25`, lead `118.66m`) vs `0.5516` prevalence; `regime_ensemble` **`ECE=0.00527`** vs `0.00710`.
  - **Honest gap:** `trailing_prevalence` still slightly edged out all models on raw Brier at RIPE Atlas `h=15–60m` by `0.00004–0.00051` because onset base rates are low and intermittent.
- **Secondary real public datasets** (`regime_ensemble` / `survival_hazard` beat `trailing_prevalence` on **Brier AND PR-AUC** across nearly every horizon):
  - `appliances_energy_10min`: `60m` Brier `0.11969 -> 0.11042` (`surv 0.10993`), PR-AUC `0.1301 -> 0.2964` (`2.3×`), ECE `0.04192 -> 0.01330`.
  - `elec_demand_30min`: `180m` Brier `0.01229 -> 0.01189`, PR-AUC `0.0188 -> 0.0541` (`2.9×`), ECE `0.01456 -> 0.00691`.
  - `metro_traffic_hourly`: `60m` Brier `0.04028 -> 0.03937`, PR-AUC `0.0406 -> 0.1631` (`4.0×`), ECE `0.00594 -> 0.00124`; `360m` Brier `0.18670 -> 0.16921` (`surv 0.16031`), PR-AUC `0.2367 -> 0.3898`.

### 5. Empirical Confidence Calibration (`calibration_ix`)

| Method | In-Dist Brier | In-Dist ECE | In-Dist High-Conf Err | Shifted (+1.2σ) Brier | Shifted ECE | Shifted High-Conf Err |
| --- | --- | --- | --- | --- | --- | --- |
| `raw_heuristic` | 0.18758 | 0.10724 | 0.1809 | 0.17139 | 0.12521 | 0.1368 |
| **`beta`** | **0.17380** | **0.03699** | 0.0380 | **0.15515** | **0.04145** | 0.0611 |
| `platt` | 0.17665 | 0.06627 | **0.0175** | 0.15710 | 0.06511 | 0.0547 |
| `isotonic` | 0.17556 | 0.05401 | 0.0299 | 0.15533 | 0.05030 | **0.0476** |
| `temperature` | 0.17494 | 0.05532 | 0.0682 | 0.15591 | 0.05601 | 0.0714 |

Conformal 90% coverage: `0.8867` in-dist, `0.8900` shifted. All 6 degradation controls (`none_calibrator`, `stale`, `contradictory`, `corrupted`, `ood_high`, `missing_primary_degraded`) failed closed as expected.

### 6. Live Local Recovery Qualification

- **Disposable Loopback HTTP Lab** (`scripts/genesis9_recovery_lab.py`): **10/10 scenarios passed** (`verified_recovery_success_rate=1.0`, `rollback_success_rate=0.6667` with 3rd rollback intentionally simulating `ROLLBACK_FAILED` escalation, `unauthorized_actions=0`, `duplicate_executions=0`, `mean_duration_ms=1238.09`, `multi_root_dep_order` restored `['ledger', 'payments']` leaf-first).
- **Native Isolated PostgreSQL 16 + Temporal CLI E2E** (`tests/test_pg_temporal_e2e.py`): **2/2 passed in 22.18s** (`test_native_handoff_completes_waiting_workflow_and_retries_safely`, `test_postgres_temporal_simulator_recovery`) against loopback temp PG cluster with Alembic head upgrade/check and least-privilege roles.

### 7. Genesis VIII & VI Preservation & Verification Gates

- **Genesis VIII** (`g8_g6_preservation.json`): bit-exact across all 6 splits (`3,552` cases, **`0` false causal certifications**; combined `eval_disjoint_v1+v2` safe `923/1008`, ident `419/504`; `g7_panel` `738/864`; `g7_transfer` `799/864`; `domain_transfer_v1` `116/256`).
- **Genesis VI** (`g8_g6_preservation.json`): bit-exact (`88/88` collective, `64/64` fleet, `816/864` investigator, `144/144` disputed, `76,428/76,428` RIPE Atlas windows / `1,066` signals).
- **Regression & coverage:** `61/61` Genesis VI–IX causal tests (**91% combined statement+branch coverage** across the 6 new modules: `recovery_planner` 99%, `predictive_engine` 97%, `calibration` 93%, `scm_solver` 88%, `latent_discovery` 85%, `domain_models` 84%); `75/75` contract/API/auth/evolution tests; `180/180` temporal/recovery/workflow tests.
- **Static & frontend gates:** `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports=6/6`, `check_python_imports=0 cycles`, `check_migrations=64`, `check_secrets=0`, `npm --prefix frontend run build=0`, `depcruise=0`, `node --test=72/72`, `git diff 34138ad -- frontend/` empty.

## Remaining Enterprise Limitations

1. Synthetic banking, telecom, latent, and SCM benchmarks are **not** real production incident data; authentic archived banking/telecom incident datasets (e.g., private enterprise logs, real distributed traces) remain unavailable locally.
2. Live recovery qualification covers disposable loopback HTTP microservices and native isolated PostgreSQL 16 + Temporal dev-server workflows — **not** production Kubernetes, live cloud APIs, or external financial/telecom infrastructure. Production mutation boundaries remain disabled (`auto_execute=False`, `promotion_eligible=False`).
3. RIPE Atlas 1001 raw Brier at 15–60m remains slightly led by `trailing_prevalence` (`0.00004–0.00051` gap) despite higher PR-AUC and lower ensemble ECE.
4. `scm_solver.py` small-sample `linear` vs `tanh` selection exhibits ~5% mis-selection on `n=240` normal history (documented tradeoff; Bayesian model averaging is future work).
5. Single-agent procedural isolation is weaker than independent third-party evaluation custody.

## Windows Reproduction Commands

```powershell
.venv\Scripts\python.exe -m scripts.genesis9_eval_suite
.venv\Scripts\python.exe -m scripts.genesis9_causal_ix
.venv\Scripts\python.exe -m scripts.genesis9_recovery_lab
.venv\Scripts\python.exe -m pytest -q tests/test_genesis9_intelligence.py tests/test_genesis8_intelligence.py tests/test_genesis7_operational.py tests/test_genesis6_investigator.py tests/test_causal_intelligence.py
$env:OPSBLAZE_TEST_ISOLATED_PG = "1"; $env:OPSBLAZE_TEST_TEMPORAL_CLI = (Resolve-Path ".venv\opsblaze-native\temporal\temporal.exe").Path; .venv\Scripts\python.exe -m pytest -q -m pg_e2e tests/test_pg_temporal_e2e.py -k "test_native_handoff_completes_waiting_workflow_and_retries_safely or test_postgres_temporal_simulator_recovery"
```
