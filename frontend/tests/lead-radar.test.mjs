import assert from "node:assert/strict";
import { test } from "node:test";
import { records, frame, snippet } from "../src/lead-radar/records.js";
import { moment } from "../src/lead-radar/stream.js";
const verdicts = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"];
const readings = Array.from({ length: 72 }, (_, i) =>
  Object.freeze({
    id: String(i),
    platform: i % 2 ? "xhs" : "douyin",
    binding: i % 3 ? String(i % 2) : "",
    created_at: new Date(1749300000000 + i * 5000).toISOString(),
    intent: verdicts[i % verdicts.length],
    text: "请问这是第" + i + "条消息，怎么预约？",
    source: i % 4 ? "行业对标" : "本人作品",
    reason: "已核对",
  }),
);

test("空库不注入样例，真实回放按原始状态分组并保留判定依据", () => {
  const empty = records([], "", "", false);
  assert.equal(empty.rows.length, 0);
  assert.equal(frame(empty, 0), null);
  const real = records(readings, "", "", false);
  assert.deepEqual(real.count, [12, 36, 24]);
  assert.equal(real.all.length, 72);
  assert.equal(real.rows.length, 26);
  assert.deepEqual(
    real.rows.map((x) => x.item.id),
    readings.slice(-26).map((x) => x.id),
  );
  assert.equal(real.rows.at(-1).item.reason, "已核对");
  assert.deepEqual(
    real.rows.slice(-6).map((x) => x.item.intent),
    verdicts,
  );
  for (let i = 0; i <= real.duration * 30; i++) {
    const now = frame(real, i / 30);
    assert.equal(now.done.length, 72);
    assert.ok(now.current.row >= now.offset && now.current.row < now.offset + 12);
  }
});

test("平台与账号严格隔离，未绑定资料单独查看", () => {
  const dy = records(readings, "douyin", "0", false);
  assert.ok(dy.all.length && dy.all.every((x) => x.item.platform === "douyin" && x.item.binding === "0"));
  assert.equal(records(readings, "xhs", "0", false).all.length, 0);
  const local = records(readings, "xhs", ":local", false);
  assert.ok(local.all.length && local.all.every((x) => x.item.platform === "xhs" && !x.item.binding));
  assert.equal(
    records(readings, "douyin", "", false).all.length + records(readings, "xhs", "", false).all.length,
    72,
  );
});
test("编辑判定和删除即时反映于数据快照，重放不记为新线索", () => {
  const row = { ...readings[1], intent: "高意向" };
  const a = records([row], "", "", false);
  const b = records([{ ...row, intent: "无关" }], "", "", false);
  assert.deepEqual(frame(a, a.duration).count, [1, 0, 0]);
  assert.deepEqual(frame(b, 0).count, [0, 0, 1]);
  assert.equal(records([], "", "", false).all.length, 0);
});
test("长评论、特殊字符、重复关键词及空正文均保留可见片段", () => {
  for (const text of [
    "📌".repeat(80) + "如何远程部署？",
    "报价报价报价",
    "a",
    "   ",
    "哈哈哈",
    "很长很长的说明文案 " + "ABC123".repeat(10),
  ]) {
    const sn = snippet(text);
    assert.ok(sn.key && sn.text.includes(sn.key));
    assert.ok(Array.from(sn.text).length <= 10);
  }
});
test("模拟任务与真实记录互不混入，逐帧分组总量一致", () => {
  const demo = records(readings, "", "0", true),
    dy = records([], "douyin", "", true),
    xhs = records([], "xhs", "", true);
  assert.ok(demo.all.every((x) => !x.item));
  assert.deepEqual(moment(demo, 8).count, [18, 32, 78]);
  for (let i = 0; i <= 630; i++) {
    const t = i / 30,
      full = moment(demo, t),
      a = moment(dy, t),
      b = moment(xhs, t);
    assert.deepEqual(
      full.count,
      a.count.map((v, k) => v + b.count[k]),
    );
    assert.equal(
      full.done.length,
      full.count.reduce((s, n) => s + n),
    );
  }
});
