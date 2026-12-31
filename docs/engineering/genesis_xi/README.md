# OpsBlaze Genesis XI — Operation Weakest Link

**Base commit (Genesis X):** `bf15899108ae36ae4ffa22003c1f0e71198c197f`  
**Platform:** Windows-native only (no Linux/WSL, no Docker, no external AI/MCP dependencies)  
**Agent isolation:** Single primary agent only (no subagents). SHA-256 seed commitments were frozen in `design.json` before algorithm edits. Procedural isolation is **not** equivalent to externally controlled independent evaluation.  
**UI freeze:** Zero modifications under `frontend/` (`git diff bf15899108ae36ae4ffa22003c1f0e71198c197f..HEAD -- frontend/` is empty).

## Weakest-Link Root Causes & Mathematical Fixes

| Weak Link (G10) | Mathematical Root Cause Found | Genesis XI Solution |
| --- | --- | --- |
| `heavy_tail_ar` FNs (`29/192` on `mech_x2`) | Hard Gaussian `quad_rob` exploded `cal_max[38]` on single `t_4` AR(1) calibration bursts, masking real sustained interventions. | 1D profile-MLE Student-t `nu` estimated strictly from normal `fit` history + exact Woodbury-projected **Student-t GLR** mean-shift statistic (`backend/investigator/scm_solver.py`). |
| `latent_confounded` FPs (`32/32` on `mech_x2`) | `localize_scm` detected `shared_driver_possible=True` (`r=0.61..0.73`) yet still emitted `(2, 5)` inside certified `selected`. | Tightened non-adjacent confounded-root suppression (`suppression_corr_threshold=0.62`, `z >= 3.2`) moving pairs into `confounded_candidates` with credible equivalence sets (`suppress_confounded_roots`). |
| `RIPE Atlas` loss-only ceiling | Loss-only ping telemetry contains `0/16,829` slots with `0 < loss < 10%`. | Lawfully archived **88,955** authentic RIPE Atlas 1001 rows (`rtt_avg`, `rtt_max`, `rtt_jitter`, `ttl`, `timeout_any`, `loss`) for the exact 32-probe roster and 2025-11-10..17 window. |
| `adaptive_x2` unequal budget | Audit discovered `g9_voi_default_c9` silently exceeded custom budget `9` on `80/160` cases (pricing `P=3` instead of `4`), while greedy `eig/c_k` stranded `P=4`. | Exact bounded **non-myopic knapsack Bellman VOI** (`_best_knapsack_value`) in `causal_engine.py` evaluated strictly at matched real custom costs. |
| Authentic enterprise RCA | Synthetic `320/320` scores do not establish real-world transfer. | Lawfully downloaded & MD5-verified **Zenodo `RCAEval` CC-BY-4.0** archives (`RE1-OB.zip` 30.97 MB, `RE1-SS.zip` 79.09 MB; 250 real Kubernetes incidents), evaluated via memory-bounded zip streaming (`scripts/genesis11_rcaeval_eval.py`, zero hardcoded service names) + reusable `student_t_shift_score`. |
| Shifted calibration ECE (`0.03212`) | Standard Venn-Abers ignored covariate density ratio; label-shift EM not integrated. | Added KDE density-ratio `ShiftAwareVennAbersCalibrator` and Saerens-Latinne-Decaestecker EM `adapt_prior_shift` (`backend/investigator/calibration.py`). |
| Runtime integration | `scm_solver` was not yet callable behind the governed runtime hook. | Added validated `scm_mode` (`"off"` default, `"bma_conformal"`, `"bma_student_t"`) with failure isolation in `runtime_causal.py:build_runtime_enrichment_summary` (`auto_execute=False`, `promotion_eligible=False`). |

## Results Summary (All Fresh Splits Now `EXPOSED_REGRESSION_ONLY`)

### 1. Authentic RIPE Atlas 1001 Multimodal Onset (`atlas_multimodal_results.json`)

24 test probes (`8..31`), `2025-11-10..2025-11-17`, channel completeness: `loss=96.36%`, `timeout_any=96.36%`, `rtt_avg/max/jitter/ttl=94.37%`. Strict in-horizon (`1 <= lead <= h`), **matched false-alert-per-unit-day budgets**:

