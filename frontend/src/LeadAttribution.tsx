import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "./api";
import type { Lead } from "./LeadWorkspace";
import "./lead-attribution.css";

const headers = { "X-Lead-Workspace": "1" };
type Counts = {
  comments: number;
  people: number;
  unidentified: number;
  inquiries: number;
  confirmed: number;
  contacted: number;
  booked: number;
  deals: number;
};
export type WorkResult = Counts & {
  platform: string;
  work: string;
  title: string;
  account: string | null;
  account_id: string | null;
  binding: string | null;
  source: string;
  views: number | null;
  published_at: string | null;
  observed_at: string | null;
  project: string | null;
  recipe: string | null;
  revision: number | null;
  batch: string | null;
  cost_minor: number | null;
  cost_revision: number;
  per_confirmed: number | null;
  per_deal: number | null;
  lead_ids: string[];
};
type Report = {
  works: WorkResult[];
  total: Counts;
  unknown: string[];
  excluded: number;
  at: string;
  days: number;
  platform: string;
};
type SortKey = "deals" | "booked" | "confirmed" | "inquiries" | "comments" | "per_confirmed";
const labels: Record<SortKey, string> = {
  deals: "成交",
  booked: "预约",
  confirmed: "确认咨询",
  inquiries: "潜在咨询",
  comments: "评论",
  per_confirmed: "单次咨询成本",
};
const recipes: Record<string, string> = {
  viral_edit: "深度复刻",
  viral_story: "短剧带货",
  viral_max: "多图成片",
};
const nameOf = (site: string) => (site === "douyin" ? "抖音" : "小红书");
const money = (cents: number | null) => (cents == null ? "—" : "¥" + (cents / 100).toFixed(2));
const timeLabel = (value: string | null) =>
  value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleDateString() : "未记录";
function CostEntry({ work, refresh }: { work: WorkResult; refresh: () => void }) {
  const [editing, edit] = useState(false);
  const [text, change] = useState("");
  const [revision, version] = useState(0);
  const [message, notify] = useState("");
  const [busy, setBusy] = useState(false);
  async function save() {
    if (busy) return;
    const raw = text.trim();
    if (raw && !/^\d{1,8}(?:\.\d{1,2})?$/.test(raw)) {
      notify("请填写非负金额，最多两位小数。");
      return;
    }
    const [integer, decimal = ""] = raw.split(".");
    const cost_minor = raw ? Number(integer) * 100 + Number(decimal.padEnd(2, "0")) : null;
    setBusy(true);
    try {
      await api("/acquisition/attribution/cost", {
        method: "PUT",
        headers,
        body: JSON.stringify({ work: work.work, platform: work.platform, cost_minor, revision }),
      });
      edit(false);
      notify("");
      refresh();
    } catch (e) {
      notify(e instanceof Error ? e.message : "费用未保存，请刷新后重试。");
      refresh();
    } finally {
      setBusy(false);
    }
  }
  return (
    <div className="la-cost">
      {!editing ? (
        <button
          type="button"
          className="ld-link"
          onClick={() => {
            version(work.cost_revision);
            change(work.cost_minor === null ? "" : (work.cost_minor / 100).toFixed(2));
            edit(true);
            notify("");
          }}
        >
          {work.cost_minor === null ? "登记成本" : "修改成本"}
        </button>
      ) : (
        <>
          <label>
            该作品累计成本（元）
            <input
              type="text"
              inputMode="decimal"
              maxLength={11}
              placeholder="如 120.00，留空清除"
              disabled={busy}
              value={text}
              onChange={(e) => change(e.target.value)}
            />
          </label>
          <button
            type="button"
            className="primary"
            disabled={busy || work.cost_revision !== revision}
            onClick={save}
          >
            保存成本
          </button>
          <button type="button" disabled={busy} onClick={() => edit(false)}>
            取消
          </button>
          {(message || work.cost_revision !== revision) && (
            <span role="alert">{message || "其他窗口已更新，请取消后重新编辑。"}</span>
          )}
        </>
      )}
    </div>
  );
}
function Evidence({ ids, rows, view }: { ids: string[]; rows: Map<string, Lead>; view: (l: Lead) => void }) {
  const [limit, more] = useState(10);
  return (
    <div className="la-evidence">
      {ids.slice(0, limit).map((id) => {
        const l = rows.get(id);
        if (!l || l.excluded || l.source !== "本人作品") return null;
        return (
          <button type="button" key={id} onClick={() => view(l)}>
            <span>
              {nameOf(l.platform)} · {l.nickname}　{l.intent}
            </span>
            <strong>{l.text}</strong>
            <span>
              {l.outcome || "未确认"} · {l.stage} ↗
            </span>
          </button>
        );
      })}
      {ids.length > limit && (
        <button type="button" onClick={() => more(limit + 20)}>
          再看 20 条评论
        </button>
      )}
    </div>
  );
}

export default function LeadAttribution({
  rows,
  days,
  platform,
  view,
  prepare,
}: {
  rows: Lead[];
  days: number;
  platform: string;
  view: (l: Lead) => void;
  prepare: (w: WorkResult) => void;
}) {
  const [result, show] = useState<Report>();
  const [error, fail] = useState("");
  const [sort, order] = useState<SortKey>("deals");
  const [search, query] = useState("");
  const [count, limit] = useState(12);
  const seq = useRef(0);
  const current = useRef<AbortController | null>(null);
  const refresh = useCallback(async () => {
    const id = ++seq.current;
    current.current?.abort();
    const controller = new AbortController();
    current.current = controller;
    try {
      const params = new URLSearchParams({ platform, days: String(days) });
      const report = await api<Report>("/acquisition/attribution?" + params, {
        headers,
        signal: AbortSignal.any([controller.signal, AbortSignal.timeout(25000)]),
      });
      if (id === seq.current) {
        show(report);
        fail("");
      }
    } catch (e) {
      if (id === seq.current && !controller.signal.aborted)
        fail(e instanceof Error ? e.message : "暂时无法读取作品数据。");
    }
  }, [platform, days]);
  useEffect(() => {
    void refresh();
    const timer = setInterval(() => {
      if (!document.hidden) void refresh();
    }, 30000);
    return () => {
      seq.current++;
      current.current?.abort();
      clearInterval(timer);
    };
  }, [refresh]);
  const data = result?.days === days && result.platform === platform ? result : null;
  if (!data)
    return (
      <div className="ld-row" role="status">
        {error || "正在读取本人作品…"}
        {error && <button onClick={refresh}>重试</button>}
      </div>
    );
  const { total } = data;
  const byId = new Map(rows.map((r) => [r.id, r]));
  const works = data.works.filter((w) =>
    [w.title, w.account, w.work, w.project, w.recipe && recipes[w.recipe]]
      .join(" ")
      .toLowerCase()
      .includes(search.trim().toLowerCase()),
  );
  const ranking = days && sort === "per_confirmed" ? "deals" : sort;
  works.sort((a, b) =>
    ranking === "per_confirmed"
      ? (a.per_confirmed ?? Infinity) - (b.per_confirmed ?? Infinity)
      : b[ranking] - a[ranking],
  );
  return (
    <div className="la-view">
      <div className="la-top">
        <div>
          <h3>作品获客</h3>
          <span>按已关联作品统计 · {data.works.length} 条作品</span>
          <span>
            跟进成交率 {total.contacted ? ((100 * total.deals) / total.contacted).toFixed(1) + "%" : "—"}
          </span>
        </div>
        <button type="button" onClick={refresh}>
          刷新作品数据
        </button>
      </div>
      {error && <p role="alert">{error}　以下保留上次读取的结果。</p>}
      <div className="la-summary">
        {(
          [
            ["潜在咨询", total.inquiries],
            ["确认咨询", total.confirmed],
            ["已跟进", total.contacted],
            ["已预约", total.booked],
            ["已成交", total.deals],
          ] as const
        ).map(([name, n]) => (
          <div key={name}>
            <span>{name}</span>
            <strong>{n.toLocaleString()}</strong>
          </div>
        ))}
      </div>
      <p className="la-explain">
        按评论入库时间统计，同平台主页去重。缺少主页的 {total.unidentified} 条按记录计。已排除 {data.excluded}{" "}
        条。{days ? "期间筛选仅展示有对应评论的作品，单位成本请查看全部时间。" : ""}
      </p>
      <details className="la-definition">
        <summary>统计口径与来源</summary>
        <p>
          潜在咨询含中高意向、已跟进和人工确认。确认咨询只看人工登记的咨询、预约或成交。已跟进以跟进进度为准。预约和成交分别记录，成交不会补算预约。
        </p>
        <p>
          同一人在不同作品下分别计入作品，总计按平台和主页再去重。没有作品链接的评论、行业对标和排除名单不计入。平台播放量是最近可用累计值。单次咨询成本用作品累计成本除以确认咨询数，每笔成交成本按去重的成交客户数计算。未知或无分母显示“—”。
        </p>
      </details>
      {data.unknown.length > 0 && (
        <details className="la-unknown">
          <summary>待核对来源 · {data.unknown.length} 条评论</summary>
          <p>没有完整的作品链接，暂不计入任何作品。导入评论时可填写关联作品。</p>
          <Evidence ids={data.unknown} rows={byId} view={view} />
        </details>
      )}
      {!!data.works.length && (
        <div className="la-tools">
          <input
            aria-label="搜索本人作品"
            placeholder="搜索作品、账号、配方或项目"
            value={search}
            onChange={(e) => {
              query(e.target.value);
              limit(12);
            }}
          />
          <select aria-label="作品排序" value={ranking} onChange={(e) => order(e.target.value as SortKey)}>
            {(Object.keys(labels) as SortKey[])
              .filter((k) => k !== "per_confirmed" || !days)
              .map((k) => (
                <option key={k} value={k}>
                  {labels[k]}
                  {k === "per_confirmed" ? "从低到高" : "从高到低"}
                </option>
              ))}
          </select>
        </div>
      )}
      {!works.length && (
        <p className="ld-empty">
          {data.works.length
            ? "没有符合条件的作品。"
            : "暂无关联作品。采集时选「指定作品 → 本人作品」，或在导入评论时填写作品链接。"}
        </p>
      )}
      {works.slice(0, count).map((w) => (
        <article className="la-work" key={w.work}>
          <div className="la-work-head">
            <div>
              <span>
                {nameOf(w.platform)} · {w.account || "未核实发布账号"} · {w.source} ·{" "}
                {w.work.split("/").pop()}
              </span>
              <h4>{w.title}</h4>
              {w.project && (
                <span className="la-project">
                  {w.project}　{(w.recipe && recipes[w.recipe]) || w.recipe}{" "}
                  {w.revision != null ? " · 版本 " + w.revision : ""}
                  {w.batch ? " · 成片 " + w.batch : ""}
                </span>
              )}
            </div>
            <button type="button" onClick={() => prepare(w)}>
              准备采集
            </button>
          </div>
          <div className="la-grid">
            {[
              ["播放 / 阅读", w.views?.toLocaleString() ?? "—"],
              ["评论", w.comments],
              ["潜在咨询", w.inquiries],
              ["确认咨询", w.confirmed],
              ["已跟进", w.contacted],
              ["预约", w.booked],
              ["成交", w.deals],
            ].map(([name, n]) => (
              <div key={name}>
                <span>{name}</span>
                <b>{n}</b>
              </div>
            ))}
          </div>
          <div className="la-spend">
            <span>
              累计成本 <b>{money(w.cost_minor)}</b>
            </span>
            {!days && (
              <>
                <span>
                  每次咨询 <b>{money(w.per_confirmed)}</b>
                </span>
                <span>
                  每笔成交 <b>{money(w.per_deal)}</b>
                </span>
              </>
            )}
            <CostEntry work={w} refresh={refresh} />
          </div>
          <details>
            <summary>核对评论与来源 · {w.comments} 条</summary>
            <p>
              {w.work}　发布 {timeLabel(w.published_at)}　统计 {timeLabel(w.observed_at)}
            </p>
            <Evidence ids={w.lead_ids} rows={byId} view={view} />
          </details>
        </article>
      ))}
      {works.length > count && (
        <button type="button" onClick={() => limit(count + 12)}>
          再看 12 条作品
        </button>
      )}
    </div>
  );
}
