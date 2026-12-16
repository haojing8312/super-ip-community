import test from "node:test";
import assert from "node:assert/strict";
import { frame, records, resumeTime, snippet } from "../src/lead-radar/weaver/records.js";
import { period } from "../src/lead-radar/weaver/stream.js";

function row(id, intent = "高意向") {
  return Object.freeze({
    id: String(id), text: "🪷可以预约吗", created_at: new Date(id * 1000).toISOString(),
    platform: id % 2 ? "xhs" : "douyin", binding: id % 2 ? "a" : "", intent,
  });
}

test("no data or no matching account means no flights, no counts, no active row", () => {
  for (const data of [records([]), records([row(1)], "douyin"), records([row(2)], "", "a")]) {
    assert.deepEqual(data.moves, []);
    assert.deepEqual(frame(data, 100), { done: [], count: [0, 0, 0], offset: 0, current: null, arrived: 0 });
  }
});

test("missing text remains inspectable without generating a tag", () => {
  const data = records([{ ...row(1), text: "  " }]);
  assert.equal(data.moves.length, 0);
  assert.equal(frame(data, 1).done.length, 1);
  assert.deepEqual(data.count, [1, 0, 0]);
});

test("lanes use saved verdicts and excerpts stay within the comment", () => {
  const input = ["高意向", "中意向", "低意向", "待判断", "普通互动", "无关"].map((v, i) => row(i, v));
  assert.deepEqual(records(input).count, [1, 3, 2]);
  assert.deepEqual(records(input, "xhs", "a").count, [0, 2, 1]);
  assert.deepEqual(records(input, "", ":local").count, [1, 1, 1]);
  assert.deepEqual(snippet("🪷可以预约吗"), { text: "🪷可以预约吗", key: "预约" });
  assert.equal(snippet("🪷好呀").key, "🪷好");
});

test("only latest 26 fly in chronological order, replay never changes totals", () => {
  const data = records(Array.from({ length: 30 }, (_, i) => row(30 - i)));
  assert.equal(data.moves.length, 26);
  assert.equal(data.moves[0].item.id, "5");
  assert.equal(data.moves.at(-1).item.id, "30");
  const first = data.moves[0].land;
  for (const [t, arrived] of [[first - 0.01, 0], [first, 1], [data.duration, 26], [0, 0]]) {
    assert.equal(frame(data, t).arrived, arrived);
    assert.deepEqual(frame(data, t).count, [30, 0, 0]);
  }
});

test("polling preserves the active grab and starts at the new row after completion", () => {
  const input = Array.from({ length: 26 }, (_, i) => row(i));
  const before = records(input), next = records([...input, row(26)]);
  assert.equal(resumeTime(records([]), before, 300, false), 0);
  const t = 3 * period + 0.15;
  const resumed = resumeTime(before, next, t, false);
  assert.equal(frame(before, t).current.item.id, frame(next, resumed).current.item.id);
  assert.equal(resumeTime(before, next, before.duration, true), next.moves.at(-1).start);
  assert.equal(resumeTime(next, next, next.duration, true), next.duration);
  assert.equal(resumeTime(next, records([]), 20, false), 0);
});
