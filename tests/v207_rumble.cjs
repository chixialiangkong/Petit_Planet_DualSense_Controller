// Execute the actual quick test handler with a disconnected backend.
const fs = require("node:fs");
const vm = require("node:vm");
const assert = require("node:assert/strict");
const code = fs.readFileSync(require.resolve("../ui/workbench.js"), "utf8");
const handler = code.match(/async function triggerRumble\(\)\{[\s\S]*?\n\}/)[0];

(async () => {
  for (const [protocol, search, paused, response, expected] of [
    ["http:", "", false, null, 0],
    ["http:", "?demo=1", false, null, 0],
    ["http:", "", true, {ok:false, blocked:true}, 0],
    ["http:", "", false, {ok:true}, 0],
    ["file:", "", false, null, 0],
    ["file:", "?demo=1", true, null, 0],
    ["file:", "?demo=1", false, null, 1],
  ]) {
    let calls = 0;
    const hint = {};
    const sandbox = {
      window: {location: {protocol, search}, __petitpadFeedbackPaused: paused},
      document: {getElementById: () => hint},
      URLSearchParams, lastState: null, localStorage: {getItem: () => "0"},
      workbenchApi: {post: async () => response},
      navigator: {getGamepads: () => [{vibrationActuator:{playEffect: () => ++calls}}]},
    };
    await vm.runInNewContext(handler + "\ntriggerRumble()", sandbox);
    assert.equal(calls, expected);
    assert.ok(hint.textContent);
    if (protocol === "http:" && response === null) assert.match(hint.textContent, /不可用/);
  }
  console.log("Quick rumble routing 7/7");
})().catch(e => { console.error(e); process.exitCode = 1; });
