# Why hidden common causes broke the lag model

**Reject automatic link deletion.** In 400 new simulated systems it made 61 more graphs exactly right, yet discarded 213 genuine lagged links to remove 195 false ones. Across 1,840 true links, precision rose from 82.93% to 89.92%, recall fell from 99.29% to 87.72% and micro F1 fell from 90.38% to 88.80%. The exact score rewards fixing the last error in a graph and charges nothing extra for more errors in an already broken graph.

## What was measured

The [innovation experiment](innovation.json) scores the entire set of **visible source, visible destination, delay** triples. One extra, omitted or mistimed triple fails a system. Self-memory and links incident to an unobserved driver are outside the target. The 8/64 refers to graph recovery in synthetic time series. It does not measure incident root localization or discovery of hidden identities. This is an offline experiment.

[Replay](hidden.json) verified the input fingerprint across the original 384 systems. [Paired scoring](hidden_guard.json) compared the unmodified estimator to the result of withholding every disputed link. [Forensics](redteam.json) reproduced both input and prediction hashes before attributing errors. All losses are charged. The five 80-system panels were new when the diagnostic was scored. The follow-up interventions and error analysis used those now-exposed systems and are exploratory. Intervals are percentile intervals from 4,000 paired system resamples, conditional on each generator.

| Panel | Exact before → after | Fixed / broken systems | Extra triples | Missing triples | Micro F1 | 95% interval for exact change, pp |
|---|---:|---:|---:|---:|---:|---:|
| Historical hidden, 64 | 8 → 38 | 30 / 0 | 85 → 34 | 0 → 1 | 90.04 → 95.63% | +34.38 to +59.38 |
| Direct only, 80 | 80 → 80 | 0 / 0 | 0 → 0 | 0 → 0 | 100 → 100% | 0 to 0 |
| Shared only, 80 | 10 → 61 | 52 / 1 | 99 → 21 | 0 → 3 | 86.60 → 96.35% | +52.5 to +75 |
| Direct and shared, 80 | 27 → 11 | 0 / 16 | 69 → 48 | 6 → 43 | 91.31 → 88.70% | −28.75 to −11.25 |
| Shared, equal persistence, 80 | 12 → 49 | 38 / 1 | 72 → 32 | 0 → 2 | 89.89 → 94.93% | +35 to +57.5 |
| Filtered sensor, 80 | 11 → 0 | 0 / 11 | 136 → 80 | 7 → 178 | 84.61 → 63.25% | −21.25 to −6.25 |

The historical panel has 384 true triples. New panels respectively have 400, 320, 400, 320 and 400. Micro F1 is twice the count of correct triples divided by the sum of predicted and true counts. On all 464 systems the base fit used 5.08 CPU seconds and the dispute test added 1.27 seconds on this Windows host.

## Failure chain

1. **A delayed shared signal looks directional.** Suppose H reaches A after a ticks and B after b ticks, with b greater than a. A at t−(b−a) and B at t contain the same H at t−b. The [estimator](../../../scripts/genesis18_innovation.py) screens up to 12 lagged columns per response, then compares persistence in the response with persistence in the disturbance. Neither model represents the omitted common input. Prediction can improve when a false A → B term stands in for H.
2. **The diagnostic tests an equation.** [challenge_edges](../../../scripts/genesis18_hidden_guard.py) regresses the outcome and probes on the selected parents, then checks residual cross-products with neighboring lags and proposed upstream inputs. Bartlett weighting adjusts for serial covariance. It cannot correct omitted variables. A rejection challenges every selected lag for a source and destination. The post-selection statistic is uncalibrated. Treating rejection as evidence of no direct path is the central error.
3. **The separate optional graph solver can agree for the wrong reason.** [Topology inference](../../../backend/investigator/topology_inference.py) protects lagged dependencies during pruning and uses their orientations when enumerating graphs. The [latent estimator](../../../backend/investigator/temporal_latent.py) looks for groups of at least three and skips adjacent pairs in its residual pair check. Its same-time check can miss delayed dependence. Both discovery modes selected a false sibling pair in 59/64 systems, 47 as lagged. In all 59 every generated alternative retained the pair in some direction. Neither mode flagged it as a pair or grouped the two children together in any of the 64. This probe evaluated graph hypotheses only. Agreement across orientations is conditional on the skeleton. It cannot establish that the skeleton is correct.

## What caused each result

