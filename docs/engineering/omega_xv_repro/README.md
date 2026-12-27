# Reproduce two offline evaluations (no serving promotion)

Python 3.12, Git, and the project's hash-locked runtime/ML dependencies are required. The independent advisory oracle additionally uses Poetry Core 2.5.0: install with `python -m pip install --no-deps --require-hashes -r docs/engineering/omega_xv_repro/evaluator-poetry.lock` in an isolated evaluator environment. No affected software artifacts are downloaded, installed, or executed. No live service is tested.

## Server machine transfer

Publisher: NetManAIOps/OmniAnomaly, Git revision `7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4`. The parent of the prediction seal commits the protocol in `docs/engineering/OMEGA_XV_TEMPORAL_TRANSFER_PROTOCOL.md`. Clone that publisher as `$SMD` and check out the pinned revision. If using sparse checkout, materialize all three train/test paths with suffix 3 and all six paths with suffix 4 or 5; the grader obtains each official label blob from that pinned Git object. Do not use labels to generate predictions.

Run from the repository containing the released XV temporal challenger, with an unused destination:

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
python -m scripts.predict_omega_xv_temporal_transfer "$SMD" "$PRED"
python -m scripts.adjudicate_smd_transfer_manifest "$SMD" "$PRED" \
  docs/engineering/OMEGA_XV_SMD_TEMPORAL_PREDICTIONS.json \
  b9f586b5e0b1a17c3d6d5baac16f2f3f7b86c6f3210dba42750bc02849a6b267 > smd-result.json
sha256sum smd-result.json
```

Expected full result `17184e87f76a4d32421bd7b97eee39057c5006e5bf8bf005f6a5faa3b4c484c5`; that object includes confusion, AP/AUROC, per-machine and episode outcomes, dwell, matched latency, and empirical paired cluster sensitivity. Machine masks and every held row must match before scoring. Computation time and byte sizes are costs, not detection evidence. Regenerated *runtime metadata* in the export manifest can vary, so deliberately use the committed original reference manifest for verification of the nine numerical predictions. Different numeric implementations can change some binary floats; in that case report digest disagreement, not official reproduction.

## Reviewed inventory/advisory applicability (Role 01 and 07)

The original implementation pair: published base `65b81e3f7af367855e64201b6735d490c800125b` (tree `8ae2ef6b67f0f53e9a0403f76e1057eb0d27244a`) and research candidate `4c808b5591334de9e21d116b76fde20054e44bcb` (tree `510804781a987e0127c5fb52c5281d25dfc6a84b`). The same product harness is run in separate source contexts. Variables below must be absolute paths: `$BASE` to pinned base, `$CAND` to the candidate implementation, `$OPS` to this evaluator checkout, `$GHDB` to github/advisory-database at `73565a8da3077644e48f7d4cfb2d0ba4f3aa7212`, and `$CASE` to an empty output directory. GitHub sparse checkout may select the complete 2025-02, -05 and -08 subdirectories of advisories/github-reviewed. Both requirements lockfiles stay local. The committed projection contains only metadata for selected real public release dates/versions/file digests, not packages, source advisories, private inventory, or predictions.

```sh
cd "$OPS"
python -m scripts.prepare_advisory_role_cohort "$GHDB" "$BASE" \
  docs/engineering/omega_xv_repro/selected_public_release_metadata.json "$CASE" > projection.json
sha256sum "$CASE/locked.json" "$CASE/historical.json"
HARNESS="$CAND/scripts/replay_owned_advisory_roles.py"
for kind in locked historical; do
  (cd "$BASE"; PYTHONPATH="$BASE" python "$HARNESS" "$CASE/$kind.json" "$CASE/$kind.inc.json" --arm incumbent)
  (cd "$CAND"; PYTHONPATH="$CAND" python "$HARNESS" "$CASE/$kind.json" "$CASE/$kind.cur.json" --arm candidate)
done
sha256sum "$CASE"/*.inc.json "$CASE"/*.cur.json > frozen-predictions.sha256
```

Both prediction pairs must be written and pinned before applying the evaluator; the shipped aggregate excludes source descriptions. Exact projected input SHA256, incumbent output SHA256, candidate output SHA256, and reference role harness SHA256 are in `pins.json`. Do not change expected pins merely to accept differing output. The root GitHub single-commit integration may have different ancestry; an alternative checkout is a successful numerical reproduction only if all frozen input and prediction digests agree.

```sh
cd "$OPS"
for kind in locked historical; do
  ib=$(python -c 'import json,sys; print(json.load(open(sys.argv[2]))[sys.argv[1]]["incumbent"])' "$kind" docs/engineering/omega_xv_repro/pins.json)
  cb=$(python -c 'import json,sys; print(json.load(open(sys.argv[2]))[sys.argv[1]]["candidate"])' "$kind" docs/engineering/omega_xv_repro/pins.json)
  python -m scripts.score_advisory_role_cohort "$CASE" "$kind" "$CASE/$kind.inc.json" "$CASE/$kind.cur.json" "$ib" "$cb" "$GHDB" > "$kind-score.json"
done
```

The scorer independently decodes the original reviewed record, validates all rows/effect flags, then uses a separate version library and event rule sweep. It reports abstention, jointly answered counts, and both per-snapshot and deduplicated counts: two role outputs are not two datasets. Current owned locks offer no positive examples. Publisher applicability is not field compromise or installed deployment. A fresh live PyPI metadata check is optional (`prepare_release_chronology`, then `freeze_reviewed_release_projection`); vendor changes can alter a fresh result. The archived selection is authoritative for reproduction, not a claim that current package versions are unchanged.
