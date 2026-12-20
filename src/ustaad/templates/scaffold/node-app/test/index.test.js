const test = require("node:test");
const assert = require("node:assert/strict");
const { main } = require("../src/index");

test("main reports readiness", () => {
  assert.match(main(), /{{ project_name }}/);
});
