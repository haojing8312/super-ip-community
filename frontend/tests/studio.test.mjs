import test from "node:test";
import assert from "node:assert/strict";
import { taskSnapshot, stages } from "../src/lead-radar/records.js";
import {
  crew,
  rooms,
  destinations,
  owner,
  roster,
  history,
  focusFor,
  replayAt,
  dwell,
  stageIndex,
} from "../src/lead-radar/studio/model.js";

test("all stage codes have exactly one actor, independent of titles", () => {
  assert.equal(crew.length, 14);
  const codes = crew.flatMap(([, list]) => list);
  assert.equal(new Set(codes).size, codes.length);
  assert.deepEqual(codes.sort(), stages.flatMap((s) => s.codes).sort());
  for (const operation of codes) assert.ok(Number.isInteger(owner({ operation })));
  assert.equal(owner({ title: "视频剪辑", source: "unknown" }), undefined);
});

test("a running task lights only its current role and corresponding room", () => {
  const rows = ["running", "approved", "queued", "cancelled", "completed"].map((code, index) => ({
    key: String(index),
    code,
    operation: "voices",
    source: "editing",
  }));
  const snap = taskSnapshot(rows);
  const slots = roster(snap.ordered);
  const actor = owner(rows[0]);
  assert.equal(focusFor(actor), 1);
  assert.equal(stageIndex(snap.ordered[0]), 2);
  assert.equal(slots[actor].waiting, 1);
  assert.equal(slots[actor].count, 5);
  assert.equal(slots[actor].active, 1);
  assert.equal(slots.filter((s) => s.active).length, 1);
  assert.equal(focusFor(owner({ source: "acquisition" })), 5);
});

test("replay reads the 18 most recent timestamped records in time order, never inserts stages", () => {
  const rows = Array.from({ length: 20 }, (_, i) =>
    Object.freeze({ key: String(i), at: 20 - i, source: "acquisition" }),
  );
  const log = history(
    [{ at: 22, source: "editing" }, { at: null, source: "publishing" }, { at: 5, source: "other" }, ...rows],
    21,
  );
  assert.equal(log.length, 18);
  assert.equal(replayAt(log, 0).at, 3);
  assert.equal(replayAt(log, dwell).at, 4);
  assert.equal(replayAt(log, 17 * dwell), rows[0]);
  assert.equal(replayAt(log, 18 * dwell), null);
  assert.deepEqual(history([], 21), []);
  assert.ok(log.every((t) => t.source === "acquisition"));
});

test("every agent and workstation opens a named workspace, without action URLs", () => {
  const names = [...crew, ...rooms].map(([name]) => name);
  assert.deepEqual(Object.keys(destinations).sort(), names.sort());
  const routes = [
    "video_copy",
    "plan",
    "materials",
    "creation",
    "voices",
    "reference",
    "media",
    "ai_edit",
    "publishing",
    "accounts",
    "acquisition",
  ];
  for (const name of names) {
    const [entry, label] = destinations[name];
    assert.ok(routes.includes(entry), name);
    assert.ok(label.length > 1);
  }
  assert.equal(destinations.获客[0], "acquisition");
  assert.equal(destinations.字幕[0], "ai_edit");
  assert.equal(destinations.后期剪辑[0], "ai_edit");
  assert.equal(destinations.编剧[0], "creation");
});
