import { useState, useEffect, useCallback, useRef, type ReactNode } from "react";
import { api, ApiError } from "./api";
import { isAuthenticationError } from "./feedback-policy";
import { showPlatformPage } from "./PlatformBrowser";
import { notify } from "./Notifications";
import "./topic-radar.css";

type Platform = "douyin" | "xiaohongshu";
const names = { douyin: "抖音", xiaohongshu: "小红书" };
type Source = { source_id: string; title: string; platform: Platform; url: string };
type Config = {
  source_ids: string[];
  keywords: string[];
  platforms: Platform[];
  enabled: boolean;
  max_fans: number;
  min_likes: number;
  multiple: number;
};
type Idea = { title: string; hook: string; angle: string; reason: string };
type Evidence = {
  title: string;
  url: string;
  platform: Platform;
  author: string;
  account_url: string | null;
  observed_at: string;
  published_at: string | null;
  followers: number | null;
  median: number | null;
  multiple: number | null;
  bucket: "low" | "potential" | "ordinary";
  reason: string;
  metrics: Record<string, number | null>;
  display: Record<string, string>;
  keyword?: string;
  verified: boolean;
  history: { title: string; url: string; published_at: string; likes: number }[];
};
type Work = Evidence & {
  id: string;
  cover_url?: string;
  idea: Idea;
  ignored: boolean;
  watched: boolean;
  fingerprint: string;
};
type Saved = Idea & {
  id: string;
  saved_at: string;
  creation_id?: string;
  version: number;
  stale: boolean;
  evidence: Evidence;
};
type Job = {
  id: string;
  status: string;
  message: string;
  updated_at: string;
  candidate_authors?: number;
  sources: { title: string; message?: string; status: string; platform?: Platform }[];
};
type Data = {
  suggested_keywords: string[];
  keywords_from_ip: boolean;
  config: Config;
  sources: Source[];
  items: Work[];
  picks: string[];
  saved: Saved[];
  profile: string | null;
  job: Job | null;
};
type Common = { onAuthError: (e: unknown) => void; onWrite: (id: string) => void };
const base = "/topic-library/radar";
const count = (n?: number | null) =>
  n == null ? "未公开" : n.toLocaleString("zh-CN", { maximumFractionDigits: 1 });
const date = (s?: string | null) =>
  s
    ? new Date(s).toLocaleString("zh-CN", {
        month: "2-digit",
        day: "2-digit",
        hour: "2-digit",
        minute: "2-digit",
      })
    : "时间待核实";
const multi = (w: Evidence) => (w.multiple == null ? "—" : count(w.multiple) + " 倍");
const request = (body: unknown, method = "POST") => ({ method, body: JSON.stringify(body) });
const metric = (w: Evidence, k: string) =>
  w.metrics[k] != null ? count(w.metrics[k]) : w.display[k] || "未公开";
