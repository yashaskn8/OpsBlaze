# RCAEval blind benchmark

This experimental offline path accepts the exported task view from RCAEval
1.12.3 (upstream commit 3c3e25f3f50a511beb777117b63ead4acb8fdf5a).
Install RCAEval in a separate evaluation environment, not the application's
runtime environment. Use the official exporter and evaluator:
https://github.com/phamquiluan/RCAEval/blob/3c3e25f3f50a511beb777117b63ead4acb8fdf5a/docs/AGENTS.md

Prediction is metrics-only; no runtime topology, traces or source evidence is
claimed. Every indicator is considered independently. Missing/nonfinite
indicators are excluded, not zero-filled; incomplete time grids abstain.
The policy is explicit, and every prediction records its input digests and
policy. Never interpret these ranks as recovery authorization.

Example PowerShell (illustrative development policy, not calibrated):
```powershell
rcaeval-agent export --dataset re1-ob --out agent_tasks
$tasks = "agent_tasks/re1-ob"
$pin = (Get-FileHash "$tasks/manifest.json" -Algorithm SHA256).Hash.ToLower()
python -m backend.evaluation.rcaeval_blind --tasks $tasks --manifest-sha256 $pin --output temporal.jsonl --window 60 --horizon 30 --persistence 3 --threshold 6 --relative-floor 0.01 --floor 0.000001
rcaeval-agent evaluate --tasks $tasks --predictions temporal.jsonl --report-chance --per-case-out temporal-cases.jsonl --json-out temporal-summary.json
```

Keep the answers outside the prediction process's accessible task directory.
Run upstream BARO with the pinned upstream example and the same exported
cases, then use the identical official evaluator. The example policy above
uses a shorter window than upstream BARO's default; report that difference
rather than presenting it as an identical-input-window ablation. Reserve an
untouched dataset for final qualification. Retain every miss and failure.
