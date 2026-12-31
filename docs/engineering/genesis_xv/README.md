# OpsBlaze — Genesis XV: Deep Reasoning & Adversarial Hardening

- **Published baseline:** `d27be9dd80a4be1998168220335b30a4785ce06e` (Genesis XIV)
- **Execution mode:** Single primary agent only (zero subagents, zero delegation). Up to 8 local CPU workers used for computation (`ProcessPoolExecutor`). Windows-native PowerShell 5.1 only.
- **Isolation disclosure:** Procedural isolation on a shared Windows host is **NOT** equivalent to externally controlled independent evaluation. All prior populations (OpenRCA, RCAEval 735, Atlas W1–W4, MetroPT-3, G13 `causal.json`/`acquisition.json`, G14 `xiv1`) and all newly executed `xv1` populations are marked **`EXPOSED_REGRESSION_ONLY`** in [design.json](design.json).
- **UI freeze:** Zero modifications under `frontend/` (`git diff d27be9dd80a4be1998168220335b30a4785ce06e -- frontend/` = 0 lines).
- **Safety invariants preserved:** `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`, `probabilities_calibrated=False` on uncalibrated ranker distributions, G3 `backend/security_forecasting.py` LF SHA-256 pin intact (`2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b`).

## 1. Red-Team Implementation Findings Resolved (P0)

All 5 Genesis XIV red-team audit findings were verified in source and fixed:

1. **Adaptive planner budget & cost validation ([causal_engine.py](../../../backend/investigator/causal_engine.py), [adaptive_robust.py](../../../backend/investigator/adaptive_robust.py)):** Extracted shared `validate_probe_budget_and_costs` rejecting booleans, floats, NaN/Inf, negative limits, zero/negative prices, non-dict tariffs/probe maps, and empty keys **strictly before reading any evidence** (verified via `_GuardedProbeDict` tests). Removed the `max(1, int(...))` vs `int(...)` planning/execution mismatch.
2. **Silent service/probe truncation eliminated ([adaptive_robust.py](../../../backend/investigator/adaptive_robust.py)):** Removed `services[:4]` and `avail_sensors[:5]`. Expanded sensor menu to 7 kinds; runs exact observation-contingent Bellman DP for `|S| <= 4, |K| <= 5`, and scalable `O(|S|·|K|)` belief-state expected-resolution planning across **all** unresolved targets and **all** affordable probes for larger incidents (tested at `n = 5, 10, 25, 50, 100` services with `omitted_targets == 0`, exact cost/call caps, explicit `planning_mode`/`completeness_status`).
3. **Certification boundary hardened ([adaptive_robust.py](../../../backend/investigator/adaptive_robust.py)):** `_certify_root_causes` executes across every return path including early returns and rejects health-only hints, unknown evidence IDs, stale records, records owned by a different service, hypotheses carrying `contradictory_evidence_ids`, and `CONFLICTING_EVIDENCE_IDENTITY`/`CONFLICTING_DIRECT_MEASUREMENTS` abstentions. Returns explicit `certification_status` (`CERTIFIED_DIRECT`, `PARTIALLY_CERTIFIED_DIRECT`, `TENTATIVE_UNCORROBORATED`, `ABSTAINED`, `NO_FAULT`).
4. **Ranking & probability consistency ([domain_ranker.py](../../../backend/investigator/domain_ranker.py)):** Extracted shared `_fuse_single_prediction` used identically by `predict` and `predict_batch`. Self-trace tie-breaking now updates and renormalizes `final_scores` itself so `order`, `probabilities`, `epistemic_entropy`, and `expert_disagreement` are mutually consistent and flagged `probabilities_calibrated=False`.
5. **Equal-denominator CV & identity alignment ([domain_ranker.py](../../../backend/investigator/domain_ranker.py)):** `fit_adaptive_invariant_ensemble` validates unique `incident_ids` / `rel_incident_ids`, matching labels/groups/candidate services, and feature dimensionality consistency (no blind positional zip). Inner CV NLL is evaluated strictly over the **exact shared eligible incident intersection** with explicit `expert_cv_coverage`, `cv_shared_eligible_count`, and `cv_total_count`.

