# Resolution-first structural acquisition

## Root issue
The earlier exact minimax policy minimized the maximum number of remaining possible effect supports. If one irreducible outcome could not be improved, the optimal worst-case tuple could remain unchanged even when other legitimate observation outcomes establish the exact effect. Minimizing read cost after worst-case ambiguity then favored stopping. That policy was independently oracle-correct and still achieved fewer actual exact effect sets than strong greedy on a held controlled bank. This is an objective mismatch rather than a solver or threshold bug.

## Exact structural coverage
Using the same explicit finite resource-effect model and the same verified physical action menu, enumerate every distinct feasible **complete observable vector** over the eligible scalar measurements. Each unique vector has the declared structural weight 1/N, where N is the number of complete feasible vectors. This is an exact normalized count of possibilities, **not** a probability, inferred frequency, statistical prior, or weight attached to the hidden true labels. Multiplicity of latent worlds with identical observable vectors does not multiply weights. Different observable values (including legitimate control noise outcomes) can produce different vectors; results depend on the declared finite value domains and measurement menu, not on the true sampling distribution.

Each policy leaf represents all full profiles compatible with the readings along that route. It contributes its profile count to effect-resolution coverage only if the true effect support is uniquely determined by the entire admitted relation (all compatible worlds), not merely by the actual hidden outcome. The exposure and origin projections are counted independently. Any profile whose effect is still ambiguous even after the whole eligible vector lies outside the full-menu resolution ceiling and cannot be awarded exact resolution.

Primary objective maximizes the total number of structurally resolvable profiles for effect first, then exposure and origin. Secondary objective minimizes sums, over those same profiles, of remaining effect, exposure and origin alternatives. Finally minimize the total profile-path scalar readings. Divide any profile count/sum by N for normalized comparisons. Maximum read cost remains 1–2 actually acquired scalar observations. No actual future values are selected or invented by the planner.

Possible profiles partition exactly by each scalar measurement outcome. Profile counts, residual ambiguity sums, and accumulated read counts are additive across disjoint branches. Consequently full finite depth-two dynamic programming chooses lexicographically optimal child branches independently, then compares every eligible first action plus stopping; induction on remaining reads gives exact optimality of the declared objective. It never stops on a worst-case tie alone. For transparency, maximum ambiguity and maximum actual path reads are also reported.

## Matched policies and limitations
The same initial evidence, complete profile support, physical scalar menu and read cap feed all policies. Strong resolution-first greedy chooses the exact one-step additive objective and replans, continuing informative reads until the budget, complete singleton projection, or no informative action. Prior worst-case greedy chooses the exact immediate worst ambiguity with width tie-break and likewise replans. Actual held-world resolution and actual scalar costs are reported separately from structural possibility coverage; there is no guarantee that the structure is the actual probability distribution. Objective prioritization is explicitly effect-first, and may sacrifice some structural exposure/origin coverage.

Uses the unchanged original Genesis26 effect relation and Genesis28 physical read semantics. Independent calibrated reference c=g*e+noise (or g*d+noise) requires the explicit nonexposed/no-spill/same-window/calibration declarations; unavailable references are withheld. The caller must independently substantiate those conditions and distinct physically available sources in actual deployments. No direct effect/answer read, no speculative measurement.

Full-profile cap 20,000, combined work cap 5,000,000 (old finite solve 200,000 each), max two scalar observations and old menu/domain bounds. If any part cannot be fully enumerated, all matched policies are withheld. Bounds limit work/profile count rather than proving deployment-level memory or latency. Full-vector enumeration grows with menu and finite domain and is deliberately not promoted as unrestricted production routing.

