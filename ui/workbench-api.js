// Shared workbench state fields used on both platforms. Each backend supplies
// its own action catalog, bindings and any platform-specific capabilities.
/**
 * @typedef {Object} WorkbenchState
 * @property {boolean} enabled
 * @property {?Object} device
 * @property {Object[]} devices
 * @property {Object} reading
 * @property {Object} config
 * @property {{id: string, name: string, group: string, mode: string, key_label: string, default_chord: string}[]} actions
 * @property {Object<string, string>} bindings
 * @property {Object<string, string>} touchpad_swipes
 * @property {Object} touchpad
 * @property {string[]} active_actions
 * @property {string[]} active_modifiers
 */

const workbenchApi = {
  get isAndroid(){ return !!window.AndroidPad; },
  get hasAndroidState(){ return typeof window.AndroidPad?.getState === "function"; },

  /** @returns {Promise<?WorkbenchState>} */
  async getState(failures = 0){
    if(this.hasAndroidState){
      const raw = window.AndroidPad.getState();
      return raw ? JSON.parse(raw) : null;
    }
    // Allow at least the launcher probe window plus scheduling overhead.
    return this.readJSON("/api/state", failures > 0 ? 4800 : 2800);
  },

  async readJSON(url, timeout, options = {}){
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), timeout);
    try{
      const response = await fetch(url, {...options, cache:"no-store", signal:controller.signal, redirect:"error"});
      if(!response.ok) throw new Error("HTTP " + response.status);
      return await response.json();
    }finally{
      clearTimeout(timer);
    }
  },

  async serviceStatus(){
    try{
      const data = await this.readJSON("/api/health", 2300);
      return data.ok === true && data.service === "petitpad" ? (data.mapping || "running") : "offline";
    }catch{ return "offline"; }
  },

  async findWorkbench(){
    const build = window.__BOOT__?.build_id;
    const current = Number(location.port);
    if(!build || this.isAndroid || location.protocol !== "http:" || location.hostname !== "127.0.0.1") return null;
    const installation = window.__BOOT__.installation;
    const known = window.__BOOT__.discovery_ports || Array.from({length:9}, (_, i) => 8765 + i);
    const ports = known.slice(0,19).filter(port => Number.isInteger(port) && port > 0 && port <= 65535 && port !== current);
    const route = window.__BOOT__.discovery_path;
    const discovery = /^\/api\/discover\?route=[a-f0-9]{64}$/.test(route) ? route : "/api/discover";
    // Resolve as soon as a verified route replies. A slow unrelated port
    // must not delay discovery of an already-live workbench.
    const probe = async port => {
      const base = "http://127.0.0.1:" + port;
      try{
        const data = await this.readJSON(base + discovery, 2800, {credentials:"omit", referrerPolicy:"no-referrer"});
        const sameInstall = installation && installation === data.installation;
        const compatible = sameInstall || (data.build_id === build && (!installation || !data.installation));
        if(data.ok !== true || data.service !== "petitpad" || data.port !== port || !compatible) return null;
        if(data.workbench_port === undefined) return base + "/";
        const next = data.workbench_port;
        if(!sameInstall || !Number.isInteger(next) || next < 1 || next > 65535 || next === current || next === port) return null;
        const target = "http://127.0.0.1:" + next;
        const live = await this.readJSON(target + discovery, 4800, {credentials:"omit", referrerPolicy:"no-referrer"});
        if(live.ok === true && live.service === "petitpad" && live.port === next &&
           live.installation === installation && live.build_id && live.workbench_port === undefined)
          return target + "/";
      }catch{}
      return null;
    };
    return new Promise(resolve => {
      let remaining = ports.length;
      if(!remaining) resolve(null);
      for(const port of ports){
        probe(port).catch(() => null).then(url => {
          if(url) resolve(url);
          if(--remaining === 0) resolve(null);
        });
      }
    });
  },

  openAccessibilitySettings(){
    window.AndroidPad.openAccessibilitySettings();
  },

  async post(url, body){
    if(window.AndroidPad && typeof window.AndroidPad.callApi === "function"){
      try{
        const raw = window.AndroidPad.callApi(url, JSON.stringify(body || {}));
        return raw ? JSON.parse(raw) : null;
      }catch(err){ return null; }
    }
    const controller = new AbortController();
    const timer = setTimeout(() => controller.abort(), 5000);
    try{
      const res = await fetch(url, {
        method: "POST", redirect:"error", signal:controller.signal, headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body || {})
      });
      const data = await res.json().catch(() => null);
      if(res.ok) return data;
      if(data && typeof data === "object") return {ok: false, ...data};
    }catch(err){}finally{ clearTimeout(timer); }
    return null;
  }
};
