# SCM legacy evidence-binding corrections

Baseline `18d15b7b0a12ee50c1ebe97ac316e41d72f238dc`. Frozen corrected
`backend/investigator/scm_solver.py` SHA-256
`e6b8774e6039dfc02099b7b90cc02849b9a188cc71f1d83de2ed06a18637b80c`.

These are local numerical and evidence-contract corrections, not a new
causal benchmark or an expansion of inferential authority.

## Reproduced ordinary defects

Using an authored finite 320-row/3-node Gaussian normal history,
39 calibration blocks, an observed shift and consistent seed:

1. Legacy non-discovery localization accepted a model fitted to a different
   history despite changed variance and unchanged medians. The stale score
   was 27.1223 versus the fresh model's 10.9044; it also accepted changed
   declared graph edges. Historical exact-history gate applied only to
   partial identification. All non-discovery callers now require exact
   fitted history bytes, same declared topology, dimensions and basis
   setting, retaining the existing experimental-structure guard. The
   discovery branch's refitting policy is unchanged.
2. An anonymous same-shape calibration score array from a different
   finite calibration distribution changed the selected root from (1,)
   to none and p-value 0.025→1. A NaN array produced NaN scores and
   apparently tiny p-values. Raw score arrays have no binding to calibration,
   fitted model or inference mode. Keep the API parameter for compatibility
   but recompute using the actual supplied calibration blocks. Valid
   historical cache values and uncached results match exactly.
3. With 19 intact normal calibration blocks the minimum rank p-value is
   1/20=0.05. Asking alpha=0.025 produced selected node (1,), p=0.05,
   IDENTIFIABLE because the legacy index was clipped to the maximum.
   All modes now withhold selected/localized nodes below rank resolution
   and return INSUFFICIENT_CALIBRATION with explicit request for more
   disjoint normal blocks. At the resolvable boundary the same pronounced
   shift remains localized. This preserves the existing above-resolution
   bma_pip heuristic, not a new calibration guarantee for that mode.
4. The legacy SCM Spearman helper assigned distinct ordinal ranks to ties.
   Identical constant vectors produced correlation 1 despite no association
   being defined. A balanced tied grid with exact correlation zero yielded
   0.3808, changing to 0.2054 when sample order was permuted. Use the
   already-existing shared average-rank primitive. Constant pairs now
   provide no association, not affirmative latent evidence.
5. Unknown solver mode strings previously silently fell back to BMA;
   now explicit unsupported modes reject. The four supported options
   retain their prior behavior except for the contract corrections.

## Verification

Author controls: unchanged baseline 12/35 passed, corrected 35/35 passed.
Targeted existing SCM, mathematical and runtime integration tests plus
new controls: 100 passed. Tests run against isolated corrected backend.

Independent evaluator, frozen before candidate source access:
- Exact valid C/F history and fitted reuse: 8/8 unchanged.
- Stale legacy fitted inputs: 0→16/16 appropriately rejected.
- Anonymous calibration cache parity with actual supplied data: 8→20/20.
- Below-resolution localization: 0→4/4 appropriately withheld.
- Literal average-rank oracle: 24→96/96.

Independent results measure correctness of these explicit contracts only,
not historical failure prediction, hidden graph recovery, or unseen causal
identification. No certification, proof or abstention requirements relaxed.

Ruff's two existing RUF046 diagnostics on redundant integer casts remained
unchanged from baseline (same code, shifted line numbers); all other
Ruff checks in changed files passed.

## Computation cost and compatibility

The raw anonymous calibration-score API is still accepted but is no longer
an optimization. Historical evaluation scripts may recompute more often.
In an ordinary six-node Student-t case, 320 fit rows and 39×32 calibration
rows, eight one-thread repeats, output selected nodes, scores, rank
p-values and residual arrays were exactly identical. Median runtime:

- prior uncached, 68.21 ms;
- prior trust of unbound cache, 2.13 ms;
- corrected recomputation, 66.42 ms.

This trades the unsafe shortcut for the expected actual calibration cost.
Default uncached work is essentially unchanged in the matched example.
A future, separately qualified bound calibration-cache API could restore
speed; no speculative schema or cache was added here. Discovery and
partial-identification calibration semantics remain unchanged, with no
operational actions or deployment.
