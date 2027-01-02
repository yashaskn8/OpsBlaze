import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { join } from "node:path";
import { mkdir, writeFile } from "node:fs/promises";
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
const evidenceDirectory = process.env.OPSBLAZE_BROWSER_EVIDENCE;
const diagnostics = { pageErrors: [], consoleErrors: 0, requestsFailed: {}, errorResponses: {} };
if (evidenceDirectory) await mkdir(evidenceDirectory, { recursive: true });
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
  page.on("pageerror", error => diagnostics.pageErrors.push(error.name));
  page.on("console", message => { if (message.type() === "error") diagnostics.consoleErrors++; });
  page.on("requestfailed", request => {
    const cause = request.failure()?.errorText ?? "unknown";
    diagnostics.requestsFailed[cause] = (diagnostics.requestsFailed[cause] ?? 0) + 1;
  });
  page.on("response", response => {
    if (response.status() < 400) return;
    const path = new URL(response.url()).pathname.replace(/[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}/g, "{id}");
    const key = `${response.status()} ${path}`;
    diagnostics.errorResponses[key] = (diagnostics.errorResponses[key] ?? 0) + 1;
  });
  const workspaces = [
    ["Overview", "Operations Overview"], ["Incidents", "Incidents"], ["Trace Explorer", "Trace Explorer"],
    ["Telemetry", "Telemetry"], ["Operational Memory", "Operational Memory"], ["Replay lab", "Replay lab"],
    ["Investigations", "Investigations"], ["Services", "Services"], ["Approvals", "Approvals"],
    ["Runbooks", "Runbooks"], ["Audit Logs", "Audit Logs"], ["Settings", "Settings"],
  ];
  const frame = page.locator(".ov-shell");
  const sectionNavigation = page.getByRole("navigation", { name: "Workbench sections" });
  async function assertLayout(label) {
    const dimensions = await frame.evaluate(shell => {
      const documentWidth = document.documentElement.clientWidth;
      const contentEdge = document.documentElement.getBoundingClientRect().right;
      const main = shell.querySelector("main");
      const sidebar = shell.querySelector("aside");
      const pageContent = main.firstElementChild;
      const edge = node => node.getBoundingClientRect().right;
      return {
        documentOverflow: document.documentElement.scrollWidth - documentWidth,
        viewportGutter: innerWidth - contentEdge,
        shellGap: contentEdge - edge(shell),
        mainGap: contentEdge - edge(main),
        contentGap: contentEdge - edge(pageContent),
        nestedScroll: [sidebar, main, pageContent].some(element =>
          /^(auto|scroll)$/.test(getComputedStyle(element).overflowY) && element.scrollHeight > element.clientHeight),
      };
    });
    assert.ok(dimensions.documentOverflow <= 1, `${label} has a horizontal page scrollbar`);
    // Chromium can reserve its native scrollbar gutter without painting a scrollbar.
    assert.ok(dimensions.viewportGutter <= 20 && Math.abs(dimensions.shellGap) <= 1 && Math.abs(dimensions.mainGap) <= 1 &&
      Math.abs(dimensions.contentGap) <= 1, `${label} does not fill the viewport: ${JSON.stringify(dimensions)}`);
    assert.equal(dimensions.nestedScroll, false, `${label} has a second vertical workspace scrollbar`);
  }
  for (const [width, height] of [[320, 680], [390, 844], [768, 1024], [1280, 720], [1366, 768], [1440, 900], [1533, 730], [1917, 905], [1920, 1080]]) {
    await page.setViewportSize({ width, height });
    await page.goto(origin + "/#queue-health");
    const originalShell = await frame.elementHandle();
    assert.ok(originalShell);
    for (const [link, title] of workspaces) {
      await sectionNavigation.getByRole("link", { name: link, exact: true }).press("Enter");
      await page.getByRole("heading", { name: title, level: 1 }).waitFor();
      assert.ok(await frame.evaluate((shell, original) => shell === original, originalShell), `${title} remounts the shell`);
      await assertLayout(`${width}x${height} ${title}`);
    }
    await originalShell.dispose();
    await sectionNavigation.getByRole("link", { name: "Telemetry", exact: true }).press("Enter");
    await page.getByRole("heading", { name: "Telemetry", level: 1 }).waitFor();
    await page.waitForFunction(() => document.activeElement?.id === "queue-health");
    await page.keyboard.press("Control+End");
    await page.waitForFunction(() => {
      const root = document.scrollingElement;
      return Math.abs(root.scrollHeight - root.clientHeight - root.scrollTop) <= 1;
    });
    await page.mouse.move(width * .75, height / 2);
    await page.mouse.wheel(0, -await page.evaluate(() => document.scrollingElement.scrollHeight));
    await page.waitForFunction(() => document.scrollingElement.scrollTop <= 1);
    console.log(`${width}x${height}: all 12 signed-out workspaces fill the viewport; Telemetry scrolls from top to bottom`);
  }
  for (const width of [1280, 320]) {
    await page.setViewportSize({ width, height: 900 });
    await page.goto(origin);
    await page.getByLabel("Local API token").fill(operator);
    const target = `synthetic-target-${width}`;
    await page.getByLabel("Target ID").fill(target);
    await page.getByRole("button", { name: "Admit incident" }).press("Enter");
    const drawer = page.getByRole("dialog", { name: target, exact: true });
    const dismiss = drawer.getByRole("button", { name: "Close incident details" });
    await page.getByText("Incident ID", { exact: true }).waitFor();
    assert.equal(await dismiss.evaluate(el => el === document.activeElement), true);
    const response = await context.request.get(origin + "/v1/incidents", {
      headers: { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": operator },
    });
    assert.equal(response.status(), 200);
    const incidents = await response.json();
    const admitted = incidents.find(row => row.target_id === target);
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
    await dismiss.press("Enter");
    await drawer.waitFor({ state: "hidden" });
    await page.reload();
    await page.getByLabel("Local API token").fill(operator);
    const register = page.locator("#recent-incidents");
    await register.getByRole("button", { name: "Load from server" }).press("Enter");
    await register.getByRole("button", { name: new RegExp(target) }).press("Enter");
    await page.getByText("low confidence", { exact: true }).waitFor();
    await page.getByText("Obtain an independent read-only observation", { exact: true }).waitFor();
    console.log(`${width}px operator handoff: reason and read-only guidance survive reload`);
    await dismiss.press("Enter");
    await drawer.waitFor({ state: "hidden" });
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
      const record = page.locator(destination);
      const metadata = record.locator(".casebook-source-meta");
      assert.equal(await metadata.locator("span").textContent(), "Evidence 1 · simulator.health");
      assert.deepEqual(await metadata.locator("strong").allTextContents(), ["Validity: VALID", "Freshness: FRESH"]);
      assert.deepEqual(JSON.parse(await record.locator("code").textContent()), { healthy: true });
    }
    console.log(`${width}px hypothesis citations: keyboard reveals scoped evidence and moves focus`);
    const citationDrawer = page.getByRole("dialog", { name: "citation-fixture", exact: true });
    const historicalHypotheses = citationDrawer.getByText(
      "Last fetched hypotheses only; current evidence and conclusions are unconfirmed.", { exact: true });
    const historicalDossier = citationDrawer.getByText(
      "Last fetched details only; current evidence and conclusions are unconfirmed. Refresh before relying on recovery recommendations.", { exact: true });
    const liveConnection = citationDrawer.getByText("Live updates", { exact: true });
    const staleConnection = citationDrawer.getByText("Connection stale. Actions paused", { exact: true });
    await liveConnection.waitFor();
    await historicalHypotheses.waitFor({ state: "hidden" });
    await historicalDossier.waitFor({ state: "hidden" });
    try {
      await context.setOffline(true);
      await staleConnection.waitFor();
      await historicalHypotheses.waitFor({ timeout: 10_000 });
      await historicalDossier.waitFor();
      assert.match(await hypotheses.innerText(), /No simulator fault observed · supported/);
      assert.equal(await liveConnection.count(), 0);
      await context.setOffline(false);
      await liveConnection.waitFor({ timeout: 15_000 });
      await historicalHypotheses.waitFor({ state: "hidden" });
      await historicalDossier.waitFor({ state: "hidden" });
    } finally {
      await context.setOffline(false);
    }
    console.log(`${width}px hypothesis claims labeled historical during disconnect; reconnected authoritative snapshot restored`);
    await page.keyboard.press("Escape");
    await citationDrawer.waitFor({ state: "hidden" });
    for (const [link, title] of workspaces) {
      const nav = page.getByRole("navigation", { name: "Workbench sections" }).getByRole("link", { name: link, exact: true });
      await nav.focus();
      await nav.press("Enter");
      await page.getByRole("heading", { name: title, level: 1 }).waitFor();
      assert.equal(await nav.getAttribute("aria-current"), "location", `${link} highlights its shared navigation entry`);
      assert.ok(await page.getByRole("searchbox", { name: "Search incidents" }).isVisible(),
        `${link} exposes the shared incident search`);
      if (link === "Overview") {
        const overview = page.getByRole("region", { name: "Operations overview" });
        await overview.getByText(/^Fetched /).waitFor();
        await overview.getByLabel("Search incidents").fill("no-match-fixture-2026");
        await overview.getByText("No matching active records.", { exact: true }).waitFor();
        await overview.getByLabel("Search incidents").fill("");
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
          await overview.getByLabel("Search incidents").fill("citation-fixture");
          const incidentTrigger = overview.getByRole("button", { name: /^Inspect citation-fixture / });
          await incidentTrigger.focus();
          const layout = () => page.locator("#operations-overview").evaluate(el => {
            const rect = el.querySelector(".ov-kpis").getBoundingClientRect();
            return { x: rect.x, y: rect.y, w: rect.width, h: rect.height, scroll: window.scrollY };
          });
          const before = await layout();
          await incidentTrigger.press("Enter");
          await citationDrawer.waitFor();
          const dialogElement = page.locator("dialog.incident-drawer");
          await page.waitForFunction(() => document.querySelector(".incident-drawer").getBoundingClientRect().right <= innerWidth - 11);
          assert.deepEqual(await layout(), before, "opening the Overview drawer must preserve dashboard geometry and scroll");
          assert.equal(await incidentTrigger.evaluate(el => {
            el.focus();
            return document.activeElement === el;
          }), false, "underlying controls must not receive focus during the modal");
          for (let index = 0; index < 6; index += 1) {
            await page.keyboard.press("Tab");
            assert.ok(await dialogElement.evaluate(el => el.contains(document.activeElement)));
          }
          await citationDrawer.getByRole("button", { name: "Recovery", exact: true }).press("Enter");
          await citationDrawer.getByRole("heading", { name: "Controlled recovery" }).waitFor();
          await citationDrawer.getByRole("button", { name: "Expand drawer to fullscreen" }).press("Enter");
          assert.equal(await dialogElement.evaluate(el => el.getBoundingClientRect().width >= innerWidth - 1), true);
          await citationDrawer.getByRole("button", { name: "Restore drawer width" }).press("Enter");
          const scroll = await page.evaluate(() => window.scrollY);
          await dialogElement.evaluate(el => { el.scrollTop = el.scrollHeight; });
          assert.ok(await dialogElement.evaluate(el => el.scrollTop > 0), "the drawer must scroll independently");
          assert.equal(await page.evaluate(() => window.scrollY), scroll);
          await page.keyboard.press("Escape");
          await citationDrawer.waitFor({ state: "hidden" });
          await page.waitForFunction(() => document.activeElement?.getAttribute("aria-label")?.startsWith("Inspect citation-fixture "));
          await page.goForward();
          await citationDrawer.waitFor();
          await page.goBack();
          await citationDrawer.waitFor({ state: "hidden" });
          await overview.getByLabel("Search incidents").fill("");
          console.log("1533x730 shared drawer: exact dashboard geometry, independent scroll, focus, fullscreen, Escape, Back and Forward");
        }
        await page.setViewportSize({ width, height: 900 });
      }
      if (link === "Incidents") {
        const incidentRegister = page.getByRole("region", { name: "Incident register", exact: true });
        await page.getByLabel("Status", { exact: true }).selectOption("ALL");
        await page.getByLabel("Search incidents").fill(target);
        // The existing row can also appear before the debounced search returns.
        await page.getByText(/^1 records on this page · \d+ tenant incidents$/).waitFor();
        const row = incidentRegister.getByRole("button", { name: new RegExp(target) });
        await row.focus();
        const widthBefore = await incidentRegister.evaluate(el => el.getBoundingClientRect().width);
        assert.ok(widthBefore > 0);
        await row.press("Enter");
        await drawer.waitFor();
        assert.equal(await page.locator(".incident-command .overview-table").evaluate(el => el.getBoundingClientRect().width), widthBefore);
        assert.match(new URL(page.url()).hash, /^#incident-snapshot\/[0-9a-f-]{36}$/);
        await drawer.getByRole("button", { name: "Review recovery", exact: true }).hover();
        const openScan = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa"]).analyze();
        const openFailures = openScan.violations.filter(v => ["critical", "serious"].includes(v.impact));
        assert.deepEqual(openFailures.map(v => [v.id, v.nodes.map(n => [n.target, n.failureSummary])]), [], `${width}px incident drawer`);
        await dismiss.press("Enter");
        await drawer.waitFor({ state: "hidden" });
        await page.getByRole("button", { name: "Clear filters", exact: true }).press("Enter");
        assert.equal(await page.getByLabel("Search incidents").inputValue(), "");
        assert.equal(await page.getByLabel("Status", { exact: true }).inputValue(), "ACTIVE");
      }
      if (width === 1280 && link === "Trace Explorer") {
        const citation = incidents.find(row => row.target_id === "citation-fixture");
        assert.ok(citation);
        await page.evaluate(id => { location.hash = "incident-evidence/" + id; }, citation.id);
        const recordList = page.getByRole("button", { name: "List", exact: true });
        await recordList.press("Enter");
        assert.equal(await recordList.getAttribute("aria-pressed"), "true");
        await page.getByRole("button", { name: "Graph", exact: true }).press("Enter");
        const graph = page.getByRole("region", { name: "Durable lineage graph" });
        await graph.getByRole("button", { name: /Inspect .* in graph/ }).first().press("Enter");
        await page.getByRole("region", { name: "Source record", exact: true }).getByRole("heading", { name: /^Source record:/ }).waitFor();
      }
      if (width === 1280 && link === "Runbooks") {
        await page.getByRole("region", { name: "Simulator procedures" }).getByRole("button").first().waitFor();
        const runbookSearch = page.getByLabel("Search runbooks");
        await runbookSearch.fill("not-a-runbook");
        await page.getByText("No matching runbooks.").waitFor();
        await runbookSearch.fill("");
        await page.getByRole("region", { name: "Procedure detail" }).getByText("Independent approval", { exact: true }).waitFor();
      }
      if (width === 1280 && link === "Audit Logs") {
        const search = page.getByLabel("Search audit records");
        const audit = page.getByRole("region", { name: "Audit records", exact: true });
        const first = audit.getByRole("button").first();
        await first.waitFor();
        await first.press("Enter");
        const details = page.getByRole("region", { name: "Audit event details" });
        await details.getByRole("link", { name: "Open incident trace" }).waitFor();
        await details.getByText("Unknown", { exact: true }).waitFor();
        await search.fill("no-fixture-matches");
        await page.getByText("No audit records match this search.").waitFor();
        await search.fill("");
      }
      if (width === 1280 && link === "Settings") {
        await page.getByRole("region", { name: "Consent and privacy" }).getByText("Per-incident consent", { exact: true }).waitFor();
        await page.getByRole("region", { name: "Release information" }).getByText("Simulator only", { exact: true }).waitFor();
      }
      if (width === 1280 && link === "Replay lab") {
        const runReplay = page.getByRole("button", { name: "Run paired replay", exact: true });
        const seed = page.getByLabel("Seed", { exact: true });
        const replayHeaders = { "X-Tenant-Id": "demo", "X-OpsBlaze-Token": operator };
        const replayRecords = async () => {
          const response = await context.request.get(origin + "/v1/experiments", { headers: replayHeaders });
          assert.equal(response.status(), 200);
          return (await response.json()).records;
        };
        const before = await replayRecords();
        await seed.fill("");
        assert.equal(await seed.evaluate(el => el.validity.valueMissing), true, "blank seeds are not zero");
        await runReplay.press("Enter");
        await page.waitForFunction(() => document.activeElement?.getAttribute("name") === "seed");
        assert.deepEqual(await replayRecords(), before, "blank seeds must not create experiments");
        await seed.fill("0");
        await runReplay.press("Enter");
        await page.getByRole("region", { name: "Paired replay results" }).getByRole("row").nth(2).waitFor();
        assert.equal((await replayRecords()).length, before.length + 1);
        assert.ok((await replayRecords()).some(record => record.seed === 0), "explicit zero remains a valid replay seed");
        await page.getByRole("region", { name: "Replay experiments" }).getByRole("button").first().press("Enter");
        await page.getByRole("region", { name: "Paired replay results" }).getByRole("row").nth(2).waitFor();
      }
      if (width === 1280 && evidenceDirectory) {
        await page.setViewportSize({ width: 1440, height: 900 });
        await page.evaluate(() => window.scrollTo({ top: 0 }));
        await page.screenshot({ path: join(evidenceDirectory, `${link.toLowerCase().replaceAll(" ", "-")}.png`), animations: "disabled" });
        await page.setViewportSize({ width, height: 900 });
      }
      assert.ok(await page.getByText(/Simulator recovery only/i).filter({ visible: true }).count(), title);
      await assertLayout(`${width}px ${title}`);
      const scan = await new AxeBuilder({ page }).withTags([
        "wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22a", "wcag22aa",
      ]).analyze();
      const failures = scan.violations.filter(v => ["critical", "serious"].includes(v.impact));
      assert.deepEqual(failures.map(v => [v.id, v.nodes.map(n => n.target)]), [], title);
      console.log(`${width}px ${title}: scope visible, reflow passed, zero serious/critical axe violations`);
    }
  }
  await page.setViewportSize({ width: 1280, height: 900 });
  await page.goto(origin);
  await page.getByLabel("Tenant ID", { exact: true }).fill("paging-lab");
  await page.getByLabel("Local API token", { exact: true }).fill(operator);
  const pagedRegister = page.getByRole("region", { name: "Incident register", exact: true });
  const pageNav = page.getByRole("navigation", { name: "Incident register pages" });
  const identity = () => pagedRegister.getByRole("button").allTextContents();
  await pagedRegister.getByRole("button").first().waitFor();
  const firstPage = await identity();
  assert.equal(firstPage.length, 12);
  const records = [...firstPage];
  for (let number = 2; number <= 5; number++) {
    await pageNav.getByRole("button", { name: "Next page", exact: true }).press("Enter");
    await pageNav.getByText(new RegExp(`^Page ${number} `)).waitFor();
    await pagedRegister.getByRole("button").first().waitFor();
    records.push(...await identity());
  }
  assert.equal(records.length, 55);
  assert.equal(new Set(records).size, 55, "stable server pages return distinct records");
  assert.ok(await pageNav.getByRole("button", { name: "Next page", exact: true }).isDisabled());
  for (let number = 4; number >= 1; number--) {
    await pageNav.getByRole("button", { name: "Previous page", exact: true }).press("Enter");
    await pageNav.getByText(new RegExp(`^Page ${number} `)).waitFor();
    await pagedRegister.getByRole("button").first().waitFor();
  }
  assert.deepEqual(await identity(), firstPage);
  console.log("Incident register: 55 persisted fixtures across five server pages, including backward navigation");
  await sectionNavigation.getByRole("link", { name: "Audit Logs", exact: true }).press("Enter");
  const auditTable = page.getByRole("region", { name: "Audit records", exact: true });
  const auditNavigation = page.getByRole("navigation", { name: "Audit record pages" });
  const auditRecords = [];
  for (let number=1; number<=5; number++) {
    if (number>1) await auditNavigation.getByRole("button", { name: "Next page", exact: true }).press("Enter");
    await auditNavigation.getByText(`Page ${number}`, { exact: true }).waitFor();
    await auditTable.getByRole("button").first().waitFor();
    auditRecords.push(...await auditTable.getByRole("button").allTextContents());
  }
  assert.equal(auditRecords.length, 55);
  assert.equal(new Set(auditRecords).size, 55);
  assert.ok(await auditNavigation.getByRole("button", { name: "Next page", exact: true }).isDisabled());
  await page.getByLabel("Search audit records").fill("no-existing-events");
  await page.getByText("No audit records match this search.").waitFor();
  console.log("Audit log: 55 persisted events across five server pages, with search reset");
  assert.deepEqual(diagnostics.pageErrors, [], "packaged workbench page errors");
} finally {
  await browser?.close();
  if (evidenceDirectory) await writeFile(join(evidenceDirectory, "browser-diagnostics.json"), JSON.stringify(diagnostics, null, 2) + "\n");
  lines.close();
  server.stdin.end();
  const [code] = await exited;
  assert.equal(code, 0, "disposable workbench shutdown failed");
}
