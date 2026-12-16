import "./radar.css";
import Studio from "./studio/Studio";
import { owner } from "./studio/model";
import { laneOf } from "./weaver/records";
import { useEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { api } from "../api";
import { mountArt, anchor } from "./scene";
import {
  taskSnapshot,
  customerSnapshot,
  trend,
  channels,
  states,
  stages,
  clock,
  dateTime,
  timeMs,
} from "./records";
import atlas from "./assets/crystal.png";

const icons = import.meta.glob("./assets/*.svg", { eager: true, import: "default", query: "?url" });
function Icon({ name }) {
  return (
    <i
      className="flow-icon"
      aria-hidden="true"
      style={{ "--icon": 'url("' + icons["./assets/" + name + ".svg"] + '")' }}
    />
  );
}
const Empty = ({ icon, text }) => (
  <div className="flow-empty">
    <Icon name={icon} />
    <span>{text}</span>
  </div>
);
function useJournal() {
  const [result, setResult] = useState({ loaded: false, items: [], failed: false, at: null });
  useEffect(() => {
    const controller = new AbortController();
    let timer,
      fetching = false;
    async function read() {
      if (fetching || controller.signal.aborted) return;
      clearTimeout(timer);
      fetching = true;
      try {
        if (document.hidden) return;
        const page = await api("/acquisition/overview", {
          headers: { "X-Lead-Workspace": "1" },
          signal: AbortSignal.any([controller.signal, AbortSignal.timeout(20000)]),
        });
        if (!Array.isArray(page.items)) throw Error("任务记录格式错误");
        if (!controller.signal.aborted)
          setResult({ loaded: true, items: page.items, failed: false, at: Date.now() });
      } catch {
        if (!controller.signal.aborted) setResult((old) => ({ ...old, failed: true }));
      } finally {
        fetching = false;
        if (!controller.signal.aborted) timer = setTimeout(read, 5000);
      }
    }
    read();
    document.addEventListener("visibilitychange", read);
    return () => {
      controller.abort();
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", read);
    };
  }, []);
  return result;
}
function StageIcon({ i }) {
  return (
    <span
      className="flow-gem"
      style={{
        backgroundImage: "url(" + atlas + ")",
        backgroundPosition: (i % 3) * 50 + "% " + Math.floor(i / 3) * 100 + "%",
      }}
      aria-hidden="true"
    />
  );
}
function syncMessage(loaded) {
  return loaded ? "按当前环节归类 · 点击查看任务" : "等待任务数据";
}
function StageScene({ snapshot, paused, loaded, open }) {
  const canvas = useRef(null),
    scene = useRef({});
  scene.current = { running: snapshot.groups.map((g) => g.active > 0), frozen: paused };
  useEffect(() => mountArt(canvas.current, () => scene.current), []);
  return (
    <section className="flow-hero" aria-label="工作台任务概览">
      <div className="flow-summary">
        <button
          type="button"
          className="flow-all"
          onClick={() => open({ tasks: true, title: "全部任务" })}
          disabled={!loaded}
        >
          <span>
            全部任务 <Icon name="caret-right" />
          </span>
          <b>{loaded ? snapshot.ordered.length : "—"}</b>
        </button>
        {snapshot.filters.map((f) => (
          <button
            type="button"
            key={f.id}
            disabled={!loaded}
            style={{ "--tint": f.color }}
            onClick={() => open({ status: f.id, title: f.label })}
          >
            <span>
              <Icon name={f.icon} />
              {f.label}
            </span>
            <b>{loaded ? f.records.length : "—"}</b>
          </button>
        ))}
      </div>
      <div className="flow-panorama">
        <canvas ref={canvas} aria-hidden="true" />
        {snapshot.groups.map((g, i) => {
          const [x, y] = anchor(i);
          const status = g.active
            ? "执行中 " + g.active
            : g.attention
              ? "需处理 " + g.attention
              : g.waiting
                ? "等待中 " + g.waiting
                : g.records.length
                  ? "已记录 " + g.records.length
                  : "暂无任务";
          return (
            <button
              type="button"
              className={"flow-stage" + (g.active ? " is-active" : "")}
              key={g.id}
              style={{ "--tint": g.hue, left: x * 100 + "%", top: y * 100 + "%" }}
              disabled={!loaded}
              aria-label={g.label + " · " + (loaded ? status : "等待数据")}
              title={g.note}
              onClick={() => open({ stage: g.id, title: g.label, sub: g.note })}
            >
              <StageIcon i={i} />
              <span className="flow-stage-label">
                <strong>{g.label}</strong>
                <small>{loaded ? status : "—"}</small>
              </span>
            </button>
          );
        })}
      </div>
      <div className="flow-caption">
        <span>{syncMessage(loaded)}</span>
        {snapshot.other.length > 0 && (
          <button type="button" onClick={() => open({ stage: "other", title: "未分类任务" })}>
            未分类 {snapshot.other.length} 项 <Icon name="caret-right" />
          </button>
        )}
      </div>
    </section>
  );
}
function Journal({ snapshot, now, loaded, failed, open }) {
  const [showBars, setBars] = useState(false);
  const bins = useMemo(() => trend(snapshot.ordered, now), [snapshot, now]);
  const max = Math.max(1, ...bins.map((b) => b.items.length));
  return (
    <section className="flow-block flow-journal">
      <div className="flow-block-title">
        <h3>任务动态</h3>
        <div className="flow-seg">
          <button type="button" aria-pressed={!showBars} onClick={() => setBars(false)}>
            最近更新
          </button>
          <button type="button" aria-pressed={showBars} onClick={() => setBars(true)}>
            近 24 小时
          </button>
        </div>
      </div>
      {!loaded ? (
        <Empty icon="clock" text={failed ? "任务读取失败" : "正在读取任务"} />
      ) : showBars ? (
        <div className="flow-chart">
          <p>按最后更新时间 · {bins.reduce((n, b) => n + b.items.length, 0)} 项</p>
          <div>
            {bins.map((b) => (
              <button
                type="button"
                key={b.time}
                disabled={!b.items.length}
                title={dateTime(b.time) + " · " + b.items.length + " 项"}
                aria-label={clock(b.time, false) + " 更新 " + b.items.length + " 项"}
                onClick={() => open({ hour: b.time, title: dateTime(b.time) + " 更新" })}
              >
                <i style={{ height: (100 * b.items.length) / max + "%" }} />
              </button>
            ))}
          </div>
          <footer>
            {[0, 6, 12, 18, 23].map((i) => (
              <span key={i}>{clock(bins[i].time, false)}</span>
            ))}
          </footer>
        </div>
      ) : snapshot.ordered.length === 0 ? (
        <Empty icon="tray" text="暂无任务记录" />
      ) : (
        <div className="flow-rows">
          {snapshot.ordered.slice(0, 8).map((t) => {
            const stage = stages.findIndex((s) => s.id === t.stage);
            const badge = states.find((s) => s.id === t.statusId);
            return (
              <button type="button" key={t.key} onClick={() => open({ record: t.key, title: "任务详情" })}>
                {stage >= 0 ? <StageIcon i={stage} /> : <Icon name="tray" />}
                <span className="flow-ellipsis" title={t.title}>
                  {t.title}
                </span>
                <span className="flow-ellipsis" title={t.status} style={{ color: badge.color }}>
                  {t.status}
                </span>
                <time>{dateTime(t.at)}</time>
              </button>
            );
          })}
        </div>
      )}
      <button
        type="button"
        className="flow-text"
        disabled={!loaded}
        onClick={() => open({ tasks: true, title: "全部任务" })}
      >
        查看全部任务 <Icon name="arrow-up-right" />
      </button>
    </section>
  );
}
function Engagement({ model, open }) {
  return (
    <div className="flow-engagement">
      <section className="flow-intents">
        <div className="flow-block-title">
          <h3>评论意向</h3>
          <button
            className="flow-text"
            type="button"
            aria-label="查看全部评论"
            onClick={() => open({ all: true, title: "全部评论" })}
          >
            全部评论 · {model.comments.length}
            <Icon name="arrow-up-right" />
          </button>
        </div>
        <div className="flow-intent-rows">
          {model.intents.map((i) => (
            <button
              key={i.name}
              type="button"
              style={{ "--tint": i.tone }}
              aria-label={"查看" + i.name}
              onClick={() => open({ intent: i.name, title: i.name })}
            >
              <span>{i.name}</span>
              <span className="flow-meter">
                <i
                  style={{
                    width: (model.comments.length ? (i.rows.length / model.comments.length) * 100 : 0) + "%",
                  }}
                />
              </span>
              <b>{i.rows.length}</b>
            </button>
          ))}
        </div>
      </section>
      <section className="flow-follow">
        <div className="flow-block-title">
          <h3>跟进进度</h3>
          <small>按评论统计</small>
        </div>
        <div className="flow-quadrants">
          {model.follow.map((f) => (
            <button type="button" key={f.name} onClick={() => open({ follow: f.name, title: f.name })}>
              <span>{f.name}</span>
              <b>{f.rows.length}</b>
            </button>
          ))}
        </div>
        <button className="flow-text" type="button" onClick={() => open({ queue: true, title: "跟进队列" })}>
          跟进队列 · {model.actions.length} <Icon name="arrow-up-right" />
        </button>
      </section>
    </div>
  );
}
function Details({ pick, snapshot, model, back, inspect }) {
  const [limit, showMore] = useState(40);
  let entries;
  let type = "task";
  if (pick.queue) {
    type = "queue";
    entries = model.actions;
  } else if (pick.lane != null || pick.intent || pick.all || pick.follow) {
    type = "comment";
    entries = model.comments.filter(
      (row) =>
        (pick.lane == null || laneOf(row.intent) === pick.lane) &&
        (!pick.intent || row.intent === pick.intent) &&
        (!pick.follow || row.stage === pick.follow),
    );
  } else {
    entries = snapshot.ordered.filter(
      (t) =>
        (pick.actor == null || pick.actor === owner(t)) &&
        (!pick.actors || pick.actors.includes(owner(t))) &&
        (!pick.stage || pick.stage === t.stage) &&
        (!pick.status || pick.status === t.statusId) &&
        (!pick.record || pick.record === t.key) &&
        (pick.hour == null || (t.at != null && t.at >= pick.hour && t.at < pick.hour + 3600000)),
    );
  }
  return (
    <div
      className="flow-shade"
      onClick={(e) => {
        if (e.target === e.currentTarget) back();
      }}
    >
      <section role="region" aria-label={pick.title + "明细"} className="flow-sheet">
        <div className="flow-block-title">
          <h3>
            {pick.title} · {entries.length}
          </h3>
          <button type="button" autoFocus onClick={back}>
            返回全景 <Icon name="x" />
          </button>
        </div>
        {pick.sub && <p>{pick.sub}</p>}
        <div className="flow-details">
          {!entries.length && <Empty icon="tray" text="暂无记录" />}
          {entries.slice(0, limit).map((e) =>
            type === "comment" ? (
              <article key={e.id}>
                <small>
                  {channels[e.platform]} · {e.account} · {e.source} · {dateTime(timeMs(e.created_at))}
                </small>
                <h4>{e.text}</h4>
                <p>
                  {e.intent} · {e.method} · {e.stage}
                </p>
                <p>{e.reason}</p>
                <button type="button" className="flow-text" onClick={() => inspect(e)}>
                  回到评论判定
                </button>
              </article>
            ) : type === "queue" ? (
              <article key={e.id}>
                <h4>
                  {channels[e.platform]} · {e.channel}
                </h4>
                <p>
                  {e.status} · {dateTime(e.at)}
                </p>
              </article>
            ) : (
              <article key={e.key}>
                <small>
                  {e.kind} · {e.number}
                </small>
                <h4>{e.title}</h4>
                <p>
                  {stages.find((s) => s.id === e.stage)?.label || "未分类"} · {e.status}
                </p>
                <small>
                  创建 {dateTime(timeMs(e.created))}　更新 {dateTime(timeMs(e.updated))}
                </small>
              </article>
            ),
          )}
          {limit < entries.length && (
            <button type="button" className="flow-text" onClick={() => showMore((n) => n + 40)}>
              继续加载
            </button>
          )}
        </div>
      </section>
    </div>
  );
}
export default function LeadRadar({
  rows,
  queue,
  accounts,
  initialPlatform,
  initialAccount,
  error,
  onClose,
  onInspect,
  onSpider,
}) {
  const dialog = useRef(null);
  const [studio, showStudio] = useState(true);
  const [paused, freeze] = useState(null),
    [platform, setPlatform] = useState(initialPlatform),
    [account, setAccount] = useState(initialAccount);
  const [pick, open] = useState(null),
    [full, setFull] = useState(false),
    [notice, notify] = useState("");
  const journal = useJournal();
  const live = paused || { journal, rows, queue, accounts, error };
  const snap = useMemo(() => taskSnapshot(live.journal.items), [live.journal.items]);
  const leads = useMemo(
    () => customerSnapshot(live.rows, live.queue, platform, account),
    [live.rows, live.queue, platform, account],
  );
  const options = live.accounts.filter((a) => !platform || platform === a.platform);
  const sync = live.journal;
  const status = paused
    ? "已暂停显示"
    : live.error && sync.failed
      ? "数据刷新失败"
      : live.error
        ? "评论刷新失败"
        : sync.failed
          ? "任务刷新失败"
          : sync.loaded
            ? "实时更新"
            : "正在同步";
  useEffect(() => {
    const host = dialog.current;
    host.showModal();
    const syncFull = () => setFull(document.fullscreenElement === host.firstElementChild);
    document.addEventListener("fullscreenchange", syncFull);
    return () => {
      document.removeEventListener("fullscreenchange", syncFull);
      host.close();
    };
  }, []);
  async function toggleFull() {
    notify("");
    try {
      if (full) await document.exitFullscreen();
      else await dialog.current.firstElementChild.requestFullscreen();
    } catch {
      notify("当前窗口不支持全屏");
    }
  }
  const filters = (
    <>
      <select
        aria-label="评论平台"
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
      <select aria-label="评论账号" value={account} onChange={(e) => setAccount(e.target.value)}>
        <option value="">全部账号</option>
        <option value=":local">未绑定账号</option>
        {options.map((a) => (
          <option key={a.id} value={a.id}>
            {channels[a.platform]} · {a.name} · {a.id.slice(-5)}
          </option>
        ))}
        {account && account !== ":local" && !options.some((a) => a.id === account) && (
          <option value={account}>原账号</option>
        )}
      </select>
    </>
  );
  const tools = (
    <>
      {notice && <small>{notice}</small>}
      {document.fullscreenEnabled && (
        <button type="button" title={full ? "退出全屏" : "全屏"} onClick={toggleFull}>
          <Icon name={full ? "arrows-in-simple" : "arrows-out-simple"} />
        </button>
      )}
      <button type="button" title="关闭" aria-label="关闭" onClick={onClose}>
        <Icon name="x" />
      </button>
    </>
  );
  return createPortal(
    <dialog
      ref={dialog}
      aria-label="运营全景"
      className="overview-dialog"
      onCancel={(e) => {
        e.preventDefault();
        if (pick) open(null);
        else onClose();
      }}
    >
      <div className="flow-shell">
        {studio ? (
          <Studio
            key={JSON.stringify([platform, account])}
            snapshot={snap}
            leads={leads}
            loaded={sync.loaded}
            status={status}
            failed={sync.failed || live.error}
            covered={!!pick}
            open={open}
            details={() => showStudio(false)}
            filters={filters}
            tools={<div className="flow-tools">{tools}</div>}
            zoom={() => onSpider(platform, account)}
          />
        ) : (
          <div className="flow-layout" inert={pick ? true : undefined}>
            <header className="flow-header">
              <div className="flow-brand">
                <img src="./brand/superip-128.png" alt="" />
                超级 IP <span>运营全景</span>
              </div>
              <div
                className={"flow-sync" + (sync.failed || live.error ? " fail" : paused ? " frozen" : "")}
                role="status"
              >
                <Icon name="broadcast" />
                <span>{status}</span>
                {sync.at && <time title="最近成功读取任务的时间">{clock(sync.at)}</time>}
              </div>
              <div className="flow-tools">
                <button
                  type="button"
                  title="返回 AI 传媒总部"
                  aria-label="返回 AI 传媒总部"
                  onClick={() => {
                    freeze(null);
                    showStudio(true);
                  }}
                >
                  <Icon name="broadcast" />
                </button>
                <button
                  type="button"
                  disabled={!sync.loaded}
                  aria-label={paused ? "继续" : "暂停"}
                  title="仅暂停显示，不控制任务"
                  onClick={() => freeze(paused ? null : live)}
                >
                  <Icon name={paused ? "play" : "pause"} />
                </button>
                {tools}
              </div>
            </header>
            <StageScene
              snapshot={snap}
              paused={!!paused || !!pick || sync.failed}
              loaded={sync.loaded}
              open={open}
            />
            <div className="flow-bottom">
              <Journal snapshot={snap} now={sync.at} loaded={sync.loaded} failed={sync.failed} open={open} />
              <section className="flow-block flow-audience">
                <div className="flow-filters">
                  <h3>获客分析</h3>
                  {filters}
                </div>
                <Engagement model={leads} open={open} />
              </section>
            </div>
          </div>
        )}
        {pick && (
          <Details pick={pick} snapshot={snap} model={leads} back={() => open(null)} inspect={onInspect} />
        )}
      </div>
    </dialog>,
    document.body,
  );
}
