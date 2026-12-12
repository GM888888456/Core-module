/* ============================================================
   她的世界 · 统一模块（2026-12-07 五模块融合，module-fuse）
   公司 / 银行 / 医院 / 关系 / 终端·宿主 → 一个整体：
   - 统一总览：跨域 KPI（五域真实数据、逐域降级）＋交叉互联卡
     （资金流 公司→银行 · 健康 医院→财务 · 人物 关系→整体 · 系统 终端→整体）；
   - 常驻子模块导航（index.html #worldSubnav）：六个视图用 shell.go() 切换，
     page-company/bank/hospital/relations/host 五页原样保留、实现不动；
   - window.AmoWorldNav.sync(id)：shell go() 追加钩子调用，负责子导航显隐
     与统一顶栏标题（「她的世界 · X」）。
   数据面（全部只读，与各子页同一套接线）：
     公司 callPlugin(MARKET, "company") · 银行 callPlugin(FINANCE, "status")
     医院 callPlugin(MEDICAL, "hospital") · 关系 call("relations") · 终端 call("status")
   ============================================================ */
"use strict";
(function () {
  const VIEWS = [
    ["world", "总览"],
    ["company", "公司"],
    ["bank", "银行"],
    ["hospital", "医院"],
    ["relations", "关系"],
    ["host", "终端 · 宿主"],
  ];
  const SUB_IDS = ["company", "bank", "hospital", "relations", "host"];
  const WORLD_IDS = VIEWS.map(function (v) { return v[0]; });

  let ctx = null;
  let st = null;
  let lastLoad = 0;
  let loadSeq = 0;
  let subnavWired = false;

  /* ---- 常驻子模块导航：shell.go() 钩子调用 ---- */
  function sync(id) {
    const nav = document.getElementById("worldSubnav");
    if (!nav) return;
    const inWorld = WORLD_IDS.indexOf(id) >= 0;
    nav.hidden = !inWorld;
    if (!inWorld) return;
    nav.querySelectorAll("button[data-wsub]").forEach(function (b) {
      const on = b.dataset.wsub === id;
      b.classList.toggle("active", on);
      b.setAttribute("aria-pressed", on ? "true" : "false");
    });
    /* 统一顶栏标题：五个子页不再有独立导航按钮，navMeta 取不到标题，这里补 */
    if (id !== "world") {
      const found = VIEWS.find(function (v) { return v[0] === id; });
      const label = found ? found[1] : id;
      const titleEl = document.getElementById("topbarTitle");
      if (titleEl) {
        titleEl.textContent = "";
        const strong = document.createElement("span");
        strong.textContent = "她的世界 · " + label;
        titleEl.appendChild(strong);
        const small = document.createElement("span");
        small.className = "topbar-sub";
        small.textContent = "公司 · 银行 · 医院 · 关系 · 终端·宿主 —— 一个整体";
        titleEl.appendChild(small);
      }
    }
    /* 再入 world 页：数据过 3s 节流即刷新（shell 对已挂载页不再调 mount/refresh） */
    if (id === "world" && st) loadAll(false);
  }
  window.AmoWorldNav = { sync: sync };

  /* ---- 工具 ---- */
  function money(v) {
    try { return ctx.api.money(v); } catch (e) { return "—"; }
  }
  function esc(s) {
    return String(s == null ? "" : s).replace(/[&<>"']/g, function (c) {
      return ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" })[c];
    });
  }
  function failMsg(e) {
    const m = String((e && e.message) || e || "读取失败");
    return m.length > 48 ? m.slice(0, 48) + "…" : m;
  }

  /* ---- 数据：五域只读取证（逐域降级，互不影响） ---- */
  async function fetchOne(key, fn, requestId) {
    try {
      const res = await fn();
      if (requestId !== loadSeq) return;
      st[key] = { ok: true, data: (res && res.data) || res || {} };
    } catch (e) {
      if (requestId !== loadSeq) return;
      st[key] = { ok: false, err: failMsg(e) };
    }
  }
  async function loadAll(force) {
    if (!ctx) return;
    if (!force && Date.now() - lastLoad < 3000) return;   /* mount+refresh 双触发节流 */
    lastLoad = Date.now();
    const requestId = ++loadSeq;
    const P = ctx.api.plugins;
    const jobs = [
      fetchOne("company", function () { return ctx.api.callPlugin(P.MARKET_PLUGIN, "company", {}); }, requestId),
      fetchOne("bank", function () { return ctx.api.callPlugin(P.FINANCE_PLUGIN, "status"); }, requestId),
      fetchOne("hospital", function () { return ctx.api.callPlugin(P.MEDICAL_PLUGIN, "hospital"); }, requestId),
      fetchOne("relations", function () { return ctx.api.call("relations"); }, requestId),
      fetchOne("host", function () { return ctx.api.call("status"); }, requestId),
    ];
    paintKpis();
    await Promise.all(jobs);
    if (requestId !== loadSeq) return;
    paintKpis();
    paintLinks();
    paintJump();
  }

  /* ---- 跨域 KPI（点击进子模块） ---- */
  function kpiCell(view, label, value, sub, tone) {
    return '<button type="button" class="stat w-kpi" data-goto="' + view + '" title="进入 ' + esc(label) + '">'
      + '<div class="label">' + esc(label) + '</div>'
      + '<div class="value' + (tone ? " is-" + tone : "") + '">' + esc(value) + '</div>'
      + '<div class="sub">' + esc(sub) + '</div></button>';
  }
  function stateCell(c, render) {
    if (c === undefined) return null;                      /* 未开始 */
    if (!c.ok) return render(null, c.err, "risk");
    return render(c.data, "", "");
  }
  function paintKpis() {
    const host = document.getElementById("wdKpis");
    if (!host || !st) return;
    const parts = [];
    /* 公司 */
    parts.push(stateCell(st.company, function (d, err, tone) {
      if (!d) return kpiCell("company", "公司", "暂不可用", err || "", "risk");
      const live = d.live || {};
      return kpiCell("company", "公司 · 经营现金", money(live.operating_cash),
        "应收 " + money(live.receivable) + " · 负债 " + money(live.debt),
        Number(live.debt) > 0 ? "" : "ok");
    }) || kpiCell("company", "公司", "…", "读取中", ""));
    /* 银行 */
    parts.push(stateCell(st.bank, function (d, err, tone) {
      if (!d) return kpiCell("bank", "银行", "暂不可用", err || "", "risk");
      return kpiCell("bank", "银行 · 余额", money(d.balance),
        "本月收 " + money(d.month_income) + " · 支 " + money(d.month_spent),
        Number(d.month_income) >= Number(d.month_spent) ? "ok" : "");
    }) || kpiCell("bank", "银行", "…", "读取中", ""));
    /* 医院 */
    parts.push(stateCell(st.hospital, function (d, err, tone) {
      if (!d) return kpiCell("hospital", "医院", "暂不可用", err || "", "risk");
      const live = d.live || {};
      const hosp = d.hospital || {};
      return kpiCell("hospital", "医院 · 今日就诊",
        live.visits_today != null ? String(live.visits_today) : "—",
        (hosp.name || "健康档案") + (live.waiting != null ? " · 候诊 " + live.waiting : ""),
        Number(live.waiting) > 3 ? "risk" : "");
    }) || kpiCell("hospital", "医院", "…", "读取中", ""));
    /* 关系 */
    parts.push(stateCell(st.relations, function (d, err, tone) {
      if (!d) return kpiCell("relations", "关系", "暂不可用", err || "", "risk");
      const profiles = Array.isArray(d.profiles) ? d.profiles : [];
      const edges = Array.isArray(d.edges) ? d.edges : [];
      return kpiCell("relations", "关系 · 人物", profiles.length + " 人",
        "关系边 " + edges.length + " 条", "");
    }) || kpiCell("relations", "关系", "…", "读取中", ""));
    /* 终端 · 宿主 */
    parts.push(stateCell(st.host, function (d, err, tone) {
      if (!d) return kpiCell("host", "终端 · 宿主", "暂不可用", err || "", "risk");
      const health = d.health || {};
      return kpiCell("host", "终端 · 宿主", health.status || "—",
        "身体状态 · 心相 " + String(d.dominant || "—").split("（")[0],
        health.sick ? "risk" : "ok");
    }) || kpiCell("host", "终端 · 宿主", "…", "读取中", ""));
    host.innerHTML = parts.join("");
    host.querySelectorAll("button[data-goto]").forEach(function (b) {
      b.addEventListener("click", function () { ctx.go(b.dataset.goto); });
    });
  }

  /* ---- 交叉互联卡 ---- */
  function sideHtml(k, value, sub, tone) {
    return '<div class="w-side"><div class="w-k">' + esc(k) + '</div>'
      + '<div class="w-v' + (tone ? " is-" + tone : "") + '">' + esc(value) + '</div>'
      + '<div class="w-s">' + esc(sub) + '</div></div>';
  }
  function failSide(k, c) { return sideHtml(k, "暂不可用", (c && c.err) || "读取失败", "risk"); }
  function pendingSide(k) { return sideHtml(k, "…", "读取中", ""); }
  function linkCard(title, tag, left, right, foot, buttons) {
    const sides = right
      ? '<div class="w-sides">' + left + '<div class="w-arrow" aria-hidden="true">→</div>' + right + '</div>'
      : '<div class="w-sides w-solo">' + left + '</div>';
    const btns = (buttons || []).map(function (b) {
      return '<button type="button" class="btn small" data-goto="' + b[0] + '">' + esc(b[1]) + '</button>';
    }).join("");
    return '<div class="w-link">'
      + '<div class="w-head"><span class="w-title">' + esc(title) + '</span><span class="w-tag">' + esc(tag) + '</span></div>'
      + sides
      + '<p class="w-foot">' + esc(foot) + '</p>'
      + (btns ? '<div class="w-goto">' + btns + '</div>' : "")
      + '</div>';
  }
  function paintLinks() {
    const host = document.getElementById("wdLinks");
    if (!host || !st) return;
    const out = [];
    /* ① 资金流 · 公司 → 银行 */
    let coSide, bkSide;
    if (st.company === undefined) coSide = pendingSide("公司侧");
    else if (!st.company.ok) coSide = failSide("公司侧", st.company);
    else {
      const live = (st.company.data || {}).live || {};
      coSide = sideHtml("公司侧 · 智慧幻方", money(live.operating_cash) + " 经营现金",
        "应收 " + money(live.receivable) + " · 负债 " + money(live.debt),
        Number(live.debt) > 0 ? "" : "ok");
    }
    if (st.bank === undefined) bkSide = pendingSide("银行侧");
    else if (!st.bank.ok) bkSide = failSide("银行侧", st.bank);
    else {
      const d = st.bank.data || {};
      bkSide = sideHtml("银行侧 · 账本", money(d.balance) + " 余额",
        "本月收 " + money(d.month_income) + " · 支 " + money(d.month_spent), "");
    }
    out.push(linkCard("资金流", "公司 → 银行", coSide, bkSide,
      "公司的回款与支出进银行流水——两侧数字同源，可在「银行」页逐笔核对。",
      [["company", "去公司"], ["bank", "去银行"]]));
    /* ② 健康 · 医院 → 财务 */
    let hpSide, fnSide;
    if (st.hospital === undefined) hpSide = pendingSide("医院侧");
    else if (!st.hospital.ok) hpSide = failSide("医院侧", st.hospital);
    else {
      const d = st.hospital.data || {};
      const live = d.live || {};
      const hosp = d.hospital || {};
      hpSide = sideHtml("医院侧 · " + (hosp.name || "健康档案"),
        live.visits_today != null ? live.visits_today + " 今日就诊" : "—",
        "候诊 " + (live.waiting != null ? live.waiting : "—") + " · 在院 " + (live.inpatient != null ? live.inpatient : "—"), "");
    }
    if (st.bank === undefined) fnSide = pendingSide("财务侧");
    else if (!st.bank.ok) fnSide = failSide("财务侧", st.bank);
    else {
      const d = st.bank.data || {};
      fnSide = sideHtml("财务侧 · 本月支出", money(d.month_spent),
        "医疗相关支出计入银行流水，分类见「银行」页", "");
    }
    out.push(linkCard("健康与财务", "医院 → 银行", hpSide, fnSide,
      "医院数据正本在医疗插件；医疗相关支出落在银行流水——账单与钱是同一个整体的两面。",
      [["hospital", "去医院"], ["bank", "去银行"]]));
    /* ③ 人物 · 关系 → 整体 */
    let rlBody;
    if (st.relations === undefined) rlBody = '<div class="w-body">读取中…</div>';
    else if (!st.relations.ok) rlBody = '<div class="w-body is-risk">暂不可用 · ' + esc(st.relations.err) + '</div>';
    else {
      const d = st.relations.data || {};
      const profiles = Array.isArray(d.profiles) ? d.profiles : [];
      const edges = Array.isArray(d.edges) ? d.edges : [];
      rlBody = '<div class="w-body"><b>' + profiles.length + '</b> 人 · <b>' + edges.length + '</b> 条关系边'
        + '<div class="w-s">人物是贯穿公司、健康、财务的节点——档案、关系阶段、群记忆都在关系页。</div></div>';
    }
    out.push(linkCard("人物网络", "关系 → 整体", rlBody, "",
      "关系页的人物档案连接其他各域：公司成员、关联人、资金往来对手方都从人物档案解析。",
      [["relations", "去关系"]]));
    /* ④ 系统 · 终端 → 整体 */
    let sysBody;
    if (st.host === undefined) sysBody = '<div class="w-body">读取中…</div>';
    else if (!st.host.ok) sysBody = '<div class="w-body is-risk">暂不可用 · ' + esc(st.host.err) + '</div>';
    else {
      const d = st.host.data || {};
      const health = d.health || {};
      const dp = d.data_plugin || {};
      sysBody = '<div class="w-body"><b>' + esc(health.status || "—") + '</b>'
        + (health.sick ? " · 需要休息" : " · 状态良好")
        + '<div class="w-s">数据插件 ' + esc(dp.name || "Astr_Amo_data") + " · "
        + (dp.connected ? "已连接" : "未连接") + (dp.synced ? " · 已同步" : "")
        + '。终端 · 宿主是这个整体的只读状态台。</div></div>';
    }
    out.push(linkCard("系统底座", "终端 → 整体", sysBody, "",
      "「终端 · 宿主」为整个世界供状态：身体、心相、日程、数据插件连接——只读查看，控制在宿主页。",
      [["host", "去终端 · 宿主"]]));
    host.innerHTML = out.join("");
    host.querySelectorAll("button[data-goto]").forEach(function (b) {
      b.addEventListener("click", function () { ctx.go(b.dataset.goto); });
    });
  }

  /* ---- 子模块直达 chips ---- */
  function paintJump() {
    const host = document.getElementById("wdJump");
    if (!host) return;
    host.innerHTML = VIEWS.slice(1).map(function (v) {
      return '<button type="button" class="w-chip" data-goto="' + v[0] + '">' + esc(v[1]) + ' →</button>';
    }).join("");
    host.querySelectorAll("button[data-goto]").forEach(function (b) {
      b.addEventListener("click", function () { ctx.go(b.dataset.goto); });
    });
  }

  /* ---- 页面构建 ---- */
  function build(host, ctxApi) {
    ctx = ctxApi;
    st = { company: undefined, bank: undefined, hospital: undefined, relations: undefined, host: undefined };
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"/><path d="M2 12h20"/><path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"/></svg></span>'
      + '<div class="ph-main"><h1>她的世界</h1>'
      + '<p class="ph-sub">公司 / 银行 / 医院 / 关系 / 终端·宿主 —— 一个整体：统一入口 · 交叉互联 · 统一视觉。'
      + '五个子页原样保留，用上方子导航切换。</p></div>'
      + '<div class="ph-side"><button class="btn" id="wdRefresh" type="button">刷新世界数据</button></div>'
      + '</div>'
      + '<div class="w-band">跨域 KPI · 点击进入子模块</div>'
      + '<div class="stat-grid" id="wdKpis"></div>'
      + '<div class="w-band">交叉互联 · 数据在一个整体里流动</div>'
      + '<div class="w-links" id="wdLinks"></div>'
      + '<div class="w-jump" id="wdJump"></div>'
      + '<p class="w-note">数据只读取证，任一域不可用只降级该域卡片，不影响其余；写操作仍在各子页执行。'
      + '公司/银行/医院跨插件直连，关系/终端走本插件接口。</p>';
    host.querySelector("#wdRefresh").addEventListener("click", function () { loadAll(true); });
    if (!subnavWired) {
      subnavWired = true;
      document.querySelectorAll("#worldSubnav button[data-wsub]").forEach(function (b) {
        b.addEventListener("click", function () { ctx.go(b.dataset.wsub); });
      });
    }
    /* 空闲预取五个子页资源（与导航预取同一注入函数，assets 去重） */
    const idle = window.requestIdleCallback || function (fn) { return setTimeout(fn, 400); };
    idle(function () {
      SUB_IDS.forEach(function (id) {
        try { ctx.api.prefetch(id); } catch (e) { /* 预取失败不影响 go() 按需加载 */ }
      });
    });
    loadAll(false);
  }

  window.AmoDashRegister({
    id: "world",
    mount: function (host, ctxApi) { build(host, ctxApi); },
    /* shell 在 mount 后紧跟一次 refresh()：走 3s 节流，避免首挂双拉；
       手动刷新按钮才用 force。 */
    refresh: function () { if (st) loadAll(false); },
  });
})();