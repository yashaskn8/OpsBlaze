# TITAN GENESIS III evidence checkpoint

Base `15940cf4`. The comparisons below concern specific observations and tasks. They do not estimate a product rating or qualify G1–G6. Candidate authors and scorers worked separately on the same machine. Independence here is procedural. All scored sources, including negative results and synthetic seeds, are exposed for future research.

## Changes in the collector and evaluator

The OpenSearch collector stopped at the first node. Reversing two nodes could swap a JVM alert for a storage alert. The new collector considers every reported node, computes separate maxima for heap and disk, and compares exact bytes before rounding for display. A visible overload remains actionable evidence in a partial reply. A low value requires a complete roster and a valid observation for that resource on each node. Contradictory counts cannot certify recovery. A single node without either count retains legacy support. Counts of documents are now the sum of complete node reports and can include replicas. An unavailable count is null.

The [independent snapshot audit](nodes_results.json) used 2,592 synthetic cases and all 12,960 order-weighted calls per method. There were 8,640 true overloads per resource, including 864 whose measurements were hidden. These permutations are dependent. Read the [Nodes Stats](https://docs.opensearch.org/latest/api-reference/nodes-apis/nodes-stats/) and [Cluster Health](https://docs.opensearch.org/latest/api-reference/cluster-api/cluster-health/) contracts alongside the [protocol](nodes_protocol.json).

| Method | Heap detections | Disk detections | Heap false clears | Disk false clears |
| --- | ---: | ---: | ---: | ---: |
| First node, emulated | 2,880 | 2,880 | 5,760 | 5,280 |
| Mean of available readings | 96 | 138 | 8,448 | 8,406 |
| Maximum of available readings | 7,776 | 7,776 | 768 | 768 |
| Maximum only on complete reports | 4,704 | 4,704 | 0 | 0 |
| Integrated collector calculation | 7,776 | 7,776 | 0 | 0 |

The new method had no false alerts and returned unknown on 2,832 calls per field. It took 10.19 µs per aggregation versus 2.87 µs for first-node emulation, excluding I/O. A separate generated block exercised all 810 permutations through the actual collector using a mock HTTP transport and validated the emitted events. There was no live cluster trial. The cluster health probe still owns API freshness. When optional statistics are denied or unreachable, its health-only event carries no heap reading. Successful but incomplete statistics cannot clear missing nodes. Two snapshots cannot establish atomic membership.

The local host collector also tolerates missing POSIX load or page-size APIs without discarding independent telemetry. The blind evaluator keeps over-nested task metadata as an unusable case and proceeds to later cases. Neither path grants permissions or makes additional requests.

## Forecasting

Each trial froze its own candidate. The next trial used a different source. The chronological replays used completed observations only. At each scheduled origin we scored all three horizons, including zeros. Within each trial the paired intervals resample entire target weeks together across regions and methods. Repeated histories, serial dependence, site selection and domain shift limit their interpretation.

| Study | Candidate | Strong control | Decision |
| --- | --- | --- | --- |
| [Tetouan](forecast_results.json), 5,040 targets | Context retrieval with delayed error weighting, MAE 704.79 and 90% Winkler 4,805.18 | Guarded direct 694.31 and 5,429.91 | Better intervals, weaker point estimate. Both intervals for differences against online raw cross zero. |
| [Seoul](direct_results.json), 1,680 targets | Per-horizon discounted ridge, MAE 224.33 and Winkler 1,228.99 | Retrieval 191.53 and 1,614.11 | Coverage 90.18%. Paired MAE difference +8.18 to +64.38. Reject joint gain. |
| [Australia](adaptive_results.json), 8,400 targets | Adaptive quantile ensemble, MASE 0.55724 and scaled Winkler 3.33919 | Direct ridge 0.56878 and 3.48765 | Both paired upper bounds below zero against each of 11 controls. Coverage 89.70%. |

For Australia the paired 95% intervals versus direct ridge were −0.02011 to −0.00344 for scaled absolute error and −0.23748 to −0.08008 for scaled interval loss. Equal weighting after scaling keeps small regions visible. Tasmania's point error increased slightly (0.54646 versus 0.54611). These are five related regional series in one electricity network. The adaptive model used 25.42 CPU seconds against 8.14 for direct ridge, each across 43,680 updates. The stateless incumbent used 42.89 seconds on 2,800 requests with only 360 observations each. That comparison mixes different amounts of available history.

**Serving constraint.** The API accepts at most 500 values. Rebuilding a fresh adaptive model on 500 values took 226.6 ms median and 267.8 ms p95, versus 25.0 and 28.7 ms for the current forecast function. Direct ridge took 92.8 and 107.4 ms. This synthetic diagnostic used one BLAS thread, a shared host, one warm-up, 30 rotated calls and hourly inputs `100 + 20 sin(2πt/24) + 7 sin(2πt/168)` with successive start offsets. A streaming win cannot justify silently storing tenant history or blocking the endpoint for a replay.

The designs draw on [retrieval for forecasting](https://proceedings.neurips.cc/paper_files/paper/2025/hash/eed25c037bc08afcbefab6f7a6b700e0-Abstract-Conference.html), [multiperiodic regression](https://web.stanford.edu/~boyd/papers/multiperiodic_forecasting.html), [horizon-specific calibration](https://proceedings.mlr.press/v230/hallberg-szabadvary24a.html), [second-order expert weighting](https://proceedings.mlr.press/v35/gaillard14.html) and [quantile aggregation](https://arxiv.org/abs/2303.10019). Implementation references include [River](https://github.com/online-ml/river/blob/main/river/linear_model/bayesian_lin_reg.py), [OPERA](https://github.com/Dralliag/opera/blob/master/R/MLpol.R) and [online conformal prediction](https://github.com/salesforce/online_conformal). The implemented combinations have no formal coverage guarantee.

**Bounded IT workload.** A [separate study](window_results.json) rebuilt every method from the same 500 observed hours at each of 96 origins across 24 weeks. It used one institution's public [CESNET-TimeSeries24](https://zenodo.org/records/13382427) byte totals. All 288 targets per method counted. A vectorized ridge fit with 144 past errors per horizon cut MAE from 13.988 to 10.849 GB versus the incumbent. Its 95% paired difference was −4.636 to −1.656 GB. The interval score difference ranged from −19.626 to +4.182 GB, including zero. Nominal 90% coverage was 89.24%. Median elapsed time fell from 22.43 to 5.04 ms. The adaptive control still won both losses at 9.903 and 61.473 GB but took 197.57 ms. No forecast replacement passed both the accuracy and request-cost requirements. One institution's aggregates with finer-grained capture gaps cannot establish cross-tenant generalization.

## Multiple roots and collective decisions

The [first study](multi_results.json) tested signed, energy and parent-interaction contrasts with shared maxima over all proposed graphs. Exact set recovery across 1,440 paired two-fault cases was 38.82% versus 27.99% for conditional residuals and 38.33% for Gaussian likelihood. The paired 95% difference versus likelihood spanned −1.18 to +2.22 percentage points. A call graph alone cannot establish causal edge direction.

The [second study](sparse_results.json) used a new generator and a new method. It screens quadratic terms using prior data, limits the influence of a single extreme point, accounts for shared fit error and tests both increasing and decreasing residual dispersion. All 16 paired lower endpoints for exact set recovery and micro F1 were positive for the specified mixture. Across two simultaneous faults the new method got **450/1,440** exact, versus **386** for the original and **380** for likelihood. Micro F1 was 0.699 versus 0.642 for both. Median elapsed time rose to 4.42 ms from 2.72 and 2.27 ms respectively.

| Two-fault family, 240 trials each | New | Original | Likelihood |
| --- | ---: | ---: | ---: |
| Linear braid | 107 | 111 | 97 |
| Heavy tails | 101 | 9 | 38 |
| Serial dependence | 10 | 17 | 16 |
| Nonlinear | 73 | 78 | 70 |
| Hidden driver | 97 | 102 | 94 |
| Uncertain orientation | 62 | 69 | 65 |

Heavy tails account for more than the entire gain over the original. The new method missed every exact set for serial late bursts. Under uncertain direction, the true bias source was selected in 0/80 trials and disputed in 68. With a hidden driver, 35/80 bias trials included a wrong selection. The 18/480 global-null alerts (bootstrap interval 2.08% to 5.63%) do not bound false attribution under actual faults. No promotion. An appropriate next test would separate identifiability from detection by scoring ambiguous sets under independent interventions and correlated observation errors.

Research references include [parent-based mean-shift localization](https://arxiv.org/abs/2612.09795), [measurement versus mechanism changes](https://arxiv.org/abs/2601.23026), [DoWhy distribution change](https://www.pywhy.org/dowhy/main/_modules/dowhy/gcm/distribution_change.html) and [bounded robust scores](https://www.statsmodels.org/stable/_modules/statsmodels/robust/norms.html). We use these as design inputs. No theorem from those procedures transfers automatically.

The [collective audit](collective_results.json) bounds retrospective performance from frozen confusion counts and pairwise disagreements. In OPS-Lite round two, all fused bits were zero together on nine injected and nine normal windows. Any deterministic decoder needs at least nine false positives to exceed three hits. Even adding the individual producer bits permits at most five hits at five false positives, below a prior comparator's eight. The next useful input is continuous evidence with timing, availability and shared provenance. Thresholded votes have already lost that information. The integer program uses [SciPy HiGHS](https://docs.scipy.org/doc/scipy/reference/generated/scipy.optimize.milp.html) and checks feasibility and optimality.

## Anomaly transfer

The signed square-root detector kept tail magnitudes and compared them to a delayed moving reference. Its [exposed development results](anomaly_dev.json) improved after exploration on three SMD machines. The [independent transfer test](anomaly_results.json) reversed the finding. Across 1,555,200 held observations and 228 episodes on three related physical stations, macro average precision was 0.306 versus 0.509 for the multivariate quadratic control. Strict event F1 was 0.243 versus 0.326 with 109 versus 132 hits and point false-positive rates of 0.301% versus 0.075%. CPU time fell to 1.09 from 52.59 seconds including repeated fits. Reject the faster detector. A delay computed only on detected episodes cannot compensate for misses.

The protocol excludes publisher interpolations from features and carries forward past observations. It counts new alert starts inside episodes without point adjustment. See [ECOD](https://arxiv.org/abs/2201.00382), [PyOD's implementation](https://pyod.readthedocs.io/en/latest/_modules/pyod/models/ecod.html) and [mTSBench](https://arxiv.org/abs/2506.21550) for background on tail scoring and comparative evaluation.

## Reproduction and custody

Run from the repository root with one BLAS thread. Each protocol records the source, transformation, chronology, controls and decision rule. Use a clean disposable output location for reproductions. Forecast scripts exclusively create local prediction files and result files. Preserve the archived receipts. CPU timings and files containing timestamps will vary. No private incident samples, live mutations or deployment credentials are required.

| Protocol | Module invocation with `python -m` | Local input |
| --- | --- | --- |
| [Tetouan](forecast_protocol.json) | `scripts.genesis3_independent predict`, then `score DIGEST` | `.venv/genesis3_independent.zip` |
| [Seoul](direct_protocol.json) | `scripts.genesis3_direct_grade predict`, then `score DIGEST` | `.venv/g3-seoul.zip` |
| [Australian regions](adaptive_protocol.json) | `scripts.genesis3_adaptive_grade predict`, then `score DIGEST` | `.venv/g3-replication.zip` |
| [Controlled power faults](anomaly_protocol.json) | `scripts.genesis3_power_grade predict`, then pass `DIGEST` as the sole argument | `.venv/g3-power.zip` |
| [First causal study](multi_protocol.json) | `scripts.genesis3_multi_grade` | Generated in memory |
| [Second causal study](sparse_protocol.json) | `scripts.genesis3_sparse_grade 8652f41cb23a28dc160aa99cc845f41dbf48af18df7c2502731e42620d4fced5` | Generated in memory |
| [Collective audit](collective_results.json) | `scripts.genesis3_collective` | Pinned aggregate reports from the previous round |
| [Bounded IT workload](window_protocol.json) | `scripts.genesis3_window_grade .venv/g3-bounded.csv .venv/g3-bounded.hours.csv` | Pinned measurement and clock members |
| [OpenSearch nodes](nodes_protocol.json) | `scripts.genesis3_nodes_grade` | Generated in memory |
