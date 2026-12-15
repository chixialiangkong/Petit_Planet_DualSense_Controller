(() => {
  "use strict";
  const shell = document.querySelector("#shell");
  const rail = shell.querySelector(".rail");
  const button = document.createElement("button");
  button.type = "button";
  button.id = "feedback-open";
  button.className = "rail-btn";
  button.setAttribute("aria-label", "触觉反馈");
  button.innerHTML = '<svg class="ico ico-haptics" aria-hidden="true" width="25" height="25" viewBox="0 0 24 20" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"><line class="w1" x1="3" y1="7.5" x2="3" y2="12.5"/><line class="w2" x1="7.5" y1="4.5" x2="7.5" y2="15.5"/><line class="w3" x1="12" y1="2.2" x2="12" y2="17.8"/><line class="w4" x1="16.5" y1="5" x2="16.5" y2="15"/><line class="w5" x1="21" y1="7.5" x2="21" y2="12.5"/></svg><span class="rail-tip" aria-hidden="true">触觉反馈</span>';
  rail.querySelector('[data-rail="rumble"]').before(button);

  const panel = document.createElement("main");
  panel.id = "feedback";
  panel.hidden = true;
  shell.append(panel);

  const $ = q => panel.querySelector(q);
  const all = q => [...panel.querySelectorAll(q)];
  const pages = ["设备与反馈", "波形与情境", "自适应扳机", "采音与调试", "震动控制"];
  const pageOrder = [4, 0, 1, 2, 3];
  const tracks = {Movement:"移动", Interaction:"交互", Impact:"冲击", Environment:"环境", Interface:"界面", Trigger:"扳机"};
  const groups = {movement:"移动与脚步", collection:"采集与工具", farming:"种植与浇水", building:"建造与拆除", fishing:"钓鱼", impact:"碰撞与落地", interface:"界面交互", environment:"环境触觉"};
  const driverModes = {
    smart: "智能自动模式（推荐）",
    audio: "音频驱动",
    controller: "手柄动作驱动",
    mixed: "混合驱动",
    event: "事件驱动（兼容）"
  };
  const driverLabels = {
    smart: "智能自动",
    audio: "音频驱动",
    controller: "手柄动作驱动",
    mixed: "混合驱动",
    event: "事件驱动",
    paused: "已暂停",
    unavailable: "不可用"
  };
  const transportLabels = {
    usb: "USB 有线",
    bluetooth: "蓝牙直连",
    xinput: "XInput（有线/无线）",
    winmm: "WinMM / DirectInput（仅输入）",
    none: "未连接"
  };
  const sourceLabels = {audio:"音频识别", template:"样本匹配", controller:"手柄动作", manual:"手动测试"};
  const devicePresetLabels = {
    auto: "自动识别",
    generic_xinput: "通用 XInput",
    betop_kunpeng_50: "北通鲲鹏 50",
    pxn_p50s: "莱仕达 PXN-P50S",
    dualsense: "DualSense",
    switch_pro: "Switch Pro"
  };
  const pxnTestPresets = [
    ["light", "轻微震动 (20%/20%)"],
    ["normal", "普通震动 (40%/40%)"],
    ["strong", "强烈震动 (75%/75%)"],
    ["max", "最大震动 (100%/100%)"],
    ["left", "左侧测试 (100%/0%)"],
    ["right", "右侧测试 (0%/100%)"]
  ];
  const betopQuickLabels = {
    soft: "轻柔模式",
    balanced: "均衡模式",
    strong: "强力模式",
    immersive: "沉浸模式",
    custom: "自定义模式"
  };
  const betopPreviews = [
    ["FootstepSlow", "慢走试听"],
    ["Footstep", "正常走路试听"],
    ["FootstepSprint", "奔跑试听"],
    ["JumpTakeoff", "跳跃试听"],
    ["Landing", "落地试听"],
    ["TreeChop", "砍树试听"],
    ["MiningHit", "采矿试听"],
    ["FishingBite", "鱼上钩试听"],
    ["FishingPull", "收线试听"]
  ];
  const calLevels = [0.05, 0.10, 0.15, 0.20, 0.25, 0.30, 0.35, 0.40];
  let cfg, state, samples, timer, page = 4, selection = "TreeChop", dirty = false, busy = false, waveSeq = 0, lastCaps = "", diagResult = null;
  let calState = {running: false, side: "left", index: -1, lastLevel: 0.18, token: 0};
  let pxnTestDur = 0.50;

  const esc = s => String(s ?? "").replace(/[&<>"']/g, ch => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[ch]));
  const api = async (op, body = {}) => {
    const data = await workbenchApi.post("/api/feedback/" + op, body);
    if (!data || data.error) throw Error(data?.error || "请求失败，请检查 PetitPad 是否仍在运行");
    return data;
  };
  function note(s, isError = false){
    const el = $("#fb-message");
    if(!el) return;
    el.textContent = s;
    el.classList.toggle("is-error", isError);
  }
  function control(path, title, options, aria = ""){
    const value = path.split(".").reduce((a, b) => a[b], cfg);
    const attr = `data-bind="${path}"` + (aria ? ` aria-label="${aria}"` : "");
    let input;
    if(typeof value === "boolean"){
      input = `<input type="checkbox" ${attr} ${value ? "checked" : ""}>`;
    } else if(Array.isArray(options)){
      const [lo, hi, step = 1] = options;
      const range = lo === 0 && step === .01 && hi <= 1;
      input = `<input type="${range ? "range" : "number"}" min="${lo}" max="${hi}" step="${step}" value="${value}" ${attr}>`;
      if(range) input += `<output>${Math.round(value * 100)}%</output>`;
    } else {
      input = `<select ${attr}>${Object.entries(options).map(([k, v]) => `<option value="${k}" ${k === value ? "selected" : ""}>${v}</option>`).join("")}</select>`;
    }
    return `<label><span>${title}</span>${input}</label>`;
  }
  const pct = [0, 1, .01];
  const action = (op, text, cls = "") => `<button type="button" class="${cls}" data-op="${op}">${text}</button>`;
  const scope = (id, label) => `<div class="fb-display"><div class="fb-legend"><b>左握把</b><b>右握把</b><span>${label}</span></div><canvas id="${id}" aria-label="${label}"></canvas></div>`;

  const routes = {none:"关闭", l2:"L2", r2:"R2", both:"双侧"};
  const mainActions = {
    Footstep:"走路与奔跑", JumpTakeoff:"起跳与翻越", Landing:"落地",
    TreeChop:"砍树", MiningHit:"采矿", FishingBite:"鱼上钩", FishingPull:"收线"
  };

  function diagMarkup(){
    if(!diagResult) return '<p class="fb-diag-empty">点击「检测震动问题」一键检查系统采音能力、手柄协议、开关状态与游戏进程，并生成可复制的排查报告。</p>';
    const d = diagResult;
    const toneMap = {ok:"ok", warn:"warn", error:"danger"};
    const labelMap = {ok:"正常", warn:"受限", error:"异常"};
    const list = (title, items, cls = "") => items?.length
      ? `<div class="fb-diag-list ${cls}"><h4>${title}</h4><ul>${items.map(x => `<li>${esc(x)}</li>`).join("")}</ul></div>`
      : "";
    return `<div class="fb-diag-result">
      <div class="fb-diag-summary ${d.ok ? "is-ok" : "is-warn"}">${esc(d.summary)}</div>
      ${list("为什么当前无法震动 / 受限", d.whyNoVibration, "is-danger")}
      ${list("当前可用功能", d.workingFeatures, "is-ok")}
      ${list("当前受限功能", d.limitedFeatures, "is-warn")}
      ${list("建议解决方法", d.recommendations, "is-rec")}
      <details class="fold-note">
        <summary>查看全部 ${d.checks.length} 项详细检查结果</summary>
        <div class="fb-diag-checks">${d.checks.map(c => `<div class="fb-diag-row"><span class="fb-chip ${toneMap[c.status] || ""}">${labelMap[c.status] || c.status}</span><b>${esc(c.label)}</b><span>${esc(c.detail)}</span></div>`).join("")}</div>
      </details>
      <div class="fb-row">${action("copyDiag", "复制诊断报告", "primary")}${action("diagnose", "重新检测")}</div>
    </div>`;
  }

  function selectedPresetValue(){
    const key = state?.deviceKey || "";
    if(key && cfg?.devicePresets?.[key]) return cfg.devicePresets[key];
    return cfg?.devicePreset || "auto";
  }

  function isBetopPanelVisible(){
    const chosen = selectedPresetValue();
    return chosen === "betop_kunpeng_50" || state?.activeDevicePreset === "betop_kunpeng_50" || !!state?.betopActive;
  }

  function isPxnPanelVisible(){
    const chosen = selectedPresetValue();
    return chosen === "pxn_p50s" || state?.activeDevicePreset === "pxn_p50s" || !!state?.pxnActive;
  }

  function pxnSection(){
    if(!cfg?.pxn) return "";
    const show = isPxnPanelVisible();
    const idsText = (cfg.pxn.customIds || []).join(", ");
    return `<section class="fb-betop-card" id="fb-pxn-card"${show ? "" : " hidden"}>
      <div class="fb-live-head">
        <h2>莱仕达 PXN-P50S 标准震动测试与配置</h2>
        <div class="fb-row">
          ${action("pxnStop", "一键停止震动", "danger")}
        </div>
      </div>
      <div id="fb-pxn-status" class="fb-live-grid"></div>
      <p class="fb-betop-note">PXN-P50S 使用标准 Windows XInput 双马达接口（<code>XInputSetState</code> 0–65535），与 DualSense 高清音频触觉及自适应扳机完全解耦。以下测试百分比为软件输出强度，不代表马达实际物理振幅。</p>
      <div class="fb-betop-grid">
        <div class="fb-betop-col">
          ${control("pxn.intensity", "PXN 震动总强度", pct)}
          ${control("pxn.leftGain", "左马达（低频）增益", pct)}
          ${control("pxn.rightGain", "右马达（高频）增益", pct)}
        </div>
        <div class="fb-betop-col">
          <label><span>单次测试持续时间 (秒)</span><input type="number" id="fb-pxn-dur" min="0.05" max="3" step="0.05" value="${pxnTestDur}"></label>
          <label><span>可配置硬件 VID:PID（可选，逗号分隔）</span><input type="text" id="fb-pxn-ids" class="fb-text-input" placeholder="如 12BD:XXXX（留空按名称/手动识别）" value="${esc(idsText)}"></label>
          <div class="fb-row">${action("pxnSaveIds", "保存硬件标识")}</div>
        </div>
      </div>
      <div class="fb-betop-sub">
        <h3>标准马达与预设测试</h3>
        <div class="fb-row">
          ${pxnTestPresets.map(([k, label]) => `<button type="button" data-pxn-preset="${k}">${label}</button>`).join("")}
          ${action("pxnFade", "渐强渐弱测试 (0.8s)", "primary")}
        </div>
      </div>
    </section>`;
  }

  function betopSection(){
    if(!cfg?.betop) return "";
    const show = isBetopPanelVisible();
    const b = cfg.betop;
    const calButtons = calLevels.map(lv => `<button type="button" data-cal-step="${lv}">${Math.round(lv * 100)}%</button>`).join("");
    return `<section class="fb-betop-card" id="fb-betop-card"${show ? "" : " hidden"}>
      <div class="fb-live-head">
        <h2>北通鲲鹏 50 专用调校（待实机微调预设）</h2>
        <div class="fb-row">
          ${Object.entries(betopQuickLabels).filter(([k]) => k !== "custom").map(([k, label]) =>
            `<button type="button" class="${b.preset === k ? "primary" : ""}" data-betop-preset="${k}">${label}</button>`
          ).join("")}
          <button type="button" data-betop-preset="balanced">恢复北通推荐预设</button>
        </div>
      </div>
      <p class="fb-betop-note">当前档位：<b>${esc(betopQuickLabels[b.preset] || b.preset)}</b>。北通鲲鹏 50 在 PC/XInput 模式下使用标准双马达通道，不支持 DualSense 自适应扳机与四声道音频触觉。请确认手柄 2 英寸彩屏中的机身震动未被关闭。</p>
      <div class="fb-betop-grid">
        <div class="fb-betop-col">
          ${control("betop.globalGain", "北通全局震动强度", pct)}
          ${control("betop.leftGain", "左马达增益（低频重震）", pct)}
          ${control("betop.rightGain", "右马达增益（高频清脆）", pct)}
          ${control("betop.minStartLeft", "左马达最低起振强度", [0, .45, .01])}
          ${control("betop.minStartRight", "右马达最低起振强度", [0, .45, .01])}
        </div>
        <div class="fb-betop-col">
          ${control("betop.kickBoost", "短脉冲启动增强", [0, .60, .01])}
          ${control("betop.kickMs", "启动增强时长 (ms)", [0, 120, 1])}
          ${control("betop.minDurationMs", "最短有效震动时间 (ms)", [0, 180, 5])}
          ${control("betop.gamma", "震动响应曲线 (Gamma)", [.35, 1.50, .05])}
          ${control("betop.maxOutput", "最大输出限制", pct)}
        </div>
      </div>
      <div class="fb-betop-sub">
        <h3>马达起振校准（5% → 40%，单次 300 ms）</h3>
        <p>不能仅凭 XInputSetState 返回成功判定马达已转动。请分别测试左右马达，在手中第一次明显感受到震动时点击确认保存为起振参考值。</p>
        <div class="fb-row">
          <button type="button" data-cal-side="left" class="${calState.side === "left" ? "primary" : ""}">选左马达</button>
          <button type="button" data-cal-side="right" class="${calState.side === "right" ? "primary" : ""}">选右马达</button>
          ${action("calSweep", "逐级自动测试", "primary")}
          ${action("calConfirm", "确认当前档位为起振值")}
          ${action("calStop", "停止校准")}
        </div>
        <div class="fb-row fb-cal-steps">${calButtons}</div>
        <p id="fb-cal-status">${calState.running ? `正在测试${calState.side === "left" ? "左" : "右"}马达：${Math.round(calState.lastLevel * 100)}%` : `当前选中${calState.side === "left" ? "左" : "右"}马达，最近测试档位：${Math.round(calState.lastLevel * 100)}%`}</p>
      </div>
      <div class="fb-betop-sub">
        <h3>北通鲲鹏 50 动作震动试听（免进游戏）</h3>
        <div class="fb-row">
          ${action("motorLeft", "左马达测试")}
          ${action("motorRight", "右马达测试")}
          ${action("rumble", "双马达测试")}
          ${action("cut", "停止测试")}
        </div>
        <div class="fb-row fb-preview-grid">
          ${betopPreviews.map(([k, label]) => `<button type="button" data-betop-preview="${k}">${label}</button>`).join("")}
        </div>
      </div>
    </section>`;
  }

  function controls(){
    const row = (id, name) => {
      const base = "effects." + id;
      const jump = id === "JumpTakeoff" || id === "Landing";
      return `<div class="fb-action-line" data-effect="${id}"${jump ? " data-jump" : ""}>
        ${control(base + ".enabled", name)}
        ${control(base + ".gain", "", pct, name + "强度")}
        ${id === "Footstep" && !["event", "controller"].includes(cfg.mode)
            ? '<span class="fb-no-route">跟随音频</span>'
            : control(base + ".trigger", "", routes, name + "关联扳机")}
        <button type="button" data-edit="${id}" aria-label="编辑${name}波形">编辑</button>
      </div>`;
    };
    const channel = (id, name) => `<div class="fb-channel" data-channel="${id}">
      ${control("outputs." + id + ".enabled", name)}
      ${control("outputs." + id + ".gain", "", pct, name + "强度")}
    </div>`;
    const firstRunBanner = cfg.firstRunNotice ? `<section class="fb-onboarding" id="fb-onboarding">
      <div>
        <strong>欢迎使用 PetitPad 游戏震动</strong>
        <p>已默认开启「智能自动模式」与双握把震动：优先识别游戏声音，系统不支持或采音失败时自动切换手柄动作备用震动；自适应扳机保持默认关闭，可按需开启。</p>
      </div>
      <div class="fb-row">
        ${action("dismissGuide", "我知道了", "primary")}
        ${action("quickDisable", "一键关闭自动震动")}
      </div>
    </section>` : "";
    const configErrorBanner = state?.configError ? `<section class="fb-alert-card">
      <div><strong>旧配置读取失败</strong><p>${esc(state.configError)}。点击下方按钮将自动备份旧文件并恢复默认设置。</p></div>
      <div class="fb-row">${action("reset", "备份并恢复默认设置", "primary")}</div>
    </section>` : "";
    const chosenPreset = selectedPresetValue();
    return `${firstRunBanner}${configErrorBanner}
    <section class="fb-live-card">
      <div class="fb-live-head">
        <h2>实时震动状态与北通诊断</h2>
        <div class="fb-row">
          <label class="fb-preset-inline"><span>设备预设</span><select id="fb-device-preset">${Object.entries(devicePresetLabels).map(([k, v]) => `<option value="${k}" ${k === chosenPreset ? "selected" : ""}>${v}</option>`).join("")}</select></label>
          ${action("diagnose", "检测震动问题", "primary")}
          ${diagResult ? action("copyDiag", "复制诊断报告") : ""}
        </div>
      </div>
      <div id="fb-live-grid" class="fb-live-grid"></div>
      <p id="fb-cap-hint" class="fb-cap-hint" hidden></p>
      <div id="fb-diag-box" class="fb-diag-box">${diagMarkup()}</div>
    </section>
    ${betopSection()}
    ${pxnSection()}
    <div class="fb-grid fb-controls">
      <section class="fb-actions-panel">
        <h2>动作震动</h2>
        <div class="fb-action-line fb-column-names" aria-hidden="true"><span>动作</span><span>强度</span><span>关联扳机</span><span>波形</span></div>
        ${row("Footstep", mainActions.Footstep)}
        <div class="fb-jump">${control("jump", "跳跃总开关")}<span>同时控制起跳和落地</span></div>
        ${Object.entries(mainActions).slice(1).filter(([id]) => cfg.effects[id]).map(([id, name]) => row(id, name)).join("")}
        <details class="fb-other">
          <summary>其他动作与环境音效</summary>
          <p>建造、拾取等基础动作在备用模式下也可直接响应；其他环境音效需在混合或事件模式下匹配样本。</p>
          ${Object.values(cfg.effects).filter(e => !(e.id in mainActions)).map(e => row(e.id, e.name)).join("")}
        </details>
        <p>所有驱动模式统一遵守以上动作开关。只想保留握把时，将关联扳机设为「关闭」。</p>
      </section>
      <div class="fb-col">
        <section>
          <h2>全局与智能驱动</h2>
          ${control("enabled", "自动触觉反馈")}
          ${control("gain", "全局强度", pct)}
          ${control("mode", "驱动模式", driverModes)}
          ${control("autoRecover", "自动故障恢复")}
          ${control("allowFallback", "允许使用备用震动")}
          ${control("fallbackMenuConfirm", "菜单确认轻震（备用）")}
          ${control("pause", "游戏失焦时暂停")}
          <p id="fb-quick-hint"></p>
        </section>
        <section>
          <div class="fb-control-head">${control("grips", "握把震动")}</div>
          ${channel("left", "左握把")}${channel("right", "右握把")}
          <div id="fb-xinput" hidden>
            ${control("xinputCurve", "震动曲线", {auto:"自动识别", linear:"标准", boost:"弱震增强"})}
            ${control("xinputStart", "马达起振强度", [0, .40, .01])}
            <p id="fb-curve"></p>
          </div>
          <p id="fb-switch" hidden></p>
          <div class="fb-row">${action("motorLeft", "测左侧")}${action("motorRight", "测右侧")}${action("rumble", "测试握把")}${action("cut", "停止测试")}</div>
        </section>
        <section>
          <div class="fb-control-head">${control("triggers", "自适应扳机")}</div>
          ${channel("l2", "左扳机 L2")}${channel("r2", "右扳机 R2")}
          <div class="fb-row">${action("l2", "测试 L2")}${action("r2", "测试 R2")}${action("cut", "立即复位")}</div>
          <p>默认关闭，由用户按需开启。在「自适应扳机」页调节阻力、频率和行程。</p>
        </section>
      </div>
    </div>`;
  }

  function syncControls(){
    const muted = [];
    const active = {};
    const noTriggers = !!(state && state.usb && state.supportsTriggers === false);
    $('[data-bind="triggers"]').disabled = noTriggers;
    all("[data-channel]").forEach(line => {
      const id = line.dataset.channel;
      const trigger = id === "l2" || id === "r2";
      const on = trigger ? cfg.triggers && !noTriggers : cfg.grips;
      const side = cfg.outputs[id];
      line.querySelector('[type="checkbox"]').disabled = !on;
      line.querySelector('[type="range"]').disabled = !on || !side.enabled;
      line.classList.toggle("is-muted", !on || !side.enabled);
      active[id] = on && side.enabled && side.gain && cfg.gain;
      if(trigger && (cfg[id].mode === "off" || !cfg[id].force || !cfg.tracks.Trigger.enabled || !cfg.tracks.Trigger.gain)){
        if(active[id]) muted.push(id.toUpperCase());
        active[id] = false;
      }
    });
    all("[data-effect]").forEach(line => {
      const effect = cfg.effects[line.dataset.effect];
      const blocked = line.hasAttribute("data-jump") && !cfg.jump;
      const track = cfg.tracks[effect.track];
      const silent = !track.enabled || !track.gain;
      if(silent && effect.enabled && !muted.includes(tracks[effect.track])) muted.push(tracks[effect.track]);
      line.querySelector('[type="checkbox"]').disabled = blocked;
      line.querySelectorAll("select, [type=range]").forEach(el => {
        el.disabled = blocked || !effect.enabled || (noTriggers && el.tagName === "SELECT");
      });
      line.classList.toggle("is-muted", blocked || !effect.enabled || silent);
    });
    const xinput = state?.deviceKind === "xinput";
    const betopOn = isBetopPanelVisible();
    const pxnOn = isPxnPanelVisible();
    const isSwitch = ["switch_pro", "switch2_pro"].includes(state?.deviceKind);
    const hasSideTest = ["xinput", "switch_pro", "switch2_pro", "ds4", "dualsense_bt"].includes(state?.deviceKind);
    const betopCard = $("#fb-betop-card");
    if(betopCard) betopCard.hidden = !betopOn;
    const pxnCard = $("#fb-pxn-card");
    if(pxnCard) pxnCard.hidden = !pxnOn;
    $("#fb-xinput").hidden = !xinput || betopOn || pxnOn;
    $("#fb-switch").hidden = !(isSwitch || ["ds4", "dualsense_bt"].includes(state?.deviceKind));
    $("#fb-switch").textContent = state?.deviceKind === "switch2_pro"
      ? "USB HD Rumble 2（实验性，待实机验证）。可分别测试左右握把和停止。"
      : state?.deviceKind === "dualsense_bt"
      ? "DualSense 蓝牙模式：支持双握把震动和自适应扳机，无需四声道校验。"
      : state?.deviceKind === "ds4"
      ? "DualShock 4 标准双马达协议（待实机验证）。支持左右独立测试。"
      : "HD Rumble。可独立测试左右握把，测试会保存当前设置。";
    $("#fb-curve").textContent = "当前生效：" + (state?.xinputBoost ? "弱震增强" : "标准") +
      "。仅显示 Xbox 通用名称时可手动开启弱震增强。测试会保存设置。";
    for(const [op, side] of [["motorLeft", "left"], ["motorRight", "right"]]){
      const btn = $(`[data-op="${op}"]`);
      btn.hidden = !hasSideTest;
      btn.disabled = !active[side];
    }
    $('[data-op="rumble"]').disabled = !active.left && !active.right;
    for(const id of ["l2","r2"]) $(`[data-op="${id}"]`).disabled = noTriggers || !active[id];
    const capNote = noTriggers ? " 当前手柄支持双握把震动，自适应扳机仅 DualSense 可用。" : "";
    $("#fb-quick-hint").textContent = (!cfg.enabled ? "自动反馈已关闭，进入游戏不会震动（仍可手动测试）。" :
      muted.length ? "请检查已静音的分轨或预设（" + muted.join("、") + "）。" :
      "调整后点「保存设置」生效。关闭开关会保留原来的强度。") + capNote;
  }

  function home(){
    const c = control;
    return `<div class="fb-grid">
      <div class="fb-col">
        <section>
          <h2>实时输出</h2>
          ${scope("fb-live", "最近 10 ms")}
          <p id="fb-output"></p>
          <div class="fb-row">${action("rumble", "震动测试")}${action("ch3", "左握把试听")}${action("ch4", "右握把试听")}</div>
          <div id="fb-verify"><p>仅 USB DualSense 4 声道高清音频触觉需要此校验：分别试听左右握把，确认方向正确且扬声器无出声后启用。</p>${action("verify", "确认声道正确", "primary")}</div>
        </section>
        <section>
          <h2>分轨控制</h2>
          <div class="fb-track fb-sub"><span>轨道</span><span>强度</span><span>优先级</span></div>
          ${Object.entries(tracks).map(([id, title]) => `<div class="fb-track">${c("tracks." + id + ".enabled", title)}${c("tracks." + id + ".gain", "", pct)}${c("tracks." + id + ".priority", "", [0, 100])}</div>`).join("")}
        </section>
      </div>
      <div class="fb-col">
        <section>
          <h2>全局设置</h2>
          ${c("enabled", "自动触觉反馈")}
          ${c("gain", "全局强度", pct)}
          ${c("mode", "驱动模式", driverModes)}
          ${c("autoRecover", "自动故障恢复")}
          ${c("allowFallback", "允许使用备用震动")}
          ${c("pause", "游戏失焦时暂停")}
          ${c("triggers", "自适应扳机")}
          <p id="fb-mode"></p>
          <div class="fb-reset-slot">${action("reset", "恢复默认设置")}</div>
        </section>
        <section>
          <h2>游戏音频与步伐检测</h2>
          <div id="fb-device" class="fb-info"></div>
          ${c("dsp.stepGate", "步伐阈值（0 为宽频）", [0, 500])}
          <details class="fold-note">
            <summary>展开滤波与动态高级参数</summary>
            <div class="fb-fold-inner">
              ${c("dsp.highPass", "高通频率 (Hz)", [15, 150])}
              ${c("dsp.lowPass", "低通频率 (Hz)", [60, 400])}
              ${c("dsp.gate", "噪声门", [0, .1, .00005])}
              ${c("dsp.threshold", "压缩阈值", [.01, .8, .01])}
              ${c("dsp.boost", "音频增益", [0, 6, .1])}
              ${c("dsp.background", "背景保留量", [0, 1, .001])}
            </div>
          </details>
        </section>
      </div>
    </div>`;
  }

  function picker(){
    return `<label>情境素材<select id="fb-picker">${Object.entries(groups).map(([id, g]) => `<optgroup label="${g}">${Object.values(cfg.effects).filter(e => e.group === id).map(e => `<option value="${e.id}" ${e.id === selection ? "selected" : ""}>${e.name}</option>`).join("")}</optgroup>`).join("")}</select></label>`;
  }

  function edit(){
    const e = cfg.effects[selection];
    const c = (key, title, opts) => control("effects." + selection + "." + key, title, opts);
    return `<div class="fb-grid">
      <div class="fb-col">
        <section>
          <h2>${groups[e.group]} · ${e.name}</h2>
          ${scope("fb-wave", "已保存波形 · " + e.ms + " ms")}
          <p>手动试听可预览已关闭的动作，仍遵守握把和扳机输出开关。</p>
          <div class="fb-row">${action("preview", "保存并试听", "primary")}${action("cut", "停止试听")}</div>
        </section>
        <section>
          <h2>振幅包络</h2>
          <div class="fb-fields">
            ${c("attack", "起音 (ms)", [0, 1000])}${c("decay", "衰减 (ms)", [0, 1000])}
            ${c("sustain", "持续强度", pct)}${c("release", "释放 (ms)", [5, 1000])}
          </div>
          ${c("left", "左侧强度", pct)}${c("right", "右侧强度", pct)}
        </section>
      </div>
      <div class="fb-col">
        <section>
          <h2>素材参数</h2>
          ${picker()}
          ${c("enabled", "事件启用")}
          ${c("gain", "动作强度", pct)}
          ${c("wave", "波形", {sine:"正弦", pulse:"脉冲", noise:"带限噪声", sweep:"扫频", wav:"WAV 素材"})}
          ${c("hz", "频率 (Hz)", [25, 320])}${c("endHz", "扫频终点 (Hz)", [25, 320])}
          ${c("ms", "时长 (ms)", [30, 3000])}${c("repeats", "脉冲段数", [1, 8])}
          <label for="fb-wav">导入 WAV（PCM16 · 最长 3 秒）</label>
          <input type="file" class="fb-file" id="fb-wav" accept=".wav,audio/wav">
          <p>${e.wav ? "已关联素材 " + e.wav.slice(0, 10) : "支持单、双或四声道，四声道自动取后两路。"}</p>
        </section>
        <section>
          <h2>事件规则</h2>
          <p>${tracks[e.track]}轨道 · 有操作上下文与匹配样本时自动触发。</p>
          ${c("priority", "事件优先级", [0, 100])}
          ${c("cooldown", "冷却 (ms)", [50, 10000])}
          ${c("trigger", "关联扳机", {none:"不启用", l2:"L2", r2:"R2", both:"双侧"})}
        </section>
      </div>
    </div>`;
  }

  function triggers(){
    return `<section>${control("triggers", "启用自适应扳机")}<p id="fb-trig-note">阻力上限 4 档。R2 振动第 4 档在砍树与采矿时会加重前 200 毫秒。请在「波形与情境」试听砍树或采矿。单侧测试持续 2 秒，可随时复位。</p></section>
      <div class="fb-pair">${["l2", "r2"].map(id => {
        const c = (key, title, opts) => control(id + "." + key, title, opts);
        return `<section>
          <h2>${id.toUpperCase()} · ${id === "l2" ? "左扳机" : "右扳机"}</h2>
          ${c("mode", "效果预设", {off:"关闭", fixed:"固定阻力", segmented:"分段阻力", ramp:"渐进阻力", dynamic:"动态阻力", vibration:"振动"})}
          ${c("force", "阻力 / 振幅档位", [0, 4])}
          ${c("start", "起始位置", [0, 9])}
          ${c("end", "结束位置", [0, 9])}
          ${c("frequency", "振动频率 (Hz)", [1, 100])}
          <div class="fb-row">${action(id, "测试 " + id.toUpperCase(), "primary")}${action("cut", "立即复位")}</div>
        </section>`;
      }).join("")}</div>`;
  }

  function debug(){
    return `<div class="fb-grid">
      <div class="fb-col">
        <section>
          <h2>游戏音频频谱</h2>
          <div class="fb-display">
            <div class="fb-legend"><b>实时 FFT</b><span>0 – 5.9 kHz</span></div>
            <canvas id="fb-fft" aria-label="实时频谱"></canvas>
          </div>
          <pre id="fb-log"></pre>
        </section>
        <section>
          <h2>识别记录</h2>
          <pre id="fb-events"></pre>
        </section>
      </div>
      <div class="fb-col">
        <section>
          <h2>采集与标注</h2>
          <p>点击后延迟 6 秒录制 2 秒，请切回游戏。样本仅保存在本机。</p>
          ${action("record", "准备录制", "primary")}
          <p id="fb-record"></p>
          <div id="fb-clip" class="fb-display">
            <canvas id="fb-sample" aria-label="录音波形"></canvas>
            <canvas id="fb-spec" aria-label="录音瞬态频谱"></canvas>
          </div>
          ${picker()}
          <div class="fb-row">${action("positive", "标为正样本", "primary")}${action("negative", "标为负样本")}</div>
        </section>
        <section>
          <h2>本地样本 · ${Object.keys(samples).length}</h2>
          ${Object.entries(samples).map(([key, item]) => `<div class="fb-sample-row"><span>${cfg.effects[item.event].name} · ${item.positive ? "正样本" : "负样本"} · ${key.slice(-6)}</span><button type="button" data-remove="${key}">删除</button></div>`).join("") || "<p>暂无已标注样本。</p>"}
          <div class="fb-row">${action("export", "导出数据集和记录")}</div>
        </section>
      </div>
    </div>`;
  }

  function draw(id, left = [], right = [], spec = false, dual = false){
    const canvas = $("#" + id);
    if(!canvas || !canvas.clientWidth) return;
    const ratio = window.devicePixelRatio || 1;
    const w = canvas.width = canvas.clientWidth * ratio;
    const h = canvas.height = canvas.clientHeight * ratio;
    const ctx = canvas.getContext("2d");
    ctx.strokeStyle = "#DCE8F9";
    ctx.lineWidth = ratio;
    for(let i = 1; i < 8; i++){
      ctx.beginPath(); ctx.moveTo(i * w / 8, 0); ctx.lineTo(i * w / 8, h); ctx.stroke();
    }
    const series = (dual || right.length) ? [left, right] : [left];
    series.forEach((data, j) => {
      const y = h * (j + .5) / series.length;
      ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y);
      ctx.strokeStyle = "#BFD5F2"; ctx.stroke();
      if(!data.length) return;
      ctx.strokeStyle = ctx.fillStyle = j ? "#0B84A5" : "#1660D6";
      ctx.lineWidth = ratio * 1.5;
      ctx.beginPath();
      const scale = spec ? Math.max(.0001, ...data) : (dual || right.length) ? .48 : 32768;
      data.forEach((v, i) => {
        const x = w * i / data.length;
        if(spec) ctx.fillRect(x, h, Math.max(1, w / data.length - 2), -.92 * h * v / scale);
        else ctx.lineTo(x, y - v / scale * h * .45 / series.length);
      });
      if(!spec) ctx.stroke();
    });
  }

  function syncNavSlider(){
    const slider = $("#fb-nav-slider");
    if(slider) slider.style.transform = `translateX(${pageOrder.indexOf(page) * 100}%)`;
    all("nav button").forEach(el => el.setAttribute("aria-pressed", String(Number(el.dataset.page) === page)));
  }

  function render(){
    $("#fb-body").innerHTML = [home, edit, triggers, debug, controls][page]();
    if(page === 4) syncControls();
    syncNavSlider();
    all(".fb-track input").forEach(el => {
      const [, id, k] = el.dataset.bind.split(".");
      el.setAttribute("aria-label", tracks[id] + ({enabled:"启用", gain:"强度", priority:"优先级"})[k]);
    });
    if(page === 1){
      const seq = ++waveSeq;
      api("wave", {id: selection})
        .then(w => { if(seq === waveSeq && page === 1) draw("fb-wave", w.left, w.right, false, true); })
        .catch(e => note(e.message, true));
    }
    live();
  }

  function statusTone(code){
    if(["capturing_audio", "channel_ready", "audio_silent"].includes(code)) return "ok";
    if(["using_fallback", "waiting_game", "waiting_foreground", "device_connected"].includes(code)) return "blue";
    if(["auto_disabled", "loopback_unsupported", "input_only_controller", "no_controller"].includes(code)) return "warn";
    return "danger";
  }

  function renderLiveGrid(s){
    const grid = $("#fb-live-grid");
    if(!grid) return;
    const caps = s.capabilities || {};
    const autoOn = cfg ? !!cfg.enabled : true;
    const gameState = !s.gameRunning ? "未启动" : s.pid ? `已验证 (PID ${s.pid})` : "已找到窗口（PID 未验证）";
    const audioState = s.capturing
      ? (s.audioSilent ? "正常（当前暂时静音）" : "正在采集游戏进程音频")
      : (s.osAudio && !s.osAudio.processLoopbackSupported)
      ? "系统不支持进程采音"
      : (!s.dllLoaded ? "原生音频模块未加载" : (s.capture || "未采集"));
    const lastInt = s.lastInterrupt
      ? `${new Date(s.lastInterrupt.time * 1000).toLocaleTimeString()} · ${s.lastInterrupt.detail || s.lastInterrupt.reason}`
      : "无";
    const lastAct = s.lastAction
      ? `${cfg?.effects?.[s.lastAction]?.name || s.lastAction}（${sourceLabels[s.lastActionSource] || s.lastActionSource || "—"}）`
      : "暂无";
    const writeErr = s.motorError || s.lastWriteError || "无";
    const vidPid = (s.vid || caps.vid) ? `${s.vid || caps.vid} / ${s.pidHex || caps.pid || "—"}` : "—";
    const slotText = typeof s.xinputSlot === "number" ? `槽位 ${s.xinputSlot + 1}${s.suspectedVirtual ? "（疑似虚拟手柄）" : ""}` : "非 XInput";
    const presetName = devicePresetLabels[s.activeDevicePreset] || s.activeDevicePreset || "自动";
    const presetSrc = s.devicePresetSource === "manual" ? "手动" : "自动";
    const tm = s.targetMotors || [0, 0];
    const wm = s.writtenMotors || [0, 0];
    const xCode = s.xinputSetCode === 0 ? "0 (已下发)" : (s.xinputSetCode == null ? "尚未写入" : `错误 ${s.xinputSetCode}`);
    const items = [
      ["手柄型号", s.deviceName || "未连接"],
      ["VID / PID · 槽位", `${vidPid} · ${slotText}`],
      ["连接协议与输出通道", `${transportLabels[caps.transport] || caps.transport || "未连接"} · ${caps.outputProtocol || s.output || "未就绪"}`],
      ["当前设备预设", `${presetName}（${presetSrc}）`],
      ["马达目标 / 最近写入", `L ${Math.round(tm[0] * 100)}% / R ${Math.round(tm[1] * 100)}% · 写入 L ${Math.round(wm[0] * 100)}% / R ${Math.round(wm[1] * 100)}%`],
      ["XInputSetState 回报", `${xCode}（失败 ${s.writeErrors ?? s.hidErrors ?? 0} 次）`],
      ["自动反馈", s.paused ? "已紧急停止" : (autoOn ? "已开启" : "已关闭")],
      ["游戏进程与前台", `${gameState} · ${s.gameRunning ? (s.foreground ? "位于前台" : "非前台") : "—"}`],
      ["音频采集", audioState],
      ["当前生效驱动 / 备用", `${driverLabels[s.activeDriver] || s.activeDriver || "待命"}${s.usingFallback ? "（备用：" + (s.fallbackReason || "音频不可用") + "）" : ""}`],
      ["最近成功动作", lastAct],
      ["最近中断 / 写入错误", `${lastInt} · ${writeErr}`],
    ];
    grid.innerHTML = items.map(([k, v]) => `<div class="fb-kv"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
    const pxnGrid = $("#fb-pxn-status");
    if(pxnGrid){
      const pxnItems = [
        ["当前设备名称", s.deviceName || "未连接"],
        ["设备连接状态", s.usb ? "已连接（震动就绪）" : (s.deviceName ? "已连接（仅输入）" : "未连接")],
        ["当前输入模式", transportLabels[caps.transport] || caps.transport || "未知"],
        ["震动控制后端", s.deviceKind === "xinput" ? "Windows XInput (XInputSetState)" : (caps.outputProtocol || "不可用")],
        ["震动功能可用性", s.usb && caps.rumbleSupported ? "软件通道就绪（待实机验证）" : "不可用（请切换 PC/XInput 模式）"],
        ["当前左右马达输出", `左 ${Math.round(tm[0] * 100)}% (${Math.round(tm[0] * 65535)}) / 右 ${Math.round(tm[1] * 100)}% (${Math.round(tm[1] * 65535)})`],
      ];
      pxnGrid.innerHTML = pxnItems.map(([k, v]) => `<div class="fb-kv"><span>${esc(k)}</span><b>${esc(v)}</b></div>`).join("");
    }
    const capHint = $("#fb-cap-hint");
    if(capHint){
      const hintText = caps.hint || (s.usingFallback && s.fallbackReason ? `备用震动说明：${s.fallbackReason}` : "");
      capHint.hidden = !hintText;
      capHint.textContent = hintText;
    }
  }

  function live(){
    const s = state;
    if(!s) return;
    const devLabel = s.deviceName || "手柄";
    const supportsHd = s.supportsHd === true;
    const supportsTriggers = s.supportsTriggers !== false;
    const chip = (tone, text) => {
      const el = document.createElement("span");
      el.className = "fb-chip " + tone;
      el.textContent = text;
      return el;
    };
    const statusLabel = !s.running ? "引擎未运行" : (s.statusLabel || s.output || "检测中");
    const primaryTone = !s.running ? "danger" : statusTone(s.statusCode);
    const chips = [
      chip(s.usb ? "blue" : "warn", s.usb ? devLabel + " 已连接" : (s.deviceName ? s.deviceName + "（仅输入）" : "未连接支持震动的手柄")),
      chip(primaryTone, statusLabel),
      chip("", "驱动：" + (driverLabels[s.activeDriver] || s.activeDriver || "待命"))
    ];
    if(s.usingFallback) chips.push(chip("warn", "备用震动"));
    if(s.motorError) chips.push(chip("danger", s.motorError));
    if(s.usb && supportsHd) chips.push(chip(s.verified ? "ok" : "warn", s.verified ? "四声道已确认" : "待确认四声道"));
    $("#fb-status").replaceChildren(...chips);
    const emg = $("#fb-emergency");
    emg.textContent = s.paused ? "恢复反馈" : "停止全部";
    emg.classList.toggle("is-paused", !!s.paused);
    const capsKey = `${s.deviceKind}:${!!s.usb}:${supportsHd}:${supportsTriggers}:${s.xinputBoost}`;
    if(page === 4){
      renderLiveGrid(s);
      if(capsKey !== lastCaps){
        lastCaps = capsKey;
        syncControls();
      }
    }
    if(page === 0){
      $("#fb-device").textContent = s.format || s.capabilities?.outputProtocol || "请连接 USB/蓝牙 DualSense、DualShock 4、XInput、Switch Pro 或 USB Switch 2 Pro。";
      $("#fb-mode").textContent = ({
        smart: "推荐默认模式：优先识别游戏进程声音（砍树、采矿、跳跃落地、鱼上钩）；系统不支持进程采音或采音异常时自动切换手柄动作备用震动，恢复稳定后自动切回。",
        audio: "严格使用游戏进程音频识别（需 Windows 11 或 Win10 20348+）。砍树与采矿按 R2/RT/ZR 至命中，钓鱼松开抛竿等猛震再收线。",
        controller: "完全基于手柄按键与摇杆动作生成震动（不依赖进程采音，兼容所有 Windows 版本）。空挥不会伪装成砍树命中，也不伪造鱼上钩。",
        event: "仅播放匹配已标注声音样本的情境素材。",
        mixed: "以游戏音频识别为主，同时允许手柄动作补充未覆盖的基础交互；统一去重防止重复震动。"
      })[cfg.mode] || "";
      $("#fb-output").textContent = s.voices?.length ? "正在播放 " + s.voices.join(" / ") : "手动测试可在游戏外直接验证。";
      $("#fb-verify").hidden = !s.usb || !supportsHd || !!s.verified;
      for(const op of ["ch3", "ch4"]){
        const btn = $(`[data-op="${op}"]`);
        if(btn) btn.disabled = !!(s.usb && !supportsHd);
      }
      draw("fb-live", s.left || [], s.right || [], false, true);
    }
    if(page === 2){
      const noTrig = !!(s.usb && !supportsTriggers);
      for(const op of ["l2", "r2"]){
        const btn = $(`[data-op="${op}"]`);
        if(btn) btn.disabled = noTrig;
      }
      const trigNote = $("#fb-trig-note");
      if(trigNote){
        trigNote.textContent = noTrig
          ? `当前连接的 ${devLabel} 不支持自适应扳机（仅 DualSense / DualSense Edge 可用）；握把震动不受影响。`
          : "阻力上限 4 档。R2 振动第 4 档在砍树与采矿时会加重前 200 毫秒。请在「波形与情境」试听砍树或采矿。单侧测试持续 2 秒，可随时复位。";
      }
    }
    if(page === 3){
      draw("fb-fft", s.spectrum || [], [], true);
      const a = s.stats || [];
      const ringFrames = s.captureRingFrames || 9600;
      $("#fb-log").textContent = [
        "设备  " + (s.usb ? `${devLabel} (${s.deviceKind || "dualsense"})` : "未连接"),
        "系统采音能力  " + (s.osAudio?.osName || "未知") + " · " + (s.osAudio?.processLoopbackSupported ? "支持进程回环" : "不支持进程回环"),
        "驱动状态  " + (s.statusLabel || "—") + " · 生效驱动 " + (driverLabels[s.activeDriver] || s.activeDriver || "—") + (s.usingFallback ? "（备用）" : ""),
        "PetitPlanet PID  " + (s.pid || "未识别") + "   " + (s.foreground ? "前台" : "非前台"),
        "钓鱼  " + ({cast:"核对抛竿声", wait:"等待上钩", hooked:"已检测到上钩声", reel:"核对收线声", pull:"收线中"}[s.fishing] || "待检测"),
        "跳跃  " + ({wait_takeoff:"核对起跳声", airborne:"空中等待落地"}[s.vault] || "待检测"),
        "节奏估计  " + (["待检测", "慢走", "正常", "奔跑"][s.gait || 0]) + "    间隔  " + (s.period || "—") + " ms    冲击数  " + (s.impulses || 0),
        s.format, "当前素材  " + (s.voices?.join(" / ") || "无") + "    去重拦截  " + (s.dedupDropped ?? 0),
        "事件队列  " + s.queue + "/16    丢弃  " + s.dropped + "    动作过期  " + (s.expiredFrames ?? 0) + "    HID 错误  " + s.hidErrors,
        "映射延迟峰值  " + (s.maxInputLagMs ?? 0) + " ms    卡顿保持  " + (s.stalls ?? 0) + "    背景限流  " + (s.bgLimits ?? 0) + "    动作限流  " + (s.voiceLimits ?? 0),
        "采集缓存帧  " + (a[0] ?? "—") + " / " + ringFrames + "    追帧  " + (s.captureCatchups ?? 0) + "    欠载  " + (a[1] ?? "—") + "    溢出  " + (a[2] ?? "—"),
        "渲染见空  " + (a[4] ?? "—") + "    写满  " + (s.full ?? "—"),
        "RMS  " + (s.rms?.toFixed(5) ?? "—") + "    单块软件处理  " + (s.processingMs ?? "—") + " ms",
        ...(s.interrupts?.length ? ["最近中断  " + s.interrupts.slice(-4).map(x => new Date(x.time * 1000).toLocaleTimeString() + " " + x.reason + (x.detail ? "(" + x.detail + ")" : "")).join(" · ")] : []),
        s.configError, ...(s.errors || [])
      ].filter(Boolean).join("\n");
      $("#fb-events").textContent = s.log?.length
        ? s.log.map(x => new Date(x.time * 1000).toLocaleTimeString() + "  " + x.event + "  候选 " + x.candidate + "  相似度 " + x.confidence + "  竞争项 " + x.rival).join("\n")
        : "暂无识别记录。标注正负样本后再观察匹配结果。";
      $("#fb-record").textContent = s.recording ? "准备或录制中，请切回游戏" : s.clip ? "已录制，检查波形与频谱后标注" : "暂无片段";
      $("#fb-clip").hidden = !s.clip;
      if(s.clip){
        draw("fb-sample", s.clipWave || []);
        draw("fb-spec", s.clipSpectrum || [], [], true);
      }
    }
  }

  async function fetchState(full = false){
    const response = await fetch("/api/feedback" + (full ? "" : "/state"), {cache: "no-store"});
    const s = await response.json();
    if(s.error) throw Error(s.error);
    state = s;
    if(full){ cfg = s.config; samples = s.samples; dirty = false; render(); }
    else live();
  }

  function close(restoreFocus = true){
    panel.hidden = true;
    shell.classList.remove("feedback-open");
    button.classList.remove("active");
    clearTimeout(timer);
    if(restoreFocus) button.focus();
  }

  async function poll(){
    if(panel.hidden) return;
    try{ await fetchState(); } catch(e){ note(e.message, true); }
    if(!panel.hidden) timer = setTimeout(poll, 120);
  }

  async function copyText(text){
    if(navigator.clipboard && navigator.clipboard.writeText){
      await navigator.clipboard.writeText(text);
      return;
    }
    const ta = document.createElement("textarea");
    ta.value = text;
    ta.style.position = "fixed";
    ta.style.opacity = "0";
    document.body.append(ta);
    ta.select();
    document.execCommand("copy");
    ta.remove();
  }

  button.onclick = async () => {
    if(!panel.hidden){ close(true); return; }
    panel.hidden = false;
    shell.classList.add("feedback-open");
    button.classList.add("active");
    panel.innerHTML = `<div class="fb-wrap"><header>
      <div class="fb-top">
        <div class="fb-title-group"><h1>触觉反馈</h1></div>
        <div class="fb-actions">
          ${action("save", "保存设置", "primary")}
          ${action("close", "返回手柄")}
          <span class="fb-emergency-slot"><button type="button" id="fb-emergency" class="danger">停止全部</button></span>
        </div>
      </div>
      <div id="fb-status">正在检测设备…</div>
      <nav class="fb-nav-bar" aria-label="触觉设置">
        <span class="fb-nav-slider" id="fb-nav-slider" aria-hidden="true"></span>
        ${pageOrder.map(i => `<button type="button" data-page="${i}">${pages[i]}</button>`).join("")}
      </nav>
    </header><div id="fb-message" role="status"></div><div id="fb-body"></div></div>`;
    syncNavSlider();
    try{
      if(!cfg || !dirty) await fetchState(true); else render();
      if(state?.configError) note(state.configError, true);
      else if(dirty) note("修改尚未保存");
      $("#fb-emergency").focus({preventScroll: true});
      poll();
    } catch(e){
      note(e.message, true);
    }
  };

  rail.addEventListener("click", ev => {
    if(!panel.hidden && !button.contains(ev.target)) close(false);
  }, true);
  panel.addEventListener("keydown", ev => { if(ev.key === "Escape") close(true); });

  panel.addEventListener("input", ({target: el}) => {
    if(el.id === "fb-pxn-dur" && !Number.isNaN(el.valueAsNumber)){
      pxnTestDur = Math.max(0.05, Math.min(3.0, el.valueAsNumber));
      return;
    }
    if(!el.dataset.bind) return;
    const parts = el.dataset.bind.split("."), k = parts.pop();
    const obj = parts.reduce((a, b) => a[b], cfg);
    if(el.type === "checkbox"){
      obj[k] = el.checked;
    } else if(el.tagName === "SELECT"){
      obj[k] = el.value;
    } else {
      if(Number.isNaN(el.valueAsNumber)) return;
      obj[k] = el.valueAsNumber;
    }
    if(el.type === "range") el.nextElementSibling.value = Math.round(obj[k] * 100) + "%";
    if(el.dataset.bind.startsWith("betop.") && k !== "preset"){
      cfg.betop.preset = "custom";
    }
    if(page === 4) syncControls();
    dirty = true;
    note("修改尚未保存");
    live();
  });

  panel.addEventListener("change", async ({target: el}) => {
    if(el.id === "fb-device-preset"){
      try{
        await api("set_device_preset", {preset: el.value, deviceKey: state?.deviceKey || ""});
        await fetchState(true);
        note("设备预设已保存：" + (devicePresetLabels[el.value] || el.value));
      } catch(e){
        note(e.message, true);
      }
      return;
    }
    if(el.id === "fb-picker"){ selection = el.value; render(); }
    if(el.id === "fb-wav" && el.files.length){
      try{
        const file = el.files[0];
        if(file.size > 1160000) throw Error("文件过大，请选择 3 秒以内的 PCM16 WAV");
        const data = await new Promise((ok, fail) => {
          const r = new FileReader();
          r.onload = () => ok(r.result.split(",")[1]);
          r.onerror = () => fail(r.error);
          r.readAsDataURL(file);
        });
        const result = await api("import", {data});
        Object.assign(cfg.effects[selection], {wave: "wav", wav: result.wav});
        dirty = true;
        render();
        note("WAV 已导入，保存后可试听");
      } catch(e){
        el.value = "";
        note(e.message, true);
      }
    }
  });

  async function save(){
    if(!dirty) return;
    cfg.firstRunNotice = false;
    await api("save", {config: cfg});
    dirty = false;
    render();
  }

  panel.addEventListener("click", async ev => {
    const el = ev.target.closest("button");
    if(!el) return;
    const {op, remove, page: target, betopPreset, betopPreview, pxnPreset, calSide, calStep} = el.dataset;
    if(op === "close"){ close(true); return; }
    if(op === "pxnStop"){
      try{
        await api("pxn_stop");
        note("已立即停止 PXN-P50S 震动");
      } catch(e){
        note(e.message, true);
      }
      return;
    }
    if(calSide){
      calState.side = calSide;
      render();
      return;
    }
    if(op === "calStop"){
      calState.running = false;
      calState.token += 1;
      try{ await api("calibrate", {stop: true}); } catch(_){}
      render();
      note("已停止马达起振校准");
      return;
    }
    if(el.id === "fb-emergency"){
      calState.running = false;
      calState.token += 1;
      try{
        await api(state?.paused ? "resume" : "stop");
        await fetchState();
        note(state.paused ? "已停止所有反馈" : "反馈已恢复");
      } catch(e){
        note(e.message, true);
      }
      return;
    }
    if(!cfg || busy) return;
    if(target !== undefined || el.dataset.edit){
      if(el.dataset.edit) selection = el.dataset.edit;
      page = el.dataset.edit ? 1 : Number(target);
      panel.scrollTop = 0;
      render();
      return;
    }
    if(calStep !== undefined){
      const level = Number(calStep);
      calState.running = false;
      calState.token += 1;
      calState.lastLevel = level;
      try{
        await api("calibrate", {side: calState.side, level, duration: 0.30});
        const st = $("#fb-cal-status");
        if(st) st.textContent = `已向${calState.side === "left" ? "左" : "右"}马达下发 ${Math.round(level * 100)}% 测试（300 ms），请确认是否感受到明显震动。`;
        note(`已发送${calState.side === "left" ? "左" : "右"}马达 ${Math.round(level * 100)}% 起振校准脉冲`);
      } catch(e){
        note(e.message, true);
      }
      return;
    }
    if(op === "calSweep"){
      const token = ++calState.token;
      calState.running = true;
      (async () => {
        for(let i = 0; i < calLevels.length; i++){
          if(token !== calState.token || !calState.running) return;
          const level = calLevels[i];
          calState.index = i;
          calState.lastLevel = level;
          const st = $("#fb-cal-status");
          if(st) st.textContent = `正在逐级测试${calState.side === "left" ? "左" : "右"}马达：${Math.round(level * 100)}%（感受到震动后立即点「确认当前档位为起振值」或「停止校准」）`;
          try{
            await api("calibrate", {side: calState.side, level, duration: 0.30});
          } catch(e){
            calState.running = false;
            note(e.message, true);
            return;
          }
          await new Promise(r => setTimeout(r, 750));
        }
        if(token === calState.token){
          calState.running = false;
          const st = $("#fb-cal-status");
          if(st) st.textContent = "逐级测试已完成（5%–40%）。可点选具体档位复测并保存。";
        }
      })();
      return;
    }
    busy = true;
    try{
      if(pxnPreset){
        await save();
        await api("pxn_test", {preset: pxnPreset, duration: pxnTestDur});
        const label = pxnTestPresets.find(([k]) => k === pxnPreset)?.[1] || pxnPreset;
        note(`已发送 PXN-P50S 测试：${label}，持续 ${pxnTestDur} 秒`);
      } else if(op === "pxnFade"){
        await save();
        await api("pxn_fade", {left: 0.75, right: 0.75, duration: Math.max(0.4, pxnTestDur), fadeIn: 0.18, fadeOut: 0.25});
        note("正在执行 PXN-P50S 渐强渐弱震动测试");
      } else if(op === "pxnSaveIds"){
        const raw = ($("#fb-pxn-ids")?.value || "").trim();
        const list = raw ? raw.split(/[,，\s]+/).map(s => s.trim()).filter(Boolean) : [];
        await api("save", {config: {pxn: {customIds: list}}});
        await fetchState(true);
        note(list.length ? "已保存 PXN-P50S 自定义硬件标识：" + list.join(", ") : "已清空自定义硬件标识");
      } else if(betopPreset){
        await api("betop_quick_preset", {preset: betopPreset});
        await fetchState(true);
        note("已应用北通鲲鹏 50 预设：" + (betopQuickLabels[betopPreset] || betopPreset));
      } else if(betopPreview){
        await save();
        await api("betop_preview", {action: betopPreview});
        const label = betopPreviews.find(([k]) => k === betopPreview)?.[1] || betopPreview;
        note("正在试听：" + label);
      } else if(op === "calConfirm"){
        calState.running = false;
        calState.token += 1;
        const field = calState.side === "left" ? "minStartLeft" : "minStartRight";
        cfg.betop[field] = calState.lastLevel;
        cfg.betop.preset = "custom";
        await api("save", {config: {betop: cfg.betop}});
        dirty = false;
        await fetchState(true);
        note(`已将${calState.side === "left" ? "左" : "右"}马达起振参考值保存为 ${Math.round(calState.lastLevel * 100)}%`);
      } else if(remove){
        if(!confirm("删除这个样本和录音？")) return;
        await api("remove", {key: remove});
        await fetchState(true);
        note("已删除样本");
      } else if(op === "dismissGuide"){
        cfg.firstRunNotice = false;
        await api("save", {config: cfg});
        dirty = false;
        render();
        note("已保存设置，进入游戏即可体验震动");
      } else if(op === "quickDisable"){
        cfg.enabled = false;
        cfg.firstRunNotice = false;
        await api("save", {config: cfg});
        dirty = false;
        render();
        note("已关闭自动游戏震动，可随时重新开启");
      } else if(op === "diagnose"){
        diagResult = await api("diagnose");
        render();
        note(diagResult.ok ? "震动诊断完成：系统状态正常" : "震动诊断完成：请查看下方排查建议", !diagResult.ok);
      } else if(op === "copyDiag"){
        if(!diagResult) diagResult = await api("diagnose");
        await copyText(diagResult.reportText || "");
        note("已复制诊断报告（不含录音、路径与设备序列号等隐私信息）");
      } else if(op === "reset"){
        if(!confirm("恢复触觉设置？旧配置将自动备份，已采集样本和原有键位将保留。")) return;
        await api("reset");
        await fetchState(true);
        note("已备份并恢复默认设置");
      } else if(op === "save"){
        await save();
        note("设置已保存");
      } else if(op === "export"){
        note("已导出到 " + (await api("export")).path);
      } else if(op === "positive" || op === "negative"){
        await save();
        await api("label", {event: selection, positive: op === "positive"});
        await fetchState(true);
        note("已保存样本");
      } else if(op === "cut"){
        await api("cut");
        note("已停止试听并复位");
      } else if(op){
        await save();
        await api(op, {id: selection});
        note(op === "verify" ? "已确认当前端点" : op === "record" ? "6 秒后开始录制，请切回游戏" : "已提交测试，请检查手柄响应");
      }
    } catch(e){
      note(e.message, true);
    } finally {
      busy = false;
    }
  });

  const fbParams = new URLSearchParams(location.search);
  if(fbParams.get("view") === "feedback"){
    const p = Number(fbParams.get("page"));
    if(fbParams.has("page") && Number.isInteger(p) && p >= 0 && p < pages.length) page = p;
    button.click();
  }
})();
