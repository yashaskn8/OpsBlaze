import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { once } from "node:events";
import { createInterface } from "node:readline";
import { fileURLToPath } from "node:url";
import { setTimeout as delay } from "node:timers/promises";
import AxeBuilder from "@axe-core/playwright";
import { chromium } from "playwright";

// Test actual containers: root overflow-x:clip can hide a broken intrinsic
// grid without a document scrollbar, even when cards and filters are clipped.
const operator = randomBytes(24).toString("hex");
const reviewer = randomBytes(24).toString("hex");
const fixture = fileURLToPath(new URL("./workbench_server.py", import.meta.url));
const server = spawn(process.env.OPSBLAZE_TEST_PYTHON || "python", [fixture], {
  stdio: ["pipe", "pipe", "inherit"], windowsHide: true,
  env: { ...process.env, OPSBLAZE_LOCAL_TOKEN: operator, OPSBLAZE_REVIEW_TOKEN: reviewer },
});
const exited = once(server, "exit");
const lines = createInterface({ input: server.stdout });
let browser;
try {
  const [line] = await once(lines, "line", { signal: AbortSignal.timeout(25000) });
  assert.match(line, /^WORKBENCH_PORT=\d+$/);
  const origin = "http://127.0.0.1:" + line.split("=")[1];
  let ready = false;
  for (let attempt = 0; attempt < 100 && !ready; attempt++) {
    try { ready = (await fetch(origin + "/release-profile")).ok; } catch { /* startup */ }
    if (!ready) await delay(100);
  }
  assert.ok(ready, "fixture server ready");
  browser = await chromium.launch(process.env.OPSBLAZE_BROWSER_EXECUTABLE ?
    { executablePath: process.env.OPSBLAZE_BROWSER_EXECUTABLE, args: ["--no-sandbox", "--disable-dev-shm-usage"] } :
    { channel: process.env.OPSBLAZE_BROWSER_CHANNEL || undefined });
  for (const width of [390, 320]) {
    const context = await browser.newContext({ viewport: { width, height: 844 }, reducedMotion: "reduce" });
    const page = await context.newPage();
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.goto(origin);
    await page.getByLabel("Local API token", { exact: true }).fill(operator);
    await page.getByRole("region", { name: "Incident register", exact: true }).getByRole("button", { name: /citation-fixture/ }).waitFor();
    for (const route of ["Incidents", "Investigations"]) {
      const nav = page.getByRole("navigation", { name: "Workbench sections" });
      await nav.getByRole("link", { name: route, exact: true }).press("Enter");
      await page.getByRole("heading", { name: route, level: 1 }).waitFor();
      await page.locator(".incident-command .overview-table table").waitFor({ state: "visible" });
      await page.evaluate(() => document.fonts.ready);
      const dimensions = await page.locator(".incident-command").evaluate(command => {
        const bounds = element => element.getBoundingClientRect();
        const viewport = bounds(document.querySelector(".ov-main"));
        const table = command.querySelector(".overview-table");
        return {
          main: viewport.right,
          scroll: command.scrollWidth, client: command.clientWidth,
          children: [...command.children].map(child => ({ className: child.className, right: bounds(child).right })),
          table: { scroll: table.scrollWidth, client: table.clientWidth },
        };
      });
      assert.ok(dimensions.children.every(child => child.right <= dimensions.main + 1),
        `${width} ${route}: child exceeds visible main bounds: ${JSON.stringify(dimensions)}`);
      assert.ok(dimensions.scroll <= dimensions.client + 1, `${width} ${route}: command content clips`);
      // Preserve the full semantic table and prove it can actually scroll by keyboard.
      assert.ok(dimensions.table.scroll > dimensions.table.client, "narrow register retains its columns");
      const table = page.getByRole("region", { name: "Incident register", exact: true });
      await table.focus();
      await page.keyboard.press("ArrowRight");
      await page.waitForFunction(() => document.querySelector(".incident-command .overview-table").scrollLeft > 0);
      await table.evaluate(element => { element.scrollLeft = 0; });
      const axe = await new AxeBuilder({ page }).withTags(["wcag2a", "wcag2aa", "wcag21a", "wcag21aa", "wcag22aa"]).analyze();
      assert.equal(axe.violations.length, 0);
      assert.equal(errors.length, 0);
      console.log(`${width}px ${route}: content bounds, keyboard-scrollable table, axe and errors pass`);
    }
    await context.close();
  }
} finally {
  await browser?.close();
  server.stdin.end();
  await exited;
  lines.close();
}
