/* ============================================================
   ③ 情绪状态 · page-mood.js
   数据面：/mental（轻接口，5 秒轮询）＋ /status（主导心情/生理）。
   呈现：当前心情 hero → 三张雷达（九维内在/群聊注意层/日程驱动，
   canvas 抄旧版 drawRadar）→ 七情六欲读数 → 态度矩阵与意愿档
   （attitude/willingness 纯函数按 emotion_extras.py 同口径移植，
   心情×关系交叉出「像人」的分支；意愿四档直接给说话指导）。
   ============================================================ */
"use strict";
(function () {
  /* ---- 雷达轴定义（与旧版一致） ---- */
  const INNER_AXES = [
    ["pleasure", "愉悦"], ["arousal", "激活"], ["security", "安全"],
    ["certainty", "确定"], ["autonomy", "自主"], ["agency", "掌控"],
    ["affiliation", "亲密"], ["attachment", "依恋"], ["exploration", "探索"],
  ];
  const ATTENTION_AXES = [
    ["attention", "关注"], ["window", "窗口"], ["thread", "线索"],
    ["people", "参与"], ["warmth", "温度"], ["signal", "纯度"],
  ];
  const DRIVE_AXES = [
    ["photo", "拍照"], ["chat", "聊天"], ["social", "说说"],
    ["quiet", "安静"], ["energy", "精力"], ["density", "密度"],
  ];
  const ATTENTION_CN = {ATTENTIVE: "在听", RECENT: "刚参与", DORMANT: "潜水"};

  /* ---- 态度矩阵/意愿（emotion_extras.py 同口径移植） ---- */
  const BOND_FRIEND = 0.30, BOND_SPECIAL = 0.55;
  const BEHAVIOR = {
    quiet: "这次可以只回一两个字，或者说完一句就停，别主动扩写",
    short: "话比平时短，但语气不用冷，别催对方走",
    normal: "正常回应，语气自然，可以软一点",
    open: "可以多说一点，语气轻快些，也可以主动问一句",
  };
  const BEHAVIOR_LABEL = {quiet: "安静档", short: "简短档", normal: "正常档", open: "健谈档"};

  function moodFromPleasure(pleasure) {
    let p = Number(pleasure);
    if (!Number.isFinite(p)) p = 0.5;
    p = Math.max(0, Math.min(1, p));
    return Math.max(-1, Math.min(1, (p - 0.5) * 2.0));
  }
  function willingness(mood, patience, warmth, energy) {
    mood = (Number(mood) + 1) / 2;
    warmth = (Number(warmth) + 1) / 2;
    patience = Number(patience);
    energy = Number(energy);
    if (![mood, warmth, patience, energy].every(Number.isFinite)) return 0.5;
    let value = 0.55 * mood + 0.25 * patience + 0.20 * warmth;
    if (energy < 0.30) value *= 0.8;
    return Math.max(0, Math.min(1, value));
  }
  function behaviorKey(willing) {
    if (willing < 0.35) return "quiet";
    if (willing < 0.52) return "short";
    if (willing < 0.70) return "normal";
    return "open";
  }
  function attitudeCompute(mood, energy, patience, warmth, bond) {
    const close = warmth >= 0.12 || bond >= BOND_FRIEND;
    const far = warmth <= -0.05;
    const special = bond >= BOND_SPECIAL;
    const extra = [];
    let tag, hint;
    if (mood <= -0.25) {
      if (close) { tag = "闷着，想找人陪"; hint = "心情低，但对这个人有依赖：会想说话、会找他，只是嘴上不承认"; }
      else if (far) { tag = "低气压，不爱搭理"; hint = "心情低，对这个人也没好感：回得很短，能不接就不接"; }
      else { tag = "闷，不太想说话"; hint = "心情低，对这个人只是认识：话少、回得敷衍，但不会翻脸"; }
    } else if (mood >= 0.35) {
      if (close) { tag = "心情好，话多"; hint = "心情好，又对这个人亲近：愿意多说、会主动找话、语气轻快"; }
      else { tag = "心情不错"; hint = "心情好，但对这个人保持距离：礼貌、话不多、不主动"; }
    } else {
      if (close) { tag = "平常，偏亲近"; hint = "心情一般，对这个人熟悉：正常聊天，语气随意"; }
      else { tag = "平常"; hint = "心情一般，对这个人没什么特别：正常回应，不多说"; }
    }
    if (energy < 0.30) extra.push("困");
    if (patience < 0.25) extra.push("没耐心");
    const willing = willingness(mood, patience, warmth, energy);
    return {tag, extra, hint, close, special, willing, behavior: behaviorKey(willing)};
  }

  /* ---- 雷达绘制（旧版 drawRadar 移植，颜色走 token） ---- */
  function labelsOf(defs) {
    const labels = {};
    defs.forEach(([key, label]) => { labels[key] = label; });
    return labels;
  }
  function topOf(labels, values) {
    let name = "", best = -1;
    Object.keys(labels).forEach((key) => {
      const value = Number(values[key] || 0);
      if (value > best) { best = value; name = labels[key]; }
    });
    return best > 0 ? name : "";
  }
  function drawRadar(canvas, keys, labels, values) {
    if (!canvas) return;
    const cell = canvas.parentElement;
    const width = Math.max(96, Math.floor((cell && cell.clientWidth) || 240));
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(width * dpr);
    canvas.style.width = "100%";
    canvas.style.height = "auto";
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, width);
    const cx = width / 2, cy = width / 2;
    const radius = width / 2 - Math.max(14, width * 0.16);
    const step = (Math.PI * 2) / Math.max(1, keys.length);
    const cssVars = getComputedStyle(document.documentElement);
    const radarGrid = (cssVars.getPropertyValue("--canvas-grid") || "").trim() || "rgba(128,128,128,.26)";
    const radarLabel = (cssVars.getPropertyValue("--canvas-label") || "").trim() || "rgba(120,120,128,.9)";
    const radarFill = (cssVars.getPropertyValue("--canvas-fill") || "").trim() || "rgba(232,72,154,.16)";
    const radarStroke = (cssVars.getPropertyValue("--t-accent") || "").trim() || "#d5478f";
    ctx.strokeStyle = radarGrid;
    ctx.lineWidth = 1;
    for (let ring = 1; ring <= 3; ring += 1) {
      ctx.beginPath();
      keys.forEach((_, i) => {
        const angle = -Math.PI / 2 + step * i;
        const r = radius * ring / 3;
        const x = cx + Math.cos(angle) * r;
        const y = cy + Math.sin(angle) * r;
        if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
      });
      ctx.closePath();
      ctx.stroke();
    }
    ctx.font = Math.max(9, Math.round(width * 0.055)) + "px system-ui, sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    const points = [];
    keys.forEach((key, i) => {
      const angle = -Math.PI / 2 + step * i;
      const value = Math.max(0, Math.min(100, Number(values[key] || 0)));
      const r = radius * value / 100;
      points.push([cx + Math.cos(angle) * r, cy + Math.sin(angle) * r]);
      ctx.beginPath();
      ctx.moveTo(cx, cy);
      ctx.lineTo(cx + Math.cos(angle) * radius, cy + Math.sin(angle) * radius);
      ctx.stroke();
      const lx = cx + Math.cos(angle) * (radius + Math.max(8, width * 0.075));
      const ly = cy + Math.sin(angle) * (radius + Math.max(8, width * 0.075));
      ctx.fillStyle = radarLabel;
      ctx.fillText(labels[key], lx, ly);
    });
    if (!points.length) return;
    ctx.beginPath();
    points.forEach(([x, y], i) => { if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
    ctx.closePath();
    ctx.fillStyle = radarFill;
    ctx.fill();
    ctx.strokeStyle = radarStroke;
    ctx.lineWidth = 1.5;
    ctx.stroke();
    points.forEach(([x, y]) => {
      ctx.beginPath();
      ctx.arc(x, y, 2.2, 0, Math.PI * 2);
      ctx.fillStyle = radarStroke;
      ctx.fill();
    });
  }
  function drawAxes(canvas, defs, source) {
    const labels = labelsOf(defs);
    const keys = defs.map((item) => item[0]);
    const values = {};
    keys.forEach((key) => {
      const raw = Number((source || {})[key] || 0);
      values[key] = Math.max(0, Math.min(100, Math.round(raw <= 1 ? raw * 100 : raw)));
    });
    drawRadar(canvas, keys, labels, values);
  }

  let st = null;

  /* ---- 会话趋势采样：主导心情强度，打开期间攒点（当天有效，最多 240 点） ----
     纯客户端环形缓冲＋localStorage：不新增后端接口，只画「本页看着的这段」，
     不冒充历史曲线。 */
  const SESSION_KEY = "amo_mood_session_v1";
  const SESSION_CAP = 240;
  let sessionBuf = [];

  function sessionDay() {
    const d = new Date();
    return d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
  }
  function loadSession() {
    sessionBuf = [];
    try {
      const raw = JSON.parse(localStorage.getItem(SESSION_KEY) || "null");
      if (raw && raw.day === sessionDay() && Array.isArray(raw.samples)) {
        sessionBuf = raw.samples.filter(s => Array.isArray(s) && s.length === 2
          && Number.isFinite(s[0]) && Number.isFinite(s[1])).slice(-SESSION_CAP);
      }
    } catch (error) { sessionBuf = []; }
  }
  function pushSession(value) {
    const t = Date.now();
    const last = sessionBuf[sessionBuf.length - 1];
    if (last && t - last[0] < 4000) return;
    sessionBuf.push([t, Math.max(0, Math.min(100, value))]);
    if (sessionBuf.length > SESSION_CAP) sessionBuf = sessionBuf.slice(-SESSION_CAP);
    try {
      localStorage.setItem(SESSION_KEY, JSON.stringify({day: sessionDay(), samples: sessionBuf}));
    } catch (error) { /* 存不下就不存，不影响页面 */ }
    if (st && st.spark) st.spark();
  }

  function build(host, ctx) {
    st = {data: null, timer: null, spark: null};
    loadSession();
    const HEARTFLOW = [
      ["joy", "喜"], ["anger", "怒"], ["sadness", "哀"], ["fear", "惧"],
      ["love", "爱"], ["hate", "恶"], ["desire", "欲"],
    ];
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7z"/><path d="M3.5 12h4l1.5-3 2 5 1.5-2h4"/></svg></span>'
      + '<div class="ph-main"><h1>情绪状态</h1><p class="ph-sub">心相 · 七情六欲 · 态度矩阵 · 意愿档（/mental 轻接口 5 秒一刷）</p></div>'
      + '<div class="ph-side"><span class="badge" id="mdStamp">—</span><button class="btn" id="mdRefresh" type="button">刷新</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<section class="sect md-hero">'
      + '<div class="md-hero-top">'
      + '<div><div class="label">此刻心相</div><div class="md-dominant" id="mdDominant">读取中…</div>'
      + '<div class="sub" id="mdSummary">—</div></div>'
      + '<div class="md-score"><span id="mdScore">--</span><small>/100</small></div>'
      + '</div>'
      + '<div class="sub" id="mdPhysio">—</div>'
      + '<div class="sub" id="mdTrend"></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>会话趋势</h3><span class="sect-sub">主导心情强度采样 · 仅本页打开期间 · 当天有效（最多 240 点）</span></div>'
      + '<div class="spark-wrap"><canvas id="mdSpark" aria-label="会话心情趋势迷你图"></canvas></div>'
      + '<div class="spark-meta" id="mdSparkMeta"></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>三张雷达</h3><span class="sect-sub">九维内在状态 · 群聊注意层 · 日程驱动</span></div>'
      + '<div class="md-radars">'
      + '<div class="md-radar"><canvas id="mdRadarInner"></canvas><div class="sub md-cap" id="mdCapInner">内在状态 · 九维</div></div>'
      + '<div class="md-radar"><canvas id="mdRadarAttention"></canvas><div class="sub md-cap" id="mdCapAttention">群聊注意层</div></div>'
      + '<div class="md-radar"><canvas id="mdRadarSchedule"></canvas><div class="sub md-cap" id="mdCapSchedule">日程驱动</div></div>'
      + '</div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>态度矩阵 × 意愿档</h3><span class="sect-sub">心情 × 关系远近交叉（emotion_extras 同口径）</span></div>'
      + '<div class="md-attitude" id="mdAttitude"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>七情六欲</h3><span class="sect-sub">legacy 镜像读数（安静基线 50）</span></div>'
      + '<div class="md-heartflow" id="mdHeartflow"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'
      + '</div>';

    /* ---- 会话 sparkline：发丝网格＋面积＋描边，颜色全走 token ---- */
    function drawSpark() {
      const canvas = host.querySelector("#mdSpark");
      const meta = host.querySelector("#mdSparkMeta");
      if (!canvas || !meta) return;
      const wrap = canvas.parentElement;
      const width = Math.max(140, Math.floor((wrap && wrap.clientWidth) || 320));
      const height = 56;
      const dpr = window.devicePixelRatio || 1;
      canvas.width = Math.round(width * dpr);
      canvas.height = Math.round(height * dpr);
      canvas.style.width = "100%";
      canvas.style.height = height + "px";
      const ctx2 = canvas.getContext("2d");
      ctx2.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx2.clearRect(0, 0, width, height);
      const cssVars = getComputedStyle(document.documentElement);
      const gridColor = (cssVars.getPropertyValue("--canvas-grid") || "").trim() || "rgba(128,128,128,.2)";
      const fillColor = (cssVars.getPropertyValue("--canvas-fill") || "").trim() || "rgba(213,71,143,.13)";
      const strokeColor = (cssVars.getPropertyValue("--t-accent") || "").trim() || "#d5478f";
      const pad = 5;
      ctx2.strokeStyle = gridColor;
      ctx2.lineWidth = 1;
      [pad, height / 2, height - pad].forEach((yy) => {
        ctx2.beginPath();
        ctx2.moveTo(0, yy);
        ctx2.lineTo(width, yy);
        ctx2.stroke();
      });
      if (sessionBuf.length < 2) {
        meta.textContent = sessionBuf.length
          ? "已采 " + sessionBuf.length + " 点 · 再等几秒出趋势"
          : "还没有采样：心情接口读到主导强度后自动攒点（约 5 秒一次）";
        return;
      }
      const t0 = sessionBuf[0][0];
      const t1 = sessionBuf[sessionBuf.length - 1][0];
      const xOf = t => pad + (t1 === t0 ? (width - pad * 2) / 2 : (t - t0) / (t1 - t0) * (width - pad * 2));
      const yOf = v => pad + (1 - v / 100) * (height - pad * 2);
      ctx2.beginPath();
      sessionBuf.forEach(([t, v], i) => {
        const px = xOf(t), py = yOf(v);
        if (i === 0) ctx2.moveTo(px, py); else ctx2.lineTo(px, py);
      });
      ctx2.strokeStyle = strokeColor;
      ctx2.lineWidth = 1.5;
      ctx2.stroke();
      ctx2.lineTo(xOf(t1), height - pad);
      ctx2.lineTo(xOf(t0), height - pad);
      ctx2.closePath();
      ctx2.fillStyle = fillColor;
      ctx2.fill();
      const values = sessionBuf.map(s => s[1]);
      const lo = Math.round(Math.min.apply(null, values));
      const hi = Math.round(Math.max.apply(null, values));
      const latest = Math.round(values[values.length - 1]);
      const fmt = t => new Date(t).toLocaleTimeString("zh-CN", {hour12: false, hour: "2-digit", minute: "2-digit"});
      meta.textContent = "样本 " + sessionBuf.length + " · " + fmt(t0) + " – " + fmt(t1)
        + " · 低 " + lo + " / 高 " + hi + " / 当前 " + latest;
    }
    st.spark = drawSpark;

    /* ---- 渲染 ---- */
    function renderHero() {
      const mental = (st.data && st.data.mental) || {};
      const emotion = mental.emotion || {};
      const scores = mental.scores || {};
      const state = emotion.state || "";
      host.querySelector("#mdDominant").textContent = state || "—";
      const score = Number(scores[state]);
      host.querySelector("#mdScore").textContent = Number.isFinite(score) ? String(Math.round(score * 100)) : "--";
      host.querySelector("#mdSummary").textContent = mental.summary ? "心相：" + mental.summary : "—";
      const trend = Number(emotion.trend || 0);
      host.querySelector("#mdTrend").textContent = trend
        ? (trend > 0 ? "趋势：回升 ↑" : "趋势：走低 ↓") + "（强度 " + Math.round(Number(emotion.intensity || 0) * 100) + "）"
        : "强度 " + Math.round(Number(emotion.intensity || 0) * 100);
      const inner = mental.inner || {};
      const capInner = host.querySelector("#mdCapInner");
      if (capInner) {
        const top = topOf(labelsOf(INNER_AXES), inner);
        capInner.textContent = "内在状态 · " + (state || "—") + (top ? " · " + top : "");
      }
    }

    function renderPhysio() {
      const p = (st.data && st.data.physiology) || {};
      const values = (st.data && st.data.heartflow) || {};
      const pick = (name) => (p[name] !== undefined && p[name] !== null) ? p[name] : values[name];
      const parts = [];
      const hunger = pick("hunger_drive");
      const energy = pick("energy");
      const fatigue = pick("fatigue");
      if (hunger != null) parts.push("饿 " + Math.round(Number(hunger) || 0));
      if (energy != null) parts.push("精力 " + Math.round(Number(energy) || 0));
      if (fatigue != null) parts.push("疲劳 " + Math.round(Number(fatigue) || 0));
      host.querySelector("#mdPhysio").textContent = parts.length ? "生理：" + parts.join(" · ") : "生理：—";
    }

    function renderRadars() {
      const mental = (st.data && st.data.mental) || {};
      const attention = (st.data && st.data.attention) || {};
      const drive = (st.data && st.data.schedule_drive) || {};
      drawAxes(host.querySelector("#mdRadarInner"), INNER_AXES, mental.inner || {});
      drawAxes(host.querySelector("#mdRadarAttention"), ATTENTION_AXES, attention.axes || {});
      drawAxes(host.querySelector("#mdRadarSchedule"), DRIVE_AXES, drive);
      const capAttention = host.querySelector("#mdCapAttention");
      const room = String(attention.room || "");
      const stateText = ATTENTION_CN[String(attention.state || "")] || "";
      if (capAttention) {
        capAttention.textContent = "群聊注意层 · " + (room ? room + (stateText ? " · " + stateText : "") : "没有群在听");
      }
      const capSchedule = host.querySelector("#mdCapSchedule");
      const scene = String(drive.scene || "");
      if (capSchedule) capSchedule.textContent = "日程驱动 · " + (scene ? scene.slice(0, 8) : "—");
    }

    function renderAttitude() {
      const box = host.querySelector("#mdAttitude");
      const mental = (st.data && st.data.mental) || {};
      const inner = mental.inner || {};
      const axes = mental.axes || {};
      const rel = mental.relation || {};
      const mood = moodFromPleasure(inner.pleasure != null ? inner.pleasure : 0.5);
      const energy = Number(axes.energy != null ? axes.energy : 0.6);
      const stress = Number(axes.stress != null ? axes.stress : 0.25);
      const patience = Math.max(0, Math.min(1, 1 - stress));
      const warmth = ["亲近", "依恋"].includes(String(rel.stage || "")) ? 0.2 : 0;
      const bond = Number(rel.attachment != null ? rel.attachment : 0.55);
      const att = attitudeCompute(mood, energy, patience, warmth, bond);
      const behavior = BEHAVIOR[att.behavior];
      box.innerHTML = ""
        + '<div class="md-att-main">'
        + '<span class="md-att-tag">' + ctx.api.esc(att.tag) + '</span>'
        + att.extra.map(x => '<span class="badge warn">' + ctx.api.esc(x) + '</span>').join("")
        + '</div>'
        + '<p class="md-att-hint">' + ctx.api.esc(att.hint) + '</p>'
        + '<div class="md-att-grid">'
        + attCell("心情 mood", att.mood == null ? "—" : (att.mood >= 0 ? "+" : "") + att.mood.toFixed(2))
        + attCell("精力 energy", energy.toFixed(2))
        + attCell("耐心 patience", patience.toFixed(2))
        + attCell("亲密度 bond", bond.toFixed(2))
        + attCell("关系阶段", String(rel.stage || "—"))
        + attCell("可说日常事", att.close ? "能" : "还不能")
        + attCell("可说心事", att.special ? "能" : "还不能")
        + '</div>'
        + '<div class="md-willing">'
        + '<div class="md-willing-head"><span>意愿档</span><strong>' + BEHAVIOR_LABEL[att.behavior]
        + '</strong><span class="sub">willing ' + att.willing.toFixed(2) + '</span></div>'
        + '<div class="md-willing-track">'
        + ["quiet", "short", "normal", "open"].map(key => {
            const on = key === att.behavior;
            return '<span class="md-willing-step' + (on ? " on" : "") + '">' + BEHAVIOR_LABEL[key] + '</span>';
          }).join("")
        + '</div>'
        + '<div class="sub md-willing-guide">' + ctx.api.esc(behavior) + '</div>'
        + '</div>';
    }
    function attCell(label, value) {
      return '<div class="md-att-cell"><span class="k">' + ctx.api.esc(label) + '</span><span class="v">' + ctx.api.esc(value) + '</span></div>';
    }

    function renderHeartflow() {
      const box = host.querySelector("#mdHeartflow");
      const values = (st.data && st.data.heartflow) || {};
      const keys = Object.keys(values).filter(k => HEARTFLOW.some(([key]) => key === k));
      if (!keys.length) {
        box.innerHTML = '<div class="empty">七情六欲读数暂不可用</div>';
        return;
      }
      box.innerHTML = keys.map((key) => {
        const value = Math.max(0, Math.min(100, Number(values[key] || 0)));
        const label = (HEARTFLOW.find(([k]) => k === key) || [, key])[1];
        const tone = value >= 66 ? "risk" : value >= 55 ? "" : "ok";
        return '<div class="md-hf"><span class="md-hf-label">' + ctx.api.esc(label) + '</span>'
          + '<span class="md-hf-track"><i class="' + tone + '" style="width:' + value + '%"></i></span>'
          + '<span class="md-hf-value">' + Math.round(value) + '</span></div>';
      }).join("");
    }

    function renderAll() {
      renderHero();
      renderPhysio();
      renderRadars();
      renderAttitude();
      renderHeartflow();
      const d = new Date();
      const pad = n => String(n).padStart(2, "0");
      host.querySelector("#mdStamp").textContent = "已刷新 " + pad(d.getHours()) + ":" + pad(d.getMinutes()) + ":" + pad(d.getSeconds());
    }

    /* ---- 数据 ---- */
    async function loadMental() {
      try {
        const res = await ctx.api.call("mental");
        const data = ctx.api.objectFrom(res) || {};
        st.data = st.data || {};
        if (data.mental && data.mental.scores) st.data.mental = data.mental;
        if (data.attention) st.data.attention = data.attention;
        if (data.schedule_drive) st.data.schedule_drive = data.schedule_drive;
        if (data.heartflow && Object.keys(data.heartflow).length) st.data.heartflow = data.heartflow;
        /* 会话采样：主导心情强度（0–100），读不到就跳过，不造假数据 */
        const mentalData = data.mental || {};
        const stateKey = String((mentalData.emotion || {}).state || "");
        const scoreVal = Number((mentalData.scores || {})[stateKey]);
        if (stateKey && Number.isFinite(scoreVal)) pushSession(scoreVal * 100);
        renderAll();
        drawSpark();
      } catch (error) {
        host.querySelector("#mdDominant").textContent = "读取失败";
        host.querySelector("#mdStamp").textContent = String(error.message || error).slice(0, 40);
      }
    }
    async function loadStatusLight() {
      try {
        const res = await ctx.api.call("status");
        const data = ctx.api.objectFrom(res) || {};
        st.data = st.data || {};
        if (data.physiology) st.data.physiology = data.physiology;
        if (!st.data.heartflow && data.heartflow) st.data.heartflow = data.heartflow;
        renderPhysio();
        renderHeartflow();
      } catch (error) { /* 轻接口失败不打扰 */ }
    }

    host.querySelector("#mdRefresh").addEventListener("click", () => {
      loadMental();
      loadStatusLight();
    });

    let resizeTimer = null;
    const onResize = () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(() => {
        if (st.data) renderRadars();
        drawSpark();
      }, 150);
    };
    window.addEventListener("resize", onResize);
    /* 切主题立刻重绘雷达与 sparkline（颜色走 token，不重绘会留旧主题色） */
    document.addEventListener("amo:theme", () => { if (st.data) renderRadars(); drawSpark(); });

    loadMental();
    loadStatusLight();
    st.timer = setInterval(() => {
      if (ctx.api.current === "mood" && document.visibilityState === "visible") loadMental();
    }, 5000);
    // 离开页面时停轮询，回到页面立即补一次
    document.addEventListener("visibilitychange", () => {
      if (document.visibilityState === "visible" && ctx.api.current === "mood") loadMental();
    });
  }

  window.AmoDashRegister({id: "mood", mount: build});
})();