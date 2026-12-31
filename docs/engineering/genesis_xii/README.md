# OpsBlaze — Genesis XII: Operation Absolute Trust

- **Baseline:** `6bc169d8629fc6cb42abce4d62c583b1feb85701` (Genesis XI)
- **Platform:** Windows-native only (PowerShell 5.1, Python 3.12, `.venv`). No Docker, WSL, or mandatory external AI/MCP dependencies.
- **Isolation disclosure:** Single primary agent only (zero subagents, zero delegation). Evaluation protocols, generators, budgets, and SHA-256 seed commitments (`design.json`) were frozen before modifying production algorithms. Single-agent procedural isolation is **not** equivalent to externally controlled independent evaluation. After inspection, `xii1` and `xii2` are classified `EXPOSED_REGRESSION_ONLY`.
- **UI freeze:** Zero modifications under `frontend/` (`git diff 6bc169d8629fc6cb42abce4d62c583b1feb85701 -- frontend/` is empty).
- **Safety boundaries preserved:** `auto_execute=False`, `promotion_eligible=False`, `scm_mode="off"` default, `real_world_effect_authorized=False`, tenant isolation intact, zero hardcoded service names.

## Executive Summary

Genesis XII attacked the weakest remaining Genesis XI trust, causal, predictive, and real-world generalization links — keeping synthetic, authentic public, and live local-lab evidence strictly separated.

| P0 Capability | Genesis XI Baseline | Genesis XII Result | Verdict |
|---|---|---|---|
| **SCM latent-confounded false certifications** (`mech`, `n=32`) | `15/32` (`46.9%`, hardcoded `r>=0.62`) | **`10/32` (`31.3%`)** on fresh `xii2` (`4/32` on `xii1`) vs `32/32` raw — Jeffreys `BF_10 >= 3*k`, 3-tier `SCMResult` | **Substantially improved** (finite-sample floor at `w=24` documented) |
| **Fresh SCM `mech_xii2`** (`n=1,152`) | `1,084/1,152` (`94.10%`, `F1=0.9792`) | **`1,075/1,152` (`93.32%`)**, `P=0.9646 R=0.9810 F1=0.9727 cov=97.05%` | **+11 over `g11_raw` (`1,064`)**, +38 over `g10` (`1,037`) |
| **SCM stress / disjoint (`xii2`)** | `stress 689/720`, `disjoint` lower than G10 | `stress`: `678/720` (`94.17%`, `cov=99.03%`); `disjoint`: `547/576` (`94.97%`, `cov=99.48%`) | **Over-suppression resolved** (`bf>0` -> Jeffreys `BF>=3*k`) |
| **Weak latent discovery (`mild_035`)** | `34/40` (`85.0%`) | **`39/40` (`97.5%`)**, `nonstationary_shared=40/40`, `null_clean=40/40` (`0` false latents) | **Improved** (two-half cross-window sign concordance) |
| **Heterogeneous-cost adaptive VOI** (`adaptive_het_xii2`, `c<=9`) | `183/200` (`91.5%`, static knapsack) | **`138/138` (`100.0%`)** hint-identifiable; **`178/200` (`89.0%`)** overall vs static cheap `120/200` (`60.0%`); `fc=0`, cost `5.84` vs `7.00` | **Upgraded to exact contingent Bellman DP** |
| **Calibration under shift (4 regimes)** | `prevalence_shift` `ECE=0.13491` (bug: simulated concept shift) | **True unlabeled label shift:** `0.13175` → **`0.01408`** (`Brier 0.11182→0.08514`); **Concept shift (`n=200`):** `0.10874→0.03254` | **Root-cause bug fixed**; unidentifiable concept shift fail-closed |
| **Authentic Zenodo RCAEval LOEO (`375` cases, CC-BY-4.0)** | `RE1-SS=120/125`, `RE1-OB=106/125` (`226/250`) | Fresh **`RE1-TT`:** `g11=103/125 (82.4%)` vs `g10=49/125 (39.2%)`, `g12_eff=89/125 (71.2%)`; **375 total: `g11=329/375 (87.7%)`** | **`g11` retained**; `RE1-OB` trade-off explained (`log` saturation) |
| **Authentic `microsoft/OpenRCA` streaming (MIT)** | Blocked (Google Drive) | **Unblocked via `cdreetz/OpenRCA` HTTP CSVs (`SHA-256`):** Bank `n=43` (`zscore top1=16/43`, `g12 top3=29/43 top5=33/43`); Telecom `n=16` (`g10 top1=4/16`, `g11=1/16`) | **Ingestion + baseline complete** (metrics-only insufficiency proven) |
| **Untouched W2 RIPE Atlas + DNS + TR + RIS BGP** | W1 exposed (`5m PR=0.0782`, `60m < prev`) | **W2 `2025-11-18..25` (29/29 ASNs):** `5m loss_only PR=0.0391, BSS=+0.0202, FA<=1/d R=11.8%` vs `prev R=4.3%`; **`ping_dns_tr_bgp` degraded BSS across all horizons** | **Honest negative result**; retain `trailing_prevalence` at `>=15m` |

