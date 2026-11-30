import assert from "node:assert/strict";
import { test } from "node:test";
import { apiFetch } from "../src/transport.ts";

test("API transport enforces origin, redirect, cache and referrer policy", async (t) => {
  const headers = { "X-OpsBlaze-Token": "fixture" };
  const signal = new AbortController().signal;
  const fetch = t.mock.method(globalThis, "fetch", async () => Response.json({ ok: true }));
  const response = await apiFetch("/v1/incidents?limit=1", {
    headers, signal, mode: "cors", redirect: "follow", cache: "force-cache",
    credentials: "include", referrerPolicy: "unsafe-url",
  });
  assert.equal(response.ok, true);
  assert.deepEqual(fetch.mock.calls[0].arguments, ["/v1/incidents?limit=1", {
    headers, signal, mode: "same-origin", redirect: "error", cache: "no-store",
    credentials: "same-origin", referrerPolicy: "no-referrer",
  }]);
});

test("invalid API paths never reach fetch", (t) => {
  const fetch = t.mock.method(globalThis, "fetch", () => assert.fail("invalid path sent"));
  for (const path of ["https://outside.example/v1/a", "//outside.example/v1/a", "/v1/../other",
    "/v1/%2e%2e/other", "/v1/a\\b", "/v1/a#fragment", "/v1/a\nb", "/v1/a b"]) {
    assert.throws(() => apiFetch(path), /Invalid API request path/);
  }
  assert.equal(fetch.mock.calls.length, 0);
});

test("API transport does not retry a failed or redirected write", async (t) => {
  const fetch = t.mock.method(globalThis, "fetch", async () => { throw new TypeError("fetch failed"); });
  await assert.rejects(apiFetch("/v1/incidents", { method: "POST", body: "{}" }), TypeError);
  assert.equal(fetch.mock.calls.length, 1);
});
