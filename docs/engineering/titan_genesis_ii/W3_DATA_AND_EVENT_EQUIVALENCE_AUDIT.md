# W3 evaluation boundary and metric-equivalence audit

## No qualifying fresh population left in this cycle

- **NAB original:** publisher README (https://github.com/numenta/NAB) explicitly describes 58 corpus files. Archived replay at publisher revision ea702d75cc2258d9d7dd35ca8e5e2539d71f3140 lists all 58 file-specific digests; exact historical source report SHA 9c4de0f7ed1d2f07b3368b04058d0a4684a21902e93d1d58f1f23405abcb39bf. Split 24 historical evaluation + 34 calibration/development, all treated exposed. Exact crosswalk W3_NAB_EXPOSURE_CROSSWALK.json. No new NAB claim.
- **SMD original:** publisher source NetManAIOps/OmniAnomaly at 7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4. Tracked repository grep lists IDs group1 1–8, group2 1–9, group3 1–11 (28 named). Conservative prior exposure includes all 21 IDs ending 1–7, even prior mentions rather than assuming every mention is a qualified score. Genesis I evaluated three suffix-8 units and all four remaining group2/3 units; independent custodian evidence W2_DATASET_ADMISSION.json (SHA 0dfddcf74fe27363eb5b27b108a7e96694e3420513c430ad1ea7af862d8c334d) and W2_SECONDARY_POPULATIONS.json (SHA fb9d42a1a7de75a7c373662dd01e83fe330de12f82b18fe9afca7a951f34a297). No group1 remaining. No eligible campaign-unexamined original machines admitted.
- **SKAB v0.9:** publisher https://github.com/waico/SKAB states 35 CSV files, 34 anomalous experiments plus the anomaly-free reference. Previous pinned protocol scripts/run_omega_xiv_skab.py SHA aa85f5dde2e9db503e3f0abbadf68e9e716a55940027f3bc3ecec2e5a0767a39 enumerates the anomaly-free file, valve1/1–16 and valve2/1–4 development/calibration, other/1–14 held. Prior paired report SHA e0aead71a9293c615d989cc20d2c361849e514f843bfe5392972e4d1e66f711c at publisher b2c0d46c2971dcbfe71e26087b6d231998bb91c2 confirms all 14 held runs. No new claim for the original corpus; any new upstream release/teaser requires separate admission, rights and overlap checks.
- **PSM:** current 50k held prefix now exposed. Remaining publisher test sequence not examined in this cycle, not independent physical system. No new use claimed. W2 reports no additional conforming source now; Telemanom test-derived normalization may leak future scale and not admitted. TSB-AD/Exathlon/mTSBench source-specific data licensing and overlap constrain acquisition. No alternative cohort invented.

All local controls and label-separated publisher observations remain distinct from external operational validation. None establishes a production compromise, security response authority or installed default superiority.

## Actual PSM event scoring equivalence

Arithmetic cross-check from frozen original manifest and independent W2 report (not raw-label access and not a further independent adjudication): all seven arms preserve exactly 50,000 rows, 12,207 positives, 37,793 negatives and 47 annotated contiguous event intervals. For each arm, TP+FP equals its frozen flagged-point count, and new-start matches + outside starts + duplicate within-event starts = its frozen number of alert starts. Strict event F1 reconstructs as 2H/(2H+O+D+(47−H)), with H=new start hits, O=outside starts, D=duplicate starts. Delay-list length equals H; overlap hit count not substituted for H. Point FPR independently reconstructs as FP/37,793.

| Method | H | O | D | Frozen starts |
|---|---:|---:|---:|---:|
| Marginal | 8 | 4 | 30 | 42 |
| Dual Huber | 5 | 0 | 10 | 15 |
| Multiquad | 4 | 1 | 6 | 11 |
| Adaptive sequential | 1 | 2 | 0 | 3 |
| Fixed conditional | 12 | 19 | 32 | 63 |
| Fast reference | 23 | 67 | 46 | 136 |
| Immediate hysteresis | 21 | 32 | 13 | 66 |

Fast reference and gate have identical AP and VUS, consistent with identical ranking score and separate decision policy. W6 independently confirmed all 350,000 flags and seven point/event/AP cells; range VUS reproduced same defined local w20/t250 implementation, **not** an independent official full-benchmark validation. Calibration/DEV alert counts are never called false positives without labels. On PSM W2 day-block uncertainty covers dependence only within one pooled stream; no between-machine confidence interval. Comparison of conditional detected-set medians is not a paired latency difference. Preserve common-hit comparison and all misses/extra hits in W2 artifact. These checks establish metric consistency, not evidence of field intelligence.
