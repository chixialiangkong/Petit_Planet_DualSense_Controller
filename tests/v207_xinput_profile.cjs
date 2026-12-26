// Exercise the workbench display and first edit against legacy calibration.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const source = fs.readFileSync(require.resolve("../ui/feedback.js"), "utf8");
const fields = source.slice(source.indexOf("const xFields"), source.indexOf("function controls()"));
const handler = source.slice(source.indexOf('panel.addEventListener("input"'),
                             source.indexOf('panel.addEventListener("change"'));
const state = {deviceKey:"xinput:045e:028e:flydigi", xinputLegacyKey:"xinput:045e:028e"};
const legacy = {xinputStart:.33, xinputRight:.35, xinputSeparate:true, xinputCurve:"boost"};
const cfg = {xinputStart:.12, xinputRight:.12, xinputSeparate:false, xinputCurve:"auto",
             xinputProfiles:{[state.xinputLegacyKey]:legacy}};
const controls = {};
let input;
const panel = {
  querySelector(selector){
    const key = selector.split('"')[1];
    return controls[key] ??= {type:key==="xinputSeparate"?"checkbox":"range",
                              dataset:{bind:key}, nextElementSibling:{}};
  },
  addEventListener(type, fn){assert.equal(type,"input"); input = fn;}
};
const context = {state, cfg, panel, page:0, revision:0, dirty:false, note(){}, live(){}};
vm.runInNewContext(fields + handler + "syncXProfile()", context);
assert.equal(controls.xinputStart.value, .33);
assert.equal(controls.xinputRight.value, .35);
assert.equal(controls.xinputRight.disabled, false);
assert.equal(controls.xinputSeparate.checked, true);
assert.equal(controls.xinputCurve.value, "boost");
controls.xinputStart.valueAsNumber = .25;
input({target:controls.xinputStart});
assert.deepEqual({...cfg.xinputProfiles[state.deviceKey]}, {...legacy, xinputStart:.25});
assert.equal(legacy.xinputStart, .33);
vm.runInNewContext("syncXProfile()", context);
assert.equal(controls.xinputStart.value, .25);
state.deviceKey = "xinput:1234:0001";
state.xinputLegacyKey = state.deviceKey;
vm.runInNewContext("syncXProfile()", context);
assert.equal(controls.xinputStart.value, .12);
assert.equal(controls.xinputRight.disabled, true);
console.log("XInput profile display, edit and switch passed");
