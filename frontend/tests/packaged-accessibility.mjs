import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "playwright";

const fixture = fileURLToPath(new URL("./workbench_server.py", import.meta.url));
const operator = randomBytes(24).toString("hex");
const reviewer = randomBytes(24).toString("hex");
const server = spawn(process.env.OPSBLAZE_TEST_PYTHON || "python", [fixture], {
  stdio: ["pipe", "pipe", "inherit"], windowsHide: true,
  env: { ...process.env, OPSBLAZE_LOCAL_TOKEN: operator, OPSBLAZE_REVIEW_TOKEN: reviewer },
});
const exited = once(server, "exit");
const lines = createInterface({ input: server.stdout });
let browser;
try {
  const [line] = await once(lines, "line", { signal: AbortSignal.timeout(20000) });
  assert.match(line, /^WORKBENCH_PORT=\d+$/);
  const origin = "http://127.0.0.1:" + line.split("=")[1];
  const deadline = Date.now() + 15000;
  let profile;
  while (!profile && Date.now() < deadline && server.exitCode === null) {
    try {
      const response = await fetch(origin + "/release-profile");
      if (response.ok) profile = await response.json();
    } catch (error) {
      if (error.cause?.code !== "ECONNREFUSED") throw error;
    }
    if (!profile) await delay(100);
  }
  assert.equal(profile?.effect_scope, "simulator_only");
  assert.equal((await fetch(origin + "/v1/incidents")).status, 422);
  assert.equal((await fetch(origin + "/v1/incidents", {
    headers: { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": "invalid-fixture" },
  })).status, 401);
  browser = await chromium.launch({ channel: process.env.OPSBLAZE_BROWSER_CHANNEL || undefined });
  const context = await browser.newContext();
  const page = await context.newPage();
  const workspaces = [
    ["Overview", "Operations Overview"], ["Incidents", "Incident operations"], ["Investigations", "Investigations"],
    ["Services", "Services"], ["Telemetry", "Telemetry"], ["Approvals", "Approvals"], ["Runbooks", "Runbooks"],
    ["Trace Explorer", "Trace Explorer"], ["Operational Memory", "Operational Memory"], ["Audit Logs", "Audit Logs"], ["Settings", "Settings"], ["Replay lab", "Replay lab"],
  ];
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(origin);
    await page.getByLabel("Local API token").fill(operator);
    const target = `synthetic-target-${width}`;
    await page.getByLabel("Target ID").fill(target);
    await page.getByRole("button", { name: "Admit incident" }).press("Enter");
    await page.getByText("Incident ID", { exact: true }).waitFor();
    const response = await context.request.get(origin + "/v1/incidents", {
      headers: { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": operator },
    });
    assert.equal(response.status(), 200);
    const admitted = (await response.json()).find(row => row.target_id === target);
    assert.ok(admitted, "admission must reach the database");
    const snapshot = await context.request.get(origin + "/v1/incidents/" + admitted.id, {
      headers: { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": operator },
    });
    assert.equal(snapshot.status(), 200);
    assert.equal(snapshot.headers().etag, `"${(await snapshot.json()).status_version}"`);
    await page.getByRole("combobox", { name: "Handoff reason" }).selectOption("LOW_CONFIDENCE");
    const escalate = page.getByRole("button", { name: "Escalate handoff" });
    await page.getByRole("button", { name: "Escalate handoff" }).and(page.locator(":enabled")).waitFor();
    await context.setOffline(true);
    try {
      await escalate.and(page.locator(":disabled")).waitFor({ timeout: 10_000 });
      assert.ok(await page.getByRole("button", { name: "Request cancellation" }).isDisabled());
    } finally {
      await context.setOffline(false);
    }
    await escalate.and(page.locator(":enabled")).waitFor();
    const diagnostics = page.locator(".stream-diagnostics");
    await diagnostics.locator("summary").press("Enter");
    assert.match(await diagnostics.innerText(), /Disconnects\s+1\s+Event gaps\s+0\s+Snapshot age\s+\d+ s\s+Client errors\s+0/);
    console.log(`${width}px stream loss: writes disabled until the authoritative snapshot reconnects`);
    await escalate.press("Enter");
    await page.getByText("Obtain an independent read-only observation", { exact: true }).waitFor();
    await page.reload();
    await page.getByLabel("Local API token").fill(operator);
    const register = page.locator("#recent-incidents");
    await register.getByRole("button", { name: "Load from server" }).press("Enter");
    await register.getByRole("button", { name: new RegExp(target) }).press("Enter");
    await page.getByText("low confidence", { exact: true }).waitFor();
    await page.getByText("Obtain an independent read-only observation", { exact: true }).waitFor();
    console.log(`${width}px operator handoff: reason and read-only guidance survive reload`);
    await register.getByRole("button", { name: "Load from server" }).press("Enter");
    await register.getByRole("button", { name: /citation-fixture/ }).press("Enter");
    const hypotheses = page.getByRole("list", { name: "Competing hypotheses", exact: true });
    await hypotheses.waitFor();
    assert.match(await hypotheses.innerText(), /No simulator fault observed · supported/);
    assert.match(await hypotheses.innerText(), /Simulator target may be unhealthy · refuted/);
    for (const citation of ["Supporting evidence 1 for No simulator fault observed",
      "Counterevidence 1 for Simulator target may be unhealthy"]) {
      const link = hypotheses.getByRole("link", { name: citation, exact: true });
      const destination = await link.getAttribute("href");
      assert.match(destination, /^#investigation-/);
      await link.press("Enter");
      await page.waitForFunction(id => document.activeElement?.id === id, destination.slice(1));
      assert.match(await page.locator(destination).innerText(), /simulator\.health.*VALID[\s\S]*"healthy":true/);
    }
    console.log(`${width}px hypothesis citations: keyboard reveals scoped evidence and moves focus`);
    for (const [link, title] of workspaces) {
      const nav = link === "Replay lab"
        ? page.locator(".rail-scope").getByRole("link", { name: link, exact: true })
        : page.getByRole("navigation", { name: "Workbench sections" }).getByRole("link", { name: link, exact: true });
      await nav.focus();
      await nav.press("Enter");
      await page.getByRole("heading", { name: title, level: 1 }).waitFor();
      if (link === "Overview") {
        const overview = page.getByRole("region", { name: "Operations overview" });
        await overview.getByText(/^Fetched /).waitFor();
        await overview.getByLabel("Search recent incidents").fill("no-match-fixture-2026");
        await overview.getByText("No matching active records.", { exact: true }).waitFor();
        await overview.getByLabel("Search recent incidents").fill("");
        assert.ok(await overview.getByRole("link", { name: "Review recovery plan" }).isVisible());
        for (const [desktopWidth, height] of [[1024, 768], [1280, 720], [1440, 900], [1533, 730], [1672, 941], [1920, 1080]]) {
          await page.setViewportSize({ width: desktopWidth, height });
          const clipped = await overview.evaluate(element => {
            const edge = document.documentElement.clientWidth;
            return [...element.querySelectorAll(".ov-top-actions, .ov-head-actions, .ov-panel, .ov-legend, .ov-table")]
              .filter(panel => {
                const { left, right } = panel.getBoundingClientRect();
                return left < 0 || right > edge + 1 || panel.scrollWidth > panel.clientWidth + 1;
              }).map(panel => panel.className);
          });
          assert.deepEqual(clipped, [], `dashboard content extends beyond the viewport at ${desktopWidth}px`);
        }
        if (width === 1280) {
          await page.setViewportSize({ width: 1533, height: 730 });
          for (let index = 0; index < 4; index += 1) {
            const extra = await context.request.post(origin + "/v1/incidents", {
              headers: { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": operator, "Idempotency-Key": `dashboard-scroll-${index}` },
              data: { target_id: `dashboard-scroll-${index}` },
            });
            assert.equal(extra.status(), 202);
          }
          await overview.getByRole("button", { name: "Refresh snapshot" }).press("Enter");
          const showRows = overview.getByRole("button", { name: /Show all .* matching incidents/ });
          await showRows.press("Enter");
          const table = overview.getByRole("region", { name: "Active incident results" });
          assert.ok(await table.getByRole("row").count() >= 5);
          assert.equal(await table.evaluate(el => el.scrollHeight === el.clientHeight), true);
          await overview.focus();
          await page.keyboard.press("End");
          await page.waitForFunction(() => window.scrollY > 0 &&
            window.scrollY + document.documentElement.clientHeight >= document.documentElement.scrollHeight - 2);
          assert.equal(await overview.getByRole("link", { name: "Review recovery plan" }).evaluate(el => {
            const { bottom, top } = el.getBoundingClientRect();
            return top >= 0 && bottom <= document.documentElement.clientHeight;
          }), true, "the recovery action must be reachable at the bottom of the document");
          await page.evaluate(() => window.scrollTo({ top: 0, behavior: "instant" }));
          await page.waitForFunction(() => window.scrollY <= 1);
          await page.mouse.move(750, 620);
          await page.mouse.wheel(0, 1600);
          await page.waitForFunction(() => window.scrollY > 0 &&
            window.scrollY + document.documentElement.clientHeight >= document.documentElement.scrollHeight - 2);
          await overview.getByRole("button", { name: "Show fewer incidents" }).press("Enter");
          console.log("1533x730 Overview: keyboard and wheel reached the bottom with expanded incident rows");
        }
        await page.setViewportSize({ width, height: 900 });
      }
      if (link === "Incidents") {
        const register = page.locator(".incident-command-left");
        const open = page.getByRole("button", { name: "Open selected incident" });
        await open.waitFor();
        const before = await register.evaluate(el => el.getBoundingClientRect().width);
        await open.press("Enter");
        const drawer = page.getByRole("dialog", { name: "Incident details" });
        await drawer.waitFor();
        assert.equal(await register.evaluate(el => el.getBoundingClientRect().width), before, "drawer must not resize underlying register");
        assert.match(new URL(page.url()).hash, /^#incident-snapshot\/[0-9a-f-]{36}$/);
        await page.keyboard.press("Escape");
        await drawer.waitFor({ state: "hidden" });
        await page.waitForFunction(() => location.hash === "#incident-snapshot");
        await page.goBack();
        await drawer.waitFor();
        await drawer.getByRole("button", { name: "Close", exact: true }).press("Enter");
        await drawer.waitFor({ state: "hidden" });
        await page.waitForFunction(() => location.hash === "#incident-snapshot");
        console.log(`${width}px incident drawer: no register resize, Escape and history navigation`);
      }
      assert.equal(await page.getByText("Simulator recovery only", { exact: true }).isVisible(), true, title);
      assert.ok(await page.evaluate(() => document.documentElement.scrollWidth <= document.documentElement.clientWidth), title);
      const scan = await new AxeBuilder({ page }).withTags([
        "wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa",
      ]).analyze();
      const failures = scan.violations.filter(v => ["critical", "serious"].includes(v.impact));
      assert.deepEqual(failures.map(v => [v.id, v.nodes.map(n => n.target)]), [], title);
      console.log(`${width}px ${title}: scope visible, reflow passed, zero serious/critical axe violations`);
    }
  }
} finally {
  await browser?.close();
  lines.close();
  server.stdin.end();
  const [code] = await exited;
  assert.equal(code, 0, "disposable workbench shutdown failed");
}
