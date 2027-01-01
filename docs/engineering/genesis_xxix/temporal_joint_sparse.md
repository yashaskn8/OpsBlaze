# Joint hidden/physical missing-state structural Gaussian inference

**Experimental, same-information model.** H's previous 0/36 qualification compared a small collection of whole-graph mean/dense proposals and required complete physical response/design rows. Neither sparse support search nor missing-state posterior uncertainty was part of that graph candidate search. J changes both: optimize individual distributed lag terms over the full allowed physical lag space, with an exact *joint* posterior over the calibrated shared driver and unobserved physical states. The previous scores remain historical; no extra excitation or hidden truth is supplied.

A conditional stationary linear Gaussian model is declared externally, with one shared AR(1) nuisance driver, independently calibrated white-error replicas, actual physical observations or E's valid raw/export state, exogenous structural disturbances and noninformative recording. Lagged feedback is allowed only for a stable fitted physical companion. These assertions are not authenticated by likelihood. Multiple unknown latent drivers, non-Gaussian/misspecified dynamics or hidden acquisition effects can invalidate the intended interpretation.

Within a bounded exact clock grid, every absent physical value is an unknown variable, including explicitly absent clock ticks. The E-step conditions genuinely observed physical coordinates exactly; it does not insert a noisy pseudo-observation or treat posterior means as evidence. Driver observations enter as independent sensor likelihoods and AR transitions; all physical structural innovation rows couple visible states and driver delays. Unknown states receive a banded Gaussian precision after eliminating the known observed values into the right-hand side. A broad independent initial physical state prior is used for unknown initial coordinates; this is a scoped conditional sequence model, not a universal stationary initial-state distribution. Pole/noise calibration follows the existing paired-source moment guard. The solver declines over-budget grids rather than compressing gaps into invented lag adjacency.

The vectorized selected inverse computes exact within-band posterior covariance. M-step uses expected complete-data Gram matrices, including covariance contributions from every missing physical/driver term. It profiles AR disturbances while sparse forward/backward search can add or remove *individual* visible lag terms, with structural code-length penalty and all shared-input lags admitted as nuisance. Own physical memory is among the modeled lag terms. Seven bounded EM steps compare penalized observed-model objectives without benchmark answers. Competing support hypotheses and unknown physical counts are preserved. Numerical convergence or a lower posterior objective is not proof of hidden graph identity. In particular observationally equivalent structural explanations or a falsely asserted calibration contract remain fundamental limits.

Frozen source SHA-256 38d07e4fb6466c926576defadd5f314c32302e452a0d723d0a82565c814a793b from main 5f15f9d40388d4c90270795a0d840274632ea085. Five authored numerical tests executed with system Python: selected band inverse matches dense oracle; joint missing physical+latent posterior mean and covariance matches independent full dense Gaussian conditioning to 1e−11; measured coordinates exactly unchanged; true direct lag on benign 400-row control; invalid scope and unbounded grid decline. Full pytest/Ruff tools were unavailable at freeze after cloud reset; no claims of running unavailable tools. These tests are not independently held graph accuracy.

No runtime dispatch, causal certificate, system action, branch or deployment changes.

## Matched disclosed historical replay

All twelve prior mixed-source controlled systems completed after the source freeze. E2/12 exact, mean-proxy innovations0/12, same-info dense mean-proxy4/12 and J7/12. J retained all 54 true lag triples, no misses, and reduced false triples from 14 under dense to 5; E18 and mean37 false triples. All twelve paths ran the joint posterior. The model represented 4,667 unavailable physical-state entries as unknowns; they were not counted as independently measured observations. J consumed 48.97 CPU seconds in this replay (other methods not separately timed). [Actual disclosed replay](temporal_joint_sparse_development.json) pins input and output hashes. This is promising same-information diagnostic recovery, not yet independent generalization. Earlier G/H on the same disclosed digest each scored 4/12; do not combine any counts with their other populations.

## Maintained-source equivalence

After cloud test tools returned, the frozen source was preserved byte-for-byte at archive/temporal_joint_sparse_frozen.py.txt. The maintained script was Ruff-formatted only: independently evaluated original hash 38d07e4fb6466c926576defadd5f314c32302e452a0d723d0a82565c814a793b is not replaced by formatting without a receipt. See the [AST and receipt check](temporal_joint_sparse_format.json) for the exact original and maintained identities and identical executable AST SHA-256. A matched complete returned dataclass receipt was also identical on the authored missing-state control. Maintained source/tests/harness enhanced Ruff checks and all 5 focused pytest tests pass using the restored shared tooling. A test-only loop closure binding was made explicit; no model semantics or thresholds changed.

## Independent fresh qualification

All 44 independent held systems completed; 36 eligible and eight invalid-calibration guards. No labels were available during implementation. The strongest equally informed previous H and G both recover 18/36 exact graphs. J recovers **27/36** (75%), nine gained and zero lost against both. The conditional model has 28 joint-fit executions and eight calibrated fallbacks among the eligible 36; eight additional invalid-calibration cases exactly reproduce E fallback without further claims. Fallbacks remain in the denominator. The old exposed zero-of-36 result is not replaced by this new held population.

| Method | Exact /36 | True edges | False edges | Missed edges | CPU s |
|---|---:|---:|---:|---:|---:|
| E | 0 | 85 | 134 | 23 | 13.96 |
| Mean-proxy | 9 | 80 | 11 | 28 | 0.79 |
| Dense mean-proxy | 15 | 90 | 8 | 18 | 0.11 |
| G | 18 | 92 | 8 | 16 | 26.95 |
| H | 18 | 95 | 10 | 13 | 41.52 |
| J | 27 | 101 | 5 | 7 | 48.25 |

J edge F1 = 202/214 = 94.39%; H 190/213 = 89.20%. J has no family regression against G or H across the six equal families. This is an internally independent, controlled same-information point-recovery gain, not a validated operational causal certificate or arbitrary graph identification. The independent evaluator used the exact frozen source (archive); the maintained source was AST-equivalent as established above. Runtime defaults unchanged; no further tuning on this opened population.
