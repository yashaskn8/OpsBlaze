import assert from "node:assert/strict";
import { test } from "node:test";
import {
  detail, fetchQueueHealth, fetchDeadLetters, fetchEvidencePage,
  fetchInvestigation, fetchLineageRecordDetail, finishReview,
} from "../src/api.ts";
import { emptyDiagnostics, snapshotAgeSeconds } from "../src/clientDiagnostics.ts";
import { consumeIncidentStream } from "../src/incidentStream.ts";
import { advisoryFallbackMessage, handoffGuidance } from "../src/investigationGuidance.ts";

const transportPolicy = {
  mode: "same-origin", credentials: "same-origin", redirect: "error",
  cache: "no-store", referrerPolicy: "no-referrer",
};

test("queue request uses the caller's headers and original read-only path", async (t) => {
  const headers = { Authorization: "Bearer synthetic-test" };
  const payload = { pending_outbox: 3 };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  assert.deepEqual(await fetchQueueHealth(headers), payload);
  assert.equal(fetch.mock.calls.length, 1);
  assert.deepEqual(fetch.mock.calls[0].arguments, ["/v1/operations/queues", { headers, ...transportPolicy }]);
});

test("investigation requests carry the current scope and reject mismatched snapshots", async (t) => {
  const headers = { "X-Tenant-Id": "synthetic" };
  const signal = new AbortController().signal;
  const payload = { incident: { id: "first" }, steps: [] };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  assert.deepEqual(await fetchInvestigation("first", headers, signal), payload);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    "/v1/incidents/first/investigation", { headers, signal, ...transportPolicy },
  ]);
  await assert.rejects(fetchInvestigation("other", headers, signal), /selected incident/);
});

test("review completion refetches for success, conflict and forbidden responses", async () => {
  let refreshed = 0;
  const refresh = async () => { refreshed += 1; };
  await finishReview(Response.json({}, { status: 201 }), refresh);
  for (const status of [409, 403]) {
    await assert.rejects(
      finishReview(Response.json({ detail: "Review changed" }, { status }), refresh),
      /Review changed/,
    );
  }
  assert.equal(refreshed, 3);
  await assert.rejects(
    finishReview(Response.json({ detail: "Database offline" }, { status: 503 }), refresh),
    /Database offline/,
  );
  assert.equal(refreshed, 3);
});

test("investigation handoff directs operators to scoped read-only checks", () => {
  assert.match(handoffGuidance("TOOL_UNAVAILABLE"), /read-only observation/);
  assert.match(handoffGuidance("TOOL_BLOCKED"), /authorization and target scope/);
  assert.match(handoffGuidance("BUDGET_EXHAUSTED"), /runbook for escalation/);
  assert.match(handoffGuidance("VERSION_CHANGED"), /current target version/);
  assert.match(handoffGuidance("UNLINKED_EVIDENCE"), /fresh evidence/);
  assert.equal(handoffGuidance("unknown untrusted text"), handoffGuidance(undefined));
  assert.match(advisoryFallbackMessage("PROVIDER_UNAVAILABLE"), /did not return usable guidance/);
  assert.match(advisoryFallbackMessage("PROVIDER_TIMEOUT"), /exceeded the response deadline/);
  assert.match(advisoryFallbackMessage("BUDGET_DENIED"), /budget was unavailable/);
  assert.match(advisoryFallbackMessage("BUDGET_EXCEEDED"), /exceeded the reserved token budget/);
  assert.match(advisoryFallbackMessage("INVALID_RESPONSE"), /outside the investigation contract/);
  assert.match(advisoryFallbackMessage("CONTEXT_UNAVAILABLE"), /fresh health observation/);
  assert.equal(advisoryFallbackMessage("unknown untrusted text"), "The advisory result was unavailable.");
});

test("dead-letter request preserves cursor, page limit and caller identity", async (t) => {
  const headers = { "X-Tenant-Id": "synthetic", "X-OpsBlaze-Token": "test-only" };
  const payload = { records: [], next_cursor: null, metadata_only: true };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  assert.deepEqual(await fetchDeadLetters(headers, 42), payload);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    "/v1/operations/dead-letters?cursor=42&limit=25", { headers, ...transportPolicy },
  ]);
});

