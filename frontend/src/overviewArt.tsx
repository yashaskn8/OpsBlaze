const paths = {
  home: "m3 10 9-7 9 7v10a1 1 0 0 1-1 1h-5v-7H9v7H4a1 1 0 0 1-1-1z",
  pulse: "M2 12h5l3-8 4 16 3-8h5",
  layers: "m12 3 10 5-10 5L2 8z M2 12l10 5 10-5 M2 16l10 5 10-5",
  chart: "M3 21h19 M5 17v-5h3v5 M11 17V8h3v9 M17 17V4h3v13",
  shield: "M12 22s8-4 8-11V5l-8-3-8 3v6c0 7 8 11 8 11z M8 11l3 3 5-5",
  trace: "M6 12l12-7M6 12l12 7 M7 12a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M23 4a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M23 20a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  memory: "M21 5a9 3 0 1 1-18 0 9 3 0 1 1 18 0z M3 5v14a9 3 0 0 0 18 0V5 M3 12a9 3 0 0 0 18 0",
  files: "M5 3h10l4 4v14H5z M14 3v5h5 M8 12h8 M8 16h8",
  repeat: "M4 10a8 8 0 0 1 13-5l3 3m0-5v5h-5 M20 14a8 8 0 0 1-13 5l-3-3m0 5v-5h5",
  search: "M17 10a7 7 0 1 1-14 0 7 7 0 1 1 14 0z M15 15l6 6",
  alert: "M12 3 2 21h20z M12 9v5 M12 17h.01",
  check: "M22 11v1a10 10 0 1 1-6-9 M7 11l4 4L22 4",
  spark: "M12 2c0 6 4 10 10 10-6 0-10 4-10 10 0-6-4-10-10-10 6 0 10-4 10-10z",
  timer: "M9 2h6 M12 6v6 M21 5l-2 2 M21 14a9 9 0 1 1-18 0 9 9 0 1 1 18 0",
  bolt: "m13 2-9 12h7l-1 8 10-12h-7z",
  target: "M21 10a9 9 0 1 1-7-7 M17 12a5 5 0 1 1-5-5 M12 12l8-8 M20 1v3h3",
  anomaly: "M6 6l12 12 M6 18 18 6 M8 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 5a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M8 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0 M22 19a3 3 0 1 1-6 0 3 3 0 1 1 6 0",
  calendar: "M4 5h16v16H4z M8 3v4 M16 3v4 M4 10h16",
  arrow: "M3 12h17 M15 7l5 5-5 5",
  collapse: "m14 7-5 5 5 5 M9 7l-5 5 5 5",
  bell: "M5 17h14l-2-3V9a5 5 0 0 0-10 0v5z M10 21h4",
  apps: "M4 4h6v6H4z M14 4h6v6h-6z M4 14h6v6H4z M14 14h6v6h-6z",
  person: "M16 7a4 4 0 1 1-8 0 4 4 0 1 1 8 0z M4 21v-2a8 8 0 0 1 16 0v2",
  close: "m6 6 12 12 M6 18 18 6",
  maximize: "M9 3H3v6 M15 3h6v6 M3 15v6h6 M21 15v6h-6",
  minimize: "M3 9h6V3 M21 9h-6V3 M9 21v-6H3 M15 21v-6h6",
} as const;

export type OverviewIconName = keyof typeof paths;

export function OverviewIcon({ name }: { name: OverviewIconName }) {
  return <svg aria-hidden="true" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.7"
    strokeLinecap="round" strokeLinejoin="round"><path d={paths[name]} /></svg>;
}

export function OverviewLighting() {
  return <svg className="ov-lighting" aria-hidden="true" viewBox="0 0 1672 941" preserveAspectRatio="none">
    <defs>
      <linearGradient id="ov-wave-color" x1="0" y1="1" x2="1" y2="0" gradientUnits="objectBoundingBox">
        <stop stopColor="#ff6a00" stopOpacity="0" /><stop offset=".38" stopColor="#ff580c" stopOpacity=".32" />
        <stop offset=".7" stopColor="#ff7a23" /><stop offset="1" stopColor="#ff9e45" stopOpacity=".72" />
      </linearGradient>
      <filter id="ov-wave-glow" x="-40%" y="-100%" width="180%" height="300%"><feGaussianBlur stdDeviation="19" /></filter>
      <filter id="ov-wave-inner" x="-40%" y="-100%" width="180%" height="300%"><feGaussianBlur stdDeviation="5" /></filter>
      <path id="ov-wave-top" d="M835 223 C920 141 942 58 1090 -2" />
      <path id="ov-wave-left" d="M-32 794 C26 736 66 703 137 709 C195 711 238 670 276 615" />
      <path id="ov-wave-bottom" d="M1330 958 C1430 939 1548 953 1644 865" />
    </defs>
    {["top", "left", "bottom"].map(side => <g key={side} fill="none" stroke="url(#ov-wave-color)">
      <use href={"#ov-wave-" + side} strokeWidth="26" filter="url(#ov-wave-glow)" opacity=".58" />
      <use href={"#ov-wave-" + side} strokeWidth="8" filter="url(#ov-wave-inner)" opacity=".95" />
      <use href={"#ov-wave-" + side} strokeWidth="1.2" />
      <use href={"#ov-wave-" + side} transform="translate(0 4)" opacity=".24" strokeWidth=".8" />
    </g>)}
  </svg>;
}

export function OverviewFlame() {
  return <svg aria-hidden="true" viewBox="0 0 30 36" fill="currentColor"><path d="M13 35C5 33 0 26 1 19c.5-4 2.9-8 6-11-.4 5 .7 7 2.4 8.4C12 11 15 6 13 0c7 4 11 10 9 16 2-1 3-4 3-6 3.7 4.4 5 8.4 4 13C27.7 30 23 34 18 35c3-3 2-7-1-11l-1-3c-.4 3-2 5-3 7-1.1 2.1-1.1 4.3 0 7z" /></svg>;
}
