import { createInstrumentGeometry, lookAt, multiply, perspective, stride, type Vec3 } from "./causalSceneGeometry";

const vertex = `
attribute vec3 aPosition;
attribute vec3 aNormal;
attribute vec3 aColor;
attribute vec4 aMaterial;
attribute float aAlpha;
uniform mat4 uPV;
varying vec3 vPosition;
varying vec3 vNormal;
varying vec3 vColor;
varying vec4 vMaterial;
varying float vAlpha;
void main() {
  vPosition=aPosition; vNormal=aNormal; vColor=aColor;
  vMaterial=aMaterial; vAlpha=aAlpha;
  gl_Position=uPV*vec4(aPosition,1.);
}`;
const fragment = `
precision mediump float;
varying vec3 vPosition;
varying vec3 vNormal;
varying vec3 vColor;
varying vec4 vMaterial;
varying float vAlpha;
uniform vec3 uEye;
uniform float uStage;
uniform float uPhase;
void main(){
  vec3 N=normalize(vNormal);
  vec3 V=normalize(uEye-vPosition);
  // Nearby broad studio softboxes and analytic brushed-metal reflections.
  // No texture fetches, ray tracing, or screen-space effect passes.
  vec3 key=normalize(vec3(-3.5,5.3,5.0)-vPosition);
  vec3 rim=normalize(vec3(5.4,3.0,-3.3)-vPosition);
  vec3 H=normalize(key+V);
  vec3 R=reflect(-V,N);
  float ndv=max(dot(N,V),.025);
  float rough=vMaterial.x;
  float metal=vMaterial.y;
  float f=pow(1.-ndv,5.);
  float light=max(dot(N,key),0.);
  float side=max(dot(N,rim),0.);
  float nH=max(dot(N,H),0.);
  float a=rough*rough;
  float a2=a*a;
  float d=a2/(3.14159*pow(nH*nH*(a2-1.)+1.,2.)+.001);
  float k=pow(rough+1.,2.)*.125;
  float g=ndv/(ndv*(1.-k)+k)*light/(light*(1.-k)+k+.001);
  vec3 F0=mix(vec3(.04),clamp(vColor*2.2+vec3(.075),vec3(.08),vec3(.65)),metal);
  vec3 fresnel=F0+(vec3(1.)-F0)*pow(1.-max(dot(V,H),0.),5.);
  vec3 spec=d*g*fresnel/max(4.*ndv*max(light,.02),.03);
  vec3 white=vec3(.75,.79,.84);
  vec3 warm=vec3(1.,.43,.13);
  float stripA=exp(-pow((R.x+.52)*3.1,2.)-pow((R.y+.36)*3.8,2.))*smoothstep(.18,.66,R.z);
  float stripB=pow(max(dot(R,normalize(vec3(.92,.31,-.24))),0.),mix(46.,9.,rough));
  float stripC=smoothstep(.48,.92,R.y);
  float brush=1.+.024*sin(vPosition.z*173.+vPosition.x*21.)*sin(vPosition.y*233.+vPosition.z*13.);
  float ao=mix(.58,1.,smoothstep(-.70,.25,vPosition.y));
  vec3 color=vColor*(.13+1.34*light+.18*side)*brush*ao;
  color+=spec*light*1.9*ao;
  color+=white*(.34*stripA+.16*stripC)*F0*ao;
  color+=warm*(.55*stripB+.055*side)*F0*ao;
  color+=mix(white,warm,.32)*f*.043*metal*ao;
  // Material stage is source-controlled. Revealing a new observation
  // never changes hypothetical route geometry into a confirmed edge.
  float materialStage=floor(vMaterial.w+.5);
  if(materialStage>2.5 && uStage<materialStage-2.) discard;
  if(materialStage< -1.5 && uStage>=-materialStage-1.) discard;
  float selected=1.-step(.49,abs(materialStage-uStage));
  float pulse=.90+.10*sin(uPhase);
  float energy=vMaterial.z*(.28+selected*.92*pulse);
  color+=vColor*energy;
  float alpha=vAlpha;
  if(vAlpha<.999) {
    alpha*=.28+selected*.72;
    color+=white*.045*f+white*stripA*.10;
  }
  color=clamp((color*(2.51*color+.03))/(color*(2.43*color+.59)+.14),0.,1.);
  color=pow(max(color,vec3(0.)),vec3(.455));
  gl_FragColor=vec4(color,alpha);
}`;

export type CausalRenderer={draw:(step:number,angle:number,phase:number,width:number,height:number)=>number;dispose:()=>void;triangles:number;limited:boolean;software:boolean};
/** Hardware is preferred. Bounded software rendering is allowed only by
 * the explicitly mounted, consent-based 3D exploration component. */
