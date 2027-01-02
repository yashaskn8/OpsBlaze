# Incident intelligence: topology, proof budgets and durable reconciliation

Baseline: `42f9b2483685080956fd9724c421617727fae494`. Six native workstreams addressed distinct source-level mechanisms and independent qualification. No external target was analyzed or mutated. Controls use owner-controlled synthetic observations, local disposable SQLite and native Temporal simulations. These are bounded engineering and research measurements, not estimates for naturally occurring incidents.

## Competitive research translated into engineering

- [Dynatrace root-cause analysis concepts](https://docs.dynatrace.com/latest/intelligence/root-cause-analysis-concepts) and [event correlation](https://docs.dynatrace.com/latest/intelligence/event-analysis-and-correlation): dependency and context relationships help distinguish upstream symptoms from downstream failures. OpsBlaze uses an approved registry only to request a fresh, bound topology witness; it never treats topology alone as proof of a cause.
- [Azure monitoring deep investigations](https://learn.microsoft.com/en-us/azure/azure-monitor/aiops/observability-agent-deep-investigations): coordinate evidence across diagnostic axes before drawing a conclusion. Keep typed local evidence a priority and withhold a complete root-set recommendation when an essential observation is missing.
- [Google SRE effective troubleshooting](https://sre.google/sre-book/effective-troubleshooting/): distinguish tested hypotheses from untested explanations. Model feedback-loop ambiguity explicitly; preserve independently supported direct faults, and quantify what additional comparisons can (and cannot) establish.

These capabilities are implementable without remote inference, mandatory plugins, or live remediation authority. They do not establish market superiority.

## Runtime topology obligations

The previous read-only investigator could spend a three-probe budget on optional runtime observations and never collect a graph witness even when a generic failing caller had a separately diagnosed downstream fault. The change prioritizes typed health-derived observations, an actively degraded service's relevant runtime check, then a missing registered dependency witness when the current root candidates are connected. Registry traversal is a scheduling/withholding hint only. A complete root-set recommendation is withheld when graph evidence is indispensable but unavailable.

On five matched controlled cases through the real governed runtime, gateway and SQLite persistence, the previous policy satisfied 3/5 expectations and the candidate 5/5. Both arms executed 15 probes. A cascade now publishes only the corroborated typed downstream configuration fault; unavailable topology remains insufficient evidence. Independent typed-root, healthy-caller and unrelated-route controls retain their behavior.

The extended runtime panel covers seven cases, including two-probe and indispensable typed runtime cases. Exact baseline expectations: 3/7; candidate: 7/7, 20 reads per arm. If there is insufficient budget for independently required topology, it preserves the collected typed hypothesis but does not claim a complete causal root set.

## Budget-aware replay proof planning

A complete inclusion-minimal repair frontier over arbitrary, possibly nonmonotone Boolean postconditions has an information cost: a comparison cannot certify an unresolved successful repair without its relevant strict-subset observations. The evaluator now reports sharp lower and upper additional-query bounds, mandatory comparisons and irreducible attempted-unknown blockers. The bounds are conditional on future definitive observations, and never assume an implicit retry. Default proof-first scheduling stops when no remaining unattempted comparison can produce a new verified minimum; explicit `allow_unverified_narrowing=True` retains the old policy for operators who value pruning the possibility envelope even when proof is blocked.

In a 240-case development panel with equal starting information and at most eight follow-up comparisons, realized comparisons fell from 1,845 to 1,613 (12.57% fewer), while verified cases (221/240), verified alternatives (614), and complete frontiers (56/240) remained unchanged. Remaining unresolved possible alternatives increased 1,889 to 2,117, a deliberate trade-off, not identical information. Neither arm produced false verified repairs or lost true possible alternatives.

Independent oracle panel: 4,608 partial tables, including all 4^6 aggregate-state assignments and 512 wider nonmonotone tables, frozen SHA-256 `b371a0a612bb7a3a6e68a3a48eb762036cb2093a215974cab5135cf142f05f4a`. Across 199,892 compatible truth completions, all cost bounds, mandatory queries, impossible/contingent classifications, verified/possible sets and opt-in legacy behavior matched the independent oracle (4,608/4,608). The default removed 392 proposed queries for which no new minimal certificate could result without an explicit unknown retry. A narrower possibility envelope is still useful, hence the explicit opt-in. This is an offline controlled evaluator; no live-workbench or physical causality claim follows.

## Batched lineage projection reconciliation

Rebuilding a locked page previously repeated source/target/cache lookups per source. Reuse the already scope-validated page, batch target references in bounded chunks and reconcile exact existing edge keys without altering matching-edge timestamps. Scope predicates, page ordering, cursor, idempotency, effect-specific authority logic and source-based edge reconciliation are preserved. Malformed oversized edge-cache pages retain a per-source fallback.

Measured SQL SELECT statements:
- 20 sources, 60 distinct evidence references: 82 to 4 on both repair and retry (95.12% fewer).
- 3 sources, 450 references: 14 to 5 on both repair and retry (64.29% fewer).

Both exact output checks preserve the expected scoped edge sets and matching timestamps, remove stale links, exclude non-scoped and non-page records and remain idempotent. This measures SELECT counts, not end-to-end latency or physical causality.

Independent structured replay panel: 384 cases, sealed SHA-256 `afae5f22b18b6a508165d6f719935f1efb0f9cb0b5467fc7040db31216934dcb`. At the eight-query cap, baseline realized 3,051 comparisons vs proof-first 3,031. Both preserved 314 verified alternatives, 232/384 cases with at least one verified minimum and complete frontier in 13/384 cases. Default preserved 20 additional unresolved possible alternatives. At the two- and four-query caps there were no savings on this construction. Across 10,368 sequential baseline/default/opt-in assessments there were zero false verifications, lost true possibilities, repeated unknowns or effects. Opt-in replay trajectories exactly matched the legacy policy. The independent efficiency gain on this broader cohort is 0.66%, distinct from the larger development gain.

## Durable projection receipts and reconciliation

Workflows could report their requested terminal result even if the durable database had already moved to another state or refused a stale transition. Guarded activity projections now return a confirmed scoped terminal state or an explicit projection-conflict receipt, preventing additional probe or effect scheduling after a rejected active transition. Ordinary null activity receipts and legitimate superseding operator decisions preserve legacy history behavior. Missing or foreign incident lookups retain the existing null-result contract; they must not be interpreted as verified terminal state.

The read-only reconciler now surfaces terminal history that disagrees with an aged approval projection, while still ignoring normal running human-approval waits and prioritizing existing stuck-state candidates within the bounded scan. It does not automatically mutate or repair an incident. Ten reproduced failures corrected (including nine projection/workflow controls and one missed reconciliation state); 42 final targeted tests and 91 broader regression tests passed, with three integration-marked tests deselected in each default run. Separately, two native Temporal candidate integration cases passed, and eleven genuine baseline workflow histories replayed successfully. Existing authorization and production effect boundaries are unchanged.

## Rejected feedback-aware adaptive diagnosis candidate

A graph defect was reproduced: mutually reachable unobserved downstream candidates could delete one another from a closest-cause filter and allow generic caller symptoms to be reported as independent causes. An SCC-aware candidate represented a cyclic set as an unresolved ambiguity, cited actual paths, and kept callers eligible for budgeted local discrimination instead of prematurely stopping.

The independent full-evidence panel of 320 controlled cases (SHA-256 `c97f0f8569274f001063523c5d1f4a75ffaafb750b53e91dbf8c060955827a2c`) improved exact licensed root-set/decision matching from 176/320 to 320/320. Identifiable controls retained 414/414 true root pairs; ambiguous cases correctly abstained in 56→200/200. The refined adjudication found 509 unsupported generic assertions removed, not 549: the other 40 were genuine typed local facts in partially observed incidents whose overall root set was unresolved. All 320 cases were invariant under service renaming/permutation. This is not evidence of unique physical root localization in an unobserved feedback component.

However, on the sealed 280-case partial-admission adaptive panel (SHA-256 `0a52e792b6753eaf7377d53f564af0685d58813f4f6a036cb007180443e2dbe5`), robust exact decisions increased 128/280 to 205/280, recall 57.02% to 69.68%, F1 72.63% to 82.13%, zero false certified roots in both arms. Actual realized cost increased 1,273 to 1,503 under the same caps. Bayesian reported root F1 improved 54.03% to 82.24%, with unsupported reported roots reduced 508 to 5. Despite these aggregate gains, partial-cycle genuine certified roots fell 100 to 28/212, and mixed-missing fell 28 to 0/101, violating the worst-family gate. The whole-report abstention gate rightly cannot certify an incomplete root set; separate independently supported local findings need their own explicit contract instead of altering scoring or weakening proof.

**Disposition: rejected for production.** All three experimental investigator source files restored exactly to the frozen baseline. Preserve the independent findings without counting candidate diagnostic metrics as release gains. No holdout-targeted tuning.

Independent post-restoration release controls: 32 passed, one native integration test deselected in this command. Separate direct-reference lineage test reproduced a stale cached source on the incumbent (0/1) and corrected it (1/1); page/cursor, wrong-tenant and same-tenant sibling targets, fresh source rebinding, unrelated edge retention and idempotent timestamps all matched. Native PostgreSQL and end-to-end hosted CI remain separate.
