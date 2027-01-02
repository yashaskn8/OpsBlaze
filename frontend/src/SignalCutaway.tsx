import {useId} from "react";

type Point=readonly [number,number];
type Vertex=readonly [number,number,number];
type Node={key:string;position:Vertex;label:string;value:string;style:"observed"|"hypothesis"|"control"|"pending"};
const nodes:Node[]=[
  {key:"checkout",position:[-139,-31,28],label:"Checkout",value:"35 ms own work",style:"observed"},
  {key:"inventory",position:[31,-31,28],label:"Inventory",value:"480 ms wait",style:"observed"},
  {key:"host",position:[75,115,6],label:"Shared host",value:"CPU below limit",style:"hypothesis"},
  {key:"bypass",position:[-126,115,6],label:"Control request",value:"42 ms bypass",style:"control"},
];

export default function SignalCutaway({step,angle,moving}:{step:number;angle:number;moving:boolean}) {
  const instance=useId().replaceAll(":","");
  const id=(name:string)=>instance+"-"+name;
  const yaw=(angle*.8+8)*Math.PI/180;
  const project=([x,y,z]:Vertex):Point=>[268+x*Math.cos(yaw)-y*Math.sin(yaw)*.62,128+x*Math.sin(yaw)*.43+y*.72-z];
  const point=(xy:Point)=>xy.map(v=>v.toFixed(2)).join(",");
  const wire=(points:Vertex[])=>points.map((v,i)=>(i===0?"M":"L")+point(project(v))).join(" ");
  const links=[
    {key:"timing",from:nodes[0],to:nodes[1],kind:"observed",active:step===0},
    {key:"contention",from:nodes[1],to:nodes[2],kind:"hypothesis",active:step===1},
    {key:"bypass-check",from:nodes[0],to:nodes[3],kind:"control",active:step===2},
  ];
  return <svg className="ol-instrument" viewBox="0 0 536 304" aria-hidden="true" focusable="false" data-running={moving}>
    <defs>
      <linearGradient id={id("floor")} x1="0" y1="0" x2="1" y2="1"><stop stopColor="#3d3731" stopOpacity=".36"/><stop offset="1" stopColor="#171719" stopOpacity=".6"/></linearGradient>
      <linearGradient id={id("active")} x1="0" y1="0" x2="0" y2="1"><stop stopColor="#33241a"/><stop offset="1" stopColor="#1a1817"/></linearGradient>
      <marker id={id("arrow")} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L8 4L0 8" fill="none" stroke="#9a918a" strokeWidth="1.2"/></marker>
      <marker id={id("selectedArrow")} viewBox="0 0 8 8" refX="7" refY="4" markerWidth="6" markerHeight="6" orient="auto-start-reverse"><path d="M0 0L8 4L0 8" fill="none" stroke="#ffaf69" strokeWidth="1.2"/></marker>
    </defs>
    <path d={wire([[-212,-104,-2],[212,-104,-2],[212,171,-2],[-212,171,-2]])+"Z"} fill={"url(#"+id("floor")+")"} stroke="#5c5148" strokeWidth=".7"/>
    <g stroke="#716657" strokeWidth=".55" opacity=".45">
      {Array.from({length:11},(_,i)=>{const x=-212+i*42.4;return <path key={"x"+i} d={wire([[x,-104,-2],[x,171,-2]])}/>;})}
      {Array.from({length:8},(_,i)=>{const y=-104+i*39.28;return <path key={"y"+i} d={wire([[-212,y,-2],[212,y,-2]])}/>;})}
    </g>
    {nodes.map(n=>{const [x,y,z]=n.position;return <path key={n.key} d={wire([[x,y,-2],[x,y,z]])} stroke="#b89e83" opacity=".44" strokeDasharray="3 3" fill="none"/>;})}
    {links.map(link=>{
      const a=project(link.from.position),b=project(link.to.position);
      const direction=b[0]-a[0];
      const deltaX=Math.abs(direction)>65?Math.sign(direction)*58:0;
      const deltaY=Math.abs(direction)<=65?Math.sign(b[1]-a[1])*23:0;
      const x1=a[0]+deltaX, y1=a[1]+deltaY, x2=b[0]-deltaX,y2=b[1]-deltaY;
      const d=`M${x1},${y1} C${x1+(x2-x1)*.44},${y1} ${x2-(x2-x1)*.44},${y2} ${x2},${y2}`;
      const color=link.active?"#ffaf69":"#8e8378";
      const dashed=link.kind==="hypothesis";
      return <g key={link.key}><path d={d} fill="none" stroke={color} strokeWidth={link.active?2:1.2} opacity={link.active?1:.65} strokeDasharray={dashed?"4 5":undefined} markerEnd={"url(#"+id(link.active?"selectedArrow":"arrow")+")"}/>
        {link.active&&!dashed&&<path d={d} pathLength="100" className="ol-traveller" fill="none" stroke="#ffedcf" strokeWidth="3.1" strokeLinecap="round"/>}
      </g>;
    })}
    {nodes.map((n,i)=>{
      const [x,y]=project(n.position);
      const active=(step===0&&i<2)||(step===1&&(i===1||i===2))||(step===2&&(i===0||i===3));
      const status=i===2?"POSSIBLE CAUSE":i===3?"CONTROL":"OBSERVED";
      const visibleValue=i===2&&step===0?"Cause untested":i===3&&step<2?"Not yet compared":n.value;
      return <g key={n.key}>
        <rect x={x-59} y={y-30} width="118" height="60" rx="4" fill={active?"url(#"+id("active")+")":"#19191a"} stroke={active?"#ca905e":"#625b55"} strokeWidth={active?1.15:.85} strokeDasharray={i===2?"4 3":undefined}/>
        <path className="ol-node-mark" d={`M${x-49} ${y-19}h14`} stroke={active?"#ff9a49":"#837a70"} strokeWidth="1.5"/>
        <text className="ol-node-status" x={x-28} y={y-16} fill={active?"#dcb693":"#b4a398"} fontSize="8" fontFamily="monospace">{status}</text>
        <text className="ol-node-title" x={x-48} y={y+.5} fill="#f4f1ee" fontFamily="Segoe UI,Arial,sans-serif" fontSize="13" fontWeight="600">{n.label}</text>
        <text className="ol-node-value" x={x-48} y={y+16.5} fill={active?"#e9c3a2":"#c7bcb3"} fontFamily="monospace" fontSize="9">{visibleValue}</text>
      </g>;
    })}
    <g fill="#b4a398" fontSize="9" fontFamily="monospace"><text x="9" y="17">RELATIONSHIP VIEW</text><text x="527" y="17" textAnchor="end">ILLUSTRATIVE</text></g>
  </svg>;
}