const activeJob = (job: Job | null) => !!job && ["queued", "running", "retry_wait"].includes(job.status);
function useRadar(onAuthError: Common["onAuthError"]) {
  const [data, set] = useState<Data>(),
    [error, fail] = useState(""),
    [busy, mark] = useState(false);
  const sequence = useRef(0),
    running = useRef(false),
    mounted = useRef(true);
  const handle = useCallback(
    (e: unknown) => {
      if (!mounted.current) return;
      if (e instanceof ApiError && isAuthenticationError(e)) onAuthError(e);
      else fail(e instanceof Error ? e.message : "暂时无法读取雷达，请重试。");
    },
    [onAuthError],
  );
  const load = useCallback(async () => {
    const token = ++sequence.current;
    try {
      const result = await api<Data>(base);
      if (mounted.current && token === sequence.current) set(result);
    } catch (e) {
      if (token === sequence.current) handle(e);
    }
  }, [handle]);
  useEffect(() => {
    mounted.current = true;
    void load();
    return () => {
      mounted.current = false;
      sequence.current++;
    };
  }, [load]);
  useEffect(() => {
    const timer = setTimeout(
      () => void load(),
      activeJob(data?.job || null) || data?.job?.status === "waiting_user" ? 3500 : 60000,
    );
    return () => clearTimeout(timer);
  }, [data, load]);
  async function action(fn: () => Promise<void>) {
    if (running.current) return;
    running.current = true;
    mark(true);
    fail("");
    try {
      await fn();
      if (mounted.current) await load();
    } catch (e) {
      handle(e);
    } finally {
      running.current = false;
      if (mounted.current) mark(false);
    }
  }
  return {
    data,
    busy,
    error,
    action,
    load: () => {
      fail("");
      void load();
    },
    mounted,
  };
}
function Modal({ title, close, children }: { title: string; close: () => void; children: ReactNode }) {
  const ref = useRef<HTMLDialogElement>(null);
  useEffect(() => {
    const el = ref.current!;
    el.showModal();
    return () => el.close();
  }, []);
  return (
    <dialog
      ref={ref}
      className="radar-modal"
      aria-label={title}
      onCancel={(e) => {
        e.preventDefault();
        close();
      }}
    >
      <header>
        <h2>{title}</h2>
        <button className="text-button" onClick={close} aria-label="关闭">
          ×
        </button>
      </header>
      {children}
    </dialog>
  );
}
function Original({ work: w }: { work: Evidence }) {
  return (
    <>
      <a target="_blank" rel="noreferrer" href={w.url}>
        {w.title}
      </a>
      <p className="radar-muted">
        {names[w.platform]} · {w.author} ·{" "}
        {w.followers == null ? "粉丝数未核实" : count(w.followers) + " 粉丝"}
      </p>
    </>
  );
}
function Basis({ work: w, close }: { work: Evidence; close: () => void }) {
  return (
    <Modal title="作品依据" close={close}>
      <Original work={w} />
      <p className="radar-muted">
        {w.published_at ? date(w.published_at) + " 发布" : "发布时间待核实"} · {date(w.observed_at)} 采集
        {w.keyword && " · 来自搜索「" + w.keyword + "」"}
      </p>
      <p>
        点赞 {metric(w, "likes")}　评论 {metric(w, "comments")}　收藏 {metric(w, "saves")}　分享{" "}
        {metric(w, "shares")}
      </p>
      <p>
        {w.reason}。{w.multiple != null && "本条点赞 ÷ 历史中位数 = " + multi(w) + "。"}
      </p>
      <h3>同作者历史样本 · {w.history.length} 条</h3>
      <p className="radar-muted">
        取本条之前、发布已满 72 小时的同类型非置顶作品，最多 10 条。比较的是公开累计点赞，作品发布时长各异。
      </p>
      {w.history.map((h) => (
        <div className="radar-history" key={h.url}>
          <small>{date(h.published_at)}</small>
          <a href={h.url} rel="noreferrer" target="_blank">
            {h.title || "打开原作"}
          </a>
          <span>{count(h.likes)} 赞</span>
        </div>
      ))}
      {w.account_url && (
        <a className="radar-home" href={w.account_url} target="_blank" rel="noreferrer">
          打开作者主页 ↗
        </a>
      )}
    </Modal>
  );
}
function Cover({ w }: { w: Work }) {
  const [failed, hide] = useState(false);
  return w.cover_url && !failed ? (
    <img
      className="radar-poster"
      src={w.cover_url}
      loading="lazy"
      alt=""
      referrerPolicy="no-referrer"
      onError={() => hide(true)}
    />
  ) : (
    <span className="radar-poster radar-no-image" aria-label="作者头像占位">
      {w.author.slice(0, 1)}
    </span>
  );
}
function Settings({
  accountsOnly,
  data,
  intent,
  busy,
  error,
  close,
  save,
  bench,
}: {
  accountsOnly: boolean;
  data: Data;
  intent: string | null;
  busy: boolean;
  error: string;
  close: () => void;
  save: (cfg: Config) => void;
  bench: () => void;
}) {
  const match = data.sources.find((s) => s.source_id === intent);
  const [cfg, set] = useState(() => ({
    ...data.config,
    source_ids: [
      ...new Set(
        data.config.source_ids
          .filter((id) => data.sources.some((s) => s.source_id === id))
          .concat(match ? [match.source_id] : []),
      ),
    ],
  }));
  const [input, update] = useState(cfg.keywords.join("，"));
  const terms = Array.from(
    new Set(
      input
        .split(/[，,、\n]/)
        .map((s) => s.trim())
        .filter(Boolean),
    ),
  );
  function toggle<T>(list: T[], key: T) {
    return list.includes(key) ? list.filter((k) => k !== key) : [...list, key];
  }
  const issue =
    cfg.source_ids.length > 10
      ? "最多关注 10 个账号"
      : terms.some((k) => k.length > 40) || terms.length > 6
        ? "最多 6 个关键词，每个不超过 40 字"
        : !cfg.platforms.length
          ? "请选择至少一个搜索平台"
          : !accountsOnly && cfg.enabled && !cfg.source_ids.length && !terms.length
            ? "自动更新需要关注账号或行业关键词"
            : "";
  return (
    <Modal title={accountsOnly ? "管理对标账号" : "雷达设置"} close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          if (!issue) save({ ...cfg, keywords: terms });
        }}
      >
        {accountsOnly ? (
          <>
            <div className="radar-bar">
              <h3>已关注的对标账号 · {cfg.source_ids.length} / 10</h3>
              <button type="button" className="text-button" onClick={bench}>
                去对标分析添加
              </button>
            </div>
            {intent && !match && <p role="alert">该资料缺少有效的抖音或小红书账号主页，请在对标分析核对。</p>}
            <div className="radar-options">
              {data.sources.map((s) => (
                <label key={s.source_id}>
                  <input
                    type="checkbox"
                    checked={cfg.source_ids.includes(s.source_id)}
                    onChange={() => set({ ...cfg, source_ids: toggle(cfg.source_ids, s.source_id) })}
                  />
                  {s.title} · {names[s.platform]}
                </label>
              ))}
              {!data.sources.length && (
                <p className="radar-muted">还没有对标账号。可以直接刷新雷达，找到喜欢的作者后再关注。</p>
              )}
            </div>
            {cfg.enabled && !cfg.source_ids.length && !terms.length && (
              <p>没有更新来源，保存后会暂停自动更新。</p>
            )}
          </>
        ) : (
          <>
            <label className="radar-field">
              行业关键词
              <textarea
                rows={2}
                value={input}
                onChange={(e) => update(e.target.value)}
                placeholder="例如：工业智能体，AI 机械设计，机器视觉质检"
              />
            </label>
            {data.suggested_keywords.length > 0 && (
              <div className="radar-inline">
                <span className="radar-muted">来自我的 IP</span>
                {data.suggested_keywords.map((k) => (
                  <button
                    type="button"
                    key={k}
                    className="text-button"
                    disabled={terms.includes(k) || terms.length >= 6}
                    onClick={() => update([...terms, k].join("，"))}
                  >
                    ＋ {k}
                  </button>
                ))}
              </div>
            )}
            <div className="radar-inline">
              搜索平台{" "}
              {(["douyin", "xiaohongshu"] as Platform[]).map((p) => (
                <label key={p}>
                  <input
                    type="checkbox"
                    checked={cfg.platforms.includes(p)}
                    onChange={() => set({ ...cfg, platforms: toggle(cfg.platforms, p) })}
                  />
                  {names[p]}
                </label>
              ))}
            </div>
            <p className="radar-muted">平台设置仅用于关键词搜索。已关注的账号会在各自平台更新。</p>
            <h3>低粉爆款条件</h3>
            <div className="radar-inline">
              {(
                [
                  ["max_fans", "粉丝少于", 100, 1000000],
                  ["min_likes", "点赞至少", 1, 10000000],
                  ["multiple", "历史倍数至少", 1, 1000],
                ] as const
              ).map(([k, l, min, max]) => (
                <label className="radar-field" key={k}>
                  {l}
                  <input
                    type="number"
                    min={min}
                    max={max}
                    step={k === "multiple" ? 0.1 : 1}
                    required
                    value={cfg[k] || ""}
                    onChange={(e) => set({ ...cfg, [k]: Number(e.target.value) })}
                  />
                </label>
              ))}
            </div>
            <label>
              <input
                type="checkbox"
                checked={cfg.enabled}
                onChange={() => set({ ...cfg, enabled: !cfg.enabled })}
              />
              工作台在线时按北京时间每天更新，发布未满 72 小时的潜力作品每 6 小时复查
            </label>
          </>
        )}
        <p role="alert">{issue || error}</p>
        <footer>
          <button type="button" className="secondary" onClick={close}>
            取消
          </button>
          <button
            className="primary"
            disabled={
              busy || !!issue || (accountsOnly && !data.sources.length && !data.config.source_ids.length)
            }
          >
            {accountsOnly ? "保存关注名单" : "保存设置"}
          </button>
        </footer>
      </form>
    </Modal>
  );
}
function Editor({
  entry,
  initial,
  busy,
  error,
  close,
  save,
}: {
  entry: Work;
  initial?: Saved;
  busy: boolean;
  error: string;
  close: () => void;
  save: (v: Idea) => void;
}) {
  const [idea, set] = useState<Idea>(initial || entry.idea);
  return (
    <Modal title="编辑我的选题" close={close}>
      <form
        onSubmit={(e) => {
          e.preventDefault();
          save(idea);
        }}
      >
        <Original work={entry} />
        <label className="radar-field">
          选题标题
          <input
            value={idea.title}
            required
            maxLength={180}
            onChange={(e) => set({ ...idea, title: e.target.value })}
          />
        </label>
        <label className="radar-field">
          口播开头
          <textarea
            rows={3}
            maxLength={1000}
            required
            value={idea.hook}
            onChange={(e) => set({ ...idea, hook: e.target.value })}
          />
        </label>
        <label className="radar-field">
          我的切入点
          <textarea
            rows={3}
            maxLength={1000}
            required
            value={idea.angle}
            onChange={(e) => set({ ...idea, angle: e.target.value })}
          />
        </label>
        {initial?.creation_id && <p className="radar-muted">稿件已创建，选题修改只保存在选题库中。</p>}
        <p role="alert">{error}</p>
        <footer>
          <button type="button" className="secondary" onClick={close}>
            取消
          </button>
          <button
            className="primary"
            disabled={busy || ![idea.title, idea.hook, idea.angle].every((k) => k.trim())}
          >
            {initial ? "保存修改" : "加入选题库"}
          </button>
        </footer>
      </form>
    </Modal>
  );
}

