# Replaying the anomaly-detection experiments

No experimental detector in this directory changes serving defaults, deployment approval, or containment authority. Evaluation is offline. A historical public measurement, including one with an honest disjoint training split, is not a new blind test. Model selection must not read the 24 NAB evaluation series, the 18 identified Hadoop evaluation jobs, or any other evaluation labels.

## Inputs and rerun

Use the repository's locked ML environment, pin BLAS/OpenMP to one thread per process, and provide these separately downloaded public research inputs. No raw log, telemetry trace or training model is redistributed in these reports.

* [NAB](https://github.com/numenta/NAB/tree/ea702d75cc2258d9d7dd35ca8e5e2539d71f3140): original data CSV files and labels/combined_windows.json. A clean Git checkout at this SHA is required. Project license is MIT; no assumption is made regarding third-party series beyond offline benchmarking.
* [LogHub BGL sample](https://github.com/logpai/loghub/blob/dd61d0952749ee7963bde24220d1be5ede023033/BGL/BGL_2k.log_structured.csv): the timestamped 2,000-line sample, not an independent BGL system or the missing 1,790 frozen windows. Observe the publisher's [research/academic terms and attribution](https://github.com/logpai/loghub).
* [AIT's published sequence files](https://github.com/ait-aecid/anomaly-detection-log-datasets/tree/5296693689e855576689ee0b98ea497bf7d8f513), from [their data study](https://doi.org/10.1145/3660768). Store the hadoop_loghub, openstack_loghub and openstack_parisakalaki directories together. The code repository carries a GPL-3.0 license; underlying datasets retain their own terms.
* [Original OpenStack archive mirror maintained with DeepLog](https://github.com/aaron-y-chen/deeplog/tree/0fcb35db66123be4ce37173f49a4f93bdbb8514c/example/data/OpenStack). The four files are independently hash-checked. Only the four explicitly named VM instances are positives. Fault-run filename is not a VM outcome.

Set `NAB`, `BGL_FILE`, `AIT` and `VM_LOGS` to the respective local paths, then run from the repository root:

```sh
export OPENBLAS_NUM_THREADS=1 OMP_NUM_THREADS=1 MKL_NUM_THREADS=1
R=docs/engineering/TITAN_OMEGA_XIII
python scripts/run_omega_xiii_nab.py "$NAB" --out "${R}_NAB_RECOVERY.json" --frontier "${R}_NAB_PRECISION_RECALL_FRONTIER.csv.gz"
python scripts/run_omega_xiii_nab_transfer.py "$NAB" --out "${R}_NAB_TRANSFER.json"
python scripts/run_omega_xiii_nab_transfer.py "$NAB" --online-rank --out "${R}_NAB_RANK_TRANSFER.json"
python scripts/run_omega_xiii_regime_transfer.py "$NAB" --out "${R}_NAB_REGIME_REPLAY.json"
python scripts/run_omega_xiii_incident_policy.py "$NAB" --out "${R}_NAB_INCIDENT_POLICY.json"
python scripts/run_omega_xiii_separate_heads.py "$NAB" --out "${R}_NAB_SEPARATE_HEADS.json"
python scripts/omega_xiii_paired_intervals.py docs/engineering --out "${R}_NAB_PAIRED_UNCERTAINTY.json"
python scripts/run_omega_xiii_bgl.py "$BGL_FILE" --out "${R}_BGL_RECALL_RECOVERY.json"
python scripts/run_omega_xiii_openstack_timing.py "$VM_LOGS" --out "${R}_OPENSTACK_TIMING_REPLAY.json"
python scripts/run_omega_xiii_sessions.py "$AIT" --timing-report "${R}_OPENSTACK_TIMING_REPLAY.json" --out "${R}_OPENSTACK_HADOOP_RECOVERY.json"
python scripts/run_omega_xiii_lifecycle_reference.py "$VM_LOGS" --out "${R}_OPENSTACK_REFERENCE_REPLAY.json"
python scripts/run_omega_xiii_duration_parameters.py "$VM_LOGS" --out "${R}_OPENSTACK_DURATION_REPLAY.json"
python scripts/run_omega_xiii_hadoop_reference.py "$AIT/hadoop_loghub" --out "${R}_HADOOP_REFERENCE_REPLAY.json"
python scripts/run_omega_xiii_hadoop_fault_families.py "$AIT/hadoop_loghub" --out "${R}_HADOOP_FAULT_FAMILY_REPLAY.json"
python scripts/run_omega_xiii_external_smd.py "$NAB" "$SMD/ServerMachineDataset" --out "${R}_EXTERNAL_SMD.json"
python -m pytest -q tests/test_omega_xiii_streaming.py tests/test_omega_xiii_detection_guards.py tests/test_omega_xiii_regime_context.py
```

To verify every receipt digest plus threshold order, count conservation and the precision/recall in every row without the raw data, run `python scripts/validate_omega_xiii_detection_receipts.py docs/engineering`.

To inspect the exact 234,023-row descriptive NAB operating frontier, use `gzip -dc "${R}_NAB_PRECISION_RECALL_FRONTIER.csv.gz" | head`. Columns are threshold, TP, FP, TN, FN, precision and recall; the first row is the no-alert sentinel, nonempty ties move together. The archive has no raw observation or individual label. It describes the validation-selected causal persistence candidate at all achievable evaluation thresholds; it is **not** a new selection set. SHA-256 and row count are in NAB_RECOVERY.

## How to interpret an alert

* A positive *point* is a detector state, not a fresh page. Every positive point contributes to the false-positive rate if its publisher label is normal. Every interval used for confirmation or release counts at its actual time; no retroactive alert or label-dependent point adjustment.
* A detected *event* requires a new alert **start** inside the publisher window. An alarm already active before the window is not counted again. A false alert *start* lies outside every such window. The denominator for false starts/day is the sum of independently observed asset spans (including gaps), not the assumption that every sample is five minutes apart.
* In the dual-channel scoring, a higher F1, better event recall and fewer pages can coexist with a larger positive-point burden. A grace period merges pages but also marks intervening healthy points positive. Do not hide this cost.
* Average precision and the local buffered PR estimate are ranking measures. The local proxy is **not** the canonical [VUS-PR](https://github.com/TheDatumOrg/VUS). The optional asset-cluster bootstrap reports descriptive paired changes, not proof of deployment safety.

## Limits discovered

1. The exact off-repository frozen NAB 161 segments, BGL 1,790 windows, and Hadoop 16 jobs cannot be reconstructed from these alternative sources alone. The XII 71/96 segment false positives are a different model from the validation-selected 42/96; neither denominator can be compared to point-level NAB.
2. The original OpenStack four-positive manifest and raw files were recovered and the exact 623 evaluation IDs reproduced. The archived split is filename/within-class order, **not** a forward-time validation: all four positive lifecycles finished before the first historical normal training session. The 198 fault-run VMs in AIT's transformed file are not 198 verified instance failures.
3. Hadoop's 978 labeled containers are just 55 physical jobs. Keep related containers inside one split and count one outcome per job. Four normal evaluation jobs cannot establish a low production false-positive rate.
4. Quantitative differences between scikit-learn versions are real. Initial system-library exploratory outputs are retained in Git checkpoint 333cd48; the current supported path is the repository lock. Never combine the numerators from one run with another run's denominator or version.

## Design references and transfer limits

* [Hundman et al., KDD 2018](https://ntrs.nasa.gov/citations/20210008188) distinguish contextual signals and operator false alarms. That motivated separation of causal occupancy and alert onset in our experiments; no spacecraft result or paper score is claimed here.
* [Du et al., CCS 2017](https://www.flux.utah.edu/paper/du-ccs17/paper.pdf) distinguish late log arrivals from abnormal measurements inside a message. This motivates the typed duration experiment; no paper-specific keys or identities are detector features.
* [Meng et al., IJCAI 2019](https://www.ijcai.org/proceedings/2019/0658.pdf) distinguish quantitative and sequential anomalies. We tried local order, timing and event composition rather than relying on severity counts. Our CPU comparisons are not reproductions of their neural model.
* [LogHub, ISSRE 2023](https://github.com/logpai/loghub) and the [AIT study](https://doi.org/10.1145/3660768) are the source and preprocessing references. Population, labels, ordering and unit of assessment must be traced back to each publisher. Neither altered splits nor increased nominal labels guarantee more independent evidence.

A release decision needs a newly sealed manifest from a separate period/system with adjudicated positives, a false-alert budget expressed both in pages/day and point occupancy, and a separately validated onset-latency requirement. Do not select the operational policy from these historical outcomes.

The external SMD bridge is separately frozen at c19952d before its first label read. Fetch only machine-1-1, machine-2-1, machine-3-1 under test and test_label from the authors’ [pinned repository](https://github.com/NetManAIOps/OmniAnomaly/tree/7fb0e0acf89ea49908896bcc9f9e80fcfff6baf4/ServerMachineDataset). Seven of 38 channel votes are required for both comparators; no SMD model fitting or fault-dimension selection. Scores from this transfer must not be pooled with NAB.


## What transferred, and what did not

| Historical comparison | Stronger signal | Cost/limitation |
| --- | --- | --- |
| NAB, exact 24 streams | The predeclared incident policy reached 61/66 events with 1,298 false starts and 19.61% point F1 (incumbent: 48/66, 2,610, 3.12%). | As a single positive-state classifier it marks **22.18%** of normal points positive. The separate instantaneous classifier has F1 15.05% and FPR 5.71%; those are not the paging state’s metrics. |
| OpenStack, exact 623 VMs | Strict timing removed both incumbent false positives with unchanged recall (1/3). The normal-calibrated boundary found all 3/3. | The 3/3 profile introduced three false positives. Neither 3/3 and zero FP nor forward-time qualification was demonstrated. |
| Hadoop, same 18 jobs | Sparse sequence model reduced incumbent false positives from 4 to 1. The learned fault-family ranking reached AP .9846; its normal-calibrated operating point found 8/14 with 0/4 false positives. | On the 18 evaluation jobs the incumbent predicted positive for every case, including all four normal jobs. Different profiles trade recall for false alerts; only two normal jobs were available for validation. |
| Independent public SMD subset, fixed methods | On 80,873 observations, candidate versus incumbent F1 was 13.68% versus 1.99%; range coverage 15/25 versus 11/25. | Precision fell from 28.29% to 9.75%, false pages rose from 106 to 745, and point FPR from 0.14% to 11.54%. **Reject operational transfer; do not retune on these machines.** |

Integrated BGL, Hadoop and original OpenStack replays at 0c9ebcb matched pre-integration thresholds, predictions and counts on the checked fields. The parity receipt records corresponding canonical digests. W5’s full BGL archive replay and conservative context guard are separate from W1’s 2,000-line sample.

For the external replay, compare the prediction-mask hashes, per-machine and pooled metrics, and source hashes. The archived receipt additionally records measured resource use and the post-run rejection decision; these are not numerical model outputs.
