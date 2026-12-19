import { useEffect, useState } from "react";
import { api } from "./api";
import type { Lead } from "./LeadWorkspace";
import type { Dispatch } from "./LeadExecution";

const headers = { "X-Lead-Workspace": "1" };
export const siteName = (platform: string) => (platform === "xhs" ? "小红书" : "抖音");
type Topic = { id: string; title: string; platform: string; source: string; work: string };
type Feedback = { works: Record<string, number[]>; topics: Topic[] };

export function useFeedback(active: boolean) {
  const [data, setData] = useState<Feedback>();
  const [error, setError] = useState("");
  useEffect(() => {
    if (!active) return;
    let alive = true;
    api<Feedback>("/acquisition/feedback", { headers })
      .then((d) => {
        if (alive) {
          setData(d);
          setError("");
        }
      })
      .catch(() => {
        if (alive) setError("获客复盘读取失败，请重新进入页面。");
      });
    return () => {
      alive = false;
    };
  }, [active]);
  return { data, error, setData, setError };
}

export function PlanTopics({ active, onWrite }: { active: boolean; onWrite: (text: string) => void }) {
  const { data, error, setError, setData } = useFeedback(active);
  async function remove(id: string) {
    try {
      await api("/acquisition", {
        method: "POST",
        headers,
        body: JSON.stringify({ op: "remove", id, title: "plan_topic" }),
      });
      setData((old) => old && { ...old, topics: old.topics.filter((t) => t.id !== id) });
    } catch {
      setError("移除选题失败，请重试。");
    }
  }
  if (!data?.topics.length && !error) return null;
  return (
    <section className="panel lead-desk">
      <h3>获客选题</h3>
      <p>从咨询中保存的选题，不会覆盖已确认的运营计划。</p>
      {error && <p role="alert">{error}</p>}
      {data?.topics.map((t) => (
        <article className="ld-row" key={t.id}>
          <span>
            {siteName(t.platform)} · {t.source}
          </span>
          <strong>{t.title}</strong>
          <button onClick={() => onWrite(t.title)}>创建口播稿</button>
          <button onClick={() => remove(t.id)}>移出计划</button>
        </article>
      ))}
    </section>
  );
}