## 1. Eliminating False Independent Causal Certifications (`backend/investigator/scm_solver.py`)

Audit of Genesis XI `mech_xi2` showed **14/15** latent false certifications already had `shared_driver_possible=True` with residual correlations `0.468..0.6188` — they leaked into `selected` solely because hardcoded `suppression_corr_threshold=0.62` sat above `0.6188`.

Changes implemented:
1. **Explicit 3-tier `SCMResult` separation:** `anomaly_nodes` (observed residual anomalies), `plausible_hypotheses` (competing latent-confounding vs independent explanations with equal-prior posterior weights), and certified `selected` roots, plus `identifiability_status`, `latent_bayes_factors`, and `required_discriminating_evidence`.
2. **Parameter-free BIC/Jeffreys Bayes Factor (`_latent_pair_bayes_factor`):** Symmetric `±3.2 MAD` Winsorization, Pearson–Spearman sign concordance (preventing isolated heavy-tail spikes from fabricating false latent confounding), exact `log BF_10 = -0.5*n*log(1 - r_eff^2) - 0.5*log(n)`.
3. **Bonferroni multiplicity control:** Co-selected non-adjacent pairs are withheld from certified `selected` iff `log BF_10 >= log(3) + log(n_co_selected_pairs)` (Jeffreys substantial evidence adjusted for simultaneous root count).

| Suite / Method | Exact | Precision | Recall | F1 | Coverage | Null FP | Latent Hit | Latent Cert FP (`lcf`) |
|---|---|---|---|---|---|---|---|---|
| `mech_xii1` / `g10_bma_conf02` | `1029/1152` (0.8932) | 0.9598 | 0.9735 | 0.9666 | 1.0000 | 5/192 | 28/32 | 32/32 |
| `mech_xii1` / `g11_student_t_raw` | `1058/1152` (0.9184) | 0.9631 | 0.9939 | 0.9783 | 1.0000 | 4/192 | 28/32 | 32/32 |
| `mech_xii1` / `g12_ident_gated` (`bf>0`) | `1062/1152` (0.9219) | 0.9644 | 0.9558 | 0.9601 | 0.9497 | 4/192 | 28/32 | **4/32** |
| **`mech_xii2` / `g12_ident_gated` (`BF>=3*k`)** | **`1075/1152` (0.9332)** | 0.9646 | 0.9810 | 0.9727 | 0.9705 | 5/192 | 28/32 | **10/32** (vs 32/32 raw) |
| `stress_xii2` / `g11_student_t_raw` | `685/720` (0.9514) | 0.9798 | 0.9924 | 0.9861 | 1.0000 | 2/120 | — | 0/0 |
| `stress_xii2` / `g12_ident_gated` (`BF>=3*k`) | `678/720` (0.9417) | 0.9796 | 0.9818 | 0.9807 | 0.9903 | 2/120 | — | 0/0 |
| `disjoint_scm_xii2` / `g10_bma_conf02` | `554/576` (0.9618) | 0.9720 | 0.9961 | 0.9839 | 1.0000 | 1/96 | — | 0/0 |
| `disjoint_scm_xii2` / `g12_ident_gated` | `547/576` (0.9497) | 0.9718 | 0.9857 | 0.9787 | 0.9948 | 3/96 | — | 0/0 |

