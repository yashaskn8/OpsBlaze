# Genesis XIII enterprise localization

**Research only.** All opened populations are EXPOSED_REGRESSION_ONLY. No candidate met the no-regression gate. No score authorizes action, changes a production ranking or establishes that an intervention would work.

## Reproduction

From the repository root in native PowerShell with the project's numerical and Parquet research dependencies installed, replay the verified Genesis XII metric cache and fetch only the new public inputs as follows.

```powershell
$env:OPENBLAS_NUM_THREADS = '1'
$env:OMP_NUM_THREADS = '1'
$env:MKL_NUM_THREADS = '1'
.venv\Scripts\python.exe -m scripts.genesis13_enterprise_acquire .venv/g13/enterprise_data
.venv\Scripts\python.exe -m scripts.genesis13_enterprise
.venv\Scripts\python.exe -m scripts.genesis13_enterprise_re3 acquire .venv/g13/enterprise_data/re3
.venv\Scripts\python.exe -m scripts.genesis13_enterprise_re3 score .venv/g13/enterprise_data/re3 docs/engineering/genesis_xiii/enterprise_re3.json
```

The existing `scripts.genesis12_openrca_ingest` module populates `.venv/g12/openrca` on a clean machine. Compare the original record and metric hashes with the published [Genesis XII artifact](../genesis_xii/openrca_results.json). Keep raw files, case keys and cache manifests locally.

[Microsoft OpenRCA](https://github.com/microsoft/OpenRCA) publishes the benchmark code under MIT. We read [the pinned public mirror](https://huggingface.co/datasets/cdreetz/OpenRCA/tree/7a29a7c3600cc07b7760a6c5097d36ac8573f039). No separate grant to redistribute telemetry is assumed. The first three incident days preserve all 43 Banking and 16 Telecom records. Additional chronological days are March 9 and 10, 2021 for Banking and May 24 and 25, 2020 for Telecom, in UTC+8. Day four had been examined before developing the cross-domain fit. Day five was added subsequently. Neither expansion establishes an unseen architecture.

Five Banking logs and ten trace files each supply 32 contiguous 2 MiB blocks starting at floor(file size × i / 32) for i from 0 through 31. Discard block-edge records and check HTTP ranges, length and SHA-256. Cache source LFS hashes where available. A digest for a partial file only verifies the bytes sampled. Extra dates use full metric partitions. Combined new payload is 1,260,984,057 bytes from 19,046,458,137 source bytes. The historical Telecom log folders returned HTTP 404. No Telecom logs were acquired on the additional days. The canonical cache manifest digest is `bdb75545d23318a6e1d769ffaa3ed31126dfc925d2d902234cd3a68f3035cce8`.

[RCAEval, Pham et al.](https://zenodo.org/records/14590730) is attributed under CC BY 4.0. We evaluated [the publisher's Parquet conversion](https://huggingface.co/datasets/phamquiluan/RCAEval/tree/8b6c06a7a15bcecdbf70b611a13b789c5925dc17) for all 90 RE3 code faults. There are 90 metric tables, 90 log tables, 60 trace tables and 90 injection times, totaling 332,244,416 bytes. The raw archive checks also located 13 header-only trace files in Sock Shop. The scorer receives numeric directories. The grading layer reads the service component of the original case key. The canonical roster digest is `5595bc748a3c2b8c80afe8fadf919176edefa31c894aa9a3c71be1b73471cfd1`. Canonical digests use SHA-256 of compact sorted-key JSON. Measured worker times were 140.6 s plus 62.9 s for staged OpenRCA acquisition and 69.3 s for RE3 acquisition. Initial scoring took 152.31 s and 285.59 s respectively under concurrent load.

## Evidence and intervention model

OpenRCA keeps the original 30 minutes before onset and 10 minutes after, including the last second. Historical candidate counts and label ranks are checked individually against both z-score and sustained-shift results. The unrepresented Telecom root remains a miss at every cutoff and contributes zero reciprocal rank. RE3 uses the full available windows around the injection. All methods share each case's metric candidate set.

The metric model scans signed cumulative deviations divided by the square root of elapsed observations and a reference spread. It discounts simultaneous changes in the same KPI at peers. A separate nonlinear transfer experiment fits 160 extremely randomized trees on only the other domain's original development roster. Per-incident positive and negative training weights balance. Features contain relative resource-family shifts, error and latency contrasts and graph activity. No component names, fault labels or case descriptions enter the feature vector.

Trace joins require a matching transaction, parent span and overlapping execution. Subtracting the union of observed child intervals estimates exclusive time. Joins stay inside blocks and onset phases. Truncation can hide children and make callers appear slow. Error-token contrasts in logs, trace status where available and changes in upper-tail log latency require five observations per side. English token matching can miss multilingual messages. Missing modalities contribute no score. Disagreeing channel maxima above threshold flag conflict.

The graph discounts caller evidence by estimated dependency contributions over one and two hops. Removing candidate contributions from observed symptom strength approximates explanatory power. This is a sensitivity calculation under assumed attenuation, with no identified intervention effect. A greedy residual rule proposes up to three roots. Exact singleton recovery is recorded separately. There are no verified multi-root labels here. Frequent extra roots make these sets unsafe for certification.

## Initial worker results and failures

| Population | Cases | Z-score | Sustained | Peer | Fusion without edges | Full graph | Cross-domain |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Banking historical | 43 | 16 | 8 | 14 | 13 | 9 | 6 |
| Telecom historical | 16 | 2 | 4 | 3 | 3 | 3 | 1 |
| Banking days four and five | 37 | 10 | 11 | 17 | 16 | 15 | 6 |
| Telecom days four and five | 6 | 1 | 0 | 0 | 0 | 0 | 0 |
| RE3 Online Boutique | 30 | 26 | 19 | 27 | 17 | 24 | — |
| RE3 Sock Shop | 30 | 4 | 21 | 12 | 14 | 14 | — |
| RE3 Train Ticket | 30 | 1 | 7 | 6 | 12 | 12 | — |

Values are top-one counts. Only 4/43 Banking cases and 9/16 Telecom cases supported trace contrasts. Usable graph edges appeared in 24/43 and 0/16. The graph lost nine previously correct Banking rankings and recovered two against z-score. It proposed multiple roots in 36/43 Banking and 16/16 Telecom cases. Sparse transport evidence and absent links preclude separating network, host and propagated transaction failures reliably. Transfer failed in both directions.

RE3 had logs on 90/90 and usable traces on 60/90. The graph recovered 12/30 Train Ticket cases compared with 11/30 for logs alone. Top-one results regressed against stronger alternatives elsewhere. The [BARO metric scoring rule](https://github.com/phamquiluan/RCAEval/blob/main/RCAEval/e2e/baro.py) is a partial comparator using positive robust-scaled peaks with constant-column filtering. Its zero hits on two systems warrant caution. It does not reproduce the complete upstream preprocessing or multi-source pipeline. The companion JSON records all ranks in aggregate, coverage and paired changes. Repeated cases from three systems provide too few independent architectures for a reliable superiority claim.
