# OPSBLAZE TITAN OMEGA IX — Large-Mesh Causal Intelligence Breakthrough & Comparative Evaluation Report

**Repository:** `yashaskn8/OpsBlaze` (`main` branch only)  
**Starting Verified Checkpoint:** `ee824aa836ad8341cbc4ee1483eae7cf5bbf8988`  
**Frozen OMEGA IX Candidate Revision:** `78fe38f8d4a2fb1b0896330152c65440deef4102` (Primary CI `51088642785` = **`11/11` green**)  
**Final Release Adjudication:** **`NO-GO`** (`promotion_eligible = false`, `effect_authorized = false`; all `G1`–`G6` and `G01`–`G15` external production gates remain strictly `BLOCKED`)

---

## 1. Root-Cause Diagnosis of the 0/30 RE3-TT Failure & Telemetry Information-Loss Audit

Full per-case diagnostic matrix (30 cases): [`TITAN_OMEGA_IX_FAILURE_ROOT_CAUSE_MATRIX.json`](TITAN_OMEGA_IX_FAILURE_ROOT_CAUSE_MATRIX.json)  
Quantitative information-loss audit: [`TITAN_OMEGA_IX_TELEMETRY_INFORMATION_LOSS_AUDIT.json`](TITAN_OMEGA_IX_TELEMETRY_INFORMATION_LOSS_AUDIT.json)

Oracle-independent candidate recall on `RE3-TT` was **`30/30` (`100%`)** — the root-cause service was NEVER dropped from the candidate population. Five compounding engineering defects caused the `0/30` multimodal v1 collapse:

1. **Mesh-Wide Starvation-Drop Misattribution (Algorithmic Defect):** `multimodal_rca.py` bypassed specificity/IDF for `anomalous_traffic_drop` (`log_drop_ratio >= 0.65`). When `ts-auth-service` failed (`f1`/`f2`/`f4`), an average of **`6.3` downstream/starved services per case** (up to `22` services) stopped receiving requests (`log_drop_ratio = 0.93–1.00`) and each received `+8.5` full-weight points, dragging `ts-auth-service` from `#1`/`#2`/`#3` (metrics) down to `#12`–`#19`.
2. **Severe Log Preprocessing Information Loss:** Frozen `v1` collapsed 40,000–70,000 log lines into 6 coarse counts, discarding normalized templates, cross-service template document frequency (`df`), onset timestamps, and local-vs-remote error semantics. Because baseline-noisy services (e.g., `ts-route-service`, `pre_errors = 37–51`) yielded `err_surge_ratio = 1.06–2.05 < 2.5`, frozen `v1` flagged the true root cause in only **`6/30` (`20%`)** cases; Drain-style normalized `v2` features recover unique (`df=1`) root-cause error templates in **`27/30` (`90%`)** cases and behavioral template novelty in **`30/30` (`100%`)** cases without using any oracle labels.
3. **Severe Trace Preprocessing Information Loss & Null `statusCode`:** Across all `30/30` `RE3-TT` (and `89/89` `RE2-TT`) cases, `traces.parquet` has **`status_code_coverage = 0.0` (`100%` null `statusCode`)**. Frozen `v1` recorded `pre_errors = 0, post_errors = 0` with no missingness flag and discarded per-operation structural novelty (which recovers **`30/30` (`100%`)** on `RE3-TT`), span self-time (`duration - sum(direct_child_durations)`), and request-level leaf error localization.
4. **Global Zero-Suppression Under Error Storms:** Setting `log_surge_specificity = 0.0` and `trace_specificity = 0.0` globally when `k >= max(4, 0.25 * N)` discarded `df=1` service-local origin templates alongside `df >= 4` propagated exceptions.
5. **Weak Caller-to-Callee Remote-Error Triangulation:** When callers of a faulty service emitted `HttpServerErrorException: 503`/`500` client-side errors, `v1` treated them as local caller errors rather than triangulating their shared downstream callee over the call graph.

---

## 2. Attribution of Gains (Preprocessing vs Feature Engineering vs Causal Reasoning vs Model Selection)

