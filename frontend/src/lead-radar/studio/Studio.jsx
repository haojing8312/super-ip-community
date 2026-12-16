import { useEffect, useMemo, useRef, useState, useLayoutEffect } from "react";
import { records, resumeTime } from "../weaver/records.js";
import { colors } from "../weaver/stream.js";
import { dateTime } from "../records.js";
import {
  crew,
  destinations,
  owner,
  roster,
  rooms,
  focusFor,
  steps,
  stageIndex,
  history,
  replayAt,
  dwell,
} from "./model.js";
import { drawRadar, web, loadSpider } from "./radar.js";
import RoomLife from "./RoomLife";
import "./studio.css";
import "./crew-motion.css";

function Art({ index }) {
  return (
    <i
      className="hq-art"
      aria-hidden="true"
      style={{ backgroundPosition: (index % 5) * 25 + "% " + (Math.floor(index / 5) * 100) / 3 + "%" }}
    />
  );
}
const positions = ["18% 39%", "38% 38%", "19% 67%", "38% 67%", "43% 72%", "50% 50%"];
const labels = ["高意向", "中低·待判", "互动·无关"];
function Capture({ data, playing, covered, replay, open, zoom, focus }) {
  const canvas = useRef(null);
  const timer = useRef({ time: 0, seconds: 0, dirty: true });
  const [failed, setFailed] = useState(false);
  const [ended, finish] = useState(false);
  useLayoutEffect(() => {
    const r = timer.current;
    if (r.data && r.replay !== replay) {
      r.time = replay ? 0 : resumeTime(r.data, data, r.data.duration, true);
    } else if (r.data !== data && r.data) {
      r.time = resumeTime(r.data, data, r.time, r.time >= r.data.duration);
    }
    Object.assign(r, { playing, covered, data, replay, dirty: true });
  }, [data, replay, playing, covered]);
  useEffect(() => {
    const r = timer.current,
      view = canvas.current;
    const c = view.getContext("2d");
    const cache = web();
    c.scale(2, 2);
    let id,
      last = 0,
      disposed = false,
      images;
    function paint(now) {
      if (disposed) return;
      id = requestAnimationFrame(paint);
      if (r.covered || document.hidden) {
        last = 0;
        return;
      }
      if (!r.dirty && (!r.playing || now - last < 32)) return;
      const dt = last ? Math.min(0.12, (now - last) / 1000) : 0;
      last = now;
      if (r.playing) {
        r.seconds += dt;
        r.time = Math.min(r.data.duration, r.time + dt);
      }
      const target = r.pointer;
      if (target) {
        r.aim ??= { x: 303 + Math.sin(r.seconds * 0.78) * 77, y: 298 + Math.sin(r.seconds * 1.23) * 44 };
        for (const axis of ["x", "y"]) r.aim[axis] += (target[axis] - r.aim[axis]) * 0.19;
      } else r.aim = null;
      drawRadar(c, images, cache, r.data, r.time, r.seconds, r.aim);
      const done = r.time >= r.data.duration;
      if (done !== r.done) {
        r.done = done;
        finish(done);
      }
      r.dirty = false;
    }
    loadSpider()
      .then((result) => {
        if (disposed) return;
        images = result;
        id = requestAnimationFrame(paint);
      })
      .catch(() => {
        if (!disposed) setFailed(true);
      });
    return () => {
      disposed = true;
      cancelAnimationFrame(id);
    };
  }, []);
  return (
    <section className={"hq-radar" + (focus ? " closeup" : "")} aria-label="评论抓取">
      <canvas
        ref={canvas}
        width="1600"
        height="1040"
        aria-label="蜘蛛获客雷达"
        onPointerMove={(e) => {
          const rect = e.currentTarget.getBoundingClientRect();
          timer.current.pointer = {
            x: ((e.clientX - rect.left) / rect.width) * 800,
            y: ((e.clientY - rect.top) / rect.height) * 520,
          };
        }}
        onPointerLeave={() => {
          timer.current.pointer = null;
        }}
      />
      <button
        className="hq-radar-title"
        onClick={zoom}
        aria-label="进入独立获客雷达"
        title="进入独立获客雷达"
      >
        ◎　获客雷达　↗
      </button>
      <span className="hq-caption">
        {failed
          ? "蜘蛛素材加载失败"
          : !data.moves.length
            ? "等待评论"
            : ended
              ? "已回放 " + data.moves.length + " 条"
              : "评论回放 · " + data.moves.length + " 条"}
      </span>
      {labels.map((name, i) => (
        <button
          key={name}
          className="hq-lane"
          title={name + " · " + data.count[i]}
          aria-label={name + "明细 " + data.count[i]}
          style={{ "--tint": colors[i], top: (5 + 0.625 * [170, 372, 573][i]) / 5.2 + "%" }}
          onClick={() => open({ title: name, lane: i })}
        >
          <span>{name}</span>
          <b style={{ fontSize: Math.min(2, 5.8 / String(data.count[i]).length) + "cqw" }}>{data.count[i]}</b>
        </button>
      ))}
      <button className="hq-lane total" onClick={() => open({ all: true, title: "全部评论" })}>
        <span>总评论</span>
        <b style={{ fontSize: Math.min(2, 6.8 / String(data.all.length).length) + "cqw" }}>
          {data.all.length}
        </b>
      </button>
    </section>
  );
}
function statusLabel(slot) {
  if (slot.active) return "执行中 " + slot.active;
  if (slot.attention) return "需处理 " + slot.attention;
  if (slot.waiting) return "等待中 " + slot.waiting;
  return slot.count ? "记录 " + slot.count : "待机";
}
export default function Studio({
  snapshot,
  leads,
  open,
  loaded,
  status,
  failed,
  covered,
  details,
  canNavigate,
  onLaunch,
  zoom,
  tools,
  filters,
}) {
  const [director, direct] = useState(false);
  const [playing, play] = useState(() => !matchMedia("(prefers-reduced-motion: reduce)").matches);
  useEffect(() => {
    const preference = matchMedia("(prefers-reduced-motion: reduce)");
    const pauseOnReduce = () => {
      if (preference.matches) play(false);
    };
    preference.addEventListener("change", pauseOnReduce);
    return () => preference.removeEventListener("change", pauseOnReduce);
  }, []);
  const [replay, review] = useState(null);
  const [second, seek] = useState(0);
  const elapsed = useRef(0);
  const live = useMemo(() => records(leads.comments), [leads.comments]);
  const rosterNow = useMemo(() => roster(snapshot.ordered), [snapshot]);
  const data = replay?.comments ?? live;
  const duration = replay
    ? Math.max(replay.log.length * dwell, replay.comments.moves.length ? replay.comments.duration : 0)
    : 0;
  const current = replay ? replayAt(replay.log, second) : null;
  const running = replay || failed ? [] : snapshot.filters[0].records;
  const task = replay ? current : running.length ? running[Math.floor(second / 5) % running.length] : null;
  const selected = task ? owner(task) : undefined;
  const selectedRoom = focusFor(selected);
  const roomBusy = rooms.map(([, ids], i) =>
    replay ? selectedRoom === i : !failed && ids.some((id) => rosterNow[id].active > 0),
  );
  const focus = director ? (selectedRoom < 0 ? 5 : selectedRoom) : -1;
  function shortcut(name, filter) {
    const [entry, label] = destinations[name];
    const enabled = canNavigate(entry);
    return {
      title: enabled ? "前往" + label : "查看" + name + "记录",
      onClick: () => (enabled ? onLaunch(entry) : open({ ...filter, title: name })),
    };
  }
  function toggleReplay() {
    elapsed.current = 0;
    seek(0);
    if (replay) {
      review(null);
      return;
    }
    const log = history(snapshot.ordered, Date.now());
    if (!log.length && !live.moves.length) return;
    review({ log, comments: live });
    play(true);
  }
  useEffect(() => {
    if (!playing || covered) return;
    let last = performance.now();
    const handle = setInterval(() => {
      const now = performance.now(),
        dt = Math.min(0.25, (now - last) / 1000);
      last = now;
      if (document.hidden) return;
      elapsed.current += dt;
      if (duration && elapsed.current >= duration) {
        review(null);
        elapsed.current = 0;
      }
      seek(Math.floor(elapsed.current));
    }, 100);
    return () => clearInterval(handle);
  }, [playing, covered, duration]);
  const canReplay = useMemo(
    () => live.moves.length > 0 || history(snapshot.ordered, Date.now()).length > 0,
    [live, snapshot],
  );
  return (
    <div className="hq-wrap" inert={covered ? true : undefined}>
      <div
        className={"hq-board" + (!playing || covered ? " hq-paused" : "") + (director ? " hq-directing" : "")}
      >
        <header className="hq-head">
          <img src="./brand/superip-128.png" alt="" />
          <strong>超级 IP</strong>
          <h2>AI 传媒总部</h2>
          <span className={"hq-status" + (failed ? " warn" : "")} role="status">
            {failed
              ? status
              : replay
                ? "工作回放 · " + Math.floor(second) + " / " + duration + " 秒"
                : status}
          </span>
          <button onClick={details}>数据明细</button>
          <button
            aria-pressed={!!replay}
            disabled={!replay && !canReplay}
            onClick={toggleReplay}
            title={canReplay ? "回看最近任务状态和评论" : "还没有可回放的记录"}
          >
            {replay ? "返回实时" : "工作回放"}
          </button>
          <button aria-pressed={director} onClick={() => direct(!director)}>
            导演模式
          </button>
          {tools}
        </header>
        <div className="hq-crew">
          {crew.map(([name], i) => {
            const slot = rosterNow[i],
              label = !loaded ? "同步中" : failed ? "上次记录" : statusLabel(slot);
            const active = replay ? selected === i : !failed && slot.active > 0;
            return (
              <button
                key={name}
                style={{ "--delay": -i * 0.43 + "s" }}
                className={active ? "busy" : ""}
                aria-label={name + " · " + label}
                {...shortcut(name, { actor: i })}
              >
                <Art index={i} />
                <span>{name}</span>
                {(active || slot.attention > 0 || slot.waiting > 0) && (
                  <em className={active ? "on" : slot.attention ? "alert" : "waiting"} />
                )}
              </button>
            );
          })}
        </div>
        <div className="hq-scene">
          <div className="hq-room">
            <div
              className={"hq-scenery" + (focus >= 0 && focus < 5 ? " closeup" : "")}
              style={{ transformOrigin: positions[focus] }}
            >
              <div className="hq-sign">▷　AI 传媒工作室</div>
              <RoomLife busy={roomBusy} frozen={!playing || covered} />
              {rooms.map(([name, ids, x, y], i) => {
                const busy = roomBusy[i];
                return (
                  <div key={name} className={"hq-desk desk-" + i + (busy ? " busy" : "")}>
                    <button
                      aria-label={name}
                      style={{ left: x + "%", top: y + "%" }}
                      {...shortcut(name, { actors: ids })}
                    >
                      {busy && <i />}
                      {name}
                    </button>
                  </div>
                );
              })}
            </div>
          </div>
          <Capture
            data={data}
            covered={covered}
            playing={playing}
            replay={replay}
            open={open}
            zoom={zoom}
            focus={focus === 5}
          />
          {task && selectedRoom >= 0 && (
            <div key={task.key} aria-hidden="true" className={"hq-parcel route-" + selectedRoom}>
              <Art index={stageIndex(task) === 5 ? 14 : 15 + stageIndex(task)} />
            </div>
          )}
          <div className="hq-select">{filters}</div>
          {task && (
            <button className="hq-note" onClick={() => open({ record: task.key, title: "任务记录" })}>
              <b>{replay ? dateTime(task.at) : "执行中"}</b>　{crew[selected]?.[0] ?? "未分类"} · {task.title}{" "}
              · {task.status}
            </button>
          )}
        </div>
        <footer className="hq-rail">
          <button onClick={() => open({ tasks: true, title: "全部任务" })}>
            任务记录 <b>{loaded ? snapshot.ordered.length : "—"}</b>
          </button>
          {steps.map((name, i) => {
            const g = snapshot.groups[i];
            const active = replay ? stageIndex(task) === i : !failed && g.active > 0;
            return (
              <button
                key={name}
                className={"hq-step" + (active ? " busy" : "")}
                title={g.label + " · " + g.records.length + " 项"}
                onClick={() => open({ stage: g.id, title: g.label, sub: g.note })}
              >
                <Art index={i === 5 ? 14 : 15 + i} />
                {name}
                <i className="hq-stop" />
              </button>
            );
          })}
          <button
            className="hq-play"
            aria-label={playing ? "暂停动画" : "播放动画"}
            onClick={() => play(!playing)}
            title="仅控制画面播放"
          >
            {playing ? "Ⅱ" : "▶"}
          </button>
        </footer>
        <div className="hq-atmosphere" aria-hidden="true">
          <i className="hq-halo" />
          <i className="hq-caustics" />
          <i className="hq-rail-light" />
        </div>
      </div>
    </div>
  );
}
