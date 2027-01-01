# Architecture root-cause recovery: shared constraints and joint missing-state inference

Fixed baseline 5f15f9d40388d4c90270795a0d840274632ea085. The five development workstreams and separate independent evaluator were resumed concurrently. Controlled engineering objectives are explicitly scoped and distinguish historical benchmark scores, diagnostic replays, and fresh internal holdouts.

| Fresh independent controlled endpoint | Strong matched baseline | Candidate |
|---|---:|---:|
| Complete signed/null local support with bounded fourth cumulants | 29/40 | 38/40 |
| Correct decisive coefficient classes | 116/140 | 137/140 |
| Exact graph under supplied complete independent-noise family | 21/40 | 29/40 |
| Joint Gaussian temporal exact graph | 18/36 | 27/36 |
| Joint Gaussian temporal edge F1 | 89.20% (H) | 94.39% |
| Exact resource effect under shared bounded world | 20/48 | 24/48 |
| Broad-menu graph unique recovery | 3/40 | 3/40 |
| Broad-menu support unique recovery | 3/40 | 4/40 |
| Persistent-model graph unique recovery (23 matched completed) | 1/23 | 1/23 |
| Persistent-model support unique recovery (23 matched completed) | 1/23 | 2/23 |

[Independent aggregate](independent_aggregate.json), [fourth cumulants](../genesis_xxix/residual_cumulants.md), [joint temporal inference](../genesis_xxix/temporal_joint_sparse.md), [resource effects](resource_effects.md), [broad-menu identifiability](../genesis_xxix/identification_limit.md), [persistent evidence](../genesis_xxix/persistent_evidence.md).

The two larger same-information gains are architectural: require one feasible fourth-order tensor across all residual constraints instead of independent marginal compatibility; jointly condition missing physical states and the latent driver before sparse lag selection rather than treating imputation as measured truth or restricting the support search to a few coarse whole-graph candidates. No incorrect supported decisions or true graph exclusions occurred in the fourth-moment experiment. Temporal point-graph predictions still have five false and seven missed edges, and are not causal certificates. Valid conditional models and calibrated evidence are required; the methods are offline research candidates and not runtime defaults.

[Exact search ablation](search_root_cause.md): exact point optimization and 32-fold expanded graph enumeration did not improve 303/384 localization or 36/384 supported decisions despite fewer truncations. The original 69/576 passive score is also capped by the non-shared-only definition (192 shared cases, maximum 384/576). The coarse adaptive read envelope affords very little information to differentiate competing graph and effect worlds; new exact policy optimization does not solve this information deficit. The old historical scores are unchanged and no unsupported positive result is substituted for an abstention. Forecasting work is a separate ongoing chronological candidate using additional observed SMART fields; no new field score is included here.

Local regression run: 1,454 passed, 687 subtests passed, one deselected by pre-existing integration marker; 205.01 seconds. The broad suite was collected after the resource-effect tests were present and before the other new candidates were added. Subsequent focused qualification of all five new test files: 28 passed (includes nine resource tests also present in broad run). Four warnings in the broad run (two dependency deprecations and two prior constant-correlation NumPy warnings), no failures. Relevant Ruff correctness checks passed. No production safety, frontend, or runtime default changes. No hosted CI/CD conclusions claimed.
