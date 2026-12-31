# OpsBlaze — Genesis XVII: Operation Unseen Intelligence

- **Published baseline:** `bbee514ab7866b70ac61e859856ac43215545a7a` (Genesis XVI)
- **Execution mode:** Single primary agent only (zero subagents, zero delegation). Up to 8 local CPU workers permitted; BLAS thread oversubscription prevented via `OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`. Windows-native PowerShell 5.1 only.
- **Isolation disclosure:** Procedural isolation on a shared Windows host is **NOT** equivalent to externally controlled independent evaluation. All 7 `xvii1` suites were frozen via SHA-256 seed commitments in [design.json](design.json) **before** G17 edits, executed once in [suite_results_xvii1.json](suite_results_xvii1.json), and are now marked **`EXPOSED_REGRESSION_ONLY`**.
- **UI freeze:** Zero modifications under `frontend/` (`git diff bbee514ab7866b70ac61e859856ac43215545a7a -- frontend/` = 0 lines).
- **Safety invariants preserved:** `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`, G3 `backend/security_forecasting.py` LF SHA-256 pin intact (`2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b`).

## 1. Authentic Naturally Occurring Pre-Incident Prediction — Backblaze Q1 2025 SMART

Memory-bounded HTTP 206 Range ingestor [genesis17_backblaze_ingest.py](../../../scripts/genesis17_backblaze_ingest.py) extracted ONLY the 6.5 KB ZIP central directory plus 34 contiguous daily CSV slices (`2025-01-01..2025-01-20` chronological train, `2025-03-18..2025-03-31` fresh chronological holdout) directly into `%LOCALAPPDATA%\OpsBlazeCache\backblaze\q1_2025_smart.parquet` (`103.82 MiB`, `10,456,063` rows, `431` real natural drive failures, zero OneDrive storage, zero raw CSVs committed).

Vectorized point-in-time evaluator [genesis17_backblaze_eval.py](../../../scripts/genesis17_backblaze_eval.py) enforces strict right-censoring (`day <= n_days - 1 - H`), zero future leakage, prior-offset correction for training negative subsampling (`0.20`), and **100% unsubsampled full test population** ([backblaze_q1_2025_results.json](backblaze_q1_2025_results.json)):

| Horizon | Test Drive-Days (Pos) | Model | PR-AUC (Lift) | Brier Skill | @0.1 FA/1k | @1.0 FA/1k (Lead) | @5.0 FA/1k (Lead) |
| --- | ---: | --- | ---: | ---: | ---: | ---: | ---: |
| `H=1d` | 4,041,291 (150; 121 prec / 29 zero) | `rule_smart5_gt0` | 0.0004 (10.5×) | -11.425 | 0/150 | 0/150 | 0/150 |
| `H=1d` | 4,041,291 (150) | `rule_err_growth_delta` | 0.0090 (242.5×) | -1.785 | 14/150 | 40/150 (1.00d) | 79/150 (1.00d) |
| `H=1d` | 4,041,291 (150) | `logistic_hazard` | **0.0105 (282.6×)** | -0.036 | 12/150 | **42/150 (1.00d)** | 69/150 (1.00d) |
| `H=1d` | 4,041,291 (150) | `hgb_multilag_hazard` | 0.0058 (155.9×) | **+0.0026** | 8/150 | 32/150 (1.00d) | **86/150 (1.00d)** |
| `H=3d` | 3,418,090 (417; 133 prec / 29 zero) | `rule_smart5_gt0` | 0.0013 (10.8×) | -3.383 | 0/162 | 0/162 | 0/162 |
| `H=3d` | 3,418,090 (417) | `rule_err_growth_delta` | **0.0347 (284.3×)** | -0.411 | **22/162** | 53/162 (2.60d) | 92/162 (2.72d) |
| `H=3d` | 3,418,090 (417) | `logistic_hazard` | 0.0256 (210.1×) | -0.083 | 17/162 | 53/162 (2.60d) | 88/162 (2.67d) |
| `H=3d` | 3,418,090 (417) | `hgb_multilag_hazard` | 0.0212 (173.5×) | **-0.0030** | 14/162 | **55/162 (2.51d)** | **105/162 (2.63d)** |
| `H=7d` | 2,176,192 (638; 131 prec / 32 zero) | `rule_smart5_gt0` | 0.0028 (9.6×) | -1.336 | 0/163 | 0/163 | 0/163 |
| `H=7d` | 2,176,192 (638) | `rule_err_growth_delta` | **0.0477 (162.6×)** | -0.093 | **19/163** | 51/163 (4.43d) | 89/163 (4.94d) |
| `H=7d` | 2,176,192 (638) | `logistic_hazard` | 0.0449 (153.2×) | -0.047 | 16/163 | **56/163 (4.46d)** | 92/163 (4.71d) |
| `H=7d` | 2,176,192 (638) | `hgb_multilag_hazard` | 0.0449 (153.0×) | **+0.0101** | 16/163 | 55/163 (4.95d) | **97/163 (4.95d)** |

