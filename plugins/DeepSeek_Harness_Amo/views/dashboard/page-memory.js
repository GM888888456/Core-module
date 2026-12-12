/* ============================================================
   ② 记忆 · page-memory.js
   数据面（全部既有 /v1 接线）：
   - /profiles        画像列表（选 UID）
   - /memories        检索（uid + q + limit，≤100 条）
   - /memory/add      写入（uid/content/tier/kind/scope/group_id）
   - /memory/delete   删除（走记忆终端）
   - /chat/history    情景（最近聊天）
   呈现：master-detail——左侧检索流（虚拟列表，200 条内窗口渲染），
   右侧详情＋分层/存留； forgetting 按 tier 重要度×年龄估算，
   真实遗忘由记忆终端执行，这里只画「它还记得多少」的估计。
   ============================================================ */
"use strict";
(function () {
  /* tier → 重要度/半衰期（与 databridge._data_memory_write 的 importance 同源） */
  const TIERS = {
    2: {label: "长期", importance: 0.75, halfLifeH: 720, tone: "accent"},
    1: {label: "短期", importance: 0.55, halfLifeH: 168, tone: "info"},
    0: {label: "瞬间", importance: 0.35, halfLifeH: 24, tone: ""},
  };
  const KINDS = [
    ["manual", "手动"], ["fact", "事实"], ["preference", "偏好"],
    ["event", "事件"], ["emotion", "情绪"],
  ];
  const ROW_H = 58;          // 虚拟列表行高（px）
  const BUFFER = 6;          // 视口外缓冲行数

  let st = null;

  const SCOPES = [["", "全部范围"], ["private", "私聊"], ["group", "群聊"]];
  const SORTS = [
    ["new", "最新优先"], ["old", "最早优先"],
    ["importance", "重要度"], ["retention", "存留估计"],
  ];

  function build(host, ctx) {
    st = {
      uid: "", profiles: [], items: [], filtered: [],
      q: "", view: {start: 0, end: 0}, selected: null,
      filters: {tier: "", kind: "", scope: ""}, sort: "new", kb: -1,
    };
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3a7 7 0 0 1 7 7c0 2.4-1.2 4.5-3 5.7V18a2 2 0 0 1-2 2h-4a2 2 0 0 1-2-2v-2.3C6.2 14.5 5 12.4 5 10a7 7 0 0 1 7-7z"/><path d="M9 21h6"/></svg></span>'
      + '<div class="ph-main"><h1>记忆</h1><p class="ph-sub">检索 · 情景 · 分层 · 存留估计（记忆终端 Astr_Amo_data 正本）</p></div>'
      + '<div class="ph-side">'
      + '<select class="select" id="mmUid" style="width:200px" aria-label="选择对象"></select>'
      + '<button class="btn" id="mmRefresh" type="button">刷新</button>'
      + '</div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid" id="mmStats">'
      + statCell("记忆总数", "mmStatTotal", "该对象在记忆终端的条数")
      + statCell("当前检索", "mmStatFound", "关键词命中")
      + statCell("长期 / 短期", "mmStatTier", "分层分布")
      + statCell("平均存留", "mmStatRetention", "按 tier×年龄估算")
      + '</div>'
      + '<div class="band-row" id="mmBandRow">'
      + '<div class="band-head"><span class="t">层级分布（当前检索集）</span><span class="s" id="mmBandSub">—</span></div>'
      + '<div class="band" id="mmBand"></div>'
      + '<div class="band-legend" id="mmBandLegend"></div>'
      + '</div>'

      + '<section class="sect">'
      + '<div class="mm-search">'
      + '<div class="form-field" style="flex:1"><label for="mmQ">检索记忆</label>'
      + '<input class="input" id="mmQ" type="search" placeholder="输入关键词，回车检索（走记忆终端 recall）"/></div>'
      + '<button class="btn primary" id="mmSearch" type="button">检索</button>'
      + '<button class="btn" id="mmClear" type="button">清空条件</button>'
      + '</div>'
      + '<div class="toolbar" aria-label="筛选与排序">'
      + '<span class="toolbar-label">层级</span><span class="btn-row inline" id="mmTierChips"></span>'
      + '<span class="toolbar-label" style="margin-left:6px">类型</span><span class="btn-row inline" id="mmKindChips"></span>'
      + '<span class="toolbar-label" style="margin-left:6px">范围</span><span class="btn-row inline" id="mmScopeChips"></span>'
      + '<span class="grow"></span>'
      + '<label class="toolbar-label" for="mmSort">排序</label>'
      + '<select class="select" id="mmSort" style="width:120px">'
      + SORTS.map(([v, l]) => '<option value="' + v + '"' + (v === "new" ? " selected" : "") + '>' + l + '</option>').join("")
      + '</select>'
      + '</div>'
      + '<div class="sub" id="mmFilterNote" style="margin:-4px 0 8px"></div>'
      + '<div class="mm-master-detail">'
      + '<div class="mm-stream">'
      + '<div class="sect-head"><h3>记忆流</h3><span class="sect-sub" id="mmCount">—</span></div>'
      + '<div class="mm-virtual" id="mmVirtual" tabindex="0" aria-label="记忆列表，滚动加载">'
      + '<div class="mm-virtual-inner" id="mmVirtualInner"></div>'
      + '</div>'
      + '</div>'
      + '<div class="mm-detail" id="mmDetail">'
      + '<div class="empty">点左侧一条记忆看详情</div>'
      + '</div>'
      + '</div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>记一条</h3><span class="sect-sub">写入记忆终端（等真写进去才报成功）</span></div>'
      + '<div class="form-field"><label for="mmAddText">内容</label>'
      + '<textarea class="input" id="mmAddText" rows="2" placeholder="值得记住的事…"></textarea></div>'
      + '<div class="form-row" style="margin-top:10px">'
      + '<div class="form-field"><label for="mmAddTier">层级</label><select class="select" id="mmAddTier">'
      + '<option value="2">长期（重要度 0.75）</option><option value="1" selected>短期（0.55）</option><option value="0">瞬间（0.35）</option>'
      + '</select></div>'
      + '<div class="form-field"><label for="mmAddKind">类型</label><select class="select" id="mmAddKind">'
      + KINDS.map(([v, l]) => '<option value="' + v + '"' + (v === "manual" ? " selected" : "") + '>' + l + '</option>').join("")
      + '</select></div>'
      + '<div class="form-field"><label for="mmAddScope">范围</label><select class="select" id="mmAddScope">'
      + '<option value="private" selected>私聊</option><option value="group">群聊</option>'
      + '</select></div>'
      + '<div class="form-field"><label for="mmAddGroup">群号（群聊时填）</label><input class="input" id="mmAddGroup" placeholder="可空"/></div>'
      + '</div>'
      + '<div class="btn-row" style="margin-top:10px"><button class="btn primary" id="mmAdd" type="button">记住</button></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>情景 · 最近聊天</h3><span class="sect-sub">/chat/history</span>'
      + '<div class="sect-tools"><button class="btn" id="mmChat" type="button">读取最近 50 条</button></div></div>'
      + '<div class="row-list" id="mmChatList"><div class="empty">点「读取最近 50 条」</div></div>'
      + '</section>'
      + '</div>';

    function statCell(label, id, sub) {
      return '<div class="stat"><div class="label">' + label + '</div>'
        + '<div class="value" id="' + id + '">—</div><div class="sub">' + sub + '</div></div>';
    }

    /* ---- UID 选择 ---- */
    async function loadProfiles() {
      const sel = host.querySelector("#mmUid");
      try {
        const res = await ctx.api.call("profiles");
        const list = ctx.api.listFrom(res);
        st.profiles = Array.isArray(list) ? list : [];
        sel.innerHTML = st.profiles.length
          ? st.profiles.map(p => '<option value="' + ctx.api.esc(p.uid) + '">'
            + ctx.api.esc((p.name || p.alias || p.uid) + "（" + p.uid + "）") + '</option>').join("")
          : '<option value="">（还没有画像）</option>';
        if (st.profiles.length) {
          st.uid = String(st.profiles[0].uid);
          sel.value = st.uid;
          await loadMemories();
        } else {
          host.querySelector("#mmCount").textContent = "还没有画像";
        }
      } catch (error) {
        sel.innerHTML = '<option value="">（画像读取失败）</option>';
      }
    }
    host.querySelector("#mmUid").addEventListener("change", (e) => {
      st.uid = e.target.value;
      st.selected = null;
      loadMemories();
    });

    /* ---- 检索 ---- */
    async function loadMemories() {
      if (!st.uid) return;
      host.querySelector("#mmCount").textContent = "读取中…";
      try {
        const res = await ctx.api.call("memories", {uid: st.uid, q: st.q, limit: 100});
        const items = ctx.api.listFrom(res);
        st.items = Array.isArray(items) ? items : [];
        applyFilter();
      } catch (error) {
        st.items = [];
        applyFilter();
        host.querySelector("#mmCount").textContent = "读取失败：" + (error.message || error);
      }
    }

    function applyFilter() {
      const term = st.q.trim().toLowerCase();
      const f = st.filters;
      st.filtered = st.items.filter((item) => {
        if (f.tier !== "" && String(item.tier == null ? 1 : item.tier) !== f.tier) return false;
        if (f.kind !== "" && String(item.kind || "manual") !== f.kind) return false;
        if (f.scope !== "" && String(item.scope || "private") !== f.scope) return false;
        if (term && ![item.content, item.text, item.summary, item.kind, JSON.stringify(item.tier || "")]
            .filter(Boolean).join(" ").toLowerCase().includes(term)) return false;
        return true;
      });
      sortFiltered();
      st.view = {start: 0, end: 0};
      st.kb = -1;
      renderFacets();
      renderStats();
      renderVirtual(true);
      renderDetail(st.selected);
      const active = [f.tier !== "" ? "层级" : "", f.kind !== "" ? "类型" : "", f.scope !== "" ? "范围" : ""].filter(Boolean);
      host.querySelector("#mmFilterNote").textContent = active.length
        ? "已按 " + active.join("·") + " 过滤，共 " + st.filtered.length + " / " + st.items.length + " 条"
        : (st.q ? "关键词命中 " + st.filtered.length + " / " + st.items.length + " 条" : "");
    }

    function sortFiltered() {
      const by = st.sort;
      const arr = st.filtered;
      if (by === "old") arr.sort((a, b) => timeOf(a) - timeOf(b));
      else if (by === "importance") arr.sort((a, b) => importanceOf(b) - importanceOf(a) || timeOf(b) - timeOf(a));
      else if (by === "retention") arr.sort((a, b) => retentionOf(b).value - retentionOf(a).value);
      else arr.sort((a, b) => timeOf(b) - timeOf(a));
    }
    const timeOf = item => Number(item.created_at || item.updated_at || 0);
    const importanceOf = item => (TIERS[Number(item.tier)] || TIERS[1]).importance;

    /* ---- 存留估计：importance × exp(-age/halfLife) ---- */
    function retentionOf(item) {
      const tier = TIERS[Number(item.tier)] || TIERS[1];
      const ts = Number(item.created_at || item.updated_at || 0);
      const ageH = ts ? Math.max(0, (Date.now() / 1000 - ts) / 3600) : 0;
      const value = tier.importance * Math.exp(-ageH / tier.halfLifeH);
      return {value: Math.max(0, Math.min(1, value)), ageH, tier};
    }

    function renderStats() {
      const total = st.profiles.length
        ? (st.profiles.find(p => String(p.uid) === String(st.uid)) || {}).mem_count : null;
      host.querySelector("#mmStatTotal").textContent = total == null ? st.items.length + "+" : String(total);
      host.querySelector("#mmStatFound").textContent = st.filtered.length + " 条";
      const counts = {0: 0, 1: 0, 2: 0};
      let retentionSum = 0;
      st.filtered.forEach(item => {
        const r = retentionOf(item);
        counts[r.tier === TIERS[2] ? 2 : (item.tier == 0 ? 0 : 1)] += 1;
        retentionSum += r.value;
      });
      host.querySelector("#mmStatTier").textContent = counts[2] + " / " + counts[1];
      host.querySelector("#mmStatRetention").textContent = st.filtered.length
        ? Math.round(retentionSum / st.filtered.length * 100) + "%" : "—";
      renderBand(counts);
    }

    /* ---- 层级分布带（memory-page 比例带同构：占比一眼可读） ---- */
    function renderBand(counts) {
      const total = (counts[0] || 0) + (counts[1] || 0) + (counts[2] || 0);
      const band = host.querySelector("#mmBand");
      const legend = host.querySelector("#mmBandLegend");
      const sub = host.querySelector("#mmBandSub");
      if (!band || !legend) return;
      if (!total) {
        band.innerHTML = "";
        legend.innerHTML = '<span>暂无数据</span>';
        sub.textContent = "—";
        return;
      }
      const pct = n => Math.round(n / total * 100);
      band.innerHTML = ""
        + '<i class="t-accent" style="width:' + pct(counts[2]) + '%"></i>'
        + '<i class="t-info" style="width:' + pct(counts[1]) + '%"></i>'
        + '<i class="t-faint" style="width:' + pct(counts[0]) + '%"></i>';
      legend.innerHTML = ""
        + '<span><b style="background:var(--t-accent)"></b>长期 ' + counts[2] + '（' + pct(counts[2]) + '%）</span>'
        + '<span><b style="background:var(--t-info)"></b>短期 ' + counts[1] + '（' + pct(counts[1]) + '%）</span>'
        + '<span><b style="background:var(--t-line-firm)"></b>瞬间 ' + counts[0] + '（' + pct(counts[0]) + '%）</span>';
      sub.textContent = "共 " + total + " 条 · 半衰期 30 天 / 7 天 / 1 天";
    }

    /* ---- 筛选芯片：层级/类型/范围，带实时计数 ---- */
    function countBy(getter) {
      const counts = {};
      st.items.forEach((item) => {
        const key = getter(item);
        counts[key] = (counts[key] || 0) + 1;
      });
      return counts;
    }
    function renderFacets() {
      const tierCounts = countBy(item => String(item.tier == null ? 1 : item.tier));
      const kindCounts = countBy(item => String(item.kind || "manual"));
      const scopeCounts = countBy(item => String(item.scope || "private"));
      const chipRow = (boxId, entries, current, onPick) => {
        const box = host.querySelector("#" + boxId);
        if (!box) return;
        box.textContent = "";
        entries.forEach(([value, label, count]) => {
          const chip = document.createElement("button");
          chip.type = "button";
          chip.className = "chip" + (current === value ? " on" : "");
          chip.setAttribute("aria-pressed", current === value ? "true" : "false");
          chip.innerHTML = ctx.api.esc(label) + (count != null ? ' <span class="n">' + count + '</span>' : "");
          chip.addEventListener("click", () => onPick(value));
          box.appendChild(chip);
        });
      };
      chipRow("mmTierChips",
        [["", "全部", st.items.length], ["2", "长期", tierCounts["2"] || 0],
         ["1", "短期", tierCounts["1"] || 0], ["0", "瞬间", tierCounts["0"] || 0]],
        st.filters.tier, (value) => { st.filters.tier = value; applyFilter(); });
      chipRow("mmKindChips",
        [["", "全部", st.items.length]].concat(
          KINDS.map(([value, label]) => [value, label, kindCounts[value] || 0])),
        st.filters.kind, (value) => { st.filters.kind = value; applyFilter(); });
      chipRow("mmScopeChips",
        SCOPES.map(([value, label]) => [value, label, value === "" ? st.items.length : (scopeCounts[value] || 0)]),
        st.filters.scope, (value) => { st.filters.scope = value; applyFilter(); });
    }

    /* ---- 虚拟列表：只渲染视口内＋缓冲行 ---- */
    const virtualBox = () => host.querySelector("#mmVirtual");
    function renderVirtual(reset, force) {
      const box = virtualBox();
      if (!box) return;
      const inner = host.querySelector("#mmVirtualInner");
      const list = st.filtered;
      if (reset) {
        inner.style.height = Math.max(list.length * ROW_H, 1) + "px";
        box.scrollTop = 0;
      }
      const height = box.clientHeight || 420;
      const start = Math.max(0, Math.floor(box.scrollTop / ROW_H) - BUFFER);
      const end = Math.min(list.length, Math.ceil((box.scrollTop + height) / ROW_H) + BUFFER);
      if (!reset && !force && start === st.view.start && end === st.view.end) return;
      st.view = {start, end};
      const frag = document.createDocumentFragment();
      for (let i = start; i < end; i += 1) {
        const item = list[i];
        const row = document.createElement("div");
        row.className = "mm-row"
          + (st.selected && String(st.selected.id || st.selected.content) === String(item.id || item.content) ? " active" : "")
          + (i === st.kb ? " kb-on" : "");
        row.dataset.kbIndex = String(i);
        row.style.position = "absolute";
        row.style.top = (i * ROW_H) + "px";
        row.style.left = "0";
        row.style.right = "0";
        const r = retentionOf(item);
        const tierInfo = TIERS[Number(item.tier)] || TIERS[1];
        const text = String(item.content || item.text || item.summary || "").slice(0, 120);
        row.innerHTML = '<div class="mm-row-main">'
          + '<span class="badge ' + tierInfo.tone + '">' + tierInfo.label + '</span>'
          + '<span class="mm-row-text">' + ctx.api.esc(text) + '</span></div>'
          + '<div class="mm-row-meta"><span>' + ctx.api.esc(item.kind || "manual") + '</span>'
          + '<span>' + (item.scope === "group" ? "群 · " + ctx.api.esc(item.group_id || item.scope_id || "") : "私聊") + '</span>'
          + '<span class="mm-retention"><i style="width:' + Math.round(r.value * 100) + '%"></i></span>'
          + '<span>' + (r.ageH < 1 ? "刚刚" : r.ageH < 24 ? Math.round(r.ageH) + " 小时" : Math.round(r.ageH / 24) + " 天") + '</span></div>';
        row.addEventListener("click", () => {
          st.selected = item;
          st.kb = i;
          renderVirtual(false, true);
          renderDetail(item);
        });
        frag.appendChild(row);
      }
      inner.textContent = "";
      inner.appendChild(frag);
      if (!list.length) {
        inner.style.height = "auto";
        inner.innerHTML = '<div class="empty">' + (st.items.length ? "没有匹配的记忆" : "还没有记忆") + '</div>';
      }
      host.querySelector("#mmCount").textContent = list.length + " 条" + (st.q ? "（命中）" : "");
    }
    virtualBox().addEventListener("scroll", () => renderVirtual(false), {passive: true});

    /* ---- 键盘导航：↑/↓ 移游标，Enter 开详情，Home/End 首尾 ---- */
    function ensureKbVisible() {
      const box = virtualBox();
      const height = box.clientHeight || 420;
      const top = st.kb * ROW_H;
      if (top < box.scrollTop) box.scrollTop = top;
      else if (top + ROW_H > box.scrollTop + height) box.scrollTop = top + ROW_H - height;
    }
    function moveKb(delta) {
      const list = st.filtered;
      if (!list.length) return;
      st.kb = st.kb < 0
        ? (delta > 0 ? 0 : list.length - 1)
        : Math.max(0, Math.min(list.length - 1, st.kb + delta));
      ensureKbVisible();
      renderVirtual(false, true);
    }
    virtualBox().addEventListener("keydown", (e) => {
      const list = st.filtered;
      if (!list.length) return;
      if (e.key === "ArrowDown") { e.preventDefault(); moveKb(1); }
      else if (e.key === "ArrowUp") { e.preventDefault(); moveKb(-1); }
      else if (e.key === "Home") { e.preventDefault(); st.kb = 0; ensureKbVisible(); renderVirtual(false, true); }
      else if (e.key === "End") { e.preventDefault(); st.kb = list.length - 1; ensureKbVisible(); renderVirtual(false, true); }
      else if (e.key === "Enter" && st.kb >= 0 && st.kb < list.length) {
        e.preventDefault();
        st.selected = list[st.kb];
        renderVirtual(false, true);
        renderDetail(st.selected);
      }
    });

    /* ---- 详情 ---- */
    function renderDetail(item) {
      const box = host.querySelector("#mmDetail");
      if (!item) {
        box.innerHTML = '<div class="empty">点左侧一条记忆看详情</div>';
        return;
      }
      const r = retentionOf(item);
      const tierInfo = TIERS[Number(item.tier)] || TIERS[1];
      box.innerHTML = '<div class="sect-head"><h3>记忆详情</h3>'
        + '<div class="sect-tools"><button class="btn danger small" id="mmDel" type="button">删除</button></div></div>'
        + '<p class="mm-detail-text">' + ctx.api.esc(String(item.content || item.text || item.summary || "")) + '</p>'
        + '<div class="mm-detail-kv">'
        + kv("ID", String(item.id == null ? "—" : item.id))
        + kv("层级", tierInfo.label + "（重要度 " + tierInfo.importance + "）")
        + kv("类型", String(item.kind || "manual"))
        + kv("范围", item.scope === "group" ? "群 · " + (item.group_id || item.scope_id || "—") : "私聊")
        + kv("写入时间", ctx.api.when(item.created_at || item.updated_at) || "—")
        + kv("存留估计", Math.round(r.value * 100) + "%（半衰期约 " + Math.round(tierInfo.halfLifeH / 24) + " 天）")
        + kv("来源", String(item.source || "amo_data"))
        + '</div>'
        + '<div class="band-row"><div class="band-head"><span class="t">存留估计（遗忘曲线）</span>'
        + '<span class="s">' + Math.round(r.value * 100) + '% · 已存 '
        + (r.ageH < 1 ? "不到 1 小时" : r.ageH < 24 ? Math.round(r.ageH) + " 小时" : Math.round(r.ageH / 24) + " 天")
        + ' · 半衰期约 ' + Math.round(tierInfo.halfLifeH / 24) + ' 天</span></div>'
        + '<div class="band"><i class="' + (r.value >= 0.5 ? "t-ok" : r.value >= 0.2 ? "t-warn" : "t-risk")
        + '" style="width:' + Math.round(r.value * 100) + '%"></i></div></div>'
        + '<div class="sub" style="margin-top:8px">存留是终端遗忘曲线的估算展示；实际清理由记忆终端按自己的规则执行。列表支持 ↑/↓＋Enter 键盘浏览。</div>';
      box.querySelector("#mmDel").addEventListener("click", async () => {
        const ok = await ctx.confirm({
          title: "删除记忆",
          body: "删除这条记忆？记忆终端里的正本也会删掉。\n\n「" + String(item.content || "").slice(0, 60) + "」",
          accept: "删除", danger: true,
        });
        if (!ok) return;
        try {
          const res = await ctx.api.call("memory_delete", {id: Number(item.id || 0)});
          if (res && res.code && res.code !== 0) throw new Error(res.msg || "删除失败");
          ctx.toast("已删除");
          st.selected = null;
          await loadMemories();
        } catch (error) {
          ctx.toast(error.message || "删除失败", true);
        }
      });
    }
    function kv(k, v) {
      return '<div class="mm-kv"><span class="k">' + ctx.api.esc(k) + '</span><span class="v">' + ctx.api.esc(v) + '</span></div>';
    }

    /* ---- 添加 ---- */
    host.querySelector("#mmAdd").addEventListener("click", async () => {
      if (!st.uid) { ctx.toast("先选对象", true); return; }
      const content = host.querySelector("#mmAddText").value.trim();
      if (!content) { ctx.toast("写点内容再记住", true); return; }
      const btn = host.querySelector("#mmAdd");
      btn.disabled = true;
      try {
        const scope = host.querySelector("#mmAddScope").value;
        const res = await ctx.api.call("memory_add", {
          uid: st.uid, content,
          tier: Number(host.querySelector("#mmAddTier").value),
          kind: host.querySelector("#mmAddKind").value,
          scope, group_id: host.querySelector("#mmAddGroup").value.trim(),
        });
        if (res && res.code && res.code !== 0) throw new Error(res.msg || "写入失败");
        ctx.toast("已写入记忆库");
        host.querySelector("#mmAddText").value = "";
        await loadMemories();
      } catch (error) {
        ctx.toast(error.message || "记住失败", true);
      } finally {
        btn.disabled = false;
      }
    });

    /* ---- 情景 ---- */
    host.querySelector("#mmChat").addEventListener("click", async () => {
      if (!st.uid) { ctx.toast("先选对象", true); return; }
      const box = host.querySelector("#mmChatList");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.call("chat_history", {uid: st.uid, limit: 50});
        const data = ctx.api.objectFrom(res) || {};
        const chat = Array.isArray(data.chat) ? data.chat : [];
        const memories = Array.isArray(data.memories) ? data.memories : [];
        box.textContent = "";
        if (!chat.length && !memories.length) {
          box.innerHTML = '<div class="empty">暂无聊天记录或记忆</div>';
          return;
        }
        memories.slice(0, 10).forEach(item => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="badge accent">记忆</span><span class="grow clip">'
            + ctx.api.esc(String(item.content || item.text || item.summary || "").slice(0, 120)) + '</span>';
          box.appendChild(row);
        });
        chat.slice(-30).forEach(item => {
          const row = document.createElement("div");
          row.className = "row-line";
          const who = item.role === "bot" || item.role === "assistant" ? "她" : (item.name || "对方");
          row.innerHTML = '<span class="badge">' + ctx.api.esc(who) + '</span><span class="grow clip">'
            + ctx.api.esc(String(item.content || "").slice(0, 120)) + '</span>'
            + '<span class="sub">' + ctx.api.esc(ctx.api.when(item.created_at)) + '</span>';
          box.appendChild(row);
        });
      } catch (error) {
        box.innerHTML = '<div class="empty">读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    });

    /* ---- 检索交互 ---- */
    host.querySelector("#mmSearch").addEventListener("click", () => {
      st.q = host.querySelector("#mmQ").value;
      loadMemories();
    });
    host.querySelector("#mmQ").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { st.q = e.target.value; loadMemories(); }
    });
    host.querySelector("#mmClear").addEventListener("click", () => {
      host.querySelector("#mmQ").value = "";
      st.q = "";
      loadMemories();
    });
    host.querySelector("#mmRefresh").addEventListener("click", () => {
      loadProfiles();
    });
    host.querySelector("#mmSort").addEventListener("change", (e) => {
      st.sort = e.target.value;
      applyFilter();
    });

    loadProfiles();
  }

  window.AmoDashRegister({id: "memory", mount: build});
})();