export function createCausalRenderer(canvas:HTMLCanvasElement, allowSoftware=false):CausalRenderer|null {
  const gl=canvas.getContext("webgl",{
    alpha:true,antialias:true,depth:true,stencil:false,premultipliedAlpha:false,
    powerPreference:"high-performance",failIfMajorPerformanceCaveat:!allowSoftware,
    preserveDrawingBuffer:false,
  });
  if(!gl)return null;
  const debug=gl.getExtension("WEBGL_debug_renderer_info");
  const reported=debug?String(gl.getParameter(debug.UNMASKED_RENDERER_WEBGL)):"";
  const software=/swiftshader|llvmpipe|softpipe|software/i.test(reported);
  const limited=software||!reported;
  if(!allowSoftware&&limited){gl.getExtension("WEBGL_lose_context")?.loseContext();return null;}
  let vs:WebGLShader|null=null,fs:WebGLShader|null=null,program:WebGLProgram|null=null;
  let solid:WebGLBuffer|null=null,glass:WebGLBuffer|null=null;
  let disposed=false;
  const dispose=()=>{if(disposed)return;disposed=true;if(solid)gl.deleteBuffer(solid);if(glass)gl.deleteBuffer(glass);if(program)gl.deleteProgram(program);if(vs)gl.deleteShader(vs);if(fs)gl.deleteShader(fs);if(!gl.isContextLost())gl.getExtension("WEBGL_lose_context")?.loseContext();};
  const shader=(type:number,source:string)=>{
    const s=gl.createShader(type);if(!s)throw new Error("Shader creation failed");
    gl.shaderSource(s,source);gl.compileShader(s);
    if(!gl.getShaderParameter(s,gl.COMPILE_STATUS)){gl.deleteShader(s);throw new Error("Shader compilation failed");}
    return s;
  };
  try{
    vs=shader(gl.VERTEX_SHADER,vertex);fs=shader(gl.FRAGMENT_SHADER,fragment);
    program=gl.createProgram();if(!program)throw new Error("Link creation failed");
    gl.attachShader(program,vs);gl.attachShader(program,fs);gl.linkProgram(program);
    if(!gl.getProgramParameter(program,gl.LINK_STATUS))throw new Error("Shader linking failed");
    gl.useProgram(program);
    const geometry=createInstrumentGeometry();
    const buffer=(data:Float32Array)=>{
      const b=gl.createBuffer();if(!b)throw new Error("Buffer unavailable");
      gl.bindBuffer(gl.ARRAY_BUFFER,b);gl.bufferData(gl.ARRAY_BUFFER,data,gl.STATIC_DRAW);return b;
    };
    solid=buffer(geometry.opaque);glass=buffer(geometry.translucent);
    const uniforms={pv:gl.getUniformLocation(program,"uPV"),eye:gl.getUniformLocation(program,"uEye"),stage:gl.getUniformLocation(program,"uStage"),phase:gl.getUniformLocation(program,"uPhase")};
    const attrs=[["aPosition",3,0],["aNormal",3,3],["aColor",3,6],["aMaterial",4,9],["aAlpha",1,13]] as const;
    const pointers=attrs.map(([name,size,off])=>({index:gl.getAttribLocation(program!,name),size,off}));
    const bind=(b:WebGLBuffer)=>{gl.bindBuffer(gl.ARRAY_BUFFER,b);for(const a of pointers)if(a.index>=0){gl.enableVertexAttribArray(a.index);gl.vertexAttribPointer(a.index,a.size,gl.FLOAT,false,stride*4,a.off*4);}};
    const solidCount=geometry.opaque.length/stride,glassCount=geometry.translucent.length/stride;
    let firstDraw=true;
    const draw=(step:number,angle:number,phase:number,width:number,height:number)=>{
      const start=performance.now();
      if(gl.isContextLost())throw new Error("WebGL context lost");
      const w=Math.max(1,width|0),h=Math.max(1,height|0);
      if(canvas.width!==w||canvas.height!==h){canvas.width=w;canvas.height=h;}
      gl.viewport(0,0,w,h);gl.clearColor(0,0,0,0);gl.clearDepth(1);
      gl.enable(gl.DEPTH_TEST);gl.depthFunc(gl.LEQUAL);gl.depthMask(true);gl.disable(gl.BLEND);
      gl.clear(gl.COLOR_BUFFER_BIT|gl.DEPTH_BUFFER_BIT);
      const aspect=w/h,yaw=(12+Math.max(-24,Math.min(24,angle)))*Math.PI/180;
      const fit=Math.max(1,1.16/aspect),distance=7.45*fit;
      const eye:Vec3=[Math.sin(yaw)*distance,6.8*fit,Math.cos(yaw)*distance];
      const vp=multiply(perspective(34*Math.PI/180,aspect,.10,40),lookAt(eye,[0,-.44,0]));
      gl.useProgram(program);gl.uniformMatrix4fv(uniforms.pv,false,vp);gl.uniform3f(uniforms.eye,...eye);
      gl.uniform1f(uniforms.stage,Math.max(0,Math.min(2,step|0)));gl.uniform1f(uniforms.phase,phase);
      bind(solid!);gl.drawArrays(gl.TRIANGLES,0,solidCount);
      // Small non-overlapping optic accents only. Depth testing preserves
      // the intended opaque occlusion throughout the bounded orbit.
      gl.enable(gl.BLEND);gl.blendFunc(gl.SRC_ALPHA,gl.ONE_MINUS_SRC_ALPHA);gl.depthMask(false);
      bind(glass!);gl.drawArrays(gl.TRIANGLES,0,glassCount);gl.depthMask(true);gl.disable(gl.BLEND);
      if(firstDraw){firstDraw=false;if(gl.getError()!==gl.NO_ERROR)throw new Error("Initial WebGL draw failed");}
      if(limited)gl.finish(); // bounded software path: never flood the command queue
      return performance.now()-start;
    };
    if(gl.getError()!==gl.NO_ERROR)throw new Error("WebGL setup failed");
    return {draw,dispose,triangles:(solidCount+glassCount)/3,limited,software};
  }catch{dispose();return null;}
}
