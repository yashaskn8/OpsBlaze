# OpsBlaze 2027 — evidence-first incident intelligence

Reviewed 2027-01-02. Product direction: a local, deterministic and auditable
incident-investigation/recovery rehearsal engine, not a chat interface that
guesses causes. This is a research and development plan, not an enterprise
deployment approval or an assertion of market superiority.

## Primary-source evidence, prioritization, and implications

| Priority | Industry evidence | OpsBlaze implication |
| --- | --- | --- |
| P0 Evidence-led investigation | [Datadog Bits investigations](https://docs.datadoghq.com/bits_ai/bits_investigation/investigate_issues/) form and revise hypotheses with telemetry evidence. [Azure SRE Agent response plans](https://learn.microsoft.com/en-us/azure/sre-agent/incident-response-plan) route incidents to relevant investigation plans. | Schedule mandatory source checks before optional discriminating queries. Show which evidence obligations are unfulfilled and why a conclusion is withheld. First implementation in this wave; see the matched qualification below. |
| P0 Multi-root and blast-radius reasoning | [Dynatrace RCA concepts](https://docs.dynatrace.com/latest/intelligence/root-cause-analysis-concepts) uses transaction topology and event context rather than metric similarity alone. [OpenTelemetry trace data model](https://opentelemetry.io/docs/specs/otel/trace/data-model/) distinguishes parent identities, links, incomplete traces and sampling. | Reuse native interval-union and causal graph components, distinguish local vs propagated delay; retain simultaneous causes. Next step: qualified fresh multi-service trace populations and versioned topology provenance. Do not assume a missing span means a service did not execute. |
| P0 Telemetry sufficiency | [OpenTelemetry telemetry completeness](https://opentelemetry.io/docs/concepts/instrumentation/telemetry-completeness/) describes workflow counts independent of trace sampling and delayed collection. [Metrics data model](https://opentelemetry.io/docs/specs/otel/metrics/data-model/) specifies resource identity, temporality and explicit missing samples. | Establish explicit expected observation inventories, count reconciliation, clock windows, stale/missing/source-conflict controls and abstention. Do not infer clean health from silence or a sample count alone. |
| P1 Evidence economics | [Honeycomb query results](https://docs.honeycomb.io/reference/honeycomb-ui/query/query-results) compares selected and baseline event populations. [OpenTelemetry sampling](https://opentelemetry.io/docs/concepts/sampling/) emphasizes representativeness and cost. | Select discriminating evidence within a fixed read-only cost budget; report incomplete evidence and per-family performance. Add propensity/coverage and cost-aware calibration only with correctly labeled data. |
| P1 Governed recovery | [Azure SRE Agent run modes](https://learn.microsoft.com/azure/sre-agent/run-modes) separates reviewer-approved actions from autonomous execution. [Datadog Bits Autonomous Operations](https://docs.datadoghq.com/bits_ai/bits_autonomous_operations/) uses scoped guardrails and post-action verification. | Preserve exact-plan authorization, typed simulator effects, independent postconditions, replay and rollback. Real-target writes stay disabled. Compare proposed recovery options against matched isolated replay, never treat a suggestion as approval. |
| P2 Learning from outcomes | [Datadog knowledge sources](https://docs.datadoghq.com/bits_ai/bits_investigation/knowledge_sources/) describes prior-incident context and operator feedback. [Google reliability investigation guidance](https://google.github.io/building-secure-and-reliable-systems/raw/ch15.html) highlights evidence and investigation discipline. | Reuse versioned, consent-scoped validated outcomes and test whether retrieval improves held-out decisions. Correlated or stale memory is a prior, not verification. |

Competitive differentiation is a testable direction: deterministic evidence requirements,
bounded probe economics, auditable partial identification, and counterfactual
rehearsal with authorization and independent outcomes. Existing products already
offer combinations of investigation, remediation and evidence; no uniqueness claim
follows from this comparison.

## First practical capability: evidence obligation scheduling

At the previous qualified commit `e0fccd1102f61d424584e15512591cbc94d35e94`,
the finite-horizon planner optimized discrimination while the final decision
separately required particular observations. The plan could spend budget on
a cheap optional discriminator and later discover its required witness was
unaffordable. With mandatory observations, collect them before discretionary
ones, then use the existing budgeted discriminator on the remaining candidates.
A required health probe is prioritized for incident triage. Failed reads retain
their cost, do not become negative evidence, and cannot authorize a proposal.
The actual RepoLens read-only monitoring integration now returns a structured additive receipt describing required, observed, unmet and unknown
probes, together with decision guards. Legacy strategies with no required
probes keep their scheduling behavior. No permission or mutation path changed.

### Matched evaluation

The development population was frozen before implementing the correction:
120 finite model families, six hidden-target selections each, two mandatory
and four optional probe types with differing costs and ambiguity. The complete
model library is supplied to both methods, not the selected target.
Frozen original generator SHA-256:
`50b73c021bdd2330953fbf86f9046b79d2fe8f98ac8a1c8f3ab8a4e6273263b9`.
The portable script reproduces this same generator and adds separate scoring
oracles which are never used to choose probes.

| Metric | Previous | Candidate |
| --- | ---: | ---: |
| Correct fault decisions (out of 480) | 139 | 322 |
| Correct abstention (out of 240) | 240 | 240 |
| Overall model decision correctness (out of 720) | 379 | 562 |
| Incorrect proposals | 0 | 0 |
| Budget violations | 0 | 0 |
| Total cost units | 1,984 | 2,395 |
| Total probes | 1,615 | 1,650 |

183 previously missed cases recovered, with no baseline-correct cases lost.
Higher realized cost is expected when gathering mandatory evidence rather
than abandoning a diagnosis. The per-case budget was unchanged. An optimistic
per-instance oracle that can select a separately optimal subset can identify
326/480 faults; enumeration of feasible joint decision trees finds a maximum
of 324/480. The candidate achieves 322/324 of that finite-model ceiling.
The local targeted regression selection passed 200/200 tests, including adaptive
strategy, RepoLens live-integration, monitoring reads, retry attribution and API
authorization/OpenAPI contracts. Hosted CI and full-suite results remain separate.
This is **not** real-world incident or unseen accuracy, and 158/480 injected
fault-model cases still abstain. No rule, threshold, or score was relaxed.

Run from a qualifying source checkout:

```sh
python scripts/evaluate_required_evidence.py .
python -m pytest -q tests/test_required_evidence_planning.py tests/test_adaptive_intelligence.py tests/test_repolens_integration.py
```

For a before/after comparison pass a separate read-only checkout of the baseline
as the first argument. All data are controlled hypothetical diagnostic signatures,
not external infrastructure. Results do not establish a production SLO, calibrated
causal confidence, or generalization to arbitrary systems.

## Subsequent capability: branch-frontier evidence under missing telemetry

See [the architecture red-team, implementation and matched qualification](branch-frontier-qualification.md).
The read-only candidate now preserves distinct observed failure branches
and bounds changes against independently declared but missing observations
rather than silently dropping them. Production causal certification remains disabled.

## Subsequent capability: adaptive partial counterfactual repair frontier

[Research, implementation and matched replay qualification](counterfactual-repair-frontier.md).
The evaluator now separates verified minimal substitutions from all possible
ones, supports interactions of width three and prioritizes the next local
comparison using measured restoration footprints. It does not equate a
local repair with a physical root cause or grant effect authority.
