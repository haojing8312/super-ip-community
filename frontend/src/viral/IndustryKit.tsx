import { useRef, useState } from "react";
import MediaDialog from "../MediaDialog";
import type { ReplicaDraft } from "../replica-api";
import cafe from "../../../examples/industry/cafe.json";
import retail from "../../../examples/industry/retail.json";
import factory from "../../../examples/industry/factory.json";
import { applyBrief, exportBrief } from "./blueprint.mjs";
import { validateIndustry, warningsFor, filtersFor, type Industry, type UseFilters } from "./industry.mjs";
import "./industry.css";

const catalog = [cafe, retail, factory].map(validateIndustry);
const modeNames: Record<string, string> = {
  viral_edit: "深度复刻",
  viral_story: "短剧带货",
  viral_max: "多图成片",
};
const pretty = (i: Industry) => JSON.stringify(i, null, 2);
type Props = {
  form: ReplicaDraft;
  disabled: boolean;
  onChange: (patch: Partial<ReplicaDraft>) => void;
  onUseFilters?: UseFilters;
};
export default function IndustryKit({ form, disabled, onChange, onUseFilters }: Props) {
  const initial = catalog.find((k) => k.brief.recipe === form.recipe) ?? catalog[0];
  const [kit, set] = useState(initial);
  const [shown, show] = useState(false);
  const [raw, edit] = useState<string | null>(null);
  const [error, fail] = useState("");
  const file = useRef<HTMLInputElement>(null);
  const [info, notice] = useState("");
  const [saving, status] = useState(false);
  const problems = warningsFor(kit);
  const compatible = kit.brief.recipe === form.recipe;
  const locked = disabled || saving;
  function open(value: Industry) {
    set(value);
    edit(null);
    fail("");
    notice("");
    show(true);
  }
  function report(error: unknown) {
    fail(
      error instanceof SyntaxError
        ? "JSON 格式错误，请检查文件。"
        : error instanceof Error
          ? error.message
          : "操作失败",
    );
  }
  async function load(item?: File) {
    if (!item) return;
    status(true);
    fail("");
    notice("");
    try {
      if (item.size > 192 * 1024) throw Error("行业包不能超过 192 KB");
      open(validateIndustry(JSON.parse((await item.text()).replace(/^\uFEFF/, ""))));
    } catch (e) {
      report(e);
    } finally {
      status(false);
    }
  }
  function download() {
    try {
      const data = pretty(validateIndustry(kit));
      const href = URL.createObjectURL(new Blob([data], { type: "application/json" }));
      const a = document.createElement("a");
      a.href = href;
      a.download = "superip-industry-" + kit.brief.recipe + ".json";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 30000);
      notice("已请求下载行业包，请核对保存位置。");
    } catch (e) {
      report(e);
    }
  }
  return (
    <section className="replica-panel industry">
      <h2>行业交付包</h2>
      <p>一起保存分镜、筛选词和成交标准，交付前在本机自检。</p>
      <div className="industry-list">
        {catalog.map((item) => (
          <button
            type="button"
            className="secondary"
            key={item.name}
            onClick={() => open(item)}
            disabled={locked}
          >
            <strong>{item.name}</strong>
            <span>{modeNames[item.brief.recipe]} ›</span>
          </button>
        ))}
      </div>
      <div className="replica-actions">
        <input
          type="file"
          ref={file}
          accept=".json"
          hidden
          onChange={(e) => {
            void load(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
        <button type="button" disabled={locked} className="secondary" onClick={() => file.current?.click()}>
          导入行业包
        </button>
        {kit !== initial && !catalog.includes(kit) && (
          <button type="button" className="text-button" onClick={() => show(true)}>
            继续编辑
          </button>
        )}
      </div>
      {!shown && info && <p role="status">{info}</p>}
      {!shown && error && <p role="alert">{error}</p>}
      {shown && (
        <MediaDialog title="行业包预览与自检" onClose={() => show(false)}>
          <div className="industry-preview">
            <h3>{kit.name}</h3>
            <p>{kit.position}</p>
            <div className="industry-check" role="status">
              {raw !== null
                ? "修改后请点击校验修改，校验通过后方可使用。"
                : problems.length
                  ? problems.map((msg) => <p key={msg}>{msg}</p>)
                  : "本机自检通过 · 字段、分镜、禁用词和筛选词已检查"}
            </div>
            {raw !== null ? (
              <>
                <label>
                  编辑行业包 JSON
                  <textarea spellCheck={false} value={raw} onChange={(e) => edit(e.target.value)} rows={17} />
                </label>
                <div className="replica-actions">
                  <button
                    type="button"
                    className="primary"
                    onClick={() => {
                      try {
                        open(validateIndustry(JSON.parse(raw)));
                      } catch (e) {
                        report(e);
                      }
                    }}
                  >
                    校验修改
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => {
                      edit(null);
                      fail("");
                    }}
                  >
                    取消修改
                  </button>
                </div>
              </>
            ) : (
              <>
                <div className="ik-columns">
                  <div className="ik-column">
                    <h4>交付前准备</h4>
                    <ul>
                      {kit.materials.map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                    <h4>
                      {modeNames[kit.brief.recipe]} · {kit.brief.seconds} 秒
                    </h4>
                    <ol>
                      {kit.brief.beats.map((b, i) => (
                        <li key={i}>
                          {b.start}–{b.end} 秒　{b.visual} {b.line}
                        </li>
                      ))}
                    </ol>
                    <p>目标　{kit.brief.goal}</p>
                    <p>引导语　{kit.brief.cta}</p>
                    <p>保留　{kit.brief.preserve || "未指定"}</p>
                    <p>画面　{kit.brief.instructions || "未指定"}</p>
                  </div>
                  <div className="ik-column">
                    <h4>客户筛选与成交标准</h4>
                    <p>高意向词　{kit.intent.join("、")}</p>
                    <p>评论排除　{kit.negative.join("、")}</p>
                    <p>确认咨询　{kit.criteria.consult}</p>
                    <p>预约　{kit.criteria.appointment}</p>
                    <p>成交　{kit.criteria.sale}</p>
                    <h4>禁用表述 · {kit.avoid.join("、")}</h4>
                    <ul>
                      {kit.failures.map((line, i) => (
                        <li key={i}>{line}</li>
                      ))}
                    </ul>
                  </div>
                </div>
                <div className="replica-actions">
                  <button
                    type="button"
                    className="secondary"
                    onClick={() => {
                      edit(pretty(kit));
                      notice("");
                      fail("");
                    }}
                  >
                    编辑 JSON
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    disabled={locked || !compatible}
                    onClick={() => {
                      try {
                        open(validateIndustry({ ...kit, brief: exportBrief(form) }));
                        notice("已用当前分镜更新预览，尚未导出。");
                      } catch (e) {
                        report(e);
                      }
                    }}
                  >
                    用当前分镜更新预览
                  </button>
                  <button
                    type="button"
                    className="secondary"
                    disabled={!!problems.length || locked}
                    onClick={download}
                  >
                    导出行业包
                  </button>
                </div>
                <p>
                  分享前请核对隐私与事实。应用分镜会替换当前分镜、清空标记和授权。筛选词在获客页确认后生效。
                </p>
                <div className="replica-actions">
                  <button
                    type="button"
                    className="primary"
                    disabled={locked || !compatible || !!problems.length}
                    onClick={() => {
                      onChange(applyBrief(form, kit.brief));
                      notice("行业分镜已应用，请补充自有素材并核对时长。");
                      show(false);
                    }}
                  >
                    {compatible ? "仅应用分镜" : "先切换至" + modeNames[kit.brief.recipe]}
                  </button>
                  {onUseFilters && (
                    <button
                      className="secondary"
                      type="button"
                      disabled={locked || !!problems.length}
                      onClick={() => {
                        show(false);
                        onUseFilters(filtersFor(kit));
                      }}
                    >
                      带筛选词去获客
                    </button>
                  )}
                </div>
              </>
            )}
            {!!error && <p role="alert">{error}</p>}
            {!!info && <p role="status">{info}</p>}
          </div>
        </MediaDialog>
      )}
    </section>
  );
}
