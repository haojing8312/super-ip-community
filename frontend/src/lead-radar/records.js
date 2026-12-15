// Each work item belongs to exactly one station.
export const roles = [
  ["CHIEF", "流程调度", "#f1edff"],
  ["SCOUT", "对标选题", "#46ecae"],
  ["SCRIPT", "脚本策划", "#b695ff"],
  ["COPY", "文案创作", "#ff687e"],
  ["DESIGN", "视觉设计", "#ff79c0"],
  ["VOICE", "声音制作", "#6c99ff"],
  ["AVATAR", "数字人", "#50e5f4"],
  ["PROOF", "文案审核", "#ffb151"],
  ["TRANS", "语音识别", "#ffe365"],
  ["CUT", "视频剪辑", "#ff896d"],
  ["POST", "内容发布", "#c7ef57"],
  ["CARE", "跟进队列", "#65e8c4"],
  ["VAULT", "素材导入", "#c0beff"],
  ["CRAWLER", "智能获客", "#56efe9"],
].map(([key, name, color], index) => ({ key, name, color, index }));
export const bins = [
  { name: "高意向", color: "#5ff0c3", values: ["高意向"] },
  { name: "中低 · 待判", color: "#ff68ac", values: ["中意向", "低意向", "待判断"] },
  { name: "互动 · 无关", color: "#ffda62", values: ["普通互动", "无关"] },
];
export const channels = { douyin: "抖音", xhs: "小红书" };
const sourceRole = {
  acquisition: 13,
  learning: 1,
  writing: 2,
  creation_writing: 3,
  scenes: 4,
  covers: 4,
  voices: 5,
  reviews: 7,
  transcription: 8,
  preparation_speech: 8,
  editing: 9,
  publishing: 10,
  manual_publishing: 10,
  preparation: 10,
  content_prepare: 10,
  downloads: 12,
  replica: 9,
  media: 12,
  handoffs: 12,
};
const stageRole = [
  [/审稿|文案检查|校对/, 7],
  [/转写|识别|提取参考文案/, 8],
  [/声音|配音|旁白/, 5],
  [/剪辑|字幕|混剪/, 9],
  [/发布|分发/, 10],
  [/数字人|口型|视频生成|形象驱动/, 6],
  [/图片|场景|封面|图像/, 4],
  [/对标|选题/, 1],
  [/脚本|口播稿/, 2],
  [/文案|写稿|正文|标题/, 3],
  [/素材|导入|下载/, 12],
];
function roleOf(t) {
  const source = t.target.source;
  if (source === "acquisition") return 13;
  const stage = t.execution?.stages?.find((s) => s.id === t.execution.current_stage)?.label;
  const label = stage || (t.status.includes(" · ") ? t.status.split(" · ")[0] : t.kind);
  return stageRole.find(([pattern]) => pattern.test(label))?.[1] ?? sourceRole[source] ?? 0;
}
export const instant = (value) => Date.parse(value) || 0;
export function clock(ms, seconds = true) {
  if (!ms) return "—";
  const d = new Date(ms);
  return [d.getHours(), d.getMinutes(), ...(seconds ? [d.getSeconds()] : [])]
    .map((v) => String(v).padStart(2, "0"))
    .join(":");
}
export const dayOf = (ms) => (ms ? new Date(ms).toLocaleDateString("zh-CN") : "");
export function normalizedTasks(history, queue) {
  const work = history.map((t) => {
    const at = instant(t.updated_at) || instant(t.created_at);
    const status = t.status;
    const waiting = /等待开始|等待定时|已排期|等待外部/.test(status);
    const state =
      t.state === "running"
        ? waiting
          ? "queued"
          : "active"
        : t.requires_attention || t.state === "attention"
          ? "attention"
          : /已取消|已跳过/.test(status)
            ? "cancelled"
            : "done";
    return {
      key: t.key,
      number: t.task_number,
      role: roleOf(t),
      title: t.title || t.kind,
      status,
      state,
      at,
      created: instant(t.created_at),
      kind: t.kind,
      attempts: t.attempt_count,
    };
  });
  for (const q of queue) {
    const actual = q.status;
    const state =
      { 执行中: "active", 待处理: "queued", 待核对: "attention", 已完成: "done", 已跳过: "cancelled" }[
        actual
      ] || "attention";
    work.push({
      key: "queue:" + q.id,
      number: q.id,
      role: 11,
      title: [channels[q.platform], q.channel].filter(Boolean).join(" · "),
      status: actual,
      state,
      at: instant(q.updated_at) || instant(q.created_at),
      created: instant(q.created_at),
      kind: "跟进待办",
    });
  }
  return work.sort((a, b) => b.at - a.at || a.key.localeCompare(b.key));
}
export const flags = {
  active: "执行中",
  queued: "等待中",
  attention: "待处理",
  done: "已完成",
  cancelled: "已结束",
  idle: "空闲",
};
export function groupTasks(work) {
  return roles.map((role) => {
    const items = work.filter((t) => t.role === role.index);
    const running = items.filter((t) => t.state === "active");
    const waiting = items.filter((t) => t.state === "queued");
    const blocked = items.filter((t) => t.state === "attention");
    const focus = running[0] || blocked[0] || waiting[0] || items[0];
    return {
      ...role,
      items,
      focus,
      active: running.length,
      waiting: waiting.length,
      attention: blocked.length,
      state: running.length ? "active" : blocked.length ? "attention" : waiting.length ? "queued" : "idle",
      complete: items.filter((t) => t.state === "done").length,
    };
  });
}
export function comments(input, platform, account) {
  const filtered = input.filter(
    (x) =>
      (!platform || platform === x.platform) &&
      (!account || (account === ":local" ? !x.binding : x.binding === account)),
  );
  const groups = bins.map((b) => ({ ...b, items: [] }));
  const rows = filtered
    .map((item) => {
      const kind = bins.findIndex((b) => b.values.includes(item.intent));
      return { item, at: instant(item.created_at), type: kind < 0 ? 1 : kind };
    })
    .sort((a, b) => b.at - a.at || a.item.id.localeCompare(b.item.id));
  for (const r of rows) groups[r.type].items.push(r);
  return {
    rows,
    groups,
    byPlatform: Object.fromEntries(
      Object.keys(channels).map((k) => [k, rows.filter((x) => x.item.platform === k).length]),
    ),
  };
}
export function buckets(rows, now, size = 24) {
  const hour = 3600000;
  const base = Math.floor(now / hour) * hour - (size - 1) * hour;
  const series = Array.from({ length: size }, (_, i) => ({
    at: base + i * hour,
    total: 0,
    counts: Array(roles.length).fill(0),
  }));
  for (const r of rows) {
    const bin = series[Math.floor((r.at - base) / hour)];
    if (!bin || r.at > now) continue;
    bin.total++;
    bin.counts[r.role]++;
  }
  return series;
}
export function newest(items) {
  return items.map((r) => r.at).reduce((a, b) => Math.max(a, b), 0);
}
export function excerpt(raw) {
  const text = (raw || "").replace(/\s+/gu, " ").trim();
  const phrase = text.match(
    /报价|价格|费用|收费|多少钱|预约|安装|上门|远程|报名|部署|体验|教程|试用|咨询|购买|合作|套餐|到店|培训|课程|推荐|联系|怎么买|求价|地址|[a-zA-Z]{2,4}/iu,
  )?.[0];
  return phrase || Array.from(text).slice(0, 4).join("") || "—";
}
