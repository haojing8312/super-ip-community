import { useEffect, useRef, useMemo, useState } from "react";
import useJournal from "../useJournal";
import { taskSnapshot } from "../records";
import { records } from "../weaver/records";
import { drawRadar, loadSpider, web } from "./radar";
import { crew, roster } from "./model";
import RoomLife from "./RoomLife";
import "./home-studio.css";

const idleRooms = [false, false, false, false];

// Keep customer text and account details off the landing page. Only the expanded view reads comments.
function Patrol() {
  const ref = useRef(null);
  useEffect(() => {
    const canvas = ref.current;
    const c = canvas.getContext("2d");
    const cache = web(),
      idle = records([]);
    const reduce = matchMedia("(prefers-reduced-motion: reduce)");
    let id,
      art,
      disposed = false,
      visible = false,
      last = 0;
    function paint(now) {
      if (disposed || !visible || !art) return;
      if (!last || now - last >= 50) {
        last = now;
        drawRadar(c, art, cache, idle, 0, reduce.matches ? 0 : now / 1000, null);
      }
      if (!reduce.matches) id = requestAnimationFrame(paint);
    }
    function refresh() {
      cancelAnimationFrame(id);
      last = 0;
      if (visible && art) id = requestAnimationFrame(paint);
    }
    const observer = new IntersectionObserver((entries) => {
      visible = entries[0].isIntersecting;
      refresh();
    });
    observer.observe(canvas);
    reduce.addEventListener("change", refresh);
    loadSpider()
      .then((images) => {
        if (!disposed) {
          art = images;
          refresh();
        }
      })
      .catch(() => {});
    return () => {
      disposed = true;
      cancelAnimationFrame(id);
      observer.disconnect();
      reduce.removeEventListener("change", refresh);
    };
  }, []);
  return <canvas ref={ref} width="800" height="520" aria-hidden="true" />;
}
export default function HomeStudio({ onOpen }) {
  const [reduce, setReduce] = useState(() => matchMedia("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    const motion = matchMedia("(prefers-reduced-motion: reduce)");
    const sync = () => setReduce(motion.matches);
    motion.addEventListener("change", sync);
    return () => motion.removeEventListener("change", sync);
  }, []);
  const journal = useJournal();
  const tasks = useMemo(() => taskSnapshot(journal.items), [journal.items]);
  const roles = useMemo(() => roster(tasks.ordered), [tasks]);
  const active = tasks.filters[0].records.length;
  return (
    <button type="button" aria-label="打开 AI 传媒总部" className="home-hq" onClick={onOpen}>
      <span className="home-hq-bar">
        <strong>AI 传媒总部</strong>
        <span>
          {journal.failed
            ? "任务刷新失败"
            : !journal.loaded
              ? "正在同步"
              : active
                ? "执行中 " + active + " 项"
                : "团队待机"}
        </span>
        <b>进入大屏　↗</b>
      </span>
      <span className="home-hq-scene">
        <span className="home-hq-crew" aria-hidden="true">
          {crew.map(([name], i) => (
            <i
              key={name}
              className={!journal.failed && roles[i].active ? "on" : ""}
              style={{ backgroundPosition: (i % 5) * 25 + "% " + (Math.floor(i / 5) * 100) / 3 + "%" }}
            />
          ))}
        </span>
        <span className="home-hq-sign">AI 传媒工作室</span>
        <span className="home-hq-set" aria-hidden="true">
          <RoomLife busy={idleRooms} frozen={reduce} />
        </span>
        <Patrol />
        <span className="home-hq-radar">获客雷达</span>
      </span>
    </button>
  );
}
