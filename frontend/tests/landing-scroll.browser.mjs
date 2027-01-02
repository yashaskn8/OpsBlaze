import { chromium } from 'playwright';
import AxeBuilder from '@axe-core/playwright';
import assert from 'node:assert/strict';
import {spawn} from 'node:child_process';
import {fileURLToPath} from 'node:url';
const frontend=fileURLToPath(new URL('..',import.meta.url));
const serve=spawn(process.execPath,['node_modules/vite/bin/vite.js','preview','--host','127.0.0.1','--port','4196','--strictPort'],{cwd:frontend,stdio:'ignore'});
let b;
try {
 for(let i=0;i<80;i++){try{if((await fetch('http://127.0.0.1:4196')).ok)break}catch{};await new Promise(r=>setTimeout(r,100))}
 b=await chromium.launch({...(process.env.OPSBLAZE_BROWSER_EXECUTABLE?{executablePath:process.env.OPSBLAZE_BROWSER_EXECUTABLE}:{}),args:['--no-sandbox','--disable-dev-shm-usage']});
 for(const [width,height] of [[1440,900],[1280,720],[390,844],[320,844]]){
  const c=await b.newContext({viewport:{width,height},reducedMotion:'no-preference'}),p=await c.newPage();
  const errors=[];p.on('pageerror',e=>errors.push(e.message));
  await p.goto('http://127.0.0.1:4196/#welcome');await p.locator('.ol-journey-chapter').waitFor();await p.locator('.ol-photo-world img').evaluate(e=>e.decode());
  await p.waitForFunction(()=>document.querySelector('.ol-hero').dataset.running==='true');await p.evaluate(()=>document.fonts.ready);
  const h=p.locator('.ol-hero'),r=p.locator('.ol-photo-world'), chapter=p.locator('.ol-journey-chapter h2'),stages=p.getByRole('group',{name:'Hero evidence stages'}).getByRole('button');

  if(width>=1024){
    const checkpoints=[];
    for(const [i,f] of [[0,0],[1,.48],[2,.84]]){
      await h.evaluate((el,v)=>scrollTo(0,window.scrollY+el.getBoundingClientRect().top+(el.clientHeight-innerHeight)*v),f);
      await p.waitForTimeout(450);
      checkpoints.push({stage:await h.getAttribute('data-stage'),transform:await r.evaluate(e=>getComputedStyle(e).transform),chapter:await chapter.textContent()});
      assert.equal(await h.getAttribute('data-stage'),String(i));

    }
    assert.notEqual(checkpoints[0].transform,checkpoints[2].transform);
    const beforePause=await h.evaluate(e=>e.clientHeight);
    await p.getByRole('button',{name:'Pause signal motion'}).click();
    assert.equal(await h.evaluate(e=>e.clientHeight),beforePause,'pausing does not collapse the sticky track');
    await p.getByRole('button',{name:'Resume signal motion'}).click();
    console.log('scroll beats',width,checkpoints);
    await h.evaluate(el=>scrollTo(0,window.scrollY+el.getBoundingClientRect().top));await p.waitForTimeout(300);assert.equal(await h.getAttribute('data-stage'),'0','reverse scroll');
  }
  for(let i=0;i<3;i++){await stages.nth(i).click();await p.waitForTimeout(150);assert.equal(await h.getAttribute('data-stage'),String(i));}
  const axe=(await new AxeBuilder({page:p}).analyze()).violations;
  console.log('viewport',width,'axe',axe.map(a=>({id:a.id,nodes:a.nodes.map(n=>n.target)})),'errors',errors);
  assert.equal(axe.length,0);assert.equal(errors.length,0);assert.equal(await p.evaluate(()=>document.documentElement.scrollWidth-document.documentElement.clientWidth),0);
  await p.emulateMedia({reducedMotion:'reduce'});await p.waitForTimeout(200);
  assert.notEqual(await h.getAttribute('data-journey-scroll'),'true');
  await stages.nth(0).click();assert.equal(await h.getAttribute('data-stage'),'0');
  assert.equal(await p.locator('.ol-journey-trace-pulse').evaluate(e=>getComputedStyle(e).animationName),'none');
  await c.close();
 }
}finally{await b?.close();serve.kill()}
