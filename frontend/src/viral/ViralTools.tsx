import cafe from "../../../examples/viral/cafe.json";
import retail from "../../../examples/viral/retail.json";
import factory from "../../../examples/viral/factory.json";
import { useEffect, useRef, useState } from "react";
import { api } from "../api";
import { useConfirmDialog } from "../ConfirmDialog";
import { emptyDirection, type ReplicaDraft, type ViralBeat, type ReplicaRecipe } from "../replica-api";
import type { ProductionAsset } from "../production-api";
import { exportBrief, parseBrief, applyBrief, type Brief } from "./blueprint.mjs";
import "./tools.css";

export const routes = [
  {
    recipe: "viral_edit",
    name: "深度复刻",
    hint: "选定人物、服装或物品，保留原片动作",
    spec: "视频 + 1–6 张图 · 30 秒内",
  },
  {
    recipe: "viral_story",
    name: "短剧带货",
    hint: "借鉴故事节奏，重写对白并植入商品",
    spec: "视频 + 商品等 1–9 张图 · 60 秒内",
  },
  { recipe: "viral_max", name: "多图成片", hint: "没有参考视频？从自己的图片开始", spec: "1–9 张图 · 30 秒内" },
] as const;
type Change = (patch: Partial<ReplicaDraft>) => void;
type Base = { form: ReplicaDraft; disabled: boolean; onChange: Change };
export function Routes({
  value,
  onSelect,
  disabled,
}: {
  value: string;
  onSelect: (recipe: ReplicaRecipe) => void;
  disabled: boolean;
}) {
  return (
    <div className="vr-routes" role="group" aria-label="选择复刻方式">
      {routes.map((r, i) => (
        <button
          type="button"
          disabled={disabled}
          key={r.recipe}
          onClick={() => onSelect(r.recipe)}
          aria-pressed={r.recipe === value}
        >
          <strong>
            <small>0{i + 1}</small>
            {r.name}
          </strong>
          <span>{r.hint}</span>
          <small>{r.spec}</small>
        </button>
      ))}
    </div>
  );
}
type Result = { mode: "local" | "ai"; summary: string; notes: string[]; beats: ViralBeat[] };
export function Analyze({
  form,
  disabled,
  onChange,
  reference,
  transcript,
  active,
  onBusy,
  onError,
}: Base & {
  reference?: ProductionAsset;
  transcript: string;
  active: boolean;
  onBusy: (busy: boolean) => void;
  onError: (e: unknown) => void;
}) {
  const [preview, show] = useState<{ id: string; result: Result } | null>(null);
  const [working, work] = useState("");
  const request = useRef<AbortController | null>(null);
  const confirm = useConfirmDialog(active);
  const d = form.direction ?? emptyDirection();
  const clip = {
    reference_asset_id: reference?.id,
    expected_version: reference?.version,
    start_seconds: form.start_seconds,
    duration_seconds: form.duration_seconds,
  };
  const inputs = { ...clip, goal: d.goal, facts: form.facts, transcript };
  const id = JSON.stringify(inputs);
  useEffect(
    () => () => {
      request.current?.abort();
      request.current = null;
    },
    [],
  );
  async function analyze(mode: "local" | "ai") {
    if (disabled || !reference || request.current) return;
    if (mode === "ai" && transcript.length > 12000) {
      onError(new Error("原文超过 12000 字，请缩短原片或使用本机拆镜头。"));
      return;
    }
    if (
      mode === "ai" &&
      !(await confirm({
        title: "将选中片段交给 AI 拆解？",
        message:
          "仅在有权使用素材时继续。抽取的画面、创作目标、业务资料及已提取的原文会交给你配置的 AI 工具处理，可能使用服务额度。不会提交视频生成。",
        confirmLabel: "确认 AI 拆解",
        cancelLabel: "留在本机",
      }))
    )
      return;
    const ac = new AbortController();
    request.current = ac;
    onBusy(true);
    work(mode);
    show(null);
    try {
      const result = await api<Result>("/viral/analyze", {
        method: "POST",
        body: JSON.stringify({ ...(mode === "ai" ? inputs : clip), mode }),
        signal: AbortSignal.any([ac.signal, AbortSignal.timeout(660000)]),
      });
      if (!ac.signal.aborted) show({ result, id });
    } catch (e) {
      if (!ac.signal.aborted) onError(e);
    } finally {
      if (request.current === ac) {
        request.current = null;
        work("");
        onBusy(false);
      }
    }
  }
  if (form.recipe === "viral_max" || !reference) return null;
  const ok =
    Number.isFinite(form.start_seconds) &&
    form.start_seconds >= 0 &&
    Number.isInteger(form.duration_seconds) &&
    form.duration_seconds >= 1 &&
    form.duration_seconds <= (form.recipe === "viral_edit" ? 30 : 60);
  return (
    <div className="vr-analysis">
      <div className="replica-actions">
        <button
          type="button"
          className="primary"
          disabled={!ok || disabled}
          onClick={() => void analyze("local")}
        >
          {working === "local" ? "正在本机分析…" : "本机拆镜头"}
        </button>
        <button
          type="button"
          className="secondary"
          disabled={!ok || disabled}
          onClick={() => void analyze("ai")}
        >
          {working === "ai" ? "正在拆解…" : "AI 拆解与改写"}
        </button>
      </div>
      <p>本机分析只看画面变化，不上传素材。AI 可结合业务资料和口播原文重写分镜。</p>
      {preview && id === preview.id && (
        <div className="vr-candidate">
          <strong>
            {preview.result.mode === "ai" ? "AI 改写预览" : "本机镜头预览"} · {preview.result.beats.length} 段
          </strong>
          <p>{preview.result.summary}</p>
          {preview.result.beats.map((b, i) => (
            <article key={i}>
              <b>
                {b.start}–{b.end}s
              </b>
              <span>
                {b.visual}
                {b.line && <q>{b.line}</q>}
              </span>
            </article>
          ))}
          {preview.result.notes.map((note, i) => (
            <p key={i}>{note}</p>
          ))}
          <div className="replica-actions">
            <button
              className="primary"
              type="button"
              disabled={disabled || !preview.result.beats.length}
              onClick={() => {
                onChange({ direction: { ...d, beats: preview.result.beats } });
                show(null);
              }}
            >
              {d.beats.length ? "采用并替换当前分镜" : "采用分镜"}
            </button>
            <button type="button" className="secondary" onClick={() => show(null)}>
              放弃预览
            </button>
          </div>
        </div>
      )}
    </div>
  );
}
export function Kit({ form, disabled, onChange }: Base) {
  const [brief, setBrief] = useState<Brief | null>(null);
  const [message, tell] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const [json, share] = useState("");
  function fail(error: unknown) {
    tell(error instanceof Error ? error.message : "配方处理失败");
  }
  async function load(item?: File) {
    if (!item) return;
    tell("");
    setBrief(null);
    share("");
    try {
      if (item.size > 128 * 1024) throw Error("配方不能超过 128 KB");
      const value = parseBrief(JSON.parse((await item.text()).replace(/^\uFEFF/, "")));
      setBrief(value);
    } catch (e) {
      fail(e instanceof SyntaxError ? Error("请选择有效的 JSON 配方") : e);
    }
  }
  function save() {
    tell("");
    setBrief(null);
    try {
      const value = JSON.stringify(exportBrief(form), null, 2);
      share(value);
      const href = URL.createObjectURL(new Blob([value], { type: "application/json" }));
      const link = document.createElement("a");
      link.href = href;
      link.download = "superip-" + form.recipe + ".json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(href), 30000);
    } catch (e) {
      fail(e);
    }
  }
  return (
    <section className="replica-panel vr-kit">
      <h2>复用分镜配方</h2>
      <p>只保存时长、目标、分镜、画面要求与引导语。分享前请删除文字中的客户信息。</p>
      <button
        className="text-button vr-example"
        type="button"
        disabled={disabled}
        onClick={() => {
          setBrief(
            parseBrief(form.recipe === "viral_story" ? retail : form.recipe === "viral_max" ? factory : cafe),
          );
          tell("");
          share("");
        }}
      >
        预览示例 ·{" "}
        {form.recipe === "viral_story" ? "通勤包带货" : form.recipe === "viral_max" ? "工厂询盘" : "手冲咖啡"}
      </button>
      <div className="replica-actions">
        <input
          hidden
          ref={file}
          type="file"
          accept=".json"
          onChange={(e) => {
            void load(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <button type="button" disabled={disabled} className="secondary" onClick={() => file.current?.click()}>
          导入配方
        </button>
        <button type="button" disabled={disabled} className="secondary" onClick={save}>
          导出配方
        </button>
      </div>
      {message && <p role="alert">{message}</p>}
      {brief && (
        <>
          <p>
            {routes.find((r) => r.recipe === brief.recipe)?.name} · {brief.seconds} 秒 · {brief.beats.length} 段
          </p>
          <p>{brief.goal}</p>
          <ol>
            {brief.beats.map((beat, i) => (
              <li key={i}>
                {beat.start}–{beat.end} 秒　{beat.visual}
                {beat.line && <q>{beat.line}</q>}
              </li>
            ))}
          </ol>
          <details>
            <summary>检查配方文字</summary>
            <pre>{JSON.stringify(brief, null, 2)}</pre>
          </details>
          <p>将替换创作要求与分镜、清空原片标记，保留素材、口播稿和业务资料。请重新确认授权。</p>
          <button type="button" className="text-button" onClick={() => setBrief(null)}>
            关闭预览
          </button>
          <button
            type="button"
            className="secondary"
            disabled={disabled || brief.recipe !== form.recipe}
            onClick={() => {
              onChange(applyBrief(form, brief));
              setBrief(null);
              tell("已应用配方，请核对时长和素材。");
            }}
          >
            {brief.recipe === form.recipe ? "应用配方" : "请先切换到对应方式"}
          </button>
        </>
      )}
      {json && (
        <details>
          <summary>查看已导出的 JSON</summary>
          <textarea readOnly value={json} rows={6} onFocus={(e) => e.currentTarget.select()} />
        </details>
      )}
    </section>
  );
}
export function readiness(form: ReplicaDraft, referenceId: string) {
  const d = form.direction ?? emptyDirection();
  const pictures =
    form.roles.people.length + form.roles.images.length + form.roles.store.length + form.roles.products.length;
  const max = form.recipe === "viral_edit" ? 6 : 9;
  return [
    [form.recipe === "viral_max" ? "无需原片" : "选取参考片段", form.recipe === "viral_max" || !!referenceId],
    [
      "创作目标、画面或分镜",
      Boolean(
        d.goal.trim() || form.instructions.trim() || form.script.trim() || d.marks.length || d.beats.length,
      ),
    ],
    ["参考图片 " + pictures + " / " + max, pictures > 0 && pictures <= max],
    ...(form.recipe === "viral_story" ? [["商品图", form.roles.products.length > 0]] : []),
    ...Array.from(new Set(d.marks.map((m) => m.role)))
      .filter((role) => role !== "keep" && !(role === "products" && form.recipe === "viral_story"))
      .map((role) => [
        "标记对应的" +
          { people: "人物照片", images: "服装图", products: "商品图", store: "场景图", keep: "" }[role],
        role === "keep" || form.roles[role].length > 0,
      ]),
    ["素材授权", d.authorized],
  ] as [string, boolean][];
}
