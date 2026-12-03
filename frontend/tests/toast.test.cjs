const { test, mock } = require("node:test");
const assert = require("node:assert/strict");
const { loadTS } = require("./load-ts.cjs");

test("toasts close themselves on a timer, errors stay a little longer", () => {
  mock.timers.enable({ apis: ["setTimeout"] });
  try {
    const store = loadTS("src/components/ui/use-toast.ts");
    const open = () => store.getToasts().filter((t) => t.open).map((t) => t.id).sort();

    const info = store.toast({ title: "Retry queued" });
    const error = store.toast({ title: "Failed", variant: "destructive" });
    const pinned = store.toast({ title: "Pinned", duration: Infinity });
    assert.equal(store.getToasts().find((t) => t.id === info.id).duration, 5000);
    assert.equal(store.getToasts().find((t) => t.id === error.id).duration, 8000);

    mock.timers.tick(4999);
    assert.deepEqual(open(), [info.id, error.id, pinned.id].sort());
    mock.timers.tick(1);
    assert.deepEqual(open(), [error.id, pinned.id].sort());
    mock.timers.tick(3000);
    assert.deepEqual(open(), [pinned.id]);

    // Closing by hand cancels the pending timer and removes the toast shortly after.
    pinned.dismiss();
    assert.deepEqual(open(), []);
    mock.timers.tick(500);
    assert.equal(store.getToasts().length, 0);
  } finally {
    mock.timers.reset();
  }
});
