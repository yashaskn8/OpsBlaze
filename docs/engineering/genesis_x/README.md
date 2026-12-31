# OpsBlaze Genesis X — Mathematical Intelligence, Predictive Reasoning & Enterprise Generalization

**Base commit (Genesis IX):** `027f7738c483596d783730c6c7cb6560a76388fb`  
**Platform:** Windows-native only (no Linux/WSL, no Docker, no external AI/MCP dependencies)  
**Agent isolation:** Single primary agent only (no subagents). SHA-256 seed commitments were frozen in `design.json` prior to algorithm edits. Procedural isolation is **not** equivalent to externally controlled independent evaluation.  
**UI freeze:** Zero modifications under `frontend/` (`git diff 027f7738c483596d783730c6c7cb6560a76388fb..HEAD -- frontend/` is empty).

## Key Mathematical Upgrades & Runtime Status

| Module | Genesis X Upgrade | Status |
| --- | --- | --- |
| `backend/investigator/scm_solver.py` | Bayesian Model Averaging (BMA) Gaussian predictive mixture surprisal across `(linear, tanh, lag)` (`fit_scm_models`, `score_scm_block`, `cal_scores_cached`), continuous-tail Sellke spike-and-slab PIP, Fisher-z + Spearman + lag-1 + Marchenko-Pastur eigenvalue excess latent checks. | Tested & qualified module; `bma_conformal` (`alpha=0.025`) recommended policy. |
| `backend/investigator/predictive_engine.py` | Fixed lead-time audit (`1 <= lead <= horizon` strictly; extended `2*horizon` reported separately), added `hawkes_process`, `bocpd` (Adams-MacKay), `hsmm_hazard`, `cusum_glr`, `cross_probe_precursor`, `regime_ensemble_x`, precursor vs cold-start subset scoring, conformal inter-event TTE p10. | Wired via `security_forecasting.py:predict_incident_onsets` (`promotion_eligible=False`). |
| `backend/investigator/latent_discovery.py` | Fisher-z significance + Spearman monotone rank + time-delayed cross-lag (`±1..2`) + MP eigenvalue excess + `ambiguity_status`. | Integrated into `run_unified_investigation` & opt-in `build_runtime_enrichment_summary`. |
| `backend/investigator/calibration.py` | Inductive Venn-Abers (`[p0, p1]` interval), shift-aware importance-weighted Beta, 5-fold CV `ShiftAwareEnsembleCalibrator` (`predict_components` bug fixed pre-`x2`), Gibbs-Candes ACI, group-conditional conformal, epistemic/aleatoric decomposition. | Integrated fail-closed (`UNCALIBRATED` when no qualified calibrator supplied). |
| `backend/investigator/causal_engine.py` | Custom heterogeneous `probe_costs`, hint-priority tier before `eig/cost` (prevents starving hinted expensive probes), explicit `stopping_certificate` (`ALL_HEALTHY`, `ALL_ROOTS_CORROBORATED`, `FATAL_INTEGRITY_CONFLICT`, `SHARED_DEPENDENCY_UNRESOLVED`, `NO_AFFORDABLE_DISCRIMINATOR`, `BUDGET_EXHAUSTED`). | Integrated runtime investigator core (uniform-cost default retained for accuracy). |
| `backend/investigator/runtime_causal.py` | Opt-in feature-gated `build_runtime_enrichment_summary(..., enable_g10_enrichment=False)` attaching common-cause geometry, leaf-first recovery plan digest, and fail-closed confidence status without changing incumbent `ABSTAINED -> NEEDS_REVIEW` workflow outputs. | Opt-in runtime hook (default `False`). |

## Genesis IX Failure Audit Summary

