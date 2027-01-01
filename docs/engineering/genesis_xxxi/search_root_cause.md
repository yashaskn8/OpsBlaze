# Exact orientation and expanded enumeration: rejected as causal-coverage upgrades

Baseline `5f15f9d40388d4c90270795a0d840274632ea085`. The historical 69/576 supported result cannot be reproduced exactly without the original private seed. New runs use seed 987316 on the previously published Genesis XVIII synthetic generator, 64 systems × six arms (eight systems per family). They are same-generator development diagnostics, not hidden or authentic field cases.

Two offline ablations were executed against the same input arrays and unchanged partial-identification gates:

1. An exact subset dynamic program over topological prefixes (at most 14 vertices), minimizing the existing decomposable graph score. Adding a vertex determines all earlier adjacent parents; fixed directions must agree and new unshielded colliders are inadmissible. The optimizer's exact objective matched exhaustive orientation enumeration on 180 small randomized controls. The original candidate-list cap and completeness veto remain unchanged.
2. Increase the orientation enumeration cap from 8 to 256 and visit cap from 512 to 65,536. All fit/score failures, class-coverage checks, confounders and ambiguity vetoes remain in force. No new observations supplied.

| Same-generator diagnostic | Current | Exact point optimizer | Expanded family |
|---|---:|---:|---:|
| Exact shifted-site sets | 303/384 | 303/384 | 303/384 |
| Correct supported decisions | 36/384 | 36/384 | 36/384 |
| Wrong supported decisions | 0 | 0 | 0 |
| Truncated graph searches | 126 | 126 | 90 |
| Candidate graph evaluations (including primary) | 1,662 | not measured | 1,728 |
| False / missed shifted sites | 100 / 13 | 100 / 13 | 100 / 13 |

The two ablations are rejected: neither delivered even one extra correct supported result. This is evidence against the hypothesis that the graph-search cap or suboptimal point score alone is the dominant limitation on these inputs. It does not prove every remaining case is fundamentally unidentifiable, and it does not change the historical 69/576 score. A graph-equivalence family or latent-confounded explanation can survive exhaustive search; additional independently justified identifying information or mechanism restrictions are necessary in such cases. The exact optimizer and expanded-cap experimental copies were retained outside production; no runtime safety gates or behavior were changed.
