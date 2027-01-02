import {lazy,Suspense,useEffect,useRef,useState} from "react";
import {OverviewFlame,OverviewIcon,OverviewLighting} from "./overviewArt";
import SignalCutaway from "./SignalCutaway";
import "./opsLanding.css";
import "./cinematicMotion.css";
import "./journey.css";
import {publicHeroImage} from "./publicRoute";
type SceneProps={step:number;angle:number;moving:boolean;onReady?:(ready:boolean)=>void};
function UnavailableScene({onReady}:SceneProps) {
  useEffect(()=>{onReady?.(false)},[onReady]);
  return <></>;
}
const CausalScene=lazy(()=>import("./CausalScene").catch(()=>({default:UnavailableScene})));

function LinkArrow({direction="diagonal"}: {direction?:"diagonal"|"down"|"forward"}) {
  return <span className={"ol-link-arrow ol-link-arrow-"+direction} aria-hidden="true"><OverviewIcon name="arrow"/></span>;
}
function OrbitArrow({right=false}: {right?:boolean}) {
  return <svg aria-hidden="true" viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><g transform={right?"translate(20 0) scale(-1 1)":undefined}><path d="M3.4 7.8 A6.2 6.2 0 1 1 5 15.0 M3.4 3.8v4.5h4.5"/></g></svg>;
}
const source="https://github.com/yashaskn8/OpsBlaze";
const docs=source+"/blob/ui-redesign/";
const layers=[
  {name:"Signal", label:"A slow checkout.", detail:"A delay is an observation, not a diagnosis."},
  {name:"Evidence", label:"Two explanations.", detail:"A slow dependency and a busy shared host both fit the initial observation."},
  {name:"Decision", label:"Check before acting.", detail:"An independent observation is needed before recovery can be proposed."},
] as const;
const probes=[
  {label:"Request trace",headline:"The delay starts on the inventory call.",reading:"Checkout waits 480 ms for inventory; its own processing takes 35 ms.",conclusion:"The trace locates the delay. It does not tell us why inventory is slow.",kind:"Timing observation"},
  {label:"Host sample",headline:"The host has spare CPU.",reading:"Inventory's host stays below its saturation threshold during the same interval.",conclusion:"This weakens CPU contention as an explanation. Disk or network contention remains possible.",kind:"Resource observation"},
  {label:"Control request",headline:"The symptom follows the inventory path.",reading:"A matched request that bypasses inventory returns in 42 ms in this simulated comparison.",conclusion:"The inventory path warrants investigation. A healthy control does not authorize a restart.",kind:"Controlled observation"},
] as const;
const previewUrl=import.meta.env.BASE_URL+"previews/opsblaze-workbench.webp";
const heroImage=publicHeroImage(import.meta.env.BASE_URL);
function goTo(id:string) {const el=document.getElementById(id);if(el){el.focus({preventScroll:true});el.scrollIntoView({block:"start"});}}

