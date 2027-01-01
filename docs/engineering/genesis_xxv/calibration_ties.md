# Backend calibration correctness: complete ties before pooling

This scoped repair changes only `backend/investigator/calibration.py`'s three investigator PAVA implementations. Before, the loop pooled adjacent violations while processing *partial* equal-score ties. An early negative label could irreversibly merge two different score groups even if later labels would make the complete tied score group correctly monotonic. The same bug affected weighted and unweighted Venn-Abers query interpolation because the query label and the training tie were not aggregated together before pooling.

The shared helper now computes total weight and weighted label sum for each entire equal-score group before pooling; ordinary PAVA then merges adjacent groups until all fitted group means are monotone. Fit signatures, dataclasses, public probability API, minimum-support and single-class checks, clipping and runtime safety/default settings are unchanged. The existing interpolation between isotonic block representatives is deliberately unchanged in this tie-only correction.

Actual reproduced two-bucket example: 10 cases at score 0 (4 positives) and 10 at score 1 (8 positives).
- Old isotonic fit: 0.6 for both buckets. Corrected: 0.4 and 0.8.
- Old Venn-Abers interval at score 1: [12/21,13/21] approximately [0.57143,0.61905]. Corrected: [8/11,9/11] approximately [0.72727,0.81818]; unit-weight weighted implementation agrees.
- The previous result is algorithmically wrong; its correction does not create new real-world diagnostic labels or alter historical unseen accuracy.

The exact oracle enumerates every contiguous partition of *distinct scores*, checks monotone weighted block means, and minimizes rational weighted squared error; it does not call PAVA. Every permutation of three small grids, every query position and both hypothetical labels are scored. Original versus candidate on the same oracle controls:

| Scope | Original exact | Candidate exact |
|---|---:|---:|
| Unweighted augmented queries | 2444/2640 | 2640/2640 |
| Weighted augmented queries | 2204/2640 | 2640/2640 |
| Unique-score training plus distinct query, byte-value equality between versions | — | 256/256 |

The five new scoped unit methods pass, including empty/single-class/insufficient fit guards, query-only empty calibration, all-score ties, positive KDE-weighted public fitting, and unique-score compatibility. Three inherited specific calibration/Venn-Abers qualification tests pass (19 unrelated methods deselected). The separately coordinated independent worker also verified exhaustive grouping/augmented-query controls. This is a source-level calibration correctness change, not a claimed empirical coverage or root-cause accuracy gain.

Reproduce: `python -m unittest discover -s tests -p test_genesis25_calibration_ties.py -v`. Existing specific methods from Genesis IX–XII can be rerun with `pytest tests/test_genesis{9,10,11,12}_intelligence.py -k 'calibrat or venn or conformal or concept_shift'` in the project's installed environment.