1. **SCM (`mech_v3`: `925/1152`, `fp=214`, `fn=0`):** 81% of `linear_dag` + `nonlinear_tanh` false positives (`63/78` on exposed `mech_v2`) came from brittle hard BIC selection (`linear -> tanh`: `26/34`; `tanh -> linear`: `37/44`).
2. **RIPE Atlas 5m onset (`41/185`, `lead=9.27m`):** Genesis IX's lead-time audit credited warnings at `lead <= 2*horizon` (`10m` for a `5m` horizon). Furthermore, RIPE Atlas DEV probes `0..7` revealed `0 / 16,829` slots with `0 < loss < 10%` (strictly discrete ping loss; `26/92` inter-arrivals cluster at `2..6` slots, while the majority are cold-start spikes with zero prior loss).
3. **Initial `x1` defects caught and fixed before fresh `x2` validation:**
   - `calibration.py` `predict_components` passed `_sigmoid(raw_score)` instead of `prob_or_score` to Beta calibration (fixed; `x1` archived as `suite_results_x1_initial.json`).
   - `scm_solver.py` `bma_pip` used rank-capped `p >= 1/40 = 0.025`, capping Sellke `BF_10 <= 3.99` (`PIP <= 0.444 < 0.50`); replaced with continuous standardized-tail p-value.
   - `causal_engine.py` custom-cost `eig/cost` starved explicitly hinted expensive `P=4` probes; added `max_p >= 0.80` priority tier.

## Fresh Evaluation Results (All Splits Now `EXPOSED_REGRESSION_ONLY`)

### 1. BMA Woodbury-GLS Multi-Root SCM (`suite_results_x1_initial.json`, `x2_fresh_results.json`)

| Benchmark (`n`) | `g3_max` | `g4_sparse` | `g9_gls_hard` | `g10_bma_conf05` | **`g10_bma_conf02`** | `g10_bma_pip` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `mech_x1` (`1152`) | 772 (67.01%) | 892 (77.43%) | 948 (82.29%) | 1041 (90.36%) | **1064 (92.36%, F1=0.9804, lat=31/32)** | — (rank-capped bug) |
| `stress_x1` (`768`) | 623 (81.12%) | 483 (62.89%) | 612 (79.69%) | 717 (93.36%, F1=0.9821) | **717 (93.36%, P=0.9843, F1=0.9804)** | — |
| `mixed_nonlin_x1` (`576`) | 378 (65.62%) | 445 (77.26%) | 465 (80.73%) | 525 (91.15%) | **550 (95.49%, R=0.9961, F1=0.9833)** | — |
| **Total `x1` (`2496`)** | **1773 (71.03%)** | **1820 (72.92%)** | **2025 (81.13%)** | **2283 (91.47%)** | **2331 (93.39%, +306 vs G9)** | — |
| `mech_x2` **FRESH** (`1152`) | — | — | — | 1060 (92.01%, F1=0.9782) | **1072 (93.06%, P=0.9830, R=0.9803, F1=0.9816, cpu=2.25s)** | 1004 (87.15%, F1=0.9603) |

**Performance speedup:** Caching `cal_scores_cached` cut `mech_x2` scoring time from `56.03s` (`x1`) to **`2.25s`** (`1.95 ms/trial`, **25× speedup**). Note: on `heavy_tail_ar` `t_4` noise, `alpha=0.05` keeps higher recall (`0.9952`) than `alpha=0.025` (`fn=23/256` on `mech_x1`).

### 2. Latent Common-Cause Discovery (`latent_x1`, `n=40` per type)