- **Empirical proof of precursor sufficiency:** Every sudden zero-precursor drive failure (`29/29` at `H=1d/3d`, `32/32` at `H=7d`) remained `0` recall at `1.0 FA/1k`, while multi-lag error deltas + hazard models hit **`34.7%–42.7%` of precursor-bearing natural failures at `1.0 FA/1k`** (`ECE = 0.00001–0.00011`) and **`105/162` (64.8% overall, 78.9% of precursor-bearing) at `5.0 FA/1k`**.
- **Model-disjoint note:** Only `12` rows (`0` failures) in Mar 2025 came from drive models absent in Jan 2025, so unseen-model generalization remains untested here (honestly disclosed).

## 2. Latent Confounder Precision (`5-node: 12/24 → 28/28`, `null_dag_triangle: 9/24 → 3/28`)

- **Overlapping clique union merge** ([temporal_latent.py](../../../backend/investigator/temporal_latent.py)): Iteratively merges overlapping accepted factor cliques sharing `>= 2` nodes when their union still passes strict rank-1 spectral + EM factor + vanishing-tetrad criteria (`LIKELY_LATENT_FACTOR`).
- **Declared collider-parent faithfulness guard** ([topology_inference.py](../../../backend/investigator/topology_inference.py)): Prevents almost-unfaithful cancellation through a declared common child from pruning a strongly marginally correlated declared parent edge.

### Frozen Fresh `latent_precision_xvii1` (`n=28` per family — [suite_results_xvii1.json](suite_results_xvii1.json))

| Family | Is Null | Flagged | Exact Group Match | Exact CI95 | Bidirected | `LIKELY_LATENT_FACTOR` |
| --- | :---: | ---: | ---: | :---: | ---: | ---: |
| `3node_confounder` | No | **28/28** | **28/28** | [0.8794, 1.0000] | **28/28** | 0/28 (`EQUIV_CLIQUE_OR_LATENT`) |
| `4node_latent_factor` | No | **28/28** | **28/28** | [0.8794, 1.0000] | **28/28** | **28/28** |
| `5node_latent_factor` | No | **28/28** | **28/28** | [0.8794, 1.0000] | **28/28** | **28/28** |
| `two_simult_4node` | No | **28/28** | **28/28** | [0.8794, 1.0000] | **28/28** | **28/28** |
| `null_clean_chain` | Yes | **0/28** | 0/28 | [0.8794, 1.0000] | **0/28** | **0/28** |
| `null_dag_triangle` | Yes | **3/28** | **0/28** | [0.7280, 0.9629] | 1/28 | **0/28** |

## 3. Bounded Competing-Graph Completeness & CPU Efficiency (`topo_only: 1.73×`)

- **Shared per-call caches & full bounded equivalence-class exploration** ([scm_solver.py](../../../backend/investigator/scm_solver.py)): Expands downstream competing-graph checking from 2 sampled orientations to **up to all 8 competing graphs**, reporting `explored_competing_graphs`, `total_competing_graphs`, and `invariance_complete` (`864/864` complete on `topology_xvii1`!). Reuses `(node, parents)` ensembles and `(node, parents, basis)` shift-evidence arrays across competing graphs, replaces `np.median` hot paths with `_fast_med_mad` / `_fast_median_axis1`, and adds a Gaussian short-circuit inside `_fit_student_t_nu`.
- **Closed-form partial correlation & cached shift Z** ([topology_inference.py](../../../backend/investigator/topology_inference.py)): Eliminates `np.linalg.inv` for `|cond| in {1, 2}` and caches `_node_shift_z`.
- **Exposed regression `topology_xv1` (`n=864`):** **`733/864`** (`sh=0`, `clean_control 99→102/108`, `mixed_nonlinear 97/108`; exact tie with G15 `733/864` while keeping `lag2=20/20`, `lat=20/20`). **`topo_only` CPU ratio dropped to `1.72×`** (`7.62s` vs `4.42s`); `full` SCM+8-graph ratio dropped from **`8.88× → 6.37×`**.
- **Frozen fresh `topology_competing_xvii1` (`n=864`, unseen `arctan`/`softsign`/lag-1 + AR(1) Student-t):**
  - Overall: G13 `583/864 (67.48%)` → G17 **`689/864 (79.75%, CI95 [0.7694, 0.8229])`**, **`0/288` shared false certifications**, **`864/864` `invariance_complete`**, **`730/844` edges (`78` FP)**, **`topo_only` CPU ratio `1.73×` (`7.33s` vs `4.23s`)**, `full` `6.46×` (`27.38s` vs `4.23s`).
  - Per family (`n=108`): `reversed_edges 29→90 (22 FP)`, `empty_graph 40→81 (11 FP)`, `missing_50 57→83 (7 FP)`, `missing_75 49→69 (20 FP)`, `mixed_nonlinear 105→105 (6 FP)`, `hidden_intermediate 89→85 (90/90 edges, 0 FP)`, `wrong_spurious 106→84 (5 FP)`, `clean_control 108→92 (7 FP)`. (Disclosed honestly: `clean_control`, `wrong_spurious`, and `missing_75` dipped on `arctan`/`softsign` Student-t histories compared to linear Gaussian regimes.)

