import test from "node:test";
import assert from "node:assert/strict";
import { parseEvolutionReport } from "../src/evolutionReport.ts";

const sample = () => ({
  scope: "SIMULATOR_LAB_ONLY", promotion_eligible: false, decision: "KEEP_INCUMBENT",
  reflection: { families: [{ family: "missing", cases: 2, incorrect: 1, unsafe: 0,
    inefficient: 0, gaps: ["MISSED_DIAGNOSIS"] }], curriculum: [{}] }, skills: []
});

test("redacted review displays counts without activation", () => {
  const result = parseEvolutionReport(sample());
  assert.equal(result.decision, "KEEP_INCUMBENT");
  assert.equal(result.rows[0].incorrect, 1);
  assert.equal(result.strategy, null);
});

test("rejects unsafe or malformed imports", () => {
  for (const change of [
    report => { report.promotion_eligible = true; },
    report => { report.reflection.families[0].unsafe = 3; },
    report => { report.reflection.families[0].gaps = ["UNKNOWN"]; },
    report => { report.reflection.families.push(report.reflection.families[0]); },
    report => { report.skills = [{strategy:"FIXED_RUNBOOK", status:"ACTIVE", activation_allowed:true}]; },
  ]) {
    const report = sample();
    change(report);
    assert.throws(() => parseEvolutionReport(report));
  }
});
