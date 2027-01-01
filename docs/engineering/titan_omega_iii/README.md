# Titan Omega III — native recovery and qualification

The starting checkout and remote main matched `72674bcce6f8334d3b32d4b16f1771b4dd174de8`. Only the Nezha aggregate was published. Local recovery found 303 cached trace minutes, 303 log minutes, 35 ITBench scenario directories and 21 November daily files. No completed full-window, November, admission-load or restart scorecard for Omega II was recovered. Measurements below came from this run on one Windows CPU host. The ranked models remain research-only. No new execution authority or release qualification follows from these results.

## Diagnosis

[Nezha evidence](nezha.json) uses the [public archive](https://github.com/IntelligentDDS/Nezha/tree/d8140101fdb4e7dfb60d3ef9f64706f382b68470/rca_data) at the same 101 known onsets. All cases were exposed. For the additional operation and log channels, separate records by timestamp and accumulate only pre-onset reference records within a day. Compare conditional rates of local structured errors and shortened operations losing observed children using one-sided binomial deviance. The score is a contrast, not a probability. The original ranker, including its reference limitations, remains the fallback. At inference the gate receives no fault class or target label.

| Top-1 hits | Frozen adaptive | Corrected candidate | Post-hoc removal of self-time veto |
|---|---:|---:|---:|
| All | 67/101 | 74/101 | 80/101 |
| Online Boutique | 49/56 | 50/56 | 51/56 |
| TrainTicket | 18/45 | 24/45 | 29/45 |
| TrainTicket return | 3/11 | 8/11 | 8/11 |
| TrainTicket exception | 0/13 | 0/13 | 0/13 |
| All return | 6/18 | 12/18 | 12/18 |
| All exception | 5/20 | 5/20 | 5/20 |
| Delay | 23/30 | 24/30 | 30/30 |
| CPU | 33/33 | 33/33 | 33/33 |
| Mean reciprocal rank | 0.7237 | 0.7831 | 0.8145 |

The corrected candidate gained seven cases and lost none against frozen adaptive. The descriptive 95% Wilson intervals are 56.7–74.8% and 63.9–80.9% respectively. The predeclared Online Boutique margin was one hit. The later ablation found six more delay hits by removing a veto that reused self-time already included in fusion. This is exploratory, below 80% overall, and unconfirmed on unseen systems. The local-origin channel alone reached 9/11 TrainTicket returns versus 7/11 for legacy logs. Other services showed exception markers on 12/13 TrainTicket exception cases, the expected service on just 2/13. A propagated report can outrank an unlogged origin. These traces have no direct RPC status or span kind. Origin identifiability remains unresolved.

The standalone edge ranker retained 30/30 delay cases after reprocessing 4,123,812 spans with matching input hashes. A duration residual is observationally compatible with either parent CPU or transport delay. No one-way measurement is inferred across unsynchronized clocks. Missing self-time is explicit for 2,377,181 spans. Exact means and counts use all retained observations. Tail estimates pool deterministic bottom-k hash samples across disjoint windows, with exact order statistics below the cap. Max-of-window tails are confined to the historical comparator. Cross-window reconstruction and unique trace deduplication across fragments remain unavailable. Overflow disables decomposition. A control with 100 values of 10 and one of 1,000 gives a pooled p90 of 10 versus the old 1,000.

The original trace comparison falls back to the day's first minute on 96/101 cases. It can overlap an incident. Its legacy metric fallback can also use later data. This is retrospective localization only. No unknown-onset continuous detection, alert-triggered generalization or causal certification was established. Import reachability and source inspection show no operational caller of this ranker. Without independently qualified transfer and provenance-bound operational span inputs, the service was left disconnected.

[ITBench evidence](itbench.json) covers all 35 scenarios from the [pinned IBM snapshot](https://huggingface.co/datasets/ibm-research/ITBench-Lite/tree/d0916b08ba421ce5e672e9ad68aa947d938dfef0). The original byte-range implementation processed about 2.14 GB. First and last timestamps bracketed the alert target in 30 trace and 15 log samples. In 25 cases per modality reference and incident ranges started at the same byte. Endpoints cannot prove full coverage. Of 31 labeled cases, alert baseline scored 4 strict and 11 service hits. Ownership mapping yielded 4 and 12, with service MRR 0.4705 versus 0.4544. Full fusion dropped to 1 and 5. Reject it. No unused scenario was found in either publisher snapshot.

## Disk forecasting

[November evidence](forecast.json) uses cached Backblaze 2025 data. Omega II's quantiles need not realize matching budgets, and counting positive rows can count a failure several times. The new replay uses available contiguous Q1–Q3 segments for fitting (all positive origins and a seeded 2% negative sample), October 1–7 origins for independent slope and intercept calibration, and November 1–18 origins with outcomes through the 21st. Earlier acquisition is confirmed. A prior prediction run cannot be excluded. This comparison uses a later chronological slice, with repeat devices allowed across periods. It is separate from the historical 10/45 trial.

Both models issue floor(population/1,000) warnings daily with no repeat inside a three-day horizon. Rank before revealing follow-up. Credit each failing device at most once, including failures without a reachable warning in the denominator. Missing follow-up without a recorded failure is censored for point metrics. Across 6,057,448 origins, 6,161 were censored and 532 observed rows were positive.

| Metric | Raw logistic | Transition logistic |
|---|---:|---:|
| Warnings | 6,048 | 6,048 |
| Unresolved warnings | 55 | 90 |
| Event recall | 44/220 (20.0%) | 53/220 (24.1%) |
| 95% Wilson interval | 15.3–25.8% | 18.9–30.2% |
| Credited hits per warning | 0.728% | 0.876% |
| Average precision | 0.02131 | 0.01293 |
| Brier score | 0.00008761 | 0.00008896 |
| Mean lead, detected events | 2.09 days | 2.09 days |

The transition head uses exact integer comparisons, including SMART 188 fields before float conversion, sensor availability and adjacent-day increases. Vendor encodings are not universally interpretable. Fourteen unique gains and five losses give an exploratory paired exact p of 0.064. The new head concentrates more eventual failures inside the budget while degrading ranking quality and calibration. Reject promotion. No competing-risk or long-history benefit is claimed. Wilson intervals treat cases as independent and may understate dependence.

## Production-path controls

[Native measurements](native.json) include all three repetitions per revision. The same local ASGI workload and isolated PostgreSQL 16 settings were used with archived Git source trees for historical revisions. Rates are means, latency is the mean of per-run p95 values. Revisions ran sequentially on a shared host, so machine load can affect comparisons.

| Workload | dfbae95 | 72674bc | Omega III |
|---|---:|---:|---:|
| Unique successful writes/s, c32 | 89.44 | 62.19 | 97.09 |
| Between-run SD, writes/s | 3.81 | 11.92 | 3.39 |
| Write p95, ms | 556.55 | 910.73 | 551.26 |
| Successful writes/s, c64 | 107.34 | 82.57 | 106.72 |
| Replay/s, c32 | 157.67 | 108.99 | 95.25 |
| Reads/s, c16 | 433.50 | 384.05 | 382.93 |
| Outbox ACK/s, four workers | 627.35 | 568.18 | 492.54 |

Each c32 run admitted 64/64. At c64 all runs accepted 96/128 and returned 32 busy responses. The c64 row removes the rejected fraction from raw request rates. All nine runs passed the lab fault controls and had zero duplicate claims or undelivered entries. The replay and outbox regressions remain open.

Both forced lock waits on 0065 left one recorded active incident after the only one finished. Underflow was silently clamped. The active predicate also omitted two lifecycle states. Migration 0066 rebuilds counts and the index, replaces the trigger and rejects identity changes and underflow. Fast admission takes a shared configuration lock before tenant and shard. A miss exits the transaction before redistribution takes the configuration row exclusively, then tenant and sorted shards. Rebalancing reads locked counters and changes only quotas. The API and staged task path use the same atomic CTE. A lowered limit blocks new admissions without evicting work. Rejection rolls back configuration changes, so all writers must use consistent settings. Arbitrary multi-row maintenance still requires coordination.

Drain writers before migration or downgrade. Rebuilding takes an exclusive incident lock and scans existing rows. Use a matching application version, with no mixed-version writers. Downgrading restores 0065 semantics including its limitations. No projector or monitor grants were added. The populated round trip verified one legacy counted row versus three correct active rows and no schema drift.

Terminating a process after the admission SQL and before commit left zero incidents, outbox rows, assignments, UI events, shard counts, tenant counts and rate usage. The sustained skew test ended with 300 in each, a 100-incident hot-tenant cap and 64/64 replays of one identity. Across processes, 24 same-key calls resolved to one incident, 10 unacknowledged claims were reclaimed and 45/45 distinct ACKs persisted. Availability was advanced explicitly in the disposable lab. Two separate simulator database restarts passed all six checks. The restored target now rejects an equal or lower fence while preserving exact effect replays.

Six synchronized processes originally let one tenant take both slots. Expiry also admitted a second owner during live work. A shared host directory now uses kernel locks for admission, ownership and computation. Drain old workers first and use a private local directory with consistent limits. Clock and PID are not ownership signals. The limit covers active computation, not idle resident pools. One Windows probe held 212 handles before and after 250 cycles and left zero child processes. A 50 ms timeout returned in 67.7 ms including cleanup. Cold success took 2,956 ms versus 20–21 ms warm. Late success is discarded, but synchronous spawn, IPC and cleanup preclude a hard response-time guarantee.

## Windows qualification

| Check | Outcome |
|---|---|
| Primary pytest with the pinned file run separately | 5,454 passed, 2 skipped, 13 warnings, 785 subtests, 719.27 s |
| Historical trajectory file with scikit-learn 1.8.0 | 5 passed, 5.30 s |
| Native isolated PostgreSQL and Temporal | 88 passed, 4 warnings, 247.40 s |
| Alembic | 66 migrations, one head, schema check passed |
| Python compile, Ruff correctness, Bandit medium/high | Passed, zero medium/high findings |
| Imports | Six contracts intact, zero cycles |
| Frontend | Production build, 72 Node tests, packaged accessibility and dependency rules passed. Runtime npm audit found zero vulnerabilities |

The first full runs exposed missing admission fields in the PostgreSQL inventory and stale head references in the live acceptance documents. After correcting those records, both complete suites passed. No acceptance rule or existing test was removed. The two unchanged Windows skips require POSIX trace-open semantics. Linux remains unverified in this run. Warnings include numerical warnings on extreme-value controls and test framework deprecations. No coverage percentage was measured.

## Reproduction

Use the project virtual environment on native Windows with repository root on PYTHONPATH. Keep all raw inputs and generated caches out of Git. The research scripts use existing local OpsBlazeCache inputs. Run the following as modules from the repository root.

- `scripts.omega3_nezha_observations` streams the pinned public minutes listed in the Omega cache. `scripts.omega3_nezha` scores their summaries and the legacy comparison.
- `scripts.omega3_forecast` runs the chronological forecast. File fingerprints hash the concatenated sorted file digests. No serial numbers or weights are published.
- `scripts.titan_omega2_itbench_fullwindow` defines the original range study. The recorded run used the frozen 72674bc parser with three concurrent downloads and local scenario checkpoints.
- `scripts.omega3_capacity_lab`, `scripts.titan_omega2_distributed_ha`, `scripts.titan_omega2_persistent_recovery` and the existing load suite use only disposable local infrastructure.

The diagnostics confer no approval or execution privileges. No production gate has been closed, no multihost availability was tested and no automatic action or schedule was enabled.