test("HTTP failures preserve the API error and never return a successful payload", async (t) => {
  t.mock.method(globalThis, "fetch", async () =>
    Response.json({ detail: "Access denied" }, { status: 403 }));
  await assert.rejects(fetchQueueHealth({}), { message: "Access denied" });
  await assert.rejects(fetchDeadLetters({}, 0), { message: "Access denied" });
  assert.equal(detail(null), "Request failed");
  assert.equal(detail({ detail: ["invalid"] }), '["invalid"]');
});

test("incident stream receives split frames and reports disconnection on clean EOF", async () => {
  const events = [];
  const encoder = new TextEncoder();
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(encoder.encode('event: incident\r'));
      controller.enqueue(encoder.encode('\ndata: {"id":1}\r\n\r'));
      controller.enqueue(encoder.encode('\nevent: gap\ndata: {"min_after_id":5}\n\n'));
      controller.close();
    },
  });
  await consumeIncidentStream(stream, new AbortController().signal, {
    onOpen: async () => events.push("live"),
    onFrame: async lines => events.push(lines),
    onClose: () => events.push("stale"),
  });
  assert.deepEqual(events, [
    "live", ['event: incident', 'data: {"id":1}'],
    ['event: gap', 'data: {"min_after_id":5}'], "stale",
  ]);
  assert.equal(stream.locked, false);
});

test("failed snapshot refresh cancels the opened stream before retry", async () => {
  let cancelled = false;
  let closed = false;
  const stream = new ReadableStream({ cancel() { cancelled = true; } });
  await assert.rejects(consumeIncidentStream(stream, new AbortController().signal, {
    onOpen: async () => { throw new Error("snapshot unavailable"); },
    onFrame: async () => assert.fail("failed snapshots must not deliver events"),
    onClose: () => { closed = true; },
  }), /snapshot unavailable/);
  assert.equal(closed, true);
  assert.equal(cancelled, true);
  assert.equal(stream.locked, false);
});

test("oversized complete notification is rejected before handling", async () => {
  const stream = new ReadableStream({
    start(controller) {
      controller.enqueue(new TextEncoder().encode("data: " + "x".repeat(16_384) + "\n\n"));
    },
  });
  await assert.rejects(consumeIncidentStream(stream, new AbortController().signal, {
    onOpen: async () => {},
    onFrame: async () => assert.fail("oversized notification was delivered"),
    onClose: () => {},
  }), /invalid event stream/);
  assert.equal(stream.locked, false);
});

test("lineage record detail enforces exact incident and node scope", async (t) => {
  const headers = { "X-Tenant-Id": "synthetic", "X-OpsBlaze-Token": "test-only" };
  const payload = {
    id: "hypothesis:rec-1",
    kind: "hypothesis",
    record_id: "rec-1",
    incident_id: "inc-1",
    status: "PROPOSED",
    authority_kind: "MODEL_OR_INVESTIGATION_CLAIM",
    verified_outcome: false,
    unresolved_or_failed: false,
    details: { claim_only: true },
    trace_refs: [],
  };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(payload));
  assert.deepEqual(await fetchLineageRecordDetail("inc-1", "hypothesis", "rec-1", headers), payload);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    "/v1/incidents/inc-1/lineage/record/hypothesis/rec-1", { headers, ...transportPolicy },
  ]);
  await assert.rejects(
    fetchLineageRecordDetail("other-inc", "hypothesis", "rec-1", headers),
    /selected node/,
  );
});

test("evidence paging preserves cursor and non-sensitive client diagnostics stay bounded", async (t) => {
  const headers = { "X-Tenant-Id": "synthetic", "X-OpsBlaze-Token": "secret-tok" };
  const page = { items: [{ id: "ev-1", source: "simulator.health", validity: "VALID", redacted_excerpt: '{"healthy":false}' }], next_cursor: "ev-1" };
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json(page));
  assert.deepEqual(await fetchEvidencePage("inc-1", headers, "ev-0", 25), page);
  assert.deepEqual(fetch.mock.calls[0].arguments, [
    "/v1/incidents/inc-1/evidence/page?limit=25&cursor=ev-0", { headers, ...transportPolicy },
  ]);

  const diag = emptyDiagnostics();
  assert.equal(snapshotAgeSeconds(diag, 10_000), null);
  diag.lastSnapshotAtMs = 4_000;
  assert.equal(snapshotAgeSeconds(diag, 11_500), 7);
  assert.equal(snapshotAgeSeconds(diag, 1_000), 0);
  assert.equal("secret-tok" in diag, false);
});