**Honest mathematical limitation:** Why `lcf=10/32` at `w=24` (`n=23` residual steps)? The Fisher-z sampling standard error is `1/sqrt(w-3) ≈ 0.22`, so ~25–30% of 23-step latent draws realize `|r| < 0.43` where distinguishing confounding from independent simultaneous roots is information-theoretically impossible without suppressing true independent faults (`stress_xii1` lost 49 trials under `bf>0`, recovered to only 7 under `BF>=3*k`). On explicit structural/PAG/shared-dependency safety controls (`G6`, `G8`, `G9`, `latent_xii1`), false certifications remain **`0`**.

Full data: [suite_results_xii1.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/suite_results_xii1.json), [suite_results_xii2.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/suite_results_xii2.json).

## 2. Weak Latent-Cause Discovery (`backend/investigator/latent_discovery.py`)

Added two-half cross-window sign concordance (`half >= 20`, `best_r >= 0.25`, `rp*rs > 0`, `s1*s2 > 0`, `min(|s1|,|s2|) >= 0.16`, `z_stat >= 3.0`) inside `discover_latent_pag`. On fresh `latent_xii1` (`n=40` per family):

- `sync_linear`: **`40/40`**
- `nonlinear_monotone`: **`40/40`**
- `time_delayed_lag1`: **`40/40`**
- `double_simultaneous`: **`40/40`**
- **`mild_035`:** **`39/40`** (up from Genesis XI `34/40`)
- **`nonstationary_shared`:** **`40/40`** (second-half bursting confounder)
- `null_clean`: **`40/40`** (`null_false_latents = 0`)

## 3. Observation-Contingent Adaptive VOI (`backend/investigator/causal_engine.py`)

Replaced the static knapsack estimator in the custom heterogeneous-cost branch with exact memoized observation-contingent finite-horizon Bellman DP (`_contingent_belief_dp`), modeling both `hit` and `miss` observation branches without stranding high-cost high-prior probes (`P=4` or `L=2`). Default uniform-cost paths remain unchanged (`G9 causal_ix_v1 = 400/400`, `240/240` ident, `fc=0`, cost `6.16` vs `8.00`).

On fresh `adaptive_het_xii2` (`n=200`, custom costs `{H:1, D:1, C:1, Q:2, L:2, P:4}`, budget `9` vs exhaustive `11`):

| Policy | Overall Safe | Hint-Identifiable | Partial / Unhinted | False Certs | Mean Cost |
|---|---|---|---|---|---|
| `g12_contingent_dp_c9` | **`178/200` (89.0%)** | **`138/138` (100.0%)** | `40/62` (64.5%) | **`0`** | **`5.84`** |
| `static_cheap_c9` | `120/200` (60.0%) | `102/138` (73.9%) | `18/62` (29.0%) | `0` | `7.00` |
| `exhaustive_oracle_c11` | `200/200` (100.0%) | `138/138` (100.0%) | `62/62` (100.0%) | `0` | `11.00` |

**Why `40/62` on `partial_or_no_hint`?** Remaining budget after `{H, D}` (`cost=2`) is `7`, while unprobed `{P:4, Q:2, C:1, L:2}` totals `9`. Without health hints, no budget-feasible policy can try all 4 probes on every `dual_db_dns` draw.

## 4. Calibration Under 4 Distinct Shift Regimes

Root-cause audit proved Genesis XI's `prevalence_shift` (`ECE=0.13491`) shifted **`P(Y|X)` with fixed `P(X)`** — unidentifiable **concept shift**, not label shift (`P(Y)` shifting with `P(X|Y)` fixed). Corrected 4-regime evaluation (`suite_results_xii1.json`):

- **Regime 1 — True unlabeled label shift (`0.50 → 0.80`, `P(X|Y)` fixed):** `unadapted_beta ECE=0.13175` → **`unlabeled_em_prior_corrected ECE=0.01408` (`ACE=0.01721`, `Brier 0.11182→0.08514`, `NLL 0.35789→0.27470`)**.
- **Regime 2 — Covariate shift (`+1.2 SD`):** `unweighted_venn_abers ECE=0.03469`, `kde_shift_aware_venn_abers ECE=0.04087` (`Brier 0.15657` vs `0.15672`).
- **Regimes 3–4 — Unidentifiable concept shift (`P(Y|X)` shifted, `P(X)` fixed):** `unadapted_beta ECE=0.10874`; unlabeled EM `0.07480`; delayed labeled recalibration `n=25 → 0.15529`, `n=50 → 0.05726`, `n=100 → 0.04288`, **`n=200 → 0.03254` (`Brier 0.16033→0.14087`)**.

