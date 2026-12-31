# OpsBlaze — Genesis XVI: Operation Total Intelligence

- **Published baseline:** `1c595a8f821e9a01c33c80bcc34dc643588b95e3` (Genesis XV)
- **Execution mode:** Single primary agent only (zero subagents, zero delegation). Up to 8 local CPU workers permitted for computation. Windows-native PowerShell 5.1 only.
- **Isolation disclosure:** Procedural isolation on a shared Windows host is **NOT** equivalent to externally controlled independent evaluation. All 8 `xvi1` populations were frozen via SHA-256 seed commitments in [design.json](design.json) **before** implementing G16 algorithms, executed once in [suite_results_xvi1.json](suite_results_xvi1.json), and are now marked **`EXPOSED_REGRESSION_ONLY`**.
- **UI freeze:** Zero modifications under `frontend/` (`git diff 1c595a8f821e9a01c33c80bcc34dc643588b95e3 -- frontend/` = 0 lines).
- **Safety invariants preserved:** `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`, G3 `backend/security_forecasting.py` LF SHA-256 pin intact (`2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b`).

## 1. Adaptive Multi-Lag Temporal Causal Discovery (`0/20 → 24/24`)

New module [temporal_latent.py](../../../backend/investigator/temporal_latent.py) (`discover_multilag_edges`) replaces G15's VAR(1)-only lag detector inside [topology_inference.py](../../../backend/investigator/topology_inference.py):
- Adaptive-order regularized VAR(p) BIC lag-order selection (`lag = 1..max_lag`) with fast BLAS correlation pre-screening (early-exit on purely i.i.d. histories).
- Exact row-level NaN masking (never imputes false zeros), irregular-timestamp median-step binning, opt-in nonlinear delayed quadratic/abs/Spearman discovery, and two-half sign-stability checks.
- **PCMCI-style conditioning + Cochrane-Orcutt AR(1) guard:** Conditions on shorter-lag mediators (`m_lag < lag`) and correlated same-lag stronger parents, applies innovation-orthogonality filtering (`|R_innov| < 0.35`) to distinguish genuine feedback loops from AR(1) bleed of contemporaneous nonlinear edges, and defers lag-1 Cochrane-Orcutt artifacts (`b_{u_{t-1}} ≈ -phi_v * b_{u_t}`) to the contemporaneous PC-stable CPDAG.

### Frozen Fresh `multilag_xvi1` (240 cases, 10 families — [suite_results_xvi1.json](suite_results_xvi1.json))

| Family (`n=24` each) | G15 VAR(1) | G16 Adaptive VAR(p) | G16 FP | G16 CPU (s) |
| --- | ---: | ---: | ---: | ---: |
| `lag1` | 24/24 | **24/24** | 0 | 0.20 |
| `lag2` | 0/24 | **24/24** | 0 | 0.19 |
| `lag3` | 0/24 | **24/24** | 0 | 0.19 |
| `lag5` | 0/24 | **24/24** | 0 | 0.19 |
| `mixed_1_2_4` | 0/24 | **24/24** | 0 | 0.27 |
| `feedback` | 24/24 | **24/24** (`fb=24/24`) | 0 | 0.27 |
| `lag2_missing_10pct` | 0/24 | **24/24** | 0 | 0.94 |
| `lag2_nonlinear_sq` | 0/24 | **24/24** | 1 | 0.11 |
| `lag2_irregular_ts` | 0/24 | **24/24** | 0 | 0.86 |
| `null_iid` | 24/24 | **24/24** | 0 | 0.09 |
| **TOTAL (`240`)** | **72/240 (30.00%)** | **240/240 (100.00%)** | **1** | **3.31** |

- **Historical regression `topology_misspec_xv1`:** `feedback=20/20`, `lag2=20/20 (fp=0)` (was G15 `0/20`).

## 2. Normal-History Latent Factor & Confounder Discovery (`0/20 → 24/24`)

`discover_normal_latent_factors` in [temporal_latent.py](../../../backend/investigator/temporal_latent.py) fixes G15's `0/20` blind spot where PC-stable absorbed strong confounder cliques into direct edges:
- Global non-adjacent residual correlation + Marchenko-Pastur eigenvalue excess + EM Factor Analysis BIC (`k = 0..max_factors`).
- Bron-Kerbosch clique screening (`m >= 3`) with sign-flip-invariant triangle positivity, spectral dominance (`lam_1 / lam_2`), EM 1-factor fit (`rmsea_like <= 0.08`), balanced loadings, and vanishing tetrads (`m >= 4`).
- Distinguishes `LIKELY_LATENT_FACTOR` (4+ node factor passing vanishing tetrads) from `EQUIV_CLIQUE_OR_LATENT` (3-node symmetric clique) and emits `bidirected_edges` while downgrading confidence (`<= 0.45`) on bidirected clique edges inside `topology_inference.py`.

