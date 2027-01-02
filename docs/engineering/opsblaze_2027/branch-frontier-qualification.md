# Multi-root branch evidence under incomplete telemetry

2027-01-02, baseline `21d62352f1341bd26c7abc905e37f2d852b0f814`.
This is an offline, read-only evaluation capability, not an external incident
certification, production connector, or remediation permission.

## Architecture red team and research

- [Beyond Fault Localization (2026)](https://arxiv.org/abs/2608.21310)
  studies agent investigation trajectories and distinguishes correct endpoints
  from the evidence supporting them. A useful incident investigator has to
  disclose what was observed, what was missing, and whether the inference
  still follows. We add per-plan evidence counts, conditional change bounds,
  withheld comparison reasons, and the next evidence needed.
- [TORAI (2026)](https://arxiv.org/abs/2604.13522) addresses multi-source
  investigation with black-box services and missing traces. A missing span is
  not a negative observation. [OpenTelemetry's trace model](https://opentelemetry.io/docs/specs/otel/trace/data-model/)
  distinguishes missing spans, links, and sampling; a trace identifier does
  not establish a complete parent hierarchy.
- [MoCE (NSDI 2026)](https://www.usenix.org/conference/nsdi26/presentation/harsh)
  describes context-specific hypotheses and reusable computation. We reuse
  the existing normalized span parser, synchronous request validator and
  conditional-tail computation instead of adding another model provider.
- [Sage](https://research.google/pubs/sage-practical-scalable-ml-driven-performance-debugging-in-microservices/)
  emphasizes dependencies and cascading QoS violations. The earlier native
  endpoint scorer compared one deepest supported location per request; this
  inherently loses simultaneous failures on unequal-depth branches. A
  branch-aware observed frontier is a better investigative object than a
  single score. Neither approach alone proves physical causal responsibility.

## Implemented correction

`backend/evaluation/branch_frontier.py::assess_branch_frontiers` accepts
observed span rows and an independently established, pre-execution fixed
request-plan inventory for each time window. It normalizes the planned
tree independently of trace-local span IDs, matches only comparable plans,
and rejects contradictions and out-of-inventory records. An inventory is
additional information; the caller must establish its authenticity, isolation,
and version. A hash alone proves neither.

A complete request must contain every planned span with an explicit outcome
and valid synchronous ancestry/timing. Missing spans, absent requests, unknown
span outcomes and invalid synchronous traces are counted separately as
censored requests. The inferred failure frontier retains every observed leaf
along uninterrupted marked-error chains, irrespective of branch depth;
counts are deduplicated per request and service.

For each candidate the reference and incident denominators are the expected
requests rather than just complete traces. With observed endpoint counts
(b,a), expected counts (N_0,N_1) and censored counts (u_0,u_1), the
difference interval is

```
[a/N1 - (b + u0)/N0, (a + u1)/N1 - b/N0]
```

Require a strictly positive lower bound and a least-favorable conditional
tail, corrected across all declared site comparisons. A non-entry endpoint
must also exceed its handled-error background within the incident window.
The association screen pessimistically counts missing observations as
possible failed negatives and healthy positives; exhaustive small-case
controls check this conservative envelope. Scores assume independent
requests and fixed comparable call plans; they are screening results, not
probabilities of a causal origin. Neither flat zero nor no supported
candidate means the system is healthy. Missingness and background ambiguity
produce an evidence request, not claimed exoneration.

## Matched controlled execution

The generator was frozen before implementing the alternative:
`535b3a091a9c044ce8915728d531e672a2d731823e57dbb67f56247990db9191`.
Original actual observation receipt SHA-256:
`f2878772b071ad4ccb037a3a081e71957de38b2315963ee058815f628fe9d6a0`.
The portable script retains the design (with formatting, scope and output
handling changes) and can repeat genuine local CPython JSON and TOML parser
calls. Each request exercises two branches at different depths plus a
handled-noise branch. The fixed roster is recorded before each call.
Cases use local malformed parser inputs solely to induce expected functional
errors, not third-party vulnerability inspection.

40 paired cases (10 fixed scenario families, 4 repetitions with shuffled
raw rows and newly measured timings), 6,400 requests and 19,200 actual
parser invocations. Both methods receive the same retained raw rows;
the branch method also receives the predeclared plan inventory and explicit
outcomes. This is a scoped additional-evidence comparison, not a claim of
same-information model superiority or unseen production accuracy.

| Metric | Native changed endpoint rank | Branch frontier |
|---|---:|---:|
| Complete candidate-set matches (including controls) | 16/40 | 32/40 |
| Exact simultaneous fault-set matches | 0/24 | 16/24 |
| True candidate sites | 28/56 | 40/56 |
| False candidate sites | 0 | 0 |
| False-negative candidate sites | 28 | 16 |
| Healthy/background-shift controls correctly empty | 8/8 | 8/8 |

The alternative abstained on eight severe-censoring cases rather than
inventing a complete set. It retained 656 censored requests in the declared
denominators. No causal certificates or actions were emitted. The four
repetitions are not independent topology families. Candidate set precision
was 100% observed on this fixture only; recall was 71.43%, not universal
root-cause accuracy. The legacy evaluator remains unchanged.

Run:

```sh
python -m scripts.qualify_branch_frontiers --output-dir /outside/repo/new-evidence
python -m pytest -q tests/test_branch_frontier.py tests/test_failure_origin.py
```

Further priorities: qualify dynamically changing topology and direct
error-continuity observations, support source-bound full-roster receipts,
account for correlated requests and test real multi-service deployments. A
fault on an ancestor that also propagates a failing child may remain hidden;
a shared upstream cause can still create multiple observed endpoint changes.
Do not promote these candidate sets to a production causal decision or
permission to act.

Local qualification: 243/243 targeted tests passed, including the new
branch-frontier adversarial controls, legacy request-level scoring, local
retry and adaptive-investigation regression cases, monitoring projection,
authorization and OpenAPI contracts. The first legacy telemetry test run
inherited a sampling configuration and failed three tests because the
in-memory exporter received no spans; the local qualification reran with
`OTEL_TRACES_SAMPLER=always_on`. The first candidate censoring-reason
checks exposed a missing reason-counter update; that defect was corrected
and the full targeted selection rerun. The final portable live run
reproduced every aggregate and all censoring reasons reconciled exactly.
Import analysis found no cycles; hosted CI and production gates remain separate.
