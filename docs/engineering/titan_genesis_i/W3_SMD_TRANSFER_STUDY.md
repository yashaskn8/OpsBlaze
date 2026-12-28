# Separate SMD transfer: adaptive reference and sequential incident evidence

Research source: `2338e8d5a915549c908ad709d277d3db14baad4a`, frozen before opening the separately admitted arrays. Prediction manifest SHA-256 `dfde618688055c54edb9a398d71a9881ea697571df397d14ec059eff0f3e954c`. Independent label custodian/adjudicator W2 score receipt SHA-256 `fb8e23c80eecd45dde05db101fea56ee0680ef575d3a45e586c73b8d1089e49a`. All four remaining eligible SMD machines from groups 2 and 3 at the pinned publisher revision used; group 1 exhausted by prior studies, hence not represented. 109,824 held observations, 30 truth episodes. This is a different population from the earlier three-machine rejection; do not compare unpaired scores between waves.

Earlier failure used as exposed-development motivation: static covariance under distribution shift inflated s1 scores; s2 yielded fragmented alerts. The new representation uses a normal-fit conditional transform plus bounded, causally adaptive level/dispersion in feature space; a separate score arm uses decayed positive excess evidence. Both scored and compared with the five frozen previous arms. No held-data training, thresholds or method selection from withheld labels. Chronological normal-history fit/calibration split 2/3 and 1/3; alert strict greater-than q99. Normal-calibration operating points are matched nominally; actual held burdens differ. Oracle matched FPR/recall diagnostics in the adjudication are not deployable operating thresholds.

| Metric | Dual Huber | Prior conditional | Adaptive reference | Adaptive sequential |
|---|---:|---:|---:|---:|
| Macro point F1 | .1557 | .3409 | .2757 | .3762 |
| Pooled point F1 | .1161 | .2563 | .3836 | .4193 |
| Worst-machine point F1 | .0439 | .0441 | .0637 | .1244 |
| Macro AP | .4500 | .5456 | .2403 | .4219 |
| Range VUS-PR, macro, w20/t250 | .2545 | .4755 | .2314 | .3202 |
| Pooled FPR | .1703 | .1372 | .0360 | .0441 |
| Outside alert starts | 578 | 1,219 | 2,144 | 275 |
| Duplicate within-event starts | 7 | 50 | 208 | 17 |
| Strict event F1 | .0414 | .0258 | .0142 | .0776 |
| New-start event hits | 13/30 | 17/30 | 17/30 | 13/30 |
| Any-overlap hits | 19/30 | 24/30 | 20/30 | 17/30 |
| Median new-start delay, detected only (samples) | 4 | 3 | 3 | 18 |
| Time in alert | 17.72% | 15.71% | 5.03% | 6.21% |
| Fit/cal/test CPU total, untraced seconds | 3.167 | 4.460 | 14.480 | 17.235 |
| Max peak allocated bytes, traced deterministic repeat | 35,010,993 | 65,652,280 | 79,136,828 | 79,136,828 |

Adaptive sequential pooled TP/FP/TN/FN = 2,122 / 4,696 / 101,825 / 1,181, versus dual Huber 1,321 / 18,139 / 88,382 / 1,982. Paired four-machine empirical bootstrap macro F1 delta versus dual Huber +.2205 (95% [.0749,.3878]); versus prior conditional +.0353 (95% [−.1009,.1747]). Sequential AP delta versus prior conditional −.1237 (95% [−.2290,−.0066]). Sequential vs raw outside starts −87.17%, AP +.1816 (95% [.0280,.2904]), at cost of four same-population new-start misses (17→13). In individual machines, sequential F1 .3784/.1244/.4104/.5915 vs conditional .1155/.0441/.5003/.7035; gains and regressions both present.

Oracle macro recall at 1% FPR: dual .4146, conditional .5590, sequential .4611; oracle macro FPR at 80% recall: dual .2188, conditional .0681, sequential .1296. This separates score discrimination from threshold choice without selecting a held-out threshold.

**Do not promote.** Against cheap dual Huber macro and pooled point F1, false-point burden and false starts improved on this limited transfer; same strict new-start recall but later detection and reduced overlap, increased duplicates, AP point estimate down, higher CPU/memory. Against the strongest previous conditional comparator, event hits and ranking quality regressed, and F1 improvement is statistically inconclusive. Across these four machines the adaptive reference alone yields the fewest false points but highly fragmented runs, showing why a point-only optimization is insufficient. Sequential accumulation improves fragmentation but delays or misses distinct events. Further reduction of delay at fixed investigation burden requires a newly admitted independent dataset, not retuning these now-exposed cases. No claims of enterprise/field accuracy, commercial use of other restricted datasets, deployment or authorization.

Independent W6 review: `W3_SMD_TRANSFER_W6_RECOMPUTED.json` SHA-256 `9b4e1ddf7e0e4d8014711604374dbf18857ceefd3acec3934fd05c095c767954`. Independently reconstructed all 28 machine×arm confusion tables, event starts, delays, repeated starts, carry-in, false starts and tie-aware AP (max AP absolute difference 4.89e−15), all 18 paired four-machine block intervals and 768,768 frozen score/threshold/flag comparisons. This validates the calculations, not field accuracy.
