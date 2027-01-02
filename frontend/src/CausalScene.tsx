import {useEffect,useRef,useState} from "react";
import {createCausalRenderer} from "./causalSceneRenderer";
import "./causalScene.css";

type Props={step:number;angle:number;moving:boolean;onReady?:(ready:boolean)=>void};
const capabilityQuery="(min-width: 1024px) and (hover: hover) and (pointer: fine)";

/** Mount only following the explicit 3D exploration action. A fresh canvas
 * follows capability changes: a renderer released on narrow/coarse devices
 * must not reuse its disposed WebGL context when the view becomes eligible. */
export default function CausalScene(props:Props){
  const [eligible,setEligible]=useState(()=>window.matchMedia(capabilityQuery).matches);
  useEffect(()=>{
    const capability=window.matchMedia(capabilityQuery);
    const sync=()=>setEligible(capability.matches);
    capability.addEventListener("change",sync);sync();
    return ()=>capability.removeEventListener("change",sync);
  },[]);
  useEffect(()=>{if(!eligible)props.onReady?.(false);},[eligible,props.onReady]);
  return eligible?<CausalSceneCanvas {...props}/>:null;
}

function CausalSceneCanvas({step,angle,moving,onReady}:Props){
  const canvas=useRef<HTMLCanvasElement>(null);
  const values=useRef({step,angle,moving,onReady});values.current={step,angle,moving,onReady};
  const wake=useRef<()=>void>(()=>{});
  useEffect(()=>{
    const el=canvas.current;if(!el)return;
    const capability=window.matchMedia(capabilityQuery);
    const reduced=window.matchMedia("(prefers-reduced-motion: reduce)");
    if(!capability.matches){values.current.onReady?.(false);return;}
    const renderer=createCausalRenderer(el,true);
    if(!renderer){values.current.onReady?.(false);return;}
    el.dataset.renderMode=renderer.software?"software":renderer.limited?"conservative":"hardware-reported";
    let frame=0,timer=0,last=0,tick=0,phase=0,visible=true,failed=false,disposed=false,ready=false;
    let slow=0,verySlow=0,staticOnly=false;
    let previous={step:NaN,angle:NaN,w:0,h:0};
    let width=0,height=0;
    const stop=()=>{if(frame)cancelAnimationFrame(frame);if(timer)window.clearTimeout(timer);frame=timer=last=tick=0;};
    const usable=()=>!disposed&&!failed&&visible&&!document.hidden&&capability.matches;
    const ambient=()=>values.current.moving&&!reduced.matches&&!staticOnly;
    const report=(ok:boolean)=>{ready=ok;el.dataset.ready=String(ok);values.current.onReady?.(ok);};
    const fail=()=>{if(failed)return;failed=true;stop();renderer.dispose();report(false);};
    const measure=()=>{
      const b=el.getBoundingClientRect(),limited=renderer.limited;
      const maxWidth=limited?720:1300,maxHeight=limited?460:850,maxPixels=limited?310000:900000;
      const dpr=Math.min(limited?.85:1.35,window.devicePixelRatio||1);
      const scale=Math.min(dpr,maxWidth/Math.max(b.width,1),maxHeight/Math.max(b.height,1),Math.sqrt(maxPixels/Math.max(b.width*b.height,1)));
      width=Math.round(b.width*scale);height=Math.round(b.height*scale);
    };
    const schedule=()=>{if(!frame&&!timer&&usable()&&width&&height)frame=requestAnimationFrame(loop);};
    const loop=(now:number)=>{
      frame=0;
      if(!usable()||!width||!height)return;
      const v=values.current;
      if(ambient()&&tick)phase=(phase+Math.min(now-tick,110)/1750)%(Math.PI*2);
      tick=now;
      const changed=v.step!==previous.step||v.angle!==previous.angle||width!==previous.w||height!==previous.h;
      const minInterval=renderer.limited?100:32;
      if(changed||!ready||(ambient()&&(!last||now-last>=minInterval))){
        try{
          const wasReady=ready;const ms=renderer.draw(v.step,v.angle,phase,width,height);
          last=now;previous={step:v.step,angle:v.angle,w:width,h:height};
          if(!ready)report(true);
          if(renderer.limited&&wasReady){
            slow=ms>130?slow+1:0;verySlow=ms>500?verySlow+1:0;
            if(verySlow>=2){fail();return;}
            // If software cannot sustain even 10 FPS, keep genuine static
            // step/angle inspection instead of running a saturated loop.
            if(slow>=2)staticOnly=true;
          }
        }catch{fail();return;}
      }
      const state=ambient()?"running":staticOnly?"limited-static":"paused";if(el.dataset.ambient!==state)el.dataset.ambient=state;
      if(ambient()&&usable()){
        if(renderer.limited)timer=window.setTimeout(()=>{timer=0;schedule();},Math.max(15,minInterval-(performance.now()-last)));
        else frame=requestAnimationFrame(loop);
      }else last=tick=0;
    };
    const refresh=()=>{measure();schedule();};
    const visibility=()=>{if(document.hidden)stop();else refresh();};
    const mediaChange=()=>{if(!capability.matches){stop();report(false);}else{ready=false;refresh();}};
    const motionChange=()=>{stop();schedule();};
    const contextLost=(event:Event)=>{event.preventDefault();fail();};
    el.addEventListener("webglcontextlost",contextLost);
    document.addEventListener("visibilitychange",visibility);
    capability.addEventListener("change",mediaChange);reduced.addEventListener("change",motionChange);
    window.addEventListener("resize",refresh,{passive:true});
    const resized=typeof ResizeObserver==="function"?new ResizeObserver(refresh):null;resized?.observe(el);
    const intersect=typeof IntersectionObserver==="function"?new IntersectionObserver(([entry])=>{
      visible=!!entry?.isIntersecting;if(visible)refresh();else stop();
    }):null;
    intersect?.observe(el);
    wake.current=()=>{stop();schedule();};measure();schedule();
    return ()=>{
      disposed=true;stop();wake.current=()=>{};intersect?.disconnect();resized?.disconnect();
      el.removeEventListener("webglcontextlost",contextLost);document.removeEventListener("visibilitychange",visibility);
      capability.removeEventListener("change",mediaChange);reduced.removeEventListener("change",motionChange);
      window.removeEventListener("resize",refresh);renderer.dispose();
    };
  },[]);
  useEffect(()=>wake.current(),[step,angle,moving]);
  return <canvas ref={canvas} className="ob-causal-canvas" aria-hidden="true" data-ready="false"/>;
}
