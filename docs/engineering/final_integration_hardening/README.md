# OpsBlaze — Final Production Integration and Hardening

Starting commit: `2116893b09b9ed662dd16bfdfa89e68f9f498e89` (`main == origin/main`).
Execution: Windows-native PowerShell 5.1, Python 3.12, pinned BLAS (`OPENBLAS_NUM_THREADS=1`, `OMP_NUM_THREADS=1`, `MKL_NUM_THREADS=1`), **single primary agent only (no subagents, no delegation)**.

All historical results, safety defaults (`auto_execute=False`, `promotion_eligible=False`, `default_scm_mode="off"`, `real_world_effect_authorized=False`), `frontend/` files (`0` lines changed), `origin/ui-redesign` (`7aca2e762d96018ea5f76a3590f5ea2234b7be10`), and historical worktrees remain untouched.

## 1. Reproducibility (Isolated `scikit-learn==1.8.0` Environment)

The two historical failures under primary `.venv` (`scikit-learn 1.9.1`) occurred solely because `scripts/genesis34_forward_trajectory.py` intentionally guards its bit-exact tree pass with `sklearn.__version__ != '1.8.0'`. That guard and all historical mathematical results are preserved intact.

Pinned isolated requirements: [`requirements-genesis34-sklearn18.txt`](../../../requirements-genesis34-sklearn18.txt) (`scikit-learn==1.8.0`, `numpy==2.6.0`, `scipy==1.18.1`, `pyarrow==27.0.0`, `pandas==3.1.2`, `pytest==9.2.0`). Note that `tests/conftest.py` unconditionally imports `sqlalchemy`, so the isolated environment runs with `-o addopts="" --noconftest`.

Reproducible Windows-native installation and qualification commands:

```powershell
# Primary environment (default suite + native PG/Temporal)
$env:OPENBLAS_NUM_THREADS="1"; $env:OMP_NUM_THREADS="1"; $env:MKL_NUM_THREADS="1"
.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_genesis34_forward_trajectory.py

$env:OPSBLAZE_TEST_ISOLATED_PG="1"
$env:OPSBLAZE_TEST_TEMPORAL_CLI="$env:LOCALAPPDATA\OpsBlaze\temporal-cli\temporal.exe"
.venv\Scripts\python.exe -m pytest -q -m "integration or pg_e2e"

# Isolated historical scikit-learn 1.8.0 environment
.venv\Scripts\python.exe -m venv .venv\sklearn18
.venv\sklearn18\Scripts\pip.exe install -r requirements-genesis34-sklearn18.txt
.venv\sklearn18\Scripts\python.exe -m pytest -q -o addopts="" --noconftest tests/test_genesis34_forward_trajectory.py
```

## 2. Runtime Intelligence Integration Audit

Every qualified offline causal, temporal, resource, and forecasting mechanism was audited against live `ops.*` read-only runtime assumptions, evidence availability, computational cost, and API compatibility.

| Mechanism | Required Assumptions / Inputs | Live `ops.*` Runtime Compatibility | Decision |
|---|---|---|---|
| `scripts/titan_temporal_fast.py` / `target_recovery_causal_temporal.py` | Stationary linear Gaussian lag dynamics, calibrated independent replicate driver views (`view_a`, `view_b`), noninformative missingness, 250–1,800 rows, 2–5 channels, ~25–42s CPU/call | **Not met** — live `ops.*` probes emit compact <=512-byte snapshots under 2s timeouts without replicate driver signals | **Retain offline research-only** |
| `scripts/titan_causal_basis_guard.py` / `genesis32_source_basis.py` | Externally grounded finite DAG family, restoration designs, exogenous calibrated `BasisProbe` stimuli, integer error bounds, pinned plan hash | **Not met** — live runtime is strictly read-only (`auto_execute=False`), no active stimuli or restorations | **Retain offline research-only** |
| `scripts/titan_resource_pareto.py` / `target_recovery_causal_resource.py` | Finite integer susceptibility/loading/drift/spill bands and calibrated nonexposed `demand_reference`/`node_reference` controls | **Not met** — live probes do not supply calibrated integer structural bands or active reference measurements | **Retain offline research-only** |
| Backblaze forecasting models | Longitudinal 11-SMART daily drive panels; enriched 4-panel checkpoints unavailable; latest diagnostic ablation rejected (`+2.11pp` pooled, `p >= 0.625`, exposed caches) | **Not met** — insufficient recall/precision and no fresh untouched holdout | **Retain offline research-only** |
| `backend/investigator/{causal_engine,runtime_causal,calibration,latent_discovery,recovery_planner}.py` + opt-in `scm_solver.py` | Scoped SHA-256-verified `ops.*` receipts, freshness/conflict checks, explicit `ABSTAINED`/`NEEDS_REVIEW` handoff (`scm_mode="off"` default) | **Met** — already wired into read-only Temporal workflow activity `inspect_incident_read_only` | **Retain active (hardened below)** |

No ungrounded offline solver was promoted into live inference paths.

## 3. End-to-End Backend Qualification & Concrete Defects Fixed