type RadarProps = Common & {
  onLibrary: () => void;
  onBench: () => void;
  onProfile: () => void;
  intent: string | null;
  onHandled: () => void;
};
const tabs = { today: "今日推荐", feed: "对标动态", low: "低粉爆款", potential: "潜力爆款" };
type Tab = keyof typeof tabs;
async function createDraft(id: string) {
  return (await api<{ creation_id: string }>(base + "/" + id + "/write", request({}))).creation_id;
}

export function RadarLibrary({ onRadar, onAuthError, onWrite }: Common & { onRadar: () => void }) {
  const { data, error, action, busy, load, mounted } = useRadar(onAuthError);
  const [basis, show] = useState<Evidence | null>(null);
  const [edit, setEdit] = useState<Work | null>(null);
  return (
    <section className="radar-page">
      <div className="radar-bar">
        <h2>来自雷达 · {data?.saved.length ?? 0}</h2>
        <button className="secondary" onClick={onRadar}>
          返回爆款雷达
        </button>
      </div>
      {error && (
        <p role="alert">
          {error}{" "}
          <button className="text-button" onClick={load}>
            重试
          </button>
        </p>
      )}
      {data && !data.saved.length && (
        <p className="radar-empty">在爆款雷达中选择「加入选题库」，即可在这里继续写稿。</p>
      )}
      {data?.saved.map((s) => {
        const current = data.items.find((w) => w.id === s.id);
        return (
          <article key={s.id} className="radar-saved">
            <div>
              <h3>{s.title}</h3>
              <p>{s.hook}</p>
              <small>
                {names[s.evidence.platform]} · {s.evidence.author} · 保存于 {date(s.saved_at)}
                {s.stale && " · 定位或对标资料已变化"}
              </small>
            </div>
            <div className="radar-inline">
              <button className="text-button" onClick={() => show(s.evidence)}>
                回看依据
              </button>
              {current && (
                <button className="secondary" onClick={() => setEdit(current)}>
                  {s.stale ? "重新核对" : "编辑选题"}
                </button>
              )}
              <button
                disabled={busy || (!s.creation_id && !!s.stale)}
                className="primary"
                onClick={() =>
                  void action(async () => {
                    const id = s.creation_id || (await createDraft(s.id));
                    if (mounted.current) onWrite(id);
                  })
                }
              >
                {s.creation_id ? "继续写稿" : "开始写稿"}
              </button>
            </div>
          </article>
        );
      })}
      {basis && <Basis work={basis} close={() => show(null)} />}
      {edit && (
        <Editor
          entry={edit}
          initial={data?.saved.find((s) => s.id === edit.id)}
          busy={busy}
          error={error}
          close={() => setEdit(null)}
          save={(idea) =>
            void action(async () => {
              await storeIdea(
                edit,
                idea,
                data?.saved.find((s) => s.id === edit.id),
              );
              setEdit(null);
            })
          }
        />
      )}
    </section>
  );
}
function CompareBars({ work: w }: { work: Evidence }) {
  const likes = w.metrics.likes,
    base = w.median;
  const max = Math.max(1, likes || 0, base || 0);
  return (
    <div className="radar-bars">
      {(
        [
          ["本条点赞", likes],
          ["历史中位数", base],
        ] as const
      ).map(([label, value]) => (
        <div key={label}>
          <span>{label}</span>
          <i>
            <b style={{ width: (value == null ? 0 : (value / max) * 100) + "%" }} />
          </i>
          <span>{value == null ? "待核实" : count(value)}</span>
        </div>
      ))}
    </div>
  );
}
function storeIdea(w: Work, idea: Idea, existing?: Saved) {
  return api<Saved>(
    base + "/" + w.id + "/idea",
    request(
      {
        title: idea.title,
        angle: idea.angle,
        hook: idea.hook,
        expected_version: existing?.version || 0,
        fingerprint: w.fingerprint,
      },
      "PUT",
    ),
  );
}
export default function TopicRadar({
  onAuthError,
  onWrite,
  onLibrary,
  onBench,
  onProfile,
  intent,
  onHandled,
}: RadarProps) {
  const { data, error, action, busy, load, mounted } = useRadar(onAuthError);
  const [tab, setTab] = useState<Tab>("today"),
    [platform, filter] = useState("all"),
    [days, period] = useState(7),
    [order, sort] = useState("multiple");
  const [query, search] = useState(""),
    [selected, choose] = useState(""),
    [author, selectAuthor] = useState("");
  const [quick, setQuick] = useState("");
  const [settings, manage] = useState<"accounts" | "search" | null>(intent ? "accounts" : null),
    [basis, show] = useState<Evidence | null>(null),
    [edit, setEdit] = useState<Work | null>(null);
  const [ignored, showIgnored] = useState(false);
  const [scope, changeScope] = useState("all");
  const pendingKey = useRef("");
  if (!data)
    return (
      <section className="radar-page">
        {error ? (
          <p role="alert">
            {error} <button onClick={load}>重试</button>
          </p>
        ) : (
          <p>正在读取爆款雷达…</p>
        )}
      </section>
    );
  const cfg = data.config,
    job = data.job;
  const saved = (w: Work) => data.saved.find((s) => s.id === w.id);
  function closeSettings() {
    manage(null);
    onHandled();
  }
  function switchTab(next: Tab) {
    setTab(next);
    choose("");
    showIgnored(false);
    selectAuthor("");
    changeScope("all");
    search("");
    filter("all");
    period(7);
  }
  const empty = !cfg.source_ids.length && !cfg.keywords.length;
  const quickTerms = Array.from(
    new Set(
      quick
        .split(/[，,、\n]/)
        .map((k) => k.trim())
        .filter(Boolean),
    ),
  );
  const invalidQuick =
    empty && (!quickTerms.length || quickTerms.length > 6 || quickTerms.some((k) => k.length > 40));
  const canRefresh = !invalidQuick && !busy && !activeJob(job) && job?.status !== "waiting_user";
  function update() {
    if (!canRefresh) return;
    void action(async () => {
      if (empty) await api(base + "/settings", request({ ...cfg, keywords: quickTerms }, "PUT"));
      pendingKey.current ||= crypto.randomUUID();
      await api(base + "/refresh", request({ request_id: pendingKey.current }));
      setQuick("");
      pendingKey.current = "";
    });
  }
  const rows = data.items.filter((w) => {
    if (platform !== "all" && w.platform !== platform) return false;
    if (days !== 7 && (!w.published_at || Date.now() - Date.parse(w.published_at) > days * 86400000))
      return false;
    if (
      ![w.title, w.author, w.idea.title, w.keyword]
        .join(" ")
        .toLowerCase()
        .includes(query.toLowerCase().trim())
    )
      return false;
    if (tab === "today") return ignored ? w.ignored : data.picks.includes(w.id);
    if (tab === "feed") return w.watched && (!author || author === w.account_url);
    return w.bucket === tab && (scope === "all" || w.watched);
  });
  if (tab === "today") rows.sort((a, b) => data.picks.indexOf(a.id) - data.picks.indexOf(b.id));
  if (tab === "low" || tab === "potential")
    rows.sort((a, b) =>
      order === "multiple" && tab === "low"
        ? (b.multiple || 0) - (a.multiple || 0)
        : (b.metrics.likes || 0) - (a.metrics.likes || 0),
    );
  const w = rows.find((v) => v.id === selected) || rows[0],
    keep = w && saved(w),
    idea = keep || w?.idea;
  const active = activeJob(job);
  const waiting = job?.sources.find((s) => s.status === "waiting_user")?.platform;
  function follow(row: Work) {
    void action(async () => {
      await api(base + "/" + row.id + "/follow", request({}));
      notify("已加入对标分析和关注名单。", "success");
    });
  }
  function start(row: Work) {
    void action(async () => {
      const existing = saved(row);
      if (!existing) await storeIdea(row, row.idea);
      const draft = existing?.creation_id || (await createDraft(row.id));
      if (mounted.current) onWrite(draft);
    });
  }
  return (
    <section className="radar-page" aria-label="爆款雷达">
      <div className="radar-bar">
        <div className="radar-inline">
          <h1>爆款雷达</h1>
          <span className="radar-muted">
            已关注 {cfg.source_ids.length} 个账号 · {cfg.keywords.length} 个关键词
            {job && " · " + date(job.updated_at) + " 更新"}
          </span>
        </div>
        <div className="radar-inline">
          <button className="secondary" onClick={() => manage("accounts")}>
            管理对标账号
          </button>
          <button className="secondary" onClick={() => manage("search")}>
            雷达设置
          </button>
          <button className="primary" disabled={!canRefresh} onClick={update}>
            {active ? "正在更新…" : "刷新雷达"}
          </button>
        </div>
      </div>
      {empty ? (
        <div className="radar-inline radar-search-source">
          <label htmlFor="radar-quick">行业关键词</label>
          <input
            id="radar-quick"
            value={quick}
            placeholder="例如：工业 AI、机器视觉"
            onChange={(e) => {
              setQuick(e.target.value);
              pendingKey.current = "";
            }}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.nativeEvent.isComposing) update();
            }}
          />
          <span className="radar-muted">
            {invalidQuick && quick.trim()
              ? "最多 6 个关键词，每个不超过 40 字"
              : "输入后按回车即可搜索，无需关注账号"}
          </span>
        </div>
      ) : (
        cfg.keywords.length > 0 && (
          <div className="radar-inline radar-search-source">
            <span className="radar-muted">{data.keywords_from_ip ? "提取自「我的 IP」" : "搜索关键词"}</span>
            <span>{cfg.keywords.join(" · ")}</span>
            <span className="radar-muted">{cfg.platforms.map((p) => names[p]).join(" / ")}</span>
          </div>
        )
      )}
      <div className="radar-tabs">
        {(Object.keys(tabs) as Tab[]).map((k) => (
          <button key={k} aria-pressed={tab === k} onClick={() => switchTab(k)}>
            {tabs[k]}
          </button>
        ))}
        <button className="text-button" onClick={onLibrary}>
          选题库 · {data.saved.length}　→
        </button>
      </div>
      {error && (
        <div role="alert">
          {error}{" "}
          <button className="text-button" onClick={load}>
            重新读取
          </button>
        </div>
      )}
      {job && (
        <div className="radar-job">
          <details>
            <summary>
              {job.status === "waiting_user" && waiting
                ? names[waiting] + "需要登录或验证，已读作品已保留。"
                : job.message}
              　·　查看进度
            </summary>
            {job.sources.map((s, i) => (
              <p key={i}>
                {s.title}　{s.message || "等待更新"}
              </p>
            ))}
            {job.candidate_authors != null && (
              <p>发现 {job.candidate_authors} 位待核对作者。本轮按候选点赞量最多核对 10 位。</p>
            )}
          </details>
          {job.status === "waiting_user" && (
            <button
              className="text-button"
              onClick={() =>
                void action(async () => {
                  await showPlatformPage();
                })
              }
            >
              查看平台页面
            </button>
          )}
          {["partial", "interrupted", "failed", "cancelled"].includes(job.status) && (
            <button
              className="text-button"
              disabled={busy}
              onClick={() =>
                void action(async () => {
                  await api("/topic-library/jobs/" + job.id + "/resume", request({}));
                })
              }
            >
              继续未完成部分
            </button>
          )}
          {(active || job.status === "waiting_user") && (
            <button
              className="text-button"
              disabled={busy}
              onClick={() =>
                void action(async () => {
                  await api("/topic-library/jobs/" + job.id + "/cancel", request({}));
                })
              }
            >
              停止更新
            </button>
          )}
        </div>
      )}
      <div className="radar-bar radar-filters">
        <div className="radar-inline">
          <select aria-label="雷达平台" value={platform} onChange={(e) => filter(e.target.value)}>
            <option value="all">全部平台</option>
            <option value="douyin">抖音</option>
            <option value="xiaohongshu">小红书</option>
          </select>
          <select aria-label="发布时间" value={days} onChange={(e) => period(+e.target.value)}>
            <option value="7">近 7 天</option>
            <option value="3">近 3 天</option>
            <option value="1">近 24 小时</option>
          </select>
          {tab === "feed" && (
            <select aria-label="对标账号" value={author} onChange={(e) => selectAuthor(e.target.value)}>
              <option value="">全部对标账号</option>
              {data.sources
                .filter((s) => cfg.source_ids.includes(s.source_id))
                .map((s) => (
                  <option key={s.source_id} value={s.url}>
                    {s.title}
                  </option>
                ))}
            </select>
          )}
          {(tab === "low" || tab === "potential") && (
            <select aria-label="候选来源" value={scope} onChange={(e) => changeScope(e.target.value)}>
              <option value="all">全部来源</option>
              <option value="watch">仅已关注</option>
            </select>
          )}
          {tab === "low" && (
            <select aria-label="爆款排序" value={order} onChange={(e) => sort(e.target.value)}>
              <option value="multiple">按点赞倍数</option>
              <option value="likes">按点赞数</option>
            </select>
          )}
          <input
            type="search"
            placeholder="搜索选题、作品或账号"
            aria-label="搜索雷达"
            value={query}
            onChange={(e) => search(e.target.value)}
          />
        </div>
        {tab === "today" ? (
          <button className="text-button radar-position" onClick={onProfile}>
            我的 IP · {data.profile || "待确认定位"}
          </button>
        ) : (
          <button className="text-button" onClick={() => manage("search")}>
            调整筛选条件
          </button>
        )}
      </div>
      {tab === "today" && data.items.some((v) => v.ignored) && (
        <button className="text-button" onClick={() => showIgnored(!ignored)}>
          {ignored ? "返回今日推荐" : "查看已忽略"}
        </button>
      )}
      {(tab === "low" || tab === "potential") && (
        <p className="radar-muted">
          粉丝少于 {count(cfg.max_fans)} · 至少 {count(cfg.min_likes)} 赞 ·{" "}
          {tab === "low"
            ? "达到历史中位数的 " + cfg.multiple + " 倍"
            : "合格历史少于 5 条或中位数为零，按点赞排序"}{" "}
          · 命中 {rows.length} 条
        </p>
      )}
      {tab === "today" && !w && !job && !empty ? (
        <div className="radar-empty">
          <h2>{data.keywords_from_ip ? "已根据你的 IP 提取行业关键词" : "雷达已准备好"}</h2>
          <p>点击右上角「刷新雷达」开始采集。{cfg.keywords.length > 0 ? "无需先关注对标账号。" : ""}</p>
        </div>
      ) : tab === "today" && !data.profile && !w && !active && !job ? (
        <div className="radar-empty">
          <h2>从你的行业发现选题</h2>
          <p>可以直接按关键词搜索。确认 IP 定位后，还能结合你的业务和受众筛选作品。</p>
          <button className="primary" onClick={onProfile}>
            去确认我的 IP
          </button>
        </div>
      ) : !w ? (
        <div className="radar-empty">
          <h2>
            {active
              ? "正在核对作者与作品"
              : !cfg.source_ids.length && !cfg.keywords.length
                ? "从一个账号或行业关键词开始"
                : "当前没有符合条件的作品"}
          </h2>
          <p>
            {tab === "low" || tab === "potential"
              ? "粉丝数、发布时间和置顶状态需要核实，点赞只按精确值筛选。"
              : tab === "feed" && !cfg.source_ids.length
                ? "关注对标账号后，这里会显示他们最近的作品。"
                : empty
                  ? "在上方填写行业关键词，或选择要关注的对标账号。"
                  : "可以尝试其他关键词，或调整平台与时间范围。"}
          </p>
          {!active && (
            <button className="text-button" onClick={() => manage(tab === "feed" ? "accounts" : "search")}>
              {tab === "feed" ? "选择对标账号" : "编辑搜索条件"}
            </button>
          )}
        </div>
      ) : tab === "today" ? (
        <div className="radar-split">
          <div>
            <div className="radar-bar">
              <h3>
                {ignored ? "已忽略" : "为你推荐"} · {rows.length} 条
              </h3>
              <span className="radar-muted">结合定位与公开数据</span>
            </div>
            {rows.map((v) => (
              <button
                key={v.id}
                className="radar-result"
                aria-pressed={w.id === v.id}
                onClick={() => choose(v.id)}
              >
                <Cover w={v} />
                <span>
                  <strong>{saved(v)?.title || v.idea.title}</strong>
                  <small>
                    {names[v.platform]} · {v.author} · {date(v.published_at)}
                  </small>
                  <small>
                    {metric(v, "likes")} 赞　{metric(v, "comments")} 评论　
                    <em>
                      {v.bucket === "low"
                        ? "低粉爆款 · " + multi(v)
                        : v.bucket === "potential"
                          ? "潜力爆款"
                          : v.watched
                            ? "对标动态"
                            : "行业搜索"}
                    </em>
                  </small>
                </span>
              </button>
            ))}
          </div>
          <article className="radar-detail">
            <div className="radar-bar">
              <span>我的选题</span>
              <button className="text-button" onClick={() => setEdit(w)}>
                编辑选题
              </button>
            </div>
            <h2>{idea.title}</h2>
            <blockquote>{idea.hook}</blockquote>
            <h3>为什么适合我</h3>
            <p>{idea.angle}</p>
            <p className="radar-muted">{idea.reason}</p>
            <div className="radar-bar">
              <h3>参考作品</h3>
              <button className="text-button" onClick={() => show(keep?.evidence || w)}>
                查看完整依据 →
              </button>
            </div>
            <Original work={keep?.evidence || w} />
            <CompareBars work={keep?.evidence || w} />
            {keep?.stale && <p role="alert">定位或资料有变化，请重新核对后保存选题。</p>}
            <footer>
              <button
                className="text-button"
                disabled={busy}
                onClick={() =>
                  void action(async () => {
                    await api(base + "/" + w.id + "/ignore", request({ ignored: !w.ignored }, "PUT"));
                  })
                }
              >
                {w.ignored ? "恢复推荐" : "不感兴趣"}
              </button>
              {keep ? (
                <button className="secondary" onClick={onLibrary}>
                  已加入选题库
                </button>
              ) : (
                <button
                  className="secondary"
                  disabled={busy}
                  onClick={() =>
                    void action(async () => {
                      await storeIdea(w, w.idea);
                      notify("已保存到选题与稿件。", "success");
                    })
                  }
                >
                  加入选题库
                </button>
              )}
              <button
                className="primary"
                disabled={busy || (!!keep?.stale && !keep.creation_id)}
                onClick={() => start(w)}
              >
                {keep?.creation_id ? "继续写稿" : "用此选题写稿"}
              </button>
            </footer>
          </article>
        </div>
      ) : (
        <div className="radar-table">
          <table>
            <thead>
              <tr>
                <th>参考作品</th>
                <th>对标账号</th>
                <th>粉丝</th>
                <th>点赞</th>
                {tab === "feed" ? (
                  <>
                    <th>评论</th>
                    <th>收藏</th>
                  </>
                ) : (
                  <>
                    <th>历史中位数</th>
                    <th>{tab === "low" ? "点赞倍数" : "待核实原因"}</th>
                  </>
                )}
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((v) => (
                <tr key={v.id}>
                  <td>
                    <div className="radar-inline">
                      <Cover w={v} />
                      <div>
                        <button className="radar-title" onClick={() => show(v)}>
                          {v.title}
                        </button>
                        <small>
                          {names[v.platform]} ·{" "}
                          {v.published_at ? date(v.published_at) + " 发布" : date(v.observed_at) + " 发现"}
                        </small>
                      </div>
                    </div>
                  </td>
                  <td>
                    {v.author}
                    {!v.watched && v.account_url && (
                      <button className="text-button" disabled={busy} onClick={() => follow(v)}>
                        加入关注
                      </button>
                    )}
                  </td>
                  <td>{count(v.followers)}</td>
                  <td>{metric(v, "likes")}</td>
                  {tab === "feed" ? (
                    <>
                      <td>{metric(v, "comments")}</td>
                      <td>{metric(v, "saves")}</td>
                    </>
                  ) : (
                    <>
                      <td>{count(v.median)}</td>
                      <td>{tab === "low" ? multi(v) : v.reason}</td>
                    </>
                  )}
                  <td>
                    <button className="text-button" onClick={() => show(v)}>
                      看依据
                    </button>
                    　
                    <button className="text-button" onClick={() => setEdit(v)}>
                      {saved(v) ? "编辑选题" : "转选题"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <p className="radar-note">
        只统计本次及近期读到的公开作品。粉丝数来自作者主页，历史对照使用同类型、已发布满 72 小时的非置顶作品。
      </p>
      {basis && <Basis work={basis} close={() => show(null)} />}
      {settings && (
        <Settings
          accountsOnly={settings === "accounts"}
          data={data}
          intent={intent}
          busy={busy}
          error={error}
          close={closeSettings}
          bench={() => {
            closeSettings();
            onBench();
          }}
          save={(next) =>
            void action(async () => {
              if (settings === "accounts")
                await api(base + "/watchlist", request({ source_ids: next.source_ids }, "PUT"));
              else await api(base + "/settings", request(next, "PUT"));
              pendingKey.current = "";
              closeSettings();
              notify("已保存。点击刷新雷达获取最新作品。", "success");
            })
          }
        />
      )}
      {edit && (
        <Editor
          entry={edit}
          initial={saved(edit)}
          busy={busy}
          error={error}
          close={() => setEdit(null)}
          save={(v) =>
            void action(async () => {
              await storeIdea(edit, v, saved(edit));
              setEdit(null);
              notify("已保存到选题与稿件。", "success");
            })
          }
        />
      )}
    </section>
  );
}