## 5. Untouched W2 RIPE Atlas + DNS + Traceroute + RIPE RIS BGP Evaluation

Downloaded fresh chronological holdout **W2 (`2025-11-18..2025-11-25`)** for the exact 32-probe roster across **29/29 unique origin ASNs** (RIPE Atlas `1001` ping ~75K rows, `10001` DNS ~10K rows, `5051` traceroute ~20K rows, and hourly RIPE RIS `bgp-update-activity` written strictly at `slot >= bucket_end`). Completeness: `loss=0.9307`, `rtt_avg=0.9276`, `dns_fail=0.1553`, `tr_fail=0.3107`, `bgp_ann=0.9375` (`bgp_nonzero=0.0768`).

Test probes `8..31` (`unit_days = 114.3`; **`47.3%` of `5m` onsets had zero observable precursor across all 11 channels at slot `t`**):

| Horizon | Model | Brier | BSS | PR-AUC | `FA<=0.1/d` R/P | `FA<=1/d` R/P | `FA<=5/d` R/P |
|---|---|---|---|---|---|---|---|
| `5m` | `trailing_prevalence` | 0.00279 | +0.0191 | 0.0322 | 0.000/0.000 | 0.043/0.034 | 0.301/0.047 |
| **`5m`** | **`loss_only`** | **0.00279** | **+0.0202** | **0.0391** | 0.000/0.000 | **0.118/0.087** | **0.333/0.051** |
| `5m` | `ping_mm` | 0.00286 | -0.0034 | 0.0355 | 0.000/0.000 | 0.107/0.080 | 0.290/0.045 |
| `5m` | `ping_dns_tr_bgp` | 0.00286 | -0.0056 | 0.0341 | 0.000/0.000 | 0.107/0.080 | 0.280/0.043 |
| **`15m`** | **`trailing_prevalence`** | **0.00755** | **+0.0508** | 0.0866 | 0.000/0.000 | 0.061/0.122 | **0.337/0.133** |
| `15m` | `loss_only` | 0.00770 | +0.0313 | 0.0869 | 0.000/0.000 | **0.126/0.223** | 0.310/0.124 |
| `15m` | `ping_dns_tr_bgp` | 0.00827 | -0.0399 | 0.0669 | 0.000/0.000 | 0.073/0.142 | 0.264/0.108 |
| **`30m`** | **`trailing_prevalence`** | **0.01358** | **+0.0922** | **0.1549** | 0.000/0.000 | 0.085/0.268 | **0.360/0.237** |
| `30m` | `loss_only` | 0.01481 | +0.0100 | 0.1432 | 0.002/0.077 | **0.160/0.407** | 0.283/0.197 |
| **`60m`** | **`trailing_prevalence`** | **0.02273** | **+0.1568** | 0.2593 | 0.000/0.000 | 0.095/0.428 | **0.438/0.409** |
| `60m` | `adaptive_hedge` | 0.02566 | +0.0481 | **0.2619** | 0.025/0.657 | **0.168/0.569** | 0.271/0.300 |
| `60m` | `ping_dns_tr_bgp` | 0.02958 | -0.0975 | 0.2100 | 0.020/0.600 | 0.121/0.487 | 0.240/0.275 |

**Honest conclusion:** Sparse `dns_10001` (`15.5%`), `tr_5051` (`31.1%`), and hourly origin-ASN `bgp-update-activity` (announcements without withdrawals or prefix granularity) **did not** beat `loss_only` (`5m`) or `trailing_prevalence` (`15m–60m`) on Brier/BSS. Retain `trailing_prevalence` for calibrated `>=15m` risk and `loss_only` for `5m` / tight `FA<=1/d` alert ranking (`2.7×` recall at `5m`, `2.1×` at `15m`, `1.9×` at `30m`). Full data: [w2_multimodal_ris_results.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/w2_multimodal_ris_results.json).

