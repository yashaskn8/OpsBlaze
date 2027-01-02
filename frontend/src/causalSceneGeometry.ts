/** Native 3D cutaway of the controlled checkout example. The mesh is
 * deterministic and contains no live telemetry or inferred production facts.
 * Stage-specific evidence is revealed only after its corresponding probe. */
export type Vec3 = readonly [number, number, number];
export type Material = { color: Vec3; rough: number; metal: number; emit: number; stage: number; alpha: number };
export const stride = 14;
/** Stage encoding, shared with the shader: 0..2 select a probe, -1 always,
 * 3..4 reveal from stage 1..2, -2..-3 hide from stage 1..2. */
export const evidenceStageVisible=(materialStage:number,step:number)=>
  materialStage>=3?step>=materialStage-2:materialStage<=-2?step<-materialStage-1:true;
const mat = (color: Vec3, rough = .48, metal = .76, emit = 0, stage = -1, alpha = 1): Material =>
  ({color, rough, metal, emit, stage, alpha});
const graphite = mat([.05,.058,.065], .46, .73);
const titanium = mat([.075,.087,.100], .36, .84);
const recess = mat([.012,.015,.019], .58, .50);
const deck = mat([.021,.025,.030], .49, .64);
const grid = mat([.028,.034,.041], .55, .67);
const white = mat([.57,.61,.66], .78, 0, .24);
const dim = mat([.27,.30,.35], .74, 0, .12);
const amber = mat([.75,.245,.042], .35,.40,.72,0);
const hypothesis = mat([.34,.40,.46], .56,.30,.36,1);
const control = mat([.15,.41,.46], .50,.29,.52,4);
const seal=(stage:number,color:Vec3)=>mat(color,.32,.45,.40,stage,.35);
const gated=(m:Material,stage:number)=>({...m,stage});
export function subtract(a: Vec3,b: Vec3): Vec3 {return [a[0]-b[0],a[1]-b[1],a[2]-b[2]];}
export function cross(a: Vec3,b: Vec3): Vec3 {return [a[1]*b[2]-a[2]*b[1],a[2]*b[0]-a[0]*b[2],a[0]*b[1]-a[1]*b[0]];}
export function dot(a: Vec3,b: Vec3) {return a[0]*b[0]+a[1]*b[1]+a[2]*b[2];}
export function normalized(a: Vec3): Vec3 {const len=Math.hypot(...a);return len>1e-10?[a[0]/len,a[1]/len,a[2]/len]:[0,0,1];}
export function perspective(fov: number, aspect: number, near: number, far: number): Float32Array {
  const f=1/Math.tan(fov/2),r=1/(near-far);
  return new Float32Array([f/aspect,0,0,0, 0,f,0,0, 0,0,(far+near)*r,-1, 0,0,2*far*near*r,0]);
}
export function lookAt(eye: Vec3,target: Vec3): Float32Array {
  const z=normalized(subtract(eye,target)),x=normalized(cross([0,1,0],z)),y=cross(z,x);
  return new Float32Array([x[0],y[0],z[0],0, x[1],y[1],z[1],0, x[2],y[2],z[2],0,-dot(x,eye),-dot(y,eye),-dot(z,eye),1]);
}
export function multiply(a: Float32Array,b: Float32Array): Float32Array {
  const c=new Float32Array(16);
  for(let col=0;col<4;col++)for(let row=0;row<4;row++)for(let k=0;k<4;k++)c[col*4+row]+=a[k*4+row]*b[col*4+k];
  return c;
}

type Stroke=readonly [number,number][];
/** Small geometric line alphabet, embedded into the model itself rather
 * than a screen-space bitmap. Values use the same illustrative case data. */