Every gain is isolated in [`TITAN_OMEGA_IX_ABLATION_STUDY.json`](TITAN_OMEGA_IX_ABLATION_STUDY.json) and [`TITAN_OMEGA_IX_CAUSAL_ENGINE_EXPERIMENTS.json`](TITAN_OMEGA_IX_CAUSAL_ENGINE_EXPERIMENTS.json) (zero evaluator changes; identical scoring rules across all experiments):

- **Raw v2 Preprocessing Alone (Exp C):** `RE3-TT = 4/30`, `HIST370 = 0.8108` (`+8/-12`). Proves richer raw features alone do NOT fix ranking without specificity and causal structure.
- **+ Service-Local Template IDF & Starvation-Drop IDF (Exp D):** `RE3-TT = 4/30 → 21/30` (`+56.7 pp`), `HIST370 = 0.8108 → 0.8757` (`+6.49 pp`), regressions cut `-12 → -3`.
- **+ Request-Level OTel Leaf Errors, Self-Time & Per-Operation Novelty (Exp E):** `RE3-TT = 21/30 → 29/30` (`96.67%`, Top-3 `100%`), `HIST370 = 0.8757 → 0.8973` (`+2.16 pp`), `AURC = 0.0309`.
- **+ Multi-Hop Tarjan SCC Condensation DAG & Common-Callee Triangulation (Exp F):** `RE3-TT = 29/30 → 30/30` (`100%`), `VAL = 0.7667 → 0.9000` (`+13.33 pp`!).
- **+ Blind-Spot-Scoped TORAI Clustering + Adaptive Fusion + `dev+val`-Fitted Platt Calibration (Exp H/I/J):** `HIST370 = 0.8973` (`+7.57 pp` over incumbent `0.8216`), **`AURC = 0.0232` (`-69.4%` vs `0.0757`)**, **`Brier = 0.0750`**, **`ECE = 0.0491`**, `RE3-TT = 30/30`, `0/375` `RE1` regressions.

---

## 3. Comparative Intelligence Tables (Explicit Evidence Tiers)

### Table 3A — Exposed `RE3-TT` Application-Fault Regression Benchmark (Tier 2 — Diagnostic/Regression ONLY, NOT Unseen Holdout)

| Algorithm | Dataset | Cases | Top-1 | Top-3 | Top-5 | MRR | AURC | Brier / ECE | Runtime (s) | Peak Mem (MiB) | Impr / Regr vs Incumbent |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `opsblaze_metrics_only_incumbent` (A) | RE3-TT | 30 | `0.1333` (`4/30`) | `0.3333` | `0.4000` | `0.2728` | `0.8400` | `0.6251 / 0.7524` | `0.031` | `0.15` | `0 / 0` |
| `opsblaze_multimodal_v1` (B) | RE3-TT | 30 | `0.0000` (`0/30`) | `0.1000` | `0.1000` | `0.1126` | `1.0000` | `0.2757 / 0.4534` | `0.056` | `0.18` | `0 / -4` |
| `baro_repro` | RE3-TT | 30 | `0.1333` (`4/30`) | `0.3333` | `0.4333` | `0.2683` | — | — | `2.38` | `0.42` | — |
| `microrca_repro` | RE3-TT | 30 | `0.0000` (`0/30`) | `0.1667` | `0.4667` | `0.1563` | — | — | `2.51` | `0.44` | — |
| `circa_repro` | RE3-TT | 30 | `0.1333` (`4/30`) | `0.3333` | `0.4333` | `0.2683` | — | — | `2.86` | `0.45` | — |
| `microrank_repro` | RE3-TT | 30 | `0.3333` (`10/30`) | `0.6000` | `0.7333` | `0.4832` | — | — | `0.003` | `0.03` | — |
| `torai_repro` | RE3-TT | 30 | `1.0000` (`30/30`) | `1.0000` | `1.0000` | `1.0000` | — | — | `2.49` | `0.44` | — |
| **`opsblaze_causal_v2_combined` (I/J)** | RE3-TT | 30 | **`1.0000` (`30/30`)** | **`1.0000`** | **`1.0000`** | **`1.0000`** | **`0.0000`** | **`0.0041 / 0.0598`** | `0.098` | `0.29` | **`+26 / -0`** |

