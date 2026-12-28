# Qualification correction: the six “unseen” SMD machines were exposed

**All six were previously scored.** The measured mean machine F1 of 0.2729 (quad_q99), 40/56 event hits, and 1,027 false starts remain descriptive results on exposed data. They do **not** establish transfer to new machines. This corrects the “Unseen-6” language in the [original report](FINAL_REPORT.md), anomaly summary and provenance record. It neither alleges the model was tuned on these six labels nor changes any prediction, score or promotion gate.

The pre-XIX parent commit, `18eed79`, contains both earlier adjudications:

- Omega XIII: [results and exact test-label hashes](../TITAN_OMEGA_XIII_EXTERNAL_SMD.json) for `machine-1-1`, `machine-2-1` and `machine-3-1`.
- Omega XIV: [results and exact test-label hashes](../OMEGA_XIV_SMD_PAIRED_RESULTS.json) for `machine-1-2`, `machine-2-2` and `machine-3-2`.

[Machine-level comparison and source receipt fingerprints](SMD_EXPOSURE_ERRATUM.json). The 17 artifacts named in the original evidence manifest are preserved unchanged. The conclusion concerns dataset exposure, not security compromise or external production acceptance.

Reproduce from the repository root without downloading data:

```sh
python scripts/audit_smd_exposure.py docs/engineering/omega_xix/DATASET_PROVENANCE.json newly_acquired_unseen_smd_6 docs/engineering/TITAN_OMEGA_XIII_EXTERNAL_SMD.json docs/engineering/OMEGA_XIV_SMD_PAIRED_RESULTS.json
```

The command prints six matching identities and label digests and exits **1** (blocked). It exits **2** for invalid inputs. For future rosters, a successful comparison means only “no overlap identified in the supplied historical receipts”; a complete exposure inventory and independent holdout controls are still necessary. Same label bytes with different IDs require review rather than an assumption of identity.
