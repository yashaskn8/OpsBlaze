# Reproduce the sealed XV machine study

This is an offline research study; neither outcome changes a serving detector. The exact
scoring source is `fdd04e691f2f69633175f6a2576ee108e335810c`. See
`isolation_protocol.json` for the preregistered identifiers and publisher blob IDs.
Use only the materialized `ServerMachineDataset/{train,test}/machine-*.txt` paths named
there from [the pinned publisher revision](https://github.com/NetManAIOps/OmniAnomaly/tree/7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4).
No test-label file is a legitimate prediction input. No network access is needed
once those 12 files are staged. The exact Python, NumPy and scikit-learn versions
are in `isolation_predictions.json`.

From the repository root, with an empty output directory:
```sh
mkdir "$PRED"
taskset -c 1 env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=. \
  "$QUAL_PY" -m scripts.predict_normal_isolation "$PUBLISHER_DIR" "$PRED"
```
Compare **every** NPY object's SHA-256 with its published prediction hash.
The original manifest itself is SHA-256
`c32db9a273886314ca92bf592e1888a8b19f472758a6385e45c8214690318c11`;
process CPU times are measured, so the complete manifest need not hash identically on
a replay. The independently committed adjudication is
`docs/engineering/OMEGA_XV_SMD_NONLINEAR_TRANSFER_ADJUDICATION.json` (SHA-256
`667991e0e03ea7bfb14e62f7265462abb052aea6d1064ce821753311e9178394`).
Do not re-select the forest or threshold on the exposed six-machine outcomes.
The later source-integrity correction `e9c7812` parses a single bounded snapshot
rather than re-reading the verified inode. All 12 source hashes were independently
checked after the original predictions; the original predictions are retained as run.

## Native enterprise RCA study

The native RCA experiment is different data, a different question, and a different
source: `e9fd102409eac3c058b2db25be3f1701fd986701`. The pinned 8-source manifest
and 28-case outcome-free catalogue are prerequisites, not fresh acquisition from a
mutable default branch. Use the exact catalogue SHA-256
`b54a2a67a08c820e48f19f8a5179c2aaaa161f78d0cf1a557ffe04b385625edb`.
```sh
for SYSTEM in Telecom Bank; do
  taskset -c 2 env OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 PYTHONPATH=. \
    "$QUAL_PY" -m scripts.replay_observed_trace_rca "$ARCHIVE" "$CATALOGUE" \
    "$SYSTEM" "$PRED/$SYSTEM.json"
done
```
Exact prediction digests and per-method ranking/coverage measures are reported in
`TITAN_OMEGA_XV_ACCURACY_COMPARISON.json` and W6
`OMEGA_XV_OPENRCA_NATIVE_FULL_MATCHED_DEV.json`. No new win in forced Top-1.
The later strict-fanout implementation and separate collection-budget specification
remain exploratory and were **not** the methods scored in that 28-case comparison.
