import { useEffect, useRef } from "react";
import { drawRoom } from "./room-art";
import "./room-life.css";
import "./ambient.css";

export default function RoomLife({ busy, frozen }) {
  const view = useRef(null);
  const state = useRef({ busy, frozen });
  const clocks = useRef([0.5, 1.5, 2.4, 0.7]);
  useEffect(() => {
    state.current = { busy, frozen };
  }, [busy, frozen]);

  useEffect(() => {
    const canvas = view.current;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    // The art is registered to the same 1672 × 941 plane as the scenery.
    ctx.setTransform(canvas.width / 820, 0, 0, canvas.height / 480, 0, (-250 * canvas.height) / 480);
    let frame,
      previous,
      visible = true;
    function draw(time) {
      if (!visible || document.hidden) return;
      const { busy, frozen } = state.current;
      const delta = previous == null ? 0 : time - previous;
      if (previous == null || delta >= 32) {
        previous = time;
        if (!frozen) {
          for (let i = 0; i < clocks.current.length; i++) {
            clocks.current[i] += (Math.min(delta, 100) / 1000) * (busy[i] ? 1.46 : 1);
          }
        }
        drawRoom(ctx, clocks.current, busy);
      }
      if (!frozen) frame = requestAnimationFrame(draw);
    }
    function refresh() {
      cancelAnimationFrame(frame);
      previous = null;
      draw(performance.now());
    }
    const observer = new IntersectionObserver(([entry]) => {
      visible = entry.isIntersecting;
      refresh();
    });
    observer.observe(canvas);
    document.addEventListener("visibilitychange", refresh);
    refresh();
    return () => {
      observer.disconnect();
      document.removeEventListener("visibilitychange", refresh);
      cancelAnimationFrame(frame);
    };
  }, [frozen]);
  return <canvas className="hq-room-life" ref={view} width={1230} height={720} aria-hidden="true" />;
}
