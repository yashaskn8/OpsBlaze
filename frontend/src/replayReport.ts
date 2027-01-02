// The server reconstructs deterministic replay arms before presenting results.
// Keep the client boundary strict as well; unavailable observations are not zero.
export type ReplayFixture = "recoverable-v1" | "false-ack-v1" | "already-healthy-v1";
export type ReplayReport = {
  id: string;
  fixture_id: ReplayFixture;
  status: "COMPLETE" | "PENDING" | "RUNNING" | "INVALIDATED";
  seed: number;
  measured_ai_comparison: false;
  invalidation_reason: string | null;
  integrity_status: "MATCHED" | "WITHHELD";
  arms: {
    kind: "RUNBOOK" | "ADAPTIVE_BASELINE";
    outcome: "VERIFIED" | "FAILED" | "ABSTAINED" | "INVALIDATED";
    probe_cost: number | null;
    oracle_passed: boolean | null;
    virtual_time: number | null;
  }[];
};

function record(value: unknown): Record<string, unknown> {
  if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid experiment result");
  return value as Record<string, unknown>;
}
function inRange(value: unknown, max: number): value is number {
  return typeof value === "number" && Number.isSafeInteger(value) && value >= 0 && value <= max;
}
export function parseReplayReport(value: unknown, expectedId: string): ReplayReport {
  const report = record(value);
  if (report.id !== expectedId || report.measured_ai_comparison !== false ||
      !Array.isArray(report.arms) || report.arms.length > 2 ||
      (typeof report.fixture_id !== "string" || !["recoverable-v1", "false-ack-v1", "already-healthy-v1"].includes(report.fixture_id)) ||
      !inRange(report.seed, 1_000_000)) throw new Error("Invalid experiment result");
  const withheld = report.integrity_status === "WITHHELD";
  if (withheld) {
    if (report.status !== "INVALIDATED" ||
        typeof report.invalidation_reason !== "string" ||
        !/^[A-Z_]{1,128}$/.test(report.invalidation_reason)) throw new Error("Invalid experiment result");
  } else if (report.integrity_status !== "MATCHED" ||
            (typeof report.status !== "string" || !["PENDING", "RUNNING", "COMPLETE"].includes(report.status)) ||
            report.invalidation_reason !== null) throw new Error("Invalid experiment result");
  const seen = new Set<string>();
  for (const value of report.arms) {
    const arm = record(value);
    if ((arm.kind !== "RUNBOOK" && arm.kind !== "ADAPTIVE_BASELINE") ||
        seen.has(arm.kind)) throw new Error("Invalid experiment result");
    seen.add(arm.kind);
    if (withheld) {
      if (arm.outcome !== "INVALIDATED" || arm.probe_cost !== null ||
          arm.virtual_time !== null || arm.oracle_passed !== null) throw new Error("Invalid experiment result");
    } else if ((typeof arm.outcome !== "string" || !["VERIFIED", "FAILED", "ABSTAINED"].includes(arm.outcome)) ||
               !inRange(arm.probe_cost, 2) || !inRange(arm.virtual_time, 2) ||
               typeof arm.oracle_passed !== "boolean" ||
               arm.oracle_passed !== (arm.outcome === "VERIFIED")) throw new Error("Invalid experiment result");
  }
  if (!withheld && (
        (report.status === "PENDING" && seen.size !== 0) ||
        (report.status === "RUNNING" && (seen.size !== 1 || !seen.has("RUNBOOK"))) ||
        (report.status === "COMPLETE" && seen.size !== 2))) throw new Error("Invalid experiment result");
  return report as ReplayReport;
}
