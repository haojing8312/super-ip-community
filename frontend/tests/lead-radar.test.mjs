import test from "node:test";
import assert from "node:assert/strict";
import { taskSnapshot, customerSnapshot, trend, stages } from "../src/lead-radar/records.js";
const now = Date.parse("2026-11-19T12:34:00Z");
const stamp = (n) => new Date(now - 60000 * n).toISOString();
const intents = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"];
const rows = Array.from({ length: 150 }, (_, i) =>
  Object.freeze({
    id: String(i),
    platform: i % 2 ? "xhs" : "douyin",
    binding: i % 3 ? String(i % 2) : "",
    created_at: stamp(i),
    intent: intents[i % 6],
    stage: ["成交", "未成交", "待跟进", "已联系"][i % 4],
    reason: "人工复核",
    text: "如何安装？",
  }),
);
function task(key, operation, code, minutes = 0) {
  return {
    key,
    title: "已完成 · 配音",
    kind: "制作",
    source: "projects",
    operation,
    code,
    status: "已完成",
    updated: stamp(minutes),
  };
}
test("空库所有环节、意向、进度无数据，趋势无虚构记录", () => {
  const t = taskSnapshot([]),
    c = customerSnapshot([], [], "", "");
  assert.equal(t.ordered.length, 0);
  assert.equal(t.groups.length, 6);
  assert.ok(t.groups.every((g) => !g.records.length && !g.active));
  assert.ok(trend(t.ordered, now).every((h) => !h.items.length));
  assert.ok([...c.intents, ...c.follow].every((g) => !g.rows.length));
});
test("当前环节来自后台代码，不解析标题、状态文案或编号", () => {
  const t = taskSnapshot([
    task("n", "narration", "running"),
    task("e", "edit", "cancelled"),
    task("q", "publish", "queued"),
    task("f", "acquisition", "failed"),
  ]);
  assert.equal(t.groups[2].active, 1);
  assert.equal(t.groups[3].active, 0);
  assert.equal(t.groups[4].waiting, 1);
  assert.equal(t.groups[5].attention, 1);
  assert.deepEqual(
    t.filters.map((f) => f.records.length),
    [1, 1, 1, 0, 1],
  );
});
test("六环节按实际记录保留，未知阶段和未知状态不误报完成", () => {
  const all = stages.map((s) => task(s.id, s.codes[0], "succeeded"));
  const t = taskSnapshot([...all, { ...task("x", "unknown", "newcode"), source: "vendor" }]);
  assert.ok(t.groups.every((g) => g.records.length === 1));
  assert.equal(t.other.length, 1);
  assert.equal(t.filters.find((f) => f.id === "complete").records.length, 6);
  assert.equal(t.ordered.length, 7);
});
test("六种意向保留原始判断和理由，重新判定和删除影响下一次统计", () => {
  const result = customerSnapshot(rows, [], "", "");
  assert.deepEqual(
    result.intents.map((x) => x.rows.length),
    [25, 25, 25, 25, 25, 25],
  );
  assert.equal(result.comments[0].reason, "人工复核");
  assert.equal(result.comments.length, 150);
  assert.equal(
    result.follow.reduce((n, f) => n + f.rows.length, 0),
    150,
  );
  assert.equal(customerSnapshot([{ ...rows[0], intent: "无关" }], [], "", "").intents[0].rows.length, 0);
  assert.equal(customerSnapshot([], [], "", "").comments.length, 0);
});
test("平台与账号均生效，任务和跟进不混算，明细不含待发私信", () => {
  const queue = rows.slice(0, 6).map((r) => ({ ...r, text: "敏感内容", status: "待核对", channel: "私信" }));
  const a = customerSnapshot(rows, queue, "xhs", "1");
  assert.equal(a.comments.length, 50);
  assert.equal(a.actions.length, 2);
  assert.ok(!JSON.stringify(a.actions).includes("敏感内容"));
  assert.equal(customerSnapshot(rows, queue, "xhs", "0").actions.length, 0);
  assert.equal(customerSnapshot(rows, queue, "douyin", ":local").comments.length, 25);
  assert.equal(customerSnapshot(rows, queue, "", "").comments.length, 150);
  assert.equal(taskSnapshot([]).ordered.length, 0);
});
test("小时分布由实际时间构成，重读不重复累计，过期、缺失、未来时间不混入", () => {
  const input = [0, 200, 24 * 60, -2].map((n, i) => task(String(i), "edit", "queued", n));
  input.push({ ...task("missing", "edit", "failed"), updated: null, created: null });
  for (let pass = 0; pass < 2; pass++) {
    const summary = taskSnapshot(input);
    const hours = trend(summary.ordered, now);
    assert.equal(hours.length, 24);
    assert.equal(hours.at(-1).items.length, 1);
    assert.equal(
      hours.reduce((n, b) => n + b.items.length, 0),
      2,
    );
  }
});
