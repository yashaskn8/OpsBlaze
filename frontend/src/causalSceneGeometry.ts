/** Deterministic native WebGL geometry for the illustrative optical causal
 * instrument. Coordinates are modelled in 3D; there are no image textures.
 * The three optical stages are explanatory, not operational measurements. */
export type Vec3 = readonly [number, number, number];
export type Material = { color: Vec3; rough: number; metal: number; emit: number; stage: number; alpha: number };
export const stride = 14;
const mat = (color: Vec3, rough = .48, metal = .76, emit = 0, stage = -1, alpha = 1): Material =>
  ({color, rough, metal, emit, stage, alpha});
const graphite = mat([.018,.018,.017], .42, .83);
const titanium = mat([.031,.032,.031], .32, .95);
const bevel = mat([.061,.058,.055], .29, .97);
const recess = mat([.006,.006,.006], .55, .78);
const copper = mat([.08,.038,.017], .31, .92);
const emitter = (stage: number, strength = 1, alpha = 1) => mat([.045,.019,.005], .27, .48, strength, stage, alpha);
const glass = mat([.15,.094,.048], .21,.04,0,-1,.18);
const TAU = Math.PI * 2;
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
type Ring={r:number; z:number; square?:number};
export function createInstrumentGeometry() {
  const opaque: number[]=[],translucent: number[]=[];
  const triangle=(a:Vec3,b:Vec3,c:Vec3,m:Material,ns?:[Vec3,Vec3,Vec3]) => {
    const raw=cross(subtract(b,a),subtract(c,a));
    if(Math.hypot(...raw)<1e-10)return;
    const n=normalized(raw),out=m.alpha<.999?translucent:opaque;
    [a,b,c].forEach((p,i)=>out.push(...p,...(ns?.[i]??n),...m.color,m.rough,m.metal,m.emit,m.stage,m.alpha));
  };
  const quad=(a:Vec3,b:Vec3,c:Vec3,d:Vec3,m:Material)=>{triangle(a,b,c,m);triangle(a,c,d,m);};
  const revolver=(sections:Ring[], materials:Material[], cx=0,cy=0,count=80) => {
    const point=(r:Ring,i:number):Vec3=>{
      const theta=TAU*i/count,a=Math.cos(theta),b=Math.sin(theta);
      const rad=r.square!==undefined?Math.min(r.r/Math.max(Math.abs(a),Math.abs(b)),(2*r.r-r.square)/(Math.abs(a)+Math.abs(b))):r.r;
      return [cx+a*rad,cy+b*rad,r.z];
    };
    for(let j=0;j<sections.length-1;j++){
      for(let i=0;i<count;i++){
        const r=sections[j],next=sections[j+1],a=point(r,i),b=point(r,i+1),c=point(next,i+1),d=point(next,i),m=materials[j%materials.length];
        if(r.square===undefined&&next.square===undefined){
          const dz=next.z-r.z,dr=next.r-r.r;
          const smooth=(k:number)=>normalized([Math.cos(TAU*k/count)*dz,Math.sin(TAU*k/count)*dz,-dr]);
          const n=smooth(i),nn=smooth(i+1);
          triangle(a,b,c,m,[n,nn,nn]);triangle(a,c,d,m,[n,nn,n]);
        }else quad(a,b,c,d,m);
      }
    }
  };
  const box=(cx:number,cy:number,cz:number,hx:number,hy:number,hz:number,cut:number,m=graphite)=>{
    const b=Math.min(cut,hx*.48,hy*.48,hz*.48);
    const plane=(x:number,y:number,z:number,c:number):Vec3[]=>[
      [cx-x+c,cy-y,cz+z],[cx+x-c,cy-y,cz+z],
      [cx+x,cy-y+c,cz+z],[cx+x,cy+y-c,cz+z],
      [cx+x-c,cy+y,cz+z],[cx-x+c,cy+y,cz+z],
      [cx-x,cy+y-c,cz+z],[cx-x,cy-y+c,cz+z],
    ];
    const r=[plane(hx-b,hy-b,-hz,b),plane(hx,hy,-hz+b,b),plane(hx,hy,hz-b,b),plane(hx-b,hy-b,hz,b)];
    for(let j=0;j<3;j++)for(let i=0;i<8;i++)quad(r[j][i],r[j][(i+1)%8],r[j+1][(i+1)%8],r[j+1][i],j===1?m:{...m,rough:m.rough*.83});
    for(let i=1;i<7;i++){triangle(r[0][0],r[0][i+1],r[0][i],m);triangle(r[3][0],r[3][i],r[3][i+1],m);}
  };
  const square=(r:number,z:number,square=.24):Ring=>({r,z,square});
  const circ=(r:number,z:number):Ring=>({r,z});
  const frame=(back:number,front:number,inner:number,half:number) => revolver([
    square(half-.07,back),square(half,back+.07),square(half,front-.055),square(half-.055,front),
    circ(inner+.065,front),circ(inner,front-.065),circ(inner,back+.045),circ(inner+.05,back),square(half-.07,back),
  ],[bevel,graphite,bevel,titanium,bevel,recess,graphite,recess]);

  // Weighted base plate and mechanical feet establish scale and grounding.
  box(0,-1.58,-.03,1.61,.12,1.88,.055,recess);
  box(0,-1.415,-.03,1.48,.075,1.72,.026,graphite);
  for(const x of [-1.15,1.15])for(const z of [-1.17,1.17])box(x,-1.30,z,.23,.105,.23,.035,titanium);

  // Satin longitudinal frame and thermal/routing fins; cutaway channels
  // allow the three nested stage rings to remain visually distinct.
  for(const x of [-1.1,1.1])for(const y of [-1.10,1.10])box(x,y,-.12,.15,.15,1.41,.04,graphite);
  for(let i=0;i<7;i++){
    const coord=-.93+i*.31;
    box(coord,1.20,-.10,.065,.14,1.37,.024,titanium);
    box(1.20,coord,-.10,.135,.065,1.37,.024,graphite);
    box(-1.20,coord,-.10,.135,.065,1.37,.024,graphite);
  }
  for(let i=0;i<5;i++)box(-.82+i*.41,-1.19,-.09,.095,.085,1.40,.025,graphite);

  // Rear enclosure, dark terminal cavity and mounting flanges.
  frame(-1.77,-1.47,.69,1.37);
  box(0,0,-1.81,.57,.57,.05,.045,recess);
  // Front precision plate with chamfered steel facets.
  frame(1.25,1.64,1.005,1.36);
  // A dark internal bore encloses the optics; adjacent routing fins
  // never show through the lens like empty toy bars.
  revolver([circ(.99,1.25),circ(.99,-1.50)],[recess],0,0,96);
  const opticalBlack=mat([.008,.010,.011],.17,.52);
  revolver([circ(.67,-1.51),circ(.62,-1.31),circ(.44,-1.375),circ(.25,-1.40),circ(.001,-1.412)],
    [recess,opticalBlack,opticalBlack,opticalBlack],0,0,96);
  // Nested retaining rings, machined grooves, specular bronze edge.
  revolver([circ(.999,1.54),circ(.985,1.57),circ(.954,1.57),circ(.941,1.53),circ(.94,1.51),circ(.97,1.51)],[copper,bevel,titanium,recess,graphite]);
  revolver([circ(.95,1.50),circ(.925,1.52),circ(.895,1.52),circ(.875,1.48),circ(.882,1.44),circ(.924,1.44)],[recess,copper,titanium,graphite,recess]);

  // Four captive mounting screws; slot is geometric and not a texture.
  for(const x of [-1.10,1.10])for(const y of [-1.10,1.10]){
    revolver([circ(.112,1.625),circ(.108,1.65),circ(.082,1.68),circ(.066,1.694),circ(.002,1.694)],[recess,titanium,bevel,titanium],x,y,32);
    box(x,y,1.697,.037,.008,.005,.002,recess);
    for(const z of [-1.55,1.33])box(x,y,z,.075,.075,.025,.012,recess);
  }

  // Work backwards so transparent optics are drawn back-to-front for
  // the bounded camera orbit. Each stage has an actual 3-D emissive collar.
  const stages=[{z:1.13,r:.875},{z:.12,r:.782},{z:-.91,r:.682}];
  for(let i=2;i>=0;i--){
    const {z,r}=stages[i];
    revolver([circ(r+.075,z-.15),circ(r+.10,z-.12),circ(r+.10,z+.05),circ(r+.066,z+.13),
      circ(r-.013,z+.13),circ(r-.04,z+.075),circ(r-.04,z-.11),circ(r+.075,z-.15)],
      [graphite,titanium,bevel,graphite,copper,recess,titanium]);
    revolver([circ(r-.01,z+.137),circ(r-.021,z+.142),circ(r-.040,z+.142),circ(r-.058,z+.132)],
      [copper,emitter(i,.84),copper],0,0,80);
    revolver([circ(r-.045,z+.142),circ(r-.105,z+.142)],[emitter(i,.7,.13)],0,0,80);
    const l=r-.065;
    // Convex shallow optical surface; glass has transparent Fresnel response.
    revolver([circ(l,z+.01),circ(l*.75,z+.072),circ(l*.45,z+.111),circ(l*.20,z+.135),circ(.001,z+.142)],
      [glass,glass,glass,glass],0,0,70);
    // Small material-groove detail, fixed to the bezel, not data marks.
    for(let k=0;k<24;k++){
      const a=k*TAU/24,rr=r+.045;
      box(Math.cos(a)*rr,Math.sin(a)*rr,z+.132,.010,.010,.005,.002,k%6===0?titanium:recess);
    }
  }
  // Axial light path inside the bore. Three real mesh segments glow in
  // sequence according to the selected explanatory stage.
  for(let i=2;i>=0;i--){
    const z1=1.37-i*1.01,z0=z1-1.02;
    revolver([circ(.017,z0),circ(.017,z1)],[emitter(i,1.18)],0,0,16);
    revolver([circ(.044,z0),circ(.044,z1)],[emitter(i,.8,.13)],0,0,20);
  }
  // Discrete fixed contact strip near base, grounded instrument rather
  // than particles or a pretend visualization.
  box(1.28,-1.29,.30,.12,.018,1.20,.008,copper);
  return {opaque:new Float32Array(opaque),translucent:new Float32Array(translucent)};
}
