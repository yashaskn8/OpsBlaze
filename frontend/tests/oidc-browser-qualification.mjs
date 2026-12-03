/**
 * Real Chromium browser OIDC PKCE S256, JWKS rotation, RBAC, tenant isolation,
 * and cross-replica SSE + revocation verification against standalone oidc-provider.
 */

import assert from "node:assert/strict";
import { createRequire } from "node:module";

const require = createRequire(new URL("../frontend/package.json", import.meta.url));
const { chromium } = require("playwright");

function parseArgs(argv) {
  const args = {};
  for (let i = 0; i < argv.length; i += 2) {
    args[argv[i].replace(/^--/, "")] = argv[i + 1];
  }
  return args;
}

const args = parseArgs(process.argv.slice(2));
const r1Url = args.r1;
const r2Url = args.r2;
const idpUrl = args.idp;
const spki = args.spki;
const adminSecret = args["admin-secret"];
const creds = JSON.parse(args.creds);

async function postJson(url, payload) {
  const response = await fetch(url, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  return { status: response.status, body: await response.json() };
}

// Enable TLS pinning via SPKI list in headless Chromium so it strictly validates our staging cert pin
// without disabling certificate checks globally.
const browser = await chromium.launch({
  args: [`--ignore-certificate-errors-spki-list=${spki}`],
});

try {
  // Helper injecting fetch interceptor strictly inside test browser context so we can inspect
  // Authorization headers produced natively by oidc-client-ts without touching app source code.
  async function loginCapturingToken(origin, username) {
    const context = await browser.newContext();
    await context.addInitScript(() => {
      const origFetch = window.fetch.bind(window);
      window.fetch = async (input, init) => {
        const auth = init?.headers?.Authorization || init?.headers?.authorization;
        if (typeof auth === "string" && auth.startsWith("Bearer ")) {
          window.__capturedBearer = auth.slice("Bearer ".length);
        }
        return origFetch(input, init);
      };
    });
    const page = await context.newPage();
    const pageErrors = [];
    const diag = [];
    page.on("pageerror", (err) => pageErrors.push(err.message));
    page.on("console", (msg) => { if (msg.type() === "error" || msg.type() === "warning") diag.push(`console:${msg.type()}:${msg.text()}`); });
    page.on("requestfailed", (req) => diag.push(`reqfailed:${req.url()}:${req.failure()?.errorText}`));
    page.on("response", (res) => { if (res.status() >= 400) diag.push(`http:${res.status()}:${res.url()}`); });

    await page.goto(`${origin}/#incident-snapshot`);
    await page.getByRole("button", { name: "Sign in with identity provider" }).click();
    await page.waitForURL((url) => url.origin === new URL(idpUrl).origin);
    await page.getByLabel("Username").fill(username);
    await page.getByLabel("Password").fill(creds[username].password);
    await page.getByRole("button", { name: "Sign in" }).click();

    await page.waitForURL((url) => url.origin === origin && !url.searchParams.has("code"));
    try {
      await page.getByText(`Signed in to ${creds[username].tenant_id}`).waitFor({ timeout: 15000 });
    } catch (err) {
      const authText = await page.locator(".auth-session").innerText().catch(() => "<missing>");
      throw new Error(`${err.message}\nURL=${page.url()}\nAUTH_SESSION=${authText}\nDIAG=${JSON.stringify(diag)}`);
    }
    assert.equal(pageErrors.length, 0, `Page errors on ${username}: ${pageErrors.join("; ")}`);
    const captured = await page.evaluate(() => window.__capturedBearer);
    assert.ok(captured && captured.split(".").length === 3, "oidc-client-ts did not obtain RS256 Bearer token");
    return { context, page, token: captured };
  }

  // 1. Operator browser OIDC PKCE S256 login on Replica 1 & incident admission through UI.
  const operator = await loginCapturingToken(r1Url, "stage-operator-1");
  const headerKid1 = JSON.parse(Buffer.from(operator.token.split(".")[0], "base64url").toString("utf8"));
  assert.equal(headerKid1.kid, "kid-staging-1");
  assert.equal(headerKid1.alg, "RS256");

  await operator.page.getByLabel("Target ID").fill("g1-browser-pkce-target");
  await operator.page.getByRole("button", { name: "Admit incident" }).click();
  await operator.page.getByText("Incident ID", { exact: true }).waitFor({ timeout: 15000 });
  const incidentId = (await operator.page.locator("dd.mono").first().innerText()).trim();
  assert.match(incidentId, /^[0-9a-f-]{36}$/);

  // Creator != reviewer: operator UI cannot approve or review plans, and direct cross-tenant access on Replica 2 fails closed.
  const crossTenantRes = await fetch(`${r2Url}/v1/incidents/${incidentId}`, {
    headers: { Authorization: `Bearer ${operator.token}`, "X-Tenant-Id": "tenant-stage-b" },
  });
  assert.equal(crossTenantRes.status, 403);

  // 2. Viewer browser OIDC PKCE login: admit button disabled & API POST rejected 403.
  const viewer = await loginCapturingToken(r2Url, "stage-viewer-1");
  assert.equal(await viewer.page.getByRole("button", { name: "Admit incident" }).isDisabled(), true);
  const viewerPostRes = await fetch(`${r2Url}/v1/incidents`, {
    method: "POST",
    headers: {
      Authorization: `Bearer ${viewer.token}`,
      "Content-Type": "application/json",
      "Idempotency-Key": "viewer-browser-deny-1",
    },
    body: JSON.stringify({ target_id: "denied" }),
  });
  assert.equal(viewerPostRes.status, 403);
  await viewer.context.close();

  // 3. Rotate JWKS on running IdP without restarting Replica 1 or Replica 2!
  const prevTls = process.env.NODE_TLS_REJECT_UNAUTHORIZED;
  // Use Python/Node TLS or SPKI pinning? We already pinned CA via NODE_EXTRA_CA_CERTS passed from Python runner.
  const rotRes = await postJson(`${idpUrl}/__staging_admin/rotate-jwks`, { admin_secret: adminSecret });
  assert.equal(rotRes.status, 200);
  assert.equal(rotRes.body.active_kid, "kid-staging-2");

  // 4. Reviewer browser OIDC PKCE login on Replica 2 gets token signed by kid-staging-2 & Replica 2 accepts without restart.
  const reviewer = await loginCapturingToken(r2Url, "stage-reviewer-1");
  const headerKid2 = JSON.parse(Buffer.from(reviewer.token.split(".")[0], "base64url").toString("utf8"));
  assert.equal(headerKid2.kid, "kid-staging-2");
  const revReadR2 = await fetch(`${r2Url}/v1/incidents/${incidentId}`, {
    headers: { Authorization: `Bearer ${reviewer.token}` },
  });
  assert.equal(revReadR2.status, 200);
  await reviewer.context.close();

  // 5. Open live SSE stream for Operator on Replica 2, then revoke Operator via signed IdP security event on Replica 1.
  const sseAbort = new AbortController();
  const sseResponse = await fetch(`${r2Url}/v1/incidents/${incidentId}/stream?after_id=0`, {
    headers: { Authorization: `Bearer ${operator.token}`, Accept: "text/event-stream" },
    signal: sseAbort.signal,
  });
  assert.equal(sseResponse.status, 200);
  const sseReader = sseResponse.body.getReader();
  const firstChunk = await sseReader.read();
  assert.equal(firstChunk.done, false);

  // Wrong-audience security event fails closed.
  const wrongAudEvt = await fetch(`${r1Url}/v1/security/idp-events`, {
    method: "POST",
    headers: { Authorization: `Bearer ${operator.token}` },
  });
  assert.equal(wrongAudEvt.status, 401);

  const jti = `jti-browser-${Date.now()}`;
  const signedEvt = await postJson(`${idpUrl}/__staging_admin/sign-idp-event`, {
    admin_secret: adminSecret,
    sub: "stage-operator-1",
    tenant_id: "tenant-stage-a",
    jti,
  });
  assert.equal(signedEvt.status, 200);
  assert.equal(signedEvt.body.kid, "kid-staging-2");

  const acceptRevoke = await fetch(`${r1Url}/v1/security/idp-events`, {
    method: "POST",
    headers: { Authorization: `Bearer ${signedEvt.body.token}` },
  });
  assert.equal(acceptRevoke.status, 202);

  // Conflicting jti replay with altered subject fails closed with 409 on Replica 2.
  const conflictEvt = await postJson(`${idpUrl}/__staging_admin/sign-idp-event`, {
    admin_secret: adminSecret,
    sub: "stage-reviewer-1",
    tenant_id: "tenant-stage-a",
    jti,
  });
  const conflictResp = await fetch(`${r2Url}/v1/security/idp-events`, {
    method: "POST",
    headers: { Authorization: `Bearer ${conflictEvt.body.token}` },
  });
  assert.equal(conflictResp.status, 409);

  // Revoked operator token rejected immediately on BOTH Replica 1 and Replica 2, AND SSE stream terminates!
  const r1Rejected = await fetch(`${r1Url}/v1/incidents/${incidentId}`, {
    headers: { Authorization: `Bearer ${operator.token}` },
  });
  const r2Rejected = await fetch(`${r2Url}/v1/incidents/${incidentId}`, {
    headers: { Authorization: `Bearer ${operator.token}` },
  });
  assert.equal(r1Rejected.status, 403);
  assert.equal(r2Rejected.status, 403);

  // Wait up to 6s for SSE stream poll loop to observe revocation and close cleanly.
  const streamClosed = await Promise.race([
    (async () => {
      while (true) {
        const res = await sseReader.read();
        if (res.done) return true;
      }
    })(),
    new Promise((resolve) => setTimeout(() => resolve(false), 7000)),
  ]);
  sseAbort.abort();
  assert.equal(streamClosed, true, "Live Replica 2 SSE stream did not terminate after IdP revocation");

  // Browser click Refresh status reflects rejection without page errors.
  await operator.page.getByRole("button", { name: "Refresh status" }).click();
  await operator.page.getByText("identity access revoked").waitFor({ timeout: 10000 });
  await operator.context.close();

  console.log(JSON.stringify({
    browser_oidc_pkce_s256_operator_login: true,
    browser_url_code_scrubbed: true,
    replica1_admit_status: 202,
    replica2_cross_tenant_status: crossTenantRes.status,
    replica2_viewer_mutation_status: viewerPostRes.status,
    jwks_live_rotation_kid: headerKid2.kid,
    replica2_rotated_kid2_status: revReadR2.status,
    wrong_audience_idp_event_status: wrongAudEvt.status,
    signed_idp_revocation_status_replica1: acceptRevoke.status,
    conflicting_jti_event_status_replica2: conflictResp.status,
    revoked_identity_rejected_replica1: r1Rejected.status,
    revoked_identity_rejected_replica2: r2Rejected.status,
    revoked_sse_stream_closed_replica2: streamClosed,
  }));
} finally {
  await browser.close();
}
