import assert from "node:assert/strict";
import fs from "node:fs";
import { test } from "node:test";
import { createIncidentReconnect } from "../src/incidentStream.ts";

function overloaded(status, retryAfter) {
  return new Response(null, { status, headers: { "Retry-After": retryAfter } });
}

test("busy stream and fallback retain the longest wait before reconnecting", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(Math, "random", () => 0.5);
  const retry = createIncidentReconnect(new AbortController().signal);
  retry.observe(overloaded(503, "3"));
  retry.observe(overloaded(429, "4"));
  retry.observe(overloaded(200, "60"));
  let complete = false;
  const waiting = retry.wait().then(() => { complete = true; });
  t.mock.timers.tick(4749);
  await Promise.resolve();
  assert.equal(complete, false);
  t.mock.timers.tick(1);
  await waiting;
  assert.equal(complete, true);
});

test("honors a server date and cancels the retry when leaving the incident", async (t) => {
  const now = Date.UTC(2026, 11, 19, 12);
  t.mock.timers.enable({ apis: ["setTimeout", "Date"], now });
  t.mock.method(Math, "random", () => 0);
  const controller = new AbortController();
  const retry = createIncidentReconnect(controller.signal);
  retry.observe(overloaded(503, new Date(now + 5000).toUTCString()));
  let complete = false;
  const waiting = retry.wait().then(() => { complete = true; });
  t.mock.timers.tick(3000);
  await Promise.resolve();
  assert.equal(complete, false);
  controller.abort();
  await waiting;
  assert.equal(complete, true);
});

test("invalid hints keep the normal reconnect interval", async (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  t.mock.method(Math, "random", () => 0);
  const retry = createIncidentReconnect(new AbortController().signal);
  retry.observe(overloaded(429, "unavailable"));
  let complete = false;
  const waiting = retry.wait().then(() => { complete = true; });
  t.mock.timers.tick(1499);
  await Promise.resolve();
  assert.equal(complete, false);
  t.mock.timers.tick(1);
  await waiting;
  assert.equal(complete, true);
});

test("both response paths feed the incident reconnect controller", () => {
  const source = fs.readFileSync(new URL("../src/WorkbenchApp.tsx", import.meta.url), "utf8");
  assert.match(source, /observeRetry\(response\);\s+if \(await resyncAfterGap\(response\)\) return/);
  assert.match(source, /retry\.observe\(response\);\s+if \(await resyncAfterGap\(response\)\) continue/);
  assert.match(source, /pollFallback\(retry\.observe\)/);
  assert.match(source, /await retry\.wait\(\)/);
});