End-to-end paths audited: admission (`services.py`, `api.py`, `a2a_tasks.py`) → routing (`routing/decision.py`) → probe reservation/collection (`probes/gateway.py`, `probes/operational_gateway.py`) → investigation (`investigator/baseline.py`, `investigator/runtime_causal.py`, `investigator/advisory.py`) → planning & approval (`plan_proposals.py`, `plan_evidence.py`, `plans.py`) → reservation/dispatch/effect verification (`effects/reservations.py`, `effects/gateway.py`, `adapters/simulator.py`) → independent outcome witnessing & disputes (`outcomes.py`).

Two concrete defects were reproduced and fixed surgically:

1. **TOCTOU reservation lease leak (`backend/plans.py` — `execute_approved_simulator_plan`):** When `target.version` changed between the initial pre-check and `reserve_simulator_target`, the function returned `"NEEDS_REVIEW"` without calling `release_simulator_reservation`, leaving the `ResourceReservation` row in `RESERVED` state (blocking other incidents on that target for up to 60s). Now releases the unused fenced lease immediately before returning `"NEEDS_REVIEW"` (matching `backend/effects/gateway.py` pre-dispatch refusal behavior).
2. **Optional SCM enrichment error-isolation gap (`backend/investigator/runtime_causal.py` — `build_runtime_enrichment_summary`):** Non-dict `scm_inputs` raised uncaught `TypeError`, Python list `fit` raised uncaught `AttributeError`, and string `alpha="0.05"` was silently coerced via `float("0.05")` instead of failing closed. Now validates `isinstance(scm_inputs, dict)` and finite non-bool numeric `alpha`, and isolates `(KeyError, ValueError, TypeError, AttributeError, np.linalg.LinAlgError, FloatingPointError)` into `{"status": "FALLBACK_ERROR", ...}`.

Regression tests added in [`tests/test_final_integration_hardening.py`](../../../tests/test_final_integration_hardening.py).

## 4. Final Verification Matrix

| Suite / Gate | Command / Scope | Result |
|---|---|---|
| Primary default `pytest` (`sklearn 1.9.1`) | `.venv\Scripts\python.exe -m pytest -q --ignore=tests/test_genesis34_forward_trajectory.py` | **`5,414 passed, 2 skipped, 82 deselected, 785 subtests passed`** (`558.29s`) |
| Isolated `sklearn 1.8.0` `pytest` | `.venv\sklearn18\Scripts\python.exe -m pytest -q -o addopts="" --noconftest tests/test_genesis34_forward_trajectory.py` | **`5 passed, 0 failed`** (`3.73s`) |
| Isolated native PG + Temporal | `OPSBLAZE_TEST_ISOLATED_PG=1` + local `temporal.exe`, `-m "integration or pg_e2e"` | **`82 passed, 0 failed`** (`175.40s`) |
| Targeted hardening/plans/dispatch/G10/G11 | `test_final_integration_hardening`, `test_plans`, `test_genesis5_effect_dispatch_qualification`, `test_genesis10_intelligence`, `test_genesis11_intelligence` | **`46 passed, 0 failed`** (`17.08s`) |
| Bytecode compilation | `python -m compileall -q backend scripts tests` | **EXIT 0** |
| Ruff correctness | `ruff check backend tests --select F,W,B023,ISC004` | **EXIT 0 (0 errors)** |
| Bandit static security | `bandit -q -ll -r backend` | **EXIT 0 (0 medium/high)** |
| Python architecture | `lint-imports.exe` | **6 kept, 0 broken** |
| Python import cycles | `scripts/check_python_imports.py` | **1,482 modules, 3,957 edges, 0 cycles** |
| Migration chain | `scripts/check_migrations.py` | **64 migrations, head `0064_durable_agentic_defense`** |
| Tracked secrets | `scripts/check_secrets.py` | **3,041 tracked paths clean** |
| Frontend freeze | `git diff 2116893b09b9ed662dd16bfdfa89e68f9f498e89 -- frontend/` | **0 lines changed** |
| Frontend build | `npm --prefix frontend run build` | **EXIT 0** (`1.51s`) |
| Frontend Node tests | `node --experimental-strip-types --test frontend/tests/*.test.mjs` | **`72/72` passed** |
| Frontend architecture | `depcruise --config frontend/.dependency-cruiser.cjs frontend/src` | **0 violations** (`37` modules, `85` deps) |

## 5. Remaining Limitations

- All existing offline Backblaze, OpenRCA, RCAEval, and Hotel caches are exposed historical datasets; no fresh external enterprise or prospective forecasting holdout claim is made.
- `scripts/genesis34_forward_trajectory.py` remains intentionally pinned to `scikit-learn==1.8.0` and must be executed inside `.venv\sklearn18` (`requirements-genesis34-sklearn18.txt`).
- Live `ops.*` probes remain read-only (`ABSTAINED`/`NEEDS_REVIEW` handoff); real-world mutating recovery remains disabled (`auto_execute=False`, simulator-only effect adapter).
- `EffectIdentityConflict` in `backend/effects/gateway.py` intentionally retains its reservation for manual review (not changed).
- Pre-existing pytest/stdlib deprecation warnings (e.g., unset `asyncio_default_fixture_loop_scope`, Starlette `httpx` deprecation, Alembic `path_separator`, legacy A2A tracing) and the 2 platform skips remain unchanged.
- Verification is single-agent Windows-native execution on a shared host, not externally audited independent qualification or deployed production verification.
