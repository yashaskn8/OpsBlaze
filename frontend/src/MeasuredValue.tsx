import { useEffect, useRef } from "react";
import "./operationalMotion.css";

/**
 * Present the current value immediately. Emphasise an actual change in adjacent
 * same-scope observations; never interpolate a value the backend didn't report.
 */
export function MeasuredValue({ value, samples }: {
  value?: number | string;
  samples: readonly (number | undefined)[];
}) {
  const metric = useRef<HTMLElement>(null);
  const lastRender = useRef(value);
  const before = samples.at(-2), after = samples.at(-1);
  useEffect(() => {
    const previous = lastRender.current;
    lastRender.current = value;
    if (previous === value || typeof value !== "number" || !Number.isFinite(value)
        || typeof previous !== "number" || !Number.isFinite(previous)
        || previous !== before || value !== after) return;
    const node = metric.current;
    if (!node || typeof node.animate !== "function" || !window.matchMedia ||
        document.visibilityState !== "visible") return;
    const preference = window.matchMedia("(prefers-reduced-motion: reduce)");
    const bounds = node.getBoundingClientRect();
    if (preference.matches || !bounds.width || !bounds.height || bounds.bottom <= 0 ||
        bounds.top >= window.innerHeight || bounds.right <= 0 || bounds.left >= window.innerWidth) return;
    const animation = node.animate(
      [{ opacity: .84, transform: "translateY(2px)" }, { opacity: 1, transform: "none" }],
      { duration: 180, easing: "cubic-bezier(.22,.78,.24,1)" },
    );
    const stop = () => { if (preference.matches || document.visibilityState !== "visible") animation.cancel(); };
    preference.addEventListener("change", stop);
    document.addEventListener("visibilitychange", stop);
    const detach = () => {
      preference.removeEventListener("change", stop);
      document.removeEventListener("visibilitychange", stop);
    };
    animation.addEventListener("finish", detach, { once: true });
    animation.addEventListener("cancel", detach, { once: true });
    return () => { detach(); animation.cancel(); };
  }, [value, before, after]);

  return <strong ref={metric}>{typeof value === "number"
    ? value.toLocaleString(undefined, { minimumIntegerDigits: 2 })
    : value ?? "—"}</strong>;
}