## 2. PC-Stable CPDAG + Sparse-Shift Topology Inference

Replaced G14's nested Huber-IRLS declared-graph repair loop in [topology_inference.py](../../../backend/investigator/topology_inference.py) with:
- Pre-whitened VAR(1) + Spearman/Pearson correlation matrix + contemporaneous-conditioned lag-1 edge test (`t_lag >= 4.0`, two-half sign check) + bidirectional feedback-pair detection (`feedback_pairs`).
- Order-independent PC-stable skeleton with 1-df/2-df/lag-1 Student-t BIC protection for declared edges.
- Exact conditional partial-correlation + BIC collider orientation with two-half replication guard before contradicting declared edges, followed by Meek R1–R3 propagation.
- Empirical-Bayes Beta-Binomial declared-orientation trust prior computed strictly from `fit`-only agreed vs contradicted `cpdag_directed` edges.
- Global coordinate-descent Cauchy-slab sparse-shift orientation over undirected edges, retaining `competing_graphs`, `cpdag_directed`, `cpdag_undirected`, `lagged_edges`, `contemporaneous_edges`, `normal_confounded_pairs`, `normal_latent_eigen_excess`, and optional `orientation_split=True` cross-fitting. Marked `edge_score_note="heuristic_bic_and_fisher_z_not_calibrated_posterior"`.
- Incremental node-level refitting (`_refit_changed_nodes`) in [scm_solver.py](../../../backend/investigator/scm_solver.py) reuses unchanged parent ensembles verbatim.

### Fresh Construction-Disjoint `topology_xv1` (864 cases, unseen `arctan`/`cbrt`/lag-1)

From [suite_results_xv1.json](suite_results_xv1.json) (now `EXPOSED_REGRESSION_ONLY`):

| Family (`n=108` each) | G13 Loc | G15 Loc | G15 Uncond (`id_n=72`) | G15 Cov | Edges TP / True | Edges FP | Shared Obs / Rest Cert |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `missing_50` | 47/108 | **86/108** | 55/72 | 58 | 94/101 | 3 | 0 / 0 |
| `missing_75` | 45/108 | **88/108** | 57/72 | 59 | 100/111 | 5 | 0 / 0 |
| `empty_graph` | 49/108 | **87/108** | 53/72 | 54 | 87/121 | 18 | 0 / 0 |
| `wrong_spurious` | 107/108 | 95/108 | 56/72 | 57 | 97/106 | 12 | 0 / 0 |
| `reversed_edges` | 36/108 | **85/108** | 48/72 | 51 | 84/118 | **27** | 0 / 0 |
| `hidden_intermediate` | 86/108 | **96/108** | 58/72 | 60 | 89/90 | **0** | 0 / 0 |
| `mixed_nonlinear` | 101/108 | 93/108 | 59/72 | 59 | 108/121 | 17 | 0 / 0 |
| `clean_control` | 107/108 | 103/108 | 67/72 | 68 | 112/117 | **1** | 0 / 0 |
| **TOTAL (`864`)** | **578/864 (66.90%)** | **733/864 (84.84%)** | **453/576** | **466** | **771/885** | **83** | **0/288 / 0/288** |

- **Reversed-edge progress:** G14 scored `50/108` with `75` false inferred edges on `topology_xiv1`; G15 reached **`85/108` with `27` FPs** (`-64%` FPs) on fresh `topology_xv1` (`89/108`, `27` FPs on `xiv1` regression).
- **Computational efficiency:** CPU overhead vs G13 dropped from **`~15×` (G14) → `5.15×` (`32.64s` vs `6.34s`)**.
- **Scaling latency (`topology_scaling`):** `d=6`: median `8.12 ms` (P95 `9.65`, P99 `10.17`), `d=12`: `19.98 ms` (P95 `25.92`), `d=24`: `56.36 ms` (P95 `58.34`), `d=48`: `167.04 ms` (P95 `175.24`).
- **Misspecification stress (`topology_misspec_xv1`, `n=20` each):**
  - `feedback_loop`: **`20/20` (100%)** detected bidirectional feedback pair.
  - `changing_architecture_mid_history`: `edge_01=19/20`, `edge_03=18/20`, `had_ambiguous_edges=20/20` (**100%** flagged ambiguity).
  - `lag2_unmodeled_stress`: **`0/20`** detected, `0` FPs (honest limitation: lag-1 VAR misses pure lag-2 dependencies).
  - `normal_history_latent_confounder`: **`0/20`** flagged via MP excess / non-adjacent pairs (honest limitation: strong 3-node confounder clique is absorbed into the PC skeleton instead of producing non-adjacent residual pairs).