### Frozen Fresh `latent_normal_xvi1` (`n=24` per family)

| Family | Is Null | G15 Flagged | G16 Flagged | Exact Group Match | Bidirected Emitted | `LIKELY_LATENT_FACTOR` |
| --- | :---: | ---: | ---: | ---: | ---: | ---: |
| `3node_confounder` | No | 0/24 | **24/24** | **24/24** | **24/24** | 0/24 (`EQUIV_CLIQUE_OR_LATENT`) |
| `4node_latent_factor` | No | 0/24 | **24/24** | **24/24** | **24/24** | **24/24** |
| `5node_latent_factor` | No | 4/24 | **24/24** | 12/24 | **24/24** | **21/24** |
| `two_simult_4node` | No | 0/24 | **24/24** | **24/24** | **24/24** | **24/24** |
| `null_clean_chain` | Yes | 0/24 | **0/24** | 0/24 | **0/24** | **0/24** |
| `null_dag_triangle` | Yes | 9/24 | 9/24 | **0/24** | **0/24** | **0/24** |

- On `null_dag_triangle`, G16's factor-clique detector emitted **0/24** false latent groups and **0/24** false bidirected edges; all 9/24 flags originated strictly from the inherited G15 MP-excess signal.
- **Historical regression `topology_misspec_xv1`:** `latent=20/20`, `bidirected=20/20` (was G15 `0/20`).

## 3. Unified Topology Reasoning & Downstream Competing-Graph Consumption

- [scm_solver.py](../../../backend/investigator/scm_solver.py) (`localize_scm(..., discover_topology=True)`) now actually consumes `topo.competing_graphs` downstream instead of leaving them as metadata: verifies `fitted_matches_ext` (preventing reuse of non-extended ensembles when `extended_bases=True`), re-evaluates up to 2 alternative Markov-equivalent orientations via `_refit_changed_nodes`, sets `graph_invariant_localized` and `competing_localized_sets`, and downgrades single-root claims to `AMBIGUOUS_MARKOV_EQUIVALENCE` when localization flips across competing orientations.
- **Exposed regression `topology_xv1` progression** ([negative_results_and_ablations.json](negative_results_and_ablations.json)): G15 `733/864` (`mixed_nonlinear 93/108, 17 FP; total FP=83; misspec l2=0/20, lat=0/20`) → G16 initial `709/864` (`127 FP`) → pre-Cochrane `719/864` (`85/108, 31 FP`) → **final Cochrane-Orcutt + same-lag PCMCI+ `731/864` (`mixed_nonlinear 97/108, 13 FP; total FP=80; misspec l2=20/20, lat=20/20; cpu_ratio=8.88×`)**.

### Frozen Fresh `topology_xvi1` (864 cases, unseen `tanh`/`sqrt`/lag-1 + AR(1) Student-t)

| Family (`n=108` each) | G13 Loc | G16 Loc | G16 Uncond (`id_n=72`) | G16 Cov | Edges TP / True | Edges FP | Shared Obs Cert |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `missing_50` | 76/108 | **95/108** | 60/72 | 60 | 101/111 | 3 | 0/36 |
| `missing_75` | 44/108 | **93/108** | 54/72 | 55 | 99/114 | 6 | 0/36 |
| `empty_graph` | 39/108 | **85/108** | 48/72 | 49 | 96/110 | 5 | 0/36 |
| `wrong_spurious` | 107/108 | 90/108 | 57/72 | 58 | 96/113 | 12 | 0/36 |
| `reversed_edges` | 45/108 | **84/108** | 40/72 | 40 | 62/105 | 37 | 0/36 |
| `hidden_intermediate` | 78/108 | **92/108** | 57/72 | 57 | 90/90 | **0** | 0/36 |
| `mixed_nonlinear` | 104/108 | **104/108** | 62/72 | 63 | 102/109 | 9 | 0/36 |
| `clean_control` | 108/108 | 99/108 | 64/72 | 64 | 90/97 | 4 | 0/36 |
| **TOTAL (`864`)** | **601/864 (69.56%)** | **742/864 (85.88%)** | **442/576** | **446** | **736/849** | **76** | **0/288** |

