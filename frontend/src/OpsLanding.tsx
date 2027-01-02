import { useEffect, useRef, useState } from "react";
import { OverviewFlame, OverviewIcon, OverviewLighting } from "./overviewArt";
import SignalCutaway from "./SignalCutaway";
import "./opsLanding.css";

function OrbitArrow({right=false}: {right?:boolean}) {
  return <svg aria-hidden="true" viewBox="0 0 20 20" width="17" height="17" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" strokeLinejoin="round"><g transform={right ? "translate(20 0) scale(-1 1)" : undefined}><path d="M3.4 7.8 A6.2 6.2 0 1 1 5 15.0 M3.4 3.8v4.5h4.5"/></g></svg>;
}
function LinkArrow() {
  return <span className="ol-link-arrow" aria-hidden="true"><OverviewIcon name="arrow"/></span>;
}
const source = "https://github.com/yashaskn8/OpsBlaze";
const docs = source + "/blob/ui-redesign/";
const layers = [
  {name:"Signal", label:"A slow checkout", detail:"Requests slow down at checkout. That locates the symptom, not its cause."},
  {name:"Evidence", label:"Two explanations", detail:"A slow dependency and a busy shared host both fit the first observation."},
  {name:"Decision", label:"Check before acting", detail:"Compare an independent observation before proposing any recovery action."},
] as const;
const probes = [
  {label:"Request trace", headline:"The delay starts on the inventory call.", reading:"Checkout waits 480 ms for inventory; its own processing takes 35 ms.", conclusion:"The trace locates the delay. It does not tell us why inventory is slow.", kind:"Timing observation"},
  {label:"Host sample", headline:"The host has spare CPU.", reading:"Inventory's host stays below its saturation threshold during the same interval.", conclusion:"This weakens CPU contention as an explanation. Disk or network contention remains possible.", kind:"Resource observation"},
  {label:"Control request", headline:"The symptom follows the inventory path.", reading:"A matched request that bypasses inventory returns in 42 ms in this simulated comparison.", conclusion:"The inventory path warrants investigation. A healthy control does not authorize a restart.", kind:"Controlled observation"},
] as const;
function goTo(id: string) {
  const section = document.getElementById(id);
  if (section) { section.focus({preventScroll:true}); section.scrollIntoView({block:"start"}); }
}