## 3. Authentic OpenRCA Cross-Domain Transfer & Leakage Controls

Evaluated from preserved external cache `%LOCALAPPDATA%\OpsBlazeCache\openrca\openrca_inv9.pkl` (results in [openrca_transfer_g15.json](openrca_transfer_g15.json), `EXPOSED_REGRESSION_ONLY`). Added `include_semantic_families: bool = False` option to `extract_invariant_component_features` because KPI-name regex families (`fam_only`) scored `2/136` `T→B` and `0/51` `B→T` (domain fingerprints).

| Representation (ExtraTrees) | `T→B` (`n=136`) | `B→T` (`n=51`) | `T` D5+ `comp_excl` (`n=29`) | `B` D4+ `comp_excl` (`n=72`) |
| --- | ---: | ---: | ---: | ---: |
| `raw` | 73/136 (MRR 0.673) | 18/51 (MRR 0.457) | 13/29 | **52/72** |
| `ratio_only` | 77/136 (MRR 0.676) | 19/51 (MRR 0.459) | **14/29** | 49/72 |
| `active_ratio` | 74/136 (MRR 0.659) | 18/51 (MRR 0.451) | 13/29 | 46/72 |
| **`topk_exc_ratio`** (peer-excess ratios only) | **87/136 (63.97%, MRR 0.733)** | 18/51 (MRR 0.453) | 11/29 | 45/72 |
| **`raw_and_rank`** | 68/136 (MRR 0.647) | **20/51 (39.22%, MRR 0.477)** | 13/29 | 49/72 |

- **Leakage controls (raw ExtraTrees):** `T→B shuffle_y=4/136 (0.117)`, `B→T shuffle_y=2/51 (0.103)`, `T→B id_only=17/136 (0.232)`, `B→T id_only=0/51 (0.089)`, `T→B row_perm=5/136 (0.171)`, `B→T row_perm=1/51 (0.072)`, `T→B col_perm_invariance=71/136 (0.662)`.
- **Verified chronological few-shot adaptation (`active_ratio`):** Adding `k=20` earliest verified target incidents improves `B+kT→T` from `10/31 (0.441)` → **`15/31 (0.624)`** (target-only `16/31`) and `T+kB→B` from `66/116 (0.674)` → **`72/116 (0.726)`** (target-only `76/116`).
- **Trade-off disclosure:** `topk_exc_ratio` substantially boosts zero-shot `T→B` (`+15` over G14 `72/136`) but trails `raw` on within-domain Bank `D4+ comp_excl` (`45/72` vs `52/72`), and no representation yet solves authentic zero-shot `B→T` (`<= 20/51`) without verified target examples.

## 4. Incident-Adaptive MoE (Negative Result Preserved) & Multimodal Fusion

Evaluated across all 735 preserved RCAEval incidents (`%LOCALAPPDATA%\OpsBlazeCache\rcaeval\features\*_v2.parquet`, strict `OTH→` cross-benchmark **and** cross-architecture split, [multimodal_and_moe_exposed.json](multimodal_and_moe_exposed.json), `EXPOSED_REGRESSION_ONLY`):

