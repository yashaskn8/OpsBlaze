# TITAN GENESIS IV | Independent adjudication

**Decision** — Keep all analytical candidates offline. The largest reproducible gains are in synthetic two-root localization and bounded forecasting against the incumbent. Neither supports a new local default. The enterprise transfer failed. No readiness scores were assigned. G1–G6 and external qualification remain open.

[Study custody, execution and reproduction](CUSTODY.md) · [Collective audit](COLLECTIVE.md) · [Native qualification](QUALIFICATION.md)

## Multiple roots

The [prior replay](baseline_replay.json) reproduced 450 of 1,440 exactly. The [first fresh comparison](causal.json) used a different random graph and noise panel. Every synthetic condition had 80 graphs and three simultaneous interventions per graph. Separate controls used one null and two single changes per graph. The same graph, observations, counterfactual noise and proposed orientations went to every compatible method. No intervention name, root count or generating coefficients entered inference.

| Two-root exact, out of 240 per row | Sparse III, first panel | IV, first panel | Sparse III, second panel | IV uncorrected, second | IV corrected, second |
|---|---:|---:|---:|---:|---:|
| Linear | 112 | 127 | 116 | 142 | 137 |
| Heavy tails | 84 | 97 | 99 | 108 | 104 |
| Serial dependence | 14 | 58 | 8 | 58 | 57 |
| Nonlinear | 91 | 93 | 76 | 86 | 86 |
| Hidden driver | 91 | 98 | 92 | 113 | 111 |
| Uncertain orientation | 59 | 68 | 56 | 77 | 76 |
| Total | 451 | 541 | 447 | 584 | 571 |

The first improvement of **6.25 percentage points** has a paired 95% interval of +4.31 to +8.19 points. Two-root micro F1 rose from .705 to .751. Gaussian likelihood got 365 exact. Robust maximum, earliest sustained crossing, dependency ranking, default and v4 name at most one leader. Their zero two-root exact scores follow from that constraint. The substantive comparisons are against set estimators. Native rankers receive a capped aligned metric panel without hypothetical graph inputs. Sparse and likelihood expose sets without full rankings, so their Top-1 is undefined. Propagation F1 for a control that emits no path represents an empty prediction, not evaluation of its separate path module.

[The candidate](../../../scripts/genesis4_causal.py) selects linear, delayed, curved or saturating normal mechanisms by penalized historical fit. It estimates serial dependence from residuals, whitens changes and compares location, amplitude and parent sensitivity over multiple subwindows. A sorted cumulative score finds the best additive explanation at every cardinality, charging for effect and subset complexity. Whole normal blocks calibrate the global search. Graph disagreement, near alternatives and correlated innovations remain visible. A short burst, cancellation and a gain change can produce similar marginal shifts. A call edge alone cannot resolve those cases.

A regression case exposed a saturating child whose parent moved outside reference support. The first model called the child a second cause. A shared coefficient-error term for projected contrasts reduced its score but did not resolve the attribution. The correction also preserves alternatives when the typical parent is outside its fitted range. The QR-based correction approximates predictive uncertainty, especially with autocorrelation, clipping and model selection. It is not calibrated confidence.

**The [fresh recheck](causal_recheck.json) rejects unconditional superiority.** Corrected recovery reached 39.65% versus 31.04% for sparse, with a paired difference of +6.67 to +10.56 points. It lost 13 exact cases versus the original IV algorithm on that same panel, with an interval of −1.67 to −0.14 points. The 60% stretch goal was missed. Null cases with an attribution fell to 9/480 from 11 for uncorrected IV and 29 for sparse. Single-root exact fell to 455/960 from 528 for sparse. Corrected single-root Top-1 was .794, showing the cost of selecting a set from a ranking.

