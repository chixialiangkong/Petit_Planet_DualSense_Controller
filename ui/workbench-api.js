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
  async getState(){
    if(this.hasAndroidState){
      const raw = window.AndroidPad.getState();
      return raw ? JSON.parse(raw) : null;
    }
    const response = await fetch("/api/state", {cache: "no-store"});
    if(!response.ok) throw new Error("State request failed: " + response.status);
    return response.json();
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
    try{
      const res = await fetch(url, {
        method: "POST", headers: {"Content-Type": "application/json"},
        body: JSON.stringify(body || {})
      });
      const data = await res.json().catch(() => null);
      if(res.ok) return data;
      if(data && typeof data === "object") return {ok: false, ...data};
    }catch(err){}
    return null;
  }
};
