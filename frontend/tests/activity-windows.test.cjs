const { test } = require("node:test");
const assert = require("node:assert/strict");
const { loadTS } = require("./load-ts.cjs");
const windows = loadTS("src/components/activity-windows.tsx");

const viewport = { width: 1600, height: 900 };
const start = { x: 400, y: 100, w: 520, h: 600 };

test("dragging the header moves the window without resizing it", () => {
  assert.deepEqual(windows.applyGesture(start, "move", -150, 40), { x: 250, y: 140, w: 520, h: 600 });
});

test("resizing from an edge or corner keeps the opposite side in place", () => {
  assert.deepEqual(windows.applyGesture(start, "se", 100, 50), { x: 400, y: 100, w: 620, h: 650 });
  assert.deepEqual(windows.applyGesture(start, "w", -80, 0), { x: 320, y: 100, w: 600, h: 600 });
  assert.deepEqual(windows.applyGesture(start, "n", 0, -60), { x: 400, y: 40, w: 520, h: 660 });
  // Shrinking stops at the minimum size; the right edge stays put.
  const narrowed = windows.applyGesture(start, "w", 400, 0);
  assert.equal(narrowed.w, windows.MIN_WIDTH);
  assert.equal(narrowed.x + narrowed.w, start.x + start.w);
});

test("a window can be pushed mostly off screen but its header stays reachable", () => {
  const right = windows.clampGeometry({ ...start, x: 5000, y: 5000 }, viewport);
  assert.ok(right.x <= viewport.width - 96 && right.y <= viewport.height - 44);
  const left = windows.clampGeometry({ ...start, x: -5000, y: -50 }, viewport);
  assert.ok(left.x + left.w >= 96 && left.y === 0);
  // A window bigger than the screen is shrunk to fit.
  const huge = windows.clampGeometry({ x: 0, y: 0, w: 4000, h: 4000 }, viewport);
  assert.deepEqual([huge.w, huge.h], [viewport.width, viewport.height]);
});

test("new windows cascade instead of opening exactly on top of each other", () => {
  const first = windows.initialGeometry(0, viewport);
  const second = windows.initialGeometry(1, viewport);
  assert.notDeepEqual([first.x, first.y], [second.x, second.y]);
  assert.ok(first.x + first.w <= viewport.width);
});

test("focusing a window raises it without reordering the list", () => {
  const list = [
    { runId: "a", geometry: start, z: 1 },
    { runId: "b", geometry: start, z: 2 },
  ];
  const raised = windows.raise(list, "a");
  assert.deepEqual(raised.map((item) => item.runId), ["a", "b"]);
  assert.ok(raised[0].z > raised[1].z);
  assert.equal(windows.raise(raised, "a"), raised); // already in front: no change
});
