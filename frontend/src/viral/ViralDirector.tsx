import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from "react";
import MediaPreview from "../MediaPreview";
import { productionAssetFile, type ProductionAsset } from "../production-api";
import type { ReplicaDraft, ViralBeat, ViralDirection, ViralMark } from "../replica-api";
import "./director.css";

type Props = {
  reference?: ProductionAsset;
  form: ReplicaDraft;
  disabled: boolean;
  onChange: (patch: Partial<ReplicaDraft>) => void;
  analysis?: ReactNode;
};
type Role = ViralMark["role"];
const roles: Record<Role, string> = {
  people: "人物",
  images: "服装",
  products: "商品",
  store: "背景",
  keep: "保留",
};
const empty: ViralDirection = { marks: [], beats: [], preserve: "", goal: "", cta: "", authorized: false };
const round = (seconds: number) => Math.round(seconds * 100) / 100;
const clamp = (n: number, min: number, max: number) => Math.max(min, Math.min(n, max));
const format = (n: number) =>
  String(Math.floor(n / 60)).padStart(2, "0") + ":" + (n % 60).toFixed(2).padStart(5, "0");
const index = (n: number) => String(n + 1).padStart(2, "0");
const roleKeys = Object.keys(roles) as Role[];

function TimeField({
  label,
  value,
  min = 0,
  max,
  disabled,
  set,
  whole = false,
}: {
  label: string;
  value: number;
  min?: number;
  max: number;
  disabled: boolean;
  set: (t: number) => void;
  whole?: boolean;
}) {
  const [pending, show] = useState<string | null>(null);
  return (
    <input
      type="number"
      min={min}
      max={max}
      step={whole ? 1 : 0.01}
      aria-label={label}
      disabled={disabled}
      value={pending ?? value}
      onChange={(event) => {
        const raw = event.currentTarget.value;
        const n = event.currentTarget.valueAsNumber;
        show(raw);
        if (Number.isFinite(n) && n >= min && n <= max && (!whole || Number.isInteger(n))) set(round(n));
      }}
      onBlur={(event) => {
        const n = event.currentTarget.valueAsNumber;
        if (!disabled && pending !== null && Number.isFinite(n) && max >= min) {
          const final = clamp(whole ? Math.round(n) : round(n), min, max);
          if (final !== value) set(final);
        }
        show(null);
      }}
      onKeyDown={(event) => {
        if (event.key === "Enter") {
          event.preventDefault();
          event.currentTarget.blur();
        }
      }}
    />
  );
}

