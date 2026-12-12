/* ============================================================
   ⑨ 关系 · page-relations.js（旧版 rel2 完整移植＋新外壳）
   数据面：/relations（边/画像/关系表）· /relation/save|delete ·
   /profile/save · /chat/history · /memory/add（group scope）。
   呈现：panelHead＋stat 格（人物/关系边/群）＋四视图轨道
   （关系图谱 canvas / 人物档案 master-detail / 权限·分组 / 群记忆）。
   图谱：BFS 环状布局、滚轮缩放、拖拽平移、点节点出卡片，
   标签只画高度数节点；交互才重绘，首次进入本页才初始化。
   ============================================================ */
"use strict";
(function () {
  const STAGE_REL = {"相恋": "恋人", "熟识": "熟人", "仇恨": "仇人"};
  const NETWORK_RELATIONS = ["家人", "恋人", "朋友", "同事", "同学", "熟人", "陌生人", "仇人"];
  const STAGES = ["仇恨", "抵触", "普通", "熟识", "相恋"];
  const STAGE_MEANING = {
    "相恋": "恋人：亲密行为放行，登记恋人（Lover 通道）",
    "熟识": "熟人：语气熟悉，日常往来",
    "普通": "普通：默认距离，正常语气",
    "抵触": "抵触：行为受限（越界会加深抵触）",
    "仇恨": "仇人：hostile 门槛，最小化回应",
  };
  const REL_COLOR_KEYS = {
    "恋人": "--t-accent", "仇人": "--t-risk", "家人": "--t-ok", "朋友": "--t-info",
    "熟人": "--t-warn", "同学": "--t-warn", "同事": "--t-warn",
  };

  function build(host, ctx) {
    const api = ctx.api;
    const st = {
      inited: false, view: "graph",
      edges: [], profiles: [], relations: [],
      graph: null, layout: null, tf: {k: 1, x: 0, y: 0}, selUid: "",
      tier: "", loaded: {}, stamp: "", loadSeq: 0, chatSeq: 0, gmemSeq: 0,
    };

    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><circle cx="5" cy="6" r="2.2"/><circle cx="19" cy="6" r="2.2"/><circle cx="12" cy="18" r="2.2"/><path d="M7 7.2l3.4 8.6M17 7.2l-3.4 8.6M7.2 6h9.6"/></svg></span>'
      + '<div class="ph-main"><h1>关系</h1><p class="ph-sub">关系图谱 · 人物档案 · 权限分组 · 群记忆</p></div>'
      + '<div class="ph-side">'
      + '<span class="badge" id="rel2Stamp" aria-live="polite">—</span>'
      + '<button class="btn" id="rel2Refresh" type="button">刷新</button>'
      + '</div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid">'
      + statCell("人物档案", "relStatPeople", "画像数")
      + statCell("关系边", "relStatEdges", "bot ↔ 用户＋用户间")
      + statCell("群分组", "relStatGroups", "按最近所在群")
      + statCell("当前视图", "relStatView", "四视图轨道")
      + '</div>'
      + '<div class="rel2-notice" id="rel2Notice" role="status" aria-live="polite" hidden></div>'
      + '<div class="rel2-tabs" id="rel2Tabs" role="tablist" aria-label="关系模块视图">'
      + '<button type="button" class="rel2-tab active" data-rview="graph" role="tab" aria-selected="true">关系图谱</button>'
      + '<button type="button" class="rel2-tab" data-rview="people" role="tab" aria-selected="false">人物档案</button>'
      + '<button type="button" class="rel2-tab" data-rview="perms" role="tab" aria-selected="false">权限 · 分组</button>'
      + '<button type="button" class="rel2-tab" data-rview="gmem" role="tab" aria-selected="false">群记忆</button>'
      + '</div>'

      + '<div id="rel2-view-graph" class="rel2-view">'
      + '<section class="sect rel2-graph-sect">'
      + '<div class="sect-head"><h3>关系图谱</h3><span class="sect-sub" id="rel2GraphStats">正在读取…</span></div>'
      + '<div class="rel2-graph-frame" id="rel2GraphFrame">'
      + '<canvas id="rel2Canvas" aria-label="可交互的关系图谱"></canvas>'
      + '<div class="rel2-graph-legend" id="rel2Legend"></div>'
      + '<div class="rel2-node-card" id="rel2NodeCard" hidden></div>'
      + '</div>'
      + '<div class="sub">节点大小 = 消息数 · 边色 = 关系阶段 · 点节点看档案 / 设关系 / 删边。滚轮缩放、拖拽平移。</div>'
      + '</section>'
      + '</div>'

      + '<div id="rel2-view-people" class="rel2-view" hidden>'
      + '<section class="sect rel2-graph-sect">'
      + '<div class="sect-head"><h3>人物档案</h3><span class="sect-sub" id="rel2PeopleCount"></span></div>'
      + '<div class="rel2-search-row">'
      + '<input id="rel2PeopleQ" class="input grow" placeholder="搜索 UID / 名字 / 称呼" />'
      + '<button id="rel2PeopleSearch" class="btn" type="button">搜索</button>'
      + '</div>'
      + '<div class="rel2-chips" id="rel2TierChips"></div>'
      + '<div id="rel2PeopleList" class="rel2-people-list"></div>'
      + '</section>'
      + '<section class="sect" id="rel2PersonCard" hidden>'
      + '<div class="sect-head"><h3 id="rel2PersonTitle">人物档案</h3>'
      + '<button id="rel2PersonClose" class="btn ghost small" type="button">关闭</button></div>'
      + '<div id="rel2PersonBody"></div>'
      + '</section>'
      + '</div>'

      + '<div id="rel2-view-perms" class="rel2-view" hidden>'
      + '<section class="sect rel2-graph-sect">'
      + '<div class="sect-head"><h3>关系阶段 → 行为语义</h3></div>'
      + '<div class="sub">阶段决定她的行为门槛：相恋=恋人（亲密/登记恋人），熟识=熟人，仇恨/抵触=受限。改阶段即改权限。</div>'
      + '<div id="rel2StageTable"></div>'
      + '</section>'
      + '<section class="sect">'
      + '<div class="sect-head"><h3>关系边管理（bot ↔ 用户）</h3><span class="sect-sub" id="rel2EdgeCount"></span></div>'
      + '<div id="rel2EdgeList"></div>'
      + '</section>'
      + '<section class="sect">'
      + '<div class="sect-head"><h3>群分组（按最近所在群）</h3><span class="sect-sub" id="rel2GroupCount"></span></div>'
      + '<div id="rel2GroupList"></div>'
      + '</section>'
      + '</div>'

      + '<div id="rel2-view-gmem" class="rel2-view" hidden>'
      + '<section class="sect rel2-graph-sect">'
      + '<div class="sect-head"><h3>群记忆</h3><span class="sect-sub">群内容写入记忆终端（group scope），按成员回看</span></div>'
      + '<div class="rel2-search-row">'
      + '<select id="rel2GmemGroup" class="input"></select>'
      + '<button id="rel2GmemLoad" class="btn" type="button">读取成员</button>'
      + '</div>'
      + '<div id="rel2GmemMembers" class="rel2-people-list"></div>'
      + '</section>'
      + '<section class="sect" id="rel2GmemMemberCard" hidden>'
      + '<div class="sect-head"><h3 id="rel2GmemMemberTitle">成员记忆</h3>'
      + '<button id="rel2GmemMemberClose" class="btn ghost small" type="button">关闭</button></div>'
      + '<div class="memory-list" id="rel2GmemMemories"></div>'
      + '</section>'
      + '<section class="sect">'
      + '<div class="sect-head"><h3>记住群内容（写入记忆终端）</h3></div>'
      + '<div class="form-row">'
      + '<div class="form-field"><label for="rel2GmemUid">成员</label><select id="rel2GmemUid" class="input"></select></div>'
      + '<div class="form-field"><label for="rel2GmemTier">重要度</label><select id="rel2GmemTier" class="input">'
      + '<option value="1">普通</option><option value="2">重要</option><option value="3">核心</option>'
      + '</select></div>'
      + '</div>'
      + '<div class="form-field" style="margin-top:10px"><label for="rel2GmemText">内容</label>'
      + '<textarea id="rel2GmemText" class="input" rows="3" placeholder="群里值得记住的事…"></textarea></div>'
      + '<div class="btn-row" style="margin-top:10px">'
      + '<button id="rel2GmemSave" class="btn primary" type="button">记住（group scope）</button>'
      + '</div>'
      + '</section>'
      + '</div>'
      + '</div>';

    function statCell(label, id, sub) {
      return '<div class="stat"><div class="label">' + label + '</div>'
        + '<div class="value" id="' + id + '">—</div><div class="sub">' + sub + '</div></div>';
    }

    const $ = id => host.querySelector("#" + id);
    const esc = ctx.api.esc;
    const toast = ctx.toast;

    function fmtTime(v) {
      if (!v) return "—";
      try { return new Date(v > 1e12 ? v : v * 1000).toLocaleString("zh-CN", {hour12: false}); }
      catch (e) { return String(v); }
    }
    function notice(msg, isErr) {
      const el = $("rel2Notice");
      if (!el) return;
      el.textContent = msg || "";
      el.hidden = !msg;
      el.className = "rel2-notice" + (isErr ? "" : " ok");
    }
    function profileByUid(uid) {
      for (let i = 0; i < st.profiles.length; i++) {
        if (String(st.profiles[i].uid) === String(uid)) return st.profiles[i];
      }
      return null;
    }
    function displayName(uid) {
      if (String(uid) === "bot") return "我";
      const p = profileByUid(uid);
      if (!p) return String(uid || "未知");
      return p.alias || p.name || String(uid);
    }
    function stageOf(uid) {
      const p = profileByUid(uid);
      return (p && p.relation) || "普通";
    }
    function relColor(rel, C) {
      const key = REL_COLOR_KEYS[String(rel || "")];
      return key ? (C[key] || C.faint) : C.faint;
    }
    function cssVar(name, fallback) {
      const v = (getComputedStyle(document.documentElement).getPropertyValue(name) || "").trim();
      return v || fallback;
    }

    /* ---------- 数据 ---------- */
    async function loadAll(force) {
      if (st.loaded.data && !force) return;
      const requestId = ++st.loadSeq;
      notice("正在读取关系数据…");
      try {
        const res = await api.call("relations");
        if (requestId !== st.loadSeq) return;
        const data = (res && res.data) || {};
        st.edges = Array.isArray(data.edges) ? data.edges : [];
        st.profiles = Array.isArray(data.profiles) ? data.profiles : [];
        st.relations = Array.isArray(data.relations) ? data.relations : NETWORK_RELATIONS;
        st.loaded.data = true;
        const d = new Date(), p = n => String(n).padStart(2, "0");
        st.stamp = "已刷新 " + p(d.getHours()) + ":" + p(d.getMinutes()) + ":" + p(d.getSeconds());
        const stampEl = $("rel2Stamp");
        if (stampEl) stampEl.textContent = st.stamp;
        renderStats();
        notice("");
        buildView(st.view, true);
      } catch (e) {
        if (requestId !== st.loadSeq) return;
        notice("关系数据读取失败：" + (e && e.message ? e.message : e), true);
      }
    }

    function renderStats() {
      const peopleEl = $("relStatPeople");
      const edgesEl = $("relStatEdges");
      const groupsEl = $("relStatGroups");
      if (peopleEl) peopleEl.textContent = String(st.profiles.length);
      if (edgesEl) edgesEl.textContent = String(st.edges.length);
      const groups = {};
      st.profiles.forEach(p => {
        const g = String(p.last_group || "").trim();
        if (g) groups[g] = 1;
      });
      if (groupsEl) groupsEl.textContent = String(Object.keys(groups).length);
    }

    /* ---------- 图谱（旧版移植） ---------- */
    function computeGraphLayout() {
      const nodes = {}, deg = {}, adj = {};
      nodes["bot"] = {uid: "bot", name: "我", bot: true};
      st.edges.forEach((e) => {
        const a = String(e.a_uid || ""), b = String(e.b_uid || "");
        if (!a || !b) return;
        [a, b].forEach((u) => {
          if (!nodes[u]) {
            const p = profileByUid(u);
            nodes[u] = {uid: u, name: displayName(u), msg: (p && p.msg_count) || 0};
          }
          deg[u] = (deg[u] || 0) + 1;
        });
        (adj[a] = adj[a] || []).push(b);
        (adj[b] = adj[b] || []).push(a);
      });
      st.profiles.forEach((p) => {
        const u = String(p.uid || "");
        if (u && !nodes[u]) nodes[u] = {uid: u, name: displayName(u), msg: p.msg_count || 0};
      });
      const depth = {bot: 0};
      const queue = ["bot"];
      while (queue.length) {
        const cur = queue.shift();
        (adj[cur] || []).forEach((nx) => {
          if (depth[nx] === undefined) { depth[nx] = depth[cur] + 1; queue.push(nx); }
        });
      }
      const rings = {};
      Object.keys(nodes).forEach((u) => {
        const d = depth[u] !== undefined ? depth[u] : 99;
        (rings[d] = rings[d] || []).push(u);
      });
      const pos = {};
      const R0 = 80, RING = 110;
      Object.keys(rings).map(Number).sort((a, b) => a - b).forEach((d) => {
        const ring = rings[d];
        ring.sort((a, b) => (deg[b] || 0) - (deg[a] || 0));
        const radius = d === 0 ? 0 : (d === 99 ? R0 + RING * 3 : R0 + d * RING);
        ring.forEach((u, i) => {
          const ang = (i / Math.max(1, ring.length)) * Math.PI * 2 + d * 0.4;
          pos[u] = {x: Math.cos(ang) * radius, y: Math.sin(ang) * radius};
        });
      });
      return {nodes, deg, pos};
    }

    function edgeRelation(e) {
      const uidA = String(e.a_uid || ""), uidB = String(e.b_uid || "");
      if (uidA === "bot" || uidB === "bot") {
        const other = uidA === "bot" ? uidB : uidA;
        return e.relation || stageRel(stageOf(other));
      }
      return e.relation || "熟人";
    }
    function stageRel(stage) {
      return STAGE_REL[stage] || "";
    }

    function drawGraph() {
      const cv = $("rel2Canvas");
      if (!cv || !st.graph) return;
      const frame = $("rel2GraphFrame");
      const dpr = window.devicePixelRatio || 1;
      const W = frame.clientWidth || 700;
      const H = cv.clientHeight || 480;
      if (cv.width !== Math.round(W * dpr) || cv.height !== Math.round(H * dpr)) {
        cv.width = Math.round(W * dpr);
        cv.height = Math.round(H * dpr);
      }
      const ctx2 = cv.getContext("2d");
      ctx2.setTransform(dpr, 0, 0, dpr, 0, 0);
      const C = {
        text: cssVar("--t-text", "#1f2330"), faint: cssVar("--t-text-faint", "#8b91a0"),
        line: cssVar("--t-line", "rgba(31,35,48,.07)"), lineFirm: cssVar("--t-line-firm", "rgba(31,35,48,.14)"),
        accent: cssVar("--t-accent", "#d5478f"), ok: cssVar("--t-ok", "#17966b"),
        info: cssVar("--t-info", "#3b6fd4"), warn: cssVar("--t-warn", "#a16207"),
        risk: cssVar("--t-risk", "#e5484d"),
      };
      C["--t-accent"] = C.accent; C["--t-risk"] = C.risk; C["--t-ok"] = C.ok;
      C["--t-info"] = C.info; C["--t-warn"] = C.warn;
      ctx2.clearRect(0, 0, W, H);
      const g = st.graph, pos = g.pos, tf = st.tf;
      ctx2.save();
      ctx2.translate(W / 2 + tf.x, H / 2 + tf.y);
      ctx2.scale(tf.k, tf.k);
      st.edges.forEach((e) => {
        const a = pos[String(e.a_uid || "")], b = pos[String(e.b_uid || "")];
        if (!a || !b) return;
        const rel = edgeRelation(e);
        ctx2.strokeStyle = relColor(rel, C);
        ctx2.globalAlpha = rel ? 0.75 : 0.4;
        ctx2.lineWidth = rel === "恋人" ? 2 : 1.2;
        ctx2.beginPath();
        ctx2.moveTo(a.x, a.y);
        ctx2.lineTo(b.x, b.y);
        ctx2.stroke();
        ctx2.globalAlpha = 1;
      });
      const labelBudget = tf.k > 1.2 ? 400 : 60;
      const labeled = {bot: true};
      Object.keys(g.nodes)
        .filter(u => u !== "bot")
        .sort((a, b) => (g.nodes[b].msg || 0) - (g.nodes[a].msg || 0))
        .slice(0, labelBudget)
        .forEach(u => { labeled[u] = true; });
      Object.keys(g.nodes).forEach((u) => {
        const p = pos[u];
        if (!p) return;
        const n = g.nodes[u];
        const r = n.bot ? 9 : Math.max(3.5, Math.min(10, 3.5 + Math.sqrt(n.msg || 0) * 0.7));
        const rel = n.bot ? "" : (edgeRelationForUid(u) || stageRel(stageOf(u)));
        ctx2.beginPath();
        ctx2.arc(p.x, p.y, r, 0, Math.PI * 2);
        ctx2.fillStyle = n.bot ? C.accent : (rel ? relColor(rel, C) : C.faint);
        ctx2.fill();
        if (st.selUid === u) {
          ctx2.beginPath();
          ctx2.arc(p.x, p.y, r + 3.5, 0, Math.PI * 2);
          ctx2.strokeStyle = C.accent;
          ctx2.lineWidth = 2;
          ctx2.stroke();
        }
        if (labeled[u] || st.selUid === u) {
          ctx2.font = "11px system-ui, sans-serif";
          ctx2.fillStyle = C.text;
          ctx2.textAlign = "center";
          let name = String(n.name || "");
          if (name.length > 10) name = name.slice(0, 10) + "…";
          ctx2.fillText(name, p.x, p.y + r + 12);
        }
      });
      ctx2.restore();
      const stats = $("rel2GraphStats");
      if (stats) {
        const people = Object.keys(g.nodes).filter(u => u !== "bot").length;
        stats.textContent = people + " 人 · " + st.edges.length + " 条关系边";
      }
      const legend = $("rel2Legend");
      if (legend && !legend.dataset.built) {
        legend.dataset.built = "1";
        legend.innerHTML = ["恋人", "家人", "朋友", "熟人", "仇人"].map(rel =>
          '<span><i class="dotk" style="background:' + relColor(rel, C) + '"></i>' + rel + "</span>").join("")
          + '<span><i class="dotk" style="background:' + C.faint + '"></i>未设关系</span>';
      }
    }
    function edgeRelationForUid(uid) {
      for (let i = 0; i < st.edges.length; i++) {
        const e = st.edges[i];
        const a = String(e.a_uid || ""), b = String(e.b_uid || "");
        if ((a === "bot" && b === String(uid)) || (b === "bot" && a === String(uid))) return e.relation || "";
      }
      return "";
    }

    function showNodeCard(uid, clientX, clientY) {
      const card = $("rel2NodeCard");
      const frame = $("rel2GraphFrame");
      if (!card || !frame) return;
      if (!uid) { card.hidden = true; return; }
      const p = profileByUid(uid);
      const isBot = String(uid) === "bot";
      const rel = isBot ? "" : (edgeRelationForUid(uid) || stageRel(stageOf(uid)) || "未设");
      card.innerHTML = '<div class="nm">' + esc(displayName(uid)) + "</div>"
        + '<div class="meta">'
        + (isBot ? "终端本体" : "阶段 " + esc(stageOf(uid)) + " · 关系 " + esc(rel)
          + (p ? "<br/>消息 " + (p.msg_count || 0) + " · 好感 " + (p.affection || 0) : "<br/>无档案"))
        + '</div><div class="acts">'
        + (isBot ? "" : '<button class="btn small primary" data-act="open">看档案</button>'
          + '<button class="btn small" data-act="setrel">设关系</button>'
          + '<button class="btn small danger" data-act="deledge">删边</button>')
        + '<button class="btn small ghost" data-act="close">关闭</button></div>';
      card.hidden = false;
      const rect = frame.getBoundingClientRect();
      const x = Math.max(8, Math.min(clientX - rect.left + 14, rect.width - 230));
      const y = Math.max(8, Math.min(clientY - rect.top + 10, rect.height - 130));
      card.style.left = x + "px";
      card.style.top = y + "px";
      card.querySelector('[data-act="close"]').addEventListener("click", () => { card.hidden = true; });
      const openBtn = card.querySelector('[data-act="open"]');
      if (openBtn) openBtn.addEventListener("click", () => {
        card.hidden = true;
        switchView("people");
        openPerson(uid);
      });
      const setBtn = card.querySelector('[data-act="setrel"]');
      if (setBtn) setBtn.addEventListener("click", () => {
        const cur = edgeRelationForUid(uid) || stageRel(stageOf(uid)) || "朋友";
        const pick = window.prompt("关系阶段（" + NETWORK_RELATIONS.join("/") + "）：", cur);
        if (!pick) return;
        const value = String(pick).trim();
        if (NETWORK_RELATIONS.indexOf(value) < 0) { toast("未知关系：" + value, true); return; }
        api.call("relation_save", {a_uid: "bot", b_uid: String(uid), relation: value, note: "面板：图谱设关系"})
          .then(res => {
            if (res && res.code && res.code !== 0) throw new Error(res.msg || "保存失败");
            toast("关系已设为 " + value);
            return loadAll(true);
          })
          .catch(e => { toast("设关系失败：" + (e.message || e), true); });
      });
      const delBtn = card.querySelector('[data-act="deledge"]');
      if (delBtn) delBtn.addEventListener("click", async () => {
        const ok = await ctx.confirm({
          title: "删除关系边",
          body: "删除与「" + displayName(uid) + "」的关系边？",
          accept: "删除", danger: true,
        });
        if (!ok) return;
        api.call("relation_delete", {a_uid: "bot", b_uid: String(uid)})
          .then(res => {
            if (res && res.code && res.code !== 0) throw new Error(res.msg || "删除失败");
            toast("关系边已删除");
            return loadAll(true);
          })
          .catch(e => { toast("删边失败：" + (e.message || e), true); });
      });
    }

    function hitNode(clientX, clientY) {
      const cv = $("rel2Canvas");
      if (!cv || !st.graph) return null;
      const rect = cv.getBoundingClientRect();
      const tf = st.tf;
      const wx = (clientX - rect.left - rect.width / 2 - tf.x) / tf.k;
      const wy = (clientY - rect.top - rect.height / 2 - tf.y) / tf.k;
      let best = null, bestD = Infinity;
      Object.keys(st.graph.nodes).forEach((u) => {
        const p = st.graph.pos[u];
        if (!p) return;
        const n = st.graph.nodes[u];
        const r = n.bot ? 9 : Math.max(3.5, Math.min(10, 3.5 + Math.sqrt(n.msg || 0) * 0.7));
        const dx = p.x - wx, dy = p.y - wy;
        const d2 = dx * dx + dy * dy;
        const hitR = (r + 6) / Math.max(0.4, tf.k);
        if (d2 <= hitR * hitR && d2 < bestD) { best = u; bestD = d2; }
      });
      return best;
    }

    function bindGraphEvents() {
      const cv = $("rel2Canvas");
      if (!cv || cv.dataset.bound === "1") return;
      cv.dataset.bound = "1";
      let drag = null;
      cv.addEventListener("wheel", (ev) => {
        ev.preventDefault();
        const tf = st.tf;
        const rect = cv.getBoundingClientRect();
        const mx = ev.clientX - rect.left - rect.width / 2;
        const my = ev.clientY - rect.top - rect.height / 2;
        const wx = (mx - tf.x) / tf.k, wy = (my - tf.y) / tf.k;
        const k2 = Math.max(0.3, Math.min(4, tf.k * Math.exp(-ev.deltaY * 0.0012)));
        tf.k = k2;
        tf.x = mx - wx * k2;
        tf.y = my - wy * k2;
        drawGraph();
      }, {passive: false});
      cv.addEventListener("pointerdown", (ev) => {
        drag = {x: ev.clientX, y: ev.clientY, tx: st.tf.x, ty: st.tf.y, moved: false};
        cv.classList.add("panning");
        try { cv.setPointerCapture(ev.pointerId); } catch (e) {}
      });
      cv.addEventListener("pointermove", (ev) => {
        if (!drag) return;
        const dx = ev.clientX - drag.x, dy = ev.clientY - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
        st.tf.x = drag.tx + dx;
        st.tf.y = drag.ty + dy;
        drawGraph();
      });
      cv.addEventListener("pointerup", (ev) => {
        cv.classList.remove("panning");
        const wasDrag = drag && drag.moved;
        drag = null;
        if (wasDrag) return;
        const uid = hitNode(ev.clientX, ev.clientY);
        st.selUid = uid || "";
        drawGraph();
        showNodeCard(uid, ev.clientX, ev.clientY);
      });
      cv.addEventListener("pointerleave", () => { drag = null; cv.classList.remove("panning"); });
    }

    /* ---------- 人物档案 ---------- */
    function renderTierChips() {
      const box = $("rel2TierChips");
      if (!box) return;
      const tiers = ["全部"].concat(NETWORK_RELATIONS).concat(["普通", "其他"]);
      box.innerHTML = tiers.map(t => {
        const key = t === "全部" ? "" : t;
        return '<button type="button" class="rel2-chip' + ((st.tier || "全部") === t ? " active" : "")
          + '" data-tier="' + esc(key) + '">' + esc(t) + "</button>";
      }).join("");
      box.querySelectorAll("[data-tier]").forEach(btn => {
        btn.addEventListener("click", () => {
          st.tier = btn.dataset.tier;
          renderTierChips();
          renderPeopleList();
        });
      });
    }

    function personMatches(p, term) {
      if (!term) return true;
      return [p.uid, p.name, p.alias, p.relation, p.birthday]
        .filter(Boolean).join(" ").toLowerCase().indexOf(term) >= 0;
    }
    function personTier(p) {
      const rel = STAGE_REL[p.relation] || p.relation || "";
      if (NETWORK_RELATIONS.indexOf(rel) >= 0) return rel;
      if (!p.relation || p.relation === "普通") return "普通";
      return "其他";
    }

    function renderPeopleList() {
      const box = $("rel2PeopleList");
      if (!box) return;
      const term = (($("rel2PeopleQ") || {}).value || "").trim().toLowerCase();
      const list = st.profiles.filter(p => {
        if (!personMatches(p, term)) return false;
        if (!st.tier) return true;
        return personTier(p) === st.tier;
      });
      const count = $("rel2PeopleCount");
      if (count) count.textContent = list.length + " 人" + (st.profiles.length ? "（共 " + st.profiles.length + "）" : "");
      if (!list.length) {
        box.innerHTML = '<div class="rel2-empty">没有匹配的用户</div>';
        return;
      }
      box.innerHTML = list.slice(0, 200).map(p => {
        const rel = STAGE_REL[p.relation] || p.relation || "普通";
        return '<button type="button" class="rel2-person' + (st.selUid === String(p.uid) ? " active" : "")
          + '" data-uid="' + esc(p.uid) + '">'
          + '<span class="grow"><span class="t1">' + esc((p.name || p.uid || "未知") + (p.alias ? "（" + p.alias + "）" : "")) + "</span>"
          + '<span class="t2"><span>UID ' + esc(p.uid || "") + "</span><span>消息 " + (p.msg_count || 0) + "</span>"
          + (p.birthday ? "<span>生日 " + esc(p.birthday) + "</span>" : "") + "</span></span>"
          + '<span class="badge">' + esc(rel) + "</span></button>";
      }).join("");
      box.querySelectorAll("[data-uid]").forEach(btn => {
        btn.addEventListener("click", () => {
          st.selUid = btn.dataset.uid;
          renderPeopleList();
          openPerson(btn.dataset.uid);
        });
      });
    }

    function openPerson(uid) {
      const p = profileByUid(uid);
      const card = $("rel2PersonCard");
      const body = $("rel2PersonBody");
      const title = $("rel2PersonTitle");
      if (!card || !body || !title) return;
      if (!p) {
        title.textContent = "人物档案";
        body.innerHTML = '<div class="rel2-empty">没有这个用户的档案</div>';
        card.hidden = false;
        return;
      }
      title.textContent = "人物档案 · " + (p.name || p.uid);
      const stageOptions = STAGES.map(s =>
        '<option value="' + s + '"' + ((p.relation || "普通") === s ? " selected" : "") + ">" + s + "</option>").join("");
      const relOptions = ['<option value="">（不设边）</option>'].concat(NETWORK_RELATIONS.map(r => {
        const cur = edgeRelationForUid(uid) || stageRel(stageOf(uid));
        return '<option value="' + r + '"' + (cur === r ? " selected" : "") + ">" + r + "</option>";
      })).join("");
      body.innerHTML = '<div class="rel2-kv">'
        + '<div><span class="k">UID</span><br/><code>' + esc(p.uid) + '</code></div>'
        + '<div><span class="k">消息数</span><br/>' + (p.msg_count || 0) + '</div>'
        + '<div><span class="k">好感</span><br/>' + (p.affection || 0) + '</div>'
        + '<div><span class="k">生日</span><br/>' + esc(p.birthday || "未知") + '</div>'
        + '<div><span class="k">最近互动</span><br/>' + fmtTime(p.last_seen) + '</div>'
        + '<div><span class="k">最近所在群</span><br/>' + esc(p.last_group || "—") + '</div>'
        + '</div>'
        + '<div class="rel2-sec"><h4>档案编辑（保存即改权限阶段）</h4>'
        + '<div class="rel2-row"><span class="grow">阶段</span><select id="rel2PEdStage">' + stageOptions + "</select></div>"
        + '<div class="rel2-row"><span class="grow">关系边</span><select id="rel2PEdEdge">' + relOptions + "</select>"
        + '<button class="btn small primary" id="rel2PEdEdgeSave">存边</button></div>'
        + '<div class="rel2-row"><span class="grow">称呼</span><input id="rel2PEdAlias" class="input" value="' + esc(p.alias || "") + '" placeholder="例如：宝贝"/></div>'
        + '<div class="rel2-row"><span class="grow">好感</span><input id="rel2PEdAff" class="input" type="number" min="0" max="100" value="' + (p.affection || 0) + '"/></div>'
        + '<div class="rel2-row"><span class="grow">备注</span><input id="rel2PEdNotes" class="input" value="' + esc(p.notes || "") + '" placeholder="关于这个人的备注"/></div>'
        + '<div class="rel2-row"><button class="btn primary" id="rel2PSave">保存画像</button>'
        + '<button class="btn" id="rel2PChat">聊天记录 / 记忆</button></div></div>'
        + '<div class="rel2-sec" id="rel2PChatBox" hidden><h4>聊天记录 / 记忆</h4><div class="memory-list" id="rel2PChatList"></div></div>';
      card.hidden = false;
      $("rel2PSave").addEventListener("click", async () => {
        const payload = {
          uid: p.uid,
          name: p.name || "",
          alias: $("rel2PEdAlias").value.trim(),
          birthday: p.birthday || "",
          relation: $("rel2PEdStage").value,
          affection: Number($("rel2PEdAff").value || 0),
          notes: $("rel2PEdNotes").value.trim(),
        };
        try {
          const res = await api.call("profile_save", payload);
          if (res && res.code && res.code !== 0) throw new Error(res.msg || "保存失败");
          toast("画像已保存");
          await loadAll(true);
          renderPeopleList();
        } catch (e) {
          toast("保存失败：" + (e.message || e), true);
        }
      });
      $("rel2PEdEdgeSave").addEventListener("click", async () => {
        const rel = $("rel2PEdEdge").value;
        try {
          if (!rel) {
            await api.call("relation_delete", {a_uid: "bot", b_uid: String(p.uid)});
            toast("关系边已删除");
          } else {
            const res = await api.call("relation_save", {a_uid: "bot", b_uid: String(p.uid), relation: rel, note: "面板：档案设关系"});
            if (res && res.code && res.code !== 0) throw new Error(res.msg || "保存失败");
            toast("关系边已设为 " + rel);
          }
          await loadAll(true);
        } catch (e) {
          toast("关系边操作失败：" + (e.message || e), true);
        }
      });
      $("rel2PChat").addEventListener("click", async () => {
        const requestId = ++st.chatSeq;
        const boxEl = $("rel2PChatBox"), listEl = $("rel2PChatList");
        boxEl.hidden = false;
        listEl.innerHTML = '<div class="rel2-empty">读取中…</div>';
        try {
          const res = await api.call("chat_history", {uid: String(p.uid), limit: 50});
          if (requestId !== st.chatSeq) return;
          const data = (res && res.data) || {};
          const chat = Array.isArray(data.chat) ? data.chat : [];
          const memories = Array.isArray(data.memories) ? data.memories : [];
          let html = "";
          if (memories.length) {
            html += memories.slice(0, 20).map(m => {
              const text = m.content || m.text || m.summary || JSON.stringify(m);
              return '<div class="rel2-row"><span class="badge">记忆</span><span class="grow">' + esc(String(text).slice(0, 160)) + "</span></div>";
            }).join("");
          }
          if (chat.length) {
            html += chat.slice(-20).map(m => {
              const who = m.role === "assistant" || m.role === "bot" ? "她" : "他";
              return '<div class="rel2-row"><span class="badge">' + who + '</span><span class="grow">'
                + esc(String(m.content || m.text || "").slice(0, 160)) + "</span>"
                + "<span>" + fmtTime(m.created_at || m.time) + "</span></div>";
            }).join("");
          }
          listEl.innerHTML = html || '<div class="rel2-empty">没有聊天记录或记忆</div>';
        } catch (e) {
          if (requestId !== st.chatSeq) return;
          listEl.innerHTML = '<div class="rel2-empty">读取失败：' + esc(e.message || e) + "</div>";
        }
      });
    }

    /* ---------- 权限 · 分组 ---------- */
    function renderPerms() {
      const stageBox = $("rel2StageTable");
      if (stageBox) {
        stageBox.innerHTML = st.profiles.length
          ? '<div class="rel2-row" style="flex-wrap:wrap">' + STAGES.map(s => {
              const n = st.profiles.filter(p => (p.relation || "普通") === s).length;
              return '<span class="badge" title="' + esc(STAGE_MEANING[s] || "") + '">' + s + " × " + n + "</span>";
            }).join("") + "</div>"
          + '<div class="rel2-hint">' + STAGES.map(s => "<div>" + esc(s) + " → " + esc(STAGE_MEANING[s] || "") + "</div>").join("") + "</div>"
          : '<div class="rel2-empty">还没有画像</div>';
      }
      const edgeBox = $("rel2EdgeList");
      const edgeCount = $("rel2EdgeCount");
      if (edgeBox) {
        const botEdges = st.edges.filter(e => String(e.a_uid) === "bot" || String(e.b_uid) === "bot");
        if (edgeCount) edgeCount.textContent = botEdges.length + " 条";
        edgeBox.innerHTML = botEdges.length
          ? botEdges.slice(0, 100).map(e => {
              const uid = String(e.a_uid) === "bot" ? String(e.b_uid) : String(e.a_uid);
              const opts = NETWORK_RELATIONS.map(r =>
                '<option value="' + r + '"' + ((e.relation || "") === r ? " selected" : "") + ">" + r + "</option>").join("");
              return '<div class="rel2-row"><strong class="grow">' + esc(displayName(uid)) + "</strong>"
                + '<span class="badge">' + esc(e.relation || "—") + "</span>"
                + '<select class="input" style="width:110px" data-edge-uid="' + esc(uid) + '">' + opts + "</select>"
                + '<button class="btn small primary" data-edge-save="' + esc(uid) + '">保存</button>'
                + '<button class="btn small danger" data-edge-del="' + esc(uid) + '">删除</button></div>';
            }).join("")
          : '<div class="rel2-empty">还没有 bot ↔ 用户的关系边（图谱里点节点「设关系」）</div>';
        edgeBox.querySelectorAll("[data-edge-save]").forEach(btn => {
          btn.addEventListener("click", () => {
            const uid = btn.dataset.edgeSave;
            const sel = edgeBox.querySelector('select[data-edge-uid="' + uid + '"]');
            if (!sel) return;
            api.call("relation_save", {a_uid: "bot", b_uid: uid, relation: sel.value, note: "面板：边管理"})
              .then(res => {
                if (res && res.code && res.code !== 0) throw new Error(res.msg || "保存失败");
                toast("已保存");
                return loadAll(true);
              })
              .catch(e => { toast("保存失败：" + (e.message || e), true); });
          });
        });
        edgeBox.querySelectorAll("[data-edge-del]").forEach(btn => {
          btn.addEventListener("click", async () => {
            const uid = btn.dataset.edgeDel;
            const ok = await ctx.confirm({
              title: "删除关系边",
              body: "删除与「" + displayName(uid) + "」的关系边？",
              accept: "删除", danger: true,
            });
            if (!ok) return;
            api.call("relation_delete", {a_uid: "bot", b_uid: uid})
              .then(res => {
                if (res && res.code && res.code !== 0) throw new Error(res.msg || "删除失败");
                toast("已删除");
                return loadAll(true);
              })
              .catch(e => { toast("删除失败：" + (e.message || e), true); });
          });
        });
      }
      const groupBox = $("rel2GroupList");
      const groupCount = $("rel2GroupCount");
      if (groupBox) {
        const groups = {};
        st.profiles.forEach(p => {
          const g = String(p.last_group || "").trim();
          if (!g) return;
          (groups[g] = groups[g] || []).push(p);
        });
        const gkeys = Object.keys(groups).sort((a, b) => groups[b].length - groups[a].length);
        if (groupCount) groupCount.textContent = gkeys.length + " 个群";
        groupBox.innerHTML = gkeys.length
          ? gkeys.slice(0, 40).map(g => {
              return '<div class="rel2-group-card"><div class="rel2-row"><strong class="grow">群 ' + esc(g) + "</strong>"
                + '<span class="badge">' + groups[g].length + " 人</span></div>"
                + '<div class="rel2-chips">' + groups[g].slice(0, 30).map(p =>
                    '<button type="button" class="rel2-chip" data-gmem-uid="' + esc(p.uid) + '" data-gmem-group="' + esc(g) + '">'
                    + esc(p.name || p.alias || p.uid) + "</button>").join("")
                + (groups[g].length > 30 ? '<span class="rel2-hint">…等 ' + groups[g].length + " 人</span>" : "")
                + "</div></div>";
            }).join("")
          : '<div class="rel2-empty">还没有群分组数据（画像的 last_group）</div>';
        groupBox.querySelectorAll("[data-gmem-uid]").forEach(btn => {
          btn.addEventListener("click", () => {
            switchView("gmem");
            const sel = $("rel2GmemGroup");
            if (sel) {
              for (let i = 0; i < sel.options.length; i++) {
                if (sel.options[i].value === btn.dataset.gmemGroup) { sel.selectedIndex = i; break; }
              }
            }
            const uidSel = $("rel2GmemUid");
            if (uidSel) {
              for (let j = 0; j < uidSel.options.length; j++) {
                if (uidSel.options[j].value === btn.dataset.gmemUid) { uidSel.selectedIndex = j; break; }
              }
            }
            loadGmemMembers(btn.dataset.gmemGroup);
          });
        });
      }
    }

    /* ---------- 群记忆 ---------- */
    function gmemGroups() {
      const seen = {};
      st.profiles.forEach(p => {
        const g = String(p.last_group || "").trim();
        if (g) seen[g] = (seen[g] || 0) + 1;
      });
      return Object.keys(seen).sort((a, b) => seen[b] - seen[a]);
    }

    function fillGmemSelectors() {
      const gsel = $("rel2GmemGroup");
      const usel = $("rel2GmemUid");
      const groups = gmemGroups();
      if (gsel) {
        const curG = gsel.value;
        gsel.innerHTML = groups.length
          ? groups.map(g => '<option value="' + esc(g) + '">群 ' + esc(g) + "</option>").join("")
          : '<option value="">（暂无群数据）</option>';
        if (curG && groups.indexOf(curG) >= 0) gsel.value = curG;
      }
      if (usel) {
        usel.innerHTML = st.profiles.length
          ? st.profiles.slice(0, 300).map(p =>
              '<option value="' + esc(p.uid) + '">' + esc((p.name || p.alias || p.uid) + "（" + p.uid + "）") + "</option>").join("")
          : '<option value="">（暂无画像）</option>';
      }
    }

    async function loadGmemMembers(groupKey) {
      const box = $("rel2GmemMembers");
      if (!box) return;
      const g = String(groupKey || ($("rel2GmemGroup") || {}).value || "").trim();
      if (!g) {
        box.innerHTML = '<div class="rel2-empty">没有可用的群（画像 last_group 为空）</div>';
        return;
      }
      const members = st.profiles.filter(p => String(p.last_group || "").trim() === g);
      box.innerHTML = members.length
        ? members.slice(0, 100).map(p => {
            return '<button type="button" class="rel2-person" data-gm-uid="' + esc(p.uid) + '">'
              + '<span class="grow"><span class="t1">' + esc(p.name || p.alias || p.uid) + "</span>"
              + '<span class="t2"><span>消息 ' + (p.msg_count || 0) + "</span><span>最近 " + fmtTime(p.last_seen) + "</span></span></span>"
              + '<span class="badge">' + esc(STAGE_REL[p.relation] || p.relation || "普通") + "</span></button>";
          }).join("")
        : '<div class="rel2-empty">这个群还没有成员记录</div>';
      box.querySelectorAll("[data-gm-uid]").forEach(btn => {
        btn.addEventListener("click", () => { loadGmemMemories(btn.dataset.gmUid); });
      });
    }

    async function loadGmemMemories(uid) {
      const requestId = ++st.gmemSeq;
      const card = $("rel2GmemMemberCard");
      const title = $("rel2GmemMemberTitle");
      const listEl = $("rel2GmemMemories");
      if (!card || !listEl) return;
      title.textContent = "成员记忆 · " + displayName(uid);
      card.hidden = false;
      listEl.innerHTML = '<div class="rel2-empty">读取中…</div>';
      try {
        const res = await api.call("chat_history", {uid: String(uid), limit: 50});
        if (requestId !== st.gmemSeq) return;
        const data = (res && res.data) || {};
        const memories = Array.isArray(data.memories) ? data.memories : [];
        const chat = Array.isArray(data.chat) ? data.chat : [];
        let html = "";
        if (memories.length) {
          html += memories.slice(0, 20).map(m => {
            const text = m.content || m.text || m.summary || JSON.stringify(m);
            const scope = m.scope || m.scope_type || "";
            return '<div class="rel2-row"><span class="badge">记忆' + (scope ? " · " + esc(String(scope)) : "") + "</span>"
              + '<span class="grow">' + esc(String(text).slice(0, 160)) + "</span></div>";
          }).join("");
        }
        if (chat.length) {
          html += chat.slice(-15).map(m => {
            const who = m.role === "assistant" || m.role === "bot" ? "她" : "他";
            return '<div class="rel2-row"><span class="badge">' + who + "</span>"
              + '<span class="grow">' + esc(String(m.content || m.text || "").slice(0, 160)) + "</span></div>";
          }).join("");
        }
        listEl.innerHTML = html || '<div class="rel2-empty">这个成员还没有记忆/聊天记录</div>';
      } catch (e) {
        if (requestId !== st.gmemSeq) return;
        listEl.innerHTML = '<div class="rel2-empty">读取失败：' + esc(e.message || e) + "</div>";
      }
    }

    function bindGmemForm() {
      const save = $("rel2GmemSave");
      if (save && save.dataset.bound !== "1") {
        save.dataset.bound = "1";
        save.addEventListener("click", async () => {
          const uid = ($("rel2GmemUid") || {}).value || "";
          const text = ($("rel2GmemText") || {}).value || "";
          const group = String(($("rel2GmemGroup") || {}).value || "").trim();
          if (!uid) { toast("先选成员", true); return; }
          if (!text.trim()) { toast("写点内容再记住", true); return; }
          try {
            const res = await api.call("memory_add", {
              uid: String(uid), content: text.trim(), kind: "manual",
              tier: Number(($("rel2GmemTier") || {}).value || 1),
              scope: "group", group_id: group,
            });
            if (res && res.code && res.code !== 0) throw new Error(res.msg || "写入失败");
            toast("已记住（group scope" + (group ? " · " + group : "") + "）");
            $("rel2GmemText").value = "";
            loadGmemMemories(uid);
          } catch (e) {
            toast("记住失败：" + (e.message || e), true);
          }
        });
      }
      const loadBtn = $("rel2GmemLoad");
      if (loadBtn && loadBtn.dataset.bound !== "1") {
        loadBtn.dataset.bound = "1";
        loadBtn.addEventListener("click", () => { loadGmemMembers(($("rel2GmemGroup") || {}).value); });
      }
      const closeBtn = $("rel2GmemMemberClose");
      if (closeBtn && closeBtn.dataset.bound !== "1") {
        closeBtn.dataset.bound = "1";
        closeBtn.addEventListener("click", () => { $("rel2GmemMemberCard").hidden = true; });
      }
    }

    /* ---------- 子页切换 / 初始化 ---------- */
    function switchView(view) {
      st.view = view;
      host.querySelectorAll(".rel2-view").forEach(el => {
        el.hidden = el.id !== "rel2-view-" + view;
      });
      host.querySelectorAll(".rel2-tab").forEach(btn => {
        const on = btn.dataset.rview === view;
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-selected", String(on));
      });
      const viewEl = $("relStatView");
      if (viewEl) {
        viewEl.textContent = {graph: "关系图谱", people: "人物档案", perms: "权限 · 分组", gmem: "群记忆"}[view] || view;
      }
      buildView(view, false);
      if (view === "graph") drawGraph();
    }

    function buildView(view, force) {
      if (view === "graph") {
        st.graph = computeGraphLayout();
        bindGraphEvents();
        if (force) st.tf = {k: 1, x: 0, y: 0};
        drawGraph();
      } else if (view === "people") {
        renderTierChips();
        renderPeopleList();
      } else if (view === "perms") {
        renderPerms();
      } else if (view === "gmem") {
        fillGmemSelectors();
        bindGmemForm();
        const g = ($("rel2GmemGroup") || {}).value;
        if (g) loadGmemMembers(g);
      }
    }

    function bindStatic() {
      const tabs = $("rel2Tabs");
      if (tabs && tabs.dataset.bound !== "1") {
        tabs.dataset.bound = "1";
        tabs.querySelectorAll(".rel2-tab").forEach(btn => {
          btn.addEventListener("click", () => { switchView(btn.dataset.rview); });
        });
      }
      const refresh = $("rel2Refresh");
      if (refresh && refresh.dataset.bound !== "1") {
        refresh.dataset.bound = "1";
        refresh.addEventListener("click", () => { loadAll(true); });
      }
      const q = $("rel2PeopleQ");
      if (q && q.dataset.bound !== "1") {
        q.dataset.bound = "1";
        q.addEventListener("keydown", ev => { if (ev.key === "Enter") renderPeopleList(); });
      }
      const search = $("rel2PeopleSearch");
      if (search && search.dataset.bound !== "1") {
        search.dataset.bound = "1";
        search.addEventListener("click", renderPeopleList);
      }
      const close = $("rel2PersonClose");
      if (close && close.dataset.bound !== "1") {
        close.dataset.bound = "1";
        close.addEventListener("click", () => { $("rel2PersonCard").hidden = true; });
      }
      const resizeTimer = {id: null};
      window.addEventListener("resize", () => {
        clearTimeout(resizeTimer.id);
        resizeTimer.id = setTimeout(() => {
          if (st.inited && st.view === "graph" && st.graph) drawGraph();
        }, 150);
      });
      /* 切主题立刻重绘图谱（边色/节点色走 token） */
      document.addEventListener("amo:theme", () => {
        if (st.inited && st.view === "graph" && st.graph) drawGraph();
      });
    }

    if (!st.inited) {
      st.inited = true;
      bindStatic();
    }
    loadAll(false).then(() => {
      buildView(st.view, false);
      if (st.view === "graph") drawGraph();
    });
  }

  window.AmoDashRegister({id: "relations", mount: build});
})();