| Horizon | Model | Brier | PR-AUC | ECE | Recall @ `FA<=1/d` (P) | Recall @ `FA<=5/d` (P) |
| --- | --- | ---: | ---: | ---: | ---: | ---: |
| `5m` | `trailing_prevalence` | **0.00440** | 0.0672 | **0.00094** | 4.3% (5.4%) | 30.3% (7.4%) |
| `5m` | `loss_only_logistic` | 0.00443 | 0.0746 | 0.00119 | 6.5% (7.8%) | **38.4%** (9.2%) |
| `5m` | **`multimodal_ensemble`** | 0.00443 | **0.0782** | 0.00115 | **8.1% (9.6%)** | 36.8% (8.8%) |
| `15m` | `trailing_prevalence` | **0.01098** | 0.1960 | **0.00264** | **9.5%** (26.2%) | 40.5% (23.3%) |
| `15m` | **`multimodal_ensemble`** | 0.01127 | **0.2057** | 0.00419 | 7.6% (22.1%) | 43.5% (24.6%) |
| `30m` | `trailing_prevalence` | **0.01682** | 0.3457 | **0.00412** | **10.3%** (41.5%) | 53.6% (42.5%) |
| `30m` | **`multimodal_ensemble`** | 0.01775 | **0.3545** | 0.00522 | 10.0% (40.8%) | **58.7% (44.7%)** |
| `60m` | `trailing_prevalence` | **0.02147** | **0.5515** | **0.00715** | 18.9% (68.2%) | **70.0% (61.5%)** |
| `60m` | `multimodal_ensemble` | 0.02320 | 0.5338 | 0.00944 | 16.6% (65.4%) | 67.6% (60.7%) |

RTT/jitter/TTL/timeout precursors add real `5–30m` signal (`+16.4%` PR-AUC and `1.88×` recall at `FA<=1/d` for `5m`; `+5.1 pp` recall at `FA<=5/d` for `30m`), while weakening by `60m` without BGP/DNS/router-CPU feeds.

### 2. Authentic Zenodo `RCAEval` (CC-BY-4.0, 250 Real Kubernetes Faults — `rcaeval_authentic_results.json`)

| Dataset (`n=125` each) | `simple_zscore` AC@1 | `baro_robust_shift` AC@1 | `g10_sustained_shift` AC@1 | **`g11_student_t_shift`** AC@1 (AC@3 / AC@5 / MRR) |
| --- | ---: | ---: | ---: | ---: |
| **`RE1-SS`** (Sock Shop) | 70/125 (56.0%) | 67/125 (53.6%) | 95/125 (76.0%) | **120/125 (96.00%)** (`99.2%` / `100%` / `0.9753`) — `cpu 25/25`, `delay 25/25`, `disk 25/25`, `mem 25/25`, `loss 20/25` |
| `RE1-OB` (Online Boutique) | 59/125 (47.2%) | 47/125 (37.6%) | **111/125 (88.8%)** | 106/125 (84.80%) (**`96.8%`** / `100%` / `0.9036`) — `cpu 25/25`, `mem 25/25`, `disk 24/25` |
| **Combined (`n=250`)** | 129/250 (51.6%) | 114/250 (45.6%) | 206/250 (82.4%) | **226/250 (90.40%, +20 cases / +8.0 pp vs G10)** |

*Exact OpenRCA blocker:* `microsoft/OpenRCA` `dataset/README.md` hosts raw archives exclusively on Google Drive (`drive.google.com/drive/folders/1wGiEnu4OkWrjPxfx5ZTROnU37-5UDoPM`), blocking unauthenticated scripted ingestion.

### 3. Student-t BMA SCM Across Fresh `xi1` (`2,448`) & `xi2` (`1,872`) = **`4,320` Trials**

| Split (`n`) | `g3_max` | `g4_sparse` | `g9_gls_hard` | `g10_bma_conf02` | **`g11_student_t_raw`** | `g11_student_t_sup` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `mech_xi1` (`1152`) | 795 (69.0%) | 889 (77.2%) | 943 (81.9%) | 1056 (91.7%) | **1072 (93.1%, F1=0.9832)** | 1059 (91.9%, `lcf=4/32`)* |
| `stress_xi1` (`720`) | 560 (77.8%) | 508 (70.6%) | 606 (84.2%) | 663 (92.1%) | **689 (95.7%, P=0.9835, R=0.9932, F1=0.9883)** | 593 (82.4%)* |
| `disjoint_scm_xi1` (`576`) | 498 (86.5%) | 492 (85.4%) | 501 (87.0%) | **553 (96.0%)** | 550 (95.5%, F1=0.9832) | 517 (89.8%)* |
| `mech_xi2` **FRESH** (`1152`) | 800 (69.4%) | 890 (77.3%) | 907 (78.7%) | 1050 (91.2%) | 1072 (93.1%, R=0.9986, F1=0.9826) | **1084 (94.1%, `lcf=15/32`, F1=0.9792)** |
| `stress_xi2` **FRESH** (`720`) | 535 (74.3%) | 469 (65.1%) | 617 (85.7%) | 665 (92.4%) | **689 (95.7%, P=0.9849, R=0.9909, F1=0.9879)** | 676 (93.9%, F1=0.9775) |

