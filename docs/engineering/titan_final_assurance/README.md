# OpsBlaze — Operation TITAN Final Assurance

Baseline reference: `29aa8f5e62a6cd0004ae6ed41daa7eb2781ef32f` (`main == origin/main`).
Execution environment: Windows-native PowerShell 5.1, Python 3.12 (`.venv`), scikit-learn `1.9.1`, pinned BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`), zero GPU assumed, **single primary agent only (no subagents, no delegation)**. Procedural isolation on a shared Windows host is **not** equivalent to externally controlled independent evaluation.

All production safety defaults remain intact: `auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`. `frontend/` has **zero modifications** (`git diff 29aa8f5e62a6cd0004ae6ed41daa7eb2781ef32f -- frontend/` is empty). `origin/ui-redesign` (`7aca2e762d96018ea5f76a3590f5ea2234b7be10`) and all historical worktrees remain untouched.

## 1. Executive Summary

This campaign audited the live backend execution path, reproduced and fixed **7 concrete backend numerical/integrity/safety defects** (`73` insertions, `28` deletions across 7 `backend/` modules), delivered **3 offline causal/efficiency extensions** under `scripts/` (`titan_temporal_fast.py`, `titan_causal_basis_guard.py`, `titan_resource_pareto.py`) without altering any pinned historical module hashes, ran a controlled **exposed-cache Backblaze SMART representation ablation** (honestly rejected below the +5pp bar), and passed the isolated native PostgreSQL + Temporal integration suite (**82/82**) alongside frontend preservation (**72/72** Node tests, `tsc && vite build`, `depcruise` clean) and architecture/security gates (**6/6** `importlinter`, **0** import cycles, **0** Ruff `F,W,B023,ISC004`, **0** Bandit `-ll`, **0** tracked secrets, migration head `0064_durable_agentic_defense`).

## 2. Production Backend Red-Team Fixes (All Reproduced Before Editing)

| Module | Defect Reproduced on `29aa8f5` | Surgical Fix | Regression Test |
|---|---|---|---|
| `backend/timeseries_intelligence.py` (`compute_vus_pr`) | Single `NaN` returned `0.0`; `+inf` returned inflated `0.8095`; misaligned arrays broadcast silently | Match sibling `compute_tsbad_range_vus_pr` contract: require aligned 1-D finite numeric scores and binary `0/1` truth | `test_titan_final_assurance_numerics.py` |
| `backend/telemetry_intelligence.py` (`select_threshold_on_val`) | Accepted non-finite scores, misaligned vectors, and non-binary labels (emitting sklearn warnings / `ValueError` late) | Reuse `binary_vectors` + `finite_scores` from `backend.evaluation.metric_contract`; return `0.5` on empty | `test_titan_final_assurance_numerics.py` |
| `backend/investigator/calibration.py` (`compute_calibration_metrics`) | Python `max(0.0, min(1.0, nan))` silently evaluated to `1.0`, turning `[nan, 0.9]` with labels `[1, 1]` into fake `brier=0.005, ece=0.05, high_conf_count=2`; float label `0.7` truncated to `0` | Validate finite numeric probabilities in `[0, 1]` (reject `bool`, `NaN`, `inf`, out-of-range) and strict integer/bool binary `0/1` labels | `test_titan_final_assurance_numerics.py` |
| `backend/investigator/causal_engine.py` (`run_unified_investigation`) | (a) `batched_snapshot_kinds` bypassed `validate_probe_budget_and_costs` (`bool`/`float`/negative limits); (b) `degraded_svcs`/`healthy_svcs` did not resolve `_current_health_observations` or exclude `_conflicting_citations`, allowing recovered/conflicting services into both sets | Call `validate_probe_budget_and_costs` and check unknown batch probe kinds; filter conflicts and resolve current health heads identically to `analyze_operational_evidence` | `test_titan_final_assurance_numerics.py` |
| `backend/investigator/scm_solver.py` (`_refit_changed_nodes`) | Dropped `history_digest=base.history_digest` when reconstructing `FittedSCM`, breaking subsequent history-binding validation against the exact same history | Preserve `history_digest=base.history_digest` | `test_titan_final_assurance_numerics.py` |
| `backend/entity_resolution.py` (`register_dependency`) | Accepted `NaN`, `inf`, `<0`, and `>1` edge confidences (unlike `register_entity`) | Enforce `0.0 <= edge.confidence <= 1.0` | `test_titan_final_assurance_numerics.py` |
| `backend/services.py` (`admit_incident`) | `B904`: raised `IdempotencyConflict` inside `except IntegrityError` without `from None` | Added `from None` to avoid chaining internal SQL error context | Existing admission tests + `ruff` |

Note on `scripts/genesis34_forward_trajectory.py`: its two tests fail on scikit-learn `1.9.1` because of the **intentional** `sklearn.__version__ != '1.8.0'` bit-exact tree-pass guard. That version pin was preserved intact rather than weakened.

## 3. Temporal Intelligence & Computational Efficiency (P1 — Qualified Offline)

`scripts/titan_temporal_fast.py` preserves the exact mathematical model, guards, missing-state posterior, continuous innovation-pole profiling, companion stability limit (`0.995`), and comparison criterion of `scripts/target_recovery_causal_temporal.py` (`T`), while leaving `T` and `genesis29_temporal_joint_sparse.py` (`J`) byte-for-byte unchanged (preserving all historical SHA-256 pins).

Optimizations applied (strictly exact-equivalent):
- Rolling double-buffered dense block in `_selected_fast` (eliminates per-row fancy `abs`/`minimum` indexing).
- Shift-invariant subarray covariance caching in `_fill_expected_gram` (eliminates repeated `np.searchsorted` intersections).
- Pre-sliced quadratic-in-`rho` Gram blocks `(G0, G1, G2)` in `_profile_fast` and `_mstep_fast`.
- Step-0 posterior reuse between the baseline pass and the profiled EM pass (identical initial parameters and grid).
- SPD/condition check via `eigvalsh` and `np.linalg.solve` (avoiding redundant matrix inverses during scalar profiling).

Single-threaded CPU parity & speed results (`OPENBLAS_NUM_THREADS=1`):

| Panel | `J` (baseline) | `T` (refit) | `F` (`titan_temporal_fast`) | `T` vs `F` mismatches | Max score diff | Speedup `F` vs `T` | Ratio `F` vs `J` |
|---|---:|---:|---:|---:|---:|---:|---:|
| 12 disclosed mixed-source controls (`genesis20_temporal_unified_eval`) | `7/12` (`54/5/0`, `34.12s`) | `11/12` (`54/1/0`, `51.86s`) | **`11/12` (`54/1/0`, `24.81s`)** | **0** | `2.728e-11` | **2.09×** | **0.73×** |
| 18-case subset (`seed=20270101`) | `14/18` (`7.33s`) | `17/18` (`13.83s`) | **`17/18` (`6.63s`)** | **0** | `2.728e-12` | **2.09×** | **0.90×** |
| 72-case separate construction (`seed=20270102`) | `54/72` (`29.06s`) | `64/72` (`56.14s`) | **`64/72` (`42.34s`)** | **0** | `<1e-8` (test-verified) | **1.33×** | **1.46×** |

Per-group exact recovery on `seed=20270102` (72 cases, 12 per group): `null` `12/12` (`J=12, T=12, F=12`), `memory` `10/12` (`J=10, T=10, F=10`), `adjacent` `12/12` (`J=10, T=12, F=12`), `feedback` `10/12` (`J=6, T=10, F=10`), `recording` `10/12` (`J=6, T=10, F=10`), `low_signal` `10/12` (`J=10, T=10, F=10`). Note: offline research only; no causal certificate issued.

## 4. Causal Safety: Sham-Excitation Falsification Guard (P0 — Qualified Offline)

The historical `genesis32_source_basis.py` planner (`5/27` completed + 1 capped; hash pinned) returned false singleton graphs when a sham omitted a falsely attested exogenous excitation. `scripts/titan_causal_basis_guard.py` leaves `genesis32_source_basis.py` unchanged and checks whether the **zero-excitation null** (`amplitude=0` for every observed `BasisProbe`, same restoration designs, gains, strengths, and nuisance bounds) explains every observed readout.

| Synthetic 28-case panel | Raw wrong singletons | Raw exact singletons | Guarded wrong singletons | Guarded exact singletons | `sham_excitation_unfalsified` |
|---|---:|---:|---:|---:|---:|
| Sham coarse (`seed=32944`) | `17/28` | `11/28` | **`0/28`** | `0/28` | **`28/28`** |
| Valid coarse (`seed=32063`) | `0/28` | `28/28` | **`0/28`** | `20/28` | `8/28` |
| Valid precise (`seed=32063`) | `0/28` | `28/28` | **`0/28`** | `22/28` | `6/28` |

The 8 coarse and 6 precise valid cases flagged `sham_excitation_unfalsified` honestly demonstrate observational indistinguishability from zero excitation under those bounded nuisance intervals. `causal_certified` remains `False` in all cases.

## 5. Multi-Objective Resource Acquisition Pareto Frontier (P0 — Qualified Offline)

Previously, `target_recovery_causal_resource.py` pruned reads whenever `effect` was fixed, cutting total reads from `88 → 62` while silently dropping `origin` (`24 → 17`) and `exposure` (`25 → 22`) on the 48-system `grade_causal.json` panel. `scripts/titan_resource_pareto.py` exposes explicit endpoint priorities (`objectives` subset/permutation of `("effect", "exposure", "origin")`) without altering `genesis29_resolution_acquisition.py` or `target_recovery_causal_resource.py`.

Fresh 48-system finite-model evaluation (`seed=20270109`, zero wrong predictions, zero incomplete cases):

| Policy | Total reads | Effect exact | Origin exact | Exposure exact | CPU (s) |
|---|---:|---:|---:|---:|---:|
| `eff_prune` (`target_recovery_causal_resource`) | `13` | `48/48` | `13/48` | `26/48` | `3.39` |
| `obj_eff` (`("effect",)`) | **`9`** | **`48/48`** | `7/48` | `22/48` | `1.98` |
| `obj_eff_exp` (`("effect", "exposure")`) | `41` | `48/48` | `25/48` | **`43/48`** | `2.89` |
| `obj_eff_ori` (`("effect", "origin")`) | **`61`** | **`48/48`** | **`48/48`** | `41/48` | `3.34` |
| `obj_all_g29` (`("effect", "exposure", "origin")`) | `64` | `48/48` | `48/48` | `43/48` | `3.41` |
| `obj_ori_first` (`("origin", "effect", "exposure")`) | `64` | `47/48` | `48/48` | `43/48` | `3.73` |

Operators can now choose the exact Pareto point explicitly rather than incurring an undocumented loss on `origin` or `exposure`.

## 6. Natural Failure Forecasting Investigation & Honest Rejection (P0)

**Data availability disclosure:** Only the base 11-SMART Backblaze Parquet caches for **Q1 2025** (`10,456,063` rows, `431` failures), **Q2 2025** (`4,355,778` rows, `157` failures), and **Q3 2025** (`4,546,263` rows, `190` failures) exist locally under `%LOCALAPPDATA%\OpsBlazeCache\backblaze\`. The previously referenced enriched 4-panel training projections and semi-Markov checkpoints were unavailable locally, and all three 2025 slices are **exposed historical caches** (previously used in Genesis XVIII). **Therefore, no untouched holdout claim is made here.**

Error-attribute observability audit across the local caches:
- Q1 2025: `431` failures (`379` any error attr > 0, `7` all zero, `254` any negative/missing sentinel, `116,340` rows with `smart_188_raw > 2^24`, `76` models).
- Q2 2025: `157` failures (`133` any > 0, `6` all zero, `90` any negative, `47,617` rows `> 2^24`, `75` models; note `2025-05-12` dropped from `316k → 246k` drives, creating ~211–220 unresolved exits in 3-day ledgers).
- Q3 2025: `190` failures (`137` any > 0, `16` all zero, `119` any negative, `51,238` rows `> 2^24`, `76` models).

Diagnostic ablation (fit strictly on **Q1 Jan 1–20, 2025** only; `411,390` sampled risk periods, `593` positives; fixed daily budget `184/day` across days `7..10` = `736` issues per slice, preserving all first failures in days `7..13` unconditionally):

| Slice (EXPOSED) | `base_hgb` | `rich_hgb` (7d + 16b SMART188 + EB model z) | `rich_lr` | `blend_70_30` | `blend_base_rich` (0.5/0.5) |
|---|---:|---:|---:|---:|---:|
| `Q1_mar_dev` (`n=100`, `unres≈2`) | `25/100` (`0.2500`) | `25/100` (`p=1.000`) | `25/100` (`p=1.000`) | `26/100` (`p=1.000`) | `27/100` (`+3/-1`, `p=0.625`) |
| `Q2_may_cal` (`n=78`, `unres≈215`) | `24/78` (`0.3077`) | `21/78` (`p=0.453`) | `21/78` (`p=0.375`) | `24/78` (`p=1.000`) | `26/78` (`+3/-1`, `p=0.625`) |
| `Q3_aug_final` (`n=106`, `unres≈21`) | `34/106` (`0.3208`) | `31/106` (`p=0.549`) | `36/106` (`p=0.774`) | `36/106` (`p=0.774`) | `36/106` (`+4/-2`, `p=0.688`) |
| Pooled diagnostic (`n=284`) | `83/284` (`29.23%`) | `77/284` (`27.11%`) | `82/284` (`28.87%`) | `86/284` (`30.28%`) | `89/284` (`31.34%`, `+10/-4`) |

**Disposition: REJECTED — NOT PROMOTED.** `rich_hgb` alone regressed (`-2.11pp` pooled), and `blend_base_rich` gained only `+2.11pp` pooled (below the `+5.0pp` requirement, non-significant on every slice `p >= 0.625`, on exposed caches). Historical baseline receipts remain unchanged (`target_recovery` Sept 2026: `16/101` survival, `64` reachable, `0.621%` precision floor; Genesis XVIII Q3 3-day horizon at `1.0/1k` budget: `25/159` logistic, `21/159` HGB/trajectories).

## 7. Authentic Enterprise Reference Status (Exposed Caches Only)

Local caches exist under `%LOCALAPPDATA%\OpsBlazeCache\` for `hotel` (`668` files), `openrca` (`openrca_inv9.pkl`, `telecom_2020_04_11`, `telecom_probe`), and `rcaeval` (`re1`, `re2`, `re3`, `features` — `1,330` files). All remain classified as **exposed historical research data**; no fresh external enterprise holdout was claimed. Existing published benchmark reference: `TITAN_OMEGA_XII_RCA_COMPARISON.json` (`43` exposed OpenRCA cases: `v4` top-1 `0.3488`, `v5` top-1 `0.2791`, `0` confident incorrect).

## 8. Production Integration Audit & Windows-Native Performance

Runtime wiring mapped via AST import scan of all production entrypoints:
- **Runtime-wired (active under existing safety defaults):** `backend/api.py` → `backend.evaluation.smoke`; `backend/routers/operations.py` → `backend.investigator.baseline`; `backend/routers/security.py` → `backend.agentic_defense`, `backend.agentic_defense_store`; `backend/workers/evolution.py` → `backend.evaluation.{diagnostic_learning,generation_sequence,history,local_benchmarks}`; `backend/workflows/activities.py` → `backend.investigator.{advisory,advisory_protocol,baseline,runtime_causal}` (which imports `causal_engine`, `evidence_model`, `operational_gateway`); `backend/workflows/agentic_activities.py` → `backend.agentic_defense{,_store}`.
- **Offline research only (no runtime execution authority):** `scripts/titan_temporal_fast.py`, `scripts/titan_causal_basis_guard.py`, `scripts/titan_resource_pareto.py`, `scripts/target_recovery_*.py`, and all `genesis*` modules.

Single-threaded Windows-native microbenchmarks (`OPENBLAS_NUM_THREADS=1`, peak process working set **`152.72 MiB`**):

| Operation | Reps | Median (ms) | P95 (ms) | P99 (ms) | Mean CPU (ms) |
|---|---:|---:|---:|---:|---:|
| `compute_vus_pr` (`n=250`) | 40 | `4.716` | `5.978` | `6.908` | `5.078` |
| `select_threshold_on_val` (`n=250`) | 60 | `0.842` | `0.976` | `1.042` | `1.042` |
| `compute_calibration_metrics` (`n=250`) | 60 | `0.779` | `0.958` | `1.275` | `0.781` |
| `run_unified_investigation` (batched, 4 svc) | 40 | `0.630` | `0.801` | `1.307` | `0.781` |
| `HierarchicalEntityGraph` register (`25` nodes, `24` edges) | 60 | `0.143` | `0.275` | `0.380` | `0.260` |

## 9. Complete Verification Matrix

| Gate | Command / Scope | Result |
|---|---|---|
| Full default Windows-native `pytest` | `.venv\Scripts\python.exe -m pytest -q` | **`5,411 passed, 2 skipped, 82 deselected, 785 subtests passed`** (`10m14s`); only 2 failures are `test_genesis34_forward_trajectory.py` (`sklearn 1.9.1` vs intentional `1.8.0` pin) |
| Isolated native PG + Temporal | `OPSBLAZE_TEST_ISOLATED_PG=1` + local `temporal.exe`, `-m "integration or pg_e2e"` | **`82 passed, 0 failed`** (`191.10s`) |
| Auth / OpenAPI / Ledger / Titan tests | `test_api_authorization_matrix`, `test_openapi_contract`, `test_requirements_ledger`, `test_titan_final_assurance_numerics`, `test_titan_causal_extensions` | **`48 passed, 0 failed`** (`103.29s`) |
| Bytecode compilation | `python -m compileall -q backend scripts tests` | **EXIT 0** |
| Ruff correctness | `ruff check backend tests --select F,W,B023,ISC004` + touched `scripts/` | **EXIT 0 (0 errors)** |
| Bandit static security | `bandit -q -ll -r backend` | **EXIT 0 (0 medium/high)** |
| Python architecture contracts | `lint-imports.exe` | **6 kept, 0 broken** |
| Python circular imports | `scripts/check_python_imports.py` | **1,481 modules, 3,949 edges, 0 cycles** |
| Migration chain | `scripts/check_migrations.py` | **64 migrations, head `0064_durable_agentic_defense`** |
| Tracked secrets | `scripts/check_secrets.py` | **3,034 tracked paths clean** |
| Frontend freeze | `git diff 29aa8f5e62a6cd0004ae6ed41daa7eb2781ef32f -- frontend/` | **0 lines changed** |
| Frontend build | `npm --prefix frontend run build` (`tsc --noEmit && vite build`) | **EXIT 0** (`2.44s`) |
| Frontend Node tests | `node --experimental-strip-types --test frontend/tests/*.test.mjs` | **`72/72` passed** |
| Frontend architecture | `depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`37` modules, `85` deps) |

## 10. Open Risks & Follow-Up Priorities

1. **Backblaze / natural failure forecasting:** Enriched 4-panel checkpoints were unavailable locally, and base 11-SMART attributes exhibit both uninformative silent failures and large-integer `smart_188_raw > 2^24` exposure. Future gains require an untouched chronological window plus higher-information hardware/workload precursors (latency, retry, power/thermal events) before considering model promotion.
2. **`sklearn` `1.8.0` vs `1.9.1` split:** Keep `genesis34_forward_trajectory.py` pinned to `1.8.0` until re-qualified intentionally under `1.9.1`.
3. **Physical stimulus attestation:** `titan_causal_basis_guard.py` prevents sham-compatible false singletons offline, but real operational intervention authentication still requires external hardware/telemetry verification.
4. **External enterprise generalization:** OpenRCA, RCAEval, and Hotel caches are exposed; genuine fresh enterprise qualification requires a new unexposed operational dataset outside these archives.
