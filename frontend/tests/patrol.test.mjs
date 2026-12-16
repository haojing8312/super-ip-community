import assert from "node:assert/strict";
import test from "node:test";
import { drawPatrol, patrolFrame } from "../src/lead-radar/studio/patrol.js";

test("empty-web patrol traverses the pane, drops from a silk tether, and touches two nodes", () => {
  const state = {},
    nodes = new Set(),
    support = [];
  const xs = [],
    ys = [];
  let previous;
  for (let i = 0; i <= 660; i++) {
    const p = patrolFrame(state, i / 60, null);
    xs.push(p.body.x);
    ys.push(p.body.y);
    if (p.cast === 1) support.push(p.body.y);
    if (previous) assert.ok(Math.hypot(p.body.x - previous.body.x, p.body.y - previous.body.y) < 6);
    assert.equal(p.feet.length, 8);
    for (const { foot, probe, node } of p.feet) {
      assert.ok(foot.x >= 40 && foot.x <= 570 && foot.y >= 90 && foot.y <= 440);
      if (probe === 1) {
        assert.deepEqual(foot, node);
        nodes.add(node.y);
      }
    }
    previous = p;
  }
  const range = (values) => Math.max(...values) - Math.min(...values);
  assert.ok(range(xs) > 150 && range(ys) > 150);
  assert.ok(range(support) > 145);
  assert.equal(nodes.size, 2);
  assert.deepEqual(previous.body, patrolFrame({}, 0, null).body);
});

test("a resting cursor releases the spider without pointerleave, even at pane edges", () => {
  for (const aim of [
    { x: 798, y: 519 },
    { x: 0, y: 0 },
  ]) {
    const state = {};
    for (let i = 0; i <= 30; i++) patrolFrame(state, i / 30, aim);
    const p = state.pose;
    assert.ok(p.follow > 0.99);
    assert.ok(p.body.x >= 211 && p.body.x <= 391);
    assert.ok(p.body.y >= 191 && p.body.y <= 349);
    for (let i = 31; i <= 150; i++) patrolFrame(state, i / 30, aim);
    assert.equal(state.pose.follow, 0);
    assert.deepEqual(state.pose.body, patrolFrame({}, 5, null).body);
  }
});

test("paused clock freezes silk, legs and pointer motion; each pane owns its state", () => {
  const state = {},
    elsewhere = {};
  patrolFrame(state, 0, { x: 245, y: 250 });
  const pose = patrolFrame(state, 0.5, { x: 442, y: 341 });
  assert.equal(patrolFrame(state, 0.5, { x: 0, y: 0 }), pose);
  assert.equal(patrolFrame(elsewhere, 0, { x: 500, y: 500 }).follow, 0);
  assert.equal(patrolFrame(elsewhere, 0, null), elsewhere.pose);
  assert.ok(patrolFrame(state, 0.6, null).follow < pose.follow);
});

test("idle drawing uses the articulated rig, never a data label or counter", () => {
  const noop = () => {};
  for (const t of [0.45, 1.5, 4.6, 6.5, 9]) {
    let depth = 0;
    const limbs = {},
      body = {},
      draws = [];
    const ctx = {
      beginPath: noop,
      moveTo: noop,
      lineTo: noop,
      stroke: noop,
      arc: noop,
      fill: noop,
      quadraticCurveTo: noop,
      translate: noop,
      rotate: noop,
      save() {
        depth++;
      },
      restore() {
        depth--;
      },
      drawImage(image, ...coords) {
        draws.push(image);
        assert.ok(coords.every(Number.isFinite));
      },
    };
    drawPatrol(ctx, { body, limbs }, patrolFrame({}, t, null));
    assert.equal(depth, 0);
    assert.equal(draws.filter((d) => d === limbs).length, 8 * 3);
    assert.equal(draws.at(-1), body);
  }
});
