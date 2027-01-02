# Exception continuity and controlled replay

**Decision — offline evaluation only.** On Windows, starting from `6a391ddfd2d8d0ccc3b1f5098cee489d25101fb0`, both previously exposed zero-hit groups reached 48/48. The new observer beat the previous comparison on fresh local controls but lost to a simpler context rule on a different construction. There is no change to production instrumentation, default ranking, approvals, external collection or execution. No operational incident corpus was used.

## Failure analysis

1. **Cleanup.** The old reconstruction followed the deepest statistically associated ERROR. If a caught cleanup error always coincides with the original fault, more requests reinforce a wrong attribution. In the failing construction the cleanup exception may refer back to the original exception during unwinding. Following the direction from the error leaving the parent toward its antecedents excludes this caught child.
2. **Opaque wrapping.** The old two-call experiment kept identity and the immediate explicit cause. Python can preserve the previous exception in context even when the display suppresses it. See [Python exception context](https://docs.python.org/3.12/library/exceptions.html#exception-context) and [PEP 415](https://peps.python.org/pep-0415/). A context can also arise from an unrelated failure while handling another exception. It is not a causal guarantee.
3. **True information loss.** An exception raised after leaving a handler may have no surviving reference. An unrelated handler failure and an implicit translation can both have ordinary context. The passive observations cannot reliably separate these cases. A missed link is not proof that a child recovered.

[ExceptionFrame](../../../backend/evaluation/exception_flow.py) observes synchronous scopes in a dedicated in-memory evaluation. It checks identity, explicit cause and context over a bounded chain, giving precedence to the explicit cause. It retains references to at most 32 direct failed children per open scope and clears them when the parent exits. References can temporarily retain their traceback graphs. It never exports an exception object, message, traceback, memory address or type. Reused exceptions, cycles, groups, excessive depth, invalid keys and overflow cannot silently produce a positive link. Unsupported links between failed spans invalidate the comparison. The adapter needs complete spans, a single isolated source and one synchronous call stack. It is unsuitable for interleaved tasks or distributed spans.

The comparison uses copies of the observations, preserving the unmodified statuses. The strict arm accepts identity and explicit causes, the context arm also follows ambient context, and flow accepts suppressed context while declining paths through ordinary ambient context. Suppression is a hypothesis about translation. Every arm uses the same Omega V ranker, plus a simple leaf-change control on the same evidence. A filtered child can still leave an incorrect parent ranking. No rank is a certificate.

## Reproduction of exposed cases

The previous generators, seeds, denominators and scores are checked before producing [fixed-plan](paths.json) and [two-call](pair.json) receipts. For the two-call experiment the strict projection also matches the previous linked observations row for row.

| Original challenge | Status | Strict | All context | Flow |
| --- | ---: | ---: | ---: | ---: |
| Coupled cleanup | 0/48 | 48/48 | 48/48 | 48/48 |
| Suppressed wrapper | 48/48 | 0/48 | 48/48 | 48/48 |
| All fixed plans | 141/192 | 189/192 | 189/192 | 189/192 |
| All two-call faults | 192/288 | 240/288 | 288/288 | 288/288 |

Flow made zero referrals on 96 fixed-plan controls and 48 two-call controls. On fixed plans a simple leaf comparator with the extra evidence recovered 192/192 but referred 44/96 controls. The main gain comes from the extra observation. Raw status already won on suppressed wrapping in isolation.

## Fresh local cases

[Protocol](protocol.md) and [baseline](baseline.json) preceded the candidate. [Fresh receipt](fresh.json) confirms the same structural hash and original predictions after instrumentation. The structural comparison removes only live clock values. Timed hashes vary. The generator exercised real SQLite constraints, decimal conversion and UUID parsing with shuffled roles, varying nesting and correlated sibling failures. Each arm received 400 fault pairs and 80 controls, with 72 requests per period.

| Origin | Status | Strict | All context | Flow |
| --- | ---: | ---: | ---: | ---: |
| Cleanup | 0 | 40 | 40 | 40 |
| Suppressed translation | 4 | 0 | 40 | 40 |
| Explicit cause | 0 | 40 | 40 | 40 |
| Direct propagation | 5 | 40 | 40 | 40 |
| Recovered child | 0 | 40 | 40 | 40 |
| Handler itself fails | 0 | 40 | 0 | 40 |
| Multiple wraps | 4 | 0 | 40 | 40 |
| Unrelated suppression | 0 | 40 | 0 | 40 |
| Detached translation | 1 | 0 | 0 | 0 |
| Implicit translation | 2 | 0 | 40 | 0 |
| **Total** | **16/400** | **240/400** | **280/400** | **320/400** |

Status alone made only 25 decisions. Flow made 400, with **80 wrong** and zero referrals on 80 controls. The simple status leaf method earned 231.33/400 including fractional ties. With flow observations it tied at 320/400. The gains over strict and unrestricted context were 20 and 10 percentage points. Within-group bootstrap intervals collapse to the point estimates because decisions in those comparisons were uniform within groups. These repeated constructions do not quantify uncertainty across unseen mechanisms.

On the final run the scoring median and p95 including the leaf comparator were 5.31 and 8.27 ms. The comparison including generation and all arms took 41.16 process CPU seconds and peaked at 61,648,896 bytes of working set. [Separate paired timing](overhead.json) measured workload generation plus tracing for 52 pairs, alternating order, dropping two warm-ups and verifying structural equality. For pair i use group i modulo 10 and replicate floor(i/10) from the fresh generator. Median time rose from 40.40 to 48.71 ms per 144 requests. Median within-pair added time was 7.59 ms. These local observations are sensitive to concurrent load.

## Library transfer and intervention budget

[Transfer protocol](transfer_protocol.md) and [results](transfer.json) use JSON decoding, IPv4 parsing and INI interpolation. The libraries perform their own low-level exception translations. The surrounding application behavior and inputs are generated. Each mechanism has 36 single-fault windows.

| Method | Direct | Delayed | Implicit | Recovered | Cleanup | Total |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Status | 36 | 36 | 35 | 0 | 0 | 107/180 |
| Strict | 0 | 0 | 0 | 36 | 36 | 72/180 |
| All context | 36 | 0 | 35 | 36 | 36 | 143/180 |
| Flow | 36 | 0 | 0 | 36 | 36 | 108/180 |
| Controlled input replacement | 36 | 36 | 36 | 36 | 36 | 180/180 |

The strongest passive leaf control with unrestricted context recovered **144/180**. Flow regressed by 36 hits against that control. Each passive ranking made a single attribution on all 36 dual-blocker cases. Neither flow nor controlled replacement made a referral on the 72 stable or noise-only controls.

Replacement requires additional information and work. The isolated experiment has a deterministic pure function, known input owners and valid matched references. It replayed the unchanged request and substituted one input at a time on failure. It used 38,832 additional local invocations, about 0.30 seconds for those calls and checks. This is a different information budget. It identifies a sufficient input correction in this controlled model. It gives no permission to replay real requests. No single substitution resolved either blocker pair in the 36 dual cases, so the experiment abstained on all 36.

[Paired substitutions](interventions.json) are a separate follow-up using parser gates and fallback paths. The [backend comparison](../../../backend/evaluation/replay_explanations.py) accepts a predeclared roster of up to 16 names and a complete Boolean observation table. It has no callback, input payload or execution path. It returns all observed minimal successful sets of size at most two. Single substitutions alone gave the complete answer on 72/144 solvable cases. With all pairs the comparison recovered 144/144, including 36 joint requirements, 36 interchangeable alternatives and 36 mixed cases. Exhaustive enumeration using identical observations matched every answer. The other 36 require three changes and remained unresolved. The empty answer on those cases is not a successful recovery. This verifies enumeration semantics under the fixture assumptions.

## Verification and reproduction

One operator conducted local scoring. There is no external certification. The full native test pass attempted 5,518 cases with 5,515 passing, two POSIX-only skips and one 2,000-event wall-clock timeout under concurrent load. All ten tests in the affected suite passed separately, with that case taking 0.31 seconds. The deadline stayed unchanged. The original broad run did not include later comparison tests. The final focused run passed 45 tests and covered 94/94 statements and 42/42 branches across the two new backend modules only. The historical forecast group passed 5/5 and the isolated PostgreSQL and Temporal run passed 88/88. Frontend build, 72 Node tests, dependency checks and runtime audit passed. Packaged accessibility passed separately after a timeout. Import contracts held with no cycles, migration and evidence checks passed, and the native Bandit scan reported zero medium or high findings and zero scan errors.

Use the existing Python 3.12 environment from the repository root. The dedicated scripts write aggregate results under ignored `.venv/o6`. Repetition after adding guards for invalid keys and grouped exceptions produced identical prediction and grade hashes on all four observer trials. It supplies no additional independent cases.

```text
python -m scripts.omega6_score
python -m scripts.omega6_eval paths
python -m scripts.omega6_eval pair
python -m scripts.omega6_eval fresh
python -m scripts.omega6_transfer
python -m scripts.omega6_interventions
```
