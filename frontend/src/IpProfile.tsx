import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import { api, ApiError, IpDraft, IpFields, IpProfileResponse } from "./api";
import InterviewProgress from "./InterviewProgress";
import LocalAgentPanel from "./LocalAgent";
import { useConfirmDialog } from "./ConfirmDialog";
import "./ip-plan-layout.css";

const fieldLabels: [keyof IpFields, string][] = [
  ["display_name", "你的称呼"],
  ["positioning", "一句话定位"],
  ["background", "经历与优势"],
  ["business", "业务与产品"],
  ["goals", "希望达成的目标"],
  ["audience", "希望帮助的人"],
  ["columns", "内容栏目"],
  ["voice", "表达偏好"],
  ["boundaries", "不做什么"],
  ["evidence", "资料与事实依据"],
  ["open_questions", "待确认的问题"],
];
type Editor = { draft: IpDraft | null; version: number; fields: IpFields };

export default function IpProfile({
  active = true,
  onAuthError,
  onNavigate,
}: {
  active?: boolean;
  onAuthError: (error: unknown) => void;
  onNavigate?: (tab: "plan" | "benchmarks" | "creation") => void;
}) {
  const confirm = useConfirmDialog(active);
  const [data, setData] = useState<IpProfileResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [editor, setEditor] = useState<Editor | null>(null);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(active);
  const [conflict, setConflict] = useState(false);
  const alive = useRef(false);
  const request = useRef(0);

  const handleError = useCallback(
    (failure: unknown) => {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        onAuthError(failure);
        return;
      }
      if (failure instanceof ApiError && failure.status === 409) {
        setConflict(true);
        setError(
          "档案版本已变化，本次修改尚未保存。请先复制需要保留的文字，再刷新最新档案后重新调整。系统不会覆盖新版本。",
        );
      } else
        setError(
          failure instanceof Error ? failure : "操作未完成，请重试。",
        );
    },
    [onAuthError],
  );
  const load = useCallback(async () => {
    const id = ++request.current;
    setLoading(true);
    setError("");
    try {
      const result = await api<IpProfileResponse>("/ip/profile");
      if (!alive.current || request.current !== id) return;
      setData(result);
      setConflict(false);
    } catch (failure) {
      if (request.current === id) handleError(failure);
    } finally {
      if (alive.current && request.current === id) setLoading(false);
    }
  }, [handleError]);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
      request.current++;
    };
  }, [load]);

  async function refresh() {
    if (
      editor &&
      !await confirm({
        title: "放弃未保存的修改？",
        message: "刷新会关闭编辑，尚未保存的档案调整会丢失。",
        note: "需要保留的文字请先复制。",
        confirmLabel: "放弃修改",
        cancelLabel: "继续编辑",
        tone: "danger",
      })
    )
      return;
    setEditor(null);
    setNotice("");
    void load();
  }
  async function save(event: FormEvent) {
    event.preventDefault();
    if (!editor || saving || conflict) return;
    setSaving(true);
    setError("");
    setNotice("");
    try {
      await api(
        editor.draft
          ? `/ip/drafts/${encodeURIComponent(editor.draft.id)}/confirm`
          : "/ip/profile",
        {
          method: editor.draft ? "POST" : "PUT",
          body: JSON.stringify({
            expected_version: editor.version,
            fields: editor.fields,
          }),
        },
      );
      if (!alive.current) return;
      setEditor(null);
      setNotice("IP 档案已保存。WorkBuddy 下次读取将使用你确认的最新版。");
      await load();
    } catch (failure) {
      handleError(failure);
    } finally {
      if (alive.current) setSaving(false);
    }
  }
  const version = data?.profile?.version ?? 0;
  const pending =
    data?.drafts.filter((draft) => draft.status === "pending") ?? [];
  const primaryFields = fieldLabels.filter(([key]) => ["display_name", "positioning", "business", "audience"].includes(key));
  const additionalFields = fieldLabels.filter(([key]) => !["display_name", "positioning", "business", "audience"].includes(key));

  return (
    <div className="ip-studio ip-workspace">
      <div className="page-heading studio-heading">
        <div>
          <h1>我的 IP</h1>
          <p className="muted">
            整理你的业务、受众与定位，确认后用于后续创作。
          </p>
        </div>
        <div className="ip-heading-actions">
        {onNavigate && <button type="button" className="secondary" onClick={() => onNavigate("creation")}>已有主题，直接写稿</button>}
        <LocalAgentPanel scene="ip" active={active} onAuthError={onAuthError} />
        <button
          className="secondary"
          onClick={refresh}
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
      {!data && loading && (
        <p className="muted" role="status">
          正在读取你的 IP 档案…
        </p>
      )}
      <div className={`ip-workspace-grid${data?.profile ? " ip-has-profile" : ""}`}>
      <div className="ip-workspace-main">
        <div hidden={!!editor}><InterviewProgress active={active && !editor} onAuthError={onAuthError} profileVersion={version} onConfirmed={() => void load()} onStartAgent={() => window.dispatchEvent(new CustomEvent("superip:agent-open", {detail:"ip"}))} /></div>
      <div className="ip-workspace-documents">
      {data?.profile && !editor && (
        <section className="panel ip-profile">
          <div className="list-heading">
            <div>
              <h2>已确认档案</h2>
              <p className="muted">选题与创作将使用这份定位。</p>
            </div>
            <button
              className="secondary"
              disabled={loading}
              onClick={() =>
                setEditor({
                  draft: null,
                  version,
                  fields: { ...data.profile!.fields },
                })
              }
            >
              编辑档案
            </button>
          </div>
          <dl className="ip-field-list">
            {primaryFields.map(([key, label]) => (
              <div key={key}>
                <dt>{label}</dt>
                <dd>{data.profile!.fields[key] || "尚未明确"}</dd>
              </div>
            ))}
          </dl>
          <details className="ip-additional-fields"><summary>更多档案信息</summary><dl className="ip-field-list">
            {additionalFields.map(([key, label]) => <div key={key}><dt>{label}</dt><dd>{data.profile!.fields[key] || "尚未明确"}</dd></div>)}
          </dl></details>
          <details className="ip-record-details"><summary>保存记录</summary><p className="footnote">版本 {data.profile.version} · 更新于 {new Date(data.profile.updated_at).toLocaleString("zh-CN", { hour12: false })}</p></details>
        </section>
      )}
      {!editor && pending.length > 0 && (
        <details className="ip-drafts"><summary>其他待确认草稿（{pending.length}）</summary>
          <h2>
            历史待确认草稿 <span className="count">{pending.length}</span>
          </h2>
          {pending.map((draft) => {
            const stale = draft.base_version !== version;
            return (
              <article className="panel ip-draft" key={draft.id}>
                <div className="ip-draft-heading">
                  <h3>{draft.fields.display_name || "访谈草稿"}</h3>
                  <span className={`status-tag ${stale ? "warning" : ""}`}>
                    {stale ? "基于旧版本" : "待确认"}
                  </span>
                </div>
                <p>{draft.fields.positioning || "定位尚待补充"}</p>
                <p className="ip-summary muted">
                  {draft.interview_summary || "未提供访谈总结"}
                </p>
                <p className="footnote">
                  {new Date(draft.created_at).toLocaleString()} · 基于版本{" "}
                  {draft.base_version}
                </p>
                {stale && (
                  <p className="muted">
                    档案已有新版本，请让 WorkBuddy
                    重新读取后整理新草稿。你仍可打开旧草稿查看和复制。
                  </p>
                )}
                <button
                  className="secondary"
                  disabled={loading}
                  onClick={() => {
                    setEditor({
                      draft,
                      version: draft.base_version,
                      fields: { ...draft.fields },
                    });
                    setError("");
                    setConflict(stale);
                  }}
                >
                  {stale ? "查看旧草稿" : "查看并确认"}
                </button>
              </article>
            );
          })}
        </details>
      )}
      {editor && (
        <section className="panel ip-editor">
          <h2>{editor.draft ? "调整访谈草稿" : "修改已确认档案"}</h2>
          <p className="muted">
            在 AI
            整理的结果上调整即可。称呼和定位为必填，其余未知内容可以保留为空。
          </p>
          {editor.draft?.interview_summary && (
            <p className="ip-summary">
              访谈总结：{editor.draft.interview_summary}
            </p>
          )}
          {conflict && (
            <p className="alert error" role="status">
              当前编辑基于旧版本，无法直接保存。请复制需要保留的文字，刷新后重新编辑或继续访谈。
            </p>
          )}
          <form onSubmit={save}>
            <fieldset disabled={saving || loading} className="ip-fieldset">
              <div className="ip-actions ip-editor-actions">
                <button
                  className="primary"
                  disabled={
                    conflict ||
                    !editor.fields.display_name.trim() ||
                    !editor.fields.positioning.trim()
                  }
                >
                  {saving
                    ? "正在保存…"
                    : editor.draft
                      ? "确认并保存"
                      : "保存修改"}
                </button>
                <button
                  className="secondary"
                  type="button"
                  onClick={async () => {
                    if (await confirm({
                      title: "放弃未保存的修改？",
                      message: "关闭编辑后，尚未保存的档案调整会丢失。",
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
                  取消编辑
                </button>
              </div>
              <div className="ip-form-grid">
                {fieldLabels.map(([key, label]) => (
                  <div
                    key={key}
                    className={
                      ["positioning", "business", "background", "evidence", "open_questions"].includes(key)
                        ? "ip-wide"
                        : ""
                    }
                  >
                    <label htmlFor={`ip-${key}`}>
                      {label}
                      {["display_name", "positioning"].includes(key)
                        ? " *"
                        : ""}
                    </label>
                    <textarea
                      id={`ip-${key}`}
                      aria-label={
                        key === "display_name"
                          ? "称呼"
                          : key === "positioning"
                            ? "定位"
                            : label
                      }
                      rows={key === "display_name" ? 1 : 3}
                      value={editor.fields[key]}
                      required={["display_name", "positioning"].includes(key)}
                      onChange={(e) =>
                        setEditor({
                          ...editor,
                          fields: { ...editor.fields, [key]: e.target.value },
                        })
                      }
                    />
                  </div>
                ))}
              </div>

            </fieldset>
          </form>
        </section>
      )}
      </div>
      </div>
      {data?.profile && <aside className="ip-workspace-aside" aria-label="下一步">
        <section className="ip-next-step">
          <h3>下一步：寻找对标</h3>
          <p className="muted">定位已确认。参考同领域的账号与作品，找到适合你的内容方向。</p>
          {onNavigate && <button className="secondary" disabled={!data?.profile} onClick={() => onNavigate("benchmarks")}>寻找并分析对标 <span aria-hidden="true">↗</span></button>}
        </section>
      </aside>}
      </div>
    </div>
  );
}
