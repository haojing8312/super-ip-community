// Canonical source/operation codes come from the owner's task journal.
// No status, phase or time is inferred from display strings.
export const stages = [
  {
    id: "plan",
    label: "选题与素材",
    note: "对标学习、选题与素材导入",
    hue: "#67ebbb",
    codes: ["learning", "brain", "topics", "downloads", "handoffs", "transcription", "preparation_speech"],
  },
  {
    id: "write",
    label: "文案创作",
    note: "脚本、正文和文案检查",
    hue: "#51e5e6",
    codes: ["writing", "scripts", "creation_writing", "creations", "marketing", "reviews", "projects"],
  },
  {
    id: "media",
    label: "音画生成",
    note: "配音、形象、图片和视频",
    hue: "#71b4ff",
    codes: [
      "narration",
      "voices",
      "voice_clone",
      "tts",
      "audio_generate",
      "avatar",
      "photo_avatar",
      "economy_avatar",
      "lip_sync",
      "scenes",
      "image_generate",
      "video_generate",
      "replica",
      "media",
      "cloud",
    ],
  },
  {
    id: "cut",
    label: "剪辑包装",
    note: "剪辑、字幕和封面",
    hue: "#b399ff",
    codes: ["editing", "edit", "captions", "cover", "covers"],
  },
  {
    id: "post",
    label: "内容发布",
    note: "发布准备、平台提交和手工发布",
    hue: "#ff9ba7",
    codes: ["content_prepare", "metadata", "preparation", "publish", "publishing", "manual_publishing"],
  },
  {
    id: "lead",
    label: "智能获客",
    note: "评论采集、意向分析与批次跟进",
    hue: "#ffca70",
    codes: ["acquisition"],
  },
];
const mapping = new Map(stages.flatMap((s) => s.codes.map((code) => [code, s.id])));
export const states = [
  {
    id: "active",
    label: "执行中",
    color: "#60e9c3",
    icon: "pulse",
    codes: ["running", "processing", "uploading", "submitting", "stopping", "creating_flow"],
  },
  {
    id: "waiting",
    label: "等待中",
    color: "#8bbfff",
    icon: "hourglass",
    codes: ["queued", "scheduled", "submitted", "accepted", "awaiting_workbuddy", "pending"],
  },
  {
    id: "attention",
    label: "需处理",
    color: "#fabb78",
    icon: "warning-circle",
    codes: [
      "failed",
      "attention",
      "input_changed",
      "partial",
      "reconciliation_required",
      "interrupted",
      "blocked",
      "paused_auth",
      "paused",
      "waiting_confirmation",
      "needs_user_action",
      "stale",
      "reviewing",
      "approved",
    ],
  },
  {
    id: "complete",
    label: "已完成",
    color: "#c4b2ff",
    icon: "check-circle",
    codes: ["completed", "succeeded", "ready", "published"],
  },
  { id: "other", label: "其他状态", color: "#a4b4c4", icon: "minus-circle", codes: [] },
];
export const channels = { douyin: "抖音", xhs: "小红书" };
export const intentNames = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"];
export const intentColors = ["#64e1ba", "#52c2d6", "#85aef6", "#f3be78", "#b3a2e0", "#69778c"];
export const followNames = ["待跟进", "已联系", "成交", "未成交"];
export const timeMs = (raw) => {
  const t = Date.parse(raw);
  return Number.isFinite(t) ? t : null;
};
const pad = (n) => String(n).padStart(2, "0");
export function clock(t, withSeconds = true) {
  if (t == null) return "时间未记录";
  const date = new Date(t);
  return [date.getHours(), date.getMinutes(), ...(withSeconds ? [date.getSeconds()] : [])].map(pad).join(":");
}
export function dateTime(t) {
  if (t == null) return "时间未记录";
  const date = new Date(t);
  return pad(date.getMonth() + 1) + "/" + pad(date.getDate()) + "  " + clock(t, false);
}
export function taskSnapshot(items) {
  const ordered = items
    .map((row) => {
      const stage = mapping.get(row.operation) ?? mapping.get(row.source) ?? "other";
      const status = states.find((s) => s.codes.includes(row.code)) ?? states.at(-1);
      return { ...row, stage, statusId: status.id, at: timeMs(row.updated) ?? timeMs(row.created) };
    })
    .sort((a, b) => (b.at ?? 0) - (a.at ?? 0) || a.key.localeCompare(b.key));
  const groups = stages.map((s) => {
    const records = ordered.filter((t) => t.stage === s.id);
    const active = records.filter((t) => t.statusId === "active");
    const attention = records.filter((t) => t.statusId === "attention");
    const waiting = records.filter((t) => t.statusId === "waiting");
    const primary = active[0] || attention[0] || waiting[0] || records[0];
    return {
      ...s,
      records,
      primary,
      active: active.length,
      attention: attention.length,
      waiting: waiting.length,
    };
  });
  const filters = states.map((s) => ({ ...s, records: ordered.filter((r) => r.statusId === s.id) }));
  return { ordered, groups, filters, other: ordered.filter((r) => r.stage === "other") };
}
export function trend(rows, now) {
  const hour = 3600000;
  const start = Math.floor(now / hour) * hour - 23 * hour;
  const bars = Array.from({ length: 24 }, (_, i) => ({ time: start + i * hour, items: [] }));
  for (const r of rows) {
    if (r.at == null || r.at > now || r.at < start) continue;
    bars[Math.floor((r.at - start) / hour)].items.push(r);
  }
  return bars;
}
export function customerSnapshot(rows, queue, platform, account) {
  const matches = (r) =>
    (!platform || platform === r.platform) &&
    (!account || (account === ":local" ? !r.binding : r.binding === account));
  const comments = rows
    .filter(matches)
    .sort((a, b) => (timeMs(b.created_at) ?? 0) - (timeMs(a.created_at) ?? 0));
  const intents = intentNames.map((name, i) => ({
    name,
    tone: intentColors[i],
    rows: comments.filter((c) => c.intent === name),
  }));
  const follow = followNames.map((name) => ({ name, rows: comments.filter((c) => c.stage === name) }));
  const actions = queue
    .filter(matches)
    .map((q) => ({
      id: q.id,
      channel: q.channel,
      status: q.status,
      platform: q.platform,
      at: timeMs(q.updated_at) ?? timeMs(q.created_at),
    }));
  return { comments, intents, follow, actions };
}
