import { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import MediaPreview from "../MediaPreview";
import { productionAssetFile, type ProductionAsset } from "../production-api";
import "./director.css";

type Props = { reference?: ProductionAsset; src: string; start: number; duration: number };

function Comparison({
  reference,
  src,
  start,
  duration,
  close,
}: {
  reference: string;
  src: string;
  start: number;
  duration: number;
  close: () => void;
}) {
  const dialog = useRef<HTMLDialogElement>(null);
  const a = useRef<HTMLVideoElement>(null),
    b = useRef<HTMLVideoElement>(null);
  const epoch = useRef(0);
  const [audio, hear] = useState<"a" | "b" | "muted">("b");
  const [position, show] = useState(0);
  const [running, run] = useState(false);
  const [error, fail] = useState("");
  const [limit, setLimit] = useState(0);
  const offsets = [start, 0];
  const players = () => [a.current, b.current];
  function halt() {
    epoch.current++;
    for (const v of players()) v?.pause();
    run(false);
  }
  function ready() {
    const left = a.current,
      right = b.current;
    if (!left || !right || left.readyState < 1 || right.readyState < 1) return;
    const cap = Math.min(left.duration - start, right.duration, duration);
    if (!Number.isFinite(cap) || cap <= 0 || start < 0) {
      fail("两段视频没有可对比的时长，请核对原片和选段。");
      return;
    }
    setLimit(cap);
    left.currentTime = start;
    right.currentTime = 0;
  }
  function move(at: number) {
    const t = Math.max(0, Math.min(limit, at));
    players().forEach((v, i) => {
      if (v) v.currentTime = Math.min(v.duration, t + offsets[i]);
    });
    show(t);
  }
  async function toggle() {
    if (running) {
      halt();
      return;
    }
    if (!limit || !a.current || !b.current) return;
    fail("");
    const ticket = ++epoch.current;
    move(position >= limit - 0.015 ? 0 : position);
    run(true);
    try {
      await Promise.all([a.current.play(), b.current.play()]);
    } catch {
      if (ticket === epoch.current) {
        halt();
        fail("双屏播放中断，请重试或关闭对比后单独观看成片。");
      }
    }
  }
  function handleFailure() {
    halt();
    setLimit(0);
    fail("视频载入失败，请检查本机素材是否可用。");
  }
  useEffect(() => {
    const host = dialog.current;
    const left = a.current,
      right = b.current;
    host?.showModal();
    function onHide() {
      if (document.hidden) halt();
    }
    document.addEventListener("visibilitychange", onHide);
    return () => {
      document.removeEventListener("visibilitychange", onHide);
      epoch.current++;
      left?.pause();
      right?.pause();
      host?.close();
    };
  }, []);
  useEffect(() => {
    if (!running) return;
    let id = 0;
    function sync() {
      const left = a.current,
        right = b.current;
      if (!left || !right) return;
      const t = Math.max(0, right.currentTime);
      if (t >= limit || left.ended || right.ended || left.currentTime >= start + limit) {
        halt();
        move(limit);
        return;
      }
      if (!left.seeking && !right.seeking) {
        const delta = left.currentTime - (start + t);
        if (Math.abs(delta) > 0.09) left.currentTime = start + t;
        show(Math.floor(t * 100) / 100);
      }
      id = requestAnimationFrame(sync);
    }
    id = requestAnimationFrame(sync);
    return () => cancelAnimationFrame(id);
  }, [running, limit, start]);
  return createPortal(
    <dialog
      className="viral-compare"
      ref={dialog}
      aria-label="原片与成片对比"
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <div className="vd-heading">
        <h2>原片与成片对比</h2>
        <button type="button" onClick={close}>
          关闭对比
        </button>
      </div>
      <div className="vd-pair" data-video-comparison-group>
        <div>
          <h3>参考原片 · {start.toFixed(2)} 秒起</h3>
          <MediaPreview
            ref={a}
            src={reference}
            aria-label="对比原片"
            muted={audio !== "a"}
            preload="auto"
            playsInline
            onError={handleFailure}
            onLoadedMetadata={ready}
          />
        </div>
        <div>
          <h3>生成视频</h3>
          <MediaPreview
            ref={b}
            src={src}
            aria-label="对比成片"
            muted={audio !== "b"}
            preload="auto"
            playsInline
            onError={handleFailure}
            onLoadedMetadata={ready}
          />
        </div>
      </div>
      <div className="vd-sync">
        <button type="button" disabled={!limit} onClick={() => void toggle()}>
          {running ? "暂停对比" : "同步播放"}
        </button>
        <input
          aria-label="同步定位"
          type="range"
          min={0}
          max={limit || 1}
          disabled={!limit}
          step={0.01}
          value={position}
          onChange={(e) => move(e.currentTarget.valueAsNumber)}
        />
        <time>
          {position.toFixed(2)} / {limit.toFixed(2)} 秒
        </time>
        <select
          aria-label="对比声音"
          value={audio}
          onChange={(e) => hear(e.currentTarget.value as typeof audio)}
        >
          <option value="a">听原片</option>
          <option value="b">听成片</option>
          <option value="muted">全部静音</option>
        </select>
      </div>
      {error ? (
        <p role="alert" className="vd-warning">
          {error}
        </p>
      ) : (
        <p>{limit ? "按较短的可用时长同步播放，原片从选段起点开始。" : "正在读取两段视频…"}</p>
      )}
    </dialog>,
    document.body,
  );
}

export default function ViralCompare({ reference, src, start, duration }: Props) {
  const [expanded, setExpanded] = useState(false);
  const preview = useRef<HTMLVideoElement>(null);
  return (
    <>
      <MediaPreview ref={preview} controls preload="metadata" src={src} aria-label="生成视频" />
      {reference && reference.available !== false && (
        <>
          <button
            type="button"
            className="secondary vd-compare-open"
            onClick={() => {
              preview.current?.pause();
              setExpanded(true);
            }}
          >
            原片与成片对比
          </button>
          {expanded && (
            <Comparison
              key={reference.id + src + ":" + start + ":" + duration}
              reference={productionAssetFile(reference)}
              src={src}
              start={start}
              duration={duration}
              close={() => setExpanded(false)}
            />
          )}
        </>
      )}
    </>
  );
}