- **Latency & CPU scaling (`topology_scaling`):** `d=6`: median `10.08 ms` (P95 `10.88`, mean CPU `10.94 ms`); `d=12`: median `26.13 ms` (P95 `33.54`, CPU `27.34 ms`); `d=24`: median `108.55 ms` (P95 `139.11`, CPU `581.25 ms` — note OpenBLAS multi-thread spin during `eigh`/`solve`); `d=48`: median `155.07 ms` (P95 `190.31`, CPU `166.67 ms`). Overall `topology_xvi1` CPU ratio vs G13: `9.01×` (`45.45s` vs `5.05s`).

## 4. Collective Multi-Root Recovery (`collective_multiroots_xvi1`)

Simultaneous fault sets across `k = 0, 1, 2, 3, 5` + shared latent controls (`n=28` per arm, `196` total):
- **`191/196 (97.45%)` exact root-set recovery**, **`0` shared false certifications (`fc=0`)**:
  - `null_k0: 27/28 (fc=0; 1 FP yields f1=0.0)`, `single_k1: 27/28 (F1=0.9825)`, `dual_k2: 28/28 (F1=1.0000)`, `triple_k3: 27/28 (F1=0.9941)`, `quintuple_k5: 27/28 (F1=0.9964)`, `shared_const_k2: 27/28 (F1=0.9912, fc=0)`, `shared_noisy_k3: 28/28 (F1=1.0000, fc=0)`.

## 5. Six-State Belief-State Investigator & Feasibility Audit

New module [belief_investigator.py](../../../backend/investigator/belief_investigator.py) tracks explicit observation states (`OBSERVED_POSITIVE`, `OBSERVED_NEGATIVE`, `FALSE_NEGATIVE_POSSIBLE`, `NO_EVIDENCE`, `UNAVAILABLE`, `MISLEADING_HINT`, `INSUFFICIENT_EVIDENCE`), replaces Beta(2,1) hint lock-in with a conservative 2-component Bayesian mixture (`_P_HINT_RELIABLE=0.80`, `_P_HINT_NOISY=0.25`, capped hits at 2, contradiction caps `r_eff <= 0.36` and zeroes contradicted `(svc, probe)` mass), reuses `validate_probe_budget_and_costs` and `_certify_root_causes`, and provides exact DP (`|S| <= 4, |K| <= 5`) + scalable `O(|S|·|K|)` planning.

- **G13 `acquisition.json` (`448`) replay ([adaptive_g13_replay.json](adaptive_g13_replay.json)):** **`294/448` (`fc=0`, `cost=2,508`)** — `+2` over G15's `292/448` (`mixed 33→36`, `repeated 59→58`, `fc=0`).
- **Frozen fresh `adaptive_xvi1` (`448`, 5–8 services, random costs `1..6`):** `fixed 208/448 (fc=41, cost=2,361)`, `g15_robust 288/448 (fc=0, cost=2,700)`, `g16_belief 287/448 (fc=0, cost=2,704)` (`feasible=357`). G15 and G16 tie within 1 case because the binding bottleneck is **information/budget feasibility**, not hint weighting alone.
- **Exact `adaptive_xv1` feasibility audit ([negative_results_and_ablations.json](negative_results_and_ablations.json)):** `service_dependencies` (`feasible_without_d=0`) is mandatory in every non-clean case, and `budget_infeasible` accounts for `false_negative_drop=47/56`, `misleading=18/56`, `silent=16/56`, `mixed=13/56` misses under `max_probes=4, max_cost=10`.

## 6. Physics-Only SNR-Gated Multimodal Fusion & Synthetic Transfer

Added optional `log_metric_gap_gate: float | None = None` to [multimodal_fusion.py](../../../backend/investigator/multimodal_fusion.py) (zero dataset IDs):
- **Exposed RCAEval `RE2`/`RE3` ablation ([negative_results_and_ablations.json](negative_results_and_ablations.json)):**
  - `RE2 (270; metrics_only=247, med_asinh_top1=7.273, med_gap=2.714, med_max_log_err_z=0.178)`: `ungated=230/270 (mrr=0.9180)` → **`gap_1.5=239/270 (mrr=0.9354)`** (`+9` top-1 over ungated).
  - `RE3 (90; metrics_only=37, med_asinh_top1=3.286, med_gap=0.611, med_max_log_err_z=12.063)`: `ungated=50/90 (mrr=0.6968)` → **`gap_1.5=52/90 (mrr=0.7105)`** (`+15` top-1 over metrics-only).
- **Frozen fresh `rcaeval_synth_xvi1` (`n=100`, unseen 16-service arch):** `metrics_only=53`, `multimodal_gated=68`, `adaptive_cv_ens=85`, **`standalone_et_inv=86`**.

## 7. Calibration, Forecasting & Negative Results Preserved