- **`static_g14` (equal-denominator CV ensemble):** `652/735 (88.71%, MRR 0.93633)`.
- **`moe_g15` (`EvidenceConditionedMoE`):** `639/735 (86.94%, MRR 0.92622)` — **REJECTED FOR PROMOTION.** Contextual gating improved inner source-fold NLL on 6/9 splits yet overfit source meta-feature distributions and lost `-12` on `re1tt` (`-13` overall).
- **Standalone `et_inv` (architecture-independent ExtraTrees):** **`680/735 (92.52%, MRR 0.95567)`** (`re1ss 119/125`, `re1tt 112/125`, `re2ss 89/90`, `re3tt 30/30`). Simple invariant trees decisively beat both static and contextual meta-gating under strict `OTH→` transfer!
- **Fresh `rcaeval_synth_xv1` (`n=90`, unseen 15-service arch):** `metrics_only=45/90`, `multimodal_gated=52/90`, `static_ensemble=77/90`, `moe_g15=77/90` (`use_gating=False`).
- **Incremental modality ablation ([multimodal_fusion.py](../../../backend/investigator/multimodal_fusion.py)):**
  - `RE2 (270)`: `metrics_only=247/270 (0.946)`, `traces_only_raw=117/270 (0.572)`, `traces_only_self=127/270 (0.597)`, `logs_only=37/270 (0.286)`, `metrics+traces_raw=235/270 (0.927)`, `metrics+traces_self=238/270 (0.932)`, `metrics+logs=231/270 (0.918)`, `combined_gated=230/270 (0.918)`. Self-duration helps traces (`+10` standalone, `+3` fused), though auxiliary modalities still lag `metrics_only` on RE2.
  - `RE3 (90)` (code faults): `metrics_only=37/90 (0.581)`, `traces_only_raw=23/90`, `traces_only_self=18/90`, `logs_only=20/90`, `metrics+logs=50/90 (0.697)`, `combined_gated=50/90 (0.697)` (`+13` top-1 over metrics-only).
- **RE3 interval-union audit (15 cases, 375,211 unique spans):** `linked_parent_ratio=0.9999`, `clock_skew_clipped_links=2,504`, `orphan_non_root_spans=51`, `leaf_error_spans=3`, `naive_sum_zeroed_parents=0`, `interval_union_rescued_parents=0`. Synthetic unit tests verify overlapping parallel fan-out rescue (`20.0` vs naive `0.0`).

## 5. Adaptive Evidence Acquisition, Calibration & Forecasting

- **Adaptive `adaptive_xv1` (`n=448`, 5–7 services triggering scalable planner, random costs `1..6`, false-negative drop):** `g15_robust` achieved **`296/448` (`feasible=354`, `cost=2,687`, `fc=0`)** vs `fixed` **`198/448` (`cost=2,330`, `fc=44`)** — `+98` cases with zero false certifications. Breakdown: `clean 56/56`, `shared 56/56 (fc=0)`, `repeated 51/56`, `single 49/56`, `false_negative_drop 41/56 (fc=0)`, `mixed 26/56`, `misleading 9/56`, `silent 8/56` (misleading/silent remain the weakest adaptive regimes).
- **G13 `acquisition.json` (`448`) replay ([adaptive_g13_replay.json](adaptive_g13_replay.json)):** **`292/448` (`fc=0`, `cost=2,437`)** — exact parity with G14 after full hardening.
- **Calibration (`calibration_xv1`, disjoint `sin*exp + tanh`, 24 reps/regime):**
  - `prevalence`: `n=0: 0.0402`, `n=200: 0.0332` (worst-group `0.0562`, 90% conformal coverage `0.893`), `n=500: 0.0261`.
  - `covariate`: `n=0: 0.0264`, `n=200: 0.0328` (wg `0.0491`, cov `0.902`), `n=500: 0.0289`.
  - `intercept`: `n=0: 0.1878`, `n=200: 0.0307` (wg `0.0471`, cov `0.902`), `n=500: 0.0252`.
  - `slope`: `n=0: 0.1072`, `n=200: 0.0400` (wg `0.0508`, cov `0.898`), `n=500: 0.0314`.
  - `nonlinear`: `n=0: 0.1419`, `n=200: 0.0362` (wg `0.0539`, cov `0.891`), `n=500: 0.0268`.
  - **Rejected candidate:** Exact Laplace residual GP with marginal-likelihood optimization was prototyped against `calibration_xiv1` and **did not beat** G14 `HierarchicalConceptCalibrator` (e.g., `nonlinear n=200: 0.0432 → 0.0464`, `prevalence n=200: 0.0274 → 0.0310`); G14 calibrator retained.
