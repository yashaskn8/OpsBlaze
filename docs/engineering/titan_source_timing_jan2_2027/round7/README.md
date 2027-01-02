# OpsBlaze Round 7 — genuine data and ordinary workload qualification

Base: `7077774fb94e21b3b2c8df027d7b9493f9ddc843`. Six concurrent Astra 6.2 Ultra workstreams; requested 6.3 unavailable for this account. Retain all negative evidence. No frozen private holdout was opened.

## Public archived telemetry

- **NAB** pinned Numenta public source ea702d75…; 24 verified series (17 cloud, 7 traffic), 83,404 points, 44 publisher-labelled event windows. Dev14/evaluation10 group-disjoint. Strongest development-selected seasonal on held10: 7/18 event hits, 99 false alert starts, event F1 11.29%. Frozen analog candidate: 17/18 hits, 621 false starts, F1 5.18%, median conditional detection delay 27,300→12,900 seconds. Point F1 13.90→16.77%. **Rejected**, despite recall gain; alert burden unacceptable. Follow-up restricted to original development14: fixed alert lifecycle reduced +946 false starts to 27, but lost 13 of 24 hits and did not meet matched gate. No new cohort opened.
- **UCI Appliances Energy Prediction and Seoul Bike Sharing Demand**, official CC BY 4.0 sources, 28,495 timestamped readings; frozen chronological splits, 528 matched later-period targets. Energy point MAE 54.7583→44.3033 Wh; bike point MAE 436.3776→294.1338 rentals. Energy Brier .0727403→.0775139 regressed; bike Brier .148468→.108942, simple static .100141 stronger. **Research-only**, broad gate rejected. No field deployment inference.
- **Ordinary CI metadata:** 24 completed push workflow records from OpsBlaze, pandas and SciPy; 23 measured terminal-job durations, one unavailable. 17 success, 4 failure, 2 cancelled, 1 skipped. Source status not proof of defects, no predictive model claim.

## Fresh owner-controlled operational workload

480 actual local loopback requests, 960 independently verified NumPy/pandas/SciPy numerical outcomes, 39,929 background library computations, 1,440/1,440 exact caller, admission and server timing observations, 60/60 workload context receipts. On 16 held controlled windows (10 root incidences), same-capture absolute baseline 10TP/18FP/0FN, exact8/16; PersistentShift and ChannelSeparated 8TP/0FP/2FN, exact14/16; unchanged offline FactorizedTiming 10TP/0FP/0FN, exact16/16, fully decisive 8/16. Not a new algorithm improvement over prior factorization, no deployed source integration. Native rank Top1 3/8. All 20 unresolved latency site incidences now have exact paired time partitions; after-response-send dominant14, worker-start to handler binding5, before accept1. Caller runnable wait was bounded positive in 786/1440 requests and all 20 unresolved tails, but no lower bound alone exceeds 100ms. No unique cause established. Keep unresolved.

## Qualified source corrections

- Adaptive Calibration Error (ACE): equal-confidence scores formerly changed reported calibration solely on row order. Tie-aware proportional rank-bin mass preserves non-crossing arithmetic. Public disclosed constant-score aggregate reconstructed: .20833/.29167/.375 varying across permutations → .20833 invariant. Independent 1,200 oracle and 100 unique-score parity checks; not a predictor accuracy gain.
- Release evidence freshness: absence of commit objects, unavailable Git or incomplete history now yields NOT_EVALUATED, not stale. Proven changed paths remain stale, known exact unchanged paths fresh; unchanged release acceptance gate. Five actual owned shallow checkout controls and eight subprocess controls; root focused Git regression passed.

152 cumulative scoped integration tests passed, 1 tooling warning. Only reporting/metric correctness changes promoted, no candidate model or new source integration. Hosted qualification separate.

## Preservation

Receipt archive stores compact reproducible measured results, source/policy and hashes, CI metadata. Full public source/score/receipt archive (3,532,070 bytes, SHA256 ef007c399a6273f319c1bda29facaa919216b4d780143f0ad67ee0b42b92ca18) and full local capture archive (698,700 bytes, SHA256 03ef20fcbb0027c0893288de4e553324ede153bd9d78a146ae6108eab992c830) preserved separately and delivered; source raw public files also pinned in manifests. The full UCI source ZIPs remain available at source provenance in protocol. No third-party source scanning or production response actions.
