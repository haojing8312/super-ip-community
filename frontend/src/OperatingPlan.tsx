import {PlanTopics} from "./LeadReview";
import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  IpProfileData,
  IpProfileResponse,
  OperatingPlanResponse,
  PlanDraft,
  PlanFields,
} from "./api";
import "./ip-plan-layout.css";
import { useConfirmDialog } from "./ConfirmDialog";

const cameraNames = {
  unknown: "未记录（无需为此补答）",
  yes: "另有真人拍摄安排",
  no: "无需真人拍摄",
  flexible: "按具体内容决定",
};
const blankFields = (): PlanFields => ({
  objective: "",
  success_signal: "",
  review_date: "",
  platforms: [],
  formats: ["数字人口播视频"],
  weekly_hours: null,
  weekly_output_target: null,
  on_camera: "no",
  available_materials: "",
  assumptions: "",
  open_questions: "",
});
const planningPrompt = `请使用 super-ip-workbench 连接器帮我制定当前运营计划。
先调用 creator_context_get(task="planning") 和 creator_plan_get，读取已确认 IP、可用计划、草稿与版本。不要把 IP 待确认草稿当成事实，也不要假装过时计划仍适用。
根据已有公司业务、客户和目标直接提出一版可调整计划，默认数字人口播；平台、节奏和选题由你建议并写入assumptions，不要让我先规划运营。仅缺关键业务事实时问一个问题，已有信息不重问。不问每周投入、真人出镜或内容形式。
没有明确时间或数量时 weekly_hours/weekly_output_target 必须为 null，不要填 0；默认数字人口播，不要求真人拍摄，兼容字段on_camera用no；只在用户主动要求其他方式时调整。区分用户事实与待验证的计划假设，补充 assumptions/open_questions。计划是约定，不代表效果已经实现。
总结后经我同意，调用 creator_plan_draft_submit，request_id 为本次唯一标识，base_version 使用 creator_plan_get 中正式计划版本（没有为0），profile_version 使用最新已确认IP版本（没有为0），fields填写完整PlanFields。遇版本冲突重新读取并询问如何调整，不能覆盖。
提醒我回工作台「当前计划」刷新、调整并确认保存；正式确认要求先有已确认的 IP 档案。`;
type Editor = {
  draft: PlanDraft | null;
  version: number;
  profileVersion: number;
  fields: PlanFields;
  platformText: string;
  formatText: string;
  hoursText: string;
  outputText: string;
};
function makeEditor(
  fields: PlanFields,
  version: number,
  profileVersion: number,
  draft: PlanDraft | null,
): Editor {
  return {
    draft,
    version,
    profileVersion,
    fields: {
      ...fields,
      platforms: [...fields.platforms],
      formats: [...fields.formats],
    },
    platformText: fields.platforms.join("、"),
    formatText: fields.formats.join("、"),
    hoursText: fields.weekly_hours === null ? "" : String(fields.weekly_hours),
    outputText:
      fields.weekly_output_target === null
        ? ""
        : String(fields.weekly_output_target),
  };
}
function displayFields(fields: PlanFields) {
  return [
    ["当前目标", fields.objective],
    ["怎样算有进展", fields.success_signal],
    ["复盘日期", fields.review_date || "尚未确定"],
    ["发布平台", fields.platforms.join("、") || "尚未确定"],
    ["内容形式", fields.formats.join("、") || "尚未确定"],
    [
      "每周投入",
      fields.weekly_hours === null ? "尚未确定" : `${fields.weekly_hours} 小时`,
    ],
    [
      "每周期望产出",
      fields.weekly_output_target === null
        ? "尚未确定"
        : `${fields.weekly_output_target} 条`,
    ],
    ["其他拍摄安排", cameraNames[fields.on_camera]],
    ["已有素材与资源", fields.available_materials || "尚未记录"],
    ["待验证的假设", fields.assumptions || "尚未记录"],
    ["待确认的问题", fields.open_questions || "尚未记录"],
  ];
}
export default function OperatingPlan({
  onAuthError,
  active,
  onStartCreation,onWrite,
}: {
  onWrite?:(text:string)=>void;
  onAuthError: (failure: unknown) => void;
  active: boolean;
  onStartCreation?: (source: { version: number; brief: string }) => void;
}) {
  const confirm = useConfirmDialog(active);
  const [data, setData] = useState<OperatingPlanResponse | null>(null);
  const [profile, setProfile] = useState<IpProfileData | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [guide, setGuide] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [conflict, setConflict] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const alive = useRef(false);
  const request = useRef(0);
  const refreshing = useRef(false);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const fail = useCallback(
    (failure: unknown) => {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        onAuthError(failure);
        return;
      }
      if (failure instanceof ApiError && failure.status === 409) {
        setConflict(true);
        setError(
          "计划或 IP 档案已变化，本次修改尚未保存，编辑内容仍在。请复制要保留的文字，刷新最新资料后取消编辑并重新调整。",
        );
      } else
        setError(
          failure instanceof Error ? failure : "操作未完成，请重试。",
        );
    },
    [onAuthError],
  );
  const load = useCallback(async (silent = false) => {
    if (silent && refreshing.current) return;
    if (silent) refreshing.current = true;
    const id = ++request.current;
    if (!silent) {
      setLoading(true);
      setError("");
    }
    try {
      const [result, ip] = await Promise.all([
        api<OperatingPlanResponse>("/creator/plan"),
        api<IpProfileResponse>("/ip/profile"),
      ]);
      if (!alive.current || id !== request.current) return;
      setData(result);
      setProfile(ip.profile);
    } catch (failure) {
      if (id === request.current) fail(failure);
    } finally {
      if (silent) refreshing.current = false;
      if (!silent && alive.current && id === request.current) setLoading(false);
    }
  }, [fail]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
      request.current++;
    };
  }, [load]);
  useEffect(() => {
    if (active) void load();
  }, [active, load]);
  useEffect(() => {
    if (!active || editor || saving || loading) return;
    const timer = window.setInterval(() => void load(true), 5000);
    return () => window.clearInterval(timer);
  }, [active, editor, saving, loading, load]);
  async function edit(draft: PlanDraft | null) {
    if (!data) return;
    if (editor && !await confirm({
      title: "放弃未保存的修改？",
      message: "切换计划后，当前尚未保存的修改会丢失。",
      confirmLabel: "放弃修改",
      cancelLabel: "继续编辑",
      tone: "danger",
    }))
      return;
    setEditor(
      makeEditor(
        draft?.fields ?? data.plan?.fields ?? blankFields(),
        draft?.base_version ?? data.plan?.version ?? 0,
        draft?.profile_version ?? profile?.version ?? 0,
        draft,
      ),
    );
    setConflict(false);
    setError("");
    setNotice("");
  }
  function field<K extends keyof PlanFields>(key: K, value: PlanFields[K]) {
    setEditor((current) =>
      current
        ? { ...current, fields: { ...current.fields, [key]: value } }
        : null,
    );
  }
  async function copy() {
    try {
      await navigator.clipboard.writeText(planningPrompt);
      if (alive.current)
        setNotice("计划指令已复制，请在 WorkBuddy 启用工作台连接器后粘贴。");
    } catch {
      promptRef.current?.closest("details")?.setAttribute("open", "");
      promptRef.current?.focus();
      promptRef.current?.select();
      if (alive.current) setNotice("请在指令框按 Ctrl+C 复制。");
    }
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editor || saving || conflict) return;
    const hours =
      editor.hoursText.trim() === "" ? null : Number(editor.hoursText);
    const output =
      editor.outputText.trim() === "" ? null : Number(editor.outputText);
    if (
      (hours !== null &&
        (!Number.isFinite(hours) || hours < 0 || hours > 168)) ||
      (output !== null && (!Number.isSafeInteger(output) || output < 0))
    ) {
      setError(
        "每周投入需为 0–168 小时；期望产出需为非负整数。不确定时请留空。",
      );
      return;
    }
    const list = (text: string) => [
      ...new Set(
        text
          .split(/[、，,\n]/)
          .map((value) => value.trim())
          .filter(Boolean),
      ),
    ];
    const fields = {
      ...editor.fields,
      platforms: list(editor.platformText),
      formats: list(editor.formatText),
      weekly_hours: hours,
      weekly_output_target: output,
    };
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await api(
        editor.draft
          ? `/creator/plan/drafts/${encodeURIComponent(editor.draft.id)}/confirm`
          : "/creator/plan",
        {
          method: editor.draft ? "POST" : "PUT",
          body: JSON.stringify(
            editor.draft
              ? { expected_version: editor.version, fields }
              : {
                  expected_version: editor.version,
                  profile_version: editor.profileVersion,
                  fields,
                },
          ),
        },
      );
      if (!alive.current) return;
      setEditor(null);
      setNotice(
        "当前计划已确认保存。后续新任务可使用这份计划，它代表你的安排，不代表效果已达成。",
      );
      await load();
    } catch (failure) {
      fail(failure);
    } finally {
      if (alive.current) setSaving(false);
    }
  }
  const version = data?.plan?.version ?? 0;
  const profileVersion = profile?.version ?? 0;
  const pending =
    data?.drafts.filter((draft) => draft.status === "pending") ?? [];
  const editorStale =
    editor &&
    (editor.version !== version || editor.profileVersion !== profileVersion);
  return (
    <div className="plan-workspace">
      <div className="page-heading">
        <div>
          <h1>当前计划</h1>
          <p className="muted">
            确定这阶段的目标、内容安排和复盘日期。
          </p>
        </div>
        <div className="plan-heading-actions">
        {(data?.plan || pending.length > 0) && !editor && <>
          <button className={pending.length ? "secondary" : "primary"} disabled={loading || saving} onClick={() => void edit(null)}>{data?.plan ? "调整当前计划" : "新建计划"}</button>
          <button className="secondary" onClick={() => setGuide(value => !value)}>{guide ? "收起计划步骤" : "帮我制定计划"}</button>
        </>}
        <button
          className="secondary"
          onClick={() => void load()}
          disabled={loading || saving}
        >
          {loading ? "正在读取…" : "刷新"}
        </button>
        </div>
      </div>
      {error && (
        <div className="alert error" role="alert">
          {error}
        </div>
      )}
      {notice && (
        <div className="alert notice" role="status">
          {notice}
        </div>
      )}
      {!editor && onWrite && <PlanTopics active={active} onWrite={onWrite}/>}
      {!editor && !data?.plan && pending.length === 0 && <section className="panel plan-prepare">
        <div className="plan-prepare-main">
        <h2>制定第一份计划</h2>
        <p className="muted">
          让 WorkBuddy 根据你的定位建议目标与发布节奏，也可以直接填写。
        </p>
        <div className="ip-actions">
          <button
            className="primary"
            onClick={() => setGuide((value) => !value)}
          >
            {guide ? "收起计划步骤" : "帮我制定计划"}
          </button>
          <button
            className="secondary"
            disabled={!data || loading || saving}
            onClick={() => edit(null)}
          >
            我想直接填写
          </button>
        </div>
        </div>
        <p className="plan-prerequisite footnote">{profile ? "将使用已确认的 IP 档案制定计划。" : "可以先起草；正式保存前，请先到「我的 IP」确认定位。"}</p>
      </section>}
      {data && !profile && (editor || guide) && (
        <p className="alert notice">
          可以先和 WorkBuddy 起草计划。正式确认前，请到「我的
          IP」确认保存档案，再刷新本页。
        </p>
      )}
      {guide && !editor && (
        <section className="panel ip-guide">
          <h2>让 WorkBuddy 起草计划</h2>
          <p className="muted">
            复制指令，在已连接工作台的 WorkBuddy 中发送。草稿提交后，回到这里查看并确认。
          </p>
          <div className="ip-actions">
            <button className="primary" onClick={() => void copy()}>复制计划指令</button>
            <button className="text-button" onClick={() => setGuide(false)}>收起</button>
          </div>
          <details className="ip-instruction-details"><summary>查看完整指令</summary>
          <label htmlFor="plan-prompt">计划指令</label>
          <textarea
            id="plan-prompt"
            ref={promptRef}
            className="ip-prompt"
            rows={5}
            value={planningPrompt}
            readOnly
          />
          </details>
        </section>
      )}
      {!editor && pending.length > 0 && (
        <section className="plan-drafts">
          <h2>
            待确认的计划草稿 <span className="count">{pending.length}</span>
          </h2>
          {pending.map((draft) => {
            const stale =
              draft.base_version !== version ||
              draft.profile_version !== profileVersion;
            return (
              <article
                key={draft.id}
                className="panel ip-draft"
                data-plan-draft-id={draft.id}
              >
                <div className="ip-draft-heading">
                  <h3>{draft.fields.objective || "计划草稿"}</h3>
                  <span className={`status-tag ${stale ? "warning" : ""}`}>
                    {stale ? "基于旧版本" : "待确认"}
                  </span>
                </div>
                <p>进展信号：{draft.fields.success_signal || "尚未明确"}</p>
                <p className="footnote">
                  {new Date(draft.created_at).toLocaleString()} · 计划版本{" "}
                  {draft.base_version} · IP 版本 {draft.profile_version}
                </p>
                {stale && (
                  <p className="muted">
                    请让 WorkBuddy
                    读取最新档案与计划后重新整理。旧草稿仍可打开查看和复制。
                  </p>
                )}
                <button
                  className={stale ? "secondary" : "primary"}
                  disabled={loading || saving}
                  onClick={() => edit(draft)}
                >
                  {stale ? "查看旧计划草稿" : "查看并确认计划"}
                </button>
              </article>
            );
          })}
        </section>
      )}
      {data?.plan && !editor && (
        <section className="panel ip-profile operating-plan">
          <div className="list-heading">
            <div>
              <h2>已确认计划</h2>
              {onStartCreation && <button type="button" className="primary" disabled={data.plan.is_stale || saving} onClick={() => onStartCreation({ version: data.plan!.version, brief: displayFields(data.plan!.fields).map(([label, value]) => `${label}：${value}`).join("\n") })}>按这个计划开始创作</button>}
            </div>
            <span
              className={`status-tag ${data.plan.is_stale ? "warning" : ""}`}
            >
              {data.plan.is_stale ? "需重新核对" : "已确认"}
            </span>
          </div>
          {data.plan.is_stale && (
            <p className="alert notice plan-stale">
              IP
              档案已变化，这份计划保留供参考，新任务暂时无法使用这份计划。请结合最新定位调整后重新保存。
            </p>
          )}
          <dl className="ip-field-list">
            {displayFields(data.plan.fields).slice(0, 4).map(([label, value]) => (
              <div key={label}>
                <dt>{label}</dt>
                <dd>{value}</dd>
              </div>
            ))}
          </dl>
          <details className="plan-additional-fields"><summary>更多执行安排</summary><dl className="ip-field-list">
            {displayFields(data.plan.fields).slice(4).map(([label, value]) => <div key={label}><dt>{label}</dt><dd>{value}</dd></div>)}
          </dl></details>
          <details className="ip-record-details"><summary>保存记录</summary><p className="footnote">计划版本 {data.plan.version} · 基于 IP 版本 {data.plan.profile_version} · {new Date(data.plan.updated_at).toLocaleString("zh-CN", { hour12: false })}</p></details>
        </section>
      )}
      {editor && (
        <section className="panel ip-editor plan-editor">
          <h2>{editor.draft ? "调整计划草稿" : "安排当前计划"}</h2>
          <p className="muted">
            目标和进展信号为必填。数字留空表示未知，填写 0 表示明确不安排。
          </p>
          {(conflict || editorStale) && (
            <p className="alert error" role="status">
              编辑基于旧版本，不能直接保存。文字仍保留；请复制需要的内容，取消编辑并重新打开最新计划，或让
              WorkBuddy 重新整理草稿。
            </p>
          )}
          <form onSubmit={save}>
            <fieldset className="ip-fieldset" disabled={saving || loading}>
              <div className="ip-actions plan-editor-actions">
                <button
                  className="primary"
                  disabled={
                    !!editorStale ||
                    conflict ||
                    !profile ||
                    !editor.fields.objective.trim() ||
                    !editor.fields.success_signal.trim()
                  }
                >
                  {saving
                    ? "正在保存…"
                    : editor.draft
                      ? "确认并保存计划"
                      : "保存当前计划"}
                </button>
                <button
                  className="secondary"
                  type="button"
                  onClick={async () => {
                    if (await confirm({
                      title: "放弃未保存的修改？",
                      message: "关闭编辑后，尚未保存的计划修改会丢失。",
                      confirmLabel: "放弃修改",
                      cancelLabel: "继续编辑",
                      tone: "danger",
                    })) {
                      setEditor(null);
                      setConflict(false);
                      setError("");
                    }
                  }}
                >
                  取消计划编辑
                </button>
              </div>
              <div className="ip-form-grid">
                <h3 className="ip-wide plan-form-section">目标与进展</h3>
                <div className="ip-wide">
                  <label htmlFor="plan-objective">当前目标 *</label>
                  <textarea
                    id="plan-objective"
                    rows={2}
                    value={editor.fields.objective}
                    required
                    onChange={(event) => field("objective", event.target.value)}
                    placeholder="例如：让本地企业了解我能解决哪些业务问题。"
                  />
                </div>
                <div className="ip-wide">
                  <label htmlFor="plan-success">怎样算有进展 *</label>
                  <textarea
                    id="plan-success"
                    rows={2}
                    value={editor.fields.success_signal}
                    required
                    onChange={(event) =>
                      field("success_signal", event.target.value)
                    }
                    placeholder="例如：每周能收到与服务相关的有效咨询，而不是只看播放量。"
                  />
                </div>
                <h3 className="ip-wide plan-form-section">发布与投入</h3>
                <div>
                  <label htmlFor="plan-date">复盘日期</label>
                  <input
                    id="plan-date"
                    type="date"
                    value={editor.fields.review_date}
                    onChange={(event) =>
                      field("review_date", event.target.value)
                    }
                  />
                </div>
                <div>
                  <p>建议采用数字人口播，无需先安排真人拍摄。</p>
                  <p className="footnote">当前方式以内容形式为准，形象与声音在制作环节准备。</p>
                  <details>
                    <summary>调整其他拍摄安排（选填）</summary>
                    <label htmlFor="plan-camera">保留或修改之前的拍摄安排</label>
                    <select id="plan-camera" value={editor.fields.on_camera}
                      onChange={(event) => field("on_camera", event.target.value as PlanFields["on_camera"])}>
                      {Object.entries(cameraNames).map(([key, value]) => (
                        <option key={key} value={key}>{value}</option>
                      ))}
                    </select>
                  </details>
                </div>
                <div>
                  <label htmlFor="plan-platforms">发布平台</label>
                  <input
                    id="plan-platforms"
                    value={editor.platformText}
                    onChange={(event) =>
                      setEditor({ ...editor, platformText: event.target.value })
                    }
                    placeholder="例如：抖音、小红书，多个用顿号分隔"
                  />
                </div>
                <div>
                  <label htmlFor="plan-formats">内容形式</label>
                  <input
                    id="plan-formats"
                    value={editor.formatText}
                    onChange={(event) =>
                      setEditor({ ...editor, formatText: event.target.value })
                    }
                    placeholder="例如：知识口播、图文"
                  />
                </div>
                <div>
                  <label htmlFor="plan-hours">每周可投入小时数</label>
                  <input
                    id="plan-hours"
                    type="number"
                    min="0"
                    max="168"
                    step="any"
                    value={editor.hoursText}
                    onChange={(event) =>
                      setEditor({ ...editor, hoursText: event.target.value })
                    }
                    placeholder="不确定请留空"
                  />
                </div>
                <div>
                  <label htmlFor="plan-output">每周期望产出条数</label>
                  <input
                    id="plan-output"
                    type="number"
                    min="0"
                    step="1"
                    value={editor.outputText}
                    onChange={(event) =>
                      setEditor({ ...editor, outputText: event.target.value })
                    }
                    placeholder="不确定请留空"
                  />
                </div>
                <h3 className="ip-wide plan-form-section">资源与待确认事项</h3>
                <div className="ip-wide">
                  <label htmlFor="plan-materials">已有素材与资源</label>
                  <textarea
                    id="plan-materials"
                    rows={2}
                    value={editor.fields.available_materials}
                    onChange={(event) =>
                      field("available_materials", event.target.value)
                    }
                    placeholder="案例、录制设备、可以协作的人等"
                  />
                </div>
                <div>
                  <label htmlFor="plan-assumptions">待验证的假设</label>
                  <textarea
                    id="plan-assumptions"
                    rows={3}
                    value={editor.fields.assumptions}
                    onChange={(event) =>
                      field("assumptions", event.target.value)
                    }
                  />
                </div>
                <div>
                  <label htmlFor="plan-questions">待确认的问题</label>
                  <textarea
                    id="plan-questions"
                    rows={3}
                    value={editor.fields.open_questions}
                    onChange={(event) =>
                      field("open_questions", event.target.value)
                    }
                  />
                </div>
              </div>

            </fieldset>
          </form>
        </section>
      )}
      {!data && loading && (
        <p className="muted" role="status">
          正在读取当前计划…
        </p>
      )}
    </div>
  );
}