test("evidence requests use the selected incident's cancellation signal", async (t) => {
  const controller = new AbortController();
  t.mock.method(globalThis, "fetch", (_path, { signal }) => new Promise((_, reject) => {
    assert.equal(signal, controller.signal);
    signal.addEventListener("abort", () => reject(signal.reason), { once: true });
  }));
  const response = fetchEvidencePage("inc-1", {}, "ev-0", undefined, controller.signal);
  controller.abort();
  await assert.rejects(response, { name: "AbortError" });
});

test("a frame at the size limit survives a split line ending", async () => {
  const frame = "data: " + "x".repeat(16_384 - 6);
  const encoder = new TextEncoder();
  for (const delimiter of ["\n\n", "\r\n\r\n", "\n\r\n", "\r\n\n"]) {
    for (let split = 1; split < delimiter.length; split++) {
      const frames = [];
      const stream = new ReadableStream({
        start(controller) {
          controller.enqueue(encoder.encode(frame + delimiter.slice(0, split)));
          controller.enqueue(encoder.encode(delimiter.slice(split)));
          controller.close();
        },
      });
      await consumeIncidentStream(stream, new AbortController().signal, {
        onOpen: async () => {},
        onFrame: async lines => frames.push(lines),
        onClose: () => {},
      });
      assert.deepEqual(frames, [[frame]]);
      assert.equal(stream.locked, false);
    }
  }
});

test("aborting an idle incident stream cancels its pending read", { timeout: 1000 }, async () => {
  const controller = new AbortController();
  let startedReading;
  const reading = new Promise(resolve => { startedReading = resolve; });
  let cancellations = 0;
  const stream = new ReadableStream({
    pull() { startedReading(); },
    cancel() { cancellations++; },
  }, { highWaterMark: 0 });
  const consuming = consumeIncidentStream(stream, controller.signal, {
    onOpen: async () => {},
    onFrame: async () => assert.fail("an idle connection has no frames"),
    onClose: () => assert.fail("intentional cancellation isn't a disconnect"),
  });
  await reading;
  controller.abort();
  await consuming;
  assert.equal(cancellations, 1);
  assert.equal(stream.locked, false);
});

test("a split delimiter does not allow an over-limit incident frame", async () => {
  const encoder = new TextEncoder();
  let reads = 0;
  const stream = new ReadableStream({
    pull(controller) {
      reads++;
      controller.enqueue(encoder.encode("data: " + "x".repeat(16_385 - 6) + "\r\n\r"));
    },
  }, { highWaterMark: 0 });
  await assert.rejects(consumeIncidentStream(stream, new AbortController().signal, {
    onOpen: async () => {},
    onFrame: async () => assert.fail("oversized notification was delivered"),
    onClose: () => {},
  }), /invalid event stream/);
  assert.equal(reads, 1);
  assert.equal(stream.locked, false);
});

test("one transport chunk can carry many bounded frames without a chunk-sized text allocation", async (t) => {
  const bytes = new TextEncoder().encode(("data: " + "é".repeat(1500) + "\r\n\r\n").repeat(31));
  const lengths = [];
  const decode = TextDecoder.prototype.decode;
  t.mock.method(TextDecoder.prototype, "decode", function (input, options) {
    lengths.push(input.byteLength);
    return decode.call(this, input, options);
  });
  const body = new ReadableStream({ start(c) { c.enqueue(bytes); c.close(); } });
  let delivered = 0;
  await consumeIncidentStream(body, new AbortController().signal, {
    onOpen: async () => {},
    onFrame: async lines => {
      assert.deepEqual(lines, ["data: " + "é".repeat(1500)]);
      delivered++;
    },
    onClose: () => {},
  });
  assert.equal(delivered, 31);
  assert.ok(lengths.length > 1 && Math.max(...lengths) <= 16_384);
});
