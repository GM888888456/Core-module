/* ============================================================
   智慧幻方：终端 · 面板外壳（2026-12-07 重做）
   职责：
   1. #homeShell 路由——左栏导航切换十个功能页。资源路径按约定：
      page-<id>.css / page-<id>.js，首次访问才注入（懒加载）；
      导航按钮进入视口时用 requestIdleCallback 预取资源（不挂载、
      不拉数据），IntersectionObserver 驱动。
   2. API 层——桥接优先（AstrBotPluginView / postMessage 内联桥），
      直连 /api/v1/plugins/extensions/<插件>/<路由> 兜底；
      callPlugin() 供公司/银行/医院跨插件取数（与旧版 callImage
      同一套 fetch 逻辑，接线不动）。
   3. 公共件——toast、确认对话框、主题（亮色默认，暗色可选）、
      顶栏时钟、页面注册表。
   页面契约：page-<id>.js 调 window.AmoDashRegister(def)；
   def = {id, mount(host, ctx), refresh?}；mount 只跑一次，
   之后再进该页只触发 refresh()。
   ============================================================ */
"use strict";
window.AmoDash = (() => {
  const PLUGIN_NAME = "Astrbot_Amo_forever";
  const IMAGE_PLUGIN_NAME = "Astrbot_Amo_Image";   // 照片状态在生图插件（与旧版同一接线）
  const MARKET_PLUGIN = "DeepSeek_Harness_Amo_Market";   // 公司
  const FINANCE_PLUGIN = "DeepSeek_Harness_Amo_Finance"; // 银行
  const MEDICAL_PLUGIN = "DeepSeek_Harness_Amo_Medical"; // 医院
  const THEME_KEY = "amo_panel_theme";

  /* ---------- 页面注册表 ---------- */
  const pages = new Map();     // id -> def {id, mount, refresh}
  const mounted = new Set();   // 已成功 mount 的页 id
  const assets = new Set();    // CSS 与 JS 均成功加载的页 id
  const assetLoads = new Map();// 正在加载的资源 Promise；失败后允许重试
  const hostOf = id => document.getElementById("page-" + id);
  let current = "";

  function register(def) {
    if (!def || !def.id || typeof def.mount !== "function") return;
    pages.set(def.id, def);
    // 预取过的脚本会在激活前就注册：当前页正好是它就直接挂
    if (current === def.id && !mounted.has(def.id)) mountPage(def);
  }

  function assetFor(id) {
    return {css: "page-" + id + ".css", js: "page-" + id + ".js"};
  }

  function injectAssets(id) {
    if (assets.has(id)) return Promise.resolve();
    if (assetLoads.has(id)) return assetLoads.get(id);

    const {css, js} = assetFor(id);
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = css;
    const script = document.createElement("script");
    script.src = js;
    script.dataset.amoPage = id;

    const loading = new Promise((resolve, reject) => {
      let cssReady = false;
      let jsReady = false;
      let settled = false;
      const finish = () => {
        if (settled || !cssReady || !jsReady) return;
        settled = true;
        assets.add(id);
        assetLoads.delete(id);
        resolve();
      };
      const fail = (kind) => {
        if (settled) return;
        settled = true;
        link.remove();
        script.remove();
        assetLoads.delete(id);
        reject(new Error("页面 " + id + " 的" + kind + "加载失败，请重试"));
      };
      link.onload = () => { cssReady = true; finish(); };
      link.onerror = () => fail("样式");
      script.onload = () => { jsReady = true; finish(); };
      script.onerror = () => fail("脚本");
    });

    assetLoads.set(id, loading);
    document.head.appendChild(link);
    document.body.appendChild(script);
    return loading;
  }

  function mountPage(def) {
    const host = hostOf(def.id);
    if (!host || mounted.has(def.id) || typeof def.mount !== "function") return false;
    try {
      def.mount(host, {api, toast, confirm: confirmDialog, esc, num, money, when, go});
      mounted.add(def.id);
    } catch (error) {
      console.warn("[amo-dash] 页面挂载失败：" + def.id, error);
      host.textContent = "页面加载失败：" + (error && error.message ? error.message : error);
      return false;
    }
    if (typeof def.refresh === "function") {
      try { def.refresh(); } catch (error) { console.warn("[amo-dash] refresh 失败", error); }
    }
    return true;
  }

  function navMeta(id) {
    const button = document.querySelector('.rail-link[data-page="' + id + '"]');
    if (!button) return {title: id, sub: ""};
    return {title: button.dataset.title || id, sub: button.dataset.sub || ""};
  }

  function go(id, options) {
    if (!id || !document.getElementById("page-" + id)) return false;
    current = id;
    const shell = document.getElementById("homeShell");
    if (shell) shell.dataset.section = id;
    document.querySelectorAll(".rail-link[data-page]").forEach((button) => {
      const active = button.dataset.page === id;
      button.setAttribute("aria-pressed", active ? "true" : "false");
      button.classList.toggle("active", active);
    });
    document.querySelectorAll(".page-view").forEach((view) => {
      view.hidden = view.id !== "page-" + id;
    });
    const meta = navMeta(id);
    const titleEl = document.getElementById("topbarTitle");
    if (titleEl) {
      titleEl.textContent = "";
      const strong = document.createElement("span");
      strong.textContent = meta.title;
      titleEl.appendChild(strong);
      if (meta.sub) {
        const small = document.createElement("span");
        small.className = "topbar-sub";
        small.textContent = meta.sub;
        titleEl.appendChild(small);
      }
    }
    injectAssets(id).then(() => {
      // 预取脚本可能已注册；若未注册则视为资源不完整，避免页面永久空白。
      if (current !== id || mounted.has(id)) return;
      const def = pages.get(id);
      if (def) mountPage(def);
      else {
        const host = hostOf(id);
        if (host) host.textContent = "页面脚本已加载，但没有注册页面入口，请刷新后重试。";
      }
    }).catch((error) => {
      console.warn("[amo-dash] 页面资源加载失败：" + id, error);
      if (current === id) {
        const host = hostOf(id);
        if (host) host.textContent = error.message || "页面加载失败，请重试。";
        toast(error.message || "页面加载失败，请重试。", true);
      }
    });
    if (window.AmoPageMotion) {
      const host = hostOf(id);
      if (host) window.AmoPageMotion.paintPage(host, id, () => {});
    }
    if (window.AmoPageMotion) window.AmoPageMotion.syncNavigation(document.getElementById("shellRail"));
    /* 她的世界 · 统一模块（module-fuse）：world 及五个子模块视图同步常驻子导航；
       非 world 视图时 page-world.js 自行隐藏。追加式钩子，不改变原 go() 行为。 */
    if (window.AmoWorldNav) {
      try { window.AmoWorldNav.sync(id); } catch (error) { console.warn("[amo-dash] world nav sync", error); }
    }
    if (options && options.scroll !== false) window.scrollTo({top: 0, behavior: "auto"});
    return true;
  }

  /* 导航预取：按钮进入视口 → 空闲时注入该页资源（不挂载、不拉数据） */
  function bindPrefetch() {
    const buttons = Array.from(document.querySelectorAll(".rail-link[data-page]"));
    if (!("IntersectionObserver" in window)) return;
    const idle = window.requestIdleCallback || (fn => setTimeout(fn, 240));
    const observer = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        const id = entry.target.dataset.page;
        observer.unobserve(entry.target);
        idle(() => {
          if (!assets.has(id)) injectAssets(id).catch((error) => {
            console.warn("[amo-dash] 页面预取失败：" + id, error);
          });
        });
      });
    }, {rootMargin: "140px 0px"});
    buttons.forEach((button) => observer.observe(button));
  }

  /* ---------- 公共小件 ---------- */
  const esc = value => String(value == null ? "" : value)
    .replace(/[&<>"']/g, c => ({"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"}[c]));
  const num = (value, digits) => {
    const n = Number(value);
    if (!Number.isFinite(n)) return "—";
    return digits == null ? String(n) : n.toFixed(digits);
  };
  const money = value => {
    const n = Number(value);
    if (!Number.isFinite(n)) return "—";
    return n.toLocaleString("zh-CN", {maximumFractionDigits: 2});
  };
  const when = value => {
    if (value == null || value === "") return "";
    let ms = typeof value === "number" ? value : Date.parse(value);
    if (Number.isFinite(ms) && ms > 0 && ms < 1e12) ms *= 1000;   // 秒级时间戳
    if (!Number.isFinite(ms)) return String(value);
    return new Date(ms).toLocaleString("zh-CN", {hour12: false});
  };
  const todayStr = () => {
    const d = new Date();
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  };

  let toastTimer = null;
  function toast(message, isError) {
    const el = document.getElementById("amoToast");
    if (!el) return;
    el.textContent = String(message == null ? "" : message);
    el.className = "show" + (isError ? " error" : "");
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { el.className = ""; }, 2800);
  }

  /* 确认对话框：原生 <dialog>；不支持时回退 window.confirm */
  function confirmDialog(options) {
    const opts = typeof options === "string" ? {title: options} : (options || {});
    const dlg = document.getElementById("amoConfirm");
    if (!dlg || typeof dlg.showModal !== "function") {
      return Promise.resolve(Boolean(window.confirm((opts.title ? opts.title + "\n" : "") + (opts.body || ""))));
    }
    dlg.querySelector(".dlg-title").textContent = opts.title || "确认操作";
    dlg.querySelector(".dlg-text").textContent = opts.body || "";
    const accept = dlg.querySelector(".dlg-accept");
    const cancel = dlg.querySelector(".dlg-cancel");
    accept.textContent = opts.accept || "确认";
    accept.className = "btn dlg-accept " + (opts.danger ? "danger" : "primary");
    cancel.textContent = opts.cancel || "取消";
    return new Promise((resolve) => {
      const done = value => {
        accept.removeEventListener("click", onAccept);
        cancel.removeEventListener("click", onCancel);
        dlg.removeEventListener("cancel", onCancel);
        if (dlg.open) dlg.close();
        resolve(value);
      };
      const onAccept = () => done(true);
      const onCancel = () => done(false);
      accept.addEventListener("click", onAccept);
      cancel.addEventListener("click", onCancel);
      dlg.addEventListener("cancel", onCancel);
      dlg.showModal();
    });
  }

  /* ---------- 主题：亮色默认，暗色可选 ---------- */
  function applyTheme(theme, persist) {
    const value = theme === "dark" ? "dark" : "light";
    document.documentElement.dataset.theme = value;
    const button = document.getElementById("themeToggle");
    if (button) {
      button.setAttribute("aria-pressed", value === "dark" ? "true" : "false");
      const label = button.querySelector(".theme-label");
      if (label) label.textContent = value === "dark" ? "暗色" : "亮色";
    }
    if (persist) {
      try { localStorage.setItem(THEME_KEY, value); } catch (error) {}
    }
    document.dispatchEvent(new CustomEvent("amo:theme", {detail: {theme: value}}));
  }
  function initTheme() {
    let saved = "light";
    try { saved = localStorage.getItem(THEME_KEY) || "light"; } catch (error) {}
    applyTheme(saved === "dark" ? "dark" : "light", false);
    const button = document.getElementById("themeToggle");
    if (button) button.addEventListener("click", () => {
      const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
      applyTheme(next, true);
    });
  }

  /* ---------- 顶栏时钟 ---------- */
  function initClock() {
    const el = document.getElementById("clock");
    if (!el) return;
    const tick = () => {
      const now = new Date();
      const week = ["日", "一", "二", "三", "四", "五", "六"][now.getDay()];
      el.textContent = now.toLocaleString("zh-CN", {
        month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: false,
      }) + " 周" + week;
    };
    tick();
    setInterval(tick, 1000);
    /* 旧版双击时钟看 AKC 知识库：现在跳宿主页「监控」子视图 */
    el.addEventListener("dblclick", () => {
      go("host");
      setTimeout(() => {
        document.dispatchEvent(new CustomEvent("amo:hostview", {detail: {view: "monitor"}}));
      }, 600);
    });
  }

  /* ---------- API 层（与旧版同接线） ---------- */
  function officialBridge() {
    if (!window.parent || window.parent === window) return null;
    const candidates = [];
    try { candidates.push(window.AstrBotPluginView, window.AstrBotPluginPage); } catch (error) {}
    try { candidates.push(window.parent.AstrBotPluginView, window.parent.AstrBotPluginPage); } catch (error) {}
    try { candidates.push(window.top.AstrBotPluginView, window.top.AstrBotPluginPage); } catch (error) {}
    return candidates.find((item) => item && typeof item.apiGet === "function") || null;
  }

  function createInlineBridge() {
    if (!window.parent || window.parent === window) return null;
    const pending = new Map();
    let counter = 0;
    let readyResolver = null;
    const readyPromise = new Promise((resolve) => { readyResolver = resolve; });
    window.addEventListener("message", (event) => {
      if (event.source !== window.parent) return;
      const message = event.data;
      if (!message || message.channel !== "astrbot-plugin-page") return;
      if (message.kind === "context") {
        if (readyResolver) { readyResolver(message.context || {}); readyResolver = null; }
        return;
      }
      if (message.kind !== "response") return;
      const item = pending.get(message.requestId);
      if (!item) return;
      pending.delete(message.requestId);
      if (message.ok) item.resolve(message.data);
      else item.reject(new Error(message.error || "插件桥接请求失败"));
    });
    function request(action, payload) {
      return new Promise((resolve, reject) => {
        const requestId = "plugin_req_" + (++counter);
        const endpoint = (payload && payload.endpoint) || "";
        const slowRequest = /schedule(?:\/|_)(?:regen|detail)|worldview(?:\/|_)regen|config_save|profiles_sync/.test(endpoint);
        const timer = setTimeout(() => {
          if (pending.delete(requestId)) reject(new Error("插件桥接超时"));
        }, slowRequest ? 120000 : 20000);
        pending.set(requestId, {
          resolve: (value) => { clearTimeout(timer); resolve(value); },
          reject: (error) => { clearTimeout(timer); reject(error); },
        });
        try {
          window.parent.postMessage({
            channel: "astrbot-plugin-page",
            kind: "request",
            requestId,
            action,
            ...(payload || {}),
          }, "*");
        } catch (error) {
          clearTimeout(timer);
          pending.delete(requestId);
          reject(error);
        }
      });
    }
    try { window.parent.postMessage({ channel: "astrbot-plugin-page", kind: "ready" }, "*"); } catch (error) {}
    return {
      apiGet: (endpoint, params) => request("api:get", { endpoint, params }),
      apiPost: (endpoint, body) => request("api:post", { endpoint, body }),
      ready: () => readyPromise,
    };
  }

  const inlineBridge = createInlineBridge();
  const bridge = () => officialBridge() || inlineBridge;

  function actionTimeout(action) {
    const slow = ["schedule_regen", "schedule_detail", "worldview_regen", "config_save", "profiles_sync", "schedule"];
    if (slow.includes(action)) return 120000;
    if (["weather", "status"].includes(action)) return 30000;
    return 20000;
  }

  function withTimeout(promise, timeout) {
    return Promise.race([
      promise,
      new Promise((resolve, reject) => {
        setTimeout(() => reject(new Error("桥接请求超时")), timeout || 3000);
      }),
    ]);
  }

  function routeCandidates(action) {
    const list = [action];
    if (action === "status") list.push("get_status");
    if (action === "profiles") list.push("get_profile");
    if (action === "schedule_regen") list.push("schedule/regen");
    if (action === "schedule_detail") list.push("schedule/detail");
    if (action === "providers") list.push("providers_list");
    if (action === "worldview_regen") list.push("worldview/regen");
    if (action === "profile_save") list.push("profile/save");
    if (action === "memory_add") list.push("memory/add");
    if (action === "memory_delete") list.push("memory/delete");
    return Array.from(new Set(list));
  }

  async function bridgeCall(action, payload) {
    const b = bridge();
    if (!b) return null;
    const errors = [];
    for (const route of routeCandidates(action)) {
      try {
        const attempt = payload && typeof b.apiPost === "function"
          ? b.apiPost(route, payload)
          : b.apiGet(route, payload || {});
        let result = await withTimeout(attempt, actionTimeout(action));
        if (result && typeof result.json === "function") result = await result.json();
        if (typeof result === "string") {
          try { result = JSON.parse(result); } catch (error) {}
        }
        if (result && typeof result === "object") {
          if (result.status === "error" || result.success === false || result.code === 1) {
            errors.push(action + " 接口返回错误：" + (result.message || result.msg || "未知错误"));
            continue;
          }
          if (typeof result.code === "number" && result.code >= 400) {
            errors.push(result.msg || ("HTTP " + result.code));
            continue;
          }
          return result;
        }
        if (result !== undefined && result !== null) {
          errors.push(action + " 接口返回格式异常：" + (typeof result === "string" ? result.slice(0, 120) : typeof result));
        }
      } catch (error) {
        errors.push(action + " 接口请求失败：" + (error.message || String(error)));
        if (String(error.message || "").indexOf("超时") >= 0) break;
      }
    }
    return { __error: errors.find((item) => item.indexOf("404") < 0) || errors[0] || "桥接调用失败" };
  }

  async function httpCall(action, payload, pluginName) {
    pluginName = pluginName || PLUGIN_NAME;
    const inFrame = window.parent && window.parent !== window;
    const errors = [];
    const headers = {};
    if (payload) headers["Content-Type"] = "application/json";
    try {
      for (const key of ["token", "astrbot_token", "access_token", "dashboard_token"]) {
        const value = window.localStorage.getItem(key);
        if (value) { headers["Authorization"] = "Bearer " + value; break; }
      }
    } catch (error) {}
    const bases = [
      "/api/v1/plugins/extensions/" + pluginName,
      "/api/v1/plugins/extensions/astrbot_plugin_" + pluginName,
      "/api/plug/" + pluginName,
      "/api/plug/astrbot_plugin_" + pluginName,
    ];
    // 2026-12-12：官方宿主 iframe 是 sandbox 无 allow-same-origin（opaque origin），
    // localStorage 与 cookie 都读不到 → 直连必 401。无 auth 头时改走父页桥接
    // （bridge.apiGet/apiPost 带父页凭据），官方 /plugin-view 路由即可用。
    const haveAuth = Boolean(headers["Authorization"]);
    const br = haveAuth ? null : officialBridge();
    for (const base of bases) {
      for (const route of routeCandidates(action)) {
        const isPost = Boolean(payload);
        let url = base + "/" + route.replace(/^\/+/, "");
        let paramsObj = null;
        if (!isPost && payload && typeof payload === "object") {
          paramsObj = payload;
          const qs = Object.entries(payload)
            .map(([k, v]) => encodeURIComponent(k) + "=" + encodeURIComponent(v)).join("&");
          if (qs) url += "?" + qs;
        }
        if (br) {
          try {
            const data = isPost
              ? await br.apiPost(url, payload || {})
              : await br.apiGet(url, paramsObj || {});
            if (data && (data.code === 0 || data.data !== undefined || data.status === "ok")) {
              return data;
            }
            errors.push({ status: 200, text: action + " 接口桥接返回异常" });
            continue;
          } catch (bridgeErr) {
            errors.push({ status: 0, text: action + " 桥接请求失败：" + (bridgeErr.message || String(bridgeErr)) });
            continue;
          }
        }
        try {
          const response = await fetch(url, {
            method: isPost ? "POST" : "GET",
            credentials: "include",
            cache: "no-store",
            headers,
            body: isPost ? JSON.stringify(payload) : undefined,
          });
          const text = await response.text();
          let data = null;
          try { data = text ? JSON.parse(text) : null; } catch (error) { data = null; }
          if (data && (data.code === 0 || data.data !== undefined || data.status === "ok")) return data;
          const detail = (data && (data.message || data.msg)) || "";
          errors.push({
            status: response.status,
            text: action + " 接口 " + response.status + (detail ? "：" + detail : ""),
          });
        } catch (error) {
          errors.push({ status: 0, text: action + " 接口请求失败：" + (error.message || String(error)) });
        }
      }
    }
    const meaningful = errors.find((item) => item.status !== 404) || errors[0];
    throw new Error(meaningful ? meaningful.text : "无法连接插件接口" + (inFrame ? "（请从插件详情→查看页面重新打开）" : ""));
  }

  // 写操作在后端只接受 POST：强制带 body，避免面板按钮变成 GET 被拒
  const WRITE_ACTIONS = new Set([
    "schedule_regen", "worldview_regen",
    "mood_update", "config_save", "profile_save", "profile_delete",
    "relation_save", "relation_delete", "memory_add", "memory_delete",
    "say", "city_set", "profiles_sync", "diary/write",
    "voice/save", "config/save",
  ]);

  async function call(action, payload) {
    const body = (payload === undefined || payload === null)
      ? (WRITE_ACTIONS.has(action) ? {} : payload)
      : payload;
    const bridgeResult = await bridgeCall(action, body);
    if (bridgeResult && !bridgeResult.__error) return bridgeResult;
    // 微信皮肤修订 2026-12-11：桥接不通时不再直接报错，回落同源直连
    // （仪表盘 token 在 localStorage，extensions 路由实测直连可用）。
    // voice/save 注册在 DeepSeek_Harness_Amo_Terminal 前缀下，单独指定基址。
    const httpBase = action === "voice/save" ? "DeepSeek_Harness_Amo_Terminal" : undefined;
    if (window.parent && window.parent !== window) {
      try {
        return await httpCall(action, body, httpBase);
      } catch (httpErr) {
        throw new Error((bridgeResult && bridgeResult.__error) || httpErr.message
          || "页面桥接未就绪，请从插件详情→查看页面重新打开");
      }
    }
    return await httpCall(action, body, httpBase);
  }

  /* 照片：先走页面桥接，桥接不通再直连生图插件 HTTP 兜底（与旧版 callImage 同接线） */
  async function callImage(action, payload) {
    const body = (payload === undefined || payload === null) ? {} : payload;
    const bridged = await bridgeCall(action, body);
    if (bridged && !bridgeResult_ok(bridged)) return bridged;
    return await httpCall(action, body, IMAGE_PLUGIN_NAME);
  }
  function bridgeResult_ok(result) { return result && !result.__error; }

  /* 跨插件取数（公司/银行/医院）：直连对应插件的 extensions 路由。
     方法约定与旧版一致：无参数 → GET（这些插件的只读路由多只注册了 GET，
     POST 会吃 405）；带参数 → POST。GET 带参数时拼进 query。 */
  async function callPlugin(pluginName, action, payload) {
    const hasBody = payload && typeof payload === "object" && Object.keys(payload).length > 0;
    if (!hasBody) return await httpCall(action, undefined, pluginName);
    return await httpCall(action, payload, pluginName);
  }

  /* 剥外壳 data：桥接可能已剥一层，任务体里还有自己的 data，最多剥四层 */
  function unwrap(res) {
    let cur = res;
    for (let i = 0; i < 4; i += 1) {
      if (!cur || typeof cur !== "object") return cur;
      if (cur.code === 0 && cur.data !== undefined) { cur = cur.data; continue; }
      if (cur.data !== undefined && cur.data !== null && typeof cur.data === "object"
          && cur.code === undefined && cur.status === undefined) { cur = cur.data; continue; }
      return cur;
    }
    return cur;
  }
  /* 旧版 objectFrom：桥接已剥外层 data 的场景 */
  function objectFrom(res) {
    if (!res || typeof res !== "object") return {};
    if (res.data && typeof res.data === "object") return res.data;
    return res;
  }
  function listFrom(res) {
    if (Array.isArray(res)) return res;
    if (res && Array.isArray(res.data)) return res.data;
    if (res && Array.isArray(res.items)) return res.items;
    return [];
  }

  /* ---------- 页面 ctx.api 统一 API 面（module-fuse 修复 2026-12-07）----------
     mountPage 一直引用 `api` 传给页面 mount(host, ctx)，但此前从未定义——
     任何页挂载都会抛 ReferenceError 并被 catch 成「页面加载失败」。
     这里补齐定义：成员与原 return 面完全一致（页面消费的 esc/call/money/
     callPlugin/objectFrom/todayStr/callImage/plugins/current/when/listFrom/
     num/applyTheme 全覆盖），另加 prefetch（她的世界统一模块预取子页资源）。
     定义放在 init 之前，保证 go()→mountPage 运行时必然已初始化。 */
  const api = {
    register, go, toast, confirm: confirmDialog, esc, num, money, when, todayStr,
    call, callImage, callPlugin, unwrap, objectFrom, listFrom,
    plugins: {PLUGIN_NAME, IMAGE_PLUGIN_NAME, MARKET_PLUGIN, FINANCE_PLUGIN, MEDICAL_PLUGIN},
    applyTheme,
    prefetch: injectAssets,
    get current() { return current; },
    isMounted: id => mounted.has(id),
  };

  /* ---------- 初始化 ---------- */
  function init() {
    // 页面脚本若早于外壳到达，先排队在这里，初始化后补注册
    for (const def of (window.__amoPages || [])) register(def);
    window.__amoPages = [];
    initTheme();
    initClock();
    document.querySelectorAll(".rail-link[data-page]").forEach((button) => {
      button.addEventListener("click", () => go(button.dataset.page));
    });
    bindPrefetch();
    // 默认页：导航里第一个激活项
    const active = document.querySelector('.rail-link[data-page][aria-pressed="true"]');
    if (active) go(active.dataset.page, {scroll: false});
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init, {once: true});
  else init();

  /* 外壳对外即页面 API 面（与 ctx.api 同一对象） */
  return api;
})();

/* 页面脚本的统一注册入口：外壳未就绪时排队，就绪后由 init() 补注册。
   page-*.js 一律用 window.AmoDashRegister(def)。 */
window.AmoDashRegister = function (def) {
  if (window.AmoDash && typeof window.AmoDash.register === "function") window.AmoDash.register(def);
  else (window.__amoPages = window.__amoPages || []).push(def);
};