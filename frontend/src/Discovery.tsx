import { isAuthenticationError } from "./feedback-policy";
import { useScopedError, useFeedbackNotice } from "./Notifications";
import { FormEvent, useCallback, useEffect, useRef, useState } from "react";
import {
  api,
  ApiError,
  DiscoveryTask,
  IpProfileData,
  IpProfileResponse,
} from "./api";

const platformNames = { douyin: "抖音", xiaohongshu: "小红书" };
const categoryNames = {
  similar: "同类参考",
  stage: "起步参考",
  expression: "表达参考",
};
const statusNames = {
  waiting_agent: "等待 WorkBuddy 执行",
  completed: "已返回候选",
  blocked: "暂未完成寻找",
};
function promptFor(task: DiscoveryTask) {
  return `请使用 superip-benchmark-discovery Skill，通过 super-ip-workbench 连接器执行对标寻找任务 ${task.id}，沿用任务中的已确认定位，保存真实可核实的推荐结果。`;
}
function EvidenceLink({
  url,
  children,
}: {
  url: string;
  children: React.ReactNode;
}) {
  try {
    if (["https:", "http:"].includes(new URL(url).protocol))
      return (
        <a href={url} target="_blank" rel="noreferrer">
          {children}
        </a>
      );
  } catch {
    /* Render untrusted/invalid links as plain text. */
  }
  return <span>{children}</span>;
}

