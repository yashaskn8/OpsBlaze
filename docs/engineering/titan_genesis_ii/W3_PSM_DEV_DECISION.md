## PSM development and pre-label configuration decision

Publisher eBay RANSynCoders dataset PSM, pinned revision `948e61eb579815ff2a6bce721332d8220d59ca47`, CC BY4.0 (custodian record). Development input SHA `15dd612e90fbe24d9fcfded390e77841b1816a99bc5ac80a6d735dc354369c02`. Publisher train is nominal unlabeled reference, **not verified normal**. Source code and protocol frozen at `c2c41ab67aebb6fbc1601d08f3ad9c177d64acd8` before DEV scoring (after permitted DEV admission/shape/missingness checks) and before held feature reads. Fit 22,222 rows, calibration next 11,111, unlabeled reference proxy next 16,667. Reported starts are not false positives; there is no ground truth here.

| Arm | DEV flagged points | DEV starts | Calibration flagged points | CPU fit/cal/DEV seconds |
|---|---:|---:|---:|---:|
| Marginal | 2547 | 77 | 111 | 1.153 |
| Dual-Huber | 3250 | 67 | 111 | .808 |
| Multiquad | 3556 | 35 | 111 | 2.282 |
| Genesis adaptive sequential | 513 | 2 | 111 | 2.792 |
| Fixed conditional | 1624 | 16 | 111 | .285 |
| Fast reference | 1676 | 48 | 111 | .271 |
| Fast reference + immediate hysteresis | 1842 | 37 | 325 | .226 |

DEV manifest SHA `8130f3ac74c35f0473788821f2a1f77fa7cf61c85a4b88d6772565d63bfba534`. Causal fill preserves all rows; first fitting row fully observed, missing internal rows use only prior observations and leading calibration/test missing values use prior fitting median. The fast model exhibits lower measured computational cost on this nominal development stream; its anomaly discrimination and onset accuracy remain unknown. Hysteresis merges more runs but increases calibration and proxy point burden. Freeze fast reference at strict q99 as the primary challenger; retain hysteresis as predeclared secondary contrast, not a comparable actual calibration burden or a chosen winner. No implementation or parameter changes from development. Next fit the same methods using first 33,333 nominal reference rows and following 16,667 normal-assumed calibration, score held first 50,000 test rows only after W2 releases label-blind array. No label access or held tuning.
