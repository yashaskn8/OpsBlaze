### Reproduce offline once the original data are available

The numerical candidate and the independent holdback must not use public target labels as features. Evaluation here means retrospective withheld **placement** requalification, not a new application, never a production recommendation. The baseline and candidate both receive the same 20 counters for 22 anonymized rows and the same opening healthy reference. The roles of a co-located service and the stressor are different.

1. Use the existing Genesis XVIII cache if available. Otherwise run the existing bounded archive loader (no external target execution): `python -m scripts.genesis18_hotel_archive`. Allow local disk space for the pinned 3,577,802,041-byte compressed archive plus selected projections.
2. Verify the full published projected roster: `python -m scripts.genesis20_hotel_verify_source <cache-dir>`. This verifies each label and counter digest against the published aggregate. Raw data are neither modified nor redistributed.
3. Fit only on the ten prespecified development placements: `python -m scripts.genesis20_hotel_pressure_fit <cache-dir> <private-layouts.json> <private-model.json>`.
4. Freeze model plus source SHA before applying to withheld layouts. For a new raw array `x`, call `features(ref, x)`, `score(matrix, valid, weights)`, and `select(scores, threshold)`. Predict identities only by externally mapping the boolean mask back onto the frozen service ordering.
5. An evaluation that compares changes per window must group by placement for uncertainty (only ten holdback groups). Report healthy controls, missing observations, pair exactness, simple random ranking expectation, and paired case changes next to aggregate scores.

No mandatory new libraries, service credentials, remote APIs, production detector changes or job/cluster execution.

To fit B instead, run `python -m scripts.genesis20_hotel_calibrated <cache-dir> <private-layouts.json> <private-model-b.json>`. This profile requires an operator-known preincident healthy calibration. Never substitute a calibration chosen using the victim label or after the incident. Use `reference(events, start)` only on chronologically sorted events. Dropping this evidence or fitting under one regime and evaluating in the other invalidates the reported comparison.

The caller privately provides the preassigned ten development placements in a JSON list. A string denotes one service or a pair joined by a plus sign. Membership is intentionally not shipped. Neither the model nor console receipt echoes it.

The optional washout diagnostic uses three additional commands from the repository root after obtaining the verified source archive and fitting B:
1. `python -m scripts.genesis20_hotel_settle_cache <archive.tar.gz> <empty-settle-cache>` (extracts only the allow-listed 200 cgroup tables under numeric aliases).
2. `python -m scripts.genesis20_hotel_washout <original-cache> <settle-cache> <private-layouts.json> <private-model-b.json>` (prints aggregated paired results; no raw names or ground truth).
3. Compare this four-scrape result only to the length-matched comparator in `hotel_results.md`, not to the 13-scrape primary endpoint.

To reproduce the prespecified workload-matched negative control on the same 100 pairs, replace `scripts.genesis20_hotel_washout` with `scripts.genesis20_hotel_specificity` and keep all four arguments unchanged. Both commands check the 200-window settle telemetry roster and validate each selected cgroup member. Layout assignments stay private.