## 4. Adaptive Evidence Oracles, 4-Way Intersections & Matched Budget Curves

Updated [belief_investigator.py](../../../backend/investigator/belief_investigator.py) sets `adv_weight = 0.0` when every unresolved service carries an uncontradicted hint (`0.25` silent, `0.55` contradicted) and `prior_reliable_hint = 0.60`.

- **G13 `acquisition.json` (`448`) replay ([adaptive_g13_replay.json](adaptive_g13_replay.json)):** **`294/448` (`fc=0`, `cost=2,508`)** — preserves G16 gain over G15's `292/448`.
- **Three separate oracles & 4-way intersections on frozen `adaptive_oracles_xvii1` (`n=448`, identical `_certify_root_causes` semantics):**

| Ceiling | `O1_gt_mincost` (min avg cost) | `O2_silent` (non-clairvoyant) | `O3_full_info` | G15 Robust | G17 Belief (`fc`, cost) | G17 4-Way Intersections |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| `p4_c8` | 322/448 (4.60) | 3/56 | 448/448 | **263** | 260 (`fc=0`, 2,437) | `feas_ok=260, feas_miss=62, infeas_abst=39, infeas_part=87` |
| `p4_c10` | 383/448 (5.34) | 6/56 | 448/448 | 288 | **289** (`fc=0`, 2,747) | `feas_ok=289, feas_miss=94, infeas_abst=12, infeas_part=53` |
| `p5_c10` | 383/448 (5.34) | 16/56 | 448/448 | 317 | **318** (`fc=0`, 3,087) | `feas_ok=318, feas_miss=65, infeas_abst=8, infeas_part=57` |
| `p5_c14` | 447/448 (6.30) | 20/56 | 448/448 | 354 | **356** (`fc=0`, 3,786) | `feas_ok=356, feas_miss=91, infeas_part=1` |
| `p6_c28` | 448/448 (6.32) | 56/56 | 448/448 | **448** | **448** (`fc=0`, 5,732) | `feas_ok=448` |

- `fixed` at `p4_c10`: `201/448` (`fc=0`, `cost=2,369`).
- **Why `service_dependencies` is mandatory in non-clean cases:** Causal diagnosis diagnosis probe verified directly that omitting `service_dependencies` causes `causal_engine.analyze_operational_evidence` to emit the gateway symptom `('svc-0', 'application_failure')` alongside true roots (`3` roots instead of `2`) — it is a genuine causal-disambiguation requirement, not an evaluator artifact.

## 5. OpenRCA Cross-Domain Transfer & RCAEval 52-Miss Taxonomy

Full verbatim tables live in [openrca_crossdomain_xvii.json](openrca_crossdomain_xvii.json) and [rcaeval_analysis_xvii.json](rcaeval_analysis_xvii.json) (`EXPOSED_REGRESSION_ONLY`). Denominators disclose `1` missing-label row in each split (`Bank: 135/136`, `Telecom: 50/51` present in `inv`).