- **Frozen fresh `calibration_xvi1` (`n=24` reps/regime, G14 `HierarchicalConceptCalibrator` retained):**
  - `prevalence`: `n=0: 0.0335`, `n=200: 0.0313 (cov90=0.898)`, `n=500: 0.0243`.
  - `covariate`: `n=0: 0.0192`, `n=200: 0.0267 (cov90=0.903)`, `n=500: 0.0235`.
  - `intercept`: `n=0: 0.1648`, `n=200: 0.0332 (cov90=0.906)`, `n=500: 0.0272`.
  - `slope`: `n=0: 0.1171`, `n=200: 0.0396 (cov90=0.899)`, `n=500: 0.0310`.
  - `nonlinear`: `n=0: 0.1997`, `n=200: 0.0391 (cov90=0.889)`, `n=500: 0.0296`.
- **Frozen fresh `forecast_xvi1` (`27` test events):** `drift=9/9`, `cross_lag2=9/9`, `zero_precursor=0/9` across `0.1/1/5 FA/day` (`test_fa_per_day`: `0.0`, `1.133`, `5.4`; mean lead `2.5 / 3.56 / 4.22 min`).
- **Rejected experiments preserved verbatim in [negative_results_and_ablations.json](negative_results_and_ablations.json):**
  1. **OpenRCA unsupervised CORAL:** hurt `T→B` across every representation (`raw 73→52`, `ratio_only 77→63`, `topk_exc_ratio 84→78`, `top1_and_exc_ratio 86→74`, `z_within 74→71`); zero-shot `B→T` remained `<= 20/51` because Telecom unsupervised signal is weak (`top_z=9/51`, `top_peer=8/51` vs Bank `44/136`, `51/136`).
  2. **BMA natural cubic spline calibrator:** degraded nonlinear concept shift severely (`n=50: 0.0715→0.0986`, `n=200: 0.0441→0.0634`, `n=500: 0.0283→0.0489`).
  3. **BMA-averaged RBF calibrator:** tied nonlinear (`n=200: 0.0441→0.0432`, `n=500: 0.0283→0.0284`) while degrading covariate/intercept/slope (`slope n=200: 0.0370→0.0446`). G14 `HierarchicalConceptCalibrator` retained.

## 8. Honest Blockers & Preservation Verification

- **Open blockers:** (1) No unencumbered naturally occurring public IT pre-failure telemetry corpus beyond Atlas W1–W4 and MetroPT-3 (`n=4`); (2) zero-shot OpenRCA `B→T` remains capped at `<= 20/51` without verified target examples; (3) `silent`/`misleading`/`false_negative_drop` adaptive cases are strictly budget-infeasible under `max_probes=4, max_cost=10`; (4) local Temporal port `7233` is closed (PG `5432` open), and G1–G6 remain `BLOCKED` in [docs/production-acceptance-gates.md](../../production-acceptance-gates.md).
- **Preservation checks passed:**
  - G3 `backend/security_forecasting.py` LF SHA-256 pin: `2b1c390976b6d463d7def5fab89e39785aa8fc5540214c3fbce5b09a91671d8b` (match: `True`).
  - External caches preserved outside OneDrive: `1,330` RCAEval files + `openrca_inv9.pkl` (`16.36 MiB`).
  - `genesis9_causal_ix.py`: `400/400` safe, `240/240` identifiable, `fc=0`, cost `6.16` vs `8.00` static.
  - G9 Banking & Telecom synthetic controls: `320/320` each (`fc=0`).
  - `genesis10_recovery_lab.py`: `16/16 passed`, `unauth=0`, `dup=0`, `rollback_ok=2/2`, `rb_fail_ctrl=1/1`.
  - Static/boundary/security gates: `compileall=0`, `ruff=0`, `bandit=0`, `lint-imports`: `6/6` kept, `check_python_imports.py`: `0` cycles (`1,150` modules, `3,206` edges), `check_migrations=0` (`64`), `check_secrets=0` (`2,296` tracked paths).
  - UI freeze: `frontend/` diff `0` lines vs `1c595a8f821e9a01c33c80bcc34dc643588b95e3`.
  - Full backend pytest shards:
    - Shard 1/2 (`225` files): `2,112 passed, 0 failed, 2 skipped, 17 deselected, 693 subtests passed` (`189.73s`)
    - Shard 2/2 (`225` files): `2,436 passed, 0 failed, 0 skipped, 65 deselected, 21 subtests passed` (`358.81s`)
    - **Combined: `4,548 passed, 0 failed, 2 skipped, 82 deselected, 714 subtests passed`** (`+4` new G16 tests vs G15's `4,544`).
