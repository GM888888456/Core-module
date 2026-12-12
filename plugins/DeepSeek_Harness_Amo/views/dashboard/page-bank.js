/* ============================================================
   ⑦ 银行 · page-bank.js（智慧幻方：银行 / Finance 插件）
   跨插件接 /v1：callPlugin(FINANCE, "status")（账本快照）、
   "history"（流水）、"bank"（总览/对公/对私/利率/信贷 sections＋live）、
   "bank" action=credit（信贷试算）；资产全款/按揭开关走终端
   /owned（同一本账本）。
   呈现：stat 格（余额/储蓄/本月收支/储蓄率）＋master-detail
   （section 列表 ↔ 明细表）＋流水（分批渲染）＋信贷试算表单。
   ============================================================ */
"use strict";
(function () {
  const BATCH = 30;

  let st = null;

  function build(host, ctx) {
    st = {sections: [], items: {}, active: "", history: [], shown: 0, status: null,
      histQ: "", histDir: "", histView: []};
    const FINANCE = ctx.api.plugins.FINANCE_PLUGIN;
    const requestSeq = {status: 0, assets: 0, bank: 0, history: 0, credit: 0};
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M21 12V7H5a2 2 0 0 1 0-4h14v4"/><path d="M3 5v14a2 2 0 0 0 2 2h16v-5"/><path d="M18 12a2 2 0 0 0 0 4h4v-4z"/></svg></span>'
      + '<div class="ph-main"><h1>银行</h1><p class="ph-sub">账户 · 交易 · 信贷（数据在「银行」插件账本，这里只读＋试算）</p></div>'
      + '<div class="ph-side"><button class="btn" id="mbRefresh" type="button">刷新</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid" id="mbStats">'
      + statCell("余额", "mbStatBalance", "账本 balance")
      + statCell("储蓄", "mbStatSavings", "含利息规划")
      + statCell("本月支出", "mbStatSpent", "month_spent")
      + statCell("本月进账", "mbStatIncome", "month_income")
      + statCell("储蓄率", "mbStatRate", "savings_rate")
      + statCell("欠她的", "mbStatOwed", "owed_to_user")
      + '</div>'
      + '<div class="band-row" id="mbFlowRow" hidden>'
      + '<div class="band-head"><span class="t">本月收支结构</span><span class="s" id="mbFlowSub">—</span></div>'
      + '<div class="band" id="mbFlowBand"></div>'
      + '<div class="band-legend" id="mbFlowLegend"></div>'
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>资产</h3><span class="sect-sub">全款/按揭记在同一本账本（终端 /owned）</span></div>'
      + '<div class="row-list" id="mbAssets"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>账本分区</h3><span class="sect-sub" id="mbSectionSub">—</span></div>'
      + '<div class="mb-master-detail">'
      + '<div class="mb-sections" id="mbSections"><div class="empty loading-dots">读取中</div></div>'
      + '<div class="mb-detail" id="mbDetail"><div class="empty">点左侧分区看明细</div></div>'
      + '</div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>交易流水</h3><span class="sect-sub" id="mbHistorySub">最近 100 笔</span>'
      + '<div class="sect-tools"><button class="btn" id="mbHistory" type="button">读取流水</button></div></div>'
      + '<div class="toolbar" aria-label="流水筛选">'
      + '<div class="form-field" style="flex:1;min-width:160px"><label for="mbHistQ" class="fl-label">筛选流水</label>'
      + '<input class="input" id="mbHistQ" type="search" placeholder="时间 / 事由 / 对方，即时过滤"/></div>'
      + '<span class="btn-row inline" id="mbHistDir"></span>'
      + '<span class="sub" id="mbHistCount"></span>'
      + '</div>'
      + '<div class="row-list" id="mbHistoryList"><div class="empty">点「读取流水」</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>信贷试算</h3><span class="sect-sub">审批小模型：给结论，不吹（不真放款）</span></div>'
      + '<div class="form-row">'
      + '<div class="form-field"><label for="mbCreditAmount">金额（万元）</label><input class="input" id="mbCreditAmount" type="number" value="500" min="0"/></div>'
      + '<div class="form-field"><label for="mbCreditMonths">期数（月）</label><input class="input" id="mbCreditMonths" type="number" value="12" min="3" max="360"/></div>'
      + '<div class="form-field"><label for="mbCreditKind">品种</label><select class="select" id="mbCreditKind">'
      + '<option>流动资金贷款</option><option>固定资产贷款</option><option>银行承兑汇票</option>'
      + '</select></div>'
      + '<div class="form-field"><label for="mbCreditDebt">负债率 %</label><input class="input" id="mbCreditDebt" type="number" value="52"/></div>'
      + '<div class="form-field"><label for="mbCreditCover">抵押覆盖倍数</label><input class="input" id="mbCreditCover" type="number" step="0.1" value="1.2"/></div>'
      + '</div>'
      + '<div class="btn-row" style="margin-top:10px"><button class="btn primary" id="mbCreditGo" type="button">试算</button></div>'
      + '<div id="mbCreditResult" style="margin-top:10px"></div>'
      + '</section>'
      + '</div>';

    function statCell(label, id, sub) {
      return '<div class="stat"><div class="label">' + label + '</div>'
        + '<div class="value" id="' + id + '">—</div><div class="sub">' + sub + '</div></div>';
    }
    function setStat(id, value, tone) {
      const el = host.querySelector("#" + id);
      if (!el) return;
      el.textContent = value;
      el.className = "value" + (tone ? " is-" + tone : "");
    }

    /* ---- 账本快照 ---- */
    async function loadStatus() {
      const requestId = ++requestSeq.status;
      try {
        const res = await ctx.api.callPlugin(FINANCE, "status");
        if (requestId !== requestSeq.status) return;
        const data = (res && res.data) || res || {};
        st.status = data;
        setStat("mbStatBalance", data.balance != null ? ctx.api.money(data.balance) : "—", "accent");
        setStat("mbStatSavings", data.savings != null ? ctx.api.money(data.savings) : "—");
        setStat("mbStatSpent", data.month_spent != null ? ctx.api.money(data.month_spent) : "—", "risk");
        setStat("mbStatIncome", data.month_income != null ? ctx.api.money(data.month_income) : "—", "ok");
        const rate = Number(data.savings_rate);
        setStat("mbStatRate", Number.isFinite(rate) ? (rate <= 1 ? (rate * 100).toFixed(1) + "%" : rate.toFixed(1) + "%") : "—");
        setStat("mbStatOwed", data.owed_to_user != null ? ctx.api.money(data.owed_to_user) : "—");
        renderFlowBand();
      } catch (error) {
        if (requestId !== requestSeq.status) return;
        setStat("mbStatBalance", "读取失败");
      }
    }

    /* ---- 本月收支结构带：进账/支出占比＋净额 ---- */
    function renderFlowBand() {
      const row = host.querySelector("#mbFlowRow");
      if (!row) return;
      const data = st.status || {};
      const income = Number(data.month_income);
      const spent = Number(data.month_spent);
      const has = Number.isFinite(income) || Number.isFinite(spent);
      row.hidden = !has;
      if (!has) return;
      const inc = Math.max(0, Number.isFinite(income) ? income : 0);
      const spd = Math.max(0, Number.isFinite(spent) ? spent : 0);
      const total = inc + spd || 1;
      host.querySelector("#mbFlowBand").innerHTML = ""
        + '<i class="t-ok" style="width:' + Math.round(inc / total * 100) + '%"></i>'
        + '<i class="t-risk" style="width:' + Math.round(spd / total * 100) + '%"></i>';
      const net = inc - spd;
      host.querySelector("#mbFlowLegend").innerHTML = ""
        + '<span><b style="background:var(--t-ok)"></b>进账 ' + ctx.api.money(inc) + '</span>'
        + '<span><b style="background:var(--t-risk)"></b>支出 ' + ctx.api.money(spd) + '</span>'
        + '<span>净额 <span style="color:var(--t-' + (net >= 0 ? "ok" : "risk") + ');font-weight:650">'
        + (net >= 0 ? "+" : "-") + ctx.api.money(Math.abs(net)) + '</span></span>';
      host.querySelector("#mbFlowSub").textContent = "本月 · 占比按收支合计";
    }

    /* ---- 资产（终端 /owned：车/房全款开关） ---- */
    async function loadAssets() {
      const requestId = ++requestSeq.assets;
      const box = host.querySelector("#mbAssets");
      try {
        const res = await ctx.api.call("owned");
        if (requestId !== requestSeq.assets) return;
        const data = (res && res.data) || res || {};
        const row = (label, on, key, desc) => {
          const el = document.createElement("div");
          el.className = "row-line";
          el.innerHTML = '<span class="grow">' + ctx.api.esc(label)
            + (desc ? ' <span class="sub">' + ctx.api.esc(desc) + '</span>' : "") + '</span>';
          const toggle = document.createElement("div");
          toggle.className = "btn-row";
          [["on", "全款"], ["off", "按揭"]].forEach(([value, text]) => {
            const btn = document.createElement("button");
            btn.type = "button";
            btn.className = "btn small" + ((value === "on") === Boolean(on) ? " primary" : "");
            btn.textContent = text;
            btn.addEventListener("click", async () => {
              try {
                await ctx.api.call("owned", {[key]: value === "on" ? "1" : "0"});
                ctx.toast(label + "已记为" + text);
                loadAssets();
              } catch (error) {
                ctx.toast(error.message || "保存失败", true);
              }
            });
            toggle.appendChild(btn);
          });
          el.appendChild(toggle);
          return el;
        };
        box.textContent = "";
        box.appendChild(row("车子", data.car, "car", data.persona_car || ""));
        box.appendChild(row("房子", data.house, "house", data.persona_house || ""));
      } catch (error) {
        if (requestId !== requestSeq.assets) return;
        box.innerHTML = '<div class="empty">资产读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    /* ---- 分区 master-detail ---- */
    async function loadBank() {
      const requestId = ++requestSeq.bank;
      const box = host.querySelector("#mbSections");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(FINANCE, "bank");
        if (requestId !== requestSeq.bank) return;
        const data = (res && res.data) || res || {};
        st.sections = Array.isArray(data.sections) ? data.sections : [];
        st.items = data.items || {};
        host.querySelector("#mbSectionSub").textContent = st.sections.length + " 个分区"
          + (data.live ? " · 实时银行层已连" : "");
        box.textContent = "";
        if (!st.sections.length) {
          box.innerHTML = '<div class="empty">银行数据层没加载上</div>';
          return;
        }
        st.sections.forEach((section) => {
          const btn = document.createElement("button");
          btn.type = "button";
          btn.className = "mb-section" + (st.active === section.id ? " active" : "");
          btn.innerHTML = '<span class="grow clip">' + ctx.api.esc(section.title || section.id) + '</span>'
            + '<span class="badge">' + (section.count != null ? section.count : (st.items[section.id] || []).length) + '</span>';
          btn.addEventListener("click", () => {
            st.active = section.id;
            loadBank._select();
            renderDetail(section.id);
          });
          box.appendChild(btn);
        });
        loadBank._select = () => {
          box.querySelectorAll(".mb-section").forEach((node, index) => {
            node.classList.toggle("active", st.sections[index] && node === box.children[st.sections.indexOf(st.sections.find(s => s.id === st.active))]);
          });
        };
        if (!st.active && st.sections.length) {
          st.active = st.sections[0].id;
          box.children[0].classList.add("active");
          renderDetail(st.active);
        } else if (st.active) {
          renderDetail(st.active);
        }
      } catch (error) {
        if (requestId !== requestSeq.bank) return;
        box.innerHTML = '<div class="empty">银行分区读取失败：' + ctx.api.esc(error.message || error)
          + '<br/><span class="sub">确认「智慧幻方：银行」插件已启用</span></div>';
      }
    }

    function renderDetail(sectionId) {
      const box = host.querySelector("#mbDetail");
      const rows = st.items[sectionId] || [];
      const section = st.sections.find(s => s.id === sectionId) || {};
      box.textContent = "";
      const head = document.createElement("div");
      head.className = "sect-head";
      head.innerHTML = "<h3>" + ctx.api.esc(section.title || sectionId) + "</h3>"
        + '<span class="sect-sub">' + rows.length + " 项</span>";
      box.appendChild(head);
      if (!rows.length) {
        box.innerHTML += '<div class="empty">这个分区没有明细</div>';
        return;
      }
      const wrap = document.createElement("div");
      wrap.className = "mc-table-wrap";
      wrap.innerHTML = '<table class="mc-table"><tr><th>名称</th><th>数值</th><th>备注</th></tr>'
        + rows.map(row => "<tr><td>" + ctx.api.esc(row.name || "")
          + "</td><td>" + ctx.api.esc((row.price != null ? row.price : "") + (row.unit || ""))
          + "</td><td>" + ctx.api.esc(row.note || "") + "</td></tr>").join("")
        + "</table>";
      box.appendChild(wrap);
    }

    /* ---- 流水（分批渲染，IntersectionObserver 哨兵） ---- */
    let historyObserver = null;
    async function loadHistory() {
      const requestId = ++requestSeq.history;
      const box = host.querySelector("#mbHistoryList");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(FINANCE, "history");
        if (requestId !== requestSeq.history) return;
        const data = (res && res.data) || res || {};
        st.history = Array.isArray(data.items) ? data.items : [];
        host.querySelector("#mbHistorySub").textContent = "共 " + st.history.length + " 笔（倒序）";
        applyHistFilter();
      } catch (error) {
        if (requestId !== requestSeq.history) return;
        box.innerHTML = '<div class="empty">流水读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }
    const isIncome = item => ["income", "interest", "salary"].includes(String(item.kind || ""))
      || String(item.reason || "").includes("收入") || String(item.reason || "").includes("工资");
    /* 筛选（关键词×方向）→ 重置分批窗口 → 重渲染；计数实时更新 */
    function applyHistFilter() {
      const term = st.histQ.trim().toLowerCase();
      st.histView = st.history.filter((item) => {
        if (st.histDir === "in" && !isIncome(item)) return false;
        if (st.histDir === "out" && isIncome(item)) return false;
        if (term && ![item.time, item.reason, item.payee, item.kind]
            .filter(Boolean).join(" ").toLowerCase().includes(term)) return false;
        return true;
      });
      st.shown = 0;
      const box = host.querySelector("#mbHistoryList");
      if (historyObserver) { historyObserver.disconnect(); historyObserver = null; }
      box.textContent = "";
      host.querySelector("#mbHistCount").textContent = st.history.length
        ? st.histView.length + " / " + st.history.length + " 笔" : "";
      renderHistDirChips();
      if (!st.histView.length) {
        box.innerHTML = '<div class="empty">' + (st.history.length ? "没有匹配的流水，调整筛选条件" : "还没有流水") + '</div>';
        return;
      }
      fillHistory();
      ensureHistoryObserver();
    }
    function renderHistDirChips() {
      const box = host.querySelector("#mbHistDir");
      if (!box) return;
      const ins = st.history.filter(isIncome).length;
      const entries = [["", "全部", st.history.length], ["in", "进账", ins], ["out", "支出", st.history.length - ins]];
      box.textContent = "";
      entries.forEach(([value, label, count]) => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "chip" + (st.histDir === value ? " on" : "");
        chip.setAttribute("aria-pressed", st.histDir === value ? "true" : "false");
        chip.innerHTML = label + ' <span class="n">' + count + '</span>';
        chip.addEventListener("click", () => { st.histDir = value; applyHistFilter(); });
        box.appendChild(chip);
      });
    }
    function fillHistory() {
      const box = host.querySelector("#mbHistoryList");
      const sentinel = box.querySelector(".mb-sentinel");
      const next = st.histView.slice(st.shown, st.shown + BATCH).reverse();
      next.forEach((item) => {
        const amount = Number(item.amount || 0);
        const income = isIncome(item);
        const row = document.createElement("div");
        row.className = "row-line";
        row.innerHTML = '<span class="badge ' + (income ? "ok" : "") + '">' + (income ? "进账" : "支出") + '</span>'
          + '<span class="grow clip">' + ctx.api.esc([item.time, item.reason, item.payee].filter(Boolean).join(" · ")) + '</span>'
          + '<span class="mb-amount ' + (income ? "in" : "out") + '">' + (income ? "+" : "-")
          + Math.abs(amount).toFixed(2) + '</span>';
        if (sentinel) box.insertBefore(row, sentinel);
        else box.appendChild(row);
      });
      st.shown += next.length;
      if (st.shown >= st.histView.length) {
        if (sentinel) sentinel.remove();
        if (historyObserver) { historyObserver.disconnect(); historyObserver = null; }
      }
    }
    function ensureHistoryObserver() {
      if (historyObserver || typeof IntersectionObserver !== "function") return;
      const box = host.querySelector("#mbHistoryList");
      const sentinel = document.createElement("div");
      sentinel.className = "mb-sentinel sub";
      sentinel.textContent = "下拉加载更多";
      box.appendChild(sentinel);
      historyObserver = new IntersectionObserver((entries) => {
        if (entries.some(entry => entry.isIntersecting)) fillHistory();
      }, {rootMargin: "240px 0px"});
      historyObserver.observe(sentinel);
    }

    /* ---- 信贷试算 ---- */
    host.querySelector("#mbCreditGo").addEventListener("click", async () => {
      const requestId = ++requestSeq.credit;
      const box = host.querySelector("#mbCreditResult");
      box.innerHTML = '<div class="empty loading-dots">试算中</div>';
      try {
        const res = await ctx.api.callPlugin(FINANCE, "bank", {
          action: "credit",
          amount: Number(host.querySelector("#mbCreditAmount").value || 0),
          months: Number(host.querySelector("#mbCreditMonths").value || 12),
          kind: host.querySelector("#mbCreditKind").value,
          debt: Number(host.querySelector("#mbCreditDebt").value || 52),
          collateral: Number(host.querySelector("#mbCreditCover").value || 1.2),
        });
        if (requestId !== requestSeq.credit) return;
        const data = (res && res.data) || res || {};
        const plan = data.plan || {};
        const kvRow = (k, v) => '<div class="row-line"><span class="grow sub">' + ctx.api.esc(k)
          + '</span><span style="font-variant-numeric:tabular-nums">' + ctx.api.esc(v) + '</span></div>';
        box.innerHTML = '<div class="mb-credit-card">'
          + '<div class="mb-credit-verdict ' + (data.ok ? "ok" : "risk") + '">'
          + ctx.api.esc(data.verdict || (data.ok ? "可以批" : "批不了")) + '</div>'
          + (data.reason ? '<div class="sub">' + ctx.api.esc(data.reason) + '</div>' : "")
          + '<div class="row-list" style="margin-top:8px">'
          + kvRow("金额", ctx.api.money(data.amount != null ? data.amount : 0) + " 万")
          + (plan.monthly != null ? kvRow("月供", ctx.api.money(plan.monthly) + " 万") : "")
          + (plan.interest != null ? kvRow("总利息", ctx.api.money(plan.interest) + " 万") : "")
          + (plan.total != null ? kvRow("总还款", ctx.api.money(plan.total) + " 万") : "")
          + (Array.isArray(data.reasons) && data.reasons.length ? kvRow("理由", data.reasons.join("；")) : "")
          + (Array.isArray(data.conditions) && data.conditions.length ? kvRow("条件", data.conditions.join("；")) : "")
          + '</div></div>';
      } catch (error) {
        if (requestId !== requestSeq.credit) return;
        box.innerHTML = '<div class="empty">试算失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    });

    host.querySelector("#mbRefresh").addEventListener("click", () => {
      loadStatus();
      loadAssets();
      loadBank();
    });
    host.querySelector("#mbHistory").addEventListener("click", loadHistory);
    host.querySelector("#mbHistQ").addEventListener("input", (e) => {
      st.histQ = e.target.value;
      applyHistFilter();
    });

    loadStatus();
    loadAssets();
    loadBank();
  }

  window.AmoDashRegister({id: "bank", mount: build});
})();