- **Why OpenRCA Telecom zero-shot `B→T` stays weak:** `db` (`n=12`): `0/12` peer_top1 (median rank `9.0`); `docker` (`n=18`): `1/18` peer_top1 (median rank `11.0`, relative norm `1.073` vs non-docker `1.775`); `os` (`n=20`): `7/20` peer_top1 (median rank `2.0`).
- **Scale-free mechanism & Hierarchical-Bayes PL transfer:** `pure_peer_max_ratio` + `pl_listwise` achieves `T→B 75/135 (MRR 0.691)` (`B→T 7/50`). With **`k=5` verified target examples**, source-prior Hierarchical-Bayes PL decisively beats target-only PL (**`T→B: 75/130 vs 4/130`**, **`B→T: 18/45 vs 13/45`**), while pooled ExtraTrees leads `B→T k=5` at **`24/45 (MRR 0.694)`**.
- **Strict RCAEval `OTH→` (`735`):** Standalone `ExtraTreesClassifier(random_state=15)` reproduces **`683/735 (92.93%, MRR 0.9586)`**. Of the **52 misses**, **`43/52 (82.7%)` are network `loss` (`31`) / `delay` (`12`)** (`33/52` at rank 2); `g12_metric` top-1 rescues `14`, `trace_self_dur` rescues `11`, `log_err_z` rescues `3`. Uncertainty-triggered orthogonal tie-breaking (`margin<=0.04`) achieved only `684/735` (`+1` on exposed data) — **NOT promoted**.
- **Frozen fresh `rcaeval_synth_xvii1` (`n=100`, unseen 18-service arch):** `metrics_only=51`, `multimodal_snr_gated=58`, **`adaptive_cv_ens=88`**, **`standalone_et_inv=88`**.

## 6. Calibration Active Acquisition (P2) & Frozen Preservation

- **Active calibration acquisition (`calibration_xvii1`, G14 `HierarchicalConceptCalibrator` retained):** Pure entropy active sampling **hurts** small-sample calibration badly (`nonlinear n=200: 0.0430 → 0.0619`, `slope n=200: 0.0444 → 0.0972`; exposed `nonlinear n=50: 0.0648 → 0.1685`), whereas deterministic quantile-stratified sampling preserves tail support and beats or matches random at `n=500` on `prevalence (0.0259 vs 0.0268)`, `covariate (0.0266 vs 0.0272)`, `intercept (0.0281 vs 0.0294)`, and `slope (0.0338 vs 0.0340)`. 90% conformal coverage stays `0.894–0.904` at `n=200` and `0.897–0.902` at `n=500`.
- **Preservation baselines (frozen `xvii1`):**
  - `multilag_preserv_xvii1`: **`240/240 (100.00%, 2 FP, feedback=24/24)`**
  - `collective_preserv_xvii1`: **`190/196 (96.94%, fc=0)`**
  - `genesis9_causal_ix.py`: **`400/400` safe, `240/240` identifiable, `fc=0`, cost `6.16` vs `8.00` static**
  - G9 Banking & Telecom synthetic controls: **`320/320` each (`fc=0`)**
  - `genesis10_recovery_lab.py`: **`16/16 passed` (`unauth=0, dup=0, rollback_ok=2/2, rb_fail_ctrl=1/1`)**

## 7. Honest Blockers & Verification Gates

- **Open blockers:** (1) Zero-shot OpenRCA `B→T` remains capped near `19–20/51` due to low metric observability of Telecom `db`/`docker` faults; (2) `Backblaze` unseen-model slice held only `12` rows (`0` failures); (3) sudden zero-precursor natural failures (`29–32`) show `0` recall at `1.0 FA/1k`; (4) local Temporal port `7233` is closed (PG `5432` open), and G1–G6 remain `BLOCKED` in [docs/production-acceptance-gates.md](../../production-acceptance-gates.md).
- **External caches preserved outside OneDrive:** `1,330` RCAEval files, `openrca_inv9.pkl` (`16.36 MiB`), `backblaze/q1_2025_smart.parquet` (`103.82 MiB`).
- **G3 LF SHA-256 pin:** `2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b` (match: `True`).
- **Static/boundary/security/UI-freeze gates:** `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports` `6/6` kept, `check_python_imports.py` `0` cycles (`1,154` modules, `3,223` edges), `check_migrations=0` (`64`), `check_secrets=0` (`2,305` tracked paths), `frontend/` diff **`0` lines**.
- **Full backend pytest shards:**
  - Shard 1/2 (`226` files): `2,115 passed, 0 failed, 2 skipped, 17 deselected, 693 subtests passed` (`212.27s`)
  - Shard 2/2 (`225` files): `2,436 passed, 0 failed, 0 skipped, 65 deselected, 21 subtests passed` (`384.59s`)
  - **Combined: `4,551 passed, 0 failed, 2 skipped, 82 deselected, 714 subtests passed`** (`+3` new G17 tests vs G16's `4,548`).