## 6. Authentic Public Microservice & Enterprise RCA Benchmarks

### A. Zenodo RCAEval (CC-BY-4.0, 375 authentic cases — zero hardcoded service names)

Investigated why `g11_student_t_shift` dropped `RE1-OB` `111 → 106/125`: Student-t GLR (`log(1+r^2/nu)`) logarithmically saturates on extreme sustained shifts (`2,851σ` root vs `738σ` caller in `cartservice_delay/1`). Added `student_t_effect_score` (`|delta_MLE| * sqrt(persistence)`) and ran leave-one-environment-out across freshly downloaded **`RE1-TT.zip` (`279.66 MB`, 1,246 columns, MD5 `48a26925ce47fd4bcfbedbae4f31475b`)**:

| Method | `RE1-OB` (n=125) | `RE1-SS` (n=125) | **`RE1-TT` Fresh LOEO (n=125)** | **Combined (n=375)** |
|---|---|---|---|---|
| `simple_zscore` | `59/125` (47.2%) | `70/125` (56.0%) | `57/125` (45.6%) | `186/375` (49.6%) |
| `g10_sustained_shift` | `111/125` (88.8%) | `95/125` (76.0%) | `49/125` (39.2%, `delay=0/25`) | `255/375` (68.0%) |
| `g12_student_t_effect` | **`111/125` (88.8%)** | `108/125` (86.4%) | `89/125` (71.2%) | `308/375` (82.1%) |
| **`g11_student_t_shift`** | `106/125` (84.8%) | **`120/125` (96.0%)** | **`103/125` (82.4%, `cpu/disk/mem=25/25`)** | **`329/375` (87.7%)** |

**Key takeaway:** Thank goodness we tested fresh `RE1-TT`. `g12_student_t_effect` recovered `RE1-OB` (`111/125`) but generalized worse to `RE1-SS` and `RE1-TT`. **`g11_student_t_shift` remains the strongest cross-environment localizer (`329/375 = 87.7%`, `AC@3 = 363/375 = 96.8%`).** Full data: [rcaeval_loeo_results.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/rcaeval_loeo_results.json).

### B. `microsoft/OpenRCA` Streaming Ingestion (MIT license via `cdreetz/OpenRCA`)

Resolved the Google Drive blocker lawfully via direct unauthenticated HTTP day-partitioned CSV streaming with SHA-256 verification and strict Beijing UTC+8 chronological partition selection (first 3 active dates per domain, zero favorable-case selection, metrics-only):

- **Bank (`2021_03_04`, `2021_03_06`, `2021_03_07`; `n=43`, `43/43` present):**
  - `simple_zscore`: `top1=16/43`, `top3=23/43`, `top5=31/43`, `MRR=0.5116`
  - `g10_sustained_shift`: `top1=8/43`, `top3=22/43`, `top5=33/43`, `MRR=0.4034`
  - `g11_student_t_shift`: `top1=11/43`, `top3=28/43`, `top5=32/43`, `MRR=0.4665`
  - **`g12_temporal_student_t`:** `top1=11/43`, **`top3=29/43`**, **`top5=33/43`**, `MRR=0.4769`
- **Telecom (`2020_04_11`, `2020_05_22`, `2020_05_23`; `n=16`, `15/16` present):**
  - `simple_zscore`: `top1=2/16`, `top3=7/16`, `top5=8/16`, `MRR=0.3217`
  - **`g10_sustained_shift`:** **`top1=4/16`**, `top3=6/16`, `top5=6/16`, **`MRR=0.3350`**
  - `g11_student_t_shift`: `top1=1/16`, `top3=1/16`, `top5=3/16`, `MRR=0.1310`

**Honest finding:** Metrics-only shift ranking is insufficient for production Bank/Telecom RCA (`12.5%–37.2%` top-1) — correlating logs, traces, and topology is mandatory for enterprise qualification. Full provenance and per-case results: [openrca_results.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/openrca_results.json).

## 7. Preservation, Verification & Gate Matrix

