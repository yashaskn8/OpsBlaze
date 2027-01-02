import { useEffect, type RefObject } from "react";
import "./cinematicMotion.css";

/** A tiny camera-depth response to mouse input on a static concept photograph.
 * No camera/model or telemetry simulation; no animation frame loop, layout
 * change, state updates, or motion while the hero is hidden or paused.
 */
export function useCinematicDepth(hostRef: RefObject<HTMLElement | null>, enabled: boolean) {
  useEffect(() => {
    const host = hostRef.current;
    const art = host?.querySelector<HTMLImageElement>(".ol-hero-media > img");
    if (!enabled || !host || !art || !window.matchMedia("(hover: hover) and (pointer: fine)").matches) return;

    let frame = 0;
    let box: {x: number; y: number; width: number; height: number} | undefined;
    let pending = {x: 0, y: 0};
    let shifted = false;
    const priorTranslate = art.style.translate;
    const priorScale = art.style.scale;
    const measure = () => {
      const rect = host.getBoundingClientRect();
      box = {x: rect.left + window.scrollX, y: rect.top + window.scrollY, width: rect.width, height: rect.height};
    };
    const reset = () => {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      if (shifted) {
        art.style.translate = priorTranslate;
        art.style.scale = priorScale;
        shifted = false;
      }
    };
    const apply = () => {
      frame = 0;
      // Individual transforms avoid overwriting the artwork's responsive
      // cover/crop transform. Clamp shift below 5 CSS pixels in either axis.
      if (document.hidden) { reset(); return; }
      art.style.translate = `${pending.x.toFixed(2)}px ${pending.y.toFixed(2)}px`;
      art.style.scale = "1.024";
      shifted = true;
    };
    const move = (event: PointerEvent) => {
      if (event.pointerType !== "mouse" || !art.complete || !art.naturalWidth) return;
      if (!box) measure();
      if (!box?.width || !box.height) return;
      const x = (event.pageX - box.x) / box.width;
      const y = (event.pageY - box.y) / box.height;
      if (x < .43 || x > 1 || y < 0 || y > 1) { reset(); return; }
      pending = {
        x: Math.max(-4.5, Math.min(4.5, (x - .715) * -15)),
        y: Math.max(-4, Math.min(4, (y - .5) * -8)),
      };
      if (!frame) frame = requestAnimationFrame(apply);
    };
    const leave = () => { box = undefined; reset(); };
    const resize = () => { box = undefined; reset(); };
    const visibility = () => { if (document.hidden) leave(); };
    art.dataset.olDepth = "true";
    host.addEventListener("pointerenter", measure, { passive: true });
    host.addEventListener("pointermove", move, { passive: true });
    host.addEventListener("pointerleave", leave, { passive: true });
    host.addEventListener("pointercancel", leave, { passive: true });
    window.addEventListener("resize", resize, { passive: true });
    document.addEventListener("visibilitychange", visibility);
    return () => {
      delete art.dataset.olDepth;
      host.removeEventListener("pointerenter", measure);
      host.removeEventListener("pointermove", move);
      host.removeEventListener("pointerleave", leave);
      host.removeEventListener("pointercancel", leave);
      window.removeEventListener("resize", resize);
      document.removeEventListener("visibilitychange", visibility);
      reset();
    };
  }, [hostRef, enabled]);
}
