import { useEffect, useId, useRef, useState } from 'react';

const fragmentBody = `
precision highp float;
uniform vec2 uResolution;
uniform vec2 uPointer;
uniform vec2 uOrbit;
uniform float uTime;
mat2 rot(float a) { float s=sin(a), c=cos(a); return mat2(c,-s,s,c); }

// Two polished, independently inclined loops. Geometry and lighting are original.
float scene(vec3 p) {
  p.xz = rot(uOrbit.x) * p.xz;
  p.yz = rot(uOrbit.y) * p.yz;
  p.xy = rot(-0.48 + uPointer.x * 0.16) * p.xy;
  p.xz = rot(0.32 + 0.22 * sin(uTime * 0.19) + uPointer.x * 0.24) * p.xz;
  p.yz = rot(0.30 + uPointer.y * 0.18) * p.yz;
  vec3 q = p;
  q.xz = rot(0.48 * sin(q.y * 1.45 + uTime * 0.24)) * q.xz;
  q.y *= 1.12;
  float ring = length(vec2(length(q.xy) - 0.94, q.z)) - 0.235;
  vec3 r = p;
  r.xz = rot(0.83 + 0.13 * sin(uTime * 0.16)) * r.xz;
  r.yz = rot(-0.46) * r.yz;
  float orbit = length(vec2(length(r.xy) - 1.33, r.z)) - 0.046;
  return min(ring, orbit);
}
vec3 normalAt(vec3 p) {
  vec2 e=vec2(0.0018,0.0);
  return normalize(vec3(scene(p+e.xyy)-scene(p-e.xyy),scene(p+e.yxy)-scene(p-e.yxy),scene(p+e.yyx)-scene(p-e.yyx)));
}
vec3 studio(vec3 r) {
  vec3 c=mix(vec3(0.016,0.02,0.03),vec3(0.13,0.16,0.20),smoothstep(-0.6,0.9,r.y));
  // Broad overhead softbox and narrow vertical cards make silver read as metal.
  float roof=pow(max(dot(r,normalize(vec3(-0.35,0.85,0.55))),0.0),9.0);
  float ribbon=exp(-pow((r.x+0.50)*9.0,2.0))*smoothstep(-0.6,0.3,r.y)*smoothstep(-0.4,0.25,r.z);
  float side=pow(max(dot(r,normalize(vec3(0.95,0.18,0.45))),0.0),24.0);
  float under=pow(max(dot(r,normalize(vec3(-0.30,-0.90,0.18))),0.0),18.0);
  float edgeStrip=exp(-pow((r.x-0.12)*23.0,2.0))*smoothstep(-0.15,0.45,r.z);
  c+=vec3(3.7,3.85,4.0)*roof+vec3(3.1)*ribbon+vec3(1.8,2.0,2.2)*edgeStrip;
  c+=vec3(0.12,1.65,2.15)*side+vec3(0.12,0.38,0.48)*under;
  return c;
}
void main() {
  vec2 uv=(2.0*gl_FragCoord.xy-uResolution)/uResolution.y;
  vec3 ro=vec3(0.0,0.0,4.65);
  vec3 rd=normalize(vec3(uv, -3.0));
  float t=0.0;
  bool hit=false;
  for(int i=0;i<84;i++) {
    float d=scene(ro+rd*t);
    if(d<0.0018) {hit=true;break;}
    t+=d*0.82;
    if(t>8.0) break;
  }
  vec3 color=vec3(0.0);
  float alpha=0.0;
  if(hit) {
    vec3 p=ro+rd*t;
    vec3 n=normalAt(p);
    vec3 reflected=reflect(rd,n);
    float facing=max(dot(n,-rd),0.0);
    float fresnel=pow(1.0-facing,3.0);
    float ao=clamp(scene(p+n*0.16)/0.16,0.40,1.0);
    float key=max(dot(n,normalize(vec3(-0.6,0.9,1.1))),0.0);
    color=studio(reflected)*(0.72+0.28*fresnel)*ao;
    color+=vec3(0.14,0.16,0.19)*key;
    color+=vec3(0.15,0.30,0.42)*pow(1.0-facing,5.0)*0.28;
    color=color/(color+vec3(0.42));
    color=pow(color,vec3(0.88));
    alpha=1.0;
  }
  OUTPUT=vec4(color,alpha);
}
`;

