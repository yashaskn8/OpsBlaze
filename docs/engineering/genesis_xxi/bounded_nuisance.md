# Red team: when matched restoration and extra sensors are not trustworthy

These are separately simulated, explicitly conditional local-effect and resource-support models. They neither authorize collection nor prove that any operator supplied authentic provenance. Runtime and historical metrics are unchanged.

## Correlated nuisance versus independent intervals

A restoration/sham ID match cannot establish that hidden causes remained fixed. Consider a sham that measures a common factor \(h_b\), but the corresponding restoration experiences a different common factor \(g_b\). For site \(s\) and block \(b\), the supplied difference is modeled as

`d[s,b] = theta[s] + a[s]*g[b] + e[s,b]`

`sham[s,b] = a[s]*h[b] + v[s,b]`.

The signed integer loadings are independently supplied. The common factors are bounded integers; their mismatch is separately bounded. Independent measurement error and any per-site cointervention must fit explicit residual bounds. Effects are persistent across blocks and must be zero or separated from zero by the independently specified effect floor. This finite model does not establish arbitrary causal claims about real applications.

The joint solver obtains the exact integer sham-compatible common-factor interval, branches on each admissible restoration factor, retains **joint** boxes of compatible site effects, rejects boxes disjoint from the allowed effect domains, and intersects each box with successive blocks. It never treats two sites' common-factor uncertainty as independent. Completed projection returns a forced/possible/absent effect partition; unknown metadata, inconsistent constraints, reused/mixed-scope IDs, incomplete panels or work-limit exhaustion withhold complete results. The ablation forgets shared-factor coupling, replacing each block's joint boxes by a site-wise interval hull. The resulting superset is safer than a guessed point but less informative.

| Controlled arm (96 trials each) | Prior estimator: correct complete | Site-wise conservative hull | Exact coupled search |
|---|---:|---:|---:|
| Matched, no drift mismatch | 96/96 | 96/96 | 96/96 |
| Bounded matched-sham mismatch | 0/96 | 84/96 | 90/96 |
| Same mismatch plus bounded local cointervention | 0/96 | 63/96 | 85/96 |

The last two arms gain 28 complete correct results over the conservative envelope, with identical observations and declared bounds. The old estimator abstained on all 192 changed-design controls because it assumed matched unchanged nuisance. There were zero incorrect complete results and no truth-containment failures on these 288 in-model trials. Each pair panel contains 12 target and 12 sham paired differences; no live restore actions occur.

**Adversarial limit:** in a separate 96-case arm, one hidden unbounded cointervention canceled or invented a local shift, while shams remained plausible. With bounds honestly unverified, all 96 were withheld. When the very same false model was attested as grounded, **92 wrong complete support sets** were emitted. This is deliberately retained failure evidence. The pure solver cannot tell whether an externally supplied exclusion restriction, calibration envelope, identity or epoch is genuine. A perfect match to model equations is not proof of source fidelity; these results cannot support autonomous production certification. Do not treat the `grounded` Boolean as a security boundary.

## Extra path sensors and silent drift

The previous route planner assumes one common drift over the acquisition interval. Even genuinely available extra paths cannot fix incorrect calibration. In 192 separate synthetic five-read panels, the unknown per-read deviation varied by up to two ticks, in addition to bounded observation noise. Unchanged history inversion incorrectly excluded the true resource support in 158 panels, and produced 12 wrong unique diagnoses. The new route guard expands each already-noise-adjusted interval by the grounded deviation bound. For a reference observation independently establishing the deviation interval `[a,z]`, the corrected measurement band is `[lower-z, upper-a]`. Missing or ungrounded bounds prevent inference; reused read IDs and mixed scope/epoch are rejected.

| Drift stress (192 cases) | Correct unique | Wrong unique | Truth excluded | Inconsistent |
|---|---:|---:|---:|---:|
| Unmodified common-drift assumption | 6 | 12 | 158 | 122 |
| Widen all read intervals | 5 | 0 | 0 | 0 |
| Widen using independent same-scope reference intervals | 13 | 0 | 0 | 0 |

The reference arm uses 960 additional calibrated reference readings, not a free improvement or a replication of the historical two-read planner. Applications without trusted reference measurements must retain wider uncertainty or abstain. The physical path allowlist and budget belong to the caller; a numeric solver cannot authenticate permission, material availability or measurement provenance.

The supporting unit suite includes 180 independently exhaustive finite-world oracle examples and explicit identity, scope, bounds, unknown model, stale epoch, incomplete-panel and work-limit checks. Development simulations use fixed seeds 210231 and 210232. No held-out external customer, natural incident or original passive population result is claimed.

Reproduce offline: `python -m scripts.genesis21_nuisance_lab` and `python -m unittest discover -s tests -p test_genesis21_nuisance.py -v`.
