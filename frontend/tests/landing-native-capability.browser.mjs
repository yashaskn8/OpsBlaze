/* Real native 3D capability re-entry. Desktop software rendering is permitted
 * only after the explicit Inspect in 3D action; no production services accessed. */
import {chromium} from "playwright";
import assert from "node:assert/strict";
import {spawn} from "node:child_process";
import {fileURLToPath} from "node:url";
import {setTimeout as delay} from "node:timers/promises";

const frontend=fileURLToPath(new URL("..",import.meta.url));
const origin="http://127.0.0.1:4221/";
const server=spawn(process.execPath,["node_modules/vite/bin/vite.js","preview","--host","127.0.0.1","--port","4221","--strictPort",...(process.env.OPSBLAZE_NATIVE_TEST_DIST?["--outDir",process.env.OPSBLAZE_NATIVE_TEST_DIST]:[])],{cwd:frontend,stdio:"ignore"});
let browser;
try{
  let reachable=false;
  for(let i=0;i<100;i++){
    try{reachable=(await fetch(origin)).ok}catch{}
    if(reachable)break;
    await delay(100);
  }
  assert.ok(reachable,"production preview server must be reachable");
  browser=await chromium.launch({
    ...(process.env.OPSBLAZE_BROWSER_EXECUTABLE?{executablePath:process.env.OPSBLAZE_BROWSER_EXECUTABLE}:{}),
    args:["--no-sandbox","--disable-dev-shm-usage","--enable-unsafe-swiftshader"],
  });
  const context=await browser.newContext({viewport:{width:820,height:1000},reducedMotion:"reduce"});
  const page=await context.newPage();
  page.setDefaultTimeout(30000);
  const errors=[];page.on("pageerror",e=>errors.push(e.message));
  await page.goto(origin+"#welcome");
  const drawer=page.getByRole("button",{name:"Inspect in 3D",exact:true});
  const returnButton=page.getByRole("button",{name:"Return to artwork",exact:true});
  const ready=page.locator(".ob-causal-canvas[data-ready=true]");
  const canvas=page.locator(".ob-causal-canvas");
  const artwork=page.locator(".ol-photo-viewport");
  await drawer.waitFor();
  assert.equal(await canvas.count(),0,"3D must not mount before explicit request");
  await drawer.click();
  await page.waitForFunction(()=>document.querySelector(".ol-view-status")?.textContent?.includes("Native 3D is unavailable"));
  assert.equal(await ready.count(),0,"narrow viewport stays in documented fallback");
  assert.equal(await returnButton.getAttribute("aria-expanded"),"true");
  assert.equal(await artwork.evaluate(el=>getComputedStyle(el).visibility),"visible");

  const resize=async(width,height)=>{
    await page.setViewportSize({width,height});
    await page.evaluate(()=>window.scrollTo(0,0));
  };
  const details=async()=>ready.evaluate(el=>({mode:el.dataset.renderMode,width:el.width,height:el.height}));
  await resize(1440,900);
  assert.ok(await page.evaluate(()=>matchMedia("(min-width: 1024px) and (hover: hover) and (pointer: fine)").matches));
  await ready.waitFor();
  const first=await details();
  assert.ok(first.width>0&&first.height>0,"actual renderer draws with positive dimensions");
  await ready.evaluate(el=>{window.__opsblazePriorCanvas=el});
  assert.equal(await artwork.evaluate(el=>getComputedStyle(el).visibility),"hidden");

  await resize(820,1000);
  await page.waitForFunction(()=>!document.querySelector(".ob-causal-canvas")&&document.querySelector(".ol-view-status")?.textContent?.includes("Native 3D is unavailable"));
  assert.equal(await artwork.evaluate(el=>getComputedStyle(el).visibility),"visible");
  await resize(1440,900);
  await ready.waitFor();const second=await details();
  assert.ok(second.width>0&&second.height>0);
  assert.ok(await ready.evaluate(el=>el!==window.__opsblazePriorCanvas&&!window.__opsblazePriorCanvas.isConnected),"re-entry creates a fresh canvas, not a disposed context");

  await returnButton.click();
  assert.equal(await canvas.count(),0,"manual return releases the renderer");
  assert.equal(await artwork.evaluate(el=>getComputedStyle(el).visibility),"visible");
  await resize(820,1000);await resize(1440,900);
  assert.equal(await canvas.count(),0,"resize never mounts a renderer without explicit request");
  assert.equal(await drawer.getAttribute("aria-expanded"),"false");
  assert.equal(errors.length,0);
  console.log(JSON.stringify({initialNarrow:"fallback",firstWide:first,secondNarrow:"released",reexpanded:second,manualReturn:"released; no implicit re-entry",errors}));
  await context.close();
}finally{await browser?.close();server.kill();}
