# Defensive native RCA feature-extraction correction

**Exact current-base 9ff4ce44772fbe595a256c0bdb092697703a6acc.** Authorized local source review and deterministic fixtures only. This patch changes the existing native log/observed-span extractor, not only tests or a separate candidate. It changes no ranking threshold, policy calibration, release gate, external operation, protected data or previously frozen research script. The historical comparator remains replayable on complete, bounded valid input.

## Reproduced native failures and corrected behavior

| Identical measured local input before/after | Existing native outcome | Corrected outcome |
|---|---|---|
| 40 normal + 40 actual post heartbeats; row budget 40 | consumed/discarded remainder, emitted absent post, log score 8.5 / answered | refuses incomplete collection; generic iterator reads at most 40 rows; complete 80-row input score 0 / abstains |
| 30 normal + 30 actual post OK spans, observed row cap 30 | emitted 30 pre/0 post, trace score 6.6413 / answered | raw accounting retained with explicit row_budget_reached; no scoreable span statistics or edges; native trace score 0 / abstains; complete input same |
| 4096 distinct error templates and 200 recordings of one **recurring** error in each phase, identical exact rows with only normal ordering changed | hidden normal template appeared falsely novel, IDF 5.3033, log score 6.5211 / answered; reorder IDF 0 / abstains | both orders identical, known raw error counts 4296 each, ratio 1, no template novelty, score 0 / abstains |
| benign first-line template at +1 s; same first line followed by first error body at +10 s | first novel error onset falsely +1 s | +10 s, actual first observed error witness |
| 10,000 normal textual heartbeat records and 10,000 post records with missing message bodies | invented blank behavioral template, IDF 9.2104, log score 6.5996 / answered | body uncertainty explicit; raw post count retained; no blank novelty/unsupported error delta; log score 0 / abstains |

The simple matched count control on the capped heartbeat and recurring-template fixtures also shows no phase count/lexical error rate increase on the **complete** capture. The correction aligns native evidence with that control rather than manufacturing stronger root-classification accuracy. The error clock remains a first observed error-template occurrence, not certified onset or alert latency.

The actual code now:
* validates native input boundaries, row budget, candidate identifiers, row shape, text type and timestamp range; bounds individual message length at 65,536 characters, aggregate input text at 128 million characters, candidate service count at 10,000, and applies the existing 500,000 row cap before any unbounded scan;
* admits exactly-sized built-in list/tuple collections whose supplied length is demonstrably within budget; refuses a generic iterator reaching its cap without peeking beyond it. No negative inference from an incomplete prefix. Observed-span extraction retains counters but suppresses scoreable fields on a reached budget; historical span extraction refuses unknown completeness/untrusted boundary rather than inventing absent post rows;
* tracks template-family completeness by phase/service, and missing message bodies separately. Template-derived local scores are withheld for clipped/unknown families. Complete peers keep their positive observations but the IDF denominator conservatively includes potentially unknown peers. Unbounded first-post timestamp maps no longer grow for omitted templates; error onset has its own retained-template clock. Missing body cannot become a novel structural template or manufacture a local/remote comparative error delta;
* replaces two regex repeated-suffix paths with cached linear scans: bracket-list match preserves historical nesting/leftmost semantics; the upstream wildcard predicate preserves the original initial-whitespace and same-line matching behavior. Normalization computes only the requested 160-character output, not the entire substituted message. The old compiled expressions remain evidence in the deterministic compatibility tests, not the production hot-path matcher.

No trust is claimed solely because a raw log exists. A valid complete local capture can still contain lexical words that do not imply explicit severity or causal origin; historical root-selection methods have not been field-requalified. Capture silence below a row cap is still an observation problem: collector completeness, verified structured severity and measured receipt clocks require source provenance. The separately frozen typed log/trace research comparators and native graph work remain separate.

## Actual complete-input compatibility and resource checks