/** Local, bounded GPU ornament; no model, network request, or application data. */
export default function PrismScene({ paused = false }: { paused?: boolean }) {
  const rootRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const pausedRef = useRef(paused);
  const wakeRef = useRef<(() => void) | null>(null);
  const [ready, setReady] = useState(false);
  const [dragging, setDragging] = useState(false);
  const uid = useId().replace(/:/g, '');

  useEffect(() => {
    pausedRef.current = paused;
    wakeRef.current?.();
  }, [paused]);

  useEffect(() => {
    const canvas = canvasRef.current;
    const root = rootRef.current;
    if (!canvas || !root) return;
    let gl: WebGLRenderingContext | WebGL2RenderingContext | null = null;
    let program: WebGLProgram | null = null;
    let buffer: WebGLBuffer | null = null;
    const shaders: WebGLShader[] = [];
    let frame = 0;
    let disposed = false;
    let lost = false;
    let visible = true;
    let last = 0;
    let clock = 0;
    let pointer = [0, 0];
    const orbit = [0, 0];
    let dragPointer: number | null = null;
    let dragX = 0;
    let dragY = 0;
    let previousUserSelect = '';
    let observer: IntersectionObserver | undefined;
    let resizeObserver: ResizeObserver | undefined;
    let draw: ((now: number) => void) | undefined;

    const endDrag = () => {
      if (dragPointer === null) return;
      const pointerId = dragPointer;
      dragPointer = null;
      root.style.userSelect = previousUserSelect;
      if (!disposed) setDragging(false);
      try {
        if (root.hasPointerCapture(pointerId)) root.releasePointerCapture(pointerId);
      } catch { /* The browser may already have released a cancelled pointer. */ }
    };
    const canInteract = () => !disposed && !lost && !pausedRef.current
      && visible && !document.hidden && Boolean(draw);
    const release = () => {
      endDrag();
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      if (gl) {
        if (buffer) gl.deleteBuffer(buffer);
        if (program) gl.deleteProgram(program);
        for (const shader of shaders) gl.deleteShader(shader);
      }
    };
    const wake = () => {
      if (!canInteract()) endDrag();
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      last = 0;
      if (!disposed && !lost && visible && !document.hidden && draw) frame = requestAnimationFrame(draw);
    };
    const onPointer = (event: PointerEvent) => {
      if (!canInteract() || event.pointerType === 'touch') return;
      const bounds = root.getBoundingClientRect();
      if (dragPointer === event.pointerId) {
        if (!(event.buttons & 1)) endDrag();
        else {
          const sensitivity = Math.PI / Math.max(Math.min(bounds.width, bounds.height), 160);
          orbit[0] = (orbit[0] + (event.clientX - dragX) * sensitivity) % (Math.PI * 2);
          orbit[1] = Math.max(-1.1, Math.min(1.1, orbit[1] + (event.clientY - dragY) * sensitivity));
          dragX = event.clientX;
          dragY = event.clientY;
        }
      }
      pointer = [Math.max(-1, Math.min(1, ((event.clientX - bounds.left) / Math.max(bounds.width, 1) - 0.5) * 2)),
        Math.max(-1, Math.min(1, -((event.clientY - bounds.top) / Math.max(bounds.height, 1) - 0.5) * 2))];
    };
    const onPointerDown = (event: PointerEvent) => {
      if (!canInteract() || event.pointerType !== 'mouse' || !event.isPrimary || event.button !== 0
        || dragPointer !== null) return;
      try { root.setPointerCapture(event.pointerId); } catch { return; }
      event.preventDefault();
      dragPointer = event.pointerId;
      dragX = event.clientX;
      dragY = event.clientY;
      previousUserSelect = root.style.userSelect;
      root.style.userSelect = 'none';
      setDragging(true);
    };
    const onPointerEnd = (event: PointerEvent) => {
      if (event.pointerId === dragPointer) endDrag();
    };
    const onReset = (event: MouseEvent) => {
      if (!canInteract() || event.button !== 0) return;
      endDrag();
      orbit[0] = 0;
      orbit[1] = 0;
    };
    const onSelect = (event: Event) => {
      if (dragPointer !== null) event.preventDefault();
    };
    const onLeave = () => { pointer = [0, 0]; };
    const onLost = (event: Event) => {
      event.preventDefault();
      lost = true;
      endDrag();
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
      setReady(false);
    };

    try {
      const options = { alpha: true, antialias: false, powerPreference: 'low-power' as const, premultipliedAlpha: false };
      gl = (canvas.getContext('webgl2', options) || canvas.getContext('webgl', options)) as WebGL2RenderingContext | WebGLRenderingContext | null;
      if (!gl) return;
      const isTwo = typeof WebGL2RenderingContext !== 'undefined' && gl instanceof WebGL2RenderingContext;
      const compile = (type: number, source: string) => {
        const shader = gl!.createShader(type);
        if (!shader) throw new Error('No shader');
        shaders.push(shader);
        gl!.shaderSource(shader, source);
        gl!.compileShader(shader);
        if (!gl!.getShaderParameter(shader, gl!.COMPILE_STATUS)) throw new Error('Shader unavailable');
        return shader;
      };
      const vert = compile(gl.VERTEX_SHADER, isTwo
        ? '#version 300 es\nin vec2 aPosition;void main(){gl_Position=vec4(aPosition,0.,1.);}'
        : 'attribute vec2 aPosition;void main(){gl_Position=vec4(aPosition,0.,1.);}');
      const frag = compile(gl.FRAGMENT_SHADER, isTwo
        ? '#version 300 es\n' + fragmentBody.replace('precision highp float;', 'precision highp float;\nout vec4 fragColor;').replace('OUTPUT=', 'fragColor=')
        : fragmentBody.replace('OUTPUT=', 'gl_FragColor='));
      program = gl.createProgram();
      if (!program) throw new Error('No program');
      gl.attachShader(program, vert);
      gl.attachShader(program, frag);
      gl.linkProgram(program);
      if (!gl.getProgramParameter(program, gl.LINK_STATUS)) throw new Error('No GPU program');
      gl.useProgram(program);
      buffer = gl.createBuffer();
      if (!buffer) throw new Error('No buffer');
      gl.bindBuffer(gl.ARRAY_BUFFER, buffer);
      gl.bufferData(gl.ARRAY_BUFFER, new Float32Array([-1, -1, 3, -1, -1, 3]), gl.STATIC_DRAW);
      const position = gl.getAttribLocation(program, 'aPosition');
      gl.enableVertexAttribArray(position);
      gl.vertexAttribPointer(position, 2, gl.FLOAT, false, 0, 0);
      const resolution = gl.getUniformLocation(program, 'uResolution');
      const time = gl.getUniformLocation(program, 'uTime');
      const mouse = gl.getUniformLocation(program, 'uPointer');
      const rotation = gl.getUniformLocation(program, 'uOrbit');
      let smoothPointer = [0, 0];
      let firstFrame = true;
      const resize = () => {
        const bounds = root.getBoundingClientRect();
        const scale = Math.min(window.devicePixelRatio || 1, 1.3, 600 / Math.max(bounds.width, 1), 340 / Math.max(bounds.height, 1));
        canvas.width = Math.max(1, Math.round(bounds.width * scale));
        canvas.height = Math.max(1, Math.round(bounds.height * scale));
        wake();
      };
      draw = (now) => {
        frame = 0;
        if (disposed || lost || !visible || document.hidden) return;
        const running = !pausedRef.current;
        if (last && now - last < 1000 / 30) {
          if (running) frame = requestAnimationFrame(draw!);
          return;
        }
        if (running && last) clock += Math.min((now - last) / 1000, 0.1);
        last = now;
        smoothPointer = smoothPointer.map((value, index) => value + (pointer[index] - value) * 0.08);
        gl!.viewport(0, 0, canvas.width, canvas.height);
        gl!.uniform2f(resolution, canvas.width, canvas.height);
        gl!.uniform1f(time, clock);
        gl!.uniform2f(mouse, smoothPointer[0], smoothPointer[1]);
        gl!.uniform2f(rotation, orbit[0], orbit[1]);
        gl!.drawArrays(gl!.TRIANGLES, 0, 3);
        if (firstFrame) { setReady(true); firstFrame = false; }
        if (running) frame = requestAnimationFrame(draw!);
      };
      wakeRef.current = wake;
      root.addEventListener('pointermove', onPointer, { passive: true });
      root.addEventListener('pointerdown', onPointerDown);
      root.addEventListener('pointerup', onPointerEnd);
      root.addEventListener('pointercancel', onPointerEnd);
      root.addEventListener('lostpointercapture', onPointerEnd);
      root.addEventListener('dblclick', onReset);
      root.addEventListener('selectstart', onSelect);
      root.addEventListener('pointerleave', onLeave, { passive: true });
      canvas.addEventListener('webglcontextlost', onLost);
      document.addEventListener('visibilitychange', wake);
      window.addEventListener('blur', endDrag);
      if (typeof IntersectionObserver !== 'undefined') {
        observer = new IntersectionObserver(([entry]) => { visible = entry.isIntersecting; wake(); });
        observer.observe(root);
      }
      if (typeof ResizeObserver !== 'undefined') {
        resizeObserver = new ResizeObserver(resize);
        resizeObserver.observe(root);
      }
      resize();
    } catch {
      lost = true;
      release();
      setReady(false);
    }

    return () => {
      disposed = true;
      wakeRef.current = null;
      release();
      observer?.disconnect();
      resizeObserver?.disconnect();
      root.removeEventListener('pointermove', onPointer);
      root.removeEventListener('pointerdown', onPointerDown);
      root.removeEventListener('pointerup', onPointerEnd);
      root.removeEventListener('pointercancel', onPointerEnd);
      root.removeEventListener('lostpointercapture', onPointerEnd);
      root.removeEventListener('dblclick', onReset);
      root.removeEventListener('selectstart', onSelect);
      root.removeEventListener('pointerleave', onLeave);
      canvas.removeEventListener('webglcontextlost', onLost);
      document.removeEventListener('visibilitychange', wake);
      window.removeEventListener('blur', endDrag);
    };
  }, []);

  return <div ref={rootRef} className="prism-scene" aria-hidden="true" data-gpu={ready ? 'ready' : 'fallback'}
    data-dragging={dragging ? 'true' : 'false'} data-orbit-enabled={ready && !paused ? 'true' : 'false'}>
    <svg viewBox="0 0 440 260">
      <defs>
        <linearGradient id={`${uid}-chrome`} x1="0" y1="0" x2="1" y2="1">
          <stop offset="0" stopColor="#f0f3f5" /><stop offset=".22" stopColor="#78858f" />
          <stop offset=".42" stopColor="#dce2e8" /><stop offset=".55" stopColor="#353e4b" />
          <stop offset=".78" stopColor="#19222c" /><stop offset="1" stopColor="#86acbd" />
        </linearGradient>
        <linearGradient id={`${uid}-orbit`} x1="0" y1="0" x2="1" y2="1">
          <stop stopColor="#d5e1e7" /><stop offset=".45" stopColor="#42505e" /><stop offset="1" stopColor="#7092a5" />
        </linearGradient>
      </defs>
      <ellipse cx="220" cy="132" rx="84" ry="73" fill="none" stroke={`url(#${uid}-chrome)`} strokeWidth="33" transform="rotate(-24 220 132)" />
      <ellipse cx="220" cy="132" rx="111" ry="55" fill="none" stroke={`url(#${uid}-orbit)`} strokeWidth="3" transform="rotate(43 220 132)" />
      <ellipse cx="220" cy="132" rx="102" ry="91" fill="none" stroke="#d9e7f2" strokeOpacity=".18" strokeWidth="1" transform="rotate(-24 220 132)" />
    </svg>
    <canvas ref={canvasRef} />
  </div>;
}
