const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const src = fs.readFileSync("ui/workbench.js","utf8");
const api = fs.readFileSync("ui/workbench-api.js","utf8");
const elements = {focusWarn:{hidden:true}, focusWarnTitle:{}, focusWarnText:{}};
let now = 100, mode = "slow", requests = 0, unblock, delay;
const ctx = vm.createContext({
  window:{}, location:{host:"127.0.0.1:8765"}, AbortController,
  document:{hidden:false, getElementById:id=>elements[id]},
  Date:{now:()=>now}, console:{error(){}},
  setTimeout(fn,ms){delay=ms;}, clearTimeout(){},
  applyState(){if(mode==="render") throw Error(); elements.focusWarn.hidden=true;},
  async fetch(url){
    requests++;
    if(mode==="slow") await new Promise(resolve=>unblock=resolve);
    if(mode==="offline" || (mode==="bad" && url==="/api/state")) throw Error();
    return {ok:true,json:async()=>({enabled:true,service:"petitpad",ok:true})};
  }
});
vm.runInContext(api + "\n" + src.slice(src.indexOf("let pollFails"), src.indexOf("/* ---------- 绑定全部按钮")),ctx);
(async()=>{
  const first=ctx.poll();
  await ctx.poll();
  assert.equal(requests,1);
  unblock();
  await first;
  assert.equal(delay,60);
  mode="offline";
  for(let i=0;i<3;i++){await ctx.poll(); now+=300;}
  assert.equal(elements.focusWarn.hidden,true);
  now+=2000;
  await ctx.poll();
  assert.match(elements.focusWarnTitle.textContent,/重新连接/);
  mode="bad";
  await ctx.poll();
  assert.match(elements.focusWarnTitle.textContent,/服务在线/);
  mode="render";
  await ctx.poll();
  assert.match(elements.focusWarnTitle.textContent,/显示异常/);
  mode="ok";
  await ctx.poll();
  assert.equal(elements.focusWarn.hidden,true);
  assert.equal(delay,60);
  ctx.document.hidden=true;
  await ctx.poll();
  assert.equal(delay,1000);
  ctx.window.__BOOT__={build_id:"exe-test"};
  Object.assign(ctx.location, {hostname:"127.0.0.1",port:"8765",protocol:"http:"});
  Object.assign(elements, {quickAction:{},power:{},cardHeading:{},profileStatusText:{}});
  let redirect = "";
  ctx.location.replace = url => { redirect = url; };
  ctx.document.hidden = false;
  mode = "offline";
  const fetchMock = ctx.fetch;
  ctx.fetch = async (url, opts) => {
    if(mode === "offline" && url.endsWith("/api/discover")){
      assert.equal(opts.credentials,"omit");
      assert.equal(opts.redirect,"error");
      const port = Number(new URL(url).port);
      if(port === 8766 || port === 8767) return {ok:true, json:async()=>({
        service:"petitpad", ok:true, build_id:port===8766 ? "wrong" : "exe-test", port
      })};
    }
    return fetchMock(url, opts);
  };
  for(let i=0;i<4;i++){await ctx.poll(); now+=1100;}
  assert.equal(redirect,"http://127.0.0.1:8767/");
  assert.match(elements.profileStatusText.textContent,/过期/);
  assert.equal(elements.quickAction.disabled,true);
  assert.equal(elements.power.disabled,true);
  mode = "ok";
  await ctx.poll();
  assert.equal(elements.quickAction.disabled,false);
  assert.equal(elements.power.disabled,false);
  ctx.location.port = "53202";
  ctx.window.__BOOT__ = {build_id:"exe-old",installation:"profile-a",discovery_ports:[8766,18765]};
  mode = "bad";
  redirect = "";
  ctx.fetch = async (url,opts) => {
    if(url === "/api/health") return {ok:true,json:async()=>({ok:true,service:"petitpad",mapping:"stalled"})};
    if(url.endsWith("/api/discover")){
      const port = Number(new URL(url).port);
      return {ok:true,json:async()=>({ok:true,service:"petitpad",port,
          build_id:port===8766?"exe-old":"exe-new",installation:port===8766?"profile-b":"profile-a"})};
    }
    return fetchMock(url,opts);
  };
  for(let i=0;i<4;i++){await ctx.poll(); now+=1100;}
  assert.match(elements.focusWarnTitle.textContent,/映射已停顿/);
  assert.equal(redirect,"http://127.0.0.1:18765/");
  // A fresh random port is absent from the boot data. Follow only a
  // discovery-only endpoint whose target verifies the same installation.
  ctx.window.__BOOT__.discovery_ports = [31001];
  let accepted = false;
  ctx.fetch = async (url, opts) => {
    assert.equal(opts.credentials,"omit");
    const port = Number(new URL(url).port);
    return {ok:true,json:async()=>({ok:true,service:"petitpad",port,build_id:"new",
      installation:port===31001 || accepted ? "profile-a":"wrong",
      workbench_port:port===31001?59622:undefined})};
  };
  assert.equal(await vm.runInContext("workbenchApi.findWorkbench()",ctx),null);
  accepted = true;
  assert.equal(await vm.runInContext("workbenchApi.findWorkbench()",ctx),"http://127.0.0.1:59622/");
  const route = "/api/discover?route=" + "a".repeat(64);
  ctx.window.__BOOT__.discovery_path = route;
  const discoveryFetch = ctx.fetch;
  ctx.fetch = async (url, opts) => {
    assert(url.endsWith(route));
    return discoveryFetch(url, opts);
  };
  assert.equal(await vm.runInContext("workbenchApi.findWorkbench()",ctx),"http://127.0.0.1:59622/");
  const waits = [];
  ctx.setTimeout = (_,ms) => waits.push(ms);
  ctx.window.__BOOT__.discovery_ports = [31002,31001];
  const routedFetch = ctx.fetch;
  ctx.fetch = (url,opts) => Number(new URL(url).port)===31002
    ? new Promise(()=>{}) : routedFetch(url,opts);
  let deadline;
  try{
    const firstLive = await Promise.race([
      vm.runInContext("workbenchApi.findWorkbench()",ctx),
      new Promise((_,reject)=>{ deadline=setTimeout(()=>reject(Error("blocked by stale port")),1500); })
    ]);
    assert.equal(firstLive,"http://127.0.0.1:59622/");
    assert(waits.length>=3 && waits.every(ms=>ms>1350));
  }finally{ clearTimeout(deadline); }
  waits.length=0;
  ctx.fetch = async () => ({ok:true,json:async()=>({enabled:true})});
  await vm.runInContext("workbenchApi.getState(0)",ctx);
  await vm.runInContext("workbenchApi.getState(1)",ctx);
  assert(waits[0] > 2200 && waits[1] > waits[0]);
  console.log("workbench recovery OK");
})().catch(e=>{console.error(e);process.exitCode=1;});
