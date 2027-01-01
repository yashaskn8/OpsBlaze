# Separate calibration correction: retain pooled block endpoints

This patch is stacked **after** `calibration_ties.md`'s tie-first PAVA repair. It changes only the way a newly fitted `IsotonicCalibrator` represents a constant fitted block. Previously each block was stored at its midpoint; prediction interpolated from that midpoint to the next midpoint, so a training score near a pooled block boundary could get a different probability than the exact PAVA fit.

Each newly fitted block now stores its left and right score endpoint with the same fitted mean (one entry for a singleton block). The existing `predict` method then remains constant throughout the pooled block, interpolates monotonically in gaps between different blocks, and extrapolates constantly at the extreme fitted endpoints, with the same clipping. **The public dataclass fields, serialization structure, method signatures, and prediction function are unchanged.** Legacy serialized arrays keep their previous behavior; models must be refit to benefit from the corrected anchors. No safety gate, calibrated-confidence admission rule, default or other backend surface changes.

Explicit training fit: score 0 with ten positives, score 1 with ten negatives, score 2 with ten positives. PAVA pools scores 0 and 1 at 0.5, score 2 at 1 before clipping. Previous midpoint-only prediction at score 1 incorrectly returned 2/3; the new representation correctly returns 0.5 across the whole interval [0,1].

On 100 seeded 5-score grids (25 binary observations each), an exhaustive distinct-score partition oracle established 500 exact fitted probabilities. The tie-only implementation matched **391/500** fitted knots and **34/100** complete grids; the endpoint implementation matched **500/500** knots and **100/100** grids, with monotone predictions on dense in-range examples and constant extrapolation at both ends. Independent W6 separately confirmed full training-knot recovery.

All eight scoped calibration methods (five tie tests, three new endpoint tests) passed, plus the three selected inherited calibration/Venn-Abers methods (19 unrelated methods deselected). The endpoint test checks round-trip schema compatibility for an existing legacy midpoint model and new fitted anchors. Correctness at training knots is not equivalent to independent unseen real-world calibration quality or new operational diagnostic accuracy.

Reproduce: `python -m unittest discover -s tests -p 'test_genesis25_calibration*.py' -v`.
