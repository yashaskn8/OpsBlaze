# Frozen PSM resource-only replay

Resource replay receipt SHA-256 `f1c23a9944558e76ccb788f94fe9ec16ff5ef59222c0a1b58a1cb9c4ca959ad4`. Same frozen source, label-stripped input, 50,000 test observations and prediction manifest as held study. Models use identical original fitting history and definitions; all repeated score vectors equal original frozen values exactly (maximum absolute difference 0). No output predictions changed, no new thresholds, no labels accessed. Processor affinity CPU3, BLAS/OMP/MKL threads 1, Linux cloud. CPU `process_time`, wall `perf_counter`. Four pre-fitted models, rotating order for five replicates, complete arrays scored each iteration. Score-only timing excludes model fit, calibration, imputation, I/O, alert gate and independent adjudication. Original fit/cal/test time and peak traced allocations separately preserved.

| Method | Median score CPU s | CPU range s | CPU IQR s | One-shot fit CPU s |
|---|---:|---:|---:|---:|
| Dual Huber | .93544 | .79501–8.94397 | .82738–1.34270 | .79553 |
| Genesis adaptive sequential | 3.40853 | 2.64925–5.22168 | 2.68902–4.41389 | 7.61263 |
| Fixed conditional | .19317 | .13884–.30937 | .19136–.23609 | 1.50192 |
| Fast reference | .26343 | .19194–.49165 | .20345–.31070 | .98957 |

Fast-reference measured median score-only CPU −71.84% vs dual Huber and −92.27% vs Genesis adaptive sequential for these same inputs. The high dual-Huber first-replay timing and cross-arm fit timing variation are kept, not selectively discarded. Fast-reference one-shot initial fit was slower than dual Huber; only serving timing, not entire runtime or all operating regimes, improved in this replay. Peak fit/cal/test traced bytes previously 33.6MB fast vs 40.1MB dual and 90.9MB old sequential. Memory trace includes temporary allocations, not process RSS. No latency-to-event or accuracy inference from compute results. One system and Linux cloud only; no external qualification or promotion.
