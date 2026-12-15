import { useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { records, channelName, frame } from "./records";
import { position, rowY, W, H, render, prepare } from "./scene";
import { clamp, colors, moment, timecode } from "./stream";
import "./radar.css";

const files = import.meta.glob(
  "./assets/{arrow0,arrow1,arrow2,body,limbs,pointer,play,pause,chevron}.{svg,png}",
  { eager: true, import: "default", query: "?url" },
);
const platforms = ["douyin", "xhs"];
let loading;
function artwork() {
  if (!loading) {
    const entries = [...Object.entries(files), ["logo.png", "./brand/superip-128.png"]];
    loading = Promise.all(
      entries.map(async ([file, url]) => {
        const image = new Image();
        image.src = url;
        await image.decode();
        return [file.split("/").pop().split(".")[0], image];
      }),
    )
      .then(Object.fromEntries)
      .catch((error) => {
        loading = null;
        throw error;
      });
  }
  return loading;
}

function Player({ data, platform, onPlatform, onOpen, covered }) {
  const canvas = useRef(null),
    seek = useRef(null),
    list = useRef(null);
  const [playing, setPlaying] = useState(() => !matchMedia("(prefers-reduced-motion: reduce)").matches);
  const [speed, setSpeed] = useState(1),
    [failure, setFailure] = useState(false),
    [ready, setReady] = useState(false);
  const timer = useRef({ t: 0, dirty: true, scrubbing: false, hover: "" });
  const clock = timer.current;
  const show = (delta) => Object.assign(clock, delta, { dirty: true });
  const jump = (t) => show({ t: clamp(t, 0, data.duration) });
  const restart = () => {
    jump(0);
    setPlaying(true);
  };
  const toggle = () => {
    if (!playing && clock.t >= data.duration) jump(0);
    setPlaying(!playing);
  };
  const changeSpeed = () => setSpeed((v) => (v === 1 ? 1.5 : v === 1.5 ? 2 : v === 2 ? 0.5 : 1));
  useLayoutEffect(() => {
    const newest = data.moves.at(-1)?.item?.id;
    if (clock.newest !== newest) {
      clock.newest = newest;
      if (clock.ended || clock.playing) {
        const last = data.moves.findIndex((e) => e.item?.id === clock.lastSeen);
        clock.t = last < 0 ? 0 : (data.moves[last + 1]?.start ?? 0);
        setPlaying(true);
        clock.ended = false;
      }
      clock.lastSeen = newest;
    }
    show({
      data,
      speed,
      playing,
      covered,
      filter: channelName(platform),
      t: Math.min(clock.t, data.duration),
    });
  }, [data, speed, playing, covered, platform]);
  useLayoutEffect(() => {
    let disposed = false,
      id,
      cache,
      images,
      previous = 0;
    const view = canvas.current,
      ctx = view.getContext("2d", { alpha: false });
    const resize = () => {
      const rect = view.getBoundingClientRect();
      const scale = clamp((Math.max(rect.width, rect.height) * devicePixelRatio) / W, 0.75, 1.55);
      const width = Math.round(W * scale),
        height = Math.round(H * scale);
      if (cache && view.width === width && view.height === height) return;
      view.width = width;
      view.height = height;
      ctx.setTransform(width / W, 0, 0, height / H, 0, 0);
      cache = prepare(document.createElement("canvas"), scale);
      show({});
    };
    const tick = (now) => {
      if (disposed) return;
      id = requestAnimationFrame(tick);
      if (document.hidden || clock.covered || !images) {
        previous = 0;
        return;
      }
      if (!clock.dirty && (!clock.playing || clock.scrubbing || now - previous < 31)) return;
      const delta = previous ? Math.min(150, now - previous) / 1000 : 0;
      previous = now;
      const d = clock.data;
      if (clock.playing && !clock.scrubbing) {
        clock.t += delta * clock.speed;
        if (clock.t >= d.duration) {
          if (d.demo) clock.t %= d.duration;
          else {
            clock.t = d.duration;
            clock.ended = true;
            clock.playing = false;
            setPlaying(false);
          }
        }
      }
      const m = render(ctx, images, cache, d, clock.t, clock);
      seek.current.value = String(clock.t);
      seek.current.setAttribute("aria-valuetext", timecode(clock.t));
      list.current.dataset.offset = String(m.offset);
      clock.dirty = false;
    };
    const observer = new ResizeObserver(resize);
    observer.observe(view);
    artwork()
      .then((a) => {
        if (disposed) return;
        images = a;
        resize();
        setReady(true);
        id = requestAnimationFrame(tick);
      })
      .catch(() => {
        if (!disposed) setFailure(true);
      });
    return () => {
      disposed = true;
      cancelAnimationFrame(id);
      observer.disconnect();
    };
  }, []);
  useEffect(() => {
    const handle = (e) => {
      if (
        covered ||
        e.altKey ||
        e.ctrlKey ||
        e.metaKey ||
        ["BUTTON", "SELECT", "INPUT"].includes(e.target.tagName)
      )
        return;
      if (e.code === "Space") {
        e.preventDefault();
        toggle();
      }
      if (e.key === "ArrowLeft" || e.key === "ArrowRight") {
        e.preventDefault();
        jump(clock.t + (e.key === "ArrowRight" ? 1 : -1));
      }
    };
    document.addEventListener("keydown", handle);
    return () => document.removeEventListener("keydown", handle);
  });
  function hit(id, title, box, click, props = {}) {
    return (
      <button
        type="button"
        key={id}
        aria-label={title}
        title={title}
        className="radar-hit"
        style={position(...box)}
        onClick={click}
        onPointerEnter={() => show({ hover: id })}
        onPointerLeave={() => show({ hover: "" })}
        {...props}
      />
    );
  }
  function snapshot() {
    return data.demo ? moment(data, clock.t) : frame(data, clock.t);
  }
  const hitHeight = Math.min(514, 5 + 42.5 * data.rows.length);
  function rowAt(event) {
    const rect = list.current.getBoundingClientRect();
    const u = matchMedia("(orientation:portrait)").matches
      ? 1 - (event.clientX - rect.left) / rect.width
      : (event.clientY - rect.top) / rect.height;
    return clamp(
      Math.round((136 + u * hitHeight - rowY(0, 0)) / 42.5 + Number(list.current.dataset.offset || 0)),
      0,
      data.rows.length - 1,
    );
  }
  function openLane(i) {
    const entries = snapshot()
      .done.filter((e) => i === undefined || e.type === i)
      .reverse();
    onOpen({ title: data.labels[i] || "全部评论", entries });
  }
  if (failure) return <div className="radar-empty">画面资源加载失败，请关闭后重试。</div>;
  return (
    <>
      {!ready && <span className="radar-loading">正在加载画面…</span>}
      <canvas ref={canvas} aria-label={data.demo ? "模拟回放" : "本机记录回放"} />
      {hit("stream", "查看全部平台", [28, 70, 146, 62], () => onPlatform(""))}
      {platforms.map((key, i) =>
        hit(
          "filter" + i,
          channelName(key),
          [i === 0 ? 185 : 275, 74, i === 0 ? 69 : 88, 58],
          () => onPlatform(platform === key ? "" : key),
          { "aria-pressed": platform === key },
        ),
      )}
      {hit(
        "comment",
        "查看评论判定依据",
        [23, 136, 363, hitHeight],
        (e) => {
          const entry = data.rows[e.detail ? rowAt(e) : snapshot().current.row];
          onOpen({ title: "评论判定", entries: [entry] });
        },
        { ref: list, onPointerMove: (e) => show({ hover: "row" + rowAt(e) }) },
      )}
      {data.labels.map((label, i) =>
        hit("lane" + i, "查看" + label, [1320, 100 + 201 * i, 350, 145], () => openLane(i)),
      )}
      {hit("total", "查看全部评论", [1468, 719, 204, 135], () => openLane())}
      {hit("toggle", playing ? "暂停" : "播放", [15, 857, 86, 81], toggle)}
      <input
        type="range"
        aria-label="回放进度"
        className="radar-seek"
        ref={seek}
        min={0}
        max={data.duration}
        step={0.01}
        defaultValue={0}
        style={position(284, 859, 1248, 74)}
        onInput={(e) => jump(+e.target.value)}
        onPointerDown={(e) => {
          clock.scrubbing = true;
          e.currentTarget.setPointerCapture(e.pointerId);
        }}
        onLostPointerCapture={() => {
          clock.scrubbing = false;
        }}
      />
      {hit("speed", "切换倍速", [1533, 857, 137, 82], changeSpeed)}
      {hit("restart", "从头回放", [99, 860, 169, 78], restart)}
      {!data.demo && (
        <span className="radar-caption">
          最近 {data.moves.length} 条回放 · 统计全部 {data.all.length} 条
        </span>
      )}
    </>
  );
}

function Details({ detail, demo, onClose, onInspect, rows }) {
  const [limit, more] = useState(40);
  const current = useMemo(() => new Map(demo ? [] : rows.map((r) => [r.id, r])), [rows, demo]);
  const entries = detail.entries.filter((row) => demo || current.has(row.item.id));
  return (
    <div
      className="radar-backdrop"
      onClick={(e) => {
        if (e.target === e.currentTarget) onClose();
      }}
    >
      <div className="radar-drawer" role="region" aria-label="评论详情">
        <header>
          <strong>
            {detail.title} · {entries.length}
          </strong>
          <button type="button" autoFocus onClick={onClose}>
            返回雷达
          </button>
        </header>
        <div className="radar-items">
          {entries.length === 0 && <p>当前没有此类评论。</p>}
          {entries.slice(0, limit).map((entry) => {
            const item = demo ? null : current.get(entry.item.id);
            return (
              <article key={item?.id ?? entry.id}>
                <small>
                  {entry.channel} · {demo ? "模拟评论" : item.account + " · " + item.source}
                </small>
                <p>{item?.text ?? entry.text}</p>
                <b style={{ color: colors[entry.type] }}>
                  {item?.intent ?? ["高意向", "待复核", "普通互动"][entry.type]}
                </b>
                {item && (
                  <>
                    <p>
                      {item.method} · {item.reason}
                    </p>
                    <button type="button" onClick={() => onInspect(item)}>
                      回到评论判定
                    </button>
                  </>
                )}
              </article>
            );
          })}
          {entries.length > limit && (
            <button type="button" onClick={() => more((n) => n + 40)}>
              再看 40 条
            </button>
          )}
        </div>
      </div>
    </div>
  );
}

export default function LeadRadar({
  rows,
  accounts,
  initialPlatform,
  initialAccount,
  error,
  onClose,
  onInspect,
}) {
  const dialog = useRef(null);
  const [demo, setDemo] = useState(false),
    [detail, open] = useState(null);
  const [realPlatform, select] = useState(initialPlatform),
    [account, setAccount] = useState(initialAccount);
  const [demoPlatform, setDemoPlatform] = useState("");
  const platform = demo ? demoPlatform : realPlatform;
  const [full, setFull] = useState(false),
    [message, setMessage] = useState("");
  const data = useMemo(() => records(rows, platform, account, demo), [rows, platform, account, demo]);
  function changePlatform(value) {
    if (demo) setDemoPlatform(value);
    else {
      select(value);
      setAccount("");
    }
    open(null);
  }
  useEffect(() => {
    const host = dialog.current;
    host.showModal();
    const sync = () => setFull(document.fullscreenElement === host.firstElementChild);
    document.addEventListener("fullscreenchange", sync);
    return () => {
      document.removeEventListener("fullscreenchange", sync);
      host.close();
    };
  }, []);
  const fullscreen = async () => {
    setMessage("");
    if (full) await document.exitFullscreen();
    else await dialog.current.firstElementChild.requestFullscreen();
  };
  const selection = accounts.filter((a) => !platform || a.platform === platform);
  const empty = !data.rows.length;
  return createPortal(
    <dialog
      ref={dialog}
      className="capture-radar"
      aria-label="获客雷达"
      onCancel={(e) => {
        e.preventDefault();
        if (detail) open(null);
        else onClose();
      }}
    >
      <div className="radar-shell">
        <div className="radar-stage" inert={detail ? true : undefined}>
          {empty ? (
            <div className="radar-empty">
              <h2>获客雷达</h2>
              <p>当前范围还没有评论。可以切换平台或账号，或返回智能获客开始采集。</p>
              <button type="button" onClick={() => setDemo(true)}>
                观看模拟回放
              </button>
            </div>
          ) : (
            <Player
              key={JSON.stringify([platform, account, demo])}
              data={data}
              platform={platform}
              onPlatform={changePlatform}
              covered={!!detail}
              onOpen={open}
            />
          )}
          <div className="radar-tools">
            {empty && (
              <select value={platform} aria-label="雷达平台" onChange={(e) => changePlatform(e.target.value)}>
                <option value="">全部平台</option>
                {platforms.map((p) => (
                  <option key={p} value={p}>
                    {channelName(p)}
                  </option>
                ))}
              </select>
            )}
            {!demo && (
              <select aria-label="雷达账号" value={account} onChange={(e) => setAccount(e.target.value)}>
                <option value="">全部账号</option>
                <option value=":local">未绑定账号</option>
                {selection.map((a) => (
                  <option key={a.id} value={a.id}>
                    {channelName(a.platform)} · {a.name} · {a.id.slice(-5)}
                  </option>
                ))}
                {account && account !== ":local" && !selection.some((a) => a.id === account) && (
                  <option value={account}>原账号</option>
                )}
              </select>
            )}
            <button type="button" aria-pressed={!demo} onClick={() => setDemo(false)}>
              本机记录
            </button>
            <button type="button" aria-pressed={demo} onClick={() => setDemo(true)}>
              模拟回放
            </button>
            {document.fullscreenEnabled && (
              <button
                type="button"
                onClick={() =>
                  fullscreen().catch(() => setMessage("当前窗口未允许全屏，可最大化工作台查看。"))
                }
              >
                {full ? "退出全屏" : "全屏"}
              </button>
            )}
            <button type="button" onClick={onClose}>
              关闭雷达
            </button>
          </div>
          {(message || (!demo && error)) && (
            <button type="button" className="radar-error" onClick={() => setMessage("")}>
              {message || "刷新失败，当前为上次读取的记录"}
            </button>
          )}
        </div>
        {detail && (
          <Details detail={detail} demo={demo} rows={rows} onClose={() => open(null)} onInspect={onInspect} />
        )}
      </div>
    </dialog>,
    document.body,
  );
}
