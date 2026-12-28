# Held PSM frozen, awaiting independent labels

50,000 chronological held rows × 25 channels, all predeclared rows admitted. Source commit `9ed62d500ae18fef9a6f37bb1f65836d5b27f86e`, code frozen at c2c41ab. Held input SHA `b92fd35a834fcd47fcf40349e9a7b30ada0413e56f3cacd7a09cb4132f3ba3eb`, prediction manifest SHA `00eaff88a0e245088a4aa724f94466d6a077509b5e926f4e90fb9cc94f214894`. Independent custodian W2 released label-stripped features after DEV choice freeze; labels unavailable to this worker. All seven methods use identical observations. Source training is normal-assumed, unverified; 2,826 source training internal missing cells causally forward-filled, no test missing. Source test remainder not evaluated/reserved, not an independent machine. Single pooled PSM system; no generalization inference.

| Arm | Held flagged points (truth unknown) | Held starts (truth unknown) | Cal flagged points | Untraced fit/cal/test CPU s | Traced peak bytes |
|---|---:|---:|---:|---:|---:|
| Marginal | 1090 | 42 | 166 | .214 | 51,075,261 |
| Dual Huber | 533 | 15 | 166 | 1.781 | 40,140,865 |
| Multiquad | 398 | 11 | 166 | 6.112 | 61,754,216 |
| Genesis adaptive sequential | 494 | 3 | 166 | 7.412 | 90,943,256 |
| Fixed conditional | 1770 | 63 | 166 | 1.753 | 33,611,168 |
| Fast reference | 1988 | 136 | 166 | 5.232 | 33,611,168 |
| Same score + immediate hysteresis | 2943 | 66 | 409 | 2.606 | 33,611,192 |

Predictions frozen and delivered to W2 before test labels acquired. These are **unlabeled burden measurements, not false positives, accuracy or field evidence**. Gate's identical score vector has different flags and calibration burden; no change to ranking metrics. CPU single-arm timings show variation (same score fast/gate times differ); separate interleaved resource-only repeat is authorized, with each output compared to original vector and no score/threshold/flag changes or new model choice. BLAS/OMP threads 1, CPU affinity3, Linux cloud. No promotion.