## Disclosed mechanism tests
- A noisy independently calibrated reference with five possible full observation vectors resolves the exact effect in four of five structural profiles with one observation. Earlier exact minimax stopped because the fifth outcome retained worst-case ambiguity.
- An explicit finite two-resource/three-service model with overlap admits 34 full observable vectors and a full-menu effect-resolution ceiling of 26. Both greedy policies exactly resolve 4 profiles, whereas full depth-two optimization resolves 22 with the same structural read sum 68. This is a disclosed structural counterexample to one-step selection, not an independently measured real-world accuracy claim. The effect-first objective changes structural exposure coverage from 23 to 20.
- Five new methods passed, also checking duplicate latent multiplicity, unavailable reference behavior and profile-bound incompleteness.

No new authentic enterprise deployment or historical DeathStar field score is asserted.

## Independent matched results
W6 sealed 24 fresh observation-bank controls before candidate access (fixture SHA-256 `3eac3772e41a28e485d30aad04f7843daca0b694b3a4960a79f25ee78ee71d58`). All 24 completed; independently exhaustive full profile counts, complete-menu ceilings, policy objectives, every branch and actual truth paths agreed. Four panels contained invalid reference sources which were unavailable. No actual true signature was excluded. An initial independent harness tie-break omitted the documented width-before-name tie in resolution greedy; the evaluator corrected its comparator definition and preserved the original log, with candidate source/fixtures unchanged.

Total 1,580 distinct full observable profiles. Full-menu effect ceiling 1,055/1,580, exposure 1,464, origin 1,392. The remaining 525 effect profiles cannot be resolved even if every supplied physical measurement is obtained, under the specified model.

| Actual eligible outcome | No reads | Prior worst greedy | Resolution greedy | Full resolution-first |
|---|---:|---:|---:|---:|
| Exact effect | 7/24 | 12/24 | 14/24 | 14/24 |
| Exact exposure | 15/24 | 21/24 | 21/24 | 21/24 |
| Exact origin | 10/24 | 18/24 | 18/24 | 18/24 |
| Actual scalar reads | 0 | 40 | 38 | 31 |
| Actual reference reads | 0 | 8 | 9 | 9 |

| Structural metric, same 1,580 profiles | Prior worst greedy | Resolution greedy | Full resolution-first |
|---|---:|---:|---:|
| Effect exact profiles | 619 | 855 | 903 |
| Effect macro mean normalized coverage | 53.81% | 60.12% | 61.17% |
| Exposure exact profiles | 1,418 | 1,327 | 1,331 |
| Origin exact profiles | 1,064 | 961 | 917 |
| Residual effect alternatives (sum) | 3,206 | 3,042 | 3,474 |
| Profile-path reads sum | 3,049 | 3,002 | 2,879 |
| Worst effect alternatives (sum over cases) | 51 | 53 | 57 |

The candidate matches the strongest comparator's actual exact resolution with seven fewer actual measurements (31 versus 38), and improves structural effect coverage 855 to 903 (54.11% to 57.15% micro; 60.12% to 61.17% macro). It improves actual effect resolution compared with prior worst greedy by two cases at nine fewer readings. Compared to strongest resolution greedy, **there is no new actual exact-resolution gain**. The extra genuine measurements used by the planners improve actual outcomes over target-only, not passive accuracy. Its explicit effect-first priority loses some exact origin profile coverage and enlarges worst/residual effect ambiguity on unresolved profiles; no universal superiority. All policies use same available observations and at most two physical readings per bank, but actual costs can differ.

Full independent runtime approximately 2.82 CPU seconds on this controlled finite population, not a field latency claim. Receipt SHA-256 `a25a8c14b8d43dcdfc993a281ad945f6da9d40b67fc9d45068151f2d6d5dab0b`. Raw private observations and labels not distributed. Combined inherited/new resource research regression methods: 29 passed.

Independent canonical-name-only greedy tie variant was rerun on all 24 source-identical banks. Its actual 14/24 effects, 21 exposure, 18 origin, 38 reads and 9 references, as well as additive structural objective, are identical to the documented width-prioritized tie. The initial evaluator tie-definition mismatch and correction are kept in the private execution record; no production model changed and no outcome-based comparator selection was used.
