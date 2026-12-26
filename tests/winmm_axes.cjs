const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const path = require("node:path");
const src = fs.readFileSync(path.join(__dirname, "../ui/workbench.js"), "utf8");
const elements = {};
const document = {getElementById(id){ return elements[id] ??= {}; }};
const layout = document.getElementById("winmmLayout");
layout.replaceChildren = (...items) => { layout.items = items; };
layout.add = item => layout.items.push(item);
const panel = elements.winmmPanel = {dataset:{}, querySelectorAll:()=>[layout]};
const calls = [];
const workbenchApi = {async post(url, body){
  assert.equal(url, "/api/winmm/axes");
  calls.push(body);
  return body.op === "layout" ? {ok:false, error:"设备已变化"} : {ok:true};
}};
const render = vm.runInNewContext(src.slice(src.indexOf("function renderWinmmAxes("),
  src.indexOf("function applyState(")) + "renderWinmmAxes", {
    document, workbenchApi, Option: function(label,value){ this.value = value; }
  });

(async () => {
  const axes = {token:"current", layout:"auto", options:["ZR","RZ"], pair:"ZR",
    raw:{Z:32760,U:0}, ranges:{Z:[0,65535]}, centers:{Z:32760}, status:"就绪"};
  const state = {device:{transport:"winmm",id:"pad1"},reading:{winmm_axes:axes}};
  render(state);
  assert.equal(panel.hidden,false);
  assert.deepEqual(layout.items.map(i=>i.value),["auto","off","ZR","RZ"]);
  assert.match(elements.winmmRaw.textContent,/中心 32760/);
  assert.match(elements.winmmRaw.textContent,/U  0  未确认/);
  layout.value = "RZ";
  await layout.onchange();
  assert.equal(layout.value,"auto");
  assert.equal(elements.winmmMessage.textContent,"设备已变化");
  await elements.winmmCenter.onclick();
  await elements.winmmReset.onclick();
  assert.deepEqual(calls.map(c=>c.op),["layout","calibrate","reset"]);
  assert.ok(calls.every(c=>c.token==="current" && c.device==="pad1"));
  assert.equal(layout.disabled,false);
  axes.token = "new";
  axes.options = [];
  render(state);
  assert.equal(layout.items.length,2);
  assert.equal(elements.winmmMessage.textContent,"");
  for(const transport of ["xinput","hid"]){
    state.device.transport = transport;
    render(state);
    assert.equal(panel.hidden,true);
  }
  render({});
  assert.equal(panel.hidden,true);
  console.log("WinMM panel passed");
})().catch(error=>{ console.error(error); process.exitCode = 1; });