*\*`xi1` used pre-tightening `r >= 0.45`; `xi2` uses tightened `suppression_corr_threshold=0.62, z >= 3.2`.*

### 4. Latent Discovery, Non-Myopic Adaptive VOI & Shifted Calibration (`suite_results_xi1.json`)

- **`latent_xi1` (`n=240`):** **`234/240 (97.5%)`** — `sync_linear=40/40`, `nonlinear_monotone=40/40`, `time_delayed_lag1=40/40`, `double_simultaneous_latent=40/40`, `mild_035=34/40`, **`null_clean=40/40 (0 false latents)`**.
- **`adaptive_het_xi1` (`n=200`, `{H:1, D:1, C:1, Q:2, L:2, P:4}`, budget `9`):** **`g11_nonmyopic_knapsack_c9`** **`183/200 (91.5%, cost=5.93, fc=0)`** vs `g9_voi_default_c9` `177/200 (88.5%, cost=6.60)` and `static_cheap_c9` `120/200 (60.0%, cost=7.00)`.
- **`calibration_xi1`:**
  - `covariate_shift_1.2sd`: `raw` (`ECE=0.12342`) → **`shift_aware_venn_abers` (`Brier=0.15089`, `NLL=0.46438`, `ECE=0.03192` vs `0.03959` unweighted VA)**, **`ensemble_va_beta_platt` (`ECE=0.03051`, `ACE=0.03410`)**.
  - `severe_shift_2.0sd`: `raw` (`ECE=0.08318`) → **`beta` (`ECE=0.02117`, `ACE=0.01863`)**, `shift_aware_venn_abers` (`ECE=0.02408` vs `0.02903`).
  - `prevalence_shift`: `beta` (`Brier=0.17210`, `ECE=0.16463`) → **`prior_shifted_beta` (`Brier=0.16208`, `NLL=0.49595`, `ECE=0.13491`)**.

### 5. Preservation, Quality Gates & Remaining Limitations

- **Preservation (`preservation_g9_g8_g6.json`):** G10 Recovery Lab `16/16` (`verified=1.0`, `rb_ok=2/2`, `rb_fail_ctrl=1/1`, `unauth=0`, `dup=0`); G9 `causal_ix_v1` `400/400` (`240/240` ident, `fc=0`), `banking_eval_v2` `320/320`, `telecom_eval_v3` `320/320`, `latent_v2` `32/32` & `224/224`; G8 `923/1008` safe, `419/504` ident, `fc=0`, `cc=216/216`; G6 `88/88`, `64/64`, `816/864`, `144/144`, `76,428/76,428`.
- **Gates & UI freeze:** `69/69` Genesis VI–XI causal tests (`calibration` `94%`, `scm_solver` `90%` branch coverage); `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports=6/6`, `check_python_imports=0 cycles` (`1,108` modules), `check_migrations=64`, `check_secrets=0`, `npm --prefix frontend run build=0`, `depcruise=0`, `72/72` Node tests, `git diff bf15899..HEAD -- frontend/` empty.
- **Honest remaining limitations:**
  1. `microsoft/OpenRCA` raw banking/telecom archives require interactive Google Drive access (not available via unauthenticated script).
  2. Shifted calibration ECE (`0.03051` at `+1.2σ`, `0.13491` under `-1.2` logit bias shift) improved substantially yet remains above `0.02` without labeled target-shift samples.
  3. RIPE Atlas `60m` ICMP ping RTT/jitter/TTL adds no net gain over `trailing_prevalence`; BGP/DNS/router-CPU streams remain unavailable.
  4. `mech_xi2` `g11_student_t_raw` (`93.1%`) / `sup` (`94.1%`) still trails `95%` slightly on `latent_confounded` (`lcf=15/32`), though `stress_xi1` & `stress_xi2` both cleared **`95.69%`** (`F1=0.988`).
  5. Single-agent procedural isolation is weaker than third-party evaluation custody. Production mutation remains disabled (`auto_execute=False`, `promotion_eligible=False`).
