# Round 10 — controlled workload qualification

Pinned main: 328473681763cd033ba22518de8fd2a24b5d421a.

Six workstreams used actual installed Python 3.12.16, NumPy 2.3.5, pandas 2.2.3 and SciPy 1.17.0. These are installed releases, not builds of the latest repository commits. The capture used three public NAB realTraffic CSVs at ea702d75cc2258d9d7dd35ca8e5e2539d71f3140; exact raw source blob and SHA256 identities are embedded in the receipt. All actual inputs, requested operations and output values are preserved.

## Results

- 24/24 actual arithmetic operations and timing partitions independently verified, 8 per library. Four normal and four larger valid operations each. SciPy maximum solution error 2.665e-15, maximum residual 7.105e-15.
- Three separate predeclared ordinary input rejection controls matched their expected exception classes. These are contract controls, not natural incidents.
- Sum of per-task caller elapsed intervals 96.365264 ms; sum of library-call envelopes 38.318585 ms; 58.046679 ms outside those envelopes. Intervals can overlap, so these sums are not whole-run elapsed or CPU time.
- Exact unchanged native numeric scorer replay: 0/6 same-size comparisons flagged, 1/3 deliberate normal-to-larger valid comparisons flagged (NumPy 2.614641, pandas 2.101426, SciPy 0.397455; threshold 2.5). No actual onset observed. The comparison population is small and deliberately controlled, not a production false-alert estimate.
- Current source capture retained monotonic times only. No trustworthy absolute acquisition timestamp, no native evidence admission, no registered monitoring/incident storage, no UI read-back. Separate exact empty-input analyzer correctly returns ABSTAIN / NO_VALID_FRESH_EVIDENCE, zero roots and recommendations. No dates or source identity fabricated.
- All 24 arithmetic outputs and all nine native scores independently recomputed. Independent oracle initially used a single public file; revised three-file source mapping was frozen by the capture worker before acquisition, and the independent exact numerical oracle was frozen after acquisition began but before result inspection. Labels were predeclared. This is controlled staging, not blinded prospective evaluation. No rerun or parameter tuning.
- Real repository GitHub Actions metadata: exact four repository heads (NumPy, pandas, SciPy, OpsBlaze), 19 workflows (14 successful, 3 failed, 2 skipped), 110 jobs (88 successful, 5 failed, 17 skipped), 93 non-skipped jobs with complete timestamps. This is reported CI execution evidence, not source defect discovery or production incident labels.

## Compatibility qualification

Hosted release CI on the pinned revision failed one ordinary full-report equality check because newly added truthful evidence-admission metadata differs between a one-record and a two-record report. The preserved original equality assertion now checks every preexisting field, after separately comparing the ENTIRE new ledger contract for both populations. Exact matched scoped tests: 17/18 before, 18/18 after. No runtime code or authorization behavior changed. Remaining hosted blockers include two unrelated key-rotation regression tests and two private repository integration-access failures. Neither is treated as resolved here.

## Scope, reproducibility, and next gate

Capture source, exact receipt, native monotonic replay script/receipt, frozen protocol, and read-only GitHub metadata are stored together. Reproduce the numeric evaluation against the pinned source without retiming the recorded capture. No new held evaluation, real production incident, deployment, external scan or response action. Incident-positive sample count zero: incident recall, causal accuracy and production readiness cannot be estimated.

Next local staging capture should bracket the same monotonic interval with contemporaneous UTC observations, preserve uncertainty, and use the existing appropriate passive metrics intake. Registered monitoring and legitimate historical incident evidence persistence remain separate architectural prerequisites for genuine UI read-back.
