# W4 | Controlled sparse-support developmental result — reject superiority

[Preregistered design](W4_SPARSE_DEV_PROTOCOL.md), [generator and judge](../../../scripts/genesis5_sparse_dev.py),
[full results](w4_sparse_dev_results.json). The protocol was committed before
generator execution, and generator/judge committed at fd50ab65 before any
population generation. Candidate d8ec03a6e15540411d8c5246a64ce66047f2a4bba12378002ee2acef2fb8f19d
was frozen earlier. No past graded archive or protected evaluation input was
read. All 11 arms independently reconcile 12 environments, 240 captures,
168 events, 92,160 query slots and hits + duplicates + outside starts = all
alert starts. All arms use the same 95%-of-normal-16-slot-block-max strict
threshold. The historical comparators' internal normalization remains
unchanged; this is a matched dev alert policy, not a replay of their old
published event thresholds.

| Method | Strict event F1 | Hits / 168 | Outside starts | Duplicates | Mean environment AP | Point F1 | Point FPR | Median hit lag, samples |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Frozen joint | .237 | 104 | 356 | 251 | .235 | .130 | .465% | 4.5 |
| Sparse alone | .234 | 107 | 337 | 301 | .241 | .152 | .414% | 5 |
| Dense rank alone | .158 | 47 | 354 | 25 | .109 | .026 | .493% | 13 |
| Constant support alone | .222 | 24 | 24 | 0 | .140 | .208 | .959% | 0 |
| Exact scalar bridge | .134 | 29 | 231 | 6 | .123 | .065 | 1.760% | 14 |
| Marginal | .285 | 114 | 418 | 101 | .320 | .337 | 2.988% | 5 |
| Dual Huber | .291 | 118 | 409 | 116 | .333 | .341 | 2.516% | 3 |
| Multivariate quad | .320 | 138 | 396 | 161 | .407 | .432 | 2.377% | 3 |
| Fixed fast conditional | .325 | 144 | 250 | 323 | .377 | .395 | 1.905% | 2 |
| Adaptive fast conditional | **.397** | 119 | 225 | 87 | .266 | .263 | 1.881% | 1 |
| Genesis IV | .276 | 151 | 348 | 426 | .414 | .480 | 1.837% | 1 |

**Do not promote.** Compared with the strongest strict-event-F1 comparator,
adaptive fast conditional, the frozen joint loses 16.07 percentage points.
The paired complete-environment 2,000-draw interval is −21.34 to −10.54
percentage points. On 79 common hits, median first-start delay is 3 vs 2
samples. Its lighter point-level false-positive occupancy is not fewer
false-alert *episodes*, and its strict start burden is worse. Worst-environment
strict F1 is .149 versus .286. These are synthetic mechanism results, not a
real defect rate, a field performance measurement or protected evaluation.

The actual old scalar blind spot is exposed in the varied panel: it catches
0/24 weak singleton levels and 0/24 strong singleton pulses, versus joint
14/24 and 23/24. The joint is not an overall improvement against stronger
controls. Conditional IV and quad detect many events the marginal
representation loses; temporal processing matters to event behavior.

## Why the joint representation fails

The whole-normal calibration maxima produced joint thresholds between
1.9980 and 2.5646 in all 12 simulated environments. One constant support
break supplies a categorical value of 1, so alone it can never exceed
these thresholds. Thus its raw witness is retained but its decision
may be dominated by a numeric head. Only 4/24 true constant-break cases
are hit by the joint. The separate constant head, calibrated at zero,
detects every 24/24 true constant break but also every 24/24 legitimate
constant reconfiguration: identical sensor evidence is insufficient to
distinguish intent without independent trusted context. Treating that
witness as automatic compromise/fault or merely lowering the threshold
would manufacture more false referrals. The joint further produces 167
duplicate starts in volatility-burst scenarios and 80 false starts in
legitimate load transitions, confirming time/context sensitivity. These
negative findings are retained without candidate adjustment.

Future research must separate **evidence and alert control**, preserve the
categorical witness as a bounded explicit fact with context uncertainty,
model ordinary conditional transitions, and evaluate an independently
preregistered episode gate on new populations. Do not select its cutoffs
from this panel or treat post-outcome suggestions as verified gains.

## Measured cost

One assigned CPU, numerical threads fixed to one. Candidate joint and
three ablations share fit+calibration+query calculation; total process CPU
for that shared computation is 0.225 s. Adaptive fast conditional takes
0.395 s, fixed fast conditional 0.316 s, quad 2.739 s, IV 2.482 s (actual
repeated fits) and exact scalar 12.716 s. Candidate 384-row request median
and p95 wall times are .621 and .708 ms versus 1.121 and 1.316 ms for the
best-event-F1 adaptive comparator. Whole benchmark peak Linux RSS is
146,944 KiB, not per-arm or production concurrency. VUS-PR is deliberately
not estimated for this synthetic screen. The published source has no
runtime callers or response authority.

Cohort digest e256e6e4d5c98ad5772f873434243cceb9732207535e9e871c127548b4fbbb9a;
ordered prediction digest 470ee8e8f782f8e4ed3352ca63b8e080c548ce8b26460906fcb5ad4c9fcb3ae0.
Full aggregate receipt SHA-256 5adbda1365272770c72d9c616028018daab42540e4208e069bd1ece065f18a64.
No raw observations or per-capture outputs are saved.

## Technical archive admission remains blocked

The original [UNSW IoT Analytics release](https://iotanalytics.unsw.edu.au/attack-data.html)
and [author paper](https://www2.ee.unsw.edu.au/~hhabibi/pubs/conf/19sosr-iot.pdf)
describe an archived network testbed, device-specific one-minute numeric
flow counters for ten devices, benign training, more than 28,730 mixed
test observations per device and separate event start/end annotations.
The collection method polls observed counters and writes derived device
CSV features. Actual UTC/interval-close semantics and gaps must still
be verified. The release page states MIT-0; its operative wording covers
software and documentation, so dataset-specific applicability still
requires independent confirmation. A published annotated example exposes
one device, whose entire identity must be excluded from any future blind
population. No source data or label file was acquired.

Independent review stopped admission at missing immutable processed file
identity and listed size/hash, exact field allowlist, verified normal
day/session-disjoint chronology, and full annotation/normal coverage.
Future passive work, only if admitted, must use precomputed single-minute
numeric counters with proven receipt semantics and separate private time
keys, never raw packets, addresses, payloads, executable tooling or live
network actions. Cross-device common testbed correlations and deliberate
lab incidents cannot support a claim of real-world compromise detection
or enterprise certification. No acquisition or workaround after the
review stop. Hill of Towie remains metadata-only; EnAS and OpenStack 403
stops remain final.
