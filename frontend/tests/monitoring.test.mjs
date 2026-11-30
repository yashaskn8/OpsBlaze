import assert from "node:assert/strict";
import { test } from "node:test";
import { fetchMonitoring, parseMonitoring } from "../src/monitoring.ts";

function observation() {
  return { source_id: "monitor", snapshot_sha256: "a".repeat(64), observed_at: "2026-11-30T00:00:00Z",
    summary: { firing: 1, pending: 0, unmatched: 0, breached: 1, incomplete: 0, telemetry_complete: true,
      decision: "REVIEW_FIRING", status: "COMPLETED", review_kind: "LOCAL_RULE_TRIAGE", promotion_eligible: false } };
}

test("uses scoped same-origin transport and projects only recognized fields", async t => {
  const body = observation();
  body.summary.private = "secret";
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(body));
  const signal = new AbortController().signal;
  const report = await fetchMonitoring("monitor", { Authorization: "Bearer fixture" }, signal);
  assert.deepEqual(report, observation());
  assert.equal(fetch.mock.calls[0].arguments[0], "/v1/monitoring/latest?source_id=monitor");
  assert.equal(fetch.mock.calls[0].arguments[1].redirect, "error");
  assert.equal(fetch.mock.calls[0].arguments[1].signal, signal);
});

test("rejects cross-source or malformed observations", () => {
  assert.throws(() => parseMonitoring(observation(), "other"));
  for (const change of [{ firing: -1 }, { promotion_eligible: true }, { telemetry_complete: false }, { status: "FAILED_CLOSED" }]) {
    const body = observation();
    Object.assign(body.summary, change);
    assert.throws(() => parseMonitoring(body, "monitor"));
  }
});

test("no observation is distinct from service failure", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 404 }));
  assert.equal(await fetchMonitoring("monitor", {}, new AbortController().signal), null);
  await assert.rejects(fetchMonitoring("../bad", {}, new AbortController().signal), /Invalid monitoring source/);
  assert.equal(fetch.mock.calls.length, 1);
});
