# Enriched forecasting source-field admission correction

Local synthetic ZIP/CSV and Parquet tests only; no evaluation outcome rows or source acquisition. The original projection allowed optional columns to be inferred as null for **required** fields as well. Its failure label was cast to an integer and summed, but not checked for exact binary semantics; nullable fields could be published to cache and whitespace-only identities could enter the panel. A mutually cancelling [2,-1] label pair yielded the same reported failure sum as [1,0], passed source-hash and counts, and was then not recognized by `failure==1` event logic. Hash/count integrity is not semantic validity.

The correction performs required-field validation before publishing a projected batch and again before accepting any cached enriched panel member. Required identity/date/capacity and failure columns cannot be null; identity strings cannot be empty or whitespace-only; calendar day must match exactly; capacity must be integer (existing sentinel -1 retained); failure must be exact integer 0 or 1. Optional SMART columns still use the existing missing sentinel -1. It does not alter training/inference, forward censor semantics, ranking, thresholds, historical populations, or existing checkpoint data. The modified enriched script has a new source digest; earlier checkpoints that pin the old exact source must retain that source from its original commit, not pretend the new digest reproduces those historical results.

Synthetic baseline reproduction and corrected tests:

- 10 corrupt CSV scenarios, actual in-memory DEFLATE ZIP fixture and mocked archive range reader: previous path published eight final Parquet/manifest pairs; three also passed panel admission (nonbinary failure, blank serial, blank model). New path rejects all ten before any final cache/manifest is published.
- Seven hash-consistent Parquet corruptions: old panel admitted three (nonbinary label, blank serial, blank model). New panel rejects all seven.
- Valid two-row source fixture preserves binary label vector, capacity [1,-1], optional missing SMART sentinels, and loads the panel successfully.
- 3/3 scoped test methods actually passed. Re-run `python -B -m unittest discover -s tests -p test_enriched_required_source_fields.py -v` in an environment with the existing forecast dependencies.

A separate exposed legacy censor diagnostic (not changed here): one serial observed on days [0,3] with horizon 3, only two rows and no dated failure. The old `fit.cohort` clipping logic returns a false observed-clean [0]; the already used `strict_cohort` wrapper returns unresolved [-1]. The new admission guard does not modify or relabel prior benchmark datasets. The actual held-out acquisition remains frozen on its original code during this correction.

Coordinator readback: all 62 checksum-restored older Parquet members, 20,313,103 records in 352 streaming batches, passed the guarded required-field checks (14.96 seconds). Independent tests were rerun: seven passed, 17 malformed subtests passed. No held May or July rows inspected by the implementation coordinator.