### Table 3B — Historical 735-Case RCAEval Evaluation (Tier 2/3 — Repeatedly Consulted Historical Benchmark, NOT Fresh Blind Holdout)

| Algorithm | Split | Cases | Top-1 | Top-3 | Top-5 | MRR | AURC | Brier / ECE | Impr / Regr vs Incumbent |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `opsblaze_metrics_only_incumbent` (A) | DEV | 245 | `0.8612` | `0.9469` | `0.9673` | `0.9125` | `0.0221` | — | `0 / 0` |
| `opsblaze_metrics_only_incumbent` (A) | VAL | 120 | `0.7750` | `0.9833` | `0.9917` | `0.8683` | `0.0555` | — | `0 / 0` |
| `opsblaze_metrics_only_incumbent` (A) | HIST-370 | 370 | `0.8216` (`304/370`) | `0.9135` | `0.9405` | `0.8713` | `0.0757` | `0.1489 / 0.1422` | `0 / 0` |
| `opsblaze_multimodal_v1` (B) | HIST-370 | 370 | `0.8189` (`303/370`) | `0.8946` | `0.9081` | `0.8626` | `0.0467` | `0.1301 / 0.1499` | `+3 / -4` |
| `baro_repro` | HIST-370 | 370 | `0.6351` | `0.8135` | `0.8730` | `0.7330` | — | — | — |
| `microrca_repro` | HIST-370 | 370 | `0.5270` | `0.7324` | `0.8135` | `0.6426` | — | — | — |
| `circa_repro` | HIST-370 | 370 | `0.6378` | `0.8162` | `0.8730` | `0.7351` | — | — | — |
| `microrank_repro` | HIST-370 | 370 | `0.2784` | `0.3676` | `0.4270` | `0.3358` | — | — | — |
| `torai_repro` | HIST-370 | 370 | `0.5811` | `0.7622` | `0.8378` | `0.6847` | — | — | — |
| **`opsblaze_causal_v2_combined` (I/J)** | DEV | 245 | **`0.9061`** | **`0.9673`** | **`0.9878`** | **`0.9383`** | **`0.0110`** | — | `+12 / -1` |
| **`opsblaze_causal_v2_combined` (I/J)** | VAL | 120 | **`0.8750`** | **`0.9750`** | **`0.9917`** | **`0.9255`** | **`0.0252`** | — | `+15 / -3` |
| **`opsblaze_causal_v2_combined` (I/J)** | HIST-370 | 370 | **`0.8973` (`332/370`)** | **`0.9649`** | **`0.9811`** | **`0.9317`** | **`0.0232`** | **`0.0750 / 0.0491`** | **`+33 / -5`** |
| **`opsblaze_causal_v2_combined` (I/J)** | **ALL 735** | **735** | **`0.8966` (`659/735`)** | — | — | — | — | — | **`+60 / -9` (`0/375` on RE1)** |
| **`opsblaze_causal_v2_combined` (30% missing)** | HIST-370 | 370 | **`0.8054`** *(was `0.7216`)* | **`0.9162`** | — | — | — | `0.1395 / 0.0789` | `+8.38 pp` vs v1 |

Full negative-transfer breakdown across every fault family (`cpu`, `mem`, `disk`, `socket`, `delay`, `loss`, `f1`–`f5`): [`TITAN_OMEGA_IX_NEGATIVE_TRANSFER_REPORT.json`](TITAN_OMEGA_IX_NEGATIVE_TRANSFER_REPORT.json). Full 10-bin reliability diagrams (Raw vs Platt vs Isotonic, fitted strictly on `dev+val`): [`TITAN_OMEGA_IX_CALIBRATION_REPORT.json`](TITAN_OMEGA_IX_CALIBRATION_REPORT.json).

### Table 3C — Tier 4 Preregistered Untouched Enterprise Evaluation (`OpenRCA` Bank + Telecom — ZERO Tuning)