**Historical 8 → 38.** All 384 genuine triples were already found. Of 85 extras, 76 joined children of the hidden input, 51 exactly at the difference of the two delays. The remaining nine were four extra lags on real pairs, three reverse paths and two other links. Sibling errors occurred in 55 of 56 failed systems. Revealing H gave 60/64, shuffling that same channel gave 8/64, and cutting either hidden pathway separately gave 61/64 or 58/64 at fixed innovations. These are separate information and simulator controls.

The diagnostic removed 50 false sibling triples and one reverse path. Of 34 extras left, 26 still joined siblings. Of the 26 remaining failed systems, 25 had extra links only and one had a missing link only. When the earlier child had its own observed input, recovery rose from 2/32 to 24/32. Without that input it went from 0/21 to 5/21. Equal delays scored 6/11 then 9/11. Those splits are descriptive.

**Shared only 10 → 61.** Of 78 extras removed, 73 were on the challenged sibling direction. Using just upstream probes scored 52/80 and just neighboring lags scored 28/80. Removing the independent input to the earlier child in the simulator cut the combined result to 25/80. Cutting a hidden pathway raised the baseline to 74/80. With equal persistence the corresponding diagnostic collapsed from 49/80 to 0/80 when the independent input was removed. That input provides a useful contrast under these assumptions. An inferred parent in real telemetry has no guaranteed independence.

**Mixed 27 → 11.** The baseline missed the direct link five times when the two effects opposed one another and zero times when they reinforced. Cancellation explains those five misses. It cannot explain the diagnostic's new losses. It erased 18 real direct links in each sign group and one real output link. All 40 surviving upstream shortcuts out of 48 extras landed exactly at the two-hop delay. Conditioning on A, which is driven by both an observed input and H, can make its observed input predictive of B even after the direct term is fitted.

Holding the innovations and remaining coefficients fixed, removing the direct path changed 27 → 11 into 7 → 61. Removing the shared paths gave 80 → 76. Moving the direct delay off the shared alignment gave 37 → 2. **Even supplying the true visible graph to the diagnostic**, it rejected a real link in 66/80 mixed systems, versus 4/80 after removing the shared paths and 0/80 on the separate direct-only panel. Graph selection errors alone cannot explain the failure.

**Persistence 11 → 0.** The original downstream-memory generator filtered a recorded service after computing its children. This models a filtered sensor. Without filtering the same cases scored 79 → 79. Moving persistence before the children to represent actual service state gave 43 → 0. With white disturbances the persistent service gave 79 → 0. The diagnostic omitted the response's own history even when the baseline allowed it. With true visible parents supplied, it challenged 156 of 160 genuine incoming links for the persistent service. Subtracting the known simulated memory term in that equation reduced this to zero. This control uses privileged knowledge and supplies no deployable coefficient.

## Limits and disposition

A Gaussian counterexample has X = 0.8 H + 0.6 E and next-step Y = 0.6 H + 0.8 F for independent standard normal inputs. The same joint observations admit a direct model with coefficient 0.48 and independent Gaussian residual of variance 1−0.48². The [paired construction](hidden_guard.json) agreed to 4.45 × 10⁻¹⁶. A unit intervention on X changes the next Y by zero in the first model and 0.48 in the second. No observational decision rule can always identify which model produced these measurements. See [Gerhardus and Runge on latent time-series discovery](https://arxiv.org/abs/2007.01884) for related work.

In a separate [96-system control](hidden.json), 48 systems also had a direct link between children. Hidden and shuffled inputs each scored 11/96. Giving the estimator a synchronized measurement of H with added noise at 100%, 50% and 20% of its standard deviation scored 32, 81 and 96 respectively. Perfect measurement scored 96. This is extra evidence in a specific simulator. It cannot justify a same-input accuracy claim.

Keep direct-only, shared-only and mixed explanations open when disputed. Check response memory and upstream timing first. Before removing a supported link, seek independent path evidence or a measured common driver and test whether the direct effect remains after adjustment. Missing corroboration leaves the link unresolved. Neither a dispute nor agreement among graphs authorizes action. No diagnostic deletion enters OpsBlaze runtime.

## Reproduce

From the repository root with the local scientific environment and one BLAS thread, the following commands regenerate the synthetic releases. Seeds are in the [innovation](innovation_protocol.json), [measurement](hidden_protocol.json) and [dispute](hidden_guard_protocol.json) protocols. Timing fields vary. The last command checks the saved replay identities. Oracle graph and latent-state access occur only in explicitly labeled controls.

```powershell
.venv\Scripts\python.exe -m scripts.genesis18_innovation
.venv\Scripts\python.exe -m scripts.genesis18_hidden
.venv\Scripts\python.exe -m scripts.genesis18_hidden_guard
.venv\Scripts\python.exe -m scripts.genesis18_redteam
```
