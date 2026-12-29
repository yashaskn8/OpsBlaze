# Native qualification and remaining limits

**Local status** — Windows, Python 3.12.10. Full collected roster accounted for, zero failures and two pre-existing platform skips. Both 98% coverage objectives remain open. No production gate was closed.

## Correctness and runtime boundary

* The baseline Linux CI runner decoded nested metadata that had triggered a recursion error on another platform. The [blind evaluator](../../../backend/evaluation/rcaeval_blind.py) now explicitly checks a maximum of 32 JSON containers including the task object. The boundary tests accept depth 32, reject 33, preserve the case roster and continue with the next valid case. This is a post-decode bound.
* Without Windows symlink privilege the existing alias test failed during setup. A real temporary directory junction reproduced a cross-case evidence attribution. The evaluator checks every path component for symbolic links and Windows mount-point reparse tags. The Windows regression exercises a junction when actual symlink creation fails with error 1314. Missing files retain the documented ValueError contract. The test covers static aliases. It makes no race-safety certification.
* Four live collector tests assumed Linux process and TCP counters existed on Windows. The new fixture first requires unavailable readings, no observations, no freshness and two source failures on native Windows. It then supplies explicitly synthetic Linux filesystem inputs for the existing parsing, deduplication, freshness and subsecond checks. The Linux path still uses live counters. No host telemetry source, execution rule or production collection behavior changed.
* All analytical implementations and their comparison adapters are in `scripts/`. No new inference is called by the installed application. Native comparisons exercised `AgenticDefenseControlPlane.investigate`, `rank_causal_case` and `forecast_series`. No effect authority or promotion flag was granted. No tenant storage, API limit, schema, credentials, Temporal workflow, external integration or presentation layer changed.
* A newly built Windows wheel with SHA-256 `6ae8dc774e89873915dc56114b8e61d7994ebae5428cb72c268657b9591f12cf` was installed offline into an isolated target. Python isolated mode imported the installed evaluator and forecast, issued a 500-value forecast and ran a read-only Extended-19 investigation while blocking imports of scripts, sklearn, SciPy, PyArrow, OpenAI and MCP. No scripts, tests or evidence directory were packaged. The probe used existing base dependencies and did not simulate a fresh operating system.

## Regression ledger

The first complete local pass had 4,235 passes, six failures and two skips. It exposed the alias privilege issue, the saturation misattribution and the four Linux-only input assumptions. The next pass had 4,246 passes, one failure and two skips. The new alias check had changed the missing-file exception. After repair, the focused regression passed 145 cases. New tests include sparse counts with zero MAD, all-tied rank tests, missing duration/share, unknown HTTP status and peer volume control.

The final collection used `python -m pytest -q -o addopts= --collect-only`. Sorted collected IDs, UTF-8 with a final LF, have SHA-256 `69b83f2e868fe4682241de27aa5ad9dbafc44af6b817b053d17ee70408bf7d45`. All 396 files were partitioned by basename before `test_live`, from there to before `test_post`, and the remainder. Each ran once with `python -m pytest -q -o addopts= --tb=short --cov=backend --cov-branch --cov-report= --junitxml=...` using the corresponding pytest file list. No marker exclusions. The isolated PostgreSQL switch and the native Temporal CLI were enabled. JUnit case counts and module/test identities reconciled against collection, preserving parameter IDs. Raw XML remains local.

| Group | Passed | Failed | Skipped | Warnings | Additional subtests |
|---|---:|---:|---:|---:|---:|
| First | 1,819 | 0 | 2 | 1 | 2 |
| Middle | 1,211 | 0 | 0 | 10 | 19 |
| Last | 1,221 | 0 | 0 | 5 | 0 |
| Total | 4,251 | 0 | 2 | 16 | 21 |

The two existing POSIX-specific external-adapter symlink tests were skipped on Windows. Native directory-junction coverage is separate. Warnings include deprecations, JUnit property compatibility and synthetic single-class metric inputs. The combined coverage data used only the final three files. Coverage exclusions were unchanged.

| Backend coverage | Covered | Total | Rate | Uncovered |
|---|---:|---:|---:|---:|
| Statements | 32,690 | 34,807 | 93.92% | 2,117 |
| Branches | 11,302 | 12,964 | 87.18% | 1,662 |

The suite exercised isolated PostgreSQL migrations and Alembic drift checks, the native Temporal integration paths, authorization and tenant separation, OpenAPI and the requirements ledger. The backend checks passed Ruff F/W/B023/ISC004, compilation, six import contracts, the project import graph with zero cycles, 64 migrations at head `0064_durable_agentic_defense`, evidence consistency, Bandit medium/high and tracked secret checks. The fresh frontend build, 72 Node tests, dependency boundaries, packaged accessibility and scrolling checks, and npm production audit passed. These are local engineering results. Production identity, external target, high availability, protected evidence, release authority and human assistive-technology work remain with the existing qualification owners.

## Resources and review

At baseline the Windows host had eight physical cores, 16 logical processors, 12% CPU load, 16,546,568 KiB visible memory, 3,472,932 KiB free and 26,043,867,136 free drive bytes. During final checks a sample showed 37% CPU and 2,437,128 KiB free. One working environment was shared. Timing measurements used single-thread numerical libraries, process CPU and wall-clock request samples. Separate tracemalloc probes report traced allocations for one request or case, excluding untracked native allocations. They are not whole-process peak RSS or production latency.

The project-native import impact tool and source review were used because CodeGraph and Ponytail were unavailable. Changes were reviewed for data ownership, temporal cutoffs, bounds, missing inputs, correlated observations and effect separation. The previous [remote baseline](https://github.com/yashaskn8/OpsBlaze/actions/runs/52492653630) failed. The pushed commit's live GitHub workflow status is independent of this pre-publication receipt.