- **Preregistered Manifest:** [`TITAN_OMEGA_IX_FRESH_EVALUATION_MANIFEST.json`](TITAN_OMEGA_IX_FRESH_EVALUATION_MANIFEST.json) (`SHA-256`: `d568415e69b5dbf96a857c0f41c099fe3e497df4d77961be37019afac0eb78c6`), frozen before opening any `OpenRCA` labels.
- **Results Artifact:** [`TITAN_OMEGA_IX_FRESH_EVALUATION_RESULTS.json`](TITAN_OMEGA_IX_FRESH_EVALUATION_RESULTS.json) (executed on frozen commit `78fe38f8d4a2fb1b0896330152c65440deef4102`, 1 date at a time, all raw multi-GB CSVs deleted after extraction; `17.82 GB` free disk preserved).

| Algorithm | Dataset (`OpenRCA`) | Cases | Candidate Recall | Top-1 | Top-3 | Top-5 | MRR | Bank Top-1 / Top-3 / MRR (`n=27`) | Telecom Top-1 / Top-3 / MRR (`n=16`) | Worst Fault Family |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `opsblaze_metrics_only_incumbent` | Bank + Telecom | 43 | `1.0000` | `0.1628` (`7/43`) | `0.5116` | `0.6977` | `0.3732` | `0.1852` / `0.7037` / `0.4571` | `0.1250` / `0.1875` / `0.2316` | `JVM OOM Heap` (`0/4`) |
| `baro_repro` | Bank + Telecom | 43 | `1.0000` | `0.1628` (`7/43`) | `0.3721` | `0.6279` | `0.3309` | `0.1852` / `0.4444` / `0.3694` | `0.1250` / `0.2500` / `0.2659` | `db connection limit` (`0/2`) |
| `torai_repro` | Bank + Telecom | 43 | `1.0000` | `0.1860` (`8/43`) | `0.3023` | `0.6279` | `0.3381` | `0.1481` / `0.3333` / `0.3498` | **`0.2500`** / `0.2500` / `0.3184` | `db close` (`0/2`) |
| **`opsblaze_causal_v2_frozen_candidate`** | Bank + Telecom | 43 | `1.0000` | **`0.2093` (`9/43`)** | **`0.5116`** | **`0.7674`** | **`0.4176`** | **`0.2593` / `0.7037` / `0.5179`** | `0.1250` / `0.1875` / `0.2485` | `network delay/latency/loss` (`0/9`) |

**Honest Interpretation of Tier 4 OpenRCA Results:** On zero-shot unseen enterprise telemetry (`OpenRCA` Bank + Telecom), OpsBlaze's frozen causal v2 engine outperformed ALL three baselines (`+4.65 pp` Top-1, `+6.97 pp` Top-5, `+0.0444` MRR over incumbent; lifting Bank `JVM OOM Heap` and `high JVM CPU load` purely via general Drain log-template IDF). However, absolute Top-1 (`20.93%`) remains far below the provisional `95%` aspiration because OpenRCA operates at 60-second coarse bins across shared-host Tomcat/Docker/MySQL/OS KPIs where network-latency/packet-loss faults (`0/9` Top-1 across all 4 algorithms) propagate across multiple entities within a single 60s bin. Zero tuning was performed on OpenRCA; this gap is reported transparently as an open research frontier.

### Table 3D — Existing 411 Live Operational Scenarios & Common-Revision `78fe38f` Verification

| Suite | Revision | CI Runs | Pass Rate | Live RCA Top-1 | Event Accounting | Forecasting `empirical_coverage_90` & Peak RSS (Section 21) |
| --- | --- | --- | --- | --- | --- | --- |
| **OMEGA VIII Frozen Regression (7 Apps)** | `31eaf5c` | `51052258566`, `51052257581`, `51052257852` | **`271/271`** (`100%`) | `68/68` | `1,783 == 1,783` (`0` loss) | `15/15` streams `causal_evaluation=true`, mean `0.9144`; 5-app RSS `93.74–94.88 MiB` (Prom/AF explicitly `null`: uninstrumented legacy runner) |
| **OMEGA VIII Fresh Protected (7 Apps)** | `31eaf5c` (+`7f04a82` GF harness) | `51053997486`, `51054852738`, `51054004592`, `51054012617` | **`140/140`** (`100%`) | `27/27` | `873 == 873` (`0` loss) | `10/10` streams `causal_evaluation=true`, mean `0.9102`; 5-app RSS `92.45–93.89 MiB` |
| **OMEGA IX Runtime Re-Verification (7 Apps)** | **`78fe38f`** | `51088740271` (5 apps), `51088749899` (Prom), `51088642867` (AF push) | **`271/271`** (`100%`) | `68/68` | `0` loss | Second repeat `51088761173` caught 1 rare Airflow startup-log race on `S08` (`100/101`); fixed via 2s settle in `qualify_live_airflow.py` |

