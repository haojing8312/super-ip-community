import { useState, useEffect, useRef, useMemo } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { animateWeb } from "./scene";
import {
  roles,
  flags,
  channels,
  normalizedTasks,
  groupTasks,
  bins,
  comments,
  clock,
  dayOf,
  buckets,
} from "./records";
import desk from "./assets/desk.png";
import mascots from "./assets/team.png";
import "./radar.css";

const positions = [
  [162, 197],
  [475, 196],
  [784, 188],
  [1086, 200],
  [1393, 195],
  [1700, 197],
  [2013, 197],
  [162, 537],
  [476, 537],
  [782, 538],
  [1086, 547],
  [1393, 535],
  [1701, 539],
  [2011, 547],
];
const palette = (i) => ({ "--tone": roles[i].color });
const timeLabel = (t) => (t ? dayOf(t) + " " + clock(t) : "时间未记录");
function Mascot({ index }) {
  const [x, y] = positions[index];
  return (
    <span className="op-mascot" aria-hidden="true">
      <img
        alt=""
        src={mascots}
        style={{
          width: (2172 / 285) * 100 + "%",
          left: (0.5 - x / 285) * 100 + "%",
          top: (0.5 - y / 285) * 100 + "%",
        }}
      />
    </span>
  );
}
function useTasks() {
  const [state, set] = useState({ page: null, failed: false });
  useEffect(() => {
    let stop = false,
      timer;
    const controller = new AbortController();
    const schedule = async () => {
      if (stop) return;
      try {
        if (!document.hidden) {
          const signal = AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]);
          let page = await api("/task-activity/history?state=all&limit=100", { signal });
          if (!Array.isArray(page.items)) throw Error("任务记录格式错误");
          // Do not lose older active jobs when recent history has filled the first page.
          if (
            page.next_cursor &&
            page.running_count > page.items.filter((row) => row.state === "running").length
          ) {
            const byId = new Map(page.items.map((row) => [row.key, row]));
            let cursor = null;
            do {
              const query = new URLSearchParams({ state: "running", limit: "100" });
              if (cursor) query.set("before", cursor);
              const running = await api("/task-activity/history?" + query, { signal });
              running.items.forEach((row) => byId.set(row.key, row));
              cursor = running.next_cursor;
            } while (cursor && !stop);
            page = { ...page, items: [...byId.values()] };
          }
          if (!stop) set({ page, failed: false });
        }
      } catch {
        if (!stop) set((old) => ({ ...old, failed: true }));
      } finally {
        if (!stop) timer = setTimeout(schedule, 5000);
      }
    };
    schedule();
    return () => {
      stop = true;
      clearTimeout(timer);
      controller.abort();
    };
  }, []);
  return state;
}
function Time() {
  const [dt, now] = useState(new Date());
  useEffect(() => {
    const id = setInterval(() => now(new Date()), 1000);
    return () => clearInterval(id);
  }, []);
  return (
    <time dateTime={dt.toISOString()}>
      <span>
        {dt.getMonth() + 1} 月 {dt.getDate()} 日
      </span>
      <b>{clock(dt.getTime())}</b>
    </time>
  );
}
function InfoCard({ role, onClick, unknown }) {
  const { complete, items, focus, state, index } = role;
  return (
    <button
      type="button"
      className={"op-card " + state}
      aria-label={role.name + " · " + flags[state]}
      style={palette(index)}
      onClick={onClick}
    >
      <span className="op-row">
        <Mascot index={index} />
        <b>{role.key}</b>
        <em>{unknown ? (unknown === "failed" ? "未连接" : "同步中") : flags[state]}</em>
      </span>
      <span className="op-row op-count">
        <span>{role.name}</span>
        <strong>{unknown ? "—" : items.length + " 件"}</strong>
      </span>
      <span className="op-progress">
        <i style={{ width: (items.length ? (complete / items.length) * 100 : 0) + "%" }} />
      </span>
      <span className="op-row op-current" title={focus?.title}>
        <span>{focus?.title || "暂无任务"}</span>
        <small>{focus?.status || "—"}</small>
      </span>
    </button>
  );
}
function Bars({ series, highlight }) {
  const peak = Math.max(1, ...series.map((v) => v.total));
  return (
    <div className="op-bars" aria-label="每小时的任务最近更新数">
      {series.map((b) => (
        <div key={b.at} title={timeLabel(b.at) + " · " + b.total + " 件"}>
          {b.counts.map(
            (count, i) =>
              count > 0 && (
                <i
                  key={i}
                  style={{ height: (count / peak) * 100 + "%", background: highlight || roles[i].color }}
                />
              ),
          )}
        </div>
      ))}
    </div>
  );
}
function Office({ group, work, now, pick }) {
  const series = useMemo(() => buckets(work, now), [work, now]);
  const total = series.reduce((v, b) => v + b.total, 0);
  const active = group.filter((g) => g.active).length;
  return (
    <section className="op-office op-panel" aria-label="任务工位">
      <div className="op-ticker">
        <span>OPS FLOOR</span>
        <strong>工作台全局</strong>
        <span>活跃工位 {active} / 14</span>
        <span>等待 {work.filter((r) => r.state === "queued").length}</span>
        <span>需处理 {work.filter((r) => r.state === "attention").length}</span>
      </div>
      <div className="op-board">
        <button
          type="button"
          className={"op-side left " + group[0].state}
          onClick={() => pick(group[0])}
          style={palette(0)}
        >
          <Mascot index={0} />
          <b>CHIEF</b>
          <span>{group[0].focus?.status || "流程待命"}</span>
        </button>
        <div className="op-wall">
          <div className="op-row">
            <b>任务更新</b>
            <span>近 24 小时</span>
            <strong>{total} 件</strong>
          </div>
          <Bars series={series} />
          <div className="op-row">
            <span>{clock(series[0].at, false)}</span>
            <span>{total ? "按最后更新时间" : "暂无更新"}</span>
            <span>{clock(series.at(-1).at, false)}</span>
          </div>
        </div>
        <button
          type="button"
          className={"op-side right " + group[13].state}
          onClick={() => pick(group[13])}
          style={palette(13)}
        >
          <Mascot index={13} />
          <b>CRAWLER</b>
          <span>{group[13].focus?.status || "采集待命"}</span>
        </button>
      </div>
      <div className="op-stations">
        {group.slice(1, 13).map((g) => (
          <button
            type="button"
            key={g.key}
            style={palette(g.index)}
            className={"op-station " + g.state}
            aria-label={g.key + " 工位"}
            title={g.name + " · " + (g.focus?.title || "暂无记录")}
            onClick={() => pick(g)}
          >
            <div className="op-furniture">
              <img src={desk} alt="" />
              <div className="op-screen">
                {g.items.length ? (
                  <Bars series={buckets(g.items, now, 12)} highlight={g.color} />
                ) : (
                  <span className="op-standby">IDLE</span>
                )}
              </div>
            </div>
            <b>{g.key}</b>
            <Mascot index={g.index} />
            {g.active > 0 && <span className="op-bubble">{g.focus.status}</span>}
          </button>
        ))}
      </div>
    </section>
  );
}
function Flywheel({
  model,
  busy,
  paused,
  speed,
  platform,
  setPlatform,
  account,
  setAccount,
  accounts,
  inspect,
}) {
  const ref = useRef(null),
    feed = useRef({});
  const { rows, groups } = model;
  const recent = useMemo(() => rows.slice(0, 72), [rows]);
  feed.current = { rows: recent, busy, paused, speed };
  useEffect(() => animateWeb(ref.current, () => feed.current), [platform, account]);
  return (
    <section className="op-fly op-panel">
      <canvas ref={ref} width={1100} height={656} aria-label="真实评论意向网络" />
      <div className="op-flyhead">
        <b>LEAD WEB</b>
        <select
          aria-label="雷达平台"
          value={platform}
          onChange={(e) => {
            setPlatform(e.target.value);
            setAccount("");
          }}
        >
          <option value="">全部平台</option>
          {Object.entries(channels).map(([id, name]) => (
            <option key={id} value={id}>
              {name}
            </option>
          ))}
        </select>
        <select aria-label="雷达账号" value={account} onChange={(e) => setAccount(e.target.value)}>
          <option value="">全部账号</option>
          <option value=":local">未绑定账号</option>
          {accounts
            .filter((a) => !platform || a.platform === platform)
            .map((a) => (
              <option key={a.id} value={a.id}>
                {channels[a.platform]} · {a.name} · {a.id.slice(-5)}
              </option>
            ))}
          {account && account !== ":local" && !accounts.some((a) => a.id === account) && (
            <option value={account}>原账号</option>
          )}
        </select>
      </div>
      <div className="op-scores">
        {groups.map((g, i) => (
          <button
            type="button"
            onClick={() => inspect(i)}
            aria-label={"查看" + g.name}
            key={g.name}
            style={{ "--tone": g.color }}
          >
            <span>{g.name}</span>
            <b>{g.items.length}</b>
          </button>
        ))}
      </div>
      <button type="button" className="op-total" onClick={() => inspect(-1)}>
        {rows.length ? "全部评论 · " + rows.length : "暂无评论"} <span>↗</span>
      </button>
    </section>
  );
}
function Feed({ work, pick, title, failed }) {
  return (
    <section className="op-panel op-log">
      <h3>
        <b>LIVE FEED</b>
        {title}
        <small>{failed ? "更新异常" : work.length + " 件"}</small>
      </h3>
      <div className="op-log-list">
        {work.length === 0 ? (
          <p>{failed ? "任务记录暂不可用" : "暂无任务动态"}</p>
        ) : (
          work.map((t) => (
            <button
              type="button"
              style={palette(t.role)}
              key={t.key}
              title={t.title + " · " + timeLabel(t.at)}
              onClick={() => pick(t)}
            >
              <time>{clock(t.at)}</time>
              <b>{roles[t.role].key}</b>
              <span>{t.status}</span>
              <span>{t.title}</span>
            </button>
          ))
        )}
      </div>
    </section>
  );
}
function Analysis({ model, open, now }) {
  const tracked = model.rows.filter((r) => r.item.stage && r.item.stage !== "待跟进");
  const today = model.rows.filter((r) => dayOf(r.at) === dayOf(now));
  const deals = tracked.filter((r) => r.item.stage === "成交");
  return (
    <section className="op-panel op-analysis">
      <h3>
        <b>ANALYSIS</b>线索进度<small>当前筛选 · 按评论</small>
      </h3>
      <div className="op-metrics">
        {[
          ["今日新增", today.length],
          ["已跟进", tracked.length],
          ["已成交", deals.length],
        ].map(([k, v]) => (
          <div key={k}>
            <span>{k}</span>
            <strong>{v}</strong>
          </div>
        ))}
      </div>
      {Object.entries(channels).map(([id, name]) => (
        <div className="op-meter" key={id}>
          <span>{name}</span>
          <div>
            <i style={{ width: (model.byPlatform[id] / Math.max(1, model.rows.length)) * 100 + "%" }} />
          </div>
          <em>{model.byPlatform[id]}</em>
        </div>
      ))}
      <button type="button" className="op-action" aria-label="查看全部评论" onClick={() => open(-1)}>
        查看全部评论 ↗
      </button>
    </section>
  );
}
function Decisions({ model, open }) {
  return (
    <section className="op-panel op-route">
      <h3>
        <b>ROUTES</b>意向分流<small>当前筛选</small>
      </h3>
      {model.groups.map((g, i) => (
        <button key={g.name} type="button" onClick={() => open(i)} style={{ "--tone": g.color }}>
          <strong>{g.name}</strong>
          <span>{g.values.join(" / ")}</span>
          <b>{g.items.length}</b>
        </button>
      ))}
      <div className="op-flow">
        {model.groups.map((g) => (
          <i
            key={g.name}
            style={{
              width: (100 * g.items.length) / Math.max(1, model.rows.length) + "%",
              background: g.color,
            }}
          />
        ))}
      </div>
    </section>
  );
}
function Focus({ task, onOpen }) {
  return (
    <section className="op-panel op-focus">
      <h3>
        <b>WORKSPACE</b>任务详情<small>{task ? roles[task.role].key : "等待任务"}</small>
      </h3>
      <dl>
        {[
          ["任务", task?.title],
          ["类型", task?.kind],
          ["状态", task?.status],
          ["更新", task && timeLabel(task.at)],
        ].map(([k, v]) => (
          <div key={k}>
            <dt>{k}</dt>
            <dd title={v}>{v || "—"}</dd>
          </div>
        ))}
      </dl>
      {task && (
        <button className="op-action" type="button" onClick={onOpen}>
          查看记录 ↗
        </button>
      )}
    </section>
  );
}
function Panel({ selection, group, model, onBack, onInspect }) {
  const [limit, setLimit] = useState(40);
  const isLead = selection.bin !== undefined;
  const lane = model.groups[selection.bin];
  const role = group[selection.role];
  const list = isLead
    ? lane?.items || model.rows
    : selection.key
      ? role.items.filter((item) => item.key === selection.key)
      : role.items;
  const title = isLead ? lane?.name || "全部评论" : role.name;
  return (
    <div
      className="op-shade"
      onClick={(e) => {
        if (e.target === e.currentTarget) onBack();
      }}
    >
      <section className="op-sheet" role="region" aria-label={title + "详情"}>
        <header>
          <strong>
            {title} · {list.length}
          </strong>
          <button autoFocus type="button" onClick={onBack}>
            返回大屏
          </button>
        </header>
        <div className="op-list">
          {!list.length && <p>暂无记录</p>}
          {list.slice(0, limit).map((e) =>
            isLead ? (
              <article key={e.item.id}>
                <small>
                  {channels[e.item.platform]} · {e.item.account} · {e.item.source} · {timeLabel(e.at)}
                </small>
                <h4>{e.item.text}</h4>
                <b style={{ color: bins[e.type].color }}>{e.item.intent}</b>　{e.item.method}
                <p>{e.item.reason}</p>
                <button type="button" onClick={() => onInspect(e.item)}>
                  回到评论判定
                </button>
              </article>
            ) : (
              <article key={e.key}>
                <small>
                  {e.kind} · {e.number}
                </small>
                <h4>{e.title}</h4>
                <b style={{ color: role.color }}>{e.status}</b>
                <p>
                  创建　{timeLabel(e.created)}
                  <br />
                  更新　{timeLabel(e.at)}
                </p>
                {e.attempts != null && <small>执行记录 {e.attempts} 次</small>}
              </article>
            ),
          )}
          {list.length > limit && (
            <button type="button" onClick={() => setLimit((n) => n + 40)}>
              加载更多
            </button>
          )}
        </div>
      </section>
    </div>
  );
}
export default function LeadRadar({
  rows,
  accounts,
  queue,
  initialPlatform,
  initialAccount,
  error,
  onClose,
  onInspect,
}) {
  const dialog = useRef(null);
  const tasks = useTasks();
  const [platform, setPlatform] = useState(initialPlatform);
  const [account, setAccount] = useState(initialAccount);
  const [selection, show] = useState(null);
  const [selected, choose] = useState("");
  const [freeze, hold] = useState(null);
  const [speed, pace] = useState(1);
  const [full, setFull] = useState(false);
  const [notice, notify] = useState("");
  const [now, tick] = useState(Date.now);
  useEffect(() => {
    const host = dialog.current;
    host.showModal();
    const sync = () => setFull(document.fullscreenElement === host.firstElementChild);
    const timer = setInterval(() => tick(Date.now()), 30000);
    document.addEventListener("fullscreenchange", sync);
    return () => {
      clearInterval(timer);
      document.removeEventListener("fullscreenchange", sync);
      host.close();
    };
  }, []);
  // Anchor each graph to the same newly loaded snapshot as the counters.
  const snapshotTime = useMemo(() => Date.now(), [rows, queue, tasks, now]);
  const snap = freeze || { rows, accounts, queue, tasks, now: snapshotTime };
  const page = snap.tasks.page;
  const work = useMemo(() => normalizedTasks(page?.items || [], snap.queue), [page, snap.queue]);
  const group = useMemo(() => groupTasks(work), [work]);
  const model = useMemo(() => comments(snap.rows, platform, account), [snap.rows, platform, account]);
  const complete = work.filter((t) => t.state === "done").length;
  const ratio = work.length ? Math.round((1000 * complete) / work.length) / 10 : 0;
  const chosen = work.find((r) => r.key === selected) || work.find((t) => t.state === "active") || work[0];
  const open = (bin) => show({ bin });
  function pick(g) {
    choose(g.focus?.key || "");
    show({ role: g.index });
  }
  async function toggleFull() {
    notify("");
    try {
      if (full) await document.exitFullscreen();
      else await dialog.current.firstElementChild.requestFullscreen();
    } catch {
      notify("当前窗口不支持全屏");
    }
  }
  const delayed = !!error || snap.tasks.failed;
  const paused = !!freeze;
  const title = page?.next_cursor ? "近 100 项 · 在途 · 跟进" : "任务与跟进";
  return createPortal(
    <dialog
      ref={dialog}
      className="ops-dialog"
      aria-label="获客雷达"
      onCancel={(e) => {
        e.preventDefault();
        if (selection) show(null);
        else onClose();
      }}
    >
      <div className="ops-shell">
        <div
          className={"ops-board" + (paused ? " paused" : "")}
          style={{ "--beat": 2 / speed + "s" }}
          inert={selection ? true : undefined}
        >
          <div className="ops-top">
            <h2>
              <Mascot index={13} />
              AGENT OPS <span>数字战术大屏</span>
            </h2>
            <div className="op-state">
              <b>{paused ? "已暂停显示" : delayed ? "更新异常" : !page ? "正在读取" : "实时更新"}</b>
              <span>
                {notice || (delayed ? (page ? "保留上次数据" : "任务读取失败") : "任务中心 · 14 个业务工位")}
              </span>
            </div>
            <div className="op-kpi" title={title + "中的已完成项，取消不算完成"}>
              <b>已完成</b> {page ? complete + " / " + work.length : "—"}
              <div>
                <i style={{ width: ratio + "%" }} />
              </div>
              {work.length ? ratio + "%" : "—"}
            </div>
            <div className="op-controls">
              <button
                type="button"
                title="调整动画速度"
                onClick={() => pace((v) => (v === 1 ? 2 : v === 2 ? 0.5 : 1))}
              >
                ×{speed}
              </button>
              <button
                type="button"
                aria-pressed={paused}
                title="仅暂停画面，不控制任务"
                onClick={() => hold(paused ? null : snap)}
              >
                {paused ? "继续" : "暂停"}
              </button>
              {document.fullscreenEnabled && (
                <button type="button" onClick={toggleFull}>
                  {full ? "退出全屏" : "全屏"}
                </button>
              )}
              <button type="button" onClick={onClose}>
                关闭
              </button>
            </div>
            <Time />
          </div>
          <div className="op-grid">
            {group.map((g) => (
              <InfoCard
                key={g.key}
                role={g}
                onClick={() => pick(g)}
                unknown={!page && g.index !== 11 ? (snap.tasks.failed ? "failed" : "loading") : false}
              />
            ))}
          </div>
          <div className="op-main">
            <Office group={group} work={work} now={snap.now} pick={pick} />
            <div className="op-live">
              <Flywheel
                model={model}
                busy={group[13].active > 0}
                paused={paused || !!selection}
                speed={speed}
                {...{ platform, setPlatform, account, setAccount }}
                accounts={snap.accounts}
                inspect={open}
              />
              <Feed work={work} pick={(t) => choose(t.key)} title={title} failed={snap.tasks.failed} />
            </div>
          </div>
          <div className="op-lower">
            <Analysis model={model} open={open} now={snap.now} />
            <Decisions model={model} open={open} />
            <Focus task={chosen} onOpen={() => show({ role: chosen.role, key: chosen.key })} />
          </div>
        </div>
        {selection && (
          <Panel
            selection={selection}
            group={group}
            model={model}
            onBack={() => show(null)}
            onInspect={onInspect}
          />
        )}
      </div>
    </dialog>,
    document.body,
  );
}