- **Pre-incident forecasting (`forecast_xv1` identifiability control, 26 test onsets):** Confirms precursor-limited regime: `fa_0.1` achieves **`13/13` precursor-drift recall, `0/13` zero-precursor shock recall, `0.067` test FA/day, `5.0 min` mean lead**; `fa_1.0` achieves `13/13`, `0/13`, `0.667` FA/day, `6.15 min`; `fa_5.0` achieves `13/13`, `1/13`, `5.0` FA/day, `7.93 min`. No new unencumbered naturally occurring public IT-infrastructure pre-failure corpus was available locally beyond Atlas W1–W4 and industrial UCI MetroPT-3 (`n=4`); external IT precursor data acquisition remains an honest blocker.

## 6. Verification, Deselected Tests & Production Gates

- **Deselected backend tests audit ([deselected_tests_audit.json](deselected_tests_audit.json)):** All **82/4,597** default deselected tests (`-m 'not integration and not pg_e2e'`) enumerated verbatim by ID and file (top: `test_pg_temporal_e2e.py: 17`, `test_b2_reservation_invariants.py: 5`, `test_temporal_worker_restart.py: 5`). Local TCP probe: PostgreSQL port `5432` open, Temporal port `7233` closed (so full native Temporal E2E cannot run without starting Temporal server). Total collected increased `+8` vs G13 (`4,589 → 4,597` before G15; `+32` new G15 tests → `4,628`).
- **G14 test expectation audit:** Verified `git diff ad6f88c..d27be9d -- tests/test_genesis2_runtime_receipt_scope.py` updated queue order to match G8 commit `34138ad` (`ops.resources, ops.dependencies, ops.config, ops.logs`); in G15, `test_genesis14_intelligence.py` was updated to assert that G15 CPDAG discovers the exact missing edge `(1, 2)` (instead of G14's spurious shortcut `(0, 2)`) and matches the oracle true-DAG localization.
- **G1–G6 production gates:** All 6 gates remain **`BLOCKED`** in [docs/production-acceptance-gates.md](../../production-acceptance-gates.md) pending live IdP, externally witnessed G2 adapter signatures, multi-host PG/Temporal deployment & restore, and real E5 qualification.
- **External caches preserved outside OneDrive (`1,330` RCAEval files + `openrca_inv9.pkl`):**
  - `rcaeval/features/re1.parquet` (`bf0b00e863687123`), `re1_v2.parquet` (`e55b369e6063ab24`)
  - `rcaeval/features/re2.parquet` (`a25abb2a32e97dfb`), `re2_v2.parquet` (`9bac2c552f764118`)
  - `rcaeval/features/re3.parquet` (`a802f20538029948`), `re3_v2.parquet` (`8da251650ad3fcc6`)
  - `openrca/openrca_inv9.pkl` (`4d05a65777220705`, `17.15 MB`)
- **All executed gates:**
  - `pytest` shard 1/2: `2,332 passed, 0 failed, 2 skipped, 33 deselected, 83 subtests`
  - `pytest` shard 2/2: `2,212 passed, 0 failed, 0 skipped, 49 deselected, 631 subtests`
  - **Combined backend pytest: `4,544 passed, 0 failed, 2 skipped, 82 deselected, 714 subtests passed`**
  - `genesis9_causal_ix.py`: `400/400` safe, `240/240` identifiable, `fc=0`, cost `6.16` vs `8.00` static
  - G9 Banking / Telecom synthetic controls: `320/320` each (`fc=0`)
  - `genesis10_recovery_lab.py`: `16/16 passed`, `unauth=0`, `dup=0`, `rollback_ok=2/2`, `rb_fail_ctrl=1/1`
  - `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports`: `6/6` kept, `check_python_imports.py`: `0` cycles (`1,146` modules, `3,184` edges; fixed pre-existing cycle across `rcaeval_fast_pipeline.py` ↔ `genesis13_transfer.py` ↔ `genesis12_rcaeval_eval.py`), `check_migrations=0` (`64`), `check_secrets=0` (`2,286` tracked paths)
  - UI freeze: `frontend/` diff `0` lines; `vite build=0`; `depcruise=0` (`37` modules, `85` deps); `72/72` Node tests; `packaged-accessibility.mjs=0` (12 workspaces, 9 viewports, zero serious/critical axe violations).
