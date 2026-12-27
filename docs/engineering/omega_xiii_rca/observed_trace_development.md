# Blind observed-span development comparison

The legacy multimodal comparator includes client-inferred Telecom peers. The opt-in measured
path never treats a remote peer name as a measured server error or duration. A parent/child
identity can describe topology without proving a blocking call. Latency and propagated error
counts use overlapping measured intervals; inclusive parent time minus the union of clipped
children is **observed residual wall time**, not proof of CPU consumption or fault. Missing
children, asynchronous instrumentation, and cross-host clock skew can still bias it. Exact
duplicates are de-duplicated; contradictory identifiers and ancestry cycles are quarantined.
Unknown status is not a negative error observation. Reaching the row budget leaves the unseen
remainder unknown. None of these summaries grants response authority.

The [OpenTelemetry tracing specification](https://opentelemetry.io/docs/specs/otel/trace/api/)
distinguishes a client span from a remote server span. The
[RPC semantics](https://opentelemetry.io/docs/specs/semconv/rpc/rpc-spans/) explicitly allow
a client library to supply a synthetic status. The Jaeger implementation discussion
[on overlap and follow-from self time](https://github.com/jaegertracing/jaeger-ui/issues/1263)
also distinguishes timing from parentage. Our residual calculation is not a full critical-path
analysis. The shortlist comparator is the pinned RCAEval BARO implementation already registered in
`rcaeval_baro_source.json`, not an end-to-end anomaly detector.

## Reproduction

Both methods get the same source-day, held-open candidate roster, metric/log observations and
pre/post retention windows. The catalogue contains only anonymized case ID, time and system.
Outcomes must be joined separately, after prediction artifacts are hashed. The development
cohort is 21 Bank incidents on 2021-03-09 plus 7 Telecom on 2020-05-26, not the older 43
multimodal incidents, and not an independent external or protected holdout. Raw telemetry and
ground truth are never written into Git. Known onset means these are conditional localization
comparisons, not fault detection or field efficacy. The input hashes and sizes are in
`observed_trace_dev_inputs.json`. Do not accept partial dates, absent modalities or altered
candidate sets; do not substitute the secondary ablation for the full date.

```sh
python -m scripts.replay_observed_trace_rca DATA CATALOGUE Bank bank_predictions.json
python -m scripts.replay_observed_trace_rca DATA CATALOGUE Telecom telecom_predictions.json
python -m scripts.replay_trace_dev_metric_ablation DATA CATALOGUE PINNED_RCAEVAL metric_only.json
```

`DATA` contains `Bank_2021_03_09/` and `Telecom_2020_05_26/` with the listed basenames.
The third comparison uses only the five metric objects, the previously pinned upstream
implementation, and the same 28 incident IDs; its rosters can differ from multimodal rosters.
Ordinal confidences are not calibrated probabilities. No method is promoted.