type ClipProps = Omit<Props, "analysis"> & {
  direction: ViralDirection;
  setMarks: (next: ViralMark[]) => void;
  limit: number;
};
function Clip({ reference, form, disabled, onChange, direction, setMarks, limit }: ClipProps) {
  const player = useRef<HTMLVideoElement>(null);
  const [role, choose] = useState<Role>("people");
  const [elapsed, tick] = useState(form.start_seconds);
  const [playing, setPlaying] = useState(false);
  const [failed, setFailed] = useState(false);
  const [selected, select] = useState<number | null>(null);
  const [meta, setMeta] = useState<{ duration: number; ratio: number } | null>(null);
  const { start_seconds: start, duration_seconds: duration } = form;
  const end = round(start + duration);
  const total = meta?.duration || reference?.duration || 0;
  const maxDuration = total ? Math.min(limit, Math.floor(total - start + 0.00001)) : limit;
  const validity = total > 0 && end > total + 0.00001;
  const inside = (s: number) => s >= start && s <= end;
  const { marks } = direction;
  const [hint, setHint] = useState("");
  const ratio = meta?.ratio || 16 / 9;
  const enabled = !!meta && !failed;
  const clipOnly = useRef(false);
  const list = useRef<HTMLDivElement>(null);
  const aligned = marks.filter((m) => !inside(m.time)).length;
  function seek(t: number) {
    const v = player.current;
    if (!v || !enabled) return;
    v.pause();
    clipOnly.current = false;
    v.currentTime = clamp(t, 0, total);
    tick(v.currentTime);
    setHint("");
  }
  function play(only: boolean) {
    const v = player.current;
    if (!v || !enabled) return;
    setHint("");
    if (!only && !v.paused) {
      v.pause();
      return;
    }
    clipOnly.current = only;
    if (only) v.currentTime = start;
    else if (v.ended) v.currentTime = 0;
    void v.play().catch((e) => {
      if (e.name !== "AbortError") setHint("预览播放失败，请重试。");
    });
  }
  useEffect(() => {
    if (!playing) return;
    let id = 0;
    function frame() {
      const v = player.current;
      if (!v || v.paused) return;
      if (clipOnly.current && v.currentTime >= end) {
        v.pause();
        v.currentTime = Math.min(end, v.duration);
      } else id = requestAnimationFrame(frame);
    }
    id = requestAnimationFrame(frame);
    return () => cancelAnimationFrame(id);
  }, [playing, end]);
  function insert(event: MouseEvent<HTMLButtonElement>) {
    const v = player.current;
    if (!v || disabled || !enabled) return;
    const box = event.currentTarget.getBoundingClientRect();
    const t = round(v.currentTime);
    seek(t);
    if (!inside(t)) {
      setHint("当前位置在选段外，请调整片段起止位置。");
      return;
    }
    if (marks.length >= 12) {
      setHint("每段最多 12 个标记，请先删除不需要的标记。");
      return;
    }
    const x = event.detail === 0 ? 0.5 : clamp((event.clientX - box.left) / box.width, 0, 1);
    const y = event.detail === 0 ? 0.5 : clamp((event.clientY - box.top) / box.height, 0, 1);
    setMarks([...marks, { x: +x.toFixed(4), y: +y.toFixed(4), role, time: t, description: "" }]);
    select(marks.length);
    requestAnimationFrame(() => {
      if (list.current) list.current.scrollTop = list.current.scrollHeight;
    });
  }
  function edit(i: number, patch: Partial<ViralMark>) {
    setMarks(marks.map((m, n) => (n === i ? { ...m, ...patch } : m)));
  }
  function setStart(n: number) {
    onChange({ start_seconds: n });
    seek(n);
  }
  function setEnd(n: number) {
    const next = Math.round(n - start);
    if (next < 1 || next > limit || next > maxDuration) {
      setHint("结束位置超出允许范围，请调整起点或时长。");
      return;
    }
    onChange({ duration_seconds: next });
    seek(start + next);
  }
  const maxStart = total ? Math.floor(Math.max(0, total - 1) * 100) / 100 : 86400;
  return (
    <>
      <div className="vd-heading">
        <h2>选段与标记</h2>
        <span>最长 {limit} 秒</span>
      </div>
      {reference ? (
        <>
          <div className="vd-editor">
            <div className="vd-monitor">
              <div className="vd-viewport">
                <div
                  className="vd-frame"
                  style={{ aspectRatio: String(ratio), width: "min(100%, " + ratio * 326 + "px)" }}
                >
                  <MediaPreview
                    ref={player}
                    src={productionAssetFile(reference)}
                    playsInline
                    preload="auto"
                    aria-label="本次参考视频"
                    onLoadedMetadata={(e) => {
                      const v = e.currentTarget;
                      if (
                        !Number.isFinite(v.duration) ||
                        v.duration <= 0 ||
                        !v.videoWidth ||
                        !v.videoHeight
                      ) {
                        setFailed(true);
                        return;
                      }
                      setMeta({ duration: v.duration, ratio: v.videoWidth / v.videoHeight });
                      v.currentTime = Math.min(start, v.duration);
                      tick(v.currentTime);
                      setFailed(false);
                    }}
                    onPlay={() => setPlaying(true)}
                    onPause={() => setPlaying(false)}
                    onTimeUpdate={(e) => tick(e.currentTarget.currentTime)}
                    onError={() => {
                      setPlaying(false);
                      setFailed(true);
                    }}
                  />
                  <button
                    type="button"
                    className="vd-hit"
                    aria-label={"在画面上标记" + roles[role]}
                    title="点击画面放置标记"
                    disabled={disabled || !enabled}
                    onClick={insert}
                  />
                  {marks.map(
                    (m, i) =>
                      Math.abs(m.time - elapsed) <= 0.15 && (
                        <button
                          key={i}
                          type="button"
                          aria-label={"查看标记 " + (i + 1)}
                          className={
                            "vd-pin" + (m.role === "keep" ? " keep" : "") + (i === selected ? " current" : "")
                          }
                          style={{ left: m.x * 100 + "%", top: m.y * 100 + "%" }}
                          onClick={() => {
                            select(i);
                            seek(m.time);
                            list.current?.children[i]?.scrollIntoView({ block: "nearest" });
                          }}
                        >
                          {i + 1}
                        </button>
                      ),
                  )}
                </div>
                {failed && (
                  <span role="alert" className="vd-failure">
                    无法读取视频，请检查文件或换用可播放的 MP4。
                  </span>
                )}
              </div>
              <div className="vd-transport">
                <button
                  type="button"
                  disabled={!enabled}
                  onClick={() => play(false)}
                  aria-label={playing ? "暂停参考视频" : "播放参考视频"}
                >
                  {playing ? "Ⅱ" : "▶"}
                </button>
                <time>
                  {format(elapsed)} / {format(total)}
                </time>
                <button type="button" disabled={!enabled || validity} onClick={() => play(true)}>
                  预览选段
                </button>
              </div>
              <div className="vd-ruler">
                {total > 0 && (
                  <i style={{ left: (100 * start) / total + "%", width: (100 * duration) / total + "%" }} />
                )}
                <input
                  type="range"
                  aria-label="参考视频定位"
                  min={0}
                  max={total || 1}
                  step={0.01}
                  value={elapsed}
                  disabled={!enabled}
                  onChange={(e) => seek(e.currentTarget.valueAsNumber)}
                />
              </div>
              <div className="vd-transport vd-edges">
                <button
                  type="button"
                  disabled={disabled || !enabled || round(elapsed) > maxStart}
                  onClick={() => setStart(round(elapsed))}
                >
                  设为起点
                </button>
                <button
                  type="button"
                  disabled={disabled || !enabled || elapsed < start + 1}
                  onClick={() => setEnd(elapsed)}
                >
                  设为终点
                </button>
              </div>
            </div>
            <div className="vd-notes">
              <div className="vd-types" role="group" aria-label="标记类型">
                {roleKeys.map((id) => (
                  <button
                    type="button"
                    key={id}
                    aria-pressed={role === id}
                    disabled={disabled}
                    onClick={() => choose(id)}
                  >
                    {roles[id]}
                  </button>
                ))}
              </div>
              <p>选好类型后点击画面。标记用于提示模型，无法保证精确到像素。</p>
              <div className="vd-marklist" ref={list}>
                {marks.length === 0 && (
                  <div className="vd-hint">
                    例如，点选左侧人物的上衣，选择服装图。再用「保留」标出手中的商品。
                  </div>
                )}
                {marks.map((mark, i) => {
                  const missing = mark.role !== "keep" && !form.roles[mark.role].length;
                  return (
                    <div className={"vd-mark" + (selected === i ? " is-selected" : "")} key={i}>
                      <div className="vd-inline">
                        <button
                          type="button"
                          className="vd-jump"
                          title="定位到这一帧"
                          disabled={!enabled}
                          onClick={() => {
                            select(i);
                            seek(mark.time);
                          }}
                        >
                          {index(i)}
                        </button>
                        <select
                          aria-label={"标记 " + (i + 1) + " 类型"}
                          value={mark.role}
                          disabled={disabled}
                          onChange={(e) => edit(i, { role: e.currentTarget.value as Role })}
                        >
                          {roleKeys.map((id) => (
                            <option key={id} value={id}>
                              {roles[id]}
                            </option>
                          ))}
                        </select>
                        <TimeField
                          label={"标记 " + (i + 1) + " 时间（秒）"}
                          value={mark.time}
                          min={start}
                          max={end}
                          disabled={disabled}
                          set={(time) => {
                            edit(i, { time });
                            seek(time);
                          }}
                        />
                        <span>秒</span>
                        <button
                          type="button"
                          className="vd-delete"
                          aria-label={"删除标记 " + (i + 1)}
                          disabled={disabled}
                          onClick={() => {
                            select(null);
                            setMarks(marks.filter((_, n) => i !== n));
                          }}
                        >
                          ×
                        </button>
                      </div>
                      <input
                        aria-label={"标记 " + (i + 1) + " 描述"}
                        maxLength={160}
                        placeholder={
                          mark.role === "keep" ? "例如，保持瓶身标签不变" : "例如，只换左侧人物的外套"
                        }
                        value={mark.description}
                        disabled={disabled}
                        onChange={(e) => edit(i, { description: e.currentTarget.value })}
                      />
                      {!inside(mark.time) ? (
                        <small className="vd-warning">超出选段</small>
                      ) : (
                        missing && <small className="vd-warning">请添加{roles[mark.role]}图</small>
                      )}
                    </div>
                  );
                })}
              </div>
              {hint && (
                <p role="status" className="vd-warning">
                  {hint}
                </p>
              )}
            </div>
          </div>
        </>
      ) : (
        <p>先导入参考视频即可在画面上指定要替换或保留的元素。</p>
      )}
      <div className="vd-window">
        <label>
          片段起点（秒）
          <TimeField label="片段起点（秒）" value={start} max={maxStart} disabled={disabled} set={setStart} />
        </label>
        <label>
          制作时长（秒）
          <TimeField
            label="制作时长（秒）"
            value={duration}
            min={1}
            max={limit}
            whole
            disabled={disabled}
            set={(duration_seconds) => onChange({ duration_seconds })}
          />
        </label>
        <label>
          片段终点（秒）
          <TimeField
            label="片段终点（秒）"
            value={end}
            min={start + 1}
            max={start + Math.max(1, maxDuration)}
            disabled={disabled}
            set={setEnd}
          />
        </label>
      </div>
      <p>时长按整秒计算，终点会随之对齐。改变选段后请核对标记和下方分镜。</p>
      {validity && (
        <p role="alert" className="vd-warning">
          选段超过原片，请缩短时长或调整起点。
        </p>
      )}
      {aligned > 0 && (
        <p role="alert" className="vd-warning">
          有 {aligned} 个标记在选段之外，请调整时间或移除。
        </p>
      )}
    </>
  );
}

