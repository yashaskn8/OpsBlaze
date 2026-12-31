# Genesis XIV Qualification — Deep Intelligence, Generalization & Fast RCAEval Ingestion

Baseline: [`ad6f88cb8fbcc72f863d7704c00c2f63b77b3bb7`](https://github.com/yashaskn8/OpsBlaze/commit/ad6f88cb8fbcc72f863d7704c00c2f63b77b3bb7) · [Protocol & SHA-256 Commitments](design.json) · [Preservation & Gates](preservation.json) · [RCAEval Perf Profile](rcaeval_perf_profile.json) · [Adaptive 735 Qualification](adaptive_solver_735.json)

> **Isolation & safety disclosure:** Single primary agent only (zero subagents, zero delegation). Evaluation protocols, generators, budgets, and SHA-256 seed commitments were frozen in [`design.json`](design.json) before editing Genesis XIV algorithms; procedural isolation on one Windows host is NOT equivalent to externally controlled independent evaluation. All new capabilities remain opt-in/offline (`auto_execute=False`, `promotion_eligible=False`, `scm_mode="off"` default, `real_world_effect_authorized=False`). **Frontend strictly frozen** (`git diff ad6f88c..HEAD -- frontend/` is empty).

## Headline Gains Over Genesis XIII

| Capability | Population (Exposure) | Genesis XIII | Genesis XIV | Delta / Key Note |
|---|---|---:|---:|---|
| Topology-challenge localization | `topology_xiv1` (fresh frozen, `n=864`) | `583/864` (67.48%) | **`724/864` (83.80%)** | **+16.32 pp**; `unc 370 → 437/576`; `0/288` false shared certs |
| Exposed G13 SCM localization | `causal.json` (exposed, `n=1,008`) | `901/1008` (89.38%) | **`946/1008` (93.85%)** | `missing_edges 68 → 117/144`; `FP 162 → 52`; `0/336` shared false certs |
| Adaptive evidence acquisition | `adaptive_xiv1` (fresh frozen, `n=384`, 4 calls / 9 units) | `226/384` (`c=2,308`, `fc=30`) | **`250/384` (`c=2,148`, `fc=0`)** | +24, −160 cost units, **`fc 30 → 0`** (`partial_unavailable 34/48` vs `6/48`) |
| Exposed G13 acquisition replay | `acquisition.json` (exposed, `n=448`) | `285/448` (`c=2,613`, `fc=0`) | **`292/448` (`c=2,437`, `fc=0`)** | `misleading 6 → 10/64`, `silent 6 → 9/64`, `repeated 59/64` |
| OpenRCA Telecom comp-excl (`D5+`) | Authentic OpenRCA (`n=29`, 6 days, 9-fam inv) | `16/29` (G13 pub `14/29`) | **`19/29` (65.5%)** | Zero presence/component features; `B→T` `9 → 18/51`, `T→B` `23 → 72/136` |
| OpenRCA Bank chrono (`D5+`) | Authentic OpenRCA (`n=56`, 9-fam inv) | `40/56` (`g13_et_rel`) | **`43/56` (`ens 45/56`)** | 9-family invariant features beat `g13_et_rel` (G13 sensor-ID model remains `50/56`) |
| `RE1 → RE3` code-fault transfer | Authentic RCAEval (`n=90`, zero RE3 labels) | `63/90` (70.0%) | **`73/90` (81.1%)** | `g14_pl_inv`: OB **`30/30`** (`MRR=1.000`), SS `24/30`, TT `19/30` |
| Unified `AdaptiveInvariantEnsemble` | `RE1+RE2+RE3` LOEO (`n=735`, zero target arch labels) | `675/735` (91.84%) | **`687/735` (93.47%)** | `MRR 0.951 → 0.961`; `RE1 355/375`, `RE2 245/270`, `RE3 87/90` |
| Unified `ALL →` other architectures | `RE1+RE2+RE3` (`n=735`, train on 2 other archs) | `673/735` (91.56%) | **`685/735` (93.20%)** | `MRR 0.951 → 0.960`; `RE3 80 → 86/90` |
| Strict `OTH →` (cross-bench + cross-arch) | `RE1+RE2+RE3` (`n=735`, zero target bench OR arch) | `652/735` (88.71%) | **`668/735` (90.88%)** | **`RE3 64 → 81/90` (+17)**; `RE2 242 → 245/270` |
| Untouched `RE2` multimodal (`270`) | `FIRST_LOOK_GENESIS_XIV` (`n=270`, incl. `socket`) | — | **`247/270` (`g12_effect`, 91.5%)** | `socket 45/45`; child-subtracted trace `tr_self_lat_z` **`99/180 → 111/176`** (`0.97× → 2.38×` SNR) |
| Nonlinear concept-shift calibration | `calibration_xiv1` (fresh, `n=200` labels) | Platt `0.1198` (G13 `0.1332` sin) | **`0.0409`** (`0.0301` at `n=500`) | Exposed G13 sin: `0.1332 → 0.0394` (`n=200`) |
| Naturally occurring pre-incident | Authentic UCI **MetroPT-3** (4 real failures, `132.7` bg days) | — | **`4/4`** at `FA ≤ 1/d` | `mahalanobis_1h` leads `[19.33, 19.17, 0.08, 14.42]h` |
| Inherited backend regressions | Full Windows-native `pytest` | `4,583` pass, **`4` fail** | **`4,512` pass, `0` fail** | All 4 fixed + Recovery Lab X `16/16`, `0` loopback tracebacks |

---

## 1. Incomplete Topology & Collective SCM Causal Intelligence

Receipts: [`suite_results_xiv1.json`](suite_results_xiv1.json) · [`scm_g14_vs_g13.json`](scm_g14_vs_g13.json) · Modules: `backend/investigator/topology_inference.py`, `backend/investigator/scm_solver.py`

Implemented opt-in `discover_topology=True`, `extended_bases=True` (`softsign` + `hinge`), and `empirical_restoration_gates=True` (replacing single-block worst-outlier `maxima.max()` across 39 heavy-tail blocks with empirical `(1−α)` calibration quantile). `infer_topology_hypotheses` audits declared edges by BIC (checking nonlinear bases before pruning stale edges), reorients reversed declared edges *before* adding missing links when invariance is decisively restored (`|z_v| ≥ 3.0`, `|z_u_flip| < 2.0`, `< 0.40·|z_v|`, Bayes factor ≥ `e^2.0`), discovers missing contemporaneous and lag-1 edges strictly from normal `fit` via partial-residual screening + two-half sign concordance, enforces acyclicity, and breaks Markov equivalence via **Cauchy-slab sparse mechanism shift NLL**.

**Fresh frozen `topology_xiv1` (`n=864`, 8 families × 18 systems × 6 arms; `g13` vs `g14`):**

| Family (`n=108`, `id_n=72`) | G13 loc | G14 loc | G13 unc | G14 unc | Graph (`decl_tp → sel_tp / true`, `sel_fp`) | Shared false cert |
|---|---:|---:|---:|---:|---|---:|
| `missing_50` | 42 | **101** | 28 | **54** | `57 → 86 / 108` (`fp=11`) | `0/36` |
| `missing_75` | 58 | **85** | 36 | **48** | `30 → 52 / 94` (`fp=8`) | `0/36` |
| `empty_graph` | 36 | **78** | 26 | **44** | `0 → 37 / 105` (`fp=7`) | `0/36` |
| `reversed_edges` | 38 | **50** | 24 | **32** | `48 → 54 / 109` (`fp=75`) | `0/36` |
| `hidden_intermediate` | 92 | **101** | 58 | **67** | `72 → 78 / 90` (`fp=0`) | `0/36` |
| `mixed_nonlinear` | 103 | **105** | 60 | **61** | `110 → 109 / 110` (`fp=2`) | `0/36` |
| `clean_control` | **106** | 102 | **68** | 65 | `108 → 108 / 108` (`fp=0`) | `0/36` |
| `wrong_spurious` | **108** | 102 | **70** | 66 | `112 → 112 / 112` (`fp=15`) | `0/36` |
| **Total** | `583/864` | **`724/864`** | `370/576` | **`437/576`** | — | **`0/288`** |

**Exposed G13 `causal.json` replay (`n=1,008`):** `loc_exact: 901 → 946`, `missing_edges: 68 → 117/144` (`unc 45 → 65/96`), `asymmetric: 132 → 138/144` (`unc 77 → 87/96`), `serial_t: 140 → 141/144` (`unc 79 → 84/96`), `cov: 556 → 594/672`, `unc: 550 → 584/672`, `multi_cert_exact: 238 → 261/336`, `FP: 162 → 52`, `FN: 4 → 20`, `sh_obs_indep = 0/336`, `sh_rest_indep = 0/336` (`sh_rest_any: 1 → 6/336` single-node attributions, zero simultaneous false independent claims).

**Rejected intermediate & honest trade-off:** Narrow Gaussian-slab orientation (`slab_var=17`) falsely flipped declared edges on extreme shifts (`extreme: 136 → 92/144`); replaced by Cauchy slab + invariance gate (`134/144`, `unc 88/96`). Prune+pre-flip reduced `wrong_spurious` `sel_fp` from `54` to `15` and lifted `hidden_intermediate` `92 → 101/108`. Because `discover_topology=True` carries `~15×` uncached CPU cost and small regressions on `clean_control` (`−4`) / `wrong_spurious` (`−6`), it remains opt-in (`discover_topology=False` default).

---

## 2. Adaptive Evidence Intelligence

Receipts: [`suite_results_xiv1.json`](suite_results_xiv1.json) · [`acquisition_g14.json`](acquisition_g14.json) · Module: `backend/investigator/adaptive_robust.py`

Implemented `run_robust_adaptive_investigation`: online Beta-posterior update of `service_health` hint reliability (`r_eff ∈ [0.20, 0.78]`, prior `α=2.0, β=1.0`), robust mixture contingent Bellman DP (`repeated_prior=0.14`), and strict `certifiable_root_causes` filtering (withholding any root cause supported solely by `service_health` observations without corroboration from a direct diagnostic probe).

- **Fresh frozen `adaptive_xiv1` (`n=384`, incl. `partial_unavailable`, 4 calls / 9 units):** `fixed 199/384` (`c=1,994`, `fc=28`), `xii 223/384` (`c=2,308`, `fc=30`), `joint 226/384` (`c=2,308`, `fc=30`), **`g14_robust 250/384` (`c=2,148`, `fc=0`)** — `partial_unavailable` rose from `6/48` (`fc=30`) to **`34/48` (`fc=0`)**.
- **Exposed G13 `acquisition.json` (`n=448`, 4 calls / 9 units):** `fixed 229/448` (`c=2,251`), `xii 285/448` (`c=2,591`), `joint 285/448` (`c=2,613`), **`g14_robust 292/448` (`c=2,437`, `fc=0`)** (`misleading 6 → 10/64`, `silent 6 → 9/64`, `repeated 59/64`, `shared 64/64`, `clean 64/64`).

---

## 3. Adaptive Domain Ranking, Multimodal SNR Diagnosis & OpenRCA / RCAEval

Receipts: [`adaptive_solver_735.json`](adaptive_solver_735.json) · [`openrca_inv9.json`](openrca_inv9.json) · [`openrca_pl_invariant.json`](openrca_pl_invariant.json) · [`re3_multimodal_g14.json`](re3_multimodal_g14.json) · [`re2_loeo_results.json`](re2_loeo_results.json) · [`rcaeval_cross_transfer.json`](rcaeval_cross_transfer.json) · Module: `backend/investigator/domain_ranker.py`

### Why `g14_pl_inv` hit `87/90` on RE3 yet regressed on RE1/RE2 — and why multimodal graph methods lost

1. **Linear vs nonlinear regime mismatch:** On small-sample `RE3` (`n_tr=60`), L2-regularized linear `Plackett-Luce` achieved NLL `0.192` and `87/90` (`96.7%`) with low split variance. On `RE1` (`loss` / `delay` nonlinear interactions), `pl_inv` dropped to `323–336/375` (`23/39` misses at rank `#2`), and under cross-domain OpenRCA shifts `pl_inv` collapsed (`T→B: 34/136`, `B→T: 8/51`, `OTH→RE2` NLL `0.878`).
2. **Multimodal SNR audit (downstream storm anti-signal):**
   - `RE2`: `g12_effect` = **`30.31×`** median truth vs max-other (`247/270`), while `log_nov` = **`0.00×`** (`37/269`), `log_ez` = **`0.02×`** (`22/259`), `tr_ez` = **`0.28×`** (`21/172`), raw `tr_lat_z` = `0.97×` (`99/180`).
   - Child-subtracted **`tr_self_lat_z`** (C++ `pc.index_in` + `np.bincount`) jumped `RE2` trace accuracy from `99/180` (`0.97×`) to **`111/176` (`63.1%`, `2.38×` SNR)** — removing caller-side latency propagation!
   - `RE3` (code faults): raw `tr_lat_z` (`2.60×`, `26/52`) beat `tr_self_lat_z` (`0.18×`, `20/52`) because code defects frequently surface via child/downstream waits; `tr_err_z` remained `0.00×` (`0/60`) and `log_ez` `0.32×` (`21/90`).

### `AdaptiveInvariantEnsemble` (zero dataset IDs, zero fault labels, 9 SRE families)

`fit_adaptive_invariant_ensemble` selects weights strictly via **training-only inner leave-one-group-out CV NLL** (capped at 3 disjoint folds, softmax `exp(-4·ΔNLL)`, dropping experts below `5%` relative weight) over `ExtraTrees(inv)`, `RandomForest(inv)`, `ExtraTrees(concat)`, and optional `PlackettLuceRanker` — automatically assigning `pl_inv` `0.460` on `RE3`, `0.198` on `RE1`, and `0.066` on `OTH→RE2`. Reports `epistemic_entropy` and `expert_disagreement` per prediction, with an optional near-tie `self_trace_tiebreak` (`margin < 0.08`, `mx ≥ 0.5`).

| Split (`n=735`, zero target arch labels) | `g13_et_rel` | `AdaptiveInvariantEnsemble` (`ad`) | `+ self_trace_tiebreak` (`ad_tb`) | `MRR` (`g13 → ad_tb`) |
|---|---:|---:|---:|---:|
| **Within-benchmark LOEO** | `675/735` (91.84%) | `686/735` (93.33%) | **`687/735` (93.47%)** | `0.9514 → 0.9612` |
| — `RE1` (`375`) / `RE2` (`270`) / `RE3` (`90`) | `346` / `246` / `83` | `355` / `244` / `87` | **`355`** / `245` / **`87`** | — |
| **Unified `ALL →` other 2 archs** | `673/735` (91.56%) | `684/735` (93.06%) | **`685/735` (93.20%)** | `0.9512 → 0.9601` |
| — `RE1` (`375`) / `RE2` (`270`) / `RE3` (`90`) | `347` / `246` / `80` | `354` / `244` / `86` | **`354`** / `245` / **`86`** | — |
| **Strict `OTH →` (zero target bench OR arch)** | `652/735` (88.71%) | **`668/735` (90.88%)** | **`668/735` (90.88%)** | `0.9358 → 0.9475` |
| — `RE1` (`375`) / `RE2` (`270`) / `RE3` (`90`) | `346` / `242` / `64` | `342` / **`245`** / **`81`** | `342` / **`245`** / **`81`** | — |

**Note on the 95% target:** Unweighted bagged invariant trees (`ET_cat + ET_inv + RF_inv`, without `pl_inv`) hit **`357/375` (`95.2%`)** on `RE1` and **`689/735` (`93.74%`)** overall (`OTH→`: `674/735 = 91.70%`). The gap to `95%` across all `735` is concentrated in low-observability `re2tt`/`re1tt` packet-`loss` and `delay` cases where the injected service emits zero or weak metric shifts (`ts-auth-service` `loss_3`: `truth_kpis = []`).

### OpenRCA (all 136 Banking + 51 Telecom incidents, 9-family invariant features, exposed regression)

`g14_et_inv9` (cached outside OneDrive in `%LOCALAPPDATA%\OpsBlazeCache\openrca\openrca_inv9.pkl`, zero component names / sensor-presence flags):
- **Bank:** chrono `43/56` (`g14_ens_inv9: 45/56` vs `g13_et_rel 40/56`), comp-excl `102/136` (`g13_et_rel 106/136`), cross-domain `T→B` **`72/136`** (vs `23/136`, **3.1×**; linear `pl_inv9` `34/136`). (6-family `openrca_pl_invariant.json`: `T→B 74/136`, `PRESENCE_ONLY=0–1/56`.)
- **Telecom:** chrono **`16/29`** (vs `14/29`; `pl_inv9 9/29`), comp-excl all **`35/51`** (vs `34/51`), comp-excl `D5+` **`19/29`** (vs `16/29`, G13 published `14/29`), cross-domain `B→T` **`18/51`** (vs `9/51`, **2.0×**; `pl_inv9 8/51`). (Extra trace sampling across `2020_05_26..31`: `28/51` incidents, label present `7/51`, trace-only top-1 `5/51`.)

---

## 4. Genuine Pre-Incident Prediction & Information Audit

Receipt: [`metropt3_and_mi.json`](metropt3_and_mi.json) · Script: `scripts/genesis14_metropt_prepare.py`

- **RIPE Atlas ICMP Mutual-Information Audit (exposed W3/W4):** W3 `I(Y; rtt_z ≥ 2) = 0.000582 / 0.02641 bits` (**2.20%**); W4 `0.000231 / 0.02074 bits` (**1.11%**) — quantitatively confirming ICMP-only probes lack precursor information for high-recall 5-minute warnings.
- **Authentic Naturally Occurring Failures — UCI MetroPT-3 (`1,516,948` rows → `61,392` 5m bins, `50,782` observed, `15/15` sensors, `132.72` bg days, zero fault injections):** `mahalanobis_1h` caught **`4/4`** failures at `FA ≤ 1/d` (`leads_hours_pre24h = [19.33, 19.17, 0.08, 14.42]`, `bg_ep=0.995/d`), `1/4` at `FA ≤ 0.1/d` (`7.67h`). Descriptive only (`n=4` failures).

---

## 5. Hierarchical Concept-Shift Calibration

Receipts: [`suite_results_xiv1.json`](suite_results_xiv1.json) · [`calibration_rbf_g13.json`](calibration_rbf_g13.json) · Module: `backend/investigator/calibration.py`

`HierarchicalConceptCalibrator` selects via inner K-fold NLL CV among `source`, `hierarchical_affine`, and residual `hierarchical_rbf`, returning `identifiable=False` at `n_tgt=0`. On fresh `calibration_xiv1` (`cos+tanh` nonlinear shift), `n=200` ECE fell from Platt `0.1198` to **`0.0409`** (`0.0301` at `n=500`). On exposed G13 sine-shift, `0.1332 → 0.0394` (`24/24` CV picked `hierarchical_rbf`; `0.0341` at `n=500`).

---

## 6. Ingestion & Solver Bottleneck Elimination

Receipt: [`rcaeval_perf_profile.json`](rcaeval_perf_profile.json) · Scripts/Modules: `scripts/rcaeval_fast_pipeline.py`, `backend/investigator/domain_ranker.py`

- **Non-OneDrive Zstd Parquet caches (`%LOCALAPPDATA%\OpsBlazeCache\rcaeval\`):** moved `3.54 GB` (`1,324` files: `RE1`, `RE2`, `RE3`) atomically outside OneDrive (zero re-downloads). Preserved `v1` Parquet caches alongside `v2` (`re1_v2 10.69 MB`, `re2_v2 7.11 MB`, `re3_v2 2.65 MB`).
- **RCAEval `v2` cold ingest (8 workers, `use_threads=False` inside workers, eager Arrow array release):** `RE1 66.7s`, **`RE2 64.5s`** (`43.63M` log rows + `101.81M` trace spans **incl. child-subtracted self-duration**, peak worker RSS `910.25 MB`, vs **>15 min stalled** previously), `RE3 11.4s` (`296.43 MB` RSS). **Warm reload of all `735` cases: `0.085s`.**
- **Solver training bottlenecks eliminated:** Python-loop `Plackett-Luce` (`2.55s`) → vectorized BLAS matrix + warm-started ridge path **`102.2ms`** (`25×` faster); `ExtraTrees`/`RandomForest` `n_jobs=1` (`6.21s`/`4.63s`) → pre-packed contiguous `float32` matrices + `n_jobs=8` (**`0.82s` each, `7.6×` faster**); `predict_batch` eliminates per-incident `joblib` threadpool wakeups (`360` cached `unified_other_arch` incidents scored in **`1.2s`**).

---

## 7. Inherited Fixes, Preservation & Remaining Blockers

- **All 4 inherited pytest failures resolved:** Restored `backend/security_forecasting.py` byte-for-byte to `9ff4ce4` (G3 LF SHA-256 pin `2b1c3909...`), moving `forecast_event_risk`/`predict_incident_onsets` to `backend/investigator/predictive_engine.py`; updated `tests/test_genesis2_runtime_receipt_scope.py` to match intentional G8 probe-priority ordering.
- **Recovery Lab X loopback traceback fixed:** Handled `(BrokenPipeError, ConnectionAbortedError, ConnectionResetError)` in `scripts/genesis10_recovery_lab.py` `_Handler._send`; verified **`16/16` passed, `0` tracebacks**.
- **Final verification (`preservation.json`):** `4,512 passed, 0 failed, 2 POSIX skips, 82 deselected, 714 subtests passed` (`tests/test_genesis14_intelligence.py` **`8/8`** pass incl. `AdaptiveInvariantEnsemble`); `genesis9_causal_ix` `400/400` (`240/240` ident, `fc=0`); G9 synthetic Banking/Telecom `320/320` each; `lint-imports` `6/6`; `check_python_imports` `0` cycles; `check_migrations` `64`; `check_secrets` clean; `compileall`, `ruff`, `bandit` pass; **UI freeze verified** (`frontend` diff empty vs `ad6f88c`, `build`, `depcruise 0`, `72/72` Node tests, `packaged-accessibility.mjs` pass).
- **Remaining open blockers:** Production gates G1–G6 remain open. Authentic real-world multi-root datasets and larger naturally occurring IT-infrastructure pre-incident corpora (beyond `n=4` MetroPT-3 failures) remain unavailable; `discover_topology=True` CPU overhead (`15×`) and low-observability `re2tt`/`re1tt` packet-`loss` cases remain open; unlabeled concept shift (`n=0`) remains mathematically unidentifiable.
