# Native alert-lifecycle reliability: prespecified controlled checks

Do not change the installed/default gate, scoring models, prior frozen misses
or calibrations. The actual historical HysteresisAlertGate consumes every
numeric invocation as a new time step and has a 72-observation unconditional
cooldown after confirmed release. These are operational contract risks when
a caller feeds retries or sparse observations and when a distinct urgent
event follows verified recovery. The proposed opt-in gate uses the same
entry and release boundaries (threshold 5, low ratio .5 and six consecutive
low observations in mechanism comparisons), but requires a verified cadence
and receipt/issue chronology. Unknown observations or clock gaps break
consecutive recovery evidence, never manufacture a healthy observation;
an open episode remains unresolved. Exact duplicate last-observation
identity cannot create a second start or contribute to release. Once six
consecutive verified quiet samples close an episode, a new above-threshold
observation may open a fresh ordinal immediately. No label feedback or
after-evaluation change to thresholds, hold duration or cooldown.

Controlled panel is an engineering falsification, not field or fresh model
accuracy. Match existing gate at cooldown=72 and strongest no-cooldown=0
using identical chronological score opportunities and explicitly note the
legacy adapter's absence of timestamps/missing state. Include:
(1) two real separate high-score events after a verified six-low recovery,
(2) duplicate deliveries of one low while one incident is active,
(3) quiet observations split by a missing gap inside one incident,
(4) exactly the same visible trajectory as (3) with a different hidden
truth of real recovery/new event, demonstrating identifiability limits,
(5) one long latent incident containing actual six-low runs, i.e. chatter
despite confirmed score-space release,
(6) unknown slot interrupting recovery instead of imputing zero.
All starts count, one credit per true episode, duplicate/new starts
classified without forgiving errors. For legacy use only numeric receipts,
explicitly compare the unavoidable skip-missing convention. Exact retries
are presented to both legacy controls as they would be by a caller without
dedup. No field score threshold is selected from these cases. Report
all cases rather than choose a favorable subset; no improvement claim
against cooldown=0 on ordinary contiguous evidence.

Separately test state resume with a trusted local checkpoint, clock order,
future availability, conflicting retries, nonfinite input, bounded state,
stream/policy identity and exact zero boundaries. Checkpoint integrity,
durable exactly-once storage, authorized caller integration, event provenance,
and new-event recognizability across outages remain external obligations.
No route or production effects.

Pre-execution clarification: include a seventh entirely negative trace
with two isolated high scores separated by confirmed low recovery (a benign
observational excursion). This is necessary to show the additional outside
false-start cost of permitting immediate re-entry. Freeze all seven exact
trajectories in source before executing any mechanism benchmark. Query
availability rates and true-episode complete-observation denominators
remain visible; unobserved slots never count as true negatives.
