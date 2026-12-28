# W4 cycle-1 protocol, before CAL/HELD adjudication

## Hypothesis and falsification
Genesis I showed zero gauges mapped into native event input despite 281,234 raw gauge rows. This is not a rejected physical measurement at a collector: the experimental projected event adapter deliberately admitted only an explicitly named JVM utilization above 0.85; arbitrary producer-native scalar units cannot truthfully be mapped into a CPU/memory/error ratio or observed failure. Native triage saw bounded known log events, traces and existing domain inputs rather than the raw record budget of the historical experimental arms.

Drawing on the extraction/reasoning separation in [EviRCA, section III](https://arxiv.org/html/2609.19825v1), this experiment uses deterministic producer/service/descriptor/unit cards followed by offline statistical inference. This is not a replication of that LLM-based approach, its assumed known fault count, topology model or full-day reference.

One observed record can support multiple descriptors, but never additional independent producers. Cards use exact producer-scoped deduplication, source-bounded time, measured values, distinct descriptor identity and cryptographic lineage. Derived scores reference card digests. Unknown levels/statuses are omitted, not converted into successful requests; measured failure rates use known binary status denominators. Quantity units remain publisher-native. No failure, compromise, approval or response receipt is manufactured.

## Arms
- Historical population-pooled raw feature methods, frozen earlier implementation on new inputs; native Core-12 and Extended-19, actual graph and individual outputs run on the separately disclosed bounded measured event view. Native and raw comparisons do not support an equal-information attribution.
- New same-card pooled medians/quantiles, individual producer scores, fixed maximum, mean and majority. Matched to the service-conditioned card model.
- Service-specific, unit-specific robust bounded departure using at least two other healthy reference windows. For DEVelopment each paired case is excluded as a group, including its normal counterpart. Score = fixed 0.90 quantile of card departures by producer; rare binary status indicators use their observed fraction, not an uninformative q95.
- Regularized logistic meta learner fitted exclusively to those group-out-of-fold DEV scores. Fixed penalty, no hyperparameter tuning, missing family gets median DEV score (no missingness classifier). Output is a score, not calibrated risk.
- Dependence-aware fusion uses shrunk positive correlation of OOF paired ranking errors, downweighting correlated producer errors with fixed support shrinkage. No learned weights on CAL/HELD, no external LLM.
- Prespecified modality drop and nuisance row-count controls.

Independent W2 custodian owns 33 disjoint experimental cases (12 DEV / 9 CAL / 12 HELD pairs, three systems). Opaque IDs and unknown true labels stay separated; custody is internal procedural, not OS-enforced. One row per window, one resampling unit per paired case. For continuous arms, choose threshold only on CAL: maximize balanced accuracy then fewer false positives then higher threshold; null scores nonreferral, never accepted as a correct benign diagnosis. Native booleans fixed 0.5. Preserve per-arm exact support, per-system scores, paired F1 changes, CPU projection vs scoring, and no promotion absent meaningful superiority over same-card simple comparators. Do not retune Genesis I or new held outcomes.

## Current status
Source frozen before current new windows; scoped correctness controls are not empirical field qualification. Actual DEV/CAL/HELD status to be updated with independent receipt. All changes isolated in experimental namespace; runtime effect and production authorization unchanged.
