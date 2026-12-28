# First label-blind SMD transfer: rejected regime-conditional model

Research source: `7f2213bb619936ac6d59780d6abce4d6c29a8c22`. Frozen prediction manifest SHA-256 `ef5c63a0409f59aec92b872c63ba4a931badbee0aa76adbf0933c5841f25f689`; W2 adjudication SHA-256 `86cf124e3b881b44f9eb4d0c5afa7a17e3eba00d70abb54510bfd434388b59d8`. Label custodian W2 independently selected three publicly available SMD machines outside the recorded prior-exposure roster, kept answers separate, and supplied normal train / label-stripped test inputs. W6 independently recomputed all 15 confusion/event/AP cells and 3,855 frozen prefix decisions. This internal label separation is not external certification.

| Mean per-machine metric / aggregate count | Dual Huber | Regime conditional |
|---|---:|---:|
| Point F1 | .2220 | .1650 |
| AP | .4756 | .4257 |
| Range VUS-PR (window 20, 250 thresholds) | .4175 | .3791 |
| Strict event F1 | .1106 | .0307 |
| New-start event recall | 13/27 | 13/27 |
| Outside starts | 191 | 691 |
| Duplicate starts | 4 | 117 |
| FPR | .0619 | .0997 |
| Median new-start delay, detected only (samples) | 6 | 3 |
| CPU, fit/cal/test, seconds total | 1.681 | 1.375 |
| Maximum traced peak bytes | 34,988,599 | 65,607,859 |

Population: 76,106 test observations, 27 episodes, three machines. Scores frozen before label access; first 2/3 of publisher normal history fit, remaining 1/3 calibration; strict greater-than q99, ties not broken using labels. Marginal mean F1 .2522 best; quad AP .5436 and VUS-PR .4445 best but 417 outside starts. Paired three-machine empirical bootstrap for candidate vs dual-Huber F1 delta 95% interval [−.1432,+.0435], AP [−.0820,−.0153]. Small cohort; no field or generalization inference. Rejected for promotion.

Post-exposure diagnostic reproduces original candidate vectors with unchanged thresholds. On s1 normalized level q90 .560→56.234 and innovation q90 .981→72.250 from calibration to test, clipping fraction .624%→3.104%; 6,297 false points vs dual-Huber 1,212. On s2 570 alert starts from 787 alert points, including 463 one-sample runs and 114 duplicate in-event starts; onset and persistence decisions must be assessed separately. On s3 largest change in prior-regime occupancy (24.3%→66.7% first regime) nevertheless coincides with better F1/FPR than dual-Huber: occupancy alone is not a selection rule. The diagnostic is descriptive, not causal attribution or a fitted correction. No further parameter selection on this exposed cohort.

Research sources: [TSB-AD](https://thedatumorg.github.io/TSB-AD/) motivates range metrics; [mTSBench](https://plan-lab.github.io/projects/mtsbench/) highlights cross-dataset detector heterogeneity; [NAB](https://arxiv.org/abs/1510.03336) distinguishes timely streaming detections; [BARO](https://arxiv.org/abs/2405.09330) motivates modeling multivariate dependence. SMD-only experiment; these papers are not new evaluation populations. No production effects or deployment were requested.
