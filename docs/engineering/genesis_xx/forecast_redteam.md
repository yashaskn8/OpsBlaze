# Red-team follow-up: warning proof admission and opportunity limits

**Offline research only; no default policy changed.** The frozen Genesis XX
model, selection algorithm, November/December evaluation inputs and original
receipts remain unchanged. Both real cohorts are now exposed.

## Real blockers, not an AP substitute

The source-local follow-up audit projected only identity, observed failure,
and the four conventional raw SMART counters (5, 187, 197, 198). It scanned
observed failure identities, then read only the source rows for those identities.
First failures are per model epoch, with three-day lead and the same fixed
administrative forecast cutoff. It did not fit or rerank the data.

| Outcome | Nov 17–30 | Dec 18–31 |
|---|---:|---:|
| Raw device-days | 4,719,894 | 4,746,421 |
| First observed failures | 134 | 37 |
| Eligible first failures | 108 | 24 |
| Positive forecast origins | 254 | 54 |
| Eligible, any positive conventional counter | 71 | 19 |
| Eligible, no positive counter with missing readings | 19 | 1 |
| Eligible, no positive counter with all four recorded | 18 | 4 |
| Eligible, at least one missing conventional reading | 65 | 11 |
| Unconditional ceiling for this task | 80.60% | 64.86% |

Source and event counts match previously independently adjudicated receipts.
Missing values remain unknown; no recorded conventional positive counter does
not establish the absence of other predictive signals. By construction, a
perfect dispatch system cannot exceed 108/134 or 24/37 on these short windows.
Actual historical failures per million observed device-days differed from
28.39 to 7.80, while the same nominal frozen threshold generated 2,268 and
2,285 issues. November and December first-day alert bursts were 1,056 and
1,111 respectively; a fixed 168/169 daily cap produced 1,848/1,859 issues.
Even at identical realized issue count, both candidate and incumbent have
low observed precision, and the paired recall changes were inconclusive.
This is a two-window observation, not a reliable fleet-wide prevalence trend.

## Concrete proof/admission defects

The original *research helper* accepts a prediction ledger with two positive
device epochs and a first-failure census of one. On an authored counterexample
its reported unconditional recall is 2.0 (200%). A repeated ledger index may
be counted as two warnings; an impossible four-day lead can also be credited
under a nominal three-day horizon. The queue's descending ranking key negates
unsigned integers with wraparound (in an executable [0, 0, 9] example,
a budget of two selects only the zeros instead of nine and a zero) and assumes consistent, collision-free tie
keys without checking them. These are research-interface robustness defects,
not evidence of an actual corrupted November or December receipt.

The opt-in `scripts/genesis20_warning_guard.py` admits tightly bounded integer
calendars and origin counts, validates duplicate device-days, requires stable
tie keys per epoch and rejects same-day identity collisions, validates exact
binary64-representable integer ranks before sorting and checks finite
admitted scores. Explicit caller-supplied score availability masks control
withholding; unavailable risk cannot consume capacity, unavailable growth
cannot earn a reserved growth slot, and unused capacity is reported instead
of being filled with a fabricated score. Missing raw SMART attributes do not
automatically imply a missing HGB score; availability is a caller obligation.

Ledger verification rejects out-of-census positives, invalid labels and
leads, inconsistent failure clocks, duplicated first-failure entries, repeated
issues, off-calendar indices, premature renewal and exceeded daily issue
caps. Labels must still come from independently checked physical/census evidence;
the wrapper cannot authenticate those facts, discover missing ground truth,
or make a false externally reported event true. Censoring and no eligible
origin remain in the score denominator.

## Qualification

Seven focused tests plus six unchanged queue tests passed. Thirty seeded valid
rank/clock/cap inputs preserved exact old selections and causal prefixes.
Tests include sparse IDs over 10^14, withheld risk under unfilled capacity,
missing-growth backfill, unsigned rank input, invalid calendar and tie keys,
200% recall counterexample, and malformed ledger/accounting mutations. These
are deterministic authored functional controls, not fresh natural failure
forecast accuracy or a release authorization. Further independent red-team
qualification is separate.

The independent evaluator reports 48/48 exact guarded dispatch oracle
comparisons, matching ledger evaluations, and rejection of 191 invalid
evidence cases. See its separate qualification receipt for scope.