const strokes:Record<string,readonly Stroke[]>={
 A:[[[0,1],[.32,0],[.64,1]],[[.13,.62],[.51,.62]]],
 B:[[[0,1],[0,0],[.46,0],[.64,.19],[.46,.48],[0,.48]],[[.46,.48],[.64,.67],[.64,.83],[.47,1],[0,1]]],
 C:[[[.64,.12],[.47,0],[.15,0],[0,.18],[0,.82],[.15,1],[.47,1],[.64,.88]]],
 D:[[[0,1],[0,0],[.41,0],[.64,.20],[.64,.80],[.41,1],[0,1]]],
 E:[[[.64,0],[0,0],[0,1],[.64,1]],[[0,.48],[.50,.48]]],
 F:[[[.64,0],[0,0],[0,1]],[[0,.48],[.50,.48]]],
 G:[[[.64,.14],[.48,0],[.15,0],[0,.18],[0,.82],[.15,1],[.64,1],[.64,.53],[.34,.53]]],
 H:[[[0,0],[0,1]],[[.64,0],[.64,1]],[[0,.49],[.64,.49]]],
 I:[[[.10,0],[.54,0]],[[.32,0],[.32,1]],[[.10,1],[.54,1]]],
 J:[[[.64,0],[.64,.81],[.48,1],[.16,1],[0,.81]]],
 K:[[[0,0],[0,1]],[[.64,0],[0,.55],[.64,1]]],
 L:[[[0,0],[0,1],[.64,1]]],
 M:[[[0,1],[0,0],[.32,.48],[.64,0],[.64,1]]],
 N:[[[0,1],[0,0],[.64,1],[.64,0]]],
 O:[[[.15,0],[.49,0],[.64,.16],[.64,.84],[.49,1],[.15,1],[0,.84],[0,.16],[.15,0]]],
 P:[[[0,1],[0,0],[.49,0],[.64,.16],[.64,.37],[.49,.53],[0,.53]]],
 Q:[[[.15,0],[.49,0],[.64,.16],[.64,.84],[.49,1],[.15,1],[0,.84],[0,.16],[.15,0]],[[.38,.71],[.68,1.07]]],
 R:[[[0,1],[0,0],[.49,0],[.64,.16],[.64,.37],[.49,.53],[0,.53]],[[.30,.53],[.64,1]]],
 S:[[[.64,.12],[.48,0],[.15,0],[0,.16],[0,.37],[.15,.49],[.49,.49],[.64,.63],[.64,.83],[.49,1],[.12,1],[0,.87]]],
 T:[[[0,0],[.64,0]],[[.32,0],[.32,1]]],
 U:[[[0,0],[0,.83],[.15,1],[.49,1],[.64,.83],[.64,0]]],
 V:[[[0,0],[.32,1],[.64,0]]],
 W:[[[0,0],[.15,1],[.32,.50],[.49,1],[.64,0]]],
 X:[[[0,0],[.64,1]],[[.64,0],[0,1]]],
 Y:[[[0,0],[.32,.50],[.64,0]],[[.32,.50],[.32,1]]],
 Z:[[[0,0],[.64,0],[0,1],[.64,1]]],
 0:[[[.15,0],[.49,0],[.64,.16],[.64,.84],[.49,1],[.15,1],[0,.84],[0,.16],[.15,0]],[[.08,.87],[.56,.13]]],
 1:[[[.15,.20],[.32,0],[.32,1]],[[.12,1],[.53,1]]],
 2:[[[0,.17],[.15,0],[.49,0],[.64,.16],[.64,.37],[0,1],[.64,1]]],
 3:[[[0,0],[.48,0],[.64,.18],[.47,.48],[.27,.48]],[[.47,.48],[.64,.66],[.64,.84],[.48,1],[0,1]]],
 4:[[[.48,1],[.48,0],[0,.66],[.64,.66]]],
 5:[[[.64,0],[0,0],[0,.47],[.49,.47],[.64,.62],[.64,.84],[.49,1],[0,1]]],
 6:[[[.59,0],[.15,0],[0,.17],[0,.84],[.15,1],[.49,1],[.64,.84],[.64,.62],[.49,.47],[0,.47]]],
 7:[[[0,0],[.64,0],[.22,1]]],
 8:[[[.15,0],[.49,0],[.64,.16],[.64,.33],[.49,.48],[.15,.48],[0,.33],[0,.16],[.15,0]],[[.15,.48],[.49,.48],[.64,.64],[.64,.84],[.49,1],[.15,1],[0,.84],[0,.64],[.15,.48]]],
 9:[[[.64,.53],[.15,.53],[0,.37],[0,.16],[.15,0],[.49,0],[.64,.16],[.64,.84],[.49,1],[.05,1]]],
 "-":[[[.08,.50],[.56,.50]]],
 "/":[[[0,1],[.64,0]]],
};
export function createInstrumentGeometry() {
  const opaque: number[]=[],translucent: number[]=[];
  const triangle=(a:Vec3,b:Vec3,c:Vec3,m:Material) => {
    const raw=cross(subtract(b,a),subtract(c,a));
    if(Math.hypot(...raw)<1e-10)return;
    const n=normalized(raw),out=m.alpha<.999?translucent:opaque;
    for(const p of [a,b,c])out.push(...p,...n,...m.color,m.rough,m.metal,m.emit,m.stage,m.alpha);
  };
  const quad=(a:Vec3,b:Vec3,c:Vec3,d:Vec3,m:Material)=>{triangle(a,b,c,m);triangle(a,c,d,m);};
  const box=(cx:number,cy:number,cz:number,hx:number,hy:number,hz:number,cut:number,m=graphite)=>{
    const b=Math.min(cut,hx*.45,hy*.45,hz*.45);
    const plane=(x:number,y:number,z:number):Vec3[]=>[
      [cx-x+b,cy+y,cz-z],[cx+x-b,cy+y,cz-z],[cx+x,cy+y,cz-z+b],[cx+x,cy+y,cz+z-b],
      [cx+x-b,cy+y,cz+z],[cx-x+b,cy+y,cz+z],[cx-x,cy+y,cz+z-b],[cx-x,cy+y,cz-z+b],
    ];
    const r=[plane(hx-b,-hy,hz-b),plane(hx,-hy+b,hz),plane(hx,hy-b,hz),plane(hx-b,hy,hz-b)];
    for(let j=0;j<3;j++)for(let i=0;i<8;i++)quad(r[j][i],r[j+1][i],r[j+1][(i+1)%8],r[j][(i+1)%8],j===1?m:{...m,rough:m.rough*.80});
    for(let i=1;i<7;i++){triangle(r[0][0],r[0][i],r[0][i+1],m);triangle(r[3][0],r[3][i+1],r[3][i],m);}
  };
  const line=(a:readonly[number,number],b:readonly[number,number],h:number,w:number,m:Material)=>{
    const dx=b[0]-a[0],dz=b[1]-a[1],len=Math.hypot(dx,dz);
    if(len<1e-10)return;
    const x=-dz*w/(2*len),z=dx*w/(2*len);
    quad([a[0]+x,h,a[1]+z],[b[0]+x,h,b[1]+z],[b[0]-x,h,b[1]-z],[a[0]-x,h,a[1]-z],m);
  };
  const print=(text:string,cx:number,z:number,h:number,size:number,m:Material)=>{
    const start=cx-size*(text.length*.84-.20)/2;
    [...text].forEach((letter,i)=>{
      for(const path of strokes[letter]??[]){
        for(let k=1;k<path.length;k++){
          const pos=(point:readonly[number,number]):[number,number]=>[start+size*(i*.84+point[0]),z+size*point[1]];
          line(pos(path[k-1]),pos(path[k]),h,size*.135,m);
        }
      }
    });
  };

  // Sculpted receiver plate: satin machined rim, heavy dark plinth,
  // inset work surface, and physically engraved routing grid.
  box(0,-.61,0,2.44,.17,1.96,.09,recess);
  box(0,-.41,0,2.40,.045,1.92,.018,titanium);
  box(0,-.34,0,2.35,.055,1.87,.02,graphite);
  box(0,-.268,0,2.27,.025,1.80,.012,deck);
  for(let i=-10;i<=10;i++)line([i*.22,-1.78],[i*.22,1.78],-.241,.003,grid);
  for(let i=-8;i<=8;i++)line([-2.25,i*.22],[2.25,i*.22],-.240,.003,grid);
  for(const x of [-2.28,2.28])for(const z of [-1.81,1.81]){
    box(x,-.219,z,.038,.012,.038,.006,titanium);
    box(x,-.205,z,.027,.003,.004,.001,recess);
  }

  // Four discrete architectural modules. The shared-host module is
  // engraved POSSIBLE CAUSE; it is not promoted to an established cause.
  const module=(cx:number,cz:number,kind:string,title:string,value:string,stage:number,tint:Vec3)=>{
    box(cx,-.205,cz,.95,.045,.57,.02,recess);
    box(cx,-.025,cz,.89,.16,.53,.06,graphite);
    box(cx,.175,cz,.91,.043,.55,.018,titanium);
    box(cx,.245,cz,.85,.035,.49,.015,deck);
    box(cx,.284,cz,.82,.009,.465,.004,recess);
    // Fine illuminated optic on the front corner, not a status light
    // fed by real telemetry. Selected probe controls its emphasis.
    box(cx,.300,cz-.42,.68,.011,.014,.006,mat(tint,.32,.38,.42,stage));
    box(cx,.315,cz-.42,.73,.009,.035,.004,seal(stage,tint));
    print(kind,cx,cz-.296,.303,.083,dim);
    print(title,cx,cz-.13,.303,.142,white);
    print(value,cx,cz+.160,.303,.106,dim);
    for(const x of [cx-.78,cx+.78])for(let k=0;k<3;k++)
      box(x,-.003,cz-.11+k*.13,.017,.043,.041,.006,recess);
  };
  module(-1.18,-1.00,"OBSERVED","CHECKOUT","35 MS WORK",0,[.73,.25,.045]);
  module(1.18,-1.00,"OBSERVED","INVENTORY","480 MS WAIT",0,[.73,.25,.045]);
  module(1.18,1.00,"POSSIBLE CAUSE","SHARED HOST","",1,[.34,.40,.46]);
  print("UNTESTED",1.18,1.16,.303,.106,gated(dim,-2));
  print("CPU BELOW LIMIT",1.18,1.16,.303,.093,gated(white,3));
  module(-1.18,1.00,"CONTROL","BYPASS","",2,[.15,.41,.46]);
  print("NOT COMPARED",-1.18,1.16,.303,.096,gated(dim,-3));
  print("42 MS BYPASS",-1.18,1.16,.303,.106,gated(white,4));

  // Solid observed checkout-to-inventory timing path. One arrow denotes
  // the direction of the request, not an inferred root-cause relationship.
  box(0,-.083,-1.00,.285,.045,.095,.025,recess);
  line([-.29,-1.00],[.18,-1.00],-.032,.052,amber);
  triangle([.29,-.03,-1.00],[.15,-.03,-1.095],[.15,-.03,-.905],amber);
  // Shared-host connection is physically discontinuous in every view.
  // Pulsing/emphasis cannot fill the gaps or turn it into a proven edge.
  for(let i=0;i<5;i++){
    const z=-.39+i*.182;
    box(1.18,-.114,z,.048,.033,.052,.014,recess);
    line([1.18,z-.042],[1.18,z+.042],-.078,.046,hypothesis);
  }
  // The control observation is separate from the original request. The
  // route remains a recessed, unlit channel before the comparison.
  box(-1.18,-.103,0,.081,.039,.46,.021,recess);
  line([-1.18,-.45],[-1.18,.31],-.058,.043,control);
  triangle([-1.18,-.056,.46],[-1.09,-.056,.30],[-1.27,-.056,.30],control);

  print("ILLUSTRATIVE",0,1.66,-.238,.078,dim);
  return {opaque:new Float32Array(opaque),translucent:new Float32Array(translucent)};
}
