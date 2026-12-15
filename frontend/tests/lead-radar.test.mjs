import test from "node:test";
import assert from "node:assert/strict";
import { comments, groupTasks, normalizedTasks, roles, excerpt, buckets } from "../src/lead-radar/records.js";
const now = Date.parse("2026-11-16T12:34:00Z");
const stamp = (n) => new Date(now - 60000 * n).toISOString();
const intents = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"];
const rows = Array.from({ length: 150 }, (_, i) =>
  Object.freeze({
    id: String(i),
    platform: i % 2 ? "xhs" : "douyin",
    binding: i % 3 ? String(i % 2) : "",
    created_at: stamp(i),
    intent: intents[i % 6],
    reason: "人工复核",
    text: "如何安装？",
  }),
);
const task = (source, status, state, key = source) => ({
  target: { source, id: key },
  key,
  task_number: key,
  kind: "生成任务",
  title: "任务",
  status,
  state,
  attempt_count: 1,
  created_at: stamp(4),
  updated_at: stamp(2),
});
test("空库没有任务、评论、图表数据或活跃工位", () => {
  const work = normalizedTasks([], []);
  assert.equal(work.length, 0);
  assert.ok(buckets(work, now).every((b) => b.total === 0));
  assert.equal(groupTasks(work).length, 14);
  assert.equal(groupTasks(work).filter((g) => g.state !== "idle").length, 0);
  assert.equal(comments([], "", "").rows.length, 0);
});
test("六种原始判断按记录分组，最近记录的展示上限不会截断统计", () => {
  const result = comments(rows, "", "");
  assert.deepEqual(
    result.groups.map((g) => g.items.length),
    [25, 75, 50],
  );
  assert.equal(result.rows.length, 150);
  assert.equal(result.rows[0].item.id, "0");
  assert.equal(result.rows[0].item.reason, "人工复核");
  assert.equal(result.groups[1].items[0].item.intent, "中意向");
  assert.equal(result.groups[2].items.at(-1).item.intent, "无关");
  assert.equal(comments([{ ...rows[0], intent: "无关" }], "", "").groups[0].items.length, 0);
});
test("平台、绑定账号、手工导入相互隔离", () => {
  const all = comments(rows, "", "");
  assert.deepEqual(all.byPlatform, { douyin: 75, xhs: 75 });
  assert.equal(comments(rows, "xhs", "0").rows.length, 0);
  assert.equal(comments(rows, "xhs", "1").rows.length, 50);
  assert.equal(comments(rows, "xhs", ":local").rows.length, 25);
  assert.ok(
    comments(rows, "douyin", "0").rows.every((r) => r.item.platform === "douyin" && r.item.binding === "0"),
  );
});
test("工位由任务来源和流水线阶段决定，不解析用户标题冒充任务类型", () => {
  const jobs = [
    task("orchestration", "进行中", "running"),
    task("acquisition", "已完成", "ended"),
    task("projects", "处理中", "running"),
    task("editing", "等待开始", "running"),
    task("covers", "未完成", "attention"),
  ];
  jobs[1].title = "声音克隆与剪辑";
  jobs[2].execution = { current_stage: "s", stages: [{ id: "s", label: "合成配音" }] };
  const group = groupTasks(normalizedTasks(jobs, []));
  assert.equal(group[0].active, 1);
  assert.equal(group[5].active, 1);
  assert.equal(group[9].state, "queued");
  assert.equal(group[4].attention, 1);
  assert.equal(group[13].complete, 1);
  assert.equal(
    group.reduce((n, g) => n + g.items.length, 0),
    jobs.length,
  );
  assert.equal(roles.length, 14);
});
test("取消不算完成，待处理和待核对不冒充执行，跟进不泄露私信正文", () => {
  const queue = ["已完成", "已跳过", "待处理", "待核对", "执行中"].map((status, i) => ({
    status,
    channel: "私信",
    id: i,
    created_at: stamp(i),
    text: "不展示的正文",
    platform: "xhs",
  }));
  const tasks = normalizedTasks([task("publishing", "已取消", "ended")], queue);
  assert.ok(!JSON.stringify(tasks).includes("不展示的正文"));
  const g = groupTasks(tasks);
  assert.equal(g[10].complete, 0);
  assert.deepEqual([g[11].active, g[11].attention, g[11].complete, g[11].waiting], [1, 1, 1, 1]);
});
test("小时分布仅统计窗口内实际更新时间，忽略缺失、未来及过期记录", () => {
  const input = [0, 180, 24 * 60, 24 * 60 * 2, -15].map((n) => ({ at: Date.parse(stamp(n)), role: 9 }));
  const slots = buckets([...input, { at: 0, role: 0 }], now);
  assert.equal(slots.length, 24);
  assert.equal(slots.at(-1).counts[9], 1);
  assert.equal(slots.at(-4).counts[9], 1);
  assert.equal(
    slots.reduce((s, r) => s + r.total, 0),
    2,
  );
});
test("蛛网标签取自原评论，不补造文案", () => {
  assert.equal(excerpt("想先问一下如何安装这个软件"), "安装");
  assert.equal(excerpt(""), "—");
  assert.equal(excerpt("周末还有名额"), "周末还有");
});
