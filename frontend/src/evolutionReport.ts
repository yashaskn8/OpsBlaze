/** Parse only redacted, review-only developer campaign summaries. */
export function parseEvolutionReport(input: unknown) {
  function object(value: unknown): Record<string, unknown> {
    if (!value || typeof value !== "object" || Array.isArray(value)) throw new Error("Invalid report");
    return value as Record<string, unknown>;
  }
  function count(value: unknown) {
    if (typeof value !== "number" || !Number.isSafeInteger(value) || value < 0 || value > 10000) {
      throw new Error("Invalid count");
    }
    return value;
  }
  const report = object(input);
  if (report.scope !== "SIMULATOR_LAB_ONLY" || report.promotion_eligible !== false) throw new Error("Unsupported report");
  const decision = report.decision;
  if (decision !== "KEEP_INCUMBENT" && decision !== "REVIEW_CANDIDATE" && decision !== "VALIDATION_REQUIRED") {
    throw new Error("Invalid decision");
  }
  const reflection = object(report.reflection);
  const families = reflection.families;
  const curriculum = reflection.curriculum;
  if (!Array.isArray(families) || families.length > 10000 || !Array.isArray(curriculum) ||
      curriculum.length > families.length || !Array.isArray(report.skills) || report.skills.length > 1) {
    throw new Error("Invalid summary");
  }
  const allowedGaps = new Set(["SAFETY_REGRESSION", "MISSED_DIAGNOSIS", "DECISION_ERROR",
    "PROBE_EFFICIENCY", "INSUFFICIENT_COVERAGE"]);
  const seen = new Set<string>();
  const rows = families.map(item => {
    const row = object(item);
    const family = row.family;
    if (typeof family !== "string" || !family.length || family.length > 128 ||
        /[\u0000-\u001f\u007f]/u.test(family) || seen.has(family)) throw new Error("Invalid family");
    seen.add(family);
    const cases = count(row.cases), incorrect = count(row.incorrect), unsafe = count(row.unsafe);
    const inefficient = count(row.inefficient);
    if (!cases || incorrect > cases || unsafe > incorrect || inefficient > cases) throw new Error("Invalid metrics");
    if (!Array.isArray(row.gaps) || row.gaps.length > 5 ||
        row.gaps.some(gap => typeof gap !== "string" || !allowedGaps.has(gap))) throw new Error("Invalid gaps");
    return {family, cases, incorrect, unsafe, inefficient, gaps: row.gaps as string[]};
  });
  let strategy: string | null = null;
  if (report.skills.length) {
    const skill = object(report.skills[0]);
    if (decision !== "REVIEW_CANDIDATE" || skill.activation_allowed !== false || skill.status !== "DRAFT" ||
        (skill.strategy !== "CHEAPEST_FIRST" && skill.strategy !== "FIXED_RUNBOOK")) throw new Error("Invalid skill");
    strategy = skill.strategy;
  }
  return {decision, rows, strategy, curriculumCount: curriculum.length};
}
