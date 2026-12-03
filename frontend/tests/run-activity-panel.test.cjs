const test = require("node:test");
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");

test("activity panel loads full run details and refreshes active logs", () => {
  const source = fs.readFileSync(
    path.join(__dirname, "../src/components/run-activity-panel.tsx"),
    "utf8",
  );

  assert.match(source, /queryFn:\s*\(\)\s*=>\s*getRun\(run\.id\)/);
  assert.match(source, /const activityRun = detailQuery\.data \?\? run/);
  assert.match(source, /activityRun\.audit_log/);
  assert.match(source, /\? 5000 : false/);
  assert.match(source, /Loading full run activity/);
});
