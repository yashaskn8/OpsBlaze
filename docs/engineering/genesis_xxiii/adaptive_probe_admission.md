# Fix phantom negative evidence in adaptive hint/reliability updates

A selected probe previously subtracted only targets with explicitly MISSING or UNAVAILABLE records from all unresolved targets. A target omitted from the returned batch, stale observation, corrupted payload or wrong-modality observation was consequently treated exactly like observed negative evidence. This violates the existing documented contract that only observed responses should update hint reliability and that unavailable evidence should not move the shared-mechanism posterior.

The backend now derives the update population from the *actual newly collected batch*, not a second access to the available-probe menu. Require exact selected modality and unresolved target identity, valid citation and evidence envelope, fresh OBSERVED response and a nonempty payload. Explicit uncertainty for a target, or existing report evidence-identity/direct-measurement conflict, withholds heuristic updates. Missing targets cannot increment hint misses or masquerade as observations to the Bayesian update. A complete valid observed batch still updates exactly as previously. Mixed contradictory/invalid records are conservatively withheld at this learning boundary. This is an admission fix, not a complete payload-semantic validator or external source-authentication mechanism. It does not strengthen any causal certification or claim missing modalities are disproven.

Changed production code only: `backend/investigator/adaptive_robust.py`. No API/schema, probe execution, budget, diagnosis, certification policy, UI or production action change. Tests consume local synthetic ordinary operational measurements only; no actual probe or remediation was executed.

## Matched regression

Two degraded services both have a queue hint. The exact selected queue probe returns zero/partial/full measured records in a two-read/2-cost-unit budget. The former implementation interpreted empty responses as two hint misses and updated shared-mechanism posterior from 0.14 to 0.65; the actual result had no measured negative response.

| Response scenario | Prior hint misses | Corrected hint misses | Prior shared posterior | Corrected |
|---|---:|---:|---:|---:|
| Absent, stale, corrupted, wrong modality, invalid envelope/citation, empty payload | 2 | 0 | .65 | .14 |
| One explicit MISSING/UNAVAILABLE, other target absent | 1 | 0 | .14 | .14 |
| One genuine fresh negative, other target absent | 2 | 1 | .65 | .14 |
| One genuine fresh positive, other target absent | 1 | 0 | .14245 | .14 |
| Two genuine fresh negatives | 2 | 2 | .65 | .65 |
| Full measured mixed positive/negative | 1 | 1 | .14245 | .14245 |
| Two genuine fresh positives | 0 | 0 | .14245 | .14245 |

All 17 deterministic matched local replay cases preserved the exact diagnosis report and certifiable-root tuples, with identical probe kinds and cost. The conditional posterior changes only where the admitted observed cohort changes. This repairs an adaptive heuristic input error, **not a new unseen causal graph accuracy result**. [Matched replay](adaptive_probe_admission.json).

Frozen source SHA-256: baseline `6bb913fa1f127b56661267d7d054e03c1ef9cba1932dce80512ad8dd40f10c12`; fix `f213eeade91f0e05c6e3089d284f2be251ac656070ef72bf022fd729ba458103`. Tested with 41 focused methods from the new actual investigation regressions and inherited adaptive/budget/certification tests; 12 unrelated methods deselected by name filter. New test file includes absent/stale/invalid/empty cases, legitimate complete and partial measurement, duplicate service observations, mixed missing response and actual one-read response collection.

    python -m pytest -q tests/test_genesis23_adaptive_observation.py tests/test_genesis15_hardening.py tests/test_genesis14_intelligence.py -k 'adaptive or bayesian or probe or certification_boundary or non_dict or large_incident'

The independent evaluator separately confirmed **9/49 → 49/49 correct** adaptive observation-accounting outcomes, while preserving the exact root lists in all 49. This independent result qualifies the narrow backend correction on synthetic read-only benign scenarios; it remains distinct from unseen graph localization and system-level diagnosis accuracy. No retuning occurred after candidate freeze.

Lexical import/symbol impact review found 1,237 modules, 3,387 dependency edges and zero cycles in this checkout. Correctness lint rules (F/W/B023/ISC004) passed on both changed Python paths. The lexical scanner is not a substitute for runtime tests.
