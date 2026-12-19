import { lazy, Suspense, useEffect, useRef, useState } from "react";
import { api } from "./api";
import { useConfirmDialog } from "./ConfirmDialog";
import { showPlatformPage } from "./PlatformBrowser";
import type { AppMenuEntry } from "./AppChrome";
import { isAuthenticationError } from "./feedback-policy";
import "./lead-workspace.css";
import LeadExecution, {
  type Account,
  type Item,
  type Execution,
  Reconcile,
  eligible,
  describe,
} from "./LeadExecution";

import { LeadReview, ImportWorkbench, siteName } from "./LeadReview";
const SpiderRadar = lazy(() => import("./lead-radar/weaver/LeadRadar"));
const LeadRadar = lazy(() => import("./lead-radar/LeadRadar"));
const tabs = ["采集任务", "评论判定", "线索库", "跟进队列", "定时监控", "人设与话术", "获客复盘"] as const;
const modes = {
  search: "关键词搜索",
  work: "指定作品",
  account: "账号主页",
  manual: "导入评论",
  nurture: "养号互动",
};
const empty = {
  platform: "douyin",
  target: "",
  profile: "",
  mode: "search",
  source: "行业对标",
  videos: 3,
  comments: 30,
  positive: "",
  negative: "",
  area: "",
  intent: "",
  exclude: "",
  days: 0,
  min_comments: 0,
  skip_author: true,
  ai: false,
  persona: "p0",
  lines: "",
  like: 0,
  save: 0,
  share: 0,
};
const levels = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"],
  stages = ["待跟进", "已联系", "成交", "未成交"];
type Config = typeof empty;
export type Lead = {
  persona?: string;
  platform: string;
  excluded: boolean;
  binding: string;
  id: string;
  nickname: string;
  text: string;
  title: string;
  work: string;
  keyword: string;
  region: string;
  profile: string;
  stage: string;
  intent: string;
  reason: string;
  source: string;
  account: string;
  method: string;
  created_at: string;
  outcome?: "未确认" | "确认咨询" | "已预约";
  history: { at: string; action: string; text: string }[];
};
type Run = {
  execution?: Execution;
  results?: { name: string; channel: string; message: string }[];
  id: string;
  title: string;
  status: string;
  message: string;
  account: string;
  config: Config;
  added: number;
  waiting: boolean;
  created_at: string;
  works: { url: string; title: string; count: number }[];
};
type Asset = { id: string; title: string; text: string; builtin?: boolean };
type Desk = {
  scheduled: { id: string; ids: string[]; error?: string; due: number; platform: string }[];
  exclude: { id: string; name: string; platform: string; reason: string }[];
  lead: Lead[];
  run: Run[];
  monitor: {
    execution?: Execution;
    id: string;
    title: string;
    account: string;
    interval: number;
    enabled: boolean;
    next: number;
    message: string;
    config: Config;
  }[];
  queue: Item[];
  persona: Asset[];
  template: Asset[];
  accounts: Account[];
  ready: boolean;
  provider: string;
  defaults?: { config: Config };
};
const headers = { "X-Lead-Workspace": "1" };
const clock = (value: string | number) =>
  new Date(value).toLocaleString("zh-CN", {
    month: "2-digit",
    day: "2-digit",
    hour: "2-digit",
    minute: "2-digit",
  });
