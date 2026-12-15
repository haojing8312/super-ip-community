import { useEffect, useState } from "react";
import { useConfirmDialog } from "./ConfirmDialog";

export type Account = {
  platform: string;
  id: string;
  name: string;
  selected: boolean;
  account?: string;
  tag: string;
};
export type Item = {
  platform: string;
  excluded?: boolean;
  id: string;
  lead: string;
  name: string;
  text: string;
  channel: string;
  status: string;
  url: string;
  created_at: string;
  binding: string;
  proof: string;
  note?: string;
};
export type Execution = {
  platform: string;
  account_tag: string;
  mode: "live" | "preview";
  auto_dm: boolean;
  auto_follow: boolean;
  dm_limit: number;
  follow_limit: number;
  template: string;
  gap: number;
};
export type Dispatch = (
  op: string,
  params: object,
  next?: "采集任务" | "定时监控" | "跟进队列",
) => Promise<boolean>;
type Config = {
  platform: string;
  intent: string;
  persona: string;
  mode: string;
  profile: string;
  target: string;
  videos: number;
  ai: boolean;
  like: number;
  save: number;
  share: number;
};
type Props = {
  config: Config;
  account?: Account;
  templates: { id: string; title: string; text: string }[];
  interval: number;
  action: Dispatch;
  items?: Item[];
  selected?: string[];
  setSelected?: (value: string[]) => void;
};

export function describe(plan: Execution) {
  return [
    plan.auto_follow ? "关注最多 " + plan.follow_limit + " 人" : "",
    plan.auto_dm ? "私信最多 " + plan.dm_limit + " 人，话术「" + plan.template + "」" : "",
  ]
    .filter(Boolean)
    .join("，");
}
export function eligible(r: Item, account?: Account) {
  return (
    !!account?.tag &&
    !r.excluded &&
    account.platform === r.platform &&
    (!r.binding || r.binding === account.id) &&
    r.status === "待处理" &&
    (r.platform === "xhs"
      ? r.url.startsWith(
          "https://www.xiaohongshu.com/" +
            (["互动", "评论"].includes(r.channel) ? "explore/" : "user/profile/"),
        )
      : r.channel === "互动"
        ? r.url.startsWith("https://www.douyin.com/video/")
        : r.url.startsWith("https://www.douyin.com/user/"))
  );
}
export function Reconcile({ item, action }: { item: Item; action: Dispatch }) {
  const confirm = useConfirmDialog();
  async function resolve(completed: boolean) {
    if (
      await confirm({
        title: "已在平台上核对结果？",
        message: item.channel + " · " + item.name + " · " + item.text,
        note: completed
          ? "将记为完成，不再重复操作。"
          : "仅在确认操作未生效时选择。移回待处理后仍需重新确认。",
        confirmLabel: completed ? "登记已执行" : "确认未执行",
        tone: "danger",
      })
    ) {
      await action("resolve", { id: item.id, proofs: { [item.id]: item.proof }, verified: true, completed });
    }
  }
  return (
    <article className="ld-warning">
      <strong>
        待核对 · {item.name} · {item.channel}
      </strong>
      <p>
        {item.note} · {item.text}
      </p>
      <div className="ld-row">
        <button onClick={() => action("open", { id: item.id })}>打开平台核对</button>
        <button onClick={() => resolve(true)}>已执行</button>
        <button onClick={() => resolve(false)}>未执行</button>
      </div>
    </article>
  );
}

