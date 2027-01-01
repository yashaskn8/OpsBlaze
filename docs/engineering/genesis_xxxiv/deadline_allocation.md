# Rolling deadline assignment: negative/mixed warning-allocation experiment

## Motivation and mathematical contract
The existing warning queue selects highest cumulative H-day event risk (with optional reserved positive-change slots), enforces a cooldown H, and counts all actual notifications including unresolved outcomes. When a device can fail only once and the positive horizon equals cooldown, two valid positive notifications for the same failure cannot coexist: their issue dates differ by at least H, but the failure is at most H days after each notification. Persistent high risk can nevertheless repeatedly consume false-warning slots. Current cumulative ranking does not distinguish imminent from deferrable event mass.

The candidate uses existing as-of conditional-on-alive event masses per lead day, not a newly trained model and not real future labels. At each issue date, use only the observed current roster, current actual slot count, current mass vectors, and previous issued-warning timestamps. A hypothetical assignment over current + next H−1 virtual issue offsets repeats today's slot cap (not future observed cap). Assign a physical device at most once. Prior cooldown sets earliest eligible virtual offset k. An issue at offset k has prospective captured mass equal to the sum of supplied masses after k, excluding missed earlier events. The current mandatory number of warnings is min(current actual slot count, currently eligible count); future virtual slots may remain empty. Only the current assignment is executed, not the virtual schedule.

The exact bipartite assignment can prefer an imminent lower cumulative-risk device now and a delayed-risk device in a hypothetical later slot. Keep top total-slot-count eligible candidates per offset with stable ties; an optimum exists in this union, since any selected outside candidate can be replaced by a no-worse unused retained candidate. SciPy linear assignment optimizes the exact stated finite prospective objective, with sorted stable identities and no score perturbation. The objective is conditional on the fixed current risk scenario; it is not clairvoyant optimality over an unknown future roster or recalibrated risk. Mandatory current slots handle zero scores. Input identity, date, horizon and stable-key checks reuse existing warning guard. Assignment-cell cap 8 million; any incomplete search withholds the result.

Hardware-specific hazard differences may be present in the supplied frozen model predictions. The allocator does not introduce hardware quotas or inferred hazard calibration. Hardware-stratum and chronological generalization require independent measurements; this experiment does not establish either.

## Realized outcome qualification
Actual warning workloads must match date by date before paired outcome scoring. A different earlier assignment can change eligibility later; equal total counts are insufficient even when each obeys the same cap. Current held outcomes, censoring and lead time are never given to the dispatcher. Positive timing, false warnings and unresolved warnings remain separate.

Disclosed tests: exact small assignment oracle with pruning, future-input prefix and row permutation invariance, cooldown and sparse IDs, H=1 cumulative rank equivalence, invalid masses and incomplete bounds. An imminent-low-risk and delayed-high-risk example recovers both failures instead of one at the same issue count **if** the delayed device remains observable when its deadline approaches. An adverse counterexample removes that device before the virtual slot and loses the delayed hit while gaining the imminent one. The latter illustrates why actual roster persistence and model reliability, not exact optimization alone, matter. Seven new local allocator methods pass.

## Independent held controlled result
W6 presealed 24 synthetic panels before candidate source access. All 20 valid panels matched independent literal dynamic-programming objective checks over 161 planned issue days (maximum numerical difference 2.22e−16) and preserved prefix invariance under changed future scores/slots. Four malformed panels were guarded; no valid incompletes. Nineteen valid panels had identical realized warning workload on each date; one additional panel had the same total 12 warnings per method but unmatched daily allocation and is withheld from paired scoring.

| Same actual daily workload, 19 panels | Cumulative risk queue | Rolling deadline allocation |
|---|---:|---:|
| Issued warnings | 225 | 225 |
| Unique failure episodes hit | 36/71 | 36/71 |
| Known false warnings | 153 | 150 |
| Unresolved warnings | 36 | 39 |
| First-hit lead day 1 / 2 / 3 | 16 / 18 / 2 | 19 / 12 / 5 |

Two panels gained and two lost unique failures. The candidate therefore does **not** improve episode recall and increases unresolved warning burden. Reject as an accuracy or production-warning promotion. The prior queue and forecast model remain unchanged; the separate arithmetic ranking correction does not affect historical float ledgers. No new actual field score is claimed. Historical development hazard handoff remains a separate optional diagnostic, not substitute for the independent result.

Candidate source SHA-256 `20fd77852fdba8d90e688e5d33e4a4518e59a4e46db41a9bc39f701d4490dbef`; preseal fixture SHA `c3103b0ade1ab2cdb05287af7c30e15b1d2265194d23e59759f12c81ef267f06`; independent result receipt SHA `6c7e3b82ddeae863d2b180a8e947bb4f91db146e50a9a2acabcc7961971dd6b4`.
