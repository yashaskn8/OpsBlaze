import {useEffect} from "react";

// A constrained reflection follows the pointer on real overview instruments.
// It does not move controls, change their values, or run when the pointer rests.
export function useOpticalMaterial() {
  useEffect(() => {
    const capable = window.matchMedia("(hover: hover) and (pointer: fine) and (prefers-reduced-motion: no-preference)");
    let active: HTMLElement | null = null;
    let frame = 0;
    let latest = {x: 0, y: 0};
    const reset = () => {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      if (active) {
        active.removeAttribute("data-optical-highlight");
        active.style.removeProperty("--ops-light-x");
        active.style.removeProperty("--ops-light-y");
      }
      active = null;
    };
    const paint = () => {
      frame = 0;
      if (!active || document.hidden || !capable.matches || !active.isConnected) { reset(); return; }
      const box = active.getBoundingClientRect();
      if (box.width <= 0 || box.height <= 0) { reset(); return; }
      const x = Math.max(0, Math.min(100, (latest.x-box.left)/box.width*100));
      const y = Math.max(0, Math.min(100, (latest.y-box.top)/box.height*100));
      active.style.setProperty("--ops-light-x", x.toFixed(1)+"%");
      active.style.setProperty("--ops-light-y", y.toFixed(1)+"%");
      active.setAttribute("data-optical-highlight", "true");
    };
    const handle = (event: PointerEvent) => {
      if (!capable.matches || document.hidden || event.pointerType !== "mouse" || !(event.target instanceof Element)) { reset(); return; }
      const target = event.target.closest<HTMLElement>(".desk-shell .desk-operational-context,.desk-shell .ov-kpis .ov-metric,.desk-shell .ov-incidents");
      if (target !== active) { reset(); active = target; }
      if (!active) return;
      latest = {x:event.clientX,y:event.clientY};
      if (!frame) frame=requestAnimationFrame(paint);
    };
    const visibility = () => { if (document.hidden) reset(); };
    const pointerOut = (event: PointerEvent) => { if (!event.relatedTarget) reset(); };
    const preference = () => { if (!capable.matches) reset(); };
    document.addEventListener("pointermove",handle,{passive:true});
    document.addEventListener("pointerout",pointerOut,{passive:true});
    document.addEventListener("scroll",reset,{passive:true,capture:true});
    document.addEventListener("visibilitychange",visibility);
    capable.addEventListener("change",preference);
    return () => {
      reset();
      document.removeEventListener("pointermove",handle);
      document.removeEventListener("pointerout",pointerOut);
      document.removeEventListener("scroll",reset,true);
      document.removeEventListener("visibilitychange",visibility);
      capable.removeEventListener("change",preference);
    };
  }, []);
}