export default function OpsLanding({workspaceHref = "#operations-overview"}: {workspaceHref?: string}) {
  const [step,setStep] = useState(0);
  const [probe,setProbe] = useState(0);
  const [angle,setAngle] = useState(0);
  const [paused,setPaused] = useState(false);
  const [inView,setInView] = useState(false);
  const [pageVisible,setPageVisible] = useState(false);
  const [reduce,setReduce] = useState(true);
  const scene = useRef<HTMLElement>(null);
  useEffect(() => {
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduce(preference.matches);
    const updateVisibility = () => setPageVisible(!document.hidden);
    updateVisibility(); document.addEventListener("visibilitychange",updateVisibility);
    sync(); preference.addEventListener("change",sync);
    const el = scene.current;
    const observer = typeof IntersectionObserver === "function" && el ? new IntersectionObserver(([entry]) => setInView(entry.isIntersecting)) : null;
    if (observer && el) observer.observe(el); else setInView(true);
    return () => { document.removeEventListener("visibilitychange",updateVisibility); preference.removeEventListener("change",sync); observer?.disconnect(); };
  },[]);
  const workspace = (name: string) => workspaceHref.split("#")[0] + "#" + name;
  const selected = probes[probe];
  return <main className="ol-page" id="ol-top">
    <button className="ol-skip" type="button" onClick={()=>goTo("ol-hero-title")}>Skip to product overview</button>
    <div className="ol-atmosphere" aria-hidden="true"><OverviewLighting/></div>
    <header className="ol-mast">
      <div className="ol-wrap ol-mast-inner">
        <span className="ol-brand"><OverviewFlame/><span>Ops<span>Blaze</span></span></span>
        <nav aria-label="Product navigation"><button type="button" onClick={()=>goTo("ol-walkthrough")}>Walkthrough</button><button type="button" onClick={()=>goTo("ol-research")}>Research</button></nav>
        <a className="ol-mast-launch" href={workspaceHref}>Open workbench <LinkArrow/></a>
      </div>
    </header>
    <section className="ol-wrap ol-hero" aria-labelledby="ol-hero-title">
      <div className="ol-hero-copy">
        <div className="ol-kicker"><span aria-hidden="true"/> Incident investigation lab</div>
        <h1 id="ol-hero-title" tabIndex={-1}>An alert isn't{" "}<br/><em>a diagnosis.</em></h1>
        <p>Trace the symptom, test competing explanations and review the evidence before recovery. A local simulator for incident teams.</p>
        <div className="ol-actions"><a className="ol-primary" href={workspaceHref}>Open workbench <OverviewIcon name="arrow"/></a><button className="ol-text-action" type="button" onClick={()=>goTo("ol-walkthrough")}>Explore a case <span className="ol-down-arrow" aria-hidden="true"><OverviewIcon name="arrow"/></span></button></div>
      </div>
      <figure ref={scene} className="ol-apparatus">
        <div className="ol-plate-head"><span>FIG. 01 <b>/</b> Incident cross-section</span><span>Illustration</span></div>
        <div className="ol-rig-wrap"><SignalCutaway angle={angle} step={step} moving={pageVisible && inView && !reduce && !paused}/>
          <div className="ol-orbit-controls" role="group" aria-label="Diagram view">
            <button type="button" disabled={angle<=-24} aria-label="Rotate diagram left" onClick={()=>setAngle(v=>Math.max(-24,v-12))}><OrbitArrow/></button>
            <button type="button" disabled={angle>=24} aria-label="Rotate diagram right" onClick={()=>setAngle(v=>Math.min(24,v+12))}><OrbitArrow right/></button>
            {!reduce && <button type="button" className="ol-pause" aria-label={paused?"Resume signal motion":"Pause signal motion"} onClick={()=>setPaused(!paused)}>{paused?"Play":"Pause"}</button>}
          </div>
        </div>
        <div className="ol-layer-controls" role="group" aria-label="Inspect a layer">{layers.map((l,i)=><button key={l.name} type="button" aria-pressed={step===i} onClick={()=>setStep(i)}><small>0{i+1}</small>{l.name}</button>)}</div>
        <figcaption aria-live="polite"><strong>{layers[step].label}.</strong> {layers[step].detail}</figcaption>
      </figure>
    </section>
    <div className="ol-body">
      <section className="ol-wrap ol-walk" aria-labelledby="ol-walkthrough">
        <div className="ol-running-title"><span>01 / Investigation</span><span>Worked example</span></div>
        <div className="ol-walk-grid"><div>
          <h2 id="ol-walkthrough" tabIndex={-1}>Checkout is slow.{" "}<br/>Which signal matters?</h2>
          <p className="ol-intro">Three views of the same simulated incident. Inspect each observation to see what it establishes and what it leaves open.</p>
          <div className="ol-probe-list" role="group" aria-label="Select an example observation">{probes.map((p,i)=><button type="button" key={p.label} aria-pressed={i===probe} onClick={()=>setProbe(i)}><small>0{i+1}</small>{p.label}<LinkArrow/></button>)}</div>
        </div>
        <article className="ol-record" aria-live="polite">
          <div className="ol-record-head"><span>Evidence record</span><span>Illustrative data</span></div>
          <div className="ol-record-body"><span className="ol-record-type">{selected.kind}</span><h3>{selected.headline}</h3>
            <dl><div><dt>Observation</dt><dd>{selected.reading}</dd></div><div><dt>Interpretation</dt><dd>{selected.conclusion}</dd></div></dl>
          </div><a className="ol-record-link" href={workspace("incident-evidence")}><OverviewIcon name="trace"/>Open Trace Explorer <LinkArrow/></a>
        </article></div>
      </section>
      <section className="ol-wrap ol-preview" aria-labelledby="ol-preview-title">
        <div className="ol-running-title"><span>02 / Workbench</span><span>Local simulator fixture</span></div>
        <div className="ol-preview-head">
          <div><h2 id="ol-preview-title">From observation to action.</h2><p className="ol-intro">Inspect the incident register, open its evidence trail and review the authorized recovery path.</p></div>
          <a className="ol-primary" href={workspaceHref}>Open workbench <OverviewIcon name="arrow"/></a>
        </div>
        <figure className="ol-preview-frame">
          <a href={workspaceHref} aria-label="Open the operational workbench">
            <img src={import.meta.env.BASE_URL+"previews/opsblaze-workbench.webp"} loading="lazy" decoding="async" width={1440} height={900} alt="Actual OpsBlaze simulator overview with one test incident and an unavailable service inventory."/>
          </a>
          <figcaption>Browser capture from the disposable integration-test tenant. Not live production telemetry.</figcaption>
        </figure>
      </section>
      <section className="ol-wrap ol-fields" aria-labelledby="ol-research">
        <div className="ol-running-title"><span>03 / Field notes</span><span>Source &amp; scope</span></div>
        <h2 id="ol-research" tabIndex={-1}>Inspect the work.</h2>
        <div className="ol-fields-list">
          <a href={workspace("replay-lab")}><small>01</small><span>Replay a recovery</span><p>Compare deterministic strategies on the same simulator fixture.</p><b aria-hidden="true"><LinkArrow/></b></a>
          <a href={docs+"docs/engineering/omega_xix/README.md"}><small>02</small><span>Read the benchmark correction</span><p>Previously scored machines are not unseen. See the exposure check and its effect on the claim.</p><b aria-hidden="true"><LinkArrow/></b></a>
          <a href={docs+"README.md"}><small>03</small><span>Check the release boundary</span><p>Forecasting results describe evaluated data. They are not a guarantee for a new service.</p><b aria-hidden="true"><LinkArrow/></b></a>
        </div>
      </section>
    </div>
    <footer className="ol-wrap ol-footer"><span className="ol-footer-brand"><OverviewFlame/>OpsBlaze</span><span>Community simulator</span><a href={source}>Source on GitHub <LinkArrow/></a></footer>
  </main>;
}
