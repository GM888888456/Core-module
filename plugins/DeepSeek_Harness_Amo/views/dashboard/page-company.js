/* ============================================================
   ⑥ 公司 · page-company.js（智慧幻方：公司 / Market 插件）
   跨插件接 /v1：callPlugin(MARKET, "company")（默认 action=report，
   回包 {ok, report, live}）、action=brief（今天要拍板的事）、
   action=approve|reject（批红）、/status（盘面）。
   呈现：stat 格（经营现金/应收/负债/净利/毛利率/在编）
   ＋待拍板 master-detail（文档流 ↔ 批红）＋合同/发票/项目/客户/事件。
   ============================================================ */
"use strict";
(function () {
  let st = null;

  function build(host, ctx) {
    st = {report: null, live: null, brief: null, selectedDoc: ""};
    const requestSeq = {company: 0, brief: 0};
    const MARKET = ctx.api.plugins.MARKET_PLUGIN;
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 21h18"/><path d="M5 21V7l7-4 7 4v14"/><path d="M9 9h1M9 13h1M9 17h1M14 9h1M14 13h1M14 17h1"/></svg></span>'
      + '<div class="ph-main"><h1>公司</h1><p class="ph-sub">智慧幻方科技集团 · 运营台（数据在「公司」插件，这里只读＋批红）</p></div>'
      + '<div class="ph-side"><button class="btn" id="mcRefresh" type="button">刷新</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid" id="mcStats">'
      + statCell("经营现金", "mcStatCash", "live.operating_cash（万元）")
      + statCell("应收", "mcStatReceivable", "可融资另算")
      + statCell("负债", "mcStatDebt", "含贷款")
      + statCell("月度净利", "mcStatProfit", "集团报表")
      + statCell("毛利率", "mcStatMargin", "净利/营收")
      + statCell("在编 / 在招", "mcStatHead", "人力")
      + '</div>'
      + '<div class="band-row" id="mcCashRow" hidden>'
      + '<div class="band-head"><span class="t">资金结构</span><span class="s" id="mcCashSub">—</span></div>'
      + '<div class="band" id="mcCashBand"></div>'
      + '<div class="band-legend" id="mcCashLegend"></div>'
      + '<div class="kvg" style="margin-top:10px" id="mcHealth"></div>'
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>今天要拍板</h3><span class="sect-sub" id="mcBriefLine">—</span>'
      + '<div class="sect-tools"><button class="btn" id="mcBrief" type="button">读取简报</button></div></div>'
      + '<div class="mc-docs" id="mcDocs"><div class="empty">点「读取简报」取今天待定的文档</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>合同 · 发票 · 回款</h3><span class="sect-sub" id="mcOpsSub">—</span></div>'
      + '<div class="mc-ops" id="mcOps"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>客户 · 项目 · 事件</h3><span class="sect-sub" id="mcMiscSub">—</span></div>'
      + '<div class="mc-misc" id="mcMisc"><div class="empty loading-dots">读取中</div></div>'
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

    /* ---- 主数据：/company（report + live） ---- */
    async function loadCompany() {
      const requestId = ++requestSeq.company;
      const opsBox = host.querySelector("#mcOps");
      const miscBox = host.querySelector("#mcMisc");
      opsBox.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MARKET, "company", {});
        if (requestId !== requestSeq.company) return;
        const data = (res && res.data) || res || {};
        const report = data.report || {};
        const live = data.live || {};
        st.report = report;
        st.live = live;
        setStat("mcStatCash", live.operating_cash != null ? ctx.api.money(live.operating_cash) : "—", "accent");
        setStat("mcStatReceivable", live.receivable != null ? ctx.api.money(live.receivable) : "—");
        setStat("mcStatDebt", live.debt != null ? ctx.api.money(live.debt) : "—", Number(live.debt) > 0 ? "risk" : "");
        setStat("mcStatProfit", report.net_profit != null ? ctx.api.money(report.net_profit) : "—",
          Number(report.net_profit) >= 0 ? "ok" : "risk");
        setStat("mcStatMargin", report.margin != null ? report.margin + "%" : "—");
        setStat("mcStatHead", (report.headcount != null ? report.headcount : "—")
          + (report.vacancy ? " / 缺" + report.vacancy : ""));
        renderCashStructure();
        renderOps();
        renderMisc();
      } catch (error) {
        if (requestId !== requestSeq.company) return;
        opsBox.innerHTML = '<div class="empty">公司数据读取失败：' + ctx.api.esc(error.message || error)
          + '<br/><span class="sub">确认「智慧幻方：公司」插件已启用</span></div>';
        miscBox.innerHTML = "";
        setStat("mcStatCash", "—");
      }
    }

    /* ---- 资金结构带＋衍生健康度（比例带一眼可读，派生值给判断） ---- */
    function renderCashStructure() {
      const row = host.querySelector("#mcCashRow");
      if (!row) return;
      const live = st.live || {};
      const cash = Number(live.operating_cash);
      const receivable = Number(live.receivable);
      const debt = Number(live.debt);
      const has = [cash, receivable, debt].some(Number.isFinite);
      row.hidden = !has;
      if (!has) return;
      const parts = [
        ["经营现金", Number.isFinite(cash) ? cash : 0, "t-accent"],
        ["应收", Number.isFinite(receivable) ? receivable : 0, "t-info"],
        ["负债", Number.isFinite(debt) ? debt : 0, "t-risk"],
      ];
      const total = parts.reduce((sum, p) => sum + Math.max(0, p[1]), 0) || 1;
      host.querySelector("#mcCashBand").innerHTML = parts
        .map(p => '<i class="' + p[2] + '" style="width:' + Math.round(Math.max(0, p[1]) / total * 100) + '%"></i>')
        .join("");
      host.querySelector("#mcCashLegend").innerHTML = parts
        .map(p => '<span><b style="background:var(--' + p[2] + ')"></b>'
          + p[0] + " " + ctx.api.money(Math.max(0, p[1])) + " 万</span>")
        .join("");
      host.querySelector("#mcCashSub").textContent = "单位：万元 · 占比按三者合计";
      const ratio = (a, b) => (Number.isFinite(a) && Number.isFinite(b) && b > 0) ? (a / b).toFixed(2) : "—";
      const net = (Number.isFinite(cash) ? cash : 0) - (Number.isFinite(debt) ? debt : 0);
      const cells = [
        ["净现金头寸", (Number.isFinite(cash) || Number.isFinite(debt) ? ctx.api.money(net) : "—") + " 万",
          net >= 0 ? "ok" : "risk"],
        ["应收 / 现金", ratio(receivable, cash), ""],
        ["负债 / 现金", ratio(debt, cash), Number(debt) > Number(cash) && Number.isFinite(cash) ? "risk" : ""],
      ];
      host.querySelector("#mcHealth").innerHTML = cells
        .map(([k, v, tone]) => '<div><span class="k">' + ctx.api.esc(k) + '</span>'
          + '<span class="v"' + (tone ? ' style="color:var(--t-' + tone + ')"' : "") + '>' + ctx.api.esc(v) + '</span></div>')
        .join("");
    }

    function renderOps() {
      const box = host.querySelector("#mcOps");
      const live = st.live || {};
      const sub = host.querySelector("#mcOpsSub");
      const contracts = live.contracts || [];
      const invoices = live.invoices || [];
      const projects = live.projects || [];
      sub.textContent = "合同 " + contracts.length + " · 发票 " + invoices.length + " · 项目 " + projects.length
        + (live.payroll_period ? " · 最近发薪 " + live.payroll_period : "");
      box.textContent = "";
      if (!contracts.length && !invoices.length && !projects.length) {
        box.innerHTML = '<div class="empty">还没有合同/发票/项目</div>';
        return;
      }
      /* 合同金额 Top 6：横向条排名，金额一眼可比 */
      const ranked = contracts
        .filter(c => Number.isFinite(Number(c.amount)))
        .sort((a, b) => Number(b.amount) - Number(a.amount))
        .slice(0, 6);
      if (ranked.length) {
        const max = Number(ranked[0].amount) || 1;
        const bars = ranked.map((c) => {
          const amount = Number(c.amount);
          const paid = Number(c.received);
          const tone = Number.isFinite(paid) && paid >= amount ? "ok"
            : Number.isFinite(paid) && paid > 0 ? "" : "warn";
          return '<div class="mini-bar"><span class="k" title="' + ctx.api.esc(c.customer || c.client || c.id || "") + '">'
            + ctx.api.esc(c.customer || c.client || c.id || "合同") + '</span>'
            + '<span class="track"><i class="' + tone + '" style="width:' + Math.round(amount / max * 100) + '%"></i></span>'
            + '<span class="v">' + ctx.api.money(amount) + " 万"
            + (Number.isFinite(paid) ? " · 已收 " + ctx.api.money(paid) : "") + '</span></div>';
        }).join("");
        box.innerHTML = '<div class="mc-table-wrap"><h4>合同金额 Top ' + ranked.length + '（万元）</h4>'
          + '<div class="mini-bars">' + bars + '</div></div>' + box.innerHTML;
      }
      const table = (title, rows, cols) => {
        if (!rows.length) return "";
        const head = "<tr>" + cols.map(c => "<th>" + ctx.api.esc(c[0]) + "</th>").join("") + "</tr>";
        const body = rows.slice(-12).reverse().map(row =>
          "<tr>" + cols.map(c => "<td>" + ctx.api.esc(c[1](row)) + "</td>").join("") + "</tr>").join("");
        return '<div class="mc-table-wrap"><h4>' + ctx.api.esc(title) + '</h4>'
          + '<table class="mc-table">' + head + body + '</table></div>';
      };
      box.innerHTML =
        table("合同", contracts, [
          ["编号", r => r.id || ""], ["客户", r => r.customer || r.client || ""],
          ["金额(万)", r => ctx.api.money(r.amount)], ["已收", r => ctx.api.money(r.received)],
          ["状态", r => r.status || ""],
        ])
        + table("发票", invoices, [
          ["编号", r => r.id || ""], ["合同", r => r.contract || ""],
          ["金额(万)", r => ctx.api.money(r.amount)], ["状态", r => r.status || ""],
        ])
        + table("项目", projects, [
          ["编号", r => r.id || ""], ["名称", r => r.name || r.title || ""],
          ["部门", r => r.dept || ""], ["金额(万)", r => ctx.api.money(r.amount)],
          ["状态", r => r.status || ""],
        ]);
    }

    function renderMisc() {
      const box = host.querySelector("#mcMisc");
      const live = st.live || {};
      const sub = host.querySelector("#mcMiscSub");
      const customers = live.customers_live || [];
      const events = live.events || [];
      sub.textContent = "客户 " + (live.customers != null ? live.customers : customers.length) + " · 事件 " + events.length;
      box.textContent = "";
      const custHtml = customers.length
        ? '<div class="mc-table-wrap"><h4>最近客户</h4><table class="mc-table"><tr><th>名称</th><th>类型</th><th>状态</th></tr>'
          + customers.slice(-10).reverse().map(c => "<tr><td>" + ctx.api.esc(c.name || c.id || "")
            + "</td><td>" + ctx.api.esc(c.kind || c.type || "") + "</td><td>" + ctx.api.esc(c.status || "") + "</td></tr>").join("")
          + "</table></div>"
        : '<div class="empty">还没有客户</div>';
      const eventsHtml = events.length
        ? '<div class="mc-table-wrap"><h4>最近事件</h4><div class="row-list">'
          + events.slice(-12).reverse().map(e => '<div class="row-line"><span class="grow clip">'
            + ctx.api.esc(typeof e === "string" ? e : (e.text || e.msg || JSON.stringify(e))) + '</span></div>').join("")
          + "</div></div>"
        : "";
      box.innerHTML = custHtml + eventsHtml;
    }

    /* ---- 简报 + 批红 ---- */
    async function loadBrief() {
      const requestId = ++requestSeq.brief;
      const box = host.querySelector("#mcDocs");
      const line = host.querySelector("#mcBriefLine");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MARKET, "company", {action: "brief"});
        if (requestId !== requestSeq.brief) return;
        const data = (res && res.data) || res || {};
        const brief = data.brief || {};
        st.brief = brief;
        line.textContent = brief.line || "—";
        const docs = Array.isArray(brief.docs) ? brief.docs : [];
        const gaps = Array.isArray(brief.gaps) ? brief.gaps : [];
        box.textContent = "";
        if (!docs.length && !gaps.length) {
          box.innerHTML = '<div class="empty">今天没有要拍板的事</div>';
          return;
        }
        docs.forEach((doc) => {
          const row = document.createElement("div");
          row.className = "row-line mc-doc";
          const amount = Number(doc.amount || 0);
          row.innerHTML = '<div class="grow" style="min-width:0">'
            + '<div class="clip" style="font-weight:600">' + ctx.api.esc(doc.title || doc.id || "文档") + '</div>'
            + '<div class="sub clip">' + ctx.api.esc([doc.dept, doc.kind, amount ? amount + " 万" : ""].filter(Boolean).join(" · ")) + '</div></div>';
          const acts = document.createElement("div");
          acts.className = "btn-row";
          [["批准", "approve", "primary"], ["驳回", "reject", "danger"]].forEach(([label, action, tone]) => {
            const btn = document.createElement("button");
            btn.className = "btn small " + tone;
            btn.type = "button";
            btn.textContent = label;
            btn.addEventListener("click", async () => {
              const ok = await ctx.confirm({
                title: label + "「" + (doc.title || doc.id) + "」",
                body: amount ? "涉及金额 " + amount + " 万。" : "",
                accept: label, danger: action === "reject",
              });
              if (!ok) return;
              btn.disabled = true;
              try {
                const r = await ctx.api.callPlugin(MARKET, "company", {action, target: String(doc.id || doc.title || "")});
                const payload = (r && r.data) || r || {};
                if (payload && payload.ok === false) throw new Error(payload.msg || "操作失败");
                ctx.toast("已" + label);
                await loadBrief();
                await loadCompany();
              } catch (error) {
                ctx.toast(error.message || "操作失败", true);
              } finally {
                btn.disabled = false;
              }
            });
            acts.appendChild(btn);
          });
          row.appendChild(acts);
          box.appendChild(row);
        });
        if (gaps.length) {
          const gapBox = document.createElement("div");
          gapBox.className = "sub";
          gapBox.style.marginTop = "8px";
          gapBox.textContent = "岗位缺口：" + gaps.slice(0, 6).map(g =>
            (g.dept || "") + "·" + (g.post || "") + (g.why ? "（" + g.why + "）" : "")).join("；");
          box.appendChild(gapBox);
        }
      } catch (error) {
        if (requestId !== requestSeq.brief) return;
        box.innerHTML = '<div class="empty">简报读取失败：' + ctx.api.esc(error.message || error) + '</div>';
        line.textContent = "—";
      }
    }

    host.querySelector("#mcRefresh").addEventListener("click", () => {
      loadCompany();
      loadBrief();
    });
    host.querySelector("#mcBrief").addEventListener("click", loadBrief);

    loadCompany();
  }

  window.AmoDashRegister({id: "company", mount: build});
})();