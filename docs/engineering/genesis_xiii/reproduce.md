# Reproduction and custody

Use native Windows PowerShell from the repository root, the project virtual environment and the versions in [verification.json](verification.json). The experiments use optional numerical and archive libraries. There is no new runtime dependency. All dates are UTC unless otherwise specified. Use an empty ignored output directory on a new machine. Existing local outputs are evidence, so preserve them before any intentional replay.

```powershell
$env:OMP_NUM_THREADS = '1'
$env:OPENBLAS_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
New-Item -ItemType Directory -Force .venv/g13 | Out-Null
$py = '.venv/Scripts/python.exe'
& $py -m scripts.genesis13_scm_replay --seeds docs/engineering/genesis_xiii/replay_seeds.json --output .venv/g13/scm_replay.json
& $py -m scripts.genesis13_challenge
& $py -m scripts.genesis13_acquisition
& $py -m scripts.genesis13_shift
```

The [design](design.json) committed the synthetic seeds before development. The [revealed seeds](seeds.json) reproduce the new systems. The [paired input and label digests](causal_freeze.json) were checked before the solver comparison. Sources and aggregate receipts use canonical LF SHA-256 in [manifest.json](manifest.json). Numerical library differences can change exact floating-point digests. No external party sealed the corpus. Comparative CPU and timing figures reflect concurrent workloads.

Follow [the enterprise source instructions](enterprise.md) to populate the original OpenRCA cache and the sampled and RE3 archives. Obtain the three RE1 zip files from [RCAEval on Zenodo](https://zenodo.org/records/14590730) under `.venv/g11` and compare all three hashes with [transfer.json](transfer.json). No archive is extracted into the checkout. The additional 38 full metric files total 571,919,079 bytes. The extension validates the canonical manifest and all file digests before scoring. Predictions and independent follow-up controls use only the same pinned data.

```powershell
& $py -m scripts.genesis13_enterprise --output .venv/g13/openrca.json
& $py -m scripts.genesis13_enterprise_re3 score .venv/g13/enterprise_data/re3 .venv/g13/re3.json
& $py -m scripts.genesis13_transfer
& $py -m scripts.genesis13_enterprise_acquire .venv/g13/enterprise_data --subsequent
& $py -m scripts.genesis13_longitudinal
& $py -m scripts.genesis13_identity
```

The coordinator checked all original OpenRCA records and the RE1 metrics against XII. The only RE1 differences were elapsed times. Independent OpenRCA and RE3 replays matched worker output except elapsed times. Metadata checks were added after comparison, using the recorded canonical hashes. The final historical solver replay matched every worker metric except CPU. The corresponding raw data and local logs stay outside Git.

W1 and W2 require the original [VII roster](../../../scripts/genesis7_archive.py), [XI ping panels](../../../scripts/genesis11_fetch_atlas_mm.py) and [XII historical panels](../../../scripts/genesis12_fetch_w2.py). The W3 roster excludes the earlier IDs. The W4 acquisition checks the new roster against W3. Both fetch only existing public results. Archive order and upstream revisions can change. Compare the projected hashes in [W3](w3.json) and [W4](w4.json), and the training and calibration hashes in [predict.json](predict.json). No raw packets, probe identifiers, service evidence, tenant tokens or host paths are published.

```powershell
& $py -m scripts.genesis13_w3
& $py -m scripts.genesis13_predict_eval --cache .venv --panel .venv/g13/w3.npy --output .venv/g13/predict.json
& $py -m scripts.genesis13_audit
& $py -m scripts.genesis13_w3 --later
& $py -m scripts.genesis13_future
```

The independent event grader consumes the committed protocol and frozen thresholds. It recomputes scores, constructs forward intervals, permits at most one outstanding warning per site, checks outcomes and matches time to the first observed packet loss. It independently checks average precision with scikit-learn. The primary score is binary healthy-to-loss transition over at least 10% loss, with fully observed forecast windows for point metrics. False-alert accounting charges unknown outcomes. Aggregate ledgers contain digests only.

## Native checks

The coordinator used `OPSBLAZE_TEST_ISOLATED_PG=1` and `OPSBLAZE_TEST_TEMPORAL_CLI` pointing at the native Temporal CLI. Collection used `python -m pytest -q -o addopts= --collect-only`. All initial files ran in three groups split alphabetically at test_live and test_post. New worker cases and eight coordinator cases ran separately. The final collection was a superset of the original with 36 extra cases. Auth, API and ledger checks were also verified separately. Repeated checks do not count as additional tests. No coverage figure was inferred. See the four regression identifiers and native log digests in [verification.json](verification.json).

The [recovery laboratory](../../../scripts/genesis10_recovery_lab.py) ran on local loopback only. The [adaptive controls](../../../scripts/genesis9_causal_ix.py) and [domain generator](../../../scripts/genesis9_eval_suite.py) used the existing local IX seed file and checked its commitments. Existing release constraints, source pins and historical evidence remain unchanged. The three original worktrees and binary patches are retained locally. Only the reviewed integration is published.
