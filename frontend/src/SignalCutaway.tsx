import { useId } from "react";

/** A deterministic orthographic projection. Geometry remains legible without WebGL or motion. */
type Point = readonly [number, number];
type Project = (x: number, y: number, z: number) => Point;
const deck = (w: number, d: number, cut: number): Point[] => [
  [-w + cut,-d],[w - cut,-d],[w,-d + cut],[w,d-cut],[w-cut,d],[-w+cut,d],[-w,d-cut],[-w,-d+cut],
];
const outline = deck(113,105,13);
const wire: Point[] = [[-93,-16],[-63,-16],[-43,4],[-18,4],[7,29],[36,29],[62,3],[91,3]];
const sections = ["Signal", "Evidence", "Decision"];

export default function SignalCutaway({ step, angle, moving }: {step: number; angle: number; moving: boolean}) {
  const instance = useId().replace(/:/g,"");
  const id = (name: string) => instance + "-" + name;
  const fill = (name: string) => "url(#" + id(name) + ")";
  const yaw = (angle + 43) * Math.PI / 180;
  const project: Project = (x,y,z) => [
    307 + 1.28 * (x * Math.cos(yaw) - y * Math.sin(yaw)),
    310 + .56 * (x * Math.sin(yaw) + y * Math.cos(yaw)) - 1.08 * z,
  ];
  const xy = (p: Point) => p.map(v => v.toFixed(2)).join(",");
  const trace = (points: readonly Point[], z: number) => points.map(([x,y],i) => (i ? "L" : "M") + xy(project(x,y,z))).join(" ");
  const face = (points: readonly Point[], z: number) => trace(points,z) + " Z";
  const height = (p: Point, z: number) => project(p[0],p[1],z);
  const line = (p: Point, q: Point, z: number) => trace([p,q],z);
  const bevel = (points: readonly Point[],z: number,thickness: number, base: string) => points.map((p,i) => {
    const q = points[(i+1)%points.length];
    const [a,b,c,d] = [height(p,z),height(q,z),height(q,z-thickness),height(p,z-thickness)];
    if (b[0] > a[0]) return null;
    return <polygon key={i} points={[a,b,c,d].map(xy).join(" ")} fill={base} stroke="#6e55473d" strokeWidth=".75"/>;
  });
  const prism = (x: number,y: number,z: number,w: number,d: number,h: number,accent: boolean) => {
    const poly = deck(w,d,2).map(([dx,dy]):Point => [dx+x,dy+y]);
    return <g key={x+":"+y}>{bevel(poly,z+h,h,accent ? "#753819" : "#282729")}
      <path d={face(poly,z+h)} fill={fill(accent ? "copper" : "chip")} stroke={accent ? "#ffae6d" : "#72645b"} strokeWidth=".9"/>
      {[0,1,2].map(i => <path key={i} d={line([x-w+4,y-d+4+i*3],[x+w-4,y-d+4+i*3],z+h+.3)} stroke={accent ? "#f8c392" : "#8d8277"} opacity=".65" strokeWidth=".8"/>)}
    </g>;
  };
  const aperture = (x:number,y:number,z:number,active:boolean) => {
    // A machined signal pickup: three concentric rings and a recessed optical face.
    const circle = (r:number, offset=0, arc=2*Math.PI, count=48):Point[] => Array.from({length:count+1},(_,i) =>
      [x + r*Math.cos(offset+arc*i/count),y + r*Math.sin(offset+arc*i/count)]);
    const outer=circle(26),fx=project(x,y,z+7);
    return <g>{bevel(outer,z+5,4.3,fill("edge"))}
      <path d={face(outer,z+5)} fill={fill("metal")} stroke="#ba9678" strokeWidth=".8"/>
      <path d={face(circle(22),z+5.2)} fill="#282423" stroke="#e0b393" strokeWidth=".65"/>
      <path d={face(circle(18.1),z+6.8)} fill={fill(active ? "lens":"skin")} stroke="#966e55" strokeWidth=".85"/>
      {Array.from({length:21},(_,i) => {const a=i*2*Math.PI/21;return <path key={i} d={line([x+23.1*Math.cos(a),y+23.1*Math.sin(a)],[x+25.2*Math.cos(a),y+25.2*Math.sin(a)],z+5.6)} stroke="#e0bba0" strokeWidth=".8"/>;})}
      <path d={trace(circle(19.3,3.48,1.9,17),z+6.6)} fill="none" stroke={active ? "#ffc693":"#a88b73"} strokeWidth="1.9"/>
      <ellipse cx={fx[0]} cy={fx[1]} rx="5" ry="2.2" fill={active ? "#ffcb89":"#a79681"}/>
    </g>;
  };
  // Draw far layers first. No geometry represents an actual tenant or live observation.
  return <svg className="ol-instrument" viewBox="0 0 620 416" aria-hidden="true" focusable="false" data-running={moving}>
    <defs>
      <linearGradient id={id("skin")} x1="0" y1="0" x2="1" y2="1" gradientUnits="objectBoundingBox"><stop stopColor="#625244"/><stop offset=".28" stopColor="#34302b"/><stop offset=".5" stopColor="#252524"/><stop offset=".87" stopColor="#181819"/><stop offset="1" stopColor="#514036"/></linearGradient>
      <linearGradient id={id("edge")} x2=".85" y2="1" gradientUnits="objectBoundingBox"><stop stopColor="#726358"/><stop offset=".24" stopColor="#34302c"/><stop offset=".61" stopColor="#141516"/><stop offset=".87" stopColor="#4c4036"/><stop offset="1" stopColor="#292726"/></linearGradient>
      <linearGradient id={id("chip")} x2="1" y2="1" gradientUnits="objectBoundingBox"><stop stopColor="#77736b"/><stop offset=".25" stopColor="#494844"/><stop offset="1" stopColor="#292928"/></linearGradient>
      <linearGradient id={id("copper")} x1="0" y1="1" x2="1" y2="0" gradientUnits="objectBoundingBox"><stop stopColor="#782d0c"/><stop offset=".4" stopColor="#d57836"/><stop offset=".72" stopColor="#f0a65d"/><stop offset="1" stopColor="#f6c391"/></linearGradient>
      <linearGradient id={id("metal")} x1="0" y1="1" x2="1" y2="0" gradientUnits="objectBoundingBox"><stop stopColor="#514a42"/><stop offset=".34" stopColor="#b4a38a"/><stop offset=".45" stopColor="#66594d"/><stop offset=".74" stopColor="#3e3b37"/><stop offset="1" stopColor="#c9b398"/></linearGradient>
      <radialGradient id={id("lens")} cx=".36" cy=".33"><stop stopColor="#ffd09c"/><stop offset=".24" stopColor="#f99f57"/><stop offset=".61" stopColor="#b35d31"/><stop offset="1" stopColor="#42281f"/></radialGradient>
      <radialGradient id={id("haze")}><stop stopColor="#e96720" stopOpacity=".24"/><stop offset=".65" stopColor="#b45020" stopOpacity=".09"/><stop offset="1" stopColor="#cf5b20" stopOpacity="0"/></radialGradient>
      <radialGradient id={id("gridFade")}><stop stopColor="#fff"/><stop offset=".6" stopColor="#fff" stopOpacity=".5"/><stop offset="1" stopColor="#fff" stopOpacity="0"/></radialGradient>
      <mask id={id("groundMask")}><ellipse cx="305" cy="312" rx="281" ry="92" fill={fill("gridFade")}/></mask>
    </defs>
    <ellipse cx="310" cy="232" rx="259" ry="139" fill={fill("haze")}/>
    <g fill="none" stroke="#aa7241" strokeWidth=".6" opacity=".84" mask={fill("groundMask")}>{Array.from({length:25},(_,i) => {
      const p = (i-12)*18; return <path key={i} d={line([p,-247],[p,247],-14)+" "+line([-247,p],[247,p],-14)}/>;
    })}</g>
    {[0,1,2].map(order => {
      const index = 2-order;
      const z = 10 + order * 66;
      const active = step === index;
      const studs = [[-89,-80],[89,-80],[-89,80],[89,80]] as Point[];
      return <g key={index}>
        {order>0 && studs.map(([x,y]) => <path key={x+":"+y} d={"M"+xy(project(x,y,z-65))+"L"+xy(project(x,y,z-12))}
           stroke="#8d6b50" opacity=".46" strokeWidth=".8" strokeDasharray="2 4"/>)}
        {bevel(outline,z,10,fill("edge"))}
        <path d={face(outline,z)} fill={fill("skin")} stroke={active ? "#e3a373" : "#887364"} strokeWidth={active ? 1.3:.9}/>
        <path d={face(deck(108,100,12),z+.4)} fill="none" stroke="#c7aa86" strokeOpacity=".37" strokeWidth=".75"/>
        <path d={face(deck(100,91,11),z+.45)} fill="none" stroke="#221e1a" strokeWidth="1.5"/>
        {Array.from({length:7},(_,i) => {
          const a=-74+i*4.7;return <path key={i} d={trace([[-91,a],[-70,a],[-43,a+28],[50,a+28],[72,a+50],[91,a+50]],z+.6)}
            stroke={active ? "#91724d" : "#6a5b4e"} opacity=".56" fill="none" strokeWidth=".9"/>;
        })}
        <path d={trace(wire,z+1)} fill="none" stroke={active ? "#ff954a" : "#8d603c"} strokeWidth={active ? 2.8:1.45}/>
        {active && <path className="ol-traveller" d={trace(wire,z+1.2)} pathLength="100" fill="none" stroke="#ffe5bf" strokeWidth="3.5" strokeLinecap="round"/>}
        {studs.map(([x,y]) => {
          const [cx,cy]=project(x,y,z+.8);return <g key={x+":"+y}><ellipse cx={cx} cy={cy} rx="3" ry="1.7" fill="#121313" stroke="#b99c7a" strokeWidth=".8"/><path d={line([x-1.4,y],[x+1.4,y],z+1)} stroke="#c8b49d" strokeWidth=".6"/></g>;
        })}
        {index===0 ? aperture(-30,-31,z+1,active) : prism(-38,-42,z+1,22,15,8,active && index===1)}
        {index===1 ? aperture(27,-10,z+1,active) : prism(38,-31,z+1,18,13,5,false)}
        {index===2 ? aperture(-11,26,z+1,active) : prism(-25,39,z+1,15,10,4,false)}
        {prism(43,43,z+1,12,8,4,false)}
        {Array.from({length:23},(_,i) => <path key={i} d={line([-60+i*5.5,97],[-60+i*5.5,101],z+1)} stroke="#d09862" strokeWidth="2"/>)}
        {(() => {const [ax,ay]=project(104,-84,z);const labelY=135+index*70;
          return <g className="ol-drawing-callout" fill="none" stroke={active ? "#e79e64" : "#776251"} strokeWidth=".8">
            <path d={`M${ax},${ay} L538,${labelY} H553`} strokeDasharray={active ? undefined : "2 3"}/>
            <circle cx={ax} cy={ay} r="2.4" fill={active ? "#ffb05d" : "#9c8070"}/>
            <text x="557" y={labelY+3} stroke="none" fill={active ? "#ffba8a" : "#bfafa2"} fontFamily="monospace" fontSize="9">{sections[index].toUpperCase()}</text>
          </g>;
        })()}
      </g>;
    })}
    <g fill="#9f8c7e" fontFamily="monospace" fontSize="8"><text x="23" y="385">X</text><text x="45" y="369">Z</text><text x="67" y="385">Y</text></g>
    <path d="M30 383l17 8 16-8 M47 391v-18" stroke="#ab8e77" strokeWidth=".9" fill="none"/>
  </svg>;
}
