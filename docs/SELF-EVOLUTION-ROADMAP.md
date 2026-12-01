# OpsBlaze self-evolution roadmap (post-V1)

This is an extension roadmap, not a change to V1 acceptance or G1–G6.
No external effects, live policy activation, autonomous permission changes,
customer telemetry sharing or self-modifying production code are enabled.

## Architecture decision

Retain Python, FastAPI, PostgreSQL, Temporal, React/TypeScript and OpenTelemetry.
Use typed, bounded strategy candidates rather than unconstrained generated code.
Avoid another orchestration runtime until a demonstrated need exists.

Research:
- Temporal durable AI integrations: https://docs.temporal.io/develop/python/integrations
- LangGraph durable graphs: https://github.com/langchain-ai/docs/blob/main/src/oss/concepts/products.mdx
- DSPy GEPA reflective optimization: https://dspy.ai/api/optimizers/GEPA/overview/
- Independent operational evaluation: https://www.microsoft.com/en-us/research/publication/aiopslab-a-holistic-framework-for-evaluating-ai-agents-for-enabling-autonomous-cloud/

## Evolution loop

Observe -> investigate -> independent outcome -> consent-scoped experience ->
failure reflection -> bounded candidate -> isolated evaluation -> independent
release review -> versioned policy -> monitored outcomes.

Keep source provenance, consent and revocation authoritative. Fresh evidence
always outranks a historical analogy. Separate training and evaluation custody.
Candidate generation cannot grant capabilities or change the release evaluator.
Retain the known-good strategy and reject regressions or insufficient evidence.

## First executable increment

`backend/evaluation/evolution.py` consumes paired A1-format simulator reports
from `backend/evaluation/local_benchmarks.py`. It compares the three existing
strategy arms, selects one strictly improving candidate from training data,
and checks the selected strategy on separate case IDs without reselection.

```python
from backend.evaluation.evolution import learn, evaluate

candidate = learn(training_report)
if candidate is not None:
    review = evaluate(training_report, validation_report, candidate)
```

Reports must have all three arms, matched case identities and expected decisions,
positive and negative cases, and measured probe counts. The module rejects
unsafe proposals, target changes, effect receipts, loss of previously correct
decisions, family probe-cost regression, and no improvement. Output is
review-only. No persistence, scheduler, external connector or activation is
implemented by this increment. Case-ID separation is not independent corpus
custody, statistical evidence, semantic deduplication or proof of generalization.
Repeatedly running the same A1 fixture set is not a valid independent evaluation.

Focused verification: `python -m pytest -q tests/test_evolution.py`.
Full native, exact-revision CI, actual benchmark efficacy and G4 remain required.

## Delivery order and acceptance

| Phase | Essential work | Acceptance |
| --- | --- | --- |
| 1 | Offline paired strategy learner | Reject unsafe, regressive, overlapping and forged candidate selections; never activate |
| 2 | Connect learner to repeatable disposable simulator runs; independent validation case custody | Recorded baseline/candidate measurements, fixed budgets, new cases, no effects |
| 3 | Tenant-local, consent-scoped reflective failure and lesson synthesis | Revocation and disputes invalidate derived artifacts; no raw untrusted instructions |
| 4 | Versioned causal observation model and applicability-aware skill library | Explicit unknowns, contradictory evidence, stale topology and source links |
| 5 | Candidate search across approved diagnostic strategies and bounded prompt variants | Novel incident holdout, cost/latency/accuracy and safety regression tests |
| 6 | Evolution audit in existing Operational Memory workspace | Explain candidate evidence, rejection, evaluation and lineage, no activation control |
| 7 | Startup read-only product pilot | Trusted monitoring integrations, isolated customer onboarding, security review, measured investigation time and support cost |
| 8 | Commercial operations | Entitlement and usage accounting, billing sandbox, support, privacy and retention documentation |
| 9 | Qualified policy release | Existing G1–G6 and independent approval, rollback and monitored canary evidence |

Validate willingness to pay with small Kubernetes-based SaaS teams before broad
integration or billing investments. Prioritize read-only alert investigation
and evidence-backed diagnosis. Keep production action capabilities outside
unqualified pilots. No claims of self-evolving intelligence until independently
measured performance improves on unseen cases over successive generations.