Native default/v4/v5/v6 parity probe: generated 30 fixed complete valid log/trace/metric controls, two modules loaded from exact base and corrected source. All 30 complete log aggregate serializations are identical SHA-256 f2c5ef4b9a3e95c299180fe084db2453f6a2f63d8049d522e2a797c68d96e62a. All 120 whole ordered causal rank responses are identical SHA-256 2686b57ac87dfd501312ce7605590c1605b1c3b6e4e9ee41b30266ba49c692f2. These are controlled source parity, not a replay or improvement claim for the 116/125 historical RCA gate. A separate 20,000-input normalization and 20,000-input remote-predicate equivalence probe (including mixed malformed strings/newline/whitespace) produced exactly identical outputs; digests respectively 02577a03cd05713fd9adab3ba4107120b08111482fd8c8a7dcff5b47614c99eb and b46a5a77d92909a23d7f8b3711fe8709160360826a300f0e7b4271b06f555d10.

Three-repeat median single-core CPU on the exact same bounded malformed local fixtures:

| Predicate/input chars | Previous seconds | Corrected seconds |
|---|---:|---:|
| Bracket normalization / 2,000 | .006747 | .000422 |
| Bracket normalization / 4,000 | .016181 | .000956 |
| Bracket normalization / 8,000 | .128492 | .002426 |
| Upstream predicate / 1,805 | .020845 | .000243 |
| Upstream predicate / 3,605 | .052855 | .001092 |
| Upstream predicate / 7,205 | .230470 | .002132 |

The outputs are identical. Approximately 53× and 108× for the largest respective malformed fixtures; absolute timings depend on concurrent cloud work, and no end-to-end service performance claim follows.

8/8 new native regression controls passed, including cross-service clipped-peer IDF uncertainty, exact-cap built-in collection, bounded generic iterator, missing text, wrong timestamp/type/size, and recurrence-order invariants. After the span-prefix correction, 35 existing applicable directly executed controls passed: 7 Omega IX functions, 10 prior missing-observation unittests, 10 closed-span unittests and 8 observed-trace unittests. Existing wave-three log comparator test file did not exist in this exact base; it was not silently counted. Import reachability scan: 1,045 modules, 2,893 import edges, zero cycles. Shared Python environment lacks pytest/coverage/Ruff/Bandit entrypoints, so no global coverage improvement, complete CI or full cumulative claim is made here. Full integration and independent security rescan remain separate root/W6 obligations.

## Independent W6 review and missing-phase successor

W6 identified that a bounded complete *supplied* sequence can still contain only normal logs globally or omit any one service's incident logs. It does not prove that an absent service was enrolled in collection. Symmetrically, a post-only error or deployment template cannot be certified novel against an unobserved baseline. The native extractor now explicitly identifies per-service missing reference/query observations. Raw phase and positive lexical error counts remain visible, but absent observations contribute no comparative volume drop, error/behavior novelty, lexical surge or local/remote delta, and they are unknown peers in the conservative IDF upper bound. A service observed in both phases remains measured evidence; its observed log volume is still a capture-dependent heuristic, not independently certified enrollment or root causality.

Direct replay on the exact prior source vs successor, same rows:

| Complete supplied local collection | Prior native log / answered | Corrected |
|---|---:|---:|
| 40 normal logs, no global post records | 8.5 / yes | 0 / no |
| 40 normal logs for svc, 40 post logs only for different service | 8.5 / yes | 0 / no |
| 50 post error logs, no reference observations for svc | 8.8145 / yes | 0 / no |

New control count 9/9. Reexecuted all 30 complete log aggregate and 120 native-decision parity controls after the successor; both exact historical digests above remained unchanged. This does not establish compatibility on old benchmark cases that actually lack a service's phase observations; that behavior intentionally changes to fail closed, and must be separately qualified before external promotion. Missing-phase spans in non-truncated observed input require a separate scorer-policy decision; the prior opt-in observed operation candidate already abstains on missing span phases. No external source or effect action introduced. Input validation/budget failures are caller-visible admission errors, not scores of zero or proof of healthy telemetry.

An explicitly supplied candidate roster may also include a peer with no captured records in either phase. The final small successor counts that peer in the conservative unknown DF upper bound while emitting no invented service row. Exact local control: one observed novel error template with explicit absent peer previously got unique count 1 / IDF 3.9318; final unique count 0 / IDF .9830 and unknown peer count 1. Positive observed errors retained; complete explicitly observed roster and implicit observed roster produce identical aggregates. No inferred uniqueness across entities that were never part of any supplied candidate roster. 10/10 final native controls.
