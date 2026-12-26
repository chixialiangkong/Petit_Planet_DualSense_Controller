const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const src = fs.readFileSync(require("node:path").join(__dirname, "../ui/workbench.js"), "utf8");
const status = vm.runInNewContext(src.slice(src.indexOf("function sendStatus("),
  src.indexOf("function renderWinmmAxes(")) + "sendStatus");
const healthy = {enabled:true, device:{}, data_ok:true, foreground:true, output_allowed:true};
assert.equal(status(healthy), "映射就绪");
for(const [patch, pattern] of [
  [{send_stats:{ok:true,rejected_age:0,error:5}}, /映射就绪/],
  [{send_stats:{look_channel:{ok:false},key_channel:{ok:true}},uipi_blocked:true}, /视角移动发送失败.*权限/],
  [{send_stats:{left_channel:{ok:false}}}, /鼠标左键发送失败/],
  [{enabled:false}, /F8/],
  [{device:null}, /连接/],
  [{data_ok:false}, /数据/],
  [{capture_active:true}, /录键/],
  [{uipi_blocked:true}, /权限/],
  [{send_ok:false}, /发送失败/],
  [{output_allowed:false}, /焦点/],
  [{send_stats:{rejected_age:0,error:0}}, /错误码 0/],
  [{config:{target_any_window:true},foreground:false}, /全窗口/],
]){
  assert.match(status({...healthy,...patch}),pattern);
}
console.log("Control status passed");
