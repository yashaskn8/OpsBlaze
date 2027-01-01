# Latent-discovery conditional search and tied residual correctness

Two independent defects reproduced against main 31b5ffa:

1. Ordinal double-argsort generated arbitrary ranks within equal telemetry values. With 200 independent sparse binary residual rows (probability 0.04, seed 0), old Spearman 0.893374 vs true average-tie Spearman -0.032686 and Pearson -0.032686. With independent Gaussian base features and max_lag=0 the prior actual API returned a false bidirected latent edge. Reusing the existing tie-aware rank primitive and admitting only complete, finite, nonconstant residual columns prevents absent observations from becoming evidence.
2. Skeleton search stopped if no edges were removed at a conditioning order. Exact Gaussian sample covariance with correlated parents A,B and X,Y each depending on both has no 0/1-order independences, but X and Y separate given both A and B (regularized partial r≈0.0000218). The previous skeleton retained the extra edge. Stop only when there are no eligible conditioning sets. A bounded Schur-complement cache shares the same regularized conditional covariance across pairs; near the statistical decision boundary or ill-conditioned values use the original pairwise inverse. The 2.5M CI-check ceiling covers all default 0..3 orders at 32 variables and explicitly refuses larger searches exceeding the budget.

Independent frozen-source replay (SHA256 57a4c8b4a139c74b827028d34908daac321557314026b40da6bc3d23c950d6b0):
- 200/200 tied rank oracles versus original 0/200 on selected tie-sensitive cases.
- 40/40 sparse quantized nulls correctly have no latent edge, prior 0/40. 40/40 genuine tied common-cause controls preserved, 100/100 unique-rank parity and 80/80 missingness guards.
- Two-parent matched child-pair separation: 10/24 → 24/24. Three-parent: 12/24 → 21/24 (three still unresolved). These are scoped controlled separation outcomes, not whole-graph detection accuracy.
- 50/50 actual skeleton/separating-set parity against the independent complete pairwise-inverse reference.

A separate developer runtime comparison against the complete scalar reference (old early termination disabled) matched skeleton and separating sets in all three systems; 8 vars 0.058→0.015 s, 16 vars 2.530→0.163 s, 20 vars 14.981→0.669 s. Full dense 32-var, n=1024 bounded search 4.735 s. Linux lab, one numerical thread; prior incorrect early stop is not the comparator for this timing.

Local tests: 25 passed in the focused inherited + new test suite; selected Ruff checks clean. Existing API schema and operational defaults unchanged. No claim that statistical conditional independence certifies causal ground truth.

A subsequent same-session code review exposed the same undefined conditional variance defect in this skeleton implementation: three gauges [u,u,u+0.2e] had their two genuine third-sensor associations discarded by conditioning on aliases. A second exact source freeze guards raw conditioner span and target residual variance before regularization. Undefined or inconsistent conditional queries are withheld, redundant but estimable span retained. The previous rank/separation qualification applies to its own SHA; final source is 38d39ebcb0a968e032443cf2423c5529241f73a91891135630d821f6d4e3445e, local 26/26 focused tests. Final candidate parity vs the prior cached implementation on ordinary d=8/16/20/32 systems preserved skeleton and separators; measured 0.021, 0.212, 0.618 and 5.178 seconds on the final implementation. No directed claim on the ambiguous duplicate-gauge clique.

Independent final alias replay: 36/36 correlated duplicate-sensor cases preserve the ambiguous clique versus 0/36 with the prior rank-and-separation-only source; 36/36 ordinary whole result parity and 36/36 rank-degenerate but estimable cases retained. This is non-deletion under undefined evidence, not an assertion that all edges are causal.