export default function OpsLanding({workspaceHref="#operations-overview"}:{workspaceHref?:string}) {
  const [step,setStep]=useState(0);
  const [probe,setProbe]=useState(0);
  const [angle,setAngle]=useState(0);
  const [paused,setPaused]=useState(false);
  const [pageVisible,setPageVisible]=useState(false);
  const [reduce,setReduce]=useState(true);
  const [heroView,setHeroView]=useState(false);
  const [caseView,setCaseView]=useState(false);
  const [heroAvailable,setHeroAvailable]=useState(true);
  const [sceneRequested,setSceneRequested]=useState(false);
  const [sceneReady,setSceneReady]=useState<boolean|null>(null);
  const hero=useRef<HTMLElement>(null);
  const lastScrollBeat=useRef(-1);
  const heroProgress=useRef(0);
  const scenario=useRef<HTMLDivElement>(null);
  useEffect(()=>{
    const preference=window.matchMedia("(prefers-reduced-motion: reduce)");
    const visibility=()=>setPageVisible(!document.hidden);
    const sync=()=>setReduce(preference.matches);
    visibility();sync();
    document.addEventListener("visibilitychange",visibility);
    preference.addEventListener("change",sync);
    const observer=typeof IntersectionObserver==="function"?new IntersectionObserver(entries=>{
      for(const entry of entries) {
        if(entry.target===hero.current) setHeroView(entry.isIntersecting);
        if(entry.target===scenario.current) setCaseView(entry.isIntersecting);
      }
    }):null;
    if(observer){if(hero.current)observer.observe(hero.current);if(scenario.current)observer.observe(scenario.current);}
    else {setHeroView(true);setCaseView(true);}
    return ()=>{document.removeEventListener("visibilitychange",visibility);preference.removeEventListener("change",sync);observer?.disconnect();};
  },[]);
  const activeMotion=pageVisible&&!reduce&&!paused;
  // One passive scroll listener, one scheduled frame, no continuous loop.
  // Only meaningful beat changes enter React state. Pause/reduced motion,
  // short viewports and native inspection retain manual direct navigation.
  useEffect(()=>{
    const el=hero.current;
    if(!el||!activeMotion||sceneRequested)return;
    const wide=window.matchMedia("(min-width:1024px) and (min-height:650px)");
    let frame=0;
    const update=()=>{
      frame=0;
      if(!wide.matches)return;
      const r=el.getBoundingClientRect();
      if(r.bottom<=0||r.top>=window.innerHeight)return;
      const track=Math.max(1,r.height-window.innerHeight);
      const p=Math.max(0,Math.min(1,-r.top/track));
      heroProgress.current=p;
      el.style.setProperty("--journey-progress",p.toFixed(4));
      const beat=p<.30?0:p<.67?1:2;
      // The first beat stays manual after a click until a new threshold is crossed.
      if(beat!==lastScrollBeat.current){
        lastScrollBeat.current=beat;
        setStep(beat);setProbe(beat);
      }
    };
    const request=()=>{if(!frame)frame=requestAnimationFrame(update)};
    window.addEventListener("scroll",request,{passive:true});
    window.addEventListener("resize",request,{passive:true});
    wide.addEventListener("change",request);
    request();
    return ()=>{if(frame)cancelAnimationFrame(frame);window.removeEventListener("scroll",request);window.removeEventListener("resize",request);wide.removeEventListener("change",request);};
  },[activeMotion,sceneRequested]);

  const workspace=(name:string)=>workspaceHref.split("#")[0]+"#"+name;
  const selected=probes[probe];
  const selectStage=(i:number)=>{setStep(i);setProbe(i);};
  const selectHeroStage=(i:number)=>{selectStage(i);lastScrollBeat.current=heroProgress.current<.30?0:heroProgress.current<.67?1:2;};
  const rotate=(direction:number)=>setAngle(v=>Math.max(-24,Math.min(24,v+direction*12)));
  const toggleNative=()=>{
    if(!sceneRequested && hero.current && window.matchMedia("(min-width: 1024px)").matches) {
      const bounds=hero.current.getBoundingClientRect();
      // The explicit inspection request may bring the scene back into view;
      // keep the control itself focused and the instrument strip on screen.
      if(bounds.bottom < window.innerHeight*.42) window.scrollTo({top:Math.max(0,window.scrollY+bounds.bottom-window.innerHeight*.73),behavior:"auto"});
    }
    setSceneReady(null);setSceneRequested(v=>!v);
  };
  return <main className="ol-page ol-journey" id="ol-top" data-motion-paused={paused||reduce}>
    <button className="ol-skip" type="button" onClick={()=>goTo("ol-hero-title")}>Skip to product overview</button>
    <header className="ol-mast">
      <div className="ol-wrap ol-mast-inner">
        <span className="ol-brand"><OverviewFlame/><span>Ops<span>Blaze</span></span></span>
        <nav aria-label="Product navigation"><button type="button" onClick={()=>goTo("ol-walkthrough")}>Investigation</button><button type="button" onClick={()=>goTo("ol-preview-title")}>Workbench</button><button type="button" onClick={()=>goTo("ol-research")}>Research</button></nav>
        <a className="ol-mast-launch" href={workspaceHref}>Open workbench <LinkArrow/></a>
      </div>
    </header>
    <section className="ol-hero" ref={hero} data-journey-scroll={!reduce} data-running={activeMotion&&heroView} data-scene-ready={sceneReady===true} data-stage={step} aria-labelledby="ol-hero-title">
      <div className="ol-journey-pin">
      <div className="ol-hero-media" aria-hidden="true">
        <div className="ol-hero-fallback"/>
        <div className="ol-photo-viewport" data-available={heroAvailable}><div className="ol-photo-world">
          {heroAvailable&&<img src={heroImage.full} srcSet={heroImage.srcSet} sizes={heroImage.sizes} alt="" fetchPriority="high" loading="eager" decoding="async" width={1672} height={941} onError={()=>setHeroAvailable(false)}/>}
          <div className="ol-journey-art-overlay">
            <svg className="ol-journey-ink" viewBox="0 0 1672 941" aria-hidden="true" focusable="false">
              <path className="ol-journey-observed" d="M1014 553 C1067 495 1131 488 1196 459 C1248 438 1254 420 1278 407" fill="none" pathLength="100"/>
              <path className="ol-journey-trace-pulse" d="M1014 553 C1067 495 1131 488 1196 459 C1248 438 1254 420 1278 407" fill="none" pathLength="100"/>
              <path className="ol-journey-uncertain" d="M1388 303 C1428 283 1478 278 1482 242 Q1490 216 1505 204" fill="none" pathLength="100"/>
            </svg>
            <div className="ol-journey-node ol-journey-node-a"><small>OBSERVED</small><strong>Checkout</strong><span>35 ms own work</span></div>
            <div className="ol-journey-node ol-journey-node-b"><small>OBSERVED</small><strong>Inventory</strong><span>480 ms wait</span></div>
            <div className="ol-journey-node ol-journey-node-c"><small>POSSIBLE CAUSE</small><strong>Shared host</strong><span>{step===0?"Untested":"CPU below limit"}</span></div>
            <span className="ol-journey-light ol-journey-light-a"/><span className="ol-journey-light ol-journey-light-b"/><span className="ol-journey-light ol-journey-light-c"/>
          </div>
        </div></div>
        <div className="ol-room-glow"/>
        <div className="ol-atmosphere"><OverviewLighting/></div>

        <div className="ol-stage-target" id="ol-native-scene">{sceneRequested&&<Suspense fallback={null}><CausalScene step={step} angle={angle} moving={activeMotion&&heroView} onReady={setSceneReady}/></Suspense>}</div>
        <div className="ol-hero-scrim"/>
      </div>
      <div className="ol-wrap ol-hero-content">
        <div className="ol-hero-copy">
          <p className="ol-kicker"><span/> INCIDENT INVESTIGATION & RECOVERY / COMMUNITY EDITION</p>
          <h1 id="ol-hero-title" tabIndex={-1}>Investigate<br/> incidents.<br/> <em>Rehearse recovery.</em></h1>
          <p className="ol-hero-intro">OpsBlaze is a local simulator for reliability engineers to investigate software incidents, evaluate competing causes, and replay recovery plans against evidence.</p>
          <div className="ol-actions"><button className="ol-primary" type="button" onClick={()=>goTo("ol-walkthrough")}>Explore a sample incident <LinkArrow direction="forward"/></button><a className="ol-text-action" href={workspaceHref}>Open workbench <LinkArrow/></a></div>
          <p className="ol-journey-boundary">Community edition · Local simulator, not production operations</p>
        </div>
        <div className="ol-journey-chapter">
          <div className="ol-journey-chapter-top"><span><i/> CONTROLLED CHECKOUT CASE</span><span>0{step+1} / 03</span></div>
          <div className="ol-journey-chapter-copy" key={step}>
            <span className="ol-journey-chapter-type">{selected.kind}</span>
            <h2>{selected.headline}</h2>
            <p>{selected.reading}</p><p className="ol-journey-insight">{selected.conclusion}</p>
          </div>
          <div className="ol-journey-tracks" role="group" aria-label="Hero evidence stages">{layers.map((layer,i)=><button key={layer.name} type="button" aria-pressed={step===i} onClick={()=>selectHeroStage(i)}><span className="ol-journey-bar" aria-hidden="true"/><small>0{i+1}</small><span>{layer.name}</span></button>)}</div>
          <span className="ol-journey-instruction"><span aria-hidden="true">↓</span><span className="ol-journey-scroll-hint">Scroll the case or select a stage</span><span className="ol-journey-select-hint">Select a stage to inspect the evidence</span></span>
        </div>
        {!reduce&&<button className="ol-hero-pause" type="button" aria-label={paused?"Resume signal motion":"Pause signal motion"} onClick={()=>setPaused(v=>!v)}><span aria-hidden="true" className={paused?"ol-play-icon":"ol-pause-icon"}/>{paused?"Resume signal motion":"Pause signal motion"}</button>}
      </div>
      </div>
    </section>
    <section className="ol-instrument-strip" aria-label="Illustrative evidence instrument">
      <div className="ol-wrap ol-strip-grid">
        <div className="ol-strip-caption"><span>{sceneReady===true?"Interactive 3D":"Evidence workbench"}</span><small>Illustrative checkout case</small></div>
        <div className="ol-strip-product"><a href={workspace("investigations")}>Investigate</a><i/> <a href={workspace("approvals")}>Review recovery</a><i/> <a href={workspace("replay-lab")}>Verify outcome</a></div>
        <div className="ol-visual-tools" role="group" aria-label="Hero viewing controls">
          <button type="button" className="ol-view-mode" aria-expanded={sceneRequested} aria-controls="ol-native-scene" onClick={toggleNative}><OverviewIcon name="layers"/>{sceneRequested?"Return to artwork":"Inspect in 3D"}</button>
          {sceneReady&&<>
            <button type="button" disabled={angle<=-24} aria-label="Rotate visualization left" title="Rotate visualization left" onClick={()=>rotate(-1)}><OrbitArrow/></button>
            <button type="button" disabled={angle>=24} aria-label="Rotate visualization right" title="Rotate visualization right" onClick={()=>rotate(1)}><OrbitArrow right/></button>
            <button type="button" className="ol-angle-reset" aria-label={`Reset visualization angle ${angle}°`} title="Reset view" onClick={()=>setAngle(0)} disabled={angle===0}><span>{angle}°</span></button>
          </>}
        </div>
        {sceneRequested&&sceneReady!==true&&<div className="ol-view-status" role="status">{sceneReady===null?heroView?"Preparing 3D illustration…":"Scroll toward the illustration for 3D inspection.":"Native 3D is unavailable on this device; the artwork and evidence controls remain available."}</div>}
        <div className="ol-console-description" aria-live="polite"><div><strong>{layers[step].label}</strong><p>{layers[step].detail}</p></div><button className="ol-console-link" type="button" onClick={()=>goTo("ol-walkthrough")}>Inspect case <LinkArrow direction="forward"/></button></div>
      </div>
    </section>
    <div className="ol-body">
      <section className="ol-wrap ol-walk" aria-labelledby="ol-walkthrough">
        <div className="ol-running-title"><span>01 / Investigation</span><span>Interactive worked example · illustrative data</span></div>
        <div className="ol-section-head"><h2 id="ol-walkthrough" tabIndex={-1}>Follow the evidence.<br/> Challenge the cause.</h2><p>Consider a slow checkout. Inspect evidence one step at a time to see what can be concluded and what remains uncertain.</p></div>
        <svg className="ol-scroll-route" viewBox="0 0 900 22" preserveAspectRatio="none" aria-hidden="true" focusable="false">
          <path className="ol-route-base" d="M150 11 H750" fill="none" strokeWidth="1.1" strokeDasharray="3 5"/>
          <path className="ol-route-ink" d="M150 11 H750" pathLength="1" fill="none" strokeWidth="1.6" strokeLinecap="round"/>
          {[150,450,750].map(x=><circle key={x} cx={x} cy="11" r="3.5"/>)}
        </svg>
        <div className="ol-layer-controls" role="group" aria-label="Inspect a layer">{layers.map((l,i)=><button key={l.name} type="button" aria-pressed={step===i} onClick={()=>selectStage(i)}><small>0{i+1}</small><span>{l.name}</span><LinkArrow direction="forward"/></button>)}</div>
        <div className="ol-case-grid" ref={scenario}>
          <figure className="ol-diagram">
            <div className="ol-figure-top"><span>Checkout / Inventory</span><div className="ol-orbit-controls" role="group" aria-label="Diagram view"><button type="button" disabled={angle<=-24} aria-label="Rotate diagram left" onClick={()=>rotate(-1)}><OrbitArrow/></button><button type="button" disabled={angle>=24} aria-label="Rotate diagram right" onClick={()=>rotate(1)}><OrbitArrow right/></button></div></div>
            <SignalCutaway angle={angle} step={step} moving={activeMotion&&caseView}/>
            <dl className="ol-mobile-trace" aria-label="Illustrative relationship details">
              <div><dt>Checkout</dt><dd>35 ms own work</dd></div><div><dt>Inventory</dt><dd>480 ms wait</dd></div>
              <div><dt>Shared host</dt><dd>{step===0?"Cause untested":"CPU below limit"}</dd></div><div><dt>Control request</dt><dd>{step<2?"Not yet compared":"42 ms bypass"}</dd></div>
            </dl>
            <figcaption aria-live="polite"><strong>{layers[step].label}</strong><span>{layers[step].detail}</span></figcaption>
          </figure>
          <article className="ol-record">
            <span key={probe} className="ol-evidence-lens" aria-hidden="true"/>
            <div className="ol-record-head"><span>Evidence dossier</span><span>Not a live incident</span></div>
            <div className="ol-probe-list" role="group" aria-label="Select an example observation">{probes.map((p,i)=><button type="button" key={p.label} aria-pressed={i===probe} onClick={()=>selectStage(i)}><small>0{i+1}</small><span>{p.label}</span></button>)}</div>
            <div className="ol-record-body" aria-live="polite"><span className="ol-record-type">{selected.kind}</span><h3>{selected.headline}</h3>
              <dl><div><dt>Observation</dt><dd>{selected.reading}</dd></div><div><dt>Interpretation</dt><dd>{selected.conclusion}</dd></div></dl>
              {step===0&&<div className="ol-latency-plot" role="img" aria-label="Illustrative measured wait: inventory call 480 milliseconds; checkout own processing 35 milliseconds"><div><span>Inventory wait</span><strong>480 ms</strong><i><b style={{width:"100%"}}/></i></div><div><span>Checkout processing</span><strong>35 ms</strong><i><b className="ol-latency-second" style={{width:"7.2917%"}}/></i></div></div>}
            </div>
            <a className="ol-record-link" href={workspace("incident-evidence")}><OverviewIcon name="trace"/>Open Trace Explorer <LinkArrow/></a>
          </article>
        </div>
      </section>
      <section className="ol-preview" aria-labelledby="ol-preview-title">
        <div className="ol-wrap">
          <div className="ol-running-title"><span>02 / Workbench</span><span>Local simulator fixture</span></div>
          <div className="ol-section-head"><h2 id="ol-preview-title" tabIndex={-1}>One workspace.<br/> From incident to replay.</h2><div><p>Open the incident register. Follow the evidence trail. Review the authorized recovery path.</p><a className="ol-inline-link" href={workspaceHref}>Open workbench <LinkArrow/></a></div></div>
          <figure className="ol-preview-frame">
            <a href={workspaceHref} aria-label="Open the operational workbench"><img src={previewUrl} loading="lazy" decoding="async" width={1440} height={900} alt="Actual OpsBlaze simulator overview with one test incident and an unavailable service inventory."/></a>
            <figcaption><span>01 — Operations overview</span><span>Browser capture from the disposable integration-test tenant, not live production telemetry.</span></figcaption>
          </figure>
          <div className="ol-workflow" aria-label="Available workspace tools">
            <a href={workspace("incident-snapshot")}><small>01</small><span>Incident register</span><LinkArrow/></a>
            <a href={workspace("investigations")}><small>02</small><span>Investigation</span><LinkArrow/></a>
            <a href={workspace("incident-evidence")}><small>03</small><span>Evidence lineage</span><LinkArrow/></a>
            <a href={workspace("approvals")}><small>04</small><span>Recovery review</span><LinkArrow/></a>
          </div>
        </div>
      </section>
      <section className="ol-wrap ol-fields" aria-labelledby="ol-research">
        <div className="ol-running-title"><span>03 / Research</span><span>Source and scope</span></div>
        <div className="ol-section-head"><h2 id="ol-research" tabIndex={-1}>Inspect the work.</h2><p>Every claim has a boundary. Examine the actual source, evidence and stated limitations.</p></div>
        <div className="ol-fields-list">
          <a href={workspace("replay-lab")}><small>01</small><span>Replay a recovery</span><p>Compare deterministic strategies on the same simulator fixture.</p><LinkArrow/></a>
          <a href={docs+"docs/engineering/omega_xix/README.md"}><small>02</small><span>Read the benchmark correction</span><p>Previously scored machines are not unseen. See the exposure check and the corrected claim.</p><LinkArrow/></a>
          <a href={docs+"README.md"}><small>03</small><span>Check the release boundary</span><p>Forecasting results describe evaluated data. They do not guarantee a result for a new service.</p><LinkArrow/></a>
        </div>
      </section>
    </div>
    <footer className="ol-wrap ol-footer"><span className="ol-footer-brand"><OverviewFlame/>OpsBlaze</span><span>Community simulator</span><a href={source}>Source on GitHub <LinkArrow/></a></footer>
  </main>;
}