export default function ViralDirector({ form, reference, onChange, disabled, analysis }: Props) {
  const direction = form.direction ?? empty;
  const { beats } = direction;
  const duration = form.duration_seconds;
  const limit = form.recipe === "viral_story" ? 60 : 30;
  function patch(p: Partial<ViralDirection>) {
    onChange({ direction: { ...direction, ...p } });
  }
  function edit(i: number, update: Partial<ViralBeat>) {
    patch({ beats: beats.map((b, n) => (n === i ? { ...b, ...update } : b)) });
  }
  const last = beats.at(-1);
  function append() {
    const start = last?.end ?? 0;
    const end = Math.min(duration, round(start + 3));
    if (end > start) patch({ beats: [...beats, { start, end, visual: "", line: "" }] });
  }
  function split(i: number) {
    const beat = beats[i],
      at = round((beat.start + beat.end) / 2);
    if (at <= beat.start || at >= beat.end) return;
    patch({
      beats: [
        ...beats.slice(0, i),
        { ...beat, end: at },
        { start: at, end: beat.end, visual: "", line: "" },
        ...beats.slice(i + 1),
      ],
    });
  }
  const maxMode = form.recipe === "viral_max";
  return (
    <div className="viral-director">
      <section className="replica-panel vd-panel">
        {maxMode ? (
          <div className="vd-duration">
            <label>
              制作时长（秒）
              <TimeField
                label="制作时长（秒）"
                value={duration}
                min={1}
                max={limit}
                whole
                disabled={disabled}
                set={(duration_seconds) => onChange({ duration_seconds })}
              />
            </label>
            <span>以参考图为起点，最长 {limit} 秒。</span>
          </div>
        ) : (
          <Clip
            key={reference?.id ?? ""}
            {...{ form, reference, onChange, disabled, direction, limit }}
            setMarks={(marks) => patch({ marks })}
          />
        )}
        <div className="vd-heading vd-divider">
          <h2>创意要求</h2>
          <span>选填</span>
        </div>
        <div className="vd-brief">
          <label>
            这条视频想打动谁
            <input
              maxLength={300}
              disabled={disabled}
              value={direction.goal}
              placeholder="例如，第一次挑选手冲咖啡的上班族"
              onChange={(e) => patch({ goal: e.currentTarget.value })}
            />
          </label>
          <label>
            希望观众看完后做什么
            <input
              maxLength={300}
              disabled={disabled}
              value={direction.cta}
              placeholder="例如，留言说说喜欢的风味"
              onChange={(e) => patch({ cta: e.currentTarget.value })}
            />
          </label>
          <label>
            需要保留的细节
            <textarea
              rows={2}
              maxLength={1000}
              disabled={disabled}
              value={direction.preserve}
              placeholder="例如，手部动作、杯子颜色与产品标签"
              onChange={(e) => patch({ preserve: e.currentTarget.value })}
            />
          </label>
        </div>
        {analysis}
        <div className="vd-heading vd-divider">
          <h2>分镜脚本</h2>
          <span>{beats.length} / 12</span>
        </div>
        <p>从本次片段的第 0 秒起编排。可按镜头填写画面和台词，留白的时间由模型发挥。</p>
        {beats.length > 0 && (
          <div className="vd-track" aria-label="分镜时间分布">
            {beats.map((b, i) => (
              <i
                key={i}
                style={{
                  left: (100 * b.start) / duration + "%",
                  width: (100 * (b.end - b.start)) / duration + "%",
                }}
              >
                {index(i)}
              </i>
            ))}
          </div>
        )}
        {beats.map((b, i) => {
          const invalid =
            b.end <= b.start || b.start < 0 || b.end > duration || (i > 0 && beats[i - 1].end > b.start);
          return (
            <section className="vd-beat" key={i}>
              <div className="vd-inline">
                <strong>镜头 {index(i)}</strong>
                <TimeField
                  label={"镜头 " + (i + 1) + " 起点"}
                  value={b.start}
                  max={duration}
                  disabled={disabled}
                  set={(start) => edit(i, { start })}
                />
                至
                <TimeField
                  label={"镜头 " + (i + 1) + " 终点"}
                  value={b.end}
                  max={duration}
                  disabled={disabled}
                  set={(end) => edit(i, { end })}
                />
                秒
                <button
                  type="button"
                  disabled={disabled || beats.length >= 12 || b.end - b.start < 0.02 || invalid}
                  onClick={() => split(i)}
                >
                  拆分
                </button>
                <button
                  type="button"
                  disabled={disabled}
                  aria-label={"删除镜头 " + (i + 1)}
                  onClick={() => patch({ beats: beats.filter((_, n) => n !== i) })}
                >
                  删除
                </button>
              </div>
              <div className="vd-copy">
                <textarea
                  aria-label={"镜头 " + (i + 1) + " 画面"}
                  rows={2}
                  disabled={disabled}
                  maxLength={600}
                  value={b.visual}
                  placeholder="画面 · 景别、主体动作、运镜"
                  onChange={(e) => edit(i, { visual: e.currentTarget.value })}
                />
                <textarea
                  aria-label={"镜头 " + (i + 1) + " 台词"}
                  rows={2}
                  disabled={disabled}
                  maxLength={600}
                  value={b.line}
                  placeholder="台词 · 旁白或人物对白"
                  onChange={(e) => edit(i, { line: e.currentTarget.value })}
                />
              </div>
              {invalid ? (
                <p className="vd-warning" role="alert">
                  时间须在片段内、终点晚于起点，且不能与前一镜头重叠。
                </p>
              ) : (
                !b.visual.trim() && !b.line.trim() && <p>请填写画面或台词。</p>
              )}
            </section>
          );
        })}
        <button
          type="button"
          className="vd-add"
          disabled={disabled || beats.length >= 12 || (!!last && last.end >= duration)}
          onClick={append}
        >
          ＋ 添加镜头
        </button>
        {last && last.end >= duration && beats.length < 12 && <p>分镜已到片尾，可以拆分镜头。</p>}
      </section>
    </div>
  );
}
