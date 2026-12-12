/* ============================================================
   ⑧ 医院 · page-hospital.js（智慧幻方：医疗 / Medical 插件）
   跨插件接 /v1：callPlugin(MEDICAL, "hospital")（总览 sections＋live：
   今日就诊/等候/住院/床位/事件）、"history"（就诊史）、"health"
   （链路探针）、"medicines"（药价表）、"period"（生理期）；
   动作 checkin/consult/finish/admit/discharge 同接口 action 参数。
   呈现：stat 格（就诊/等候/住院/床位）＋master-detail（科室/检查/
   病房/医保 ↔ 明细表）＋就诊流程（挂号→就诊→结清/住院→出院）
   ＋健康档案（就诊史＋药价＋生理期）。
   ============================================================ */
"use strict";
(function () {
  let st = null;

  function build(host, ctx) {
    st = {sections: [], items: {}, active: "", live: null};
    const requestSeq = {hospital: 0, archive: 0};
    const MEDICAL = ctx.api.plugins.MEDICAL_PLUGIN;
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M11 2a2 2 0 0 0-2 2v5H4a2 2 0 0 0-2 2v2a2 2 0 0 0 2 2h5v5a2 2 0 0 0 2 2h2a2 2 0 0 0 2-2v-5h5a2 2 0 0 0 2-2v-2a2 2 0 0 0-2-2h-5V4a2 2 0 0 0-2-2z"/></svg></span>'
      + '<div class="ph-main"><h1>医院</h1><p class="ph-sub">健康档案 · 就诊（数据在「医疗」插件，这里只读＋走就诊流程）</p></div>'
      + '<div class="ph-side"><button class="btn" id="mhRefresh" type="button">刷新</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid">'
      + statCell("今日就诊", "mhStatVisits", "visits_today")
      + statCell("等候中", "mhStatWaiting", "挂号队列")
      + statCell("住院中", "mhStatInpatient", "inpatient")
      + statCell("可用床位", "mhStatBeds", "beds_available/total")
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>就诊流程</h3><span class="sect-sub">挂号 → 就诊 → 结清；住院 → 出院（动作都走 /hospital）</span></div>'
      + '<div class="mh-flow" id="mhFlow"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>医院目录</h3><span class="sect-sub" id="mhSectionSub">—</span></div>'
      + '<div class="mb-master-detail">'
      + '<div class="mb-sections" id="mhSections"><div class="empty loading-dots">读取中</div></div>'
      + '<div class="mb-detail" id="mhDetail"><div class="empty">点左侧分区看明细</div></div>'
      + '</div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>健康档案</h3><span class="sect-sub">就诊史 · 药价 · 生理期</span>'
      + '<div class="sect-tools">'
      + '<button class="btn" id="mhHistory" type="button">就诊史</button>'
      + '<button class="btn" id="mhMedicines" type="button">药价表</button>'
      + '<button class="btn" id="mhPeriod" type="button">生理期</button>'
      + '</div></div>'
      + '<div id="mhArchive"><div class="empty">点上面的按钮取健康档案数据</div></div>'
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

    /* ---- 总览 + live ---- */
    async function loadHospital() {
      const requestId = ++requestSeq.hospital;
      const sectionsBox = host.querySelector("#mhSections");
      sectionsBox.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MEDICAL, "hospital");
        if (requestId !== requestSeq.hospital) return;
        const data = (res && res.data) || res || {};
        st.sections = Array.isArray(data.sections) ? data.sections : [];
        st.items = data.items || {};
        st.live = data.live || null;
        const hospital = data.hospital || {};
        host.querySelector("#mhSectionSub").textContent =
          (hospital.name || "医院") + " · " + (hospital.level || "")
          + (st.live ? " · 实时层已连" : "");
        if (st.live) {
          setStat("mhStatVisits", String(st.live.visits_today != null ? st.live.visits_today : "—"));
          setStat("mhStatWaiting", String(st.live.waiting != null ? st.live.waiting : "—"),
            Number(st.live.waiting) > 3 ? "risk" : "");
          setStat("mhStatInpatient", String(st.live.inpatient != null ? st.live.inpatient : "—"));
          setStat("mhStatBeds", (st.live.beds_available != null ? st.live.beds_available : "—")
            + (st.live.beds_total != null ? "/" + st.live.beds_total : ""));
        }
        renderSections();
        renderFlow();
      } catch (error) {
        if (requestId !== requestSeq.hospital) return;
        sectionsBox.innerHTML = '<div class="empty">医院数据读取失败：' + ctx.api.esc(error.message || error)
          + '<br/><span class="sub">确认「智慧幻方：医疗」插件已启用</span></div>';
        host.querySelector("#mhFlow").innerHTML = "";
      }
    }

    function renderSections() {
      const box = host.querySelector("#mhSections");
      box.textContent = "";
      if (!st.sections.length) {
        box.innerHTML = '<div class="empty">医院目录没加载上</div>';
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
          box.querySelectorAll(".mb-section").forEach(node => node.classList.remove("active"));
          btn.classList.add("active");
          renderDetail(section.id);
        });
        box.appendChild(btn);
      });
      if (!st.active && st.sections.length) {
        st.active = st.sections[0].id;
        box.children[0].classList.add("active");
        renderDetail(st.active);
      }
    }

    function renderDetail(sectionId) {
      const box = host.querySelector("#mhDetail");
      const rows = st.items[sectionId] || [];
      const section = st.sections.find(s => s.id === sectionId) || {};
      box.textContent = "";
      const head = document.createElement("div");
      head.className = "sect-head";
      head.innerHTML = "<h3>" + ctx.api.esc(section.title || sectionId) + "</h3>"
        + '<span class="sect-sub">' + rows.length + " 项</span>";
      box.appendChild(head);
      if (!rows.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "这个分区没有明细";
        box.appendChild(empty);
        return;
      }
      const wrap = document.createElement("div");
      wrap.className = "mc-table-wrap";
      wrap.innerHTML = '<table class="mc-table"><tr><th>名称</th><th>价格</th><th>备注</th></tr>'
        + rows.slice(0, 60).map(row => "<tr><td>" + ctx.api.esc(row.name || "")
          + "</td><td>" + ctx.api.esc((row.price != null ? row.price : "") + (row.unit || ""))
          + "</td><td>" + ctx.api.esc(row.note || "") + "</td></tr>").join("")
        + "</table>";
      box.appendChild(wrap);
    }

    /* ---- 就诊流程 ---- */
    async function hospitalAction(action, payload, confirmText) {
      if (confirmText) {
        const ok = await ctx.confirm({title: confirmText, body: "", accept: "执行", danger: action === "reset"});
        if (!ok) return null;
      }
      try {
        const res = await ctx.api.callPlugin(MEDICAL, "hospital", Object.assign({action}, payload || {}));
        const data = (res && res.data) || res || {};
        if (data && data.ok === false) throw new Error(data.reason || data.msg || "操作失败");
        ctx.toast(data && data.msg ? data.msg : "已执行：" + action);
        await loadHospital();
        return data;
      } catch (error) {
        ctx.toast(error.message || "操作失败", true);
        return null;
      }
    }

    function renderFlow() {
      const box = host.querySelector("#mhFlow");
      const live = st.live || {};
      const state = live.state || {};
      const queue = Array.isArray(state.queue) ? state.queue : [];
      const visits = Array.isArray(state.visits) ? state.visits : [];
      const admissions = Array.isArray(state.admissions) ? state.admissions : [];
      const events = Array.isArray(live.events) ? live.events : [];
      box.textContent = "";

      /* 阶段轨道：等候 → 就诊中 → 住院，计数一眼可读（state-page 状态机同构） */
      const openCount = visits.filter(v => v && v.status && v.status !== "finished" && v.status !== "done").length;
      const inpatientCount = admissions.filter(a => a && a.status === "inpatient").length;
      const track = document.createElement("div");
      track.className = "stage-track";
      track.style.marginBottom = "12px";
      track.innerHTML = [
        ["等候队列", queue.length], ["就诊中", openCount], ["住院中", inpatientCount],
      ].map(([label, n]) => '<div class="stage-step' + (n > 0 ? " on" : "") + '">'
        + '<div class="n">' + n + '</div><div class="k">' + label + '</div><span class="arrow">›</span></div>').join("");
      box.appendChild(track);

      /* 挂号表单 */
      const checkinForm = document.createElement("div");
      checkinForm.className = "form-row";
      checkinForm.innerHTML = ""
        + '<div class="form-field"><label for="mhPatient">患者</label><input class="input" id="mhPatient" value="阿墨"/></div>'
        + '<div class="form-field"><label for="mhIllness">病症</label><input class="input" id="mhIllness" placeholder="例如：发烧 / 崴脚"/></div>'
        + '<div class="form-field"><label for="mhTier">等级</label><select class="select" id="mhTier">'
        + '<option>专家</option><option>普通</option><option>急诊</option></select></div>';
      const checkinBtn = document.createElement("button");
      checkinBtn.className = "btn primary";
      checkinBtn.type = "button";
      checkinBtn.textContent = "挂号";
      checkinBtn.style.marginTop = "10px";
      checkinBtn.addEventListener("click", () => {
        hospitalAction("checkin", {
          patient: host.querySelector("#mhPatient").value.trim() || "阿墨",
          illness: host.querySelector("#mhIllness").value.trim(),
          tier: host.querySelector("#mhTier").value,
        });
      });
      const formWrap = document.createElement("div");
      formWrap.appendChild(checkinForm);
      formWrap.appendChild(checkinBtn);
      box.appendChild(formWrap);

      /* 队列 */
      if (queue.length) {
        const qBox = document.createElement("div");
        qBox.className = "sect-head";
        qBox.style.marginTop = "14px";
        qBox.innerHTML = "<h3>等候队列 · " + queue.length + "</h3>";
        box.appendChild(qBox);
        const list = document.createElement("div");
        list.className = "row-list";
        queue.slice(0, 12).forEach((visit) => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="grow clip">' + ctx.api.esc([visit.patient, visit.illness, visit.tier].filter(Boolean).join(" · ")) + '</span>'
            + '<span class="sub">' + ctx.api.esc(visit.visit_id || visit.id || "") + '</span>';
          const consult = document.createElement("button");
          consult.className = "btn small primary";
          consult.type = "button";
          consult.textContent = "开始就诊";
          consult.addEventListener("click", () => {
            hospitalAction("consult", {visit_id: String(visit.visit_id || visit.id || "")});
          });
          row.appendChild(consult);
          list.appendChild(row);
        });
        box.appendChild(list);
      }

      /* 进行中就诊（可结清） */
      const openVisits = visits.filter(v => v && v.status && v.status !== "finished" && v.status !== "done");
      if (openVisits.length) {
        const vBox = document.createElement("div");
        vBox.className = "sect-head";
        vBox.style.marginTop = "14px";
        vBox.innerHTML = "<h3>进行中 · " + openVisits.length + "</h3>";
        box.appendChild(vBox);
        const list = document.createElement("div");
        list.className = "row-list";
        openVisits.slice(0, 8).forEach((visit) => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="grow clip">' + ctx.api.esc([visit.patient, visit.illness, visit.status].filter(Boolean).join(" · ")) + '</span>';
          const finish = document.createElement("button");
          finish.className = "btn small";
          finish.type = "button";
          finish.textContent = "结清（检查/药费）";
          finish.addEventListener("click", () => {
            const exams = window.prompt("检查项目（逗号分隔，可空）：", "");
            if (exams === null) return;
            const medicine = window.prompt("药费（元）：", "0");
            if (medicine === null) return;
            const clinicFee = window.prompt("诊费（元）：", "0");
            if (clinicFee === null) return;
            hospitalAction("finish", {
              visit_id: String(visit.visit_id || visit.id || ""),
              exams, medicine: Number(medicine) || 0, clinic_fee: Number(clinicFee) || 0,
            });
          });
          row.appendChild(finish);
          list.appendChild(row);
        });
        box.appendChild(list);
      }

      /* 住院 */
      const inpatient = admissions.filter(a => a && a.status === "inpatient");
      if (inpatient.length) {
        const aBox = document.createElement("div");
        aBox.className = "sect-head";
        aBox.style.marginTop = "14px";
        aBox.innerHTML = "<h3>住院中 · " + inpatient.length + "</h3>";
        box.appendChild(aBox);
        const list = document.createElement("div");
        list.className = "row-list";
        inpatient.slice(0, 8).forEach((admission) => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="grow clip">' + ctx.api.esc([admission.patient, admission.room, admission.days ? admission.days + " 天" : ""].filter(Boolean).join(" · ")) + '</span>';
          const discharge = document.createElement("button");
          discharge.className = "btn small";
          discharge.type = "button";
          discharge.textContent = "出院";
          discharge.addEventListener("click", () => {
            hospitalAction("discharge", {admission_id: String(admission.admission_id || admission.id || "")}, "确认出院？");
          });
          row.appendChild(discharge);
          list.appendChild(row);
        });
        box.appendChild(list);
      }

      /* 事件 */
      if (events.length) {
        const eBox = document.createElement("div");
        eBox.className = "sect-head";
        eBox.style.marginTop = "14px";
        eBox.innerHTML = "<h3>最近事件</h3>";
        box.appendChild(eBox);
        const list = document.createElement("div");
        list.className = "row-list";
        events.slice(-10).reverse().forEach((event) => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="grow clip">' + ctx.api.esc(typeof event === "string" ? event : (event.text || event.msg || JSON.stringify(event))) + '</span>';
          list.appendChild(row);
        });
        box.appendChild(list);
      }

      if (!queue.length && !openVisits.length && !inpatient.length && !events.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "现在没什么就诊中的事";
        box.appendChild(empty);
      }
    }

    /* ---- 健康档案 ---- */
    async function loadHistory() {
      const requestId = ++requestSeq.archive;
      const box = host.querySelector("#mhArchive");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MEDICAL, "history");
        if (requestId !== requestSeq.archive) return;
        const data = (res && res.data) || res || {};
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) {
          box.innerHTML = '<div class="empty">还没有就诊史</div>';
          return;
        }
        box.innerHTML = '<div class="row-list">' + items.slice(0, 50).map(item => {
          const text = typeof item === "string" ? item
            : [item.time, item.illness || item.name, item.cost != null ? item.cost + " 元" : "", item.note]
              .filter(Boolean).join(" · ");
          return '<div class="row-line"><span class="badge">就诊</span><span class="grow clip">'
            + ctx.api.esc(text) + '</span></div>';
        }).join("") + "</div>";
      } catch (error) {
        if (requestId !== requestSeq.archive) return;
        box.innerHTML = '<div class="empty">就诊史读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    async function loadMedicines() {
      const requestId = ++requestSeq.archive;
      const box = host.querySelector("#mhArchive");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MEDICAL, "medicines");
        if (requestId !== requestSeq.archive) return;
        const data = (res && res.data) || res || {};
        const items = Array.isArray(data.items) ? data.items : [];
        if (!items.length) {
          box.innerHTML = '<div class="empty">药价表为空</div>';
          return;
        }
        box.innerHTML = '<div class="sub" style="margin-bottom:6px">市场药价合计约 '
          + ctx.api.esc(data.market_total != null ? data.market_total : "—") + ' 种 · 前 40 便宜/常用在前</div>'
          + '<div class="mc-table-wrap"><table class="mc-table"><tr><th>药名</th><th>价格</th><th>类型</th><th>备注</th></tr>'
          + items.slice(0, 40).map(item => "<tr><td>" + ctx.api.esc(item.name || "")
            + "</td><td>" + ctx.api.esc(item.price + " 元") + "</td><td>" + ctx.api.esc(item.kind || "")
            + "</td><td>" + ctx.api.esc(item.note || "") + "</td></tr>").join("") + "</table></div>";
      } catch (error) {
        if (requestId !== requestSeq.archive) return;
        box.innerHTML = '<div class="empty">药价表读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    async function loadPeriod() {
      const requestId = ++requestSeq.archive;
      const box = host.querySelector("#mhArchive");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.callPlugin(MEDICAL, "period");
        if (requestId !== requestSeq.archive) return;
        const data = (res && res.data) || res || {};
        const kv = (k, v) => '<div class="row-line"><span class="grow sub">' + ctx.api.esc(k)
          + '</span><span>' + ctx.api.esc(v == null ? "—" : String(v)) + '</span></div>';
        box.innerHTML = '<div class="row-list">'
          + kv("周期（天）", data.cycle_days)
          + kv("当前阶段", data.phase)
          + kv("第几天", data.day)
          + kv("上次", data.last_start)
          + kv("疼痛", data.pain != null ? data.pain + "/10" : null)
          + kv("备注", data.note)
          + '</div><div class="sub" style="margin-top:6px">生理期数据正本在医疗插件；日程页也显示同一份。</div>';
      } catch (error) {
        if (requestId !== requestSeq.archive) return;
        box.innerHTML = '<div class="empty">生理期读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    host.querySelector("#mhRefresh").addEventListener("click", loadHospital);
    host.querySelector("#mhHistory").addEventListener("click", loadHistory);
    host.querySelector("#mhMedicines").addEventListener("click", loadMedicines);
    host.querySelector("#mhPeriod").addEventListener("click", loadPeriod);

    loadHospital();
  }

  window.AmoDashRegister({id: "hospital", mount: build});
})();