export function ImportWorkbench({ action }: { action: Dispatch }) {
  const [kind, choose] = useState("线索"),
    [offset, move] = useState(0),
    [error, fail] = useState("");
  const [preview, show] = useState<{ token: string; message: string; sample: string[]; more: boolean }>();
  const [busy, setBusy] = useState(false);
  async function inspect() {
    setBusy(true);
    show(undefined);
    fail("");
    try {
      show(
        await api<NonNullable<typeof preview>>("/acquisition", {
          method: "POST",
          headers,
          body: JSON.stringify({ op: "xhs_import", offset, title: kind }),
        }),
      );
    } catch (e) {
      fail(e instanceof Error ? e.message : "请核对原工作台。");
    } finally {
      setBusy(false);
    }
  }
  return (
    <>
      <h3>从小红书获客工作台导入</h3>
      <p>
        确认本机 8800 端口为本人的原工作台。线索每页 100
        条。只带入有权使用的资料，不导入登录、私信正文或定时任务。
      </p>
      <div className="ld-row">
        <select
          disabled={busy}
          aria-label="导入资料类型"
          value={kind}
          onChange={(e) => {
            choose(e.target.value);
            move(0);
            show(undefined);
          }}
        >
          {["线索", "排除名单", "人设", "话术"].map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select>
        <button disabled={busy} onClick={inspect}>
          预览{kind}
          {kind === "线索" ? " · 第 " + (offset / 100 + 1) + " 页" : ""}
        </button>
      </div>
      {error && <p role="alert">{error}</p>}
      {preview && (
        <>
          <p>
            {preview.message} {preview.sample.join("、")}
          </p>
          <button
            disabled={!preview.sample.length}
            onClick={async () => {
              if (await action("xhs_import", { title: kind, offset, verified: true, id: preview.token }))
                show({ ...preview, sample: [], message: "本页已导入。" });
            }}
          >
            确认导入本页
          </button>
          {preview.more && (
            <button
              onClick={() => {
                move(offset + 100);
                show(undefined);
              }}
            >
              下一页
            </button>
          )}
        </>
      )}
      {!!offset && (
        <button
          disabled={busy}
          onClick={() => {
            move(offset - 100);
            show(undefined);
          }}
        >
          上一页
        </button>
      )}
    </>
  );
}

const categories: [RegExp, string][] = [
  [/多少钱|价格|报价|预算|收费|求价/, "费用怎么计算？哪些服务需要另付费？"],
  [/预约|报名|联系|地址|时间|到店/, "如何预约？开始前需要准备哪些资料？"],
  [/安装|部署|教程|怎么用|步骤/, "从准备到完成，新手最容易卡在哪一步？"],
  [/效果|案例|适合|区别|对比/, "哪些情况适合，哪些情况要换方案？"],
];

function people(rows: Lead[]) {
  return new Set(rows.map((x) => x.platform + ":" + (x.profile || x.id))).size;
}
const qualified = (l: Lead) => ["高意向", "中意向"].includes(l.intent) || l.stage !== "待跟进";
function group(rows: Lead[], key: (l: Lead) => string) {
  const map = new Map<string, Lead[]>();
  for (const l of rows) {
    const k = key(l);
    if (!map.has(k)) map.set(k, []);
    map.get(k)!.push(l);
  }
  return Array.from(map.entries()).sort((a, b) => b[1].length - a[1].length);
}

export function LeadReview({
  rows,
  action,
  onWrite,
  onViral,
  view,
}: {
  rows: Lead[];
  action: Dispatch;
  onWrite: (text: string) => void;
  onViral?: (topic:string) => void;
  view: (row: Lead) => void;
}) {
  const [source, change] = useState("本人作品"),
    [days, period] = useState(0);
  const [choice, select] = useState(""),
    [topic, edit] = useState("");
  const subset = rows.filter(
    (x) => x.source === source && (!days || Date.parse(x.created_at) >= Date.now() - days * 86400000),
  );
  const contacts = subset.filter((x) => x.stage !== "待跟进");
  const deals = contacts.filter((x) => x.stage === "成交");
  const questions = group(
    subset.filter((x) => !["无关", "普通互动"].includes(x.intent)),
    (l) =>
      categories.find(([re]) => re.test(l.text))?.[1] ||
      l.text
        .trim()
        .replace(/[？?。！!]+$/, "")
        .slice(0, 90),
  );
  const selected = subset.find((x) => x.id === choice);
  const own = source === "本人作品";
  const works = group(
    subset.filter((x) => x.work),
    (l) => l.work,
  );
  return (
    <section className="ld-panel">
      <div className="ld-row">
        <h3>获客复盘</h3>
        {["本人作品", "行业对标"].map((k) => (
          <button
            key={k}
            aria-pressed={k === source}
            onClick={() => {
              change(k);
              select("");
            }}
          >
            {k}
          </button>
        ))}
        <select aria-label="复盘范围" value={days} onChange={(e) => period(+e.target.value)}>
          <option value={0}>全部时间</option>
          <option value={7}>近 7 天</option>
          <option value={30}>近 30 天</option>
        </select>
      </div>
      <p>
        {own
          ? "按评论入库时间统计。同一平台按主页去重，缺少主页时按记录计算。有效咨询含中高意向和已跟进记录。"
          : "对标评论仅用于研究需求，不计入本人转化。"}
      </p>
      {own && (
        <div className="ld-summary">
          {[
            ["有效咨询", people(subset.filter(qualified))],
            ["已跟进", people(contacts)],
            ["已成交", people(deals)],
            [
              "跟进成交率",
              contacts.length ? ((100 * people(deals)) / people(contacts)).toFixed(1) + "%" : "—",
            ],
          ].map(([k, v]) => (
            <div key={k}>
              <span>{k}</span>
              <strong>{v}</strong>
            </div>
          ))}
        </div>
      )}
      <h3>高频需求与选题</h3>
      <p>按关键词在本机归类。生成后可修改选题，请删除个人信息再交给 AI。</p>
      {!questions.length && <p className="ld-empty">暂无可归类的评论。先采集作品，或切换来源和时间范围。</p>}
      {questions.map(([label, items]) => (
        <article key={label}>
          <div className="ld-row">
            <strong>{label}</strong>
            <span>
              {items.length} 条 · {people(items)} 人
            </span>
            <button
              onClick={() => {
                select(items[0].id);
                edit((items[0].title && items[0].title !== "手工导入" ? items[0].title + " · " : "") + label);
              }}
            >
              生成选题
            </button>
          </div>
          <details>
            <summary>查看原问题</summary>
            {items.map((l) => (
              <p key={l.id}>
                <button onClick={() => view(l)}>
                  {siteName(l.platform)} · {l.text}
                </button>
              </p>
            ))}
          </details>
          {selected && items.includes(selected) && (
            <div className="ld-row">
              <input
                aria-label="选题草稿"
                maxLength={500}
                value={topic}
                onChange={(e) => edit(e.target.value)}
              />
              <button
                disabled={!topic.trim()}
                onClick={() => action("plan_topic", { id: selected.id, text: topic })}
              >
                加入内容计划
              </button>
              <button disabled={!topic.trim()} className="primary" onClick={() => onWrite(topic)}>
                创建口播稿
              </button>
              {onViral && <button disabled={!topic.trim()} className="secondary" onClick={()=>onViral(topic.trim())}>用这个选题复刻视频</button>}
            </div>
          )}
        </article>
      ))}
      <h3>作品表现</h3>
      {works.map(([url, items]) => (
        <article key={url} className="ld-row">
          <button onClick={() => view(items[0])}>
            {siteName(items[0].platform)} · {items[0].title || url}
          </button>
          <span>
            评论 {items.length}
            {own
              ? " · 有效咨询 " +
                people(items.filter(qualified)) +
                " · 已跟进 " +
                people(items.filter((l) => l.stage !== "待跟进")) +
                " · 成交 " +
                people(items.filter((l) => l.stage === "成交"))
              : ""}
          </span>
        </article>
      ))}
      {own && (
        <details>
          <summary>未成交原因</summary>
          {contacts
            .filter((l) => l.stage === "未成交")
            .map((l) => (
              <p key={l.id}>
                {l.title} ·{" "}
                {[...l.history].reverse().find((h) => h.text && ["未成交", "备注"].includes(h.action))
                  ?.text || "未填写"}
              </p>
            ))}
        </details>
      )}
    </section>
  );
}