export default function LeadExecution({
  config,
  account,
  templates,
  interval,
  action,
  items,
  selected,
  setSelected,
}: Props) {
  const confirm = useConfirmDialog();
  const [gap, setGap] = useState(20),
    [dwell, setDwell] = useState(5),
    [force, setForce] = useState(false);
  const [follow, setFollow] = useState(false),
    [dm, setDm] = useState(false),
    [template, setTemplate] = useState("");
  const [followLimit, setFollowLimit] = useState(10),
    [dmLimit, setDmLimit] = useState(10);
  const [due, setDue] = useState("");
  const [consent, setConsent] = useState(false);
  const choices = (items || []).filter((r) => eligible(r, account));
  const rows = choices.filter((r) => selected?.includes(r.id));
  const nurture = !items && config.mode === "nurture";
  const outreach = !items && !nurture;
  const blocked =
    !account?.tag ||
    (items ? !rows.length || rows.length > 100 : !config.target.trim()) ||
    (outreach && ((!follow && !dm) || (dm && !template.trim())));
  const consentScope = JSON.stringify([
    account?.tag,
    due,
    config.platform,
    config.target,
    config.intent,
    config.persona,
    template,
    dmLimit,
    dm,
    rows.map((row) => row.proof),
  ]);
  useEffect(() => setConsent(false), [consentScope]);
  const needsPermission = !!(dm || rows.some((x) => x.channel === "私信"));
  const run = async (live: boolean, monitor = false) => {
    if (!account?.tag || blocked || (live && needsPermission && !consent)) return;
    const execution: Execution & {
      permission: boolean;
      profile: string;
      confirm: boolean;
      dwell: number;
      force: boolean;
    } = {
      platform: config.platform,
      permission: consent,
      profile: account.id,
      account_tag: account.tag,
      mode: live ? "live" : "preview",
      confirm: live,
      gap,
      dwell,
      force,
      auto_dm: dm,
      auto_follow: follow,
      dm_limit: dmLimit,
      follow_limit: followLimit,
      template: dm ? template : "",
    };
    const when = live && items && due ? Math.round(new Date(due).getTime() / 1000) : 0;
    const summary = items
      ? (when ? due.replace("T", " ") + " 到时自动执行，" : "") +
        "按列表顺序处理 " +
        rows.length +
        " 条记录。" +
        (rows.some((x) => x.channel.startsWith("首作")) ? "首作以执行时目标主页第一篇可见笔记为准。" : "")
      : nurture
        ? "关键词「" +
          config.target +
          "」，最多浏览 " +
          config.videos +
          " 条，每条 " +
          dwell +
          " 秒。点赞 " +
          config.like +
          "%、收藏 " +
          config.save +
          "%、分享 " +
          config.share +
          "%。" +
          (force ? "允许重复运行本关键词。" : "")
        : (monitor ? "每 " + interval + " 分钟执行一次，直到暂停或删除。" : "本次采集完成后，") +
          "仅处理「" +
          config.target +
          "」每轮新增的高意向线索，" +
          describe(execution) +
          "。" +
          (config.ai ? "将使用选定 AI 判定，可能产生服务费用。" : "使用本地规则。");
    if (
      !(await confirm({
        title: live ? (monitor ? "开启自动监控与触达？" : "确认本次自动操作？") : "确认试运行？",
        message: summary,
        details: rows.map((x) => x.channel + " · " + x.name + " · " + (x.text || x.url)),
        summary: [
          {
            label: "执行账号",
            value:
              (account.platform === "xhs" ? "小红书 · " : "抖音 · ") +
              account.name +
              " · " +
              account.tag.slice(-6),
          },
          { label: "间隔", value: gap + " 秒" },
        ],
        note: live
          ? "会在真实账号上执行。分享仅复制链接，会覆盖剪贴板。遇到验证、账号变化或结果不明时停止。"
          : "会访问页面和打开会话，不发送私信、关注、点赞、收藏或复制链接。",
        confirmLabel: live ? "确认执行" : "开始试运行",
        tone: live ? "danger" : "default",
      }))
    )
      return;
    const ok = await action(
      items ? "batch" : monitor ? "monitor" : "start",
      items
        ? {
            execution,
            due: when,
            ids: rows.map((x) => x.id),
            proofs: Object.fromEntries(rows.map((x) => [x.id, x.proof])),
          }
        : { execution, config, interval },
      when ? "跟进队列" : monitor ? "定时监控" : "采集任务",
    );
    if (ok) {
      setSelected?.([]);
      setConsent(false);
    }
  };
  const number = (name: string, val: number, set: (n: number) => void, max: number) => (
    <label>
      {name}
      <input type="number" min={1} max={max} value={val} onChange={(e) => set(+e.target.value)} />
    </label>
  );
  return (
    <details className="ld-execution" open={!outreach || undefined}>
      <summary>
        {outreach
          ? "自动触达 · 新增高意向线索"
          : nurture
            ? "自动养号 · 执行设置"
            : "批量执行 · 已选择 " + rows.length + " 条"}
      </summary>
      {items && config.platform === "xhs" && (
        <label>
          定时跟进（本机时间，留空立即执行）
          <input type="datetime-local" value={due} onChange={(e) => setDue(e.target.value)} />
          <span>仅确认执行后生效。工作台需运行，错过 10 分钟将暂停。</span>
        </label>
      )}
      {outreach && (
        <>
          <p>仅处理新增且有明确主页的高意向线索。每轮分别计数，暂停后不再开始新操作。</p>
          <div className="ld-grid">
            <label className="ld-check">
              <input type="checkbox" checked={follow} onChange={(e) => setFollow(e.target.checked)} />
              自动关注
            </label>
            {number("每轮关注人数", followLimit, setFollowLimit, 200)}
            <label className="ld-check">
              <input type="checkbox" checked={dm} onChange={(e) => setDm(e.target.checked)} />
              自动私信
            </label>
            {number("每轮私信人数", dmLimit, setDmLimit, 200)}
          </div>
          {dm && (
            <>
              <select aria-label="自动私信话术" value="" onChange={(e) => setTemplate(e.target.value)}>
                <option value="">插入常用话术</option>
                {templates.map((t) => (
                  <option key={t.id} value={t.text}>
                    {t.title}
                  </option>
                ))}
              </select>
              <textarea
                aria-label="自动私信内容"
                rows={3}
                maxLength={1600}
                placeholder="支持 {昵称}、{评论}、{关键词}"
                value={template}
                onChange={(e) => setTemplate(e.target.value)}
              />
            </>
          )}
        </>
      )}
      <div className="ld-row ld-timing">
        {number("间隔（秒）", gap, setGap, 600)}
        {!outreach && number("每条浏览（秒）", dwell, setDwell, 120)}
        <span>
          {account?.tag ? account.name + " · " + account.tag.slice(-6) : "请先选择账号并连接平台完成核验"}
        </span>
      </div>
      {nurture && (
        <label className="ld-check">
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          允许 12 分钟内再次运行同一关键词
        </label>
      )}
      {needsPermission && (
        <label className="ld-check">
          <input type="checkbox" checked={consent} onChange={(e) => setConsent(e.target.checked)} />
          已确认有权向本批对象发送所选私信
        </label>
      )}
      <div className="ld-row">
        {items && (
          <>
            <button
              disabled={!choices.length}
              onClick={() => setSelected?.(choices.slice(0, 100).map((x) => x.id))}
            >
              选择前 {Math.min(choices.length, 100)} 条
            </button>
            <button disabled={!rows.length} onClick={() => setSelected?.([])}>
              清空选择
            </button>
          </>
        )}
        <button disabled={blocked} onClick={() => run(false)}>
          试运行
        </button>
        <button
          className="primary"
          disabled={blocked || (needsPermission && !consent)}
          onClick={() => run(true)}
        >
          {items ? "批量执行（" + rows.length + "）" : nurture ? "自动养号" : "采集并触达"}
        </button>
        {outreach && (
          <button disabled={blocked || (needsPermission && !consent)} onClick={() => run(true, true)}>
            监控并触达
          </button>
        )}
      </div>
    </details>
  );
}
