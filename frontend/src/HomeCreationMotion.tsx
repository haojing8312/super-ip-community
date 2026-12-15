import { useEffect, useRef } from "react";

type Point = { x: number; y: number };
type Route = { end: Point; bend: number };

const TAU = Math.PI * 2;
const clamp = (value: number, min: number, max: number) => Math.min(max, Math.max(min, value));
const mix = (a: number, b: number, t: number) => a + (b - a) * t;

function pointOnCurve(a: Point, b: Point, c: Point, d: Point, t: number): Point {
  const s = 1 - t;
  return {
    x: s ** 3 * a.x + 3 * s * s * t * b.x + 3 * s * t * t * c.x + t ** 3 * d.x,
    y: s ** 3 * a.y + 3 * s * s * t * b.y + 3 * s * t * t * c.y + t ** 3 * d.y,
  };
}

/** Decorative motion only. The image and all business controls remain ordinary DOM.
 * The visible scene has one animation clock; hidden/unmounted scenes release it.
 * This visual-first preview intentionally has no pause control or quality modes.
 */
export default function HomeCreationMotion({ active }: { active: boolean }) {
  const canvasRef = useRef<HTMLCanvasElement>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    const stage = canvas?.parentElement;
    const image = stage?.querySelector<HTMLImageElement>(".home-creation-sculpture");
    const context = canvas?.getContext("2d");
    if (!canvas || !stage || !image || !context || !active) return;

    const links = [...stage.querySelectorAll<HTMLButtonElement>(".home-space-link")];
    const glow = document.createElement("canvas");
    glow.width = glow.height = 160;
    const glowContext = glow.getContext("2d");
    if (glowContext) {
      const fill = glowContext.createRadialGradient(80, 80, 0, 80, 80, 80);
      fill.addColorStop(0, "rgba(255,229,166,.9)");
      fill.addColorStop(.12, "rgba(255,204,111,.52)");
      fill.addColorStop(.4, "rgba(215,155,66,.13)");
      fill.addColorStop(1, "rgba(215,155,66,0)");
      glowContext.fillStyle = fill;
      glowContext.fillRect(0, 0, 160, 160);
    }

    let width = 1, height = 1, dpr = 1, top = 0;
    let center: Point = { x: 0, y: 0 };
    let routes: Route[] = [];
    let hovered = -1;
    let pointer = { x: 0, y: 0 }, aim = { x: 0, y: 0 };
    let stageRect = stage.getBoundingClientRect();
    let frameId = 0, lastFrame = 0, elapsed = 0;
    let inView = true, disposed = false;
    const particles = Array.from({ length: 64 }, (_, i) => ({
      seed: (i * .61803398875) % 1,
      x: (i * .754877666) % 1,
      y: (i * .569840291) % 1,
      size: .65 + (i % 5) * .3,
      speed: .014 + (i % 7) * .004,
    }));

    const measure = () => {
      stageRect = stage.getBoundingClientRect();
      width = stage.clientWidth;
      height = stage.clientHeight;
      dpr = Math.min(window.devicePixelRatio || 1, 2);
      canvas.width = Math.max(1, Math.round(width * dpr));
      canvas.height = Math.max(1, Math.round(height * dpr));
      center = { x: image.offsetLeft + image.offsetWidth * .53, y: image.offsetTop + image.offsetHeight * .53 };
      const copy = stage.querySelector<HTMLElement>(".home-visual-copy");
      top = (copy?.offsetHeight || 160) + 8;
      routes = links.map((link, index) => ({
        end: { x: link.offsetLeft + link.offsetWidth / 2, y: link.offsetTop + link.offsetHeight / 2 },
        bend: [42, -48, 38][index] || 36,
      }));
    };

    const paint = (t: number, dt: number) => {
      const follow = 1 - Math.exp(-dt * 3.2);
      pointer.x = mix(pointer.x, aim.x, follow);
      pointer.y = mix(pointer.y, aim.y, follow);
      const driftX = Math.sin(t * .45) * 12 + pointer.x * 13;
      const driftY = Math.sin(t * .62 + .6) * 12 + pointer.y * 9;
      const twist = Math.sin(t * .4) * 5 + pointer.x * 3;
      image.style.transform = `perspective(850px) translate3d(${driftX}px,${driftY}px,0) rotateY(${pointer.x * 9}deg) rotateX(${-pointer.y * 6}deg) rotateZ(${twist}deg) scale(${1.03 + Math.sin(t * .55) * .02})`;
      const origin = { x: center.x + driftX, y: center.y + driftY };
      const ctx = context;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, width, height);
      ctx.save();
      ctx.beginPath();
      ctx.rect(0, top, width, Math.max(0, height - top));
      ctx.clip();
      ctx.globalCompositeOperation = "lighter";

      // A cached soft light ties the transparent glass to its surrounding space.
      const breath = .48 + Math.sin(t * .8) * .09;
      ctx.globalAlpha = breath;
      ctx.drawImage(glow, origin.x - 175, origin.y - 155, 350, 310);
      ctx.globalAlpha = .6;
      ctx.drawImage(glow, origin.x - 38, origin.y - 38, 76, 76);

      // Open elliptical arcs pass behind the glass rather than across the copy.
      for (let ring = 0; ring < 3; ring++) {
        const radius = 90 + ring * 27;
        const rotation = -.32 + ring * .4 + Math.sin(t * .18 + ring) * .12;
        ctx.save();
        ctx.translate(origin.x, origin.y + 16);
        ctx.rotate(rotation);
        ctx.lineWidth = ring === 1 ? .8 : .55;
        ctx.globalAlpha = .18 - ring * .025;
        ctx.strokeStyle = "#edcc8e";
        ctx.beginPath();
        ctx.ellipse(0, 0, radius * 1.32, radius * .39, 0, .3 + ring, TAU - .65 + ring);
        ctx.stroke();
        const angle = t * (.3 + ring * .055) + ring * 2.1;
        const x = Math.cos(angle) * radius * 1.32;
        const y = Math.sin(angle) * radius * .39;
        ctx.globalAlpha = .85;
        ctx.drawImage(glow, x - 16, y - 16, 32, 32);
        ctx.fillStyle = "#fff0c8";
        ctx.beginPath(); ctx.arc(x, y, 1.7, 0, TAU); ctx.fill();
        ctx.restore();
      }

      // The three strands terminate at actual navigation elements, so layout
      // changes cannot leave decorative links pointing to arbitrary positions.
      routes.forEach((route, index) => {
        const end = route.end;
        const span = end.x - origin.x;
        const sway = Math.sin(t * .7 + index * 1.8) * 13;
        const b = { x: origin.x + span * .32, y: origin.y + route.bend + sway };
        const c = { x: end.x - span * .28, y: end.y - route.bend * .5 - sway };
        const emphasis = hovered === index ? 1 : .48;
        for (let strand = 0; strand < 3; strand++) {
          const offset = (strand - 1) * (3 + Math.sin(t * .6 + index) * 1.5);
          ctx.globalAlpha = emphasis * (strand === 1 ? .5 : .15);
          ctx.strokeStyle = "#dfc38c";
          ctx.lineWidth = strand === 1 ? 1 : .55;
          ctx.beginPath(); ctx.moveTo(origin.x, origin.y);
          ctx.bezierCurveTo(b.x, b.y + offset, c.x, c.y - offset, end.x, end.y);
          ctx.stroke();
        }
        for (let pulse = 0; pulse < 2; pulse++) {
          const progress = (t * (.14 + index * .018) + index * .27 + pulse * .5) % 1;
          const alpha = Math.sin(progress * Math.PI) * emphasis;
          const p = pointOnCurve(origin, b, c, end, progress);
          ctx.globalAlpha = alpha;
          ctx.drawImage(glow, p.x - 17, p.y - 17, 34, 34);
          ctx.fillStyle = "#fff4d5";
          ctx.beginPath(); ctx.arc(p.x, p.y, 1.6, 0, TAU); ctx.fill();
          for (let tail = 1; tail <= 8; tail++) {
            const q = pointOnCurve(origin, b, c, end, Math.max(0, progress - tail * .009));
            ctx.globalAlpha = alpha * (1 - tail / 9) * .4;
            ctx.beginPath(); ctx.arc(q.x, q.y, .8, 0, TAU); ctx.fill();
          }
        }
      });

      particles.forEach((particle, i) => {
        const life = (particle.y + t * particle.speed) % 1;
        const x = particle.x * width + Math.sin(t * .35 + particle.seed * TAU) * 15 + pointer.x * (i % 3 + 2);
        const y = height - life * (height - top);
        const alpha = Math.sin(life * Math.PI) * (.12 + .2 * (.5 + .5 * Math.sin(t + i)));
        ctx.globalAlpha = alpha;
        ctx.fillStyle = i % 3 === 0 ? "#fae5b6" : "#c0bba6";
        ctx.beginPath(); ctx.arc(x, y, particle.size, 0, TAU); ctx.fill();
        if (i % 9 === 0) { ctx.globalAlpha = alpha * .65; ctx.drawImage(glow, x - 11, y - 11, 22, 22); }
      });
      ctx.restore();
      ctx.globalAlpha = 1;
      ctx.globalCompositeOperation = "source-over";
    };

    const tick = (now: number) => {
      frameId = 0;
      if (disposed || document.hidden || !inView) return;
      const dt = Math.min(lastFrame ? (now - lastFrame) / 1000 : 1 / 60, .05);
      lastFrame = now;
      elapsed += dt;
      paint(elapsed, dt);
      frameId = requestAnimationFrame(tick);
    };
    const sync = () => {
      if (disposed) return;
      const running = !document.hidden && inView;
      canvas.dataset.motionState = running ? "running" : "inactive";
      if (!running) { cancelAnimationFrame(frameId); frameId = 0; lastFrame = 0; }
      else if (!frameId) { lastFrame = 0; frameId = requestAnimationFrame(tick); }
    };
    const move = (event: PointerEvent) => {
      aim = {
        x: clamp((event.clientX - stageRect.left) / width * 2 - 1, -1, 1),
        y: clamp((event.clientY - stageRect.top) / height * 2 - 1, -1, 1),
      };
      hovered = links.findIndex(link => link.contains(event.target as Node));
    };
    const enter = () => { stageRect = stage.getBoundingClientRect(); };
    const leave = () => { aim = { x: 0, y: 0 }; hovered = -1; };
    const resize = new ResizeObserver(measure);
    resize.observe(stage);
    links.forEach(link => resize.observe(link));
    const intersection = new IntersectionObserver(entries => {
      inView = entries[0]?.isIntersecting ?? false;
      sync();
    }, { threshold: .05 });
    intersection.observe(stage);
    stage.addEventListener("pointerenter", enter);
    stage.addEventListener("pointermove", move);
    stage.addEventListener("pointerleave", leave);
    document.addEventListener("visibilitychange", sync);
    measure();
    sync();
    return () => {
      disposed = true;
      cancelAnimationFrame(frameId);
      resize.disconnect(); intersection.disconnect();
      stage.removeEventListener("pointerenter", enter);
      stage.removeEventListener("pointermove", move);
      stage.removeEventListener("pointerleave", leave);
      document.removeEventListener("visibilitychange", sync);
      image.style.removeProperty("transform");
      canvas.dataset.motionState = "inactive";
    };
  }, [active]);

  return <canvas ref={canvasRef} className="home-creation-motion" aria-hidden="true" />;
}