const active = (r: Run) => ["queued", "running"].includes(r.status);
const status: Record<string, string> = {
  running: "读取中",
  queued: "排队中",
  succeeded: "已完成",
  failed: "未完成",
  cancelled: "已停止",
  interrupted: "已中断",
};
function download(rows: Lead[]) {
  const escape = (x: string) => '"' + (/^\s*[=+@-]/.test(x) ? "'" : "") + x.replaceAll('"', '""') + '"';
  const lines = [
    ["平台", "昵称", "评论", "判断", "理由", "进度", "来源", "作品", "关键词", "地区", "时间"],
    ...rows.map((r) => [
      siteName(r.platform),
      r.nickname,
      r.text,
      r.intent,
      r.reason,
      r.stage,
      r.source,
      r.work,
      r.keyword,
      r.region,
      r.created_at,
    ]),
  ];
  const a = document.createElement("a");
  a.href = URL.createObjectURL(
    new Blob(["\uFEFF" + lines.map((l) => l.map(escape).join(",")).join("\r\n")], {
      type: "text/csv;charset=utf-8",
    }),
  );
  a.download = "客户线索.csv";
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 10000);
}
export default function LeadWorkspace({
  fromHome = false,
  onLeaveStudio,
  canNavigate,
  onStudioNavigate,
  onNavigate,
  onAuthError,
  originWork,
  onWrite,
  onViral,
  incomingFilters,
  onDismissFilters,
}: {
  incomingFilters?: { name: string; intent: string; negative: string };
  onDismissFilters?: () => void;
  fromHome?: boolean;
  onLeaveStudio?: () => void;
  canNavigate: (entry: AppMenuEntry) => boolean;
  onStudioNavigate: (entry: AppMenuEntry) => void;
  onWrite: (brief: string) => void;
  onViral?: (topic: string) => void;
  originWork: { platform: string; url: string; account: string } | null;
  onNavigate: (entry: AppMenuEntry) => void;
  onAuthError: (e: unknown) => void;
}) {
  const confirm = useConfirmDialog();
  const [tab, setTab] = useState<(typeof tabs)[number]>("采集任务");
  const [data, setData] = useState<Desk>(),
    [cfg, setCfg] = useState(empty);
  const [busy, setBusy] = useState(false),
    [message, note] = useState(""),
    [error, fail] = useState("");
  const [scope, setScope] = useState<{ platform: string; account: string } | null>(() =>
    fromHome ? { platform: "", account: "" } : null,
  );
  const [radar, setRadar] = useState<"spider" | "overview" | null>(fromHome ? "overview" : null);
  useEffect(() => {
    if (fromHome) {
      setScope({ platform: "", account: "" });
      setRadar("overview");
    }
  }, [fromHome]);
  const [syncFailed, setSyncFailed] = useState(false);
  const [filtersOpen, setFiltersOpen] = useState(false);
  const [allSites, setAllSites] = useState(false);
  const [period, setPeriod] = useState(60),
    [search, query] = useState(""),
    [intent, level] = useState(""),
    [stage, filterStage] = useState(""),
    [origin, setOrigin] = useState("");
  const [business, setBusiness] = useState("");
  const [byPerson, groupPeople] = useState(false);
  const [picked, pick] = useState<string[]>([]),
    [current, see] = useState(""),
    [page, go] = useState(0),
    [sort, order] = useState("最新");
  const [memo, write] = useState(""),
    [draft, draftText] = useState(""),
    [record, edit] = useState<Asset>({ id: "", title: "", text: "" });
  const [kind, chooseKind] = useState<"persona" | "template">("persona"),
    [history, showHistory] = useState(false);
  const [postTitle, setPostTitle] = useState(""),
    [intro, setIntro] = useState("");
  const [selectedQueue, selectQueue] = useState<string[]>([]);
  const serial = useRef(0),
    initialized = useRef(false),
    lock = useRef(false);
  const update = (patch: Partial<Config>) => setCfg((c) => ({ ...c, ...patch }));
  const show = (e: unknown) =>
    isAuthenticationError(e) ? onAuthError(e) : fail(e instanceof Error ? e.message : "操作未完成，请重试。");
  async function load() {
    const seq = ++serial.current;
    try {
      const next = await api<Desk>("/acquisition", { headers });
      if (seq !== serial.current) return;
      setSyncFailed(false);
      setData(next);
      if (!initialized.current) {
        initialized.current = true;
        const platform = originWork?.platform || next.defaults?.config.platform || "douyin";
        const options = next.accounts.filter((a) => a.platform === platform);
        const acc =
          options.find((x) => x.account && x.account === originWork?.account) ??
          options.find((x) => x.selected) ??
          (options.length === 1 ? options[0] : null);
        if (originWork) {
          const url = originWork.url
            .split(/[?#]/)[0]
            .replace(/\/$/, "")
            .replace("https://douyin.com/", "https://www.douyin.com/");
          setCfg({
            ...empty,
            ...next.defaults?.config,
            platform,
            profile: acc?.id || "",
            target: url,
            mode: "work",
            source: "本人作品",
          });
          if (originWork.account && originWork.account !== acc?.account)
            note("未匹配原发布账号，请先核对读取账号。");
          if (url && next.lead.some((x) => x.work === url && x.source === "本人作品")) {
            setTab("评论判定");
            query(url);
            setOrigin("本人作品");
          }
        } else setCfg({ ...empty, ...next.defaults?.config, platform, profile: acc?.id || "" });
      } else {
        setCfg((old) => {
          const options = next.accounts.filter((a) => a.platform === old.platform);
          return old.profile || options.length !== 1 || !options[0].tag
            ? old
            : { ...old, profile: options[0].id };
        });
      }
    } catch (e) {
      if (seq === serial.current) {
        setSyncFailed(true);
        show(e);
      }
    }
  }
  useEffect(() => {
    void load();
    const timer = setInterval(() => {
      if (!document.hidden && !lock.current) void load();
    }, 4500);
    return () => {
      serial.current++;
      clearInterval(timer);
    };
  }, []);
  const switchTo = (v: (typeof tabs)[number]) => {
    if (v === "跟进队列") {
      showHistory(false);
      selectQueue([]);
    }
    setTab(v);
    go(0);
    pick([]);
    see("");
    write("");
    draftText("");
    query("");
    level("");
    filterStage("");
    setBusiness("");
    setOrigin("");
    note("");
    fail("");
  };
  async function action(op: string, params: object = {}, next?: (typeof tabs)[number]) {
    if (lock.current) return false;
    if (op === "enqueue" && "ids" in params && Array.isArray(params.ids)) {
      const chosen = params.ids as string[];
      if (data?.lead.some((l) => chosen.includes(l.id) && l.platform !== cfg.platform)) {
        fail("批量跟进请先选择同一平台的线索，核对顶部平台后再试。");
        return false;
      }
    }
    lock.current = true;
    setBusy(true);
    fail("");
    note("");
    try {
      const res = await api<{ message?: string; reply?: string }>("/acquisition", {
        method: "POST",
        headers,
        body: JSON.stringify({ op, platform: cfg.platform, request: crypto.randomUUID(), ...params }),
      });
      if (next) {
        if (next === "跟进队列" && op === "enqueue" && "id" in params) {
          const destination = data?.lead.find((l) => l.id === params.id)?.platform;
          if (destination && destination !== cfg.platform) {
            const options = data?.accounts.filter((a) => a.platform === destination) || [];
            setCfg({
              ...empty,
              platform: destination,
              profile:
                (options.find((a) => a.selected) ?? (options.length === 1 ? options[0] : null))?.id || "",
            });
            setAllSites(false);
            setPostTitle("");
            setIntro("");
          }
        }
        switchTo(next);
      }
      if (res.reply) draftText(res.reply);
      note(res.message || "");
      await load();
      return true;
    } catch (e) {
      show(e);
      return false;
    } finally {
      lock.current = false;
      setBusy(false);
    }
  }
  const remove = async (title: string, id: string) => {
    if (
      await confirm({
        title: "删除这条记录？",
        message: title === "lead" ? "一并删除这条线索的本地跟进历史和队列记录。" : "删除后无法恢复。",
        confirmLabel: "删除",
        tone: "danger",
      })
    ) {
      if (await action("remove", { title, id })) {
        pick(picked.filter((x) => x !== id));
        see("");
      }
    }
  };
  const copy = async (value: string) => {
    try {
      await navigator.clipboard.writeText(value);
      note("已复制到剪贴板。");
    } catch {
      fail("无法自动复制，请选中文字后手动复制。");
    }
  };
  const studioLoading = (
    <div className="ld-studio-loading" role="status">
      <strong>AI 传媒总部</strong>
      <span>{error || "正在加载工作室…"}</span>
      <button
        type="button"
        className="secondary"
        onClick={() => {
          setScope(null);
          setRadar(null);
          onLeaveStudio?.();
        }}
      >
        返回工作台
      </button>
    </div>
  );
  if (!data && fromHome) return studioLoading;
  if (!data)
    return (
      <section className="lead-desk">
        <h2>智能获客</h2>
        {error || "正在读取本机资料…"}
      </section>
    );
  const Dashboard = radar === "spider" ? SpiderRadar : LeadRadar;
  const isXhs = cfg.platform === "xhs",
    platformName = siteName(cfg.platform);
  const accounts = data.accounts.filter((a) => a.platform === cfg.platform);
  const run = data.run.filter((r) => (r.config.platform || "douyin") === cfg.platform);
  const lead =
    allSites && ["线索库", "评论判定", "获客复盘"].includes(tab)
      ? data.lead
      : data.lead.filter((l) => l.platform === cfg.platform);
  const queue = data.queue.filter((q) => q.platform === cfg.platform);
  const monitor = data.monitor.filter((r) => (r.config.platform || "douyin") === cfg.platform);
  const changePlatform = (platform: string) => {
    switchTo(tab);
    setAllSites(false);
    selectQueue([]);
    setPostTitle("");
    setIntro("");
    const options = data.accounts.filter((a) => a.platform === platform);
    setCfg({
      ...empty,
      ...data.defaults?.config,
      platform,
      profile: (options.find((a) => a.selected) ?? (options.length === 1 ? options[0] : null))?.id || "",
    });
  };
  const real = lead.filter((l) => !["无关", "普通互动"].includes(l.intent));
  const account = accounts.find((a) => a.id === cfg.profile);
  const todo = queue.filter((q) => q.status === "待处理");
  const high = real.filter((l) => l.intent === "高意向");
  const closed = lead.filter((l) => l.stage === "成交");
  const focus = lead.find((l) => l.id === current);
  const matched = (tab === "评论判定" ? lead : real).filter(
    (l) =>
      (!business || l.persona === business) &&
      (!intent || l.intent === intent) &&
      (!stage || l.stage === stage) &&
      (!origin || l.source === origin) &&
      [l.nickname, l.text, l.keyword, l.title, l.region, l.work]
        .join(" ")
        .toLowerCase()
        .includes(search.toLowerCase()),
  );
  if (sort === "意向优先") matched.sort((a, b) => levels.indexOf(a.intent) - levels.indexOf(b.intent));
  if (sort === "最早") matched.reverse();
  const seen = new Set<string>();
  const list =
    tab === "线索库" && byPerson
      ? matched.filter((l) => {
          const key = l.platform + ":" + (l.profile || l.id);
          if (seen.has(key)) return false;
          seen.add(key);
          return true;
        })
      : matched;
  const shown = list.slice(page * 10, page * 10 + 10);
  const rows = list.filter((l) => picked.includes(l.id));
  const activeRun = run.find(active);
  const persona = (
    <label>
      判断人设
      <select value={cfg.persona} onChange={(e) => update({ persona: e.target.value })}>
        {data.persona.map((x) => (
          <option key={x.id} value={x.id}>
            {x.title}
          </option>
        ))}
      </select>
    </label>
  );
  const number = (key: keyof Config, title: string, min: number, max: number) => (
    <label>
      {title}
      <input
        type="number"
        min={min}
        max={max}
        value={Number(cfg[key])}
        onChange={(e) => update({ [key]: Number(e.target.value) })}
      />
    </label>
  );
  const field = (key: keyof Config, title: string, hint: string) => (
    <label>
      {title}
      <input
        value={String(cfg[key])}
        placeholder={hint}
        onChange={(e) => update({ [key]: e.target.value })}
      />
    </label>
  );
  const askAI = () =>
    confirm({
      title: "使用所选 AI 分析？",
      message:
        "将评论正文、判断人设和所填参考话术提交给 " +
        data.provider +
        "。请确认有权使用这些内容，服务可能收费。",
      confirmLabel: "继续",
    });
  const start = async (monitor = false) => {
    if (cfg.ai && cfg.mode !== "nurture" && !(await askAI())) return;
    if (
      monitor &&
      !(await confirm({
        title: "开启定时读取？",
        message:
          "工作台运行期间每 " +
          period +
          " 分钟按此条件读取" +
          platformName +
          "。" +
          (cfg.ai ? "每轮新评论也会按设置提交给 AI。" : "") +
          "可随时暂停，未授权任何对外互动。",
        confirmLabel: "开启监控",
      }))
    )
      return;
    await action(
      monitor ? "monitor" : "start",
      { config: cfg, interval: period },
      monitor ? "定时监控" : undefined,
    );
  };
  const isManual = cfg.mode === "manual",
    isWork = cfg.mode === "work",
    nurture = cfg.mode === "nurture";
  const template = (
    <select
      aria-label="选择话术"
      onChange={(e) => {
        if (e.target.value) draftText(e.target.value);
        e.target.value = "";
      }}
      defaultValue=""
    >
      <option value="">选择常用话术</option>
      {data.template.map((x) => (
        <option key={x.id} value={x.text}>
          {x.title}
        </option>
      ))}
    </select>
  );
  const open = async (id: string) => {
    await action("open", { id, title: cfg.profile });
  };
  const panel = radar && (
    <Suspense fallback={fromHome ? studioLoading : <span>正在加载…</span>}>
      <Dashboard
        rows={data.lead}
        queue={data.queue}
        accounts={data.accounts}
        initialPlatform={scope?.platform ?? (allSites ? "" : cfg.platform)}
        initialAccount={scope?.account ?? (allSites ? "" : cfg.profile)}
        error={syncFailed}
        fromHome={fromHome}
        canNavigate={canNavigate}
        onLaunch={(entry: AppMenuEntry) => {
          if (!canNavigate(entry)) return;
          setRadar(null);
          setScope(null);
          onLeaveStudio?.();
          if (entry === "acquisition") switchTo("采集任务");
          onStudioNavigate(entry);
        }}
        onOverview={() => setRadar("overview")}
        onSpider={(platform: string, account: string) => {
          setScope({ platform, account });
          setRadar("spider");
        }}
        onClose={() => {
          if (fromHome) onLeaveStudio?.();
          setScope(null);
          setRadar(null);
        }}
        onInspect={(row) => {
          if (fromHome) {
            onLeaveStudio?.();
            onStudioNavigate("acquisition");
          }
          setScope(null);
          setRadar(null);
          switchTo("评论判定");
          setAllSites(row.platform !== cfg.platform);
          query(row.text);
          see(row.id);
        }}
      />
    </Suspense>
  );
  if (fromHome) return panel || studioLoading;
  return (
    <section className="lead-desk" aria-busy={busy}>
      <header>
        <div>
          <h2>智能获客</h2>
          <span>从{platformName}评论发现需求，跟进每一条有效咨询</span>
        </div>
        <div className="ld-row">
          <button disabled={busy} className="primary" type="button" onClick={() => setRadar("spider")}>
            获客雷达
          </button>
          <button disabled={busy} type="button" onClick={() => setRadar("overview")}>
            运营全景
          </button>
          <select
            aria-label="获客平台"
            value={cfg.platform}
            disabled={busy}
            onChange={(e) => changePlatform(e.target.value)}
          >
            <option value="douyin">抖音</option>
            <option value="xhs">小红书</option>
          </select>
          <select
            aria-label={"获客使用的" + platformName + "账号"}
            value={cfg.profile}
            onChange={(e) => {
              update({ profile: e.target.value });
              selectQueue([]);
            }}
          >
            <option value="">
              {accounts.length ? "选择" + platformName + "账号" : "工作台" + platformName + "账号"}
            </option>
            {accounts.map((a) => (
              <option key={a.id} value={a.id}>
                {a.name}
                {a.tag ? " · " + a.tag.slice(-6) : ""}
              </option>
            ))}
          </select>
          <button
            disabled={busy}
            onClick={() =>
              action(
                "start",
                { config: { ...empty, platform: cfg.platform, profile: cfg.profile, mode: "connect" } },
                "采集任务",
              )
            }
          >
            连接{platformName}
          </button>
        </div>
      </header>
      {panel}
      <div className="ld-kpis">
        {(
          [
            ["已读评论", lead.length, "评论判定"],
            ["高意向", high.length, "线索库"],
            ["待跟进", real.filter((l) => l.stage === "待跟进").length, "线索库"],
            ["待办互动", todo.length, "跟进队列"],
            ["已成交", closed.length, "评论判定"],
          ] as const
        ).map(([label, count, dest], i) => (
          <button
            key={label}
            onClick={() => {
              switchTo(dest);
              if (i === 1) level("高意向");
              if (i === 2) filterStage("待跟进");
              if (i === 3) showHistory(false);
              if (i === 4) filterStage("成交");
            }}
          >
            <span>{label}</span>
            <strong>{count}</strong>
          </button>
        ))}
      </div>
      <nav className="ld-nav">
        {tabs.map((x) => (
          <button key={x} aria-pressed={tab === x} onClick={() => switchTo(x)}>
            {x}
          </button>
        ))}
      </nav>
      {["线索库", "评论判定", "获客复盘"].includes(tab) && (
        <div className="ld-row ld-scope">
          <label className="ld-check">
            <input
              type="checkbox"
              checked={allSites}
              onChange={(e) => {
                switchTo(tab);
                setAllSites(e.target.checked);
              }}
            />
            查看全部平台
          </label>
          {tab === "线索库" && (
            <label className="ld-check">
              <input
                type="checkbox"
                checked={byPerson}
                onChange={(e) => {
                  groupPeople(e.target.checked);
                  go(0);
                  pick([]);
                  see("");
                }}
              />
              按客户合并 · {list.length} 条
            </label>
          )}
          <span>
            {allSites ? "抖音与小红书分开识别客户，分平台执行跟进。" : platformName + " · 当前平台"}
          </span>
        </div>
      )}
      {tab === "获客复盘" && (
        <LeadReview
          rows={lead}
          action={action}
          onWrite={onWrite}
          onViral={onViral}
          platform={allSites ? "" : cfg.platform}
          prepare={(work) => {
            const profile = data.accounts.find(
              (a) =>
                a.platform === work.platform &&
                ((work.binding && a.id === work.binding) ||
                  (!work.binding && work.account_id && a.account === work.account_id)),
            );
            switchTo("采集任务");
            setAllSites(false);
            selectQueue([]);
            setPostTitle("");
            setIntro("");
            setCfg({
              ...empty,
              platform: work.platform,
              mode: "work",
              source: "本人作品",
              target: work.work,
              profile: profile?.id || "",
            });
            note(
              profile
                ? "已带入作品，请核对后再开始采集。"
                : "已带入作品，未匹配到发布账号，请先核对读取账号。",
            );
          }}
          view={(l) => {
            switchTo("评论判定");
            see(l.id);
            query(l.work || l.text);
          }}
        />
      )}
      {activeRun?.waiting && (
        <div className="ld-row ld-callout">
          请完成{platformName}登录或验证。
          <button onClick={() => showPlatformPage().catch(show)}>打开原页面</button>
        </div>
      )}
      {(error || message || busy) && (
        <div className={"ld-notice" + (error ? " ld-error" : "")} role={error ? "alert" : "status"}>
          {error || (busy ? "正在处理…" : message)}
        </div>
      )}
      <fieldset disabled={busy}>
        {tab === "采集任务" && (
          <div className="ld-split">
            <section className="ld-panel">
              <div className="ld-row">
                <h3>新建任务</h3>
                <button className="ld-link" onClick={() => action("defaults", { config: cfg })}>
                  保存常用配置
                </button>
              </div>
              {incomingFilters && (
                <div className="ld-kit-import">
                  <h4>行业包 · {incomingFilters.name}</h4>
                  <p>高意向词　{incomingFilters.intent || "留空"}</p>
                  <p>评论排除　{incomingFilters.negative || "留空"}</p>
                  <div className="ld-row">
                    <button
                      type="button"
                      className="primary"
                      disabled={nurture}
                      onClick={() => {
                        update({ intent: incomingFilters.intent, negative: incomingFilters.negative });
                        setFiltersOpen(true);
                        onDismissFilters?.();
                        note("已填入两个筛选条件。请核对作品、平台和账号，尚未开始采集。");
                      }}
                    >
                      替换本次筛选词
                    </button>
                    <button type="button" onClick={onDismissFilters}>
                      忽略行业包
                    </button>
                  </div>
                  {nurture && <p>切到评论采集方式后可应用。</p>}
                </div>
              )}
              <div className="ld-modes">
                {Object.entries(modes).map(([id, title]) => (
                  <button
                    key={id}
                    aria-pressed={cfg.mode === id}
                    onClick={() => update({ mode: id, target: "" })}
                  >
                    {title}
                  </button>
                ))}
              </div>
              {field(
                "target",
                isManual
                  ? "关联作品（可选）"
                  : isWork
                    ? isXhs
                      ? "小红书笔记链接"
                      : "抖音作品链接"
                    : cfg.mode === "account"
                      ? platformName + "主页链接"
                      : "搜索关键词",
                isManual || isWork
                  ? isXhs
                    ? "https://www.xiaohongshu.com/explore/…"
                    : "https://www.douyin.com/video/…"
                  : cfg.mode === "account"
                    ? isXhs
                      ? "https://www.xiaohongshu.com/user/profile/…"
                      : "https://www.douyin.com/user/…"
                    : "例如  上海办公室装修",
              )}
              {isManual && (
                <label>
                  评论内容
                  <textarea
                    rows={5}
                    value={cfg.lines}
                    placeholder={"每行一条，可用 昵称|地区|评论 的格式\n小林|上海|怎么预约量房？"}
                    onChange={(e) => update({ lines: e.target.value })}
                  />
                </label>
              )}
              <div className="ld-grid">
                {isWork || isManual ? (
                  <label>
                    作品归属
                    <select value={cfg.source} onChange={(e) => update({ source: e.target.value })}>
                      <option>行业对标</option>
                      <option>本人作品</option>
                    </select>
                  </label>
                ) : (
                  number("videos", "最多作品数", 1, 30)
                )}
                {nurture
                  ? number("like", "点赞计划（%）", 0, 100)
                  : number("comments", isManual ? "最多导入条数" : "每个作品最多评论数", 1, 120)}
                {nurture ? (
                  <>
                    {number("save", "收藏计划（%）", 0, 100)}
                    {number("share", "分享计划（%）", 0, 100)}
                  </>
                ) : (
                  <>
                    {persona}
                    <label>
                      判定方式
                      <select
                        value={cfg.ai ? "ai" : "local"}
                        onChange={(e) => update({ ai: e.target.value === "ai" })}
                      >
                        <option value="local">仅本地规则</option>
                        <option value="ai">规则 + {data.provider === "codex" ? "Codex" : "CodeBuddy"}</option>
                      </select>
                    </label>
                  </>
                )}
              </div>
              {!nurture && (
                <details open={filtersOpen} onToggle={(e) => setFiltersOpen(e.currentTarget.open)}>
                  <summary>高级筛选与意向词</summary>
                  <div className="ld-grid">
                    {!isManual && !isWork && (
                      <>
                        {field("positive", "标题包含", "多个词用空格隔开")}
                        {field("exclude", "标题排除", "如 招聘 转让")}
                        {number("days", "发布天数内（0 不限）", 0, 365)}
                        {number("min_comments", "最少评论数", 0, 10000000)}
                      </>
                    )}
                    {field("area", "评论地区", "如 上海 苏州")}
                    {field("negative", "评论排除", "如 加盟 广告")}
                    {field("intent", "高意向词", "如 预算 到店")}
                    <label className="ld-check">
                      <input
                        type="checkbox"
                        checked={cfg.skip_author}
                        onChange={(e) => update({ skip_author: e.target.checked })}
                      />
                      排除可识别的作者评论
                    </label>
                  </div>
                </details>
              )}
              {!isManual && (
                <LeadExecution
                  key={cfg.platform + cfg.mode + cfg.profile}
                  config={cfg}
                  account={account}
                  templates={data.template}
                  action={action}
                  interval={period}
                />
              )}
              <p>
                {nurture
                  ? "可仅生成待办，或确认后连续浏览并按设定概率互动。分享只复制链接，会覆盖剪贴板。"
                  : isManual
                    ? "仅导入你有权使用的评论。请移除联系方式，重复评论将自动跳过。"
                    : "使用已有" +
                      platformName +
                      "登录，只读取当前可见的公开评论。搜索和主页采集归为行业对标。请遵守平台规则。"}
              </p>
              <div className="ld-row">
                <button className="primary" onClick={() => start()}>
                  {isManual ? "导入并判定" : nurture ? "仅生成待办" : "开始采集"}
                </button>
                {!isManual && !nurture && (
                  <>
                    <button onClick={() => start(true)}>设为监控</button>
                    <select aria-label="监控间隔" value={period} onChange={(e) => setPeriod(+e.target.value)}>
                      {[15, 30, 60, 180, 720, 1440].map((n) => (
                        <option value={n} key={n}>
                          每 {n} 分钟
                        </option>
                      ))}
                    </select>
                  </>
                )}
              </div>
            </section>
            <aside>
              <section className="ld-panel">
                <div className="ld-row">
                  <h3>最近任务</h3>
                  <button className="ld-link" onClick={() => void load()}>
                    刷新
                  </button>
                </div>
                {!run.length && (
                  <div className="ld-empty">
                    <strong>还没有采集记录</strong>
                    <p>先选一条熟悉的作品，看看观众最关心什么。</p>
                    <button onClick={() => update({ mode: "manual", target: "" })}>从已有评论开始</button>
                  </div>
                )}
                {run.map((r) => (
                  <article key={r.id}>
                    <b>{r.title}</b>
                    <p>
                      {clock(r.created_at)} · {r.account} · {status[r.status]}
                    </p>
                    <p>{r.message}</p>
                    {r.config.mode === "work" && (
                      <button
                        className="ld-link"
                        onClick={() => {
                          switchTo("评论判定");
                          query(r.config.target);
                          setOrigin(r.config.source);
                        }}
                      >
                        查看作品评论
                      </button>
                    )}
                    {r.works.length > 0 && (
                      <details>
                        <summary>查看 {r.works.length} 条作品</summary>
                        {r.works.map((w) => (
                          <p key={w.url}>
                            {w.count} 条 · {w.title || w.url}
                          </p>
                        ))}
                      </details>
                    )}
                    {!!r.results?.length && (
                      <details>
                        <summary>操作记录 · {r.results.length}</summary>
                        {r.results.map((item, i) => (
                          <p key={i}>
                            {item.channel} · {item.name} · {item.message}
                          </p>
                        ))}
                      </details>
                    )}
                    {active(r) ? (
                      <button onClick={() => action("stop", { id: r.id })}>停止</button>
                    ) : r.execution ? (
                      <button
                        onClick={() => {
                          showHistory(false);
                          switchTo("跟进队列");
                        }}
                      >
                        核对队列
                      </button>
                    ) : (
                      <button
                        onClick={async () => {
                          if (!r.config.ai || (await askAI())) await action("rerun", { id: r.id });
                        }}
                      >
                        重跑
                      </button>
                    )}
                  </article>
                ))}
              </section>
              <section className="ld-panel">
                <h3>工作台连接</h3>
                <p>
                  {data.ready ? "内置浏览器已就绪" : "平台读取需要桌面窗口，仍可导入评论。"} ·{" "}
                  {data.provider === "codex" ? "Codex" : "CodeBuddy"}
                </p>
                <div className="ld-row">
                  {(
                    [
                      ["ip", "我的 IP"],
                      ["publishing", "作品发布"],
                      ["connection", "AI 设置"],
                    ] as const
                  ).map(([k, label]) => (
                    <button className="ld-link" key={k} onClick={() => onNavigate(k)}>
                      {label}
                    </button>
                  ))}
                </div>
              </section>
            </aside>
          </div>
        )}

        {(tab === "线索库" || tab === "评论判定") && (
          <>
            <div className="ld-row ld-filter">
              <select
                aria-label="业务人设筛选"
                value={business}
                onChange={(e) => {
                  setBusiness(e.target.value);
                  go(0);
                  pick([]);
                  see("");
                }}
              >
                <option value="">全部业务人设</option>
                {data.persona.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.title}
                  </option>
                ))}
              </select>
              <input
                type="search"
                value={search}
                onChange={(e) => {
                  query(e.target.value);
                  go(0);
                }}
                aria-label="搜索线索"
                placeholder="昵称、评论、地区或作品"
              />
              {(
                [
                  ["全部意向", intent, level, tab === "线索库" ? levels.slice(0, 4) : levels],
                  ["跟进进度", stage, filterStage, stages],
                  ["全部来源", origin, setOrigin, ["本人作品", "行业对标"]],
                ] as const
              ).map(([title, value, change, values]) => (
                <select
                  key={title}
                  aria-label={title}
                  value={value}
                  onChange={(e) => {
                    change(e.target.value);
                    go(0);
                  }}
                >
                  <option value="">{title}</option>
                  {values.map((v) => (
                    <option key={v}>{v}</option>
                  ))}
                </select>
              ))}
              <select value={sort} aria-label="排序" onChange={(e) => order(e.target.value)}>
                <option>最新</option>
                <option>最早</option>
                <option>意向优先</option>
              </select>
              <button disabled={!list.length} onClick={() => download(rows.length ? rows : list)}>
                导出 CSV
              </button>
            </div>
            <div className={"ld-list" + (focus ? " ld-selected" : "")}>
              <section className="ld-panel">
                <div className="ld-row">
                  <h3>
                    {tab} · {list.length}
                  </h3>
                  <label className="ld-check">
                    <input
                      type="checkbox"
                      checked={!!shown.length && shown.every((x) => picked.includes(x.id))}
                      onChange={(e) =>
                        pick(
                          e.target.checked
                            ? Array.from(new Set([...picked, ...shown.map((x) => x.id)]))
                            : picked.filter((id) => !shown.some((r) => r.id === id)),
                        )
                      }
                    />
                    本页全选
                  </label>
                </div>
                {rows.length > 0 && (
                  <div className="ld-batch">
                    <div className="ld-row">
                      <span>已选 {rows.length} 条</span>
                      {persona}
                      <button
                        onClick={async () => {
                          if (await askAI())
                            await action(
                              "judge",
                              { ids: rows.map((x) => x.id), title: cfg.persona },
                              "采集任务",
                            );
                        }}
                      >
                        AI 判定
                      </button>
                      <button
                        onClick={() =>
                          action("enqueue", { ids: rows.map((x) => x.id), channel: "关注" }, "跟进队列")
                        }
                      >
                        加入关注队列
                      </button>
                    </div>
                    <div className="ld-row">
                      {template}
                      <input
                        maxLength={1600}
                        aria-label="批量私信话术"
                        placeholder="支持 {昵称} 和 {评论}"
                        value={draft}
                        onChange={(e) => draftText(e.target.value)}
                      />
                      <button
                        disabled={!draft.trim()}
                        onClick={() =>
                          action("enqueue", { ids: rows.map((x) => x.id), text: draft }, "跟进队列")
                        }
                      >
                        加入私信队列
                      </button>
                    </div>
                  </div>
                )}
                {!shown.length && (
                  <div className="ld-empty">
                    <strong>{list.length ? "本页没有更多记录" : "没有符合条件的记录"}</strong>
                    <p>线索库展示意向和待判断评论。全部记录可在评论判定中查看。</p>
                    <button onClick={() => switchTo("采集任务")}>新建采集任务</button>
                  </div>
                )}
                {shown.map((l) => (
                  <div key={l.id} className={"ld-entry" + (l.id === current ? " is-focus" : "")}>
                    <input
                      aria-label={"选择 " + l.nickname}
                      type="checkbox"
                      checked={picked.includes(l.id)}
                      onChange={(e) =>
                        pick(e.target.checked ? [...picked, l.id] : picked.filter((x) => x !== l.id))
                      }
                    />
                    <button
                      onClick={() => {
                        see(l.id);
                        write("");
                        draftText("");
                      }}
                    >
                      <div>
                        <b>{l.nickname}</b>{" "}
                        <span>
                          {siteName(l.platform)} · {l.excluded ? "已排除 · " : ""}
                          {l.region} · {l.source} · {clock(l.created_at)}
                        </span>
                        <p>{l.text}</p>
                      </div>
                      <div>
                        <em>{l.intent}</em>
                        <span>{l.stage}</span>
                      </div>
                    </button>
                  </div>
                ))}
                <div className="ld-row ld-pages">
                  <button disabled={!page} onClick={() => go(page - 1)}>
                    上一页
                  </button>
                  {page + 1} / {Math.max(1, Math.ceil(list.length / 10))}
                  <button disabled={(page + 1) * 10 >= list.length} onClick={() => go(page + 1)}>
                    下一页
                  </button>
                </div>
              </section>
              {focus && (
                <aside className="ld-panel">
                  <div className="ld-row">
                    <h3>{focus.nickname}</h3>
                    <button className="ld-link" onClick={() => see("")}>
                      关闭详情
                    </button>
                  </div>
                  <p>
                    {siteName(focus.platform)} · {focus.source} · {focus.account} ·{" "}
                    {focus.title || focus.keyword}
                  </p>
                  {focus.work && (
                    <div className="ld-row">
                      <button onClick={() => copy(focus.work)}>复制作品链接</button>
                      <button
                        onClick={() => {
                          switchTo("评论判定");
                          query(focus.work);
                          setOrigin(focus.source);
                        }}
                      >
                        同作品评论
                      </button>
                      {focus.source === "本人作品" && (
                        <button onClick={() => onNavigate("content")}>内容中心</button>
                      )}
                    </div>
                  )}
                  <blockquote>{focus.text}</blockquote>
                  {focus.profile && (
                    <details>
                      <summary>同一客户的其他咨询</summary>
                      {data.lead
                        .filter(
                          (l) =>
                            l.id !== focus.id && l.platform === focus.platform && l.profile === focus.profile,
                        )
                        .map((l) => (
                          <p key={l.id}>
                            <button
                              onClick={() => {
                                see(l.id);
                                draftText("");
                                write("");
                              }}
                            >
                              {l.text}
                            </button>{" "}
                            · {l.stage}
                          </p>
                        ))}
                    </details>
                  )}
                  {focus.excluded ? (
                    <p>已排除，可在人设与话术中恢复。</p>
                  ) : (
                    <button onClick={() => action("exclude", { id: focus.id, text: memo })}>
                      加入排除名单
                    </button>
                  )}
                  <p>
                    {focus.method} · {focus.reason}
                  </p>
                  {focus.source === "本人作品" && !focus.excluded && (
                    <label>
                      获客确认
                      <select
                        aria-label="获客确认"
                        disabled={busy}
                        value={focus.outcome ?? "未确认"}
                        onChange={(e) =>
                          action("outcome", {
                            id: focus.id,
                            platform: focus.platform,
                            outcome: e.target.value,
                            text: memo,
                          })
                        }
                      >
                        <option>未确认</option>
                        <option>确认咨询</option>
                        <option>已预约</option>
                      </select>
                      <small>只记录已核实的结果。预约也计入确认咨询，成交请在跟进进度中登记。</small>
                    </label>
                  )}
                  <label>
                    跟进备注
                    <input
                      maxLength={500}
                      placeholder="记录需求或修正原因"
                      value={memo}
                      onChange={(e) => write(e.target.value)}
                    />
                  </label>
                  <div className="ld-row">
                    <select
                      aria-label="人工修正"
                      value={focus.intent}
                      onChange={(e) => action("review", { id: focus.id, intent: e.target.value, text: memo })}
                    >
                      {levels.map((x) => (
                        <option key={x}>{x}</option>
                      ))}
                    </select>
                    <select
                      value={focus.stage}
                      aria-label="更新跟进进度"
                      onChange={(e) => action("review", { id: focus.id, stage: e.target.value, text: memo })}
                    >
                      {stages.map((x) => (
                        <option key={x}>{x}</option>
                      ))}
                    </select>
                    <button
                      disabled={!memo.trim()}
                      onClick={async () => {
                        if (await action("review", { id: focus.id, text: memo })) write("");
                      }}
                    >
                      存备注
                    </button>
                  </div>
                  <div className="ld-row">
                    {template}
                    <button onClick={() => action("reference", { id: focus.id })}>查企业知识</button>
                    <button
                      onClick={async () => {
                        if (await askAI())
                          await action("reply", { id: focus.id, title: cfg.persona, text: draft });
                      }}
                    >
                      AI 拟回复
                    </button>
                  </div>
                  <textarea
                    aria-label="回复草稿"
                    placeholder="先准备回复，再由你确认发送"
                    value={draft}
                    maxLength={1600}
                    onChange={(e) => draftText(e.target.value)}
                    rows={3}
                  />
                  <div className="ld-row">
                    <button
                      className="primary"
                      disabled={!draft.trim()}
                      onClick={() => action("enqueue", { id: focus.id, text: draft }, "跟进队列")}
                    >
                      加入私信队列
                    </button>
                    <button onClick={() => action("enqueue", { id: focus.id, channel: "关注" }, "跟进队列")}>
                      待关注
                    </button>
                    {focus.platform === "xhs" &&
                      focus.work &&
                      focus.profile &&
                      ["评论", "首作评论", "首作点赞", "首作收藏"].map((channel) => (
                        <button
                          key={channel}
                          disabled={focus.excluded || (channel.endsWith("评论") && !draft.trim())}
                          onClick={() =>
                            action(
                              "enqueue",
                              { id: focus.id, channel, text: channel.endsWith("评论") ? draft : "" },
                              "跟进队列",
                            )
                          }
                        >
                          {channel === "评论" ? "原笔记评论" : channel}
                        </button>
                      ))}
                    <button className="ld-link" onClick={() => remove("lead", focus.id)}>
                      删除
                    </button>
                  </div>
                  {focus.history
                    .slice()
                    .reverse()
                    .map((h, i) => (
                      <article key={i}>
                        <b>{h.action}</b> · {clock(h.at)}
                        <p>{h.text}</p>
                      </article>
                    ))}
                </aside>
              )}
            </div>
          </>
        )}
        {tab === "跟进队列" && (
          <section className="ld-panel">
            <div className="ld-row">
              <h3>
                {history ? "触达记录" : "待处理"} · {history ? queue.length - todo.length : todo.length}
              </h3>
              <button onClick={() => showHistory(!history)}>{history ? "查看待办" : "查看记录"}</button>
              <button onClick={() => onNavigate("publishing")}>作品发布</button>
            </div>
            <details className="ld-execution">
              <summary>{isXhs ? "小红书图文" : "抖音作品"} · 分步发布</summary>
              <p>
                使用上方已核验的账号。先打开创作者中心，自行上传
                {isXhs ? "图片并核对顺序" : "视频，完成封面等设置"}
                。返回工作台后可填写文案，只有最后确认才会提交。
              </p>
              <label>
                作品标题
                <input
                  value={postTitle}
                  maxLength={isXhs ? 20 : 60}
                  onChange={(e) => setPostTitle(e.target.value)}
                />
              </label>
              <label>
                作品简介
                <textarea
                  value={intro}
                  maxLength={1600}
                  onChange={(e) => setIntro(e.target.value)}
                  rows={3}
                />
              </label>
              <div className="ld-row">
                <button
                  disabled={!account?.tag}
                  onClick={() => action("publish_open", { id: account?.id, account_tag: account?.tag })}
                >
                  打开上传页
                </button>
                <button
                  disabled={!account?.tag || !postTitle.trim() || !intro.trim()}
                  onClick={async () => {
                    if (
                      await confirm({
                        title: "填写当前作品？",
                        message: "将覆盖当前编辑页的标题和简介，不会提交。",
                        details: [postTitle, intro],
                        confirmLabel: "填写文案",
                      })
                    )
                      await action("publish_fill", {
                        id: account?.id,
                        account_tag: account?.tag,
                        title: postTitle,
                        text: intro,
                      });
                  }}
                >
                  填写标题和简介
                </button>
                <button
                  disabled={!account?.tag || !postTitle.trim() || !intro.trim()}
                  onClick={async () => {
                    if (
                      await confirm({
                        title: "发布当前" + platformName + "作品？",
                        message: "请确认已核对作品、账号和文案，提交后作品可能对外展示。",
                        details: [account?.name + " · " + account?.tag.slice(-6), postTitle, intro],
                        confirmLabel: "确认发布到" + platformName,
                        tone: "danger",
                      })
                    )
                      await action("publish_submit", {
                        id: account?.id,
                        account_tag: account?.tag,
                        title: postTitle,
                        text: intro,
                        verified: true,
                      });
                  }}
                >
                  提交作品
                </button>
              </div>
            </details>
            {data.scheduled
              .filter((s) => s.platform === cfg.platform)
              .map((s) => (
                <article key={s.id}>
                  {s.error || "已排期"} · {new Date(s.due * 1000).toLocaleString()} · {s.ids.length} 项{" "}
                  <button onClick={() => action("cancel_schedule", { id: s.id })}>取消排期</button>
                </article>
              ))}
            {!history && (
              <>
                <p>勾选当前账号的待办，可先试运行。没有准确主页的私信、关注只支持人工处理。</p>
                <LeadExecution
                  key={cfg.platform + cfg.profile}
                  config={cfg}
                  account={account}
                  templates={data.template}
                  interval={period}
                  action={action}
                  items={queue}
                  selected={selectedQueue}
                  setSelected={selectQueue}
                />
              </>
            )}
            {queue
              .filter((r) => r.status === "待核对")
              .map((r) => (
                <Reconcile key={r.id} item={r} action={action} />
              ))}
            {queue
              .filter((r) => r.status !== "待核对" && history === (r.status !== "待处理"))
              .map((r) => (
                <article key={r.id}>
                  {!history && (
                    <input
                      type="checkbox"
                      aria-label={"选择待办 " + r.name}
                      disabled={!eligible(r, account)}
                      checked={eligible(r, account) && selectedQueue.includes(r.id)}
                      onChange={(e) =>
                        selectQueue(
                          e.target.checked
                            ? [...selectedQueue, r.id]
                            : selectedQueue.filter((x) => x !== r.id),
                        )
                      }
                    />
                  )}{" "}
                  <b>{r.name}</b> · {r.channel} · {r.status} · {clock(r.created_at)}
                  <p>
                    {r.text}
                    {r.note && " · " + r.note}
                  </p>
                  <div className="ld-row">
                    {r.text && <button onClick={() => copy(r.text)}>复制内容</button>}
                    {!history && (
                      <>
                        {r.url && <button onClick={() => open(r.id)}>打开抖音页面</button>}
                        <button onClick={() => action("done", { id: r.id })}>登记已完成</button>
                        <button onClick={() => action("done", { id: r.id, channel: "跳过" })}>跳过</button>
                      </>
                    )}
                    <button className="ld-link" onClick={() => remove("queue", r.id)}>
                      移除
                    </button>
                  </div>
                </article>
              ))}
            {(history ? queue.length === todo.length : !todo.length) && (
              <div className="ld-empty">暂无记录。在线索库勾选评论，准备话术或安排关注。</div>
            )}
          </section>
        )}
        {tab === "定时监控" && (
          <section className="ld-panel">
            <div className="ld-row">
              <h3>监控任务 · {monitor.length}</h3>
              <button
                className="primary"
                onClick={() => {
                  switchTo("采集任务");
                  update({ mode: "search", target: "" });
                }}
              >
                新建监控
              </button>
            </div>
            <p>
              在采集任务中选择条件和间隔，点击「设为监控」。仅在工作台运行时定时读取，发生异常会暂停。暂停后不再发起新的对外操作。
            </p>
            {monitor.map((r) => (
              <article key={r.id}>
                <b>{r.title}</b> · {r.account} · {r.enabled ? "下次 " + clock(r.next * 1000) : "已暂停"} · 每{" "}
                {r.interval} 分钟{r.execution && <p className="ld-warning">{describe(r.execution)}</p>}
                <p>{r.message}</p>
                <div className="ld-row">
                  <button
                    disabled={!!r.execution && !r.enabled}
                    onClick={async () => {
                      if (
                        !r.execution ||
                        (await confirm({
                          title: "立即执行自动触达？",
                          message: r.account + " · " + r.title + " · " + describe(r.execution),
                          confirmLabel: "确认执行",
                          tone: "danger",
                        }))
                      )
                        await action("edit", { id: r.id, verified: true }, "采集任务");
                    }}
                  >
                    立即运行
                  </button>
                  <button
                    onClick={async () => {
                      if (
                        r.enabled ||
                        !r.execution ||
                        (await confirm({
                          title: "恢复自动触达？",
                          message: r.account + " · " + r.title + " · " + describe(r.execution),
                          confirmLabel: "确认恢复",
                          tone: "danger",
                        }))
                      )
                        await action("toggle", { id: r.id, verified: true });
                    }}
                  >
                    {r.enabled ? "暂停" : "恢复"}
                  </button>
                  <button onClick={() => remove("monitor", r.id)}>删除</button>
                </div>
              </article>
            ))}
          </section>
        )}
        {tab === "人设与话术" && (
          <div className="ld-split">
            <section className="ld-panel">
              <div className="ld-row">
                {(["persona", "template"] as const).map((k) => (
                  <button
                    key={k}
                    aria-pressed={k === kind}
                    onClick={() => {
                      chooseKind(k);
                      edit({ id: "", title: "", text: "" });
                    }}
                  >
                    {k === "persona" ? "判断人设" : "私信话术"}
                  </button>
                ))}
              </div>
              {data[kind].map((r) => (
                <article key={r.id}>
                  <strong>{r.title}</strong>
                  <p>{r.text}</p>
                  <div className="ld-row">
                    {kind === "persona" && (
                      <button aria-pressed={cfg.persona === r.id} onClick={() => update({ persona: r.id })}>
                        {cfg.persona === r.id ? "当前使用" : "使用"}
                      </button>
                    )}
                    <button onClick={() => edit({ ...r, id: r.builtin ? "" : r.id })}>
                      {r.builtin ? "复制为自定义" : "编辑"}
                    </button>
                    {!r.builtin && <button onClick={() => remove(kind, r.id)}>删除</button>}
                  </div>
                </article>
              ))}
              {!data[kind].length && (
                <p>
                  可用 {"{昵称}"} 和 {"{评论}"} 自动填入对象和原话。
                </p>
              )}
            </section>
            <aside>
              <section className="ld-panel">
                <h3>
                  {record.id ? "编辑" : "新建"}
                  {kind === "persona" ? "人设" : "话术"}
                </h3>
                <label>
                  名称
                  <input
                    maxLength={90}
                    value={record.title}
                    onChange={(e) => edit({ ...record, title: e.target.value })}
                  />
                </label>
                <label>
                  内容
                  <textarea
                    rows={6}
                    maxLength={1600}
                    value={record.text}
                    onChange={(e) => edit({ ...record, text: e.target.value })}
                  />
                </label>
                <div className="ld-row">
                  <button
                    className="primary"
                    onClick={async () => {
                      if (await action(kind, { title: record.title, text: record.text, id: record.id }))
                        edit({ id: "", title: "", text: "" });
                    }}
                  >
                    保存
                  </button>
                  <button onClick={() => edit({ id: "", title: "", text: "" })}>清空</button>
                </div>
              </section>
              <section className="ld-panel">
                <h3>排除名单</h3>
                {data.exclude
                  .filter((e) => e.platform === cfg.platform)
                  .map((e) => (
                    <p key={e.id}>
                      {e.name} · {e.reason}
                      <button onClick={() => action("restore", { id: e.id })}>移出名单</button>
                    </p>
                  ))}
                <p>已排除的对象不能加入或执行触达。没有主页时只排除该条记录。</p>
              </section>
              <section className="ld-panel">
                {isXhs ? (
                  <ImportWorkbench action={action} />
                ) : (
                  <>
                    <h3>从获客 Agent 导入</h3>
                    <p>
                      可选。请先启动本机原项目（端口 8790）。读取最近 500
                      条线索、已有话术或人设，保留原数据。请确认仅导入有权使用的资料。
                    </p>
                    <div className="ld-row">
                      {["线索", "人设", "话术"].map((title) => (
                        <button key={title} onClick={() => action("legacy", { title })}>
                          导入{title}
                        </button>
                      ))}
                    </div>
                  </>
                )}
              </section>
            </aside>
          </div>
        )}
      </fieldset>
    </section>
  );
}
