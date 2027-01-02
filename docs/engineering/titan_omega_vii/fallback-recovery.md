# Known fallback and required-operation separation

Scope: offline synchronous trace ranking; not operational causal certification.
Baseline: b318bdfedfb7c280f048b4f7ed6ae81be667d21e.
UI/backend consolidation: 9fc19ea723bb9c7c31244c012fad90eb98466cfb.

Independent reproduction used actual CPython JSON decoding with 24 clean requests
and 24 incident-period requests (12 failing mandatory second parses). Grouping
all same-route siblings incorrectly erased 12 directly propagated ERROR spans
and changed the ranking from decoder to caller. The new default keeps raw
observations. Explicit complete, locally observed fallback groups only project
failed attempts when the caller observes a return; conflicting propagation,
partial evidence, overlapping intervals, wrong parent or order cannot suppress
a failure. No group metadata is derived from benchmark truth.

Verification:
* 159 targeted Python controls passed (includes 30 retry/local translation tests).
* 24/24 independent controls using real frozen CPython traces passed, including
  required-pair ranking, clean optional fallback, direct/explicit/suppressed
  exceptions, malformed groups and missing continuity.
* The disclosed 256-pair IPv4/IPv6 network/interface evaluation ran with the
  fixed grader: fault attribution credit 110/128 raw primary ranking versus
  128/128 with explicit observed fallback groups; leaf ranking 128/128 in both.
  All 128 healthy/workload-shift controls had no referral in either arm.
  This is not an unseen population or an unrestricted accuracy claim.
* Prediction and grade digests remained identical across the two candidate
  executions; the final structural digest also binds the invocation plan.

Reproduce with the project test environment:
```sh
python -m pytest -q tests/test_local_retries.py tests/test_local_translation.py
python -m scripts.omega7_retries
```

The fixture uses only an always-on in-memory SDK; the calling process's
ambient sampler no longer silently removes benchmark spans. No runtime
external inference or production tracing configuration was changed.
