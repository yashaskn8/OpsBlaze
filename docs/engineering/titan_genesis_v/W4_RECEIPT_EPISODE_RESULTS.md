# W4 third wave — native receipt-clock alert lifecycle

[Prespecified controls](W4_RECEIPT_EPISODE_PROTOCOL.md) · [Candidate](../../../backend/evaluation/receipt_episode_gate.py)
· [Full receipt](w4_receipt_episode_controls.json).

The actual historical HysteresisAlertGate was reproduced, not mocked. After
one high score and six distinct verified lows, its default 72-observation
cooldown ignores even a subsequent high score of 100 compared with an entry
threshold of 5. With zero cooldown enabled, the same gate accepts both real
events. The historical invocation API also does not distinguish receipts of
one low observation from distinct observations, or know whether the elapsed
interval between observations has missing data. Feeding five retries of a low
slot fabricates six lows and prematurely closes the episode. With missing data
skipped, two three-low runs separated by a gap are similarly treated as one
six-low run. These are concrete native lifecycle contract defects under these
caller conditions; the experiment is not a field alarm-rate estimate.

The opt-in gate binds a pseudonymous stream epoch, fixed cadence, original
receipt and decision availability. A retry of the same immediately preceding
source slot is idempotent for incident transitions; a conflicting/older or
misaligned slot is rejected. Unknown observations and elapsed absent slots
break recovery confirmation without marking an open episode healthy or
automatically inventing a new identity. Six distinct consecutive low readings
close an episode under the same entry and release boundaries. There is no
post-confirmed-release lockout. A caller can restore a strictly validated
JSON-compatible snapshot with the same policy/stream epoch. Persisting a
snapshot and associating downstream actions atomically, authenticated
provenance, checkpoint integrity, rollback detection, and multi-process
exactly-once storage are outside this class. No paging, incident persistence,
runtime route or response authorization occurs.

## Seven frozen mechanism cases

| Method | Hits / 8 | Outside starts | Duplicate starts | False recovery inside truth | Strict event F1 |
|---|---:|---:|---:|---:|---:|
| Historical cooldown 72 | 6 | 1 | 0 | 4 | .800 |
| Historical cooldown 0 | 8 | 2 | 5 | 5 | .696 |
| Receipt-aware | 7 | 2 | 2 | 2 | .737 |

There are only eight controlled truth episodes, six with complete observation
support; 65 delivered rows, five duplicates, 59 distinct known slots, and 11
unknown or absent slots. The candidate accepts 60 unique records (including
one explicit unknown marker), not 65 observations. The old controls must
skip that unknown marker because their API has no explicit unavailable state.
All matched start and close clocks and denominators are retained.

The candidate opens both successive true episodes when recovery is fully
observed. It prevents retries, gap-split lows and an explicit unknown marker
from fabricating a recovery or duplicate start. However, the indistinguishable
observed gap-split trajectory is also labeled in a separate case as a truly
recovered first fault and a distinct second one: the conservative candidate
misses the second. The issue is insufficient recovery evidence, not threshold
selection. When a real latent long incident contains six verified low scores,
both the candidate and the strongest no-cooldown control still chatter across
these observational recoveries. The wholly negative pair of high excursions
is also paged twice in both no-cooldown arms. Default cooldown has higher strict
F1 in this deliberately contrived small panel. **Do not promote unconditional
superiority.** All shared hits start on the controlled high observation;
neither this known-score mechanism nor the nominal issue clock identifies
physical detection latency from live telemetry.

One thousand repetitions of the seven cases are timing-only, not additional
independent evaluation opportunities. CPU: receipt-aware 0.429 s, no cooldown
0.115 s and cooldown 72 0.122 s. The new gate adds chronology, identity and
bounded checkpoint machinery; it is slower in this microbenchmark. No
production latency, throughput or readiness claim. Eight focused tests pass,
including exact default-cooldown counterexample, contiguous no-cooldown parity,
duplicate idempotence, missing gap, resume and future evidence rejection.
The import graph contains 1,046 modules and 2,892 edges with no cycle; only
the controlled script and test import the opt-in candidate. Prior analytical
scores and safety boundaries remain unchanged.

## Source admission remains blocked

The [ORNL physical VAV commercial test-building paper](https://pmc.ncbi.nlm.nih.gov/articles/PMC12062250/)
documents one-minute HVAC/room/weather observations and five controlled
fault-free/faulted study sets spanning two fault families. Exact data DOI
10.6084/m9.figshare.27948192.v2; the independent custodian verified DataCite
CC BY 4.0 and 33,620,734 bytes total. The exact-version official Figshare API
metadata request for immutable individual file MD5s and source paths returned
HTTP 403. No actual data, labels or workbook values were retrieved. No retry,
alternate source, authentication workaround or mirror. The blocker is
immutable per-file admission, not an accuracy experiment. Even if lawful
source access becomes independently available, verified healthy chronology,
minute interval-close semantics, explicit missingness, independent labels,
lack of scenario/sensor-override leakage and verified event onset remain gates.
The ten terminals share a single managed physical building; they are not
independent deployments. This does not establish new field accuracy.

The previous CalIt2 and synthetic sparse-bridge negative evidence, plus
EnAS, OpenStack and UNSW admission stops, remain unchanged.
