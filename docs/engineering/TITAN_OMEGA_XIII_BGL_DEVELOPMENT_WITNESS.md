# Historical BGL: testing a window-level witness without line labels

The original public BGL reconstruction labels a five-minute window positive if it contains an annotated anomalous line. The question here is whether *window labels alone* can train a useful complementary detector: a positive window may contain one diagnostic message and many normal ones. The inspiration is the distinction between labeled bags and their unlabeled instances in [Maron and Lozano-Pérez, 1997](https://proceedings.neurips.cc/paper_files/paper/1997/hash/82965d4ed8150294d4330ace00821d77-Abstract.html). The implemented classifier is a distinct iteratively reweighted lexical classifier, not the paper's Diverse Density algorithm.

## Reproduce (offline)

1. Use the two pinned source shards and lineage/digests in `TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_PAIRED.json` and `TITAN_OMEGA_XIII_BGL_FULL_ARCHIVE_LINEAGE.json` (or the aggregate already produced from them). No raw log redistribution.
2. With the Linux ML lock and PyArrow available:
   ```sh
   python scripts/aggregate_omega_xiii_full_bgl.py /path/to/shards /tmp/bgl-aggregate.json.gz
   OMP_NUM_THREADS=1 OPENBLAS_NUM_THREADS=1 python scripts/run_omega_xiii_bgl_development_witness.py /tmp/bgl-aggregate.json.gz --from-aggregate --output /tmp/bgl-development-result.json
   python -m pytest -q tests/test_omega_xiii_window_witness.py
   ```
3. The input loader decodes only the first 7,247 aggregate cases. The evaluator rejects any other ordered case-ID fingerprint. No trailing per-line annotations or later outer cohorts are decoded or scored. No production detector is configured.

The model fits only on each expanding chronological training block and selects among four predeclared combinations versus the incumbent on a subsequent validation block. Inner test cohorts are disjoint. They were untouched until after the policy freeze, but they belong to the **original development prefix**, not an unseen external benchmark. Precision/recall improvements on this material do not establish a production win. Error strata report associations with unknown signatures and the truncation of candidate lists, not causal explanations.

## Observed result: reject the operating policy

The two inner test folds contained 2,899 nonoverlapping cases (369 positive). Across them, the incumbent found 361 positives with 14 false alerts; the frozen composite found 336 with 12. Two fewer false alerts cost **25 more misses**. Precision moved 96.27% → 96.55%, recall 97.83% → 91.06%, F1 97.04% → 93.72%. The research-only candidate must not replace the incumbent on these results.

This separates score ranking from the actual paging cutoff. The raw witness achieved average precision 1.000 in each fold, but its validation-selected cutoff did not hold up in the second fold. Every one of the 33 policy misses there included an unseen signature; their median count of distinct observations was one. In contrast, no later-fold normal window triggered a false alert. That association suggests checking cutoff stability in *future* untouched domains, not selecting a favorable threshold on these already scored cases. The first fold alone would have been misleading: it showed one more detection and one fewer false alert.

Run interval: 2026-12-27 07:57:48–07:59:00 UTC (one allocated core, one BLAS/OpenMP thread, inference plus 5 passing targeted tests). No production deployment route was exercised; this was an offline study.
