# Joint conditional Gaussian latent-state inference

**Experimental, scoped, same-information comparison.** G's anchored errors-in-variables correction avoids much of F's noisy cross-moment inversion, but the remaining problem is latent-state uncertainty jointly coupled to observed inputs. H is materially different: condition an explicitly declared stationary single Gaussian AR(1) shared driver on two independently calibrated noisy replicate sensors **and** the observed local visible-equation residuals. A real measured raw state and known export recurrence are first handled by E when applicable. No extra input is silently granted to H compared with the mean/dense/G baselines.

Estimate stationary driver variance and AR coefficient from aligned cross-replicate moments and the two separate white error variances. For an actual gap of Δ ticks, the latent process transition uses phi^Δ and process variance Var(Z)(1−phi^(2Δ)), rather than compressing row positions. Whitened local structural likelihood includes target own physical memory, distributed visible lags, latent driver distributed lags and AR disturbance candidates. All competing graphs use identical complete local response windows, shared latent prior/replicate observations, and the same nuisance family. The ranker only admits one relevant driver, 250–2000 rows, ≤8 visible columns, explicitly calibrated physical counters and relevant stable Gaussian/noise/exogeneity/recording assumptions. Unsupported scope preserves the prior observational graph.

The conditional posterior precision is banded. Compute exact Cholesky solve and selected inverse covariance entries within the band, preserving posterior uncertainty rather than replacing the latent state with a point proxy. In the M-step, add expected latent-regressor covariance (including shifted adjacent AR lag terms) to the Gram. Six bounded EM iterations compare fixed graph supports proposed by mean-proxy innovations, mean-proxy local dense fit, union, and intersection. Score the actual conditional Gaussian marginal objective plus structural code-length penalties; retain competing graph hypotheses. Proposing supports from the same series makes this a model-family comparison, not independent validation itself. None of the assumptions, graph identity or causal interventions can be authenticated by numerical likelihood.

Frozen implementation SHA-256 c52780e0f1e7f29e9c4948f721ccd90f3b4c80044351fbcd4381740e0cbc2874 from main 31b5ffac586344aec77cd6fc0b2178ec35f4dda0. Five authored tests pass: dense selected inverse equality, actual gap AR prior, dense joint posterior mean/covariance/marginal likelihood equivalence, invalid external scope and a direct-lag conditional control. Enhanced Ruff checks pass.

## Same-information disclosed replay

All twelve previously exposed mixed-source controls rerun after H freeze: same physical/raw conditioning and nuisance replicas supplied to comparators.

| Model | Exact/12 | TP | FP | FN |
|---|---:|---:|---:|---:|
| E | 2 | 54 | 18 | 0 |
| Mean-proxy innovations anchor | 0 | 54 | 37 | 0 |
| Mean-proxy local dense | 4 | 54 | 14 | 0 |
| G | 4 | 54 | 16 | 0 |
| H | 4 | 54 | 14 | 0 |

H predictions and mean-proxy dense predictions have **identical** graph digests across all twelve cases. H consumes 31.64 aggregate CPU seconds versus G 16.60 seconds; the mean/dense preparation timing was not separately captured. There is no improvement over the strongest same-information comparator on these disclosed diagnostics. Preserve the mathematically valid posterior calculation as separate research; do not promote a default estimator or claim new independent generalization.

    python -m scripts.genesis28_temporal_latent_em_eval RESULT.json
    python -m pytest --noconftest -q tests/test_genesis28_temporal_latent_em.py

See [complete diagnostic evidence](temporal_latent_em_development.json). No runtime/operational integration, UI, branch or deployment changes.

## Independently frozen 48-case qualification: reject

All 36 eligible controlled systems were completed. There are 114 true visible lag triples in this population. The other 12 are invalid-scope controls and the H fallback was exactly equal to E in all 12.

| Method | Exact /36 | TP | FP | FN |
|---|---:|---:|---:|---:|
| E | 0 | 57 | 256 | 57 |
| Mean-proxy innovations | 0 | 79 | 166 | 35 |
| Mean-proxy local dense | 0 | 77 | **152** | 37 |
| G | 0 | 79 | 165 | 35 |
| H | 0 | 83 | 170 | 31 |

H gains six true lag triples compared with equal-information dense while adding eighteen false triples; whole-graph exact recovery remains zero for every method. This is a small partial-edge tradeoff rather than convincing recovery. H selected its joint-model path for 7/36 and reverted to its prior/anchor alternatives for 29/36. Its CPU time was 50.08 seconds vs G39.73, mean-innovations1.04 and dense0.11, scoped to the evaluator's runs. Thus the new joint posterior richness has not demonstrated useful complete-graph generalization and does not qualify as a replacement. The previously qualified scoped G improvement remains separately valid on its own population. No further tuning on these now-exposed labels.
