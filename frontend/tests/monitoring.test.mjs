import assert from "node:assert/strict";
import { test } from "node:test";
import { fetchMonitoring, parseMonitoring, fetchMonitoringHistory, parseMonitoringHistory } from "../src/monitoring.ts";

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

test("preserves validated request rate and saturation while supporting historical observations", () => {
  const body = observation();
  const slot = { slot: 1, region: "Other", state: "ATTENTION", firing: 1, pending: 0,
    p50_ms: null, p95_ms: null, p99_ms: null, error_ratio_1h: null, availability_7d: null,
    slo_objective: null, slo_state: null, slo_burn_1h: null, slo_burn_6h: null };
  body.summary.dashboard = [slot];
  assert.equal(parseMonitoring(body, "monitor").summary.dashboard[0].requests_per_second, null);
  Object.assign(slot, { requests_per_second: 0, saturation_ratio: 0.64 });
  const measured = parseMonitoring(body, "monitor").summary.dashboard[0];
  assert.equal(measured.requests_per_second, 0);
  assert.equal(measured.saturation_ratio, 0.64);
  slot.saturation_ratio = 1.01;
  assert.throws(() => parseMonitoring(body, "monitor"), /Invalid dashboard measurement/);
});

test("no observation is distinct from service failure", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => new Response(null, { status: 404 }));
  assert.equal(await fetchMonitoring("monitor", {}, new AbortController().signal), null);
  await assert.rejects(fetchMonitoring("../bad", {}, new AbortController().signal), /Invalid monitoring source/);
  assert.equal(fetch.mock.calls.length, 1);
});

function history() {
  return { source_id: "monitor", window: "1h", start_at: "2026-11-29T23:30:00Z", end_at: "2026-11-30T00:30:00Z",
    observations: [observation()], truncated: false };
}

test("history projects only validated observations, retaining an empty window", () => {
  assert.deepEqual(parseMonitoringHistory(history(), "monitor", "1h"), history());
  const empty = { ...history(), observations: [] };
  assert.deepEqual(parseMonitoringHistory(empty, "monitor", "1h"), empty);
});

test("history rejects foreign, out-of-window, unsorted, duplicated and oversized data", () => {
  const first = observation(), earlier = { ...first, snapshot_sha256: "b".repeat(64), observed_at: "2026-11-29T23:45:00Z" };
  const invalid = [
    { ...history(), source_id: "other" },
    { ...history(), window: "7d" },
    { ...history(), start_at: "2026-11-29T23:30:00" },
    { ...history(), start_at: "2026-11-29T22:30:00Z" },
    { ...history(), observations: [{ ...first, source_id: "other" }] },
    { ...history(), observations: [{ ...first, observed_at: "2026-11-30T00:31:00Z" }] },
    { ...history(), observations: [first, earlier] },
    { ...history(), observations: [first, first] },
    { ...history(), observations: Array(121).fill(first) },
    { ...history(), truncated: true },
  ];
  for (const value of invalid) assert.throws(() => parseMonitoringHistory(value, "monitor", "1h"));
});

test("inconsistent aggregate alert counts and unsupported decisions fail closed", () => {
  for (const change of [{ firing: 5000, pending: 1 }, { unmatched: 2 }, { decision: "NO_ACTIVE_ALERTS" },
    { status: "FAILED_CLOSED", decision: "ABSTAIN" }]) {
    const body = observation();
    Object.assign(body.summary, change);
    assert.throws(() => parseMonitoring(body, "monitor"));
  }
});

test("history uses bounded same-origin request and propagates authorization and cancellation", async t => {
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(history()));
  const signal = new AbortController().signal;
  assert.deepEqual(await fetchMonitoringHistory("monitor", "1h", { Authorization: "Bearer fixture" }, signal), history());
  assert.equal(fetch.mock.calls[0].arguments[0], "/v1/monitoring/history?source_id=monitor&window=1h&limit=120");
  assert.equal(fetch.mock.calls[0].arguments[1].headers.Authorization, "Bearer fixture");
  assert.equal(fetch.mock.calls[0].arguments[1].signal, signal);
  await assert.rejects(fetchMonitoringHistory("../invalid", "1h", {}, signal));
  assert.equal(fetch.mock.calls.length, 1);
});

test("rejects contradictory partial latency percentiles without rejecting consistent gaps", () => {
  const body = observation();
  const slot = { slot: 1, region: "Other", state: "ATTENTION", firing: 1, pending: 0,
    p50_ms: 20, p95_ms: null, p99_ms: 90, error_ratio_1h: null, availability_7d: null,
    slo_objective: null, slo_state: null, slo_burn_1h: null, slo_burn_6h: null };
  body.summary.dashboard = [slot];
  assert.equal(parseMonitoring(body, "monitor").summary.dashboard[0].p95_ms, null);
  slot.p50_ms = 91;
  assert.throws(() => parseMonitoring(body, "monitor"), /Inconsistent dashboard service/);
});