### Table 3E — Graph Scalability Qualification (`10` to `1,000` Services — Synthetic Engineering Fixtures, NOT Production Accuracy)

Full artifact: [`TITAN_OMEGA_IX_SCALE_QUALIFICATION.json`](TITAN_OMEGA_IX_SCALE_QUALIFICATION.json)

| Services | Full Edges | Condensed Cycle SCCs | Tarjan SCC Latency (ms) | Full Causal Rank Latency (ms) | Peak Traced Memory (MiB) | Deterministic | Full-Edge Top-1 | 50%-Missing-Edge Top-1 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `10` | `23` | `1` | `0.03` | `18.51` | `0.03` | `True` | `True` | `True` |
| `40` | `114` | `2` | `0.08` | `54.37` | `0.10` | `True` | `True` | `True` |
| `100` | `296` | `4` | `0.19` | `125.50` | `0.27` | `True` | `True` | `True` |
| `250` | `752` | `10` | `0.51` | `300.17` | `0.62` | `True` | `True` | `True` |
| `500` | `1,512` | `20` | `0.85` | `690.63` | `1.27` | `True` | `True` | `True` |
| **`1,000`** | **`3,032`** | **`40`** | **`2.69`** | **`1,528.64`** | **`2.52`** | **`True`** | **`True`** | **`True`** |

### Table 3F — Runtime Product Integration & System-Wide Bottleneck Removal

| Runtime / Core Module | Integrated Improvement | Verified Effect & Contracts |
| --- | --- | --- |
| `backend/security_rca.py` | Iterative `O(\|V\|+\|E\|)` Tarjan SCC condensation + structured competing-hypothesis fields (`supporting_observations`, `contradicting_observations`, `modalities_available`, `missing_evidence`, `dependency_consistency`, `temporal_consistency`, `explanation_coverage`, `alternative_causes`, `confidence_limitations`) | `6/6` `lint-imports`, `0` CodeGraph cycles, `effect_authorized=False`, `271/271` live regression on `78fe38f` |
| `backend/evaluation/enriched_rca_features.py` & `causal_rca_engine.py` | Pure Python stdlib OTel-aligned feature extractor + modular causal engine (zero numpy/sklearn/networkx required in runtime; shadow/evaluation governance preserved) | `12/12` `NO_NUMPY_COLLECTION_OK`, `107/107` core tests pass |
| `backend/evaluation/telemetry_benchmark.py` | C-accelerated `map(math.isfinite, ...)`, single-pass sorted quantiles, `O(N)` monotonic-deque sliding-window min | `483.8 ms → 330.9 ms` (`1.46x` faster on `500 × 1200`-pt columns, bit-for-bit identical) |
| `backend/security_forecasting.py` | `O(N)` incremental Holt-damped rolling origins, reused `h=1` backtest, `O(1)` `bisect.insort` ACI quantiles, short-circuited drift checks | `499.2 ms → 297.1 ms` (`1.68x` faster on `50 × 120`-pt streams, bit-for-bit identical) |
| `backend/security_analytics.py` | Eliminated duplicate column slicing, `FEATURES.index()` scans, and `statistics.median` wrapper overhead | `960` events / `20` services / `48` windows analyzed end-to-end in `52.8 ms` |

---

## 4. Production Gate Boundaries

All enterprise production gates (`G1`–`G6`) and proposed TITAN gates (`G01`–`G15`) remain strictly **`BLOCKED` / `NO-GO`** (`promotion_eligible = false`, `effect_authorized = false`). The causal v2 engine remains governed as a shadow/evaluation candidate pending Tier 5 non-author sealed external evaluation (`G4`/`G5`).
