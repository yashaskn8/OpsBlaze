import type { ReactNode } from "react";
import { OverviewIcon, type OverviewIconName } from "./overviewArt";

export function OverviewMetric({ tone, icon, title, value, samples = [], children }: {
  tone: string; icon: OverviewIconName; title: string; value?: number | string; samples?: (number | undefined)[]; children: ReactNode;
}) {
  const points = samples.filter((item): item is number => item !== undefined);
  const trend = points.length > 1 && points.length === samples.length;
  const min = Math.min(...points), span = Math.max(1, Math.max(...points) - min);
  const coords = trend ? points.map((point, i) => [i * 118 / (points.length - 1), 40 - (point - min) * 34 / span].join(",")).join(" ") : "";
  const delta = trend ? points.at(-1)! - points.at(-2)! : 0;
  return <article className={"ov-panel ov-metric ov-tone-" + tone}>
    <div className="ov-metric-heading"><span className="ov-medallion"><OverviewIcon name={icon} /></span><h2>{title}</h2></div>
    <div className="ov-metric-value"><strong>{typeof value === "string" ? value : value == null ? "—" : value.toLocaleString(undefined, { minimumIntegerDigits: 2 })}</strong>{trend && <span className="ov-trend" aria-label={delta + " since the previous snapshot"}>{delta > 0 ? "+" : ""}{delta}</span>}</div>
    <div className="ov-metric-detail">{children}</div>
    {trend && <svg className="ov-sparkline" aria-hidden="true" viewBox="0 0 118 44" preserveAspectRatio="none">
      <polyline points={coords} fill="none" stroke="currentColor" strokeWidth="1.8" vectorEffect="non-scaling-stroke" />
    </svg>}
  </article>;
}