export default function Discovery({
  onAuthError,
  onAccepted,
}: {
  onAuthError: (error: unknown) => void;
  onAccepted: () => Promise<void>;
}) {
  const [expanded, setExpanded] = useState(false);
  const [platform, setPlatform] = useState<DiscoveryTask["platform"]>("douyin");
  const [requirements, setRequirements] = useState("");
  const [profile, setProfile] = useState<IpProfileData | null>(null);
  const [loaded, setLoaded] = useState(false);
  const [tasks, setTasks] = useState<DiscoveryTask[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useScopedError();
  const [notice, setNotice] = useFeedbackNotice(true);
  const [promptTask, setPromptTask] = useState<DiscoveryTask | null>(null);
  const alive = useRef(false);
  const request = useRef(0);
  const promptRef = useRef<HTMLTextAreaElement>(null);
  const fail = useCallback(
    (failure: unknown) => {
      if (!alive.current) return;
      if (failure instanceof ApiError && isAuthenticationError(failure)) {
        onAuthError(failure);
        return;
      }
      if (failure instanceof ApiError && failure.code === "profile_required") {
        setProfile(null);
        setLoaded(true);
        setError("请先到「我的 IP」完成访谈并确认保存档案，再来寻找对标账号。");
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
      const [ip, list] = await Promise.all([
        api<IpProfileResponse>("/ip/profile"),
        api<{ items: DiscoveryTask[] }>("/benchmarks/discoveries"),
      ]);
      if (!alive.current || request.current !== id) return;
      setProfile(ip.profile);
      setTasks(list.items);
      setLoaded(true);
      setPromptTask((current) =>
        current
          ? list.items.find((task) => task.id === current.id) || null
          : null,
      );
    } catch (failure) {
      if (request.current === id) fail(failure);
    } finally {
      if (alive.current && request.current === id) setLoading(false);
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
  async function create(event: FormEvent) {
    event.preventDefault();
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await api<{ discovery: DiscoveryTask }>(
        "/benchmarks/discoveries",
        { method: "POST", body: JSON.stringify({ platform, requirements }) },
      );
      if (!alive.current) return;
      setTasks((current) => [result.discovery, ...current].slice(0, 20));
      setPromptTask(result.discovery);
      setNotice(
        "任务已保存，正在等待 WorkBuddy 执行。请复制执行指令并发送到 WorkBuddy；这里尚未开始搜索。",
      );
    } catch (failure) {
      fail(failure);
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  async function accept(task: DiscoveryTask, candidateId: string) {
    if (busy) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      await api(
        `/benchmarks/discoveries/${encodeURIComponent(task.id)}/candidates/${encodeURIComponent(candidateId)}/accept`,
        { method: "POST" },
      );
      if (!alive.current) return;
      setNotice(
        "已加入对标库；相同主页已存在时复用原资料。你的 IP 档案保持原样。",
      );
      await Promise.all([load(), onAccepted()]);
    } catch (failure) {
      fail(failure);
    } finally {
      if (alive.current) setBusy(false);
    }
  }
  async function copy() {
    if (!promptTask) return;
    try {
      await navigator.clipboard.writeText(promptFor(promptTask));
      if (alive.current)
        setNotice(
          "执行指令已复制。请在 WorkBuddy 新建任务、启用连接器并粘贴。",
        );
    } catch {
      promptRef.current?.closest("details")?.setAttribute("open", "");
      promptRef.current?.focus();
      promptRef.current?.select();
      if (alive.current)
        setNotice("请在下方指令框按 Ctrl+C 复制，然后粘贴到 WorkBuddy。");
    }
  }
  return (
    <section className={`panel discovery-panel ${expanded ? "is-expanded" : ""}`}>
      <div className="discovery-heading">
        <div>
          <h2>不知道参考谁？</h2>
          <p className="muted">
            沿用已确认的 IP 定位，让 WorkBuddy 寻找适合你的账号。
          </p>
        </div>
        <button
          className="secondary"
          onClick={() => {
            if (!expanded) void load();
            setExpanded((current) => !current);
          }}
          aria-expanded={expanded}
        >
          {expanded ? "收起寻找面板" : "帮我找对标账号"}
        </button>
      </div>
      <div className="discovery-expanded" hidden={!expanded}>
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
        <div className="discovery-heading">
          <p className="footnote">
            创建任务 → 在 WorkBuddy 执行 → 刷新并选择候选
          </p>
          <button
            className="secondary"
            disabled={busy || loading}
            onClick={() => void load()}
          >
            {loading ? "正在读取…" : "刷新候选与 IP"}
          </button>
        </div>
        {loaded && !profile && (
          <p className="alert notice">
            先到「我的 IP」完成访谈并确认保存档案。完成后点击“刷新候选与
            IP”，无需在这里重填定位。
          </p>
        )}
        {profile && (
          <form onSubmit={create} className="discovery-form">
            <p className="muted">
              基于已确认档案：{profile.fields.display_name} · 版本{" "}
              {profile.version}
            </p>
            <p className="ip-summary">{profile.fields.positioning}</p>
            <fieldset className="ip-fieldset" disabled={busy || loading}>
              <label htmlFor="discovery-platform">想找哪个平台？</label>
              <select
                id="discovery-platform"
                value={platform}
                onChange={(event) =>
                  setPlatform(event.target.value as DiscoveryTask["platform"])
                }
              >
                <option value="douyin">抖音</option>
                <option value="xiaohongshu">小红书</option>
              </select>
              <label htmlFor="discovery-requirements">补充要求（可选）</label>
              <textarea
                id="discovery-requirements"
                className="ip-prompt"
                rows={2}
                value={requirements}
                onChange={(event) => setRequirements(event.target.value)}
                placeholder="例如：优先参考能用数字人口播呈现、适合新账号借鉴的知识内容。"
              />
              <div className="ip-actions">
                <button className="primary">
                  {busy ? "正在处理…" : "创建寻找任务"}
                </button>
              </div>
            </fieldset>
          </form>
        )}
        {promptTask &&
          promptTask.status === "waiting_agent" &&
          !promptTask.is_stale && (
            <section className="discovery-instruction">
              <h3>把执行指令发送给 WorkBuddy</h3>
              <p className="muted">
                将指令粘贴到 WorkBuddy，并启用工作台连接器。任务会等待你在那里发起执行。
              </p>
              <details className="discovery-prompt-details">
              <summary>查看寻找指令</summary>
              <label htmlFor="discovery-prompt">寻找任务执行指令</label>
              <textarea
                id="discovery-prompt"
                ref={promptRef}
                className="ip-prompt"
                readOnly
                rows={2}
                value={promptFor(promptTask)}
              />
              </details>
              <button className="secondary" onClick={() => void copy()}>
                复制执行指令
              </button>
            </section>
          )}
        <div className="discovery-tasks">
          {loaded && !tasks.length && (
            <p className="muted">
              还没有寻找任务。选择平台即可开始，不需要自己准备账号链接。
            </p>
          )}
          {tasks.map((task) => (
            <article
              className="discovery-task"
              key={task.id}
              data-discovery-id={task.id}
            >
              <div className="ip-draft-heading">
                <h3>{platformNames[task.platform]}对标寻找</h3>
                <span
                  className={`status-tag ${task.status === "blocked" || task.is_stale ? "warning" : ""}`}
                >
                  {statusNames[task.status]}
                </span>
                {task.is_stale && (
                  <span className="status-tag warning">依据已更新</span>
                )}
              </div>
              <p className="footnote">
                {new Date(task.created_at).toLocaleString()} · IP 版本{" "}
                {task.profile_version}
              </p>
              <details className="discovery-task-details"><summary>任务详情</summary><p className="footnote">任务编号：{task.id}</p></details>
              {task.requirements && (
                <p className="ip-summary">补充要求：{task.requirements}</p>
              )}
              {task.plan_snapshot && (
                <details className="discovery-plan-snapshot">
                  <summary>
                    本次寻找使用的运营计划 · 版本{" "}
                    {task.plan_version ?? task.plan_snapshot.version}
                  </summary>
                  <p className="ip-summary">
                    目标：{task.plan_snapshot.fields.objective || "未填写"}
                  </p>
                  <p className="ip-summary">
                    进展信号：
                    {task.plan_snapshot.fields.success_signal || "未填写"}
                  </p>
                  <p className="footnote">
                    平台：
                    {task.plan_snapshot.fields.platforms.join("、") || "未指定"}{" "}
                    · 形式：
                    {task.plan_snapshot.fields.formats.join("、") || "未指定"} ·
                    每周投入：
                    {task.plan_snapshot.fields.weekly_hours === null
                      ? "未知"
                      : `${task.plan_snapshot.fields.weekly_hours} 小时`}{" "}
                    · 期望产出：
                    {task.plan_snapshot.fields.weekly_output_target === null
                      ? "未知"
                      : `${task.plan_snapshot.fields.weekly_output_target} 条`}
                  </p>
                </details>
              )}
              {task.is_stale && (
                <p className="alert notice">
                  本次使用的 IP
                  档案或运营计划已经变化。本次结果供回顾，请基于最新资料重新创建任务，旧候选不能加入对标库。
                </p>
              )}
              {task.status === "waiting_agent" && (
                <>
                  <p className="muted">
                    等待你将执行指令发送到 WorkBuddy。这里没有后台搜索正在运行。
                  </p>
                  <button
                    className="secondary"
                    disabled={task.is_stale}
                    onClick={() => setPromptTask(task)}
                  >
                    查看执行指令
                  </button>
                </>
              )}
              {task.result && (
                <>
                  <h4>
                    {task.status === "blocked"
                      ? "未能完成的原因与覆盖局限"
                      : "搜索范围与局限"}
                  </h4>
                  <p className="ip-summary">
                    {task.result.coverage_notes || "未提供覆盖说明"}
                  </p>
                  <p className="footnote">
                    实际使用：{task.result.provider || "无可用工具"} · 搜索词：
                    {task.result.queries.join("；") || "未执行搜索"}
                  </p>
                  <div className="benchmark-source-grid">
                    {task.result.candidates.map((candidate) => (
                      <section
                        className="panel discovery-candidate"
                        key={candidate.id}
                        data-candidate-id={candidate.id}
                      >
                        <div className="ip-draft-heading">
                          <h3>{candidate.name}</h3>
                          <span className="format-tag">
                            {categoryNames[candidate.category]}
                          </span>
                        </div>
                        <p>
                          <span
                            className={`status-tag ${candidate.verification === "content_only" ? "warning" : ""}`}
                          >
                            {candidate.verification === "homepage_checked"
                              ? "已核实主页"
                              : "仅有作品线索 · 身份待核实"}
                          </span>
                        </p>
                        {candidate.account_url && (
                          <p className="benchmark-link">
                            <EvidenceLink url={candidate.account_url}>
                              查看账号主页
                            </EvidenceLink>
                          </p>
                        )}
                        <h4>为什么推荐</h4>
                        <p className="ip-summary">{candidate.recommendation}</p>
                        <h4>可以学什么</h4>
                        <p className="ip-summary">{candidate.learn_from}</p>
                        <h4>不宜照搬</h4>
                        <p className="ip-summary">{candidate.avoid_copying}</p>
                        <details className="benchmark-evidence">
                          <summary>
                            查看推荐依据（{candidate.evidence.length} 条）
                          </summary>
                          {candidate.evidence.map((evidence, index) => (
                            <div className="benchmark-finding" key={index}>
                              <EvidenceLink url={evidence.url}>
                                {evidence.title}
                              </EvidenceLink>
                              <p className="footnote">
                                采集时间：
                                {new Date(
                                  evidence.observed_at,
                                ).toLocaleString()}
                              </p>
                              <blockquote>{evidence.excerpt}</blockquote>
                            </div>
                          ))}
                        </details>
                        <button
                          className="secondary"
                          disabled={
                            busy ||
                            loading ||
                            task.is_stale ||
                            candidate.verification !== "homepage_checked" ||
                            !!candidate.accepted_source_id
                          }
                          onClick={() => void accept(task, candidate.id)}
                        >
                          {candidate.accepted_source_id
                            ? "已加入对标库"
                            : "加入对标库"}
                        </button>
                        {candidate.verification === "content_only" && (
                          <p className="footnote">
                            主页身份待核实，暂不能采纳。可以保留线索，在新任务中要求
                            WorkBuddy 继续核实。
                          </p>
                        )}
                      </section>
                    ))}
                  </div>
                </>
              )}
            </article>
          ))}
        </div>
      </div>
    </section>
  );
}
