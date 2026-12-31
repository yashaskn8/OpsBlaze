# Genesis XIII qualification

The strongest result was ranking a root from **later incidents in the same deployment**. Preserving individual sensor identities and peer-relative changes improved both Banking and Telecom over a supervised model that collapsed measurements into broad resource families. Transfer to other environments and short-horizon warnings remain open.

[Genesis XII baseline](https://github.com/yashaskn8/OpsBlaze/commit/66f0e56f80325d8f1c24b9430c8cdf3b7e62d3c8) · [Protocol and seed commitments](design.json) · [Worker handoffs](workers.json) · [Verification](verification.json) · [Reproduction](reproduce.md)

All opened populations are **EXPOSED_REGRESSION_ONLY** for future work. Development, calibration and scoring shared one Windows account. The coordinator controlled the new sampling seeds and independently checked scores. This provides procedural separation only. The enterprise extension and later forecasting experiment followed the first negative results. They are additional exploratory comparisons. No external qualification is claimed.

## OpenRCA enterprise incidents

[Acquisition and first candidates](enterprise.md) · [Original pilot](enterprise_pilot.json) · [Cross-domain results](enterprise_openrca.json) · [Chronological results](longitudinal.json) · [Component and visibility controls](identity.json)

The first graph candidate regressed to 9/43 against 16/43 Banking and 3/16 against 4/16 Telecom. Training on the opposite domain yielded 6/43 and 1/16. Sampled traces supported contrasts in only 4/43 and 9/16. The historical metrics replay matched the published JSON exactly. There was no credible reason to trust more graph propagation under such sparse coverage.

The follow-up used all remaining incident days on the pinned mirror. Training used the first five days in each domain, comprising 80 and 22 labeled incidents. The subsequent four Banking and six Telecom days contributed 56 and 29 incidents. No later labels were available to the rankers. Training excludes incidents lacking a usable positive and negative example. Every evaluation incident counts, including one Banking incident with no candidates. An initial empty-window error stopped the run before reporting. Empty candidate lists now score as misses across methods.

| Held-out application dates | Training or method | Top 1 | Top 3 | Top 5 | MRR |
|---|---|---:|---:|---:|---:|
| Banking | Peer shift | 20/56 | 31 | 37 | .513 |
| Banking | Local resource families | 40/56 | 52 | 54 | .817 |
| Banking | Local sensor contrasts | **50/56** | 54 | 54 | .932 |
| Telecom | Peak z-score | 6/29 | 11 | 19 | .384 |
| Telecom | Local resource families | 14/29 | 21 | 24 | .642 |
| Telecom | Local sensor contrasts | **17/29** | 23 | 27 | .732 |

Both learned comparators use the same Extra Trees fit, equal positive and negative incident weight, candidate roster, pre-onset 30 minutes and following 10 minutes. The new model retains signed minima, maxima, median changes, prefix excursions, occupancy and channel presence. Each KPI is compared with the median across simultaneous sensors of that type. Only development channels enter the dictionary. Service identity is a grouping key. No domain-specific answer, description or identifier is a model feature. End-to-end process CPU was 50.4 s and 24.8 s respectively, including parsing, training and all rankings.

The independent audit reproduced both prediction hashes. Relative to the local family model the sensor model recovered 10 and 3 cases, with zero losses. Descriptive 95% bootstrap intervals for equal-day gains were +10.3 to +26.1 and +2.4 to +32.9 percentage points. Four and six dates are very few clusters. Only one incident per domain had a previously unseen root component. Every reason category appeared during training. Sensor presence alone scored 1/56 and 3/29. In a four-fold challenge each candidate was scored by a model that excluded its component group from training rows and root labels. Relative features still used peers and rankings were combined by ordinal position. Top 1 fell to 47/56 and 14/29. These controls support within-deployment learning and leave unfamiliar architectures unqualified, especially for Telecom.

## RCAEval application transfer

[Metric ranking](transfer.json) · [Multimodal comparisons](enterprise_re3.json)

The coordinator trained on RE1 cases from the other two applications for each test application. No RE3 label entered training. The feature model compares both dominant and secondary shifts with simultaneous peer KPIs and the strongest local evidence. It includes Student-t likelihood, persistence, early deviation and sign consistency. The four-maxima learned ablation scored 326/375 and 35/90.

| Set | Comparator | Top 1 | Top 3 | Top 5 | MRR |
|---|---|---:|---:|---:|---:|
| RE1 | XI Student-t | 329/375 | 363 | 371 | .922 |
| RE1 | Relative shifts | **346/375** | 367 | 373 | .953 |
| RE3 | X sustained shift | 47/90 | 77 | 85 | .695 |
| RE3 | Multimodal graph | 50/90 | 78 | 84 | .717 |
| RE3 | Relative shifts | **63/90** | 83 | 88 | .824 |

RE1 gains were +6 Online Boutique, +1 Sock Shop and +10 Train Ticket. All four historical baseline Top-1 totals matched the scalar grader per environment. Relative shifts recovered 29 cases and lost 12 against XI. On RE3 the same model reached 22, 23 and 18 of 30 respectively. Online Boutique trailed the peer method at 27/30. Three applications cannot establish population-wide superiority. Projection of RE1 used about 245 CPU seconds. The recorded per-domain fit and scoring costs exclude feature extraction. RE3 and OpenRCA only support singleton labels. No real-world multi-root accuracy is inferred.

## Causal trust and acquisition

[Historical errors and competing evidence](scm.md) · [Fresh paired controls](causal.json) · [Input commitments](causal_freeze.json) · [Planner](acquisition.json)

The new opt-in solver separates shifted mechanisms from evidence for independent origin. It uses comparable Student-t likelihoods across candidate parent models, autoregressive whitening, variance within and between hypotheses, joint block calibration, and a shared-factor diagnostic. The rooting question differs from localizing a changed distribution, as in [CIRCA](https://arxiv.org/abs/2206.05871). A constant unobserved driver with appropriate loadings produces exactly the same measurements as simultaneous local shifts. More passive observations cannot resolve this particular equivalence.

On 168 new random systems with six correlated arms each, exact **shift localization** improved from 849 to 901 of 1,008. System-resampled 95% gain was +2.48 to +7.94 points. Precision rose from .903 to .912, recall from .976 to .998 and F1 from .938 to .953. Serial heavy tails improved from 120 to 140 of 144, weak shifts from 128 to 142 and extreme shifts from 128 to 136. Missing edges remained weak at 68/144. Historical weak dual localization regressed by three cases. Cached XII scoring used 2.86 CPU seconds versus 7.39 for the candidate, excluding shared fitting and cache construction.

| Causal conclusion | Correct / 672 independent or null | Covered | Correct among covered | Multi-root correct / 336 | Shared cases with independent claims / 336 |
|---|---:|---:|---:|---:|---:|
| XII observation only | 576 | 649 | 88.75% | 268 | 265 |
| XIII observation only | 312 | 318 | 98.11% | 0 | 0 |
| Median reversal with extra observations | 520 | 533 | 97.56% | 208 | 0 |
| XIII with extra observations | 550 | 556 | 98.92% | 238 | 0 |

The two follow-up methods received the same 1,681 simulated blocks selected from tentative estimates. They assume a verified restoration of one exogenous mechanism at a time. The candidate cost 12.45 CPU seconds with follow-up. It made zero unsupported simultaneous claims here, while still attributing one shared case to a single node. Observation-only withholding sacrifices substantial coverage. On the historical restoration comparison the simpler consistency check recovered 31/32 independent pairs against 26/32. The evidence does not support replacing the default certification rule. No real restoration was requested or performed.

The new finite Bellman comparison conditions on the precise subset resolved by a probe and renormalizes exclusive alternatives on misses. Four calls and nine units apply to all policies. Across 448 cases the fixed policy got 229, XII 285 and joint planning 285. An ex post enumeration found 395 feasible under the specified health-plus-topology policy. Both adaptive methods left 110 avoidable misses. Repeated mechanisms improved 52 to 59 of 64 but misleading hints regressed 12 to 6. The joint policy used 2,613 units against 2,591. Rejected for promotion.

## Prediction and confidence

[Forecast definitions and failed W2 variants](predict.md) · [W3](predict.json) · [Independent audit](ledger.json) · [W4](future.json) · [Shift calibration](calibration.json)

The [RIPE Atlas archive](https://atlas.ripe.net/docs/apis/rest-api-manual/measurements/results-and-latest/) supplied measurement 1001. W3 used 48 probes disjoint from W1/W2, December 8–16, 2025 UTC. W4 used the same 48 probes on December 22–30. Both include two warm-up days. Sampling uses observations before W3 and never filters on incident outcomes. Missing bins break an alert. The budget is shared over observed probe-days. Results concern measured packet loss, with no allowance for ingestion delay. An onset in the next five-minute bin provides less than five minutes of actual warning.

| W3 at one false alert per probe-day | XII loss | XII ping | Trailing | Renewal | Hazard | Regime |
|---|---:|---:|---:|---:|---:|---:|
| 5 minutes | 8 | 6 | 8 | 10 | **17** | 7 |
| 15 minutes | 22 | **28** | 20 | 25 | 27 | 23 |
| 30 minutes | 42 | 39 | 51 | 51 | 53 | **54** |
| 60 minutes | 57 | 60 | 62 | 72 | 69 | **73** |

Every column uses all 198 onsets. A second grader reconstructed alert intervals, refunds, misses and first-loss times, and checked average precision and Brier scores independently across 24 score arrays and 72 alert ledgers. At five minutes the candidate had 327 false alerts, 181 misses, 4.94% precision and mean matched lead of 72 seconds. Hits were confined to three probes. Its gain against loss-only had a paired site interval of −1.34 to +10.30 points. Average precision was .0436 versus .0441 for renewal. All budget curves, including 0.1 and 5, are in the receipt. W3 scoring took 29.3 wall seconds.

An extra pooled nonlinear hazard fit on W1/W2 counted observed transitions, outages and short-term latency excursions separately. W3 supplied calibration for all models in this new comparison. The later W4 test had 125 onsets. At the same budget, pooled caught 6, hazard 7, recurrence 8 and XII ping 7. Pooled average precision was .0130 against .0264 for recurrence. The new experiment used 22.8 CPU seconds. Reject default promotion.

For calibration, each of 24 systems per synthetic family provided 1,000 source labels, 200 verified target labels, a 25-row verification gap and 2,000 scored targets. Hierarchical logistic recalibration uses a Gaussian prior centered on source coefficients, Laplace covariance and a logistic-normal approximation. Mean ten-bin ECE improved from .0339 to .0319 over target Platt on intercept changes. Under covariate shift it regressed against retaining the source fit (.0320 versus .0246). Nonlinear conditional drift remained at .1332. The [label shift assumption](https://arxiv.org/abs/1802.03916) does not identify arbitrary concept shift. The existing prior correction is unchanged.

## Integration and remaining blockers

The direct Python solver accepts explicit partial identification and previously authorized observations. Its default stays unchanged. The Bayesian investigator now validates nonnegative integer budgets and positive integer prices before the first observation, and snapshots prices for consistent accounting. A zero budget is valid. An empty response is still charged. No new default model, live route, operator action, external service or persistent tenant state was enabled. The optional enrichment helper remains off by default. No call site automatically enables the new solver. The other experiments are offline only.

Windows qualification accounted for 4,589 distinct tests across the initial run and incremental cases. **4,583 passed, four failed and two POSIX checks were skipped.** The same four failures reproduced against unchanged XII backend and historical grader files. One expects configuration ahead of resource checks. Three reject the current forecasting file against an older frozen source digest. Neither the expected order nor the pin was weakened. The frontend build, 72 Node tests, packaged accessibility, dependency checks, architecture contracts, authorization matrix and static checks passed. [Recovery](recovery.json) passed 16/16 in a disposable local lab, with no duplicate or unauthorized execution. A loopback request handler logged an exception during the lab. The receipt records scenario outcomes, not an exception-free run.

The [IX preservation replay](preservation.json) retained 400/400 safe decisions, including 240/240 identifiable cases at 6.16 mean units under the original five-call, eight-unit policy. The separate Banking and Telecom synthetic controls each retained 320/320. The release gates G1–G6 remain open. Sparse authentic telemetry, limited independent application coverage, the four existing regression failures and external production qualification remain blockers. No workflow monitoring or scheduled automation was started.