`sync_linear_latent`: **`40/40`** | `nonlinear_monotone_latent`: **`40/40`** | `time_delayed_latent` (lag 1): **`40/40`** | `mild_035_latent` (`r≈0.35`, below G9's `0.45`): **`37/40`** | `null_independent_clean`: **`40/40` (`0` false latents)**.

### 3. Pre-Incident Onset Forecasting — RIPE Atlas 1001 (Strict `1 <= lead <= horizon`)

| Model (`h=5m`, `n=39,325`, `185` onsets) | Brier | PR-AUC | ECE | Det @ `0.015` (fa/d) | Det @ `0.10` | In-Horizon Lead |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `trailing_prevalence` | **0.00440** | 0.0672 | 0.00094 | 158/185 (22.11) | 0/185 | 5.0m |
| `sticky_hmm` | **0.00440** | 0.0692 | 0.00085 | 158/185 (22.11) | 0/185 | 5.0m |
| `survival_hazard` | 0.00442 | 0.0721 | 0.00110 | 155/185 (21.85) | 8/185 | 5.0m |
| `onset_logistic` | 0.00444 | 0.0736 | 0.00252 | 148/185 (16.29) | **39/185** | 5.0m |
| `evt_tail_risk` | 0.00443 | **0.0740** | 0.00209 | 145/185 (17.71) | 12/185 | 5.0m |
| `hawkes_process` | 0.00450 | 0.0677 | 0.00603 | 149/185 (16.53) | 11/185 | 5.0m |
| `bocpd` | 0.00449 | 0.0641 | 0.00482 | 149/185 (19.96) | 6/185 | 5.0m |
| `hsmm_hazard` | 0.00443 | 0.0706 | 0.00141 | 153/185 (24.22) | 4/185 | 5.0m |
| `regime_ensemble` (G9 6-model) | 0.00442 | 0.0737 | **0.00048** | 147/185 (**15.10**) | 0/185 | 5.0m |
| `regime_ensemble_x` (G10 11-model) | 0.00443 | 0.0681 | 0.00259 | 150/185 (16.89) | 1/185 | 5.0m |

**Honest scientific finding:** Fixing the lead-time audit confirmed `2` of Genesis IX's `41/185` warnings fired at `10m` (outside the 5m horizon). On discrete ping-loss-only telemetry (`0/16,829` slots with `0 < loss < 10%`), most cold-start spikes lack observable precursors; adding self-exciting `hawkes_process`, `bocpd`, `hsmm_hazard`, `cusum_glr`, and `cross_probe_precursor` did **not** beat `evt_tail_risk` (`PR-AUC=0.0740`) or `regime_ensemble` (`ECE=0.00048`, `32%` fewer false alerts/day than `trailing_prevalence`) at `5m`. At `60m`, `hsmm_hazard` led PR-AUC (`0.5660` vs `0.5516` prevalence). We therefore retain `regime_ensemble` / `survival_hazard` / `hsmm_hazard` transparently rather than promoting `regime_ensemble_x`.

### 4. Confidence Calibration (`x2_fresh_results.json`)

- **In-distribution (`n=2000`):** `raw` (`Brier=0.17402`, `ECE=0.09190`) → **`venn_abers`** (**`ECE=0.01676`**, `< 2%` target!) and **`ensemble`** (**`Brier=0.16322`**, **`ACE=0.01856`**, `ECE=0.02038`).
- **Shifted (`+1.2σ`, `n=600`):** `raw` (`Brier=0.17133`, `NLL=0.55755`, `ECE=0.10867`) → **`ensemble`** (**`Brier=0.15640`**, **`NLL=0.47155`**, **`ECE=0.03212`**, **`ACE=0.03423`**, `hi_err=0.0573`).
- **Adaptive Conformal (`x1`, shifted 90% target):** `empirical_coverage=0.8983` (`final_q=0.7499`).

### 5. Generalized Adaptive Costs (`adaptive_x2`, heterogeneous costs `{H:1, D:1, C:1, Q:2, L:2, P:4}`)

`static_cheap_c9`: `120/160 (75.00%)`, `cost=7.00` | `g10_voi_per_cost_c9` (with hint-priority tier): `138/160 (86.25%)`, `fc=0`, `cost=4.60` (`34.3%` below static) | **`g9_voi_default_c9`**: **`148/160 (92.50%)`**, `fc=0`, `cost=5.75`. Default uniform-cost Bayesian VOI remains recommended for accuracy; `probe_costs` ratio ranking stays opt-in.

### 6. Real Public Banking & Telecom Archive Audit

Local `.venv/xvii/` contains pre-scored rank records only (`archived-rca.json`: 28 public OpenRCA dev dates; `rca-results.json`: 375 `RE1-SS`/`RE1-TT`/`RE2-TT`/`RE3-TT` RCAEval cases — exact counts in `suite_results_x1_initial.json`). Raw multi-GB OpenRCA banking/telecom traces and RCAEval raw zips are executed in GitHub Actions CI (`TITAN_OMEGA_XII_FINAL_REPORT.md` run `51957766248`, `RCA_BENCHMARK_REPORT.md` runs `50312533022`/`50314588246`) and are **not** stored locally; no new synthetic domain generator was added to substitute for real enterprise telemetry.

### 7. Expanded Live Recovery Lab (`recovery_lab_results.json`, 16 scenarios) & Native PG+Temporal

- **Loopback HTTP Lab (`scripts/genesis10_recovery_lab.py`):** **`16/16` passed** (`verified_recovery_success_rate=1.0`, **`rollback_verified_denom=2/2`**, separate **`rollback_failure_control_passed=1/1`**, `unauthorized_actions=0`, `duplicate_executions=0`, `mean_duration_ms=1066.3`), covering DB failover to standby, resource exhaustion shedding, checkpoint resume, worker restart mid-recovery, policy rejection, and timeout-bounded retry.
- **Native isolated PostgreSQL 16 + Temporal CLI E2E:** `2/2` passed in `23.72s` (`test_native_handoff_completes_waiting_workflow_and_retries_safely`, `test_postgres_temporal_simulator_recovery`).

### 8. Preservation & Verification Gates

- **Preservation (`preservation_g9_g8_g6.json`):** G9 `causal_ix_v1` `400/400` (`240/240` ident, `fc=0`), `banking_eval_v2` `320/320`, `telecom_eval_v3` `320/320`, `latent_v2` `32/32` PAG & `224/224` discrete 7-class; G8 `eval_disjoint_v1+v2` `923/1008` safe, `419/504` ident, `fc=0`, `cc=216/216`; G6 `88/88` collective, `64/64` fleet, `816/864` investigator, `144/144` disputed, `76,428/76,428` RIPE Atlas windows (`fp=0`, `fn=0`).
- **Suites & coverage:** `66/66` Genesis VI–X causal tests (`predictive_engine` `98%`, `calibration` `94%`, `scm_solver` `91%`, `latent_discovery` `86%` branch coverage); `50/50` runtime/auth/contract/forecast tests; `2/2` native PG+Temporal E2E slices.
- **Static & frontend gates:** `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports=6/6`, `check_python_imports=0 cycles` (`1,103` modules), `check_migrations=64`, `check_secrets=0`, `npm --prefix frontend run build=0`, `depcruise=0`, `node --test=72/72`, `git diff 027f773..HEAD -- frontend/` empty.

## Remaining Limitations

1. Raw OpenRCA banking/telecom traces and RCAEval raw archives are unavailable locally; synthetic suites never establish production readiness.
2. RIPE Atlas `5m` onsets remain dominated by zero-precursor cold-start spikes in loss-only telemetry; latency/RTT/BGP precursors are needed for higher recall at low false-alert rates.
3. `scm_solver.py` `alpha=0.025` BMA conformal achieves `93.06–95.49%` exact and `F1 >= 0.9804`, still slightly below the `95%` stretch target on `mech_x1/x2` due to `heavy_tail_ar` (`fn=23`) and `latent_confounded` (`fp=6`).
4. Shifted-distribution calibration ECE (`0.03212`) improved strongly from `0.10867` raw, yet remains above `0.02` at `n=600`.
5. Live recovery labs remain disposable loopback HTTP + isolated PG/Temporal (`auto_execute=False`, `promotion_eligible=False`).
6. Single-agent procedural isolation is weaker than third-party external evaluation custody.
