# Failure attribution and backend reliability

From `67d4effb62556b498f4926b2a7ac3affc22f53ab` on native Windows with Python 3.12.10. One operator. The **runtime changes** protect incident admission, delivery acknowledgements and read-only health observations. The **localization experiments** are offline. They do not change default rankings, approvals, effect delivery policy or production gates.

## Runtime findings

- A diagnostic failure could abort admission or interrupt acknowledgement after delivery. The SDK boundary now isolates span setup, attributes, status, teardown, identity lookup, peer revision and counter operations. The application runs outside the suppression boundary. Configuration validation still fails closed. Stage-only warnings are bounded. Tests exercise actual admission replay, single and batch dispatch, failed delivery remaining leased, original exceptions and cancellation. This covers provider exceptions. A synchronous provider that blocks indefinitely can still stall its caller.
- Tracing discarded every escaping exception. A recorded span now carries only the ERROR status for an escaping ordinary exception, with no exception payload, type, stack, event or description. A handled child can have ERROR while its parent remains UNSET. Cancellation is preserved. UNSET carries no assurance of success. The evaluator recognizes explicit STATUS_CODE_OK and STATUS_CODE_ERROR while leaving ambiguous numeric enums unknown. See the [OpenTelemetry error guidance](https://opentelemetry.io/docs/specs/semconv/general/recording-errors/).
- The health reader accepted contradictory or ill-typed signals alongside a good field. An escaped unpaired surrogate could also abort evidence generation. A shared strict decoder rejects duplicate keys at any depth, non-finite values, excessive nesting and invalid Unicode. Invalid companion fields now yield unknown health on HTTP 200. An observed HTTP 5xx remains evidence of degradation. Unusable source times and invalid size or deadline budgets are rejected.
- A local transport setup timeout looked like a remote outage. It now yields unavailable evidence. Repeated synchronous certificate loading also blocked the loop. The shared object is the default verification context, loaded in a worker thread on first use. Requests keep separate clients with redirects and environment proxies disabled. Refresh the process to pick up a changed certificate bundle. A cancelled wait does not stop certificate loading already running in a thread. See [HTTPX TLS configuration](https://www.python-httpx.org/advanced/ssl/) and [Python SSL contexts](https://docs.python.org/3/library/ssl.html#ssl.SSLContext).

### Probe cost

[Loopback measurement](probe.json) used a new interpreter for each version and the loopback server from `test_defensive_runtime_hardening`, serving HTTP 200 with status ok. Run 21 sequential `fetch_bounded_json` calls at a two-second deadline. Time calls using the performance counter and sample loop progress with a five-millisecond sleep. The first call is cold. Report the median and 19th order statistic of the remaining 20. Both returned 21 valid responses.

| Milliseconds | Base | Revised |
| --- | ---: | ---: |
| Cold | 422.02 | 573.71 |
| Warm median | 335.77 | 2.44 |
| Warm p95 | 368.87 | 3.21 |
| Largest heartbeat gap | 419.60 | 97.30 |

This is one local HTTP comparison under concurrent test load. Cold time regressed. It measures client creation and loopback work, with no TLS handshake or production throughput measurement.

## Where the information disappears

The prior [TrainTicket analysis](../titan_omega_iv/README.md) showed that a lost checkpoint could expose a missing branch. Filtering one logger could mimic the same observation. The [same-input replay](replay.json) verified both earlier input and baseline manifests. Across the two already exposed parser studies, loss found 30/64 and 15/64. Requiring simultaneous gain and loss found 48/64 and 16/64. Positive activation found 48/64 and 32/64, tying a simple gain comparison. It reduced referrals on selective deletion from 32/32 to 0/32 in each study, as did the earlier two-sided comparator. Some failures are invisible to Python line sets. The cached TrainTicket trace schema lacks per-span status. No new TrainTicket accuracy claim is possible from these experiments.

For new local trials, the in-memory SDK observes real exceptions under generated nested operations. The generator permutes names and location, then sends the same exported spans to each method. A request requires one root, consistent identifiers, connected parents and temporal containment. Detectable orphans are excluded. Invisible missing leaves can remain. The comparison assumes a single source, tenant and instrumentation version. The harness supplies that isolation.

The new method counts each request once, traces uninterrupted ERROR chains from the entry and tests which downstream markers are enriched relative to other requests on the same route. It compares the distribution of the deepest unambiguous supported endpoints before and after. The one-sided hypergeometric tails are numerical ranking signals. Selection, dependence and missingness preclude a calibrated probability or causal certificate. Ties between leading services abstain. All fault windows stay in the denominator. Simple methods share the same input filter and receive fractional credit for ties.

### Matched comparisons

The [first protocol](protocol.md) preceded the nested trial. All later experiments are exploratory, with fresh seeds for each comparison. Each row below uses only its own population. Control counts are referrals for the candidate in that row. Ranking baselines can have different decision rates.

| Local experiment | Strongest simple method | Earlier candidate on those inputs | Candidate | Control referrals |
| --- | ---: | ---: | ---: | ---: |
| [Nested parser failures](nested.json) | Conditional depth 200/200 | — | Entry increase 191/200 | 0/80 |
| [Chronic failures](background.json) | Conditional depth 104/192 | — | Entry increase 156/192 | 0/96 |
| [Replacement faults](endpoint.json) | Conditional depth 121/192 | Entry increase 109/192 | Pooled endpoint 163/192 | 2/96 |
| [Separate periods](separate.json) | Conditional depth 122/192 | Pooled endpoint 167/192 | Separate endpoint 188/192 | 0/96 |
| [Two fixed plans](paths.json) | Leaf change 96/192 | Separate endpoint 106/192 | Matched plans 141/192 | 0/96 |

The first method lost on rare faults, 31/40 versus 40/40. The first run also excluded 6,391/38,400 fault requests and 1,915/15,360 control requests, including deliberate losses. Converting shared boundaries between seconds and microseconds could incorrectly reject valid nesting. Later runs allow floating representation error. A one-nanosecond real overrun in the regression fixture is still rejected.

An aggregate entry increase cannot detect substitution at constant total failure rate. Pooling old and new observations can also make an unrelated cleanup error appear associated with a failure when both increase over time. Estimating background rates separately corrected this on the new matched comparison.

| Separate-period trial | Entry increase | Pooled | Separate |
| --- | ---: | ---: | ---: |
| Independent | 48/48 | 48/48 | 48/48 |
| Replacement | 0/48 | 46/48 | 46/48 |
| Missing spans | 48/48 | 30/48 | 48/48 |
| Weak signal | 12/48 | 43/48 | 46/48 |

Separate periods yielded 188 correct referrals and four abstentions. The gain over pooled was 10.94 percentage points with a within-group paired 95% bootstrap interval of 7.29 to 15.10 points from 5,000 draws. Both had zero control referrals. Conditional depth referred all 96 controls. The comparison excluded 1,984 requests across 192 fault pairs of 96 requests per period. Median and p95 collection plus scoring were 6.72 and 9.98 ms.

For predetermined, fully observed request plans, matching call sets removed a traffic composition error. Changing only the fraction of high-risk requests dropped from 48/48 false referrals to 0/48. Recovery of minority-route failures rose from 11/48 to 47/48, shared worker failures from 47/48 to 48/48 and deterioration on the high-risk path fell from 48/48 to 46/48. All methods misattributed all 48 tightly coupled cleanup failures. Matched plans gave 141 correct, 49 incorrect and two abstentions, a gain of 18.23 points over separate periods alone with a paired interval of 14.58 to 21.88. Median and p95 were 8.61 and 14.45 ms. Conditioning on plans that can change because of the failure risks hiding an early return. This option requires independent knowledge of the plan.

The first fixed-plan run counted exclusions against 192 requests instead of 384. The corrected run counts observed trace identities. Repeating identical seeds left the prediction digest and every group score unchanged. Zero requests were excluded. The corrected run provides the receipt and does not count as additional data.

### What the status cannot identify

A reproducible pair in `test_omega5_outcomes.py` has identical request features for a propagated child error and a recovered child followed by a different parent failure. No rule on those features can always distinguish them.

- [Pending exception flag](pending.json) rejected. Filtering all errors that began under an active exception fixed 48/48 cleanup errors but lost all 48 genuine handler failures.
- [Synchronous two-call experiment](continuity.json) compared the exception leaving the parent with the child instance and its explicit cause. References were transient within one local call and cleared on exit. Only Boolean comparisons went to the in-memory exporter. Status alone scored 192/288. Identity alone also scored 192/288. Identity or direct explicit cause scored 240/288, matching the simple leaf rule given that additional evidence. It recovered all cleanup and recovered-child cases but failed 48/48 opaque wrappers that concealed their cause. All had 0/48 stable referrals. These are controlled mechanism tests with repeated constructions. They do not establish independent cross-service transfer. No exception linking was added to runtime tracing.

## Reproduction

Run from the root with the project virtual environment. The scripts write aggregates under ignored `.venv/o5`. Use an interpreter without another line tracer for replay.

```text
python -m scripts.omega5_replay
python -m scripts.omega5_score
python -m scripts.omega5_background
python -m scripts.omega5_background --endpoint
python -m scripts.omega5_background --separate
python -m scripts.omega5_background --paths
python -m scripts.omega5_pending
python -m scripts.omega5_pending --continuity
```

Receipts retain run-time source hashes. Earlier runs predate later refinements including float handling, instrumentation isolation, restored counter access and extra experiment modes. Live span timing changes input hashes. Exact historical timing is unavailable. Resampling describes variation within each local design. No external release corpus, private telemetry, hosted inference or production actions were used.

## Windows verification

The first broad run hit an HTTP header timeout. A second caught a removed counter helper in the listener test. Both were fixed without changing those tests. A sandboxed subset could not create a temporary hardlink. The native rerun exercised it successfully.

- The main native run passed 5,507 tests with two POSIX-only skips and 785 passing subtests. The five historical forecast tests passed separately with scikit-learn 1.8.0. The isolated PostgreSQL and Temporal run passed 88/88 including migration checks. A fixed-plan regression added after main collection passed in both the focused and coverage runs. Existing deprecation and numerical warnings remain.
- A focused 74-test run measured 395/460 statements and 146/170 branches across failure_origin, strict_json, bounded_http, telemetry and trace_identity. This leaves gaps, especially exporter startup and shutdown. These figures do not measure full-suite or repository coverage.
- The frontend build, 72 Node tests, packaged accessibility checks, dependency boundaries and runtime dependency audit passed. All six Python import contracts held. No cycles, qualification contradictions, medium or high Bandit findings or Bandit scan errors appeared. Compilation and required Ruff checks passed. Broader style checks still report three existing items in read_only_collectors and prometheus_alerts.

External production qualification, Linux-specific tests and live incident transfer remain open.