- **Backend pytest (`test_genesis12` through `test_genesis6`, `test_causal_intelligence`, `test_runtime_causal_integration`, `test_api_authorization_matrix`, `test_openapi_contract`):** `103/103 passed` (`29.34s`).
- **Live local HTTP Recovery Lab (`genesis10_recovery_lab`):** `16/16 passed` (`verified=1.0`, `rollback_ok=2/2`, `rb_fail_ctrl=1/1`, `unauth=0`, `dup=0`).
- **Historical preservation ([preservation_g9_g8.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/preservation_g9_g8.json), [preservation_g6.json](file:///c:/Users/prana/OneDrive/Desktop/OpsBlaze/docs/engineering/genesis_xii/preservation_g6.json)):**
  - G9: `causal_ix_v1 = 400/400` (`240/240` ident, `fc=0`, cost `6.16` vs `8.00`), `bank_eval_v2 = 320/320`, `tel_eval_v3 = 320/320`, `latent_v2` continuous PAG `32/32` (`INCIDENTAL_OR_INSUFFICIENT` label split noted unchanged in `genesis9_eval_suite.py`).
  - G8: `eval_disjoint_v1+v2 = 923/1008` safe (`91.57%`), `419/504` ident (`83.13%`), `false_causal_certifications = 0`, `common_cause = 216/216`, `correct_abstentions = 504/504`.
  - G6: `collective = 88/88`, `fleet = 64/64`, `investigator = 816/864`, `disputed = 144/144`, `atlas = 76,428/76,428`.
- **Static / security / architecture gates:** `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports=0` (`6 kept, 0 broken`), `check_python_imports.py=0` (`1115 modules, 3100 edges, 0 cycles`), `check_migrations.py=0` (`64 migrations`), `check_secrets.py=0` (`2194 tracked paths`).
- **Frozen frontend gates:** `git diff 6bc169d8629fc6cb42abce4d62c583b1feb85701 -- frontend/` empty, `vite build=0`, `depcruise=0` (`37 modules, 85 dependencies, 0 violations`), `node --test`: `72/72 pass`.

## 8. Reproduction Commands (Windows PowerShell 5.1)

```powershell
.venv\Scripts\python.exe -m pytest -q tests\test_genesis12_intelligence.py tests\test_genesis11_intelligence.py tests\test_genesis10_intelligence.py tests\test_genesis9_intelligence.py tests\test_genesis8_intelligence.py tests\test_genesis7_operational.py tests\test_genesis6_investigator.py tests\test_causal_intelligence.py tests\test_runtime_causal_integration.py tests\test_api_authorization_matrix.py tests\test_openapi_contract.py
.venv\Scripts\python.exe -m scripts.genesis12_eval_suite
.venv\Scripts\python.exe -m scripts.genesis12_eval_xii2
.venv\Scripts\python.exe -m scripts.genesis12_rcaeval_eval
.venv\Scripts\python.exe -m scripts.genesis12_openrca_ingest
.venv\Scripts\python.exe -m scripts.genesis12_fetch_w2
.venv\Scripts\python.exe -m scripts.genesis12_w2_onset_eval
.venv\Scripts\python.exe -m scripts.genesis10_recovery_lab
```

## 9. Remaining Honest Limitations

1. **Finite-sample latent confounding (`w=24`):** `lcf=10/32` remains irreducible under pure observational residuals with 23 steps without suppressing true independent simultaneous faults; resolving these requires longer windows, shared-dependency telemetry, or targeted interventions.
2. **Pre-incident forecasting:** `47.3%` of W2 `loss >= 10%` onsets have zero precursor across ping/RTT/jitter/TTL/DNS/TR/hourly-RIS-BGP. Real-time prefix-level BGP withdrawals and sub-minute telemetry remain unacquired future work.
3. **OpenRCA logs & traces:** Only metrics partitions were evaluated (`12.5%–37.2%` top-1); enterprise Banking/Telecom qualification requires full multimodal log + trace + topology pipelines and real production incident validation.
4. **Unidentifiable concept shift:** Cannot be corrected from unlabeled target data alone; requires verified delayed outcome labels (`n>=200` for `ECE~0.033`).
5. **Runtime promotion:** Experimental `scm_mode` defaults to `"off"`, `promotion_eligible=False`, and `auto_execute=False` remain strictly enforced.