* On simultaneous changes, precision was .952, recall .621, micro F1 .752 and all-root recovery .434. An extra attribution occurred in 81 cases. The model flagged 232 cases with ambiguous nodes.
* Only 48.4% of 595 sets marked complete were exact. This flag expresses internal consistency and is unsafe as a trust signal. The model returned both explanations on 79/80 indistinguishable common-shift controls and none of 80 independent controls. These deliberately strong controls are a narrow ambiguity check.
* Node F1 was .220 and edge F1 .173. The judge compares the counterfactual null to the intervened block, removes roots from the affected nodes and counts generating edges from changed sources into those nodes. This evaluates transmitted changes in the simulator. It cannot validate a real path.
* CPU was 52.67 s versus 13.70 s for sparse over 2,880 calls. Median latency was 17.19 vs 4.50 ms. Traced allocation peaks on the probe were 360,468 vs 292,628 bytes.

The model helps most when time dependence obscures a real change. Weak single-root selection, unsupported extrapolation and incomplete propagation prevent promotion. [BARO](https://github.com/phamquiluan/baro) informed robust change localization. [Intervention recognition](https://arxiv.org/abs/2206.05871) motivated conditional mechanism changes. [Propagation-aware evaluation](https://operationspai.github.io/revisiting-rca-evaluation/) motivated separate set and path scoring.

## Collective and operational transfer

The [information-loss audit](COLLECTIVE.md) traces all 19 roles. On OpenStack, continuous evidence caught 19/20 injected windows at zero false referrals. The algebraically matched single model, pooled model and mean also caught 19 with zero false referrals. The matched calculation differed by at most floating-point roundoff. There is no demonstrated multi-role advantage.

The [21-case transfer](transfer.json) covered seven each from three [OPS-Lite](https://huggingface.co/datasets/anon-ops/ops-lite) systems. The frozen collective triggered on 16 injections and 19 normal windows. Its AP fell to .724, behind max-family .929. Log volume and observed span rates differ sharply between systems. Unverified latency units and missing byte measurements stayed absent.

The operational root adapter tested transfer using observed span counts without publisher edges. The true service or alias appeared among inputs in 19/21. One case had no usable varying channels. All 21 count. Corrected IV ranked five first, named sets on four cases and got zero exact. The default got one exact and v4 zero. The ten six-second decisions use disjoint normal calibration data and a modal set, with reciprocal rank aggregation for ordered methods. The study tests this particular projection and pooling rule. A failed span-count proxy cannot establish a lower bound for multimodal diagnosis.

A [second operational test](peer.json) on 24 other captures compared within-service duration percentiles, span share and observed counts. The hypothesis was that conditioning on overall traffic would remove shared load shifts. Two-sided rank tests compare ten calibration blocks to ten observed blocks with within-family Bonferroni and across-service Holm correction. Serial dependence prevents a formal false-positive guarantee. Constant ranks give no evidence. No span means missing duration. Conditional share plus duration attained root F1 .149 but zero exact, six first-ranked hits, 18/24 incident referrals and four false referrals. The simple maximum across all views did better at detection with AP .966, 21/24 referrals and two false referrals, yet still had zero exact. Count alone gave one exact. No positive enterprise transfer claim follows. Both cohorts contain single required services. Banking, Telecom and fresh operational multi-root transfer remain unqualified.

## Anomaly discrimination

[Full panel](anomaly.json) · [Paired checks](paired.json). Normal history selects one or two levels from a principal projection. Shrunk conditional residuals and serial innovations separate unusual relationships from marginal extremes. An eight-sample history measures persistence without updating the baseline on a suspected fault. Calibration scales the score heads. Entry, confirmation and release are distinct from the raw score. [mTSBench](https://github.com/PLAN-Lab/mTSBench), [TSB-AD](https://thedatumorg.github.io/TSB-AD/), [ECOD](https://arxiv.org/abs/2201.00382) and BARO informed the controls and separation of ranking from alerts.

| OpenStack, 40 captures | AP | Mean case VUS-PR | Point F1 | Strict event F1 | Hits / misses | False starts / duplicates | FPR | Median hit delay |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| IV | .405 | .471 | .070 | .258 | 8 / 32 | 9 / 5 | .229% | 15.5 s |
| Signed Root | .343 | .426 | .036 | .360 | 18 / 22 | 39 / 3 | 1.563% | 21 s |
| Marginal | .382 | .479 | .035 | .333 | 13 / 27 | 23 / 2 | .917% | 14 s |
| Multivariate quad | .370 | .460 | .045 | .376 | 19 / 21 | 37 / 5 | 1.292% | 25 s |

Each incident needs a new alert start inside its minute. F1 is twice captured incidents divided by incidents plus all alert starts. No point adjustment or carry across captures. VUS-PR uses the local TSB-AD implementation at window 20 with 250 thresholds per trace. The early-half F1 was .143 versus .353 late. The AP difference versus Signed Root had a paired 95% interval of +.012 to +.123. Against marginal it spanned −.032 to +.081. The candidate shared four hits with multivariate quad, with delays 25.5 vs 27.5 s on those hits. Its 5.12 ms median beat quad at 38.47 ms but lost to Signed Root at 1.10 ms. Peak traced bytes were 847,044 vs 280,854 for Signed Root.

**Reject.** The lower false start burden came with poor recall. Signed Root compresses amplitude and lacks the new regime and conditional decomposition. Neither this comparison nor the previously graded power data isolates the cause of its physical transfer loss. No new physical validation was established. These capture-phase labels indicate intervention timing and can include silent, delayed or transient effects.

## Forecasting

[Network](network.json) · [Electricity](demand.json). Each request starts from exactly 500 nonnegative hourly observations. A vectorized direct ridge path supplies one expert. Analogue continuations, recent level and weekly experts compete on rolling normalized losses. Training at each origin uses only matured targets for that horizon. Signed historical errors use a bounded scale adjustment for dispersion. These are empirical intervals. [Delayed online calibration](https://proceedings.mlr.press/v230/hallberg-szabadvary24a.html), [quantile ensembles under shift](https://www.sciencedirect.com/science/article/pii/S0306261925015429) and [open-source conformal forecasting](https://github.com/Nixtla/conformalforecast) informed the review of history and uncertainty.

| Data and method | MAE | 90% interval score | Coverage | Median / p95 ms |
|---|---:|---:|---:|---:|
| Network, incumbent | 11.688 | 68.128 | .910 | 14.02 / 32.11 |
| Network, bounded III | 9.772 | 57.609 | .938 | 5.65 / 7.58 |
| Network, adaptive | 8.710 | 54.127 | .920 | 215.20 / 280.13 |
| Network, IV | 8.812 | 51.814 | .924 | 8.54 / 12.33 |
| Demand, incumbent | .3150 | 2.0512 | .830 | 23.51 / 28.87 |
| Demand, bounded III | .1419 | .8035 | .896 | 5.81 / 9.06 |
| Demand, adaptive | .1378 | .8394 | .906 | 220.48 / 296.29 |
| Demand, IV | .1355 | .8107 | .896 | 8.70 / 12.57 |

Network values use decimal GB here and bytes in the receipt. Demand uses archive units. Each dataset has 96 origins and 288 targets per method. The mean absolute first difference on the first available 500 observations fixes the MASE scale. The 90% interval score is width plus 20 times the distance outside. The reports preserve RMSE, width, MASE, worst horizon, first request, CPU, peak allocations, the upper quartile of trailing level shifts and per-horizon metrics.

IV improved both losses versus the incumbent across both datasets. The paired 95% network MAE change versus adaptive was −.327 to +.536 GB. Demand interval score was slightly worse than bounded III. Every horizon passed the coverage screen. Network peak traced allocations were 801,286 bytes versus 51,820 for the incumbent. First request timing includes cold model state in an imported process. No process startup or server concurrency claim follows. **Research-only.** Joint superiority failed. No forecast history, tenant state or runtime defaults changed.
