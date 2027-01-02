import { chromium } from "playwright";
import AxeBuilder from "@axe-core/playwright";
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { mkdir } from "node:fs/promises";
import { setTimeout as delay } from "node:timers/promises";
import { fileURLToPath } from "node:url";
const frontend = fileURLToPath(new URL("..", import.meta.url));
const server = spawn(process.execPath, ["node_modules/vite/bin/vite.js","preview","--host","127.0.0.1","--port","4180","--strictPort"], {cwd:frontend,stdio:"ignore"});
let browser;
try {
  const origin = "http://127.0.0.1:4180/";
  let ready = false;
  for (let i=0;i<100;i++) {
    try { ready=(await fetch(origin)).ok; } catch { /* server is still starting */ }
    if (ready) break;
    await delay(100);
  }
  assert.ok(ready, "preview server reachable");
  browser = await chromium.launch(process.env.OPSBLAZE_BROWSER_EXECUTABLE ? {executablePath:process.env.OPSBLAZE_BROWSER_EXECUTABLE,args:["--no-sandbox","--disable-dev-shm-usage"]} : {});
  const evidence = process.env.OPSBLAZE_TOUR_EVIDENCE;
  if (evidence) await mkdir(evidence,{recursive:true});
  const results=[];
  for (const [label,width,height] of [["wide",1920,1080],["desktop",1440,960],["tablet",820,1024],["mobile",390,844]]) {
    const context=await browser.newContext({viewport:{width,height},reducedMotion:"reduce"});
    const page=await context.newPage();
    const errors=[];page.on("pageerror",error=>errors.push(error.message));
    await page.goto(origin+"#welcome");await page.getByRole("heading",{level:1}).waitFor();
    const heroImage = page.locator(".ol-hero-media img");
    await heroImage.waitFor({state:"attached"});
    await heroImage.evaluate(img=>img.decode());
    assert.ok(await heroImage.evaluate(img=>img.complete && img.naturalWidth>0),"hero artwork decoded");
    const previewImage=page.locator(".ol-preview-frame img");
    await previewImage.scrollIntoViewIfNeeded();
    await previewImage.evaluate(img=>img.decode());
    assert.ok(await previewImage.evaluate(img=>img.complete && img.naturalWidth>0),"authentic workbench preview decoded");
    await page.evaluate(()=>document.fonts.ready);
    await page.evaluate(()=>window.scrollTo(0,0));
    if(evidence) await page.screenshot({path:evidence+"/landing-"+label+".png",animations:"disabled",fullPage:true});
    assert.equal(await page.locator(".ol-page").count(),1);
    const overflow=await page.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth);
    const evidenceButton=page.getByRole("group",{name:"Inspect a layer"}).getByRole("button",{name:/Evidence/});
    const heroStage=page.getByRole("group",{name:"Hero evidence stages"}).getByRole("button",{name:/Evidence/});
    assert.equal(await page.locator(".ob-causal-canvas").count(),0,"3D renderer is not loaded by default");
    await heroStage.click();
    assert.equal(await heroStage.getAttribute("aria-pressed"),"true");
    assert.equal(await evidenceButton.getAttribute("aria-pressed"),"true");
    await evidenceButton.click();
    assert.equal(await evidenceButton.getAttribute("aria-pressed"),"true");
    await page.getByRole("button",{name:"Rotate diagram right",exact:true}).click();
    await page.getByRole("button",{name:"Inspect in 3D",exact:true}).click();
    await page.waitForFunction(()=>document.querySelector(".ob-causal-canvas[data-ready=true]") ||
      [...document.querySelectorAll("[role=status]")].some(el=>el.textContent?.includes("Native 3D is unavailable")));
    const liveScene = page.locator(".ob-causal-canvas[data-ready=true]");
    if(await liveScene.count()) {
      assert.notEqual(await liveScene.getAttribute("data-ambient"),"running","reduced motion suppresses 3D ambient animation");
    }
    await page.getByRole("button",{name:"Return to artwork",exact:true}).click();
    assert.equal(await page.locator(".ob-causal-canvas").count(),0,"leaving 3D releases canvas");
    const accessibility=await new AxeBuilder({page}).analyze();
    results.push({label,overflow,violations:accessibility.violations.map(v=>({id:v.id,impact:v.impact,targets:v.nodes.map(n=>n.target)})),errors});
    await page.getByRole("link",{name:"Open workbench"}).first().click();
    await page.locator(".ov-shell").waitFor();
    assert.equal(new URL(page.url()).hash,"#operations-overview");
    assert.equal(overflow,0,label+" horizontal overflow");
    assert.equal(errors.length,0,label+" script errors");
    await context.close();
  }
  console.log(JSON.stringify(results,null,2));
  assert.ok(results.every(result=>result.violations.length===0),"No axe violations");
} finally {
  await browser?.close();
  server.kill();
}
