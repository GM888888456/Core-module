/* ============================================================
   ⑩ 终端 · 宿主 · page-host.js
   旧版「状态/宿主/开关/设置/输入/知识库」六块并入一页，子视图轨道切换。
   数据面（全部既有 /v1 接线）：/status /get_status /providers /config
   /config/save /voice/save /knowledge（AKC 只读）/refresh_status
   /schedule/regen /worldview/regen /weather/brief /city/search /city/set。
   ============================================================ */
"use strict";
(function () {
  const OPTION_LABELS = {
    reply_style: {soft: "温柔", cool: "清冷", lively: "活泼", mature: "成熟"},
  };
  const AKC_CATEGORY = {
    general: "通用", technical: "技术", science: "科学", history: "历史",
    culture: "文化", social: "社交", person: "人物", event: "事件",
    experience: "经验", skill: "技能", language: "语言", world: "世界",
    preference: "偏好", self_learning: "自学", other: "其他",
  };
  const AKC_VERIFY = {
    none: "未验证", single_source: "单来源", multi_source: "多来源",
    tool_verified: "工具核验", document_verified: "文档核验", user_confirmed: "本人确认",
  };
  const INPUT_TYPES = ["string", "text", "list", "template_list"];
  const HIDDEN_CONFIG_KEYS = new Set([]);
  const SUBVIEWS = [
    ["status", "状态"], ["controls", "控制"], ["models", "模型"],
    ["monitor", "监控"], ["switches", "开关"], ["settings", "偏好"], ["input", "输入"],
  ];

  function build(host, ctx) {
    const api = ctx.api;
    const st = {
      view: "status",
      configItems: [], configGroupNotes: {}, providersCache: [],
      statusData: null, settingsGroup: "基础",
    };

    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><polyline points="4 17 10 11 4 5"/><line x1="12" y1="19" x2="20" y2="19"/></svg></span>'
      + '<div class="ph-main"><h1>终端 · 宿主</h1><p class="ph-sub">系统状态 · 模型 · 监控 · 开关 · 偏好 · 输入</p></div>'
      + '<div class="ph-side"><button class="btn" id="hostRefresh" type="button">刷新状态</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="host-tabs" id="hostTabs" role="tablist" aria-label="宿主子视图">'
      + SUBVIEWS.map(([id, label], i) =>
          '<button type="button" class="host-tab' + (i === 0 ? " active" : "") + '" data-hview="' + id
          + '" role="tab" aria-selected="' + (i === 0) + '">' + label + '</button>').join("")
      + '</div>'
      + SUBVIEWS.map(([id], i) =>
          '<div class="host-view" id="host-view-' + id + '"' + (i === 0 ? "" : " hidden") + '></div>').join("")
      + '</div>';

    const $ = id => host.querySelector("#" + id);
    const viewBox = id => $("host-view-" + id);

    /* ---------- 子视图切换 ---------- */
    function switchView(view) {
      st.view = view;
      host.querySelectorAll(".host-view").forEach(el => {
        el.hidden = el.id !== "host-view-" + view;
      });
      host.querySelectorAll(".host-tab").forEach(btn => {
        const on = btn.dataset.hview === view;
        btn.classList.toggle("active", on);
        btn.setAttribute("aria-selected", String(on));
      });
      ensureViewBuilt(view);
    }
    $("hostTabs").addEventListener("click", (e) => {
      const btn = e.target.closest("[data-hview]");
      if (btn) switchView(btn.dataset.hview);
    });
    /* 顶栏双击时钟 → 监控（AKC）子视图 */
    document.addEventListener("amo:hostview", (e) => {
      const view = (e.detail || {}).view;
      if (view && SUBVIEWS.some(([id]) => id === view)) switchView(view);
    });

    /* ---------- 状态 ---------- */
    function statusCell(label, value, sub, tone) {
      return '<div class="stat"><div class="label">' + ctx.api.esc(label) + '</div>'
        + '<div class="value' + (tone ? " is-" + tone : "") + '">' + ctx.api.esc(value) + '</div>'
        + '<div class="sub">' + ctx.api.esc(sub || "") + '</div></div>';
    }
    async function loadStatus() {
      const box = viewBox("status");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await api.call("status");
        let payload = res;
        for (let i = 0; i < 3; i += 1) {
          if (payload && typeof payload === "object" && (payload.code === 0 || payload.status === "ok") && payload.data !== undefined) {
            payload = payload.data;
          } else break;
        }
        st.statusData = payload || {};
        const d = st.statusData;
        const period = d.period || {};
        const health = d.health || {};
        const weather = d.weather || {};
        const counts = d.counts || {};
        const dominant = String(d.dominant || ((d.mental || {}).emotion || {}).state || "—").split("（")[0];
        box.innerHTML = '<div class="stat-grid">'
          + statusCell("页面桥", "已连接", "AstrBot 插件页面通道正常", "ok")
          + statusCell("此刻心相", dominant, d.time || "", "accent")
          + statusCell("此刻在做", (d.activity || {}).activity || "—", "动态日程当前格")
          + statusCell("身体状态", health.status || "—", health.sick ? "需要休息" : "状态良好", health.sick ? "risk" : "ok")
          + statusCell("生理期", period.phase ? period.phase + (period.day ? " · 第" + period.day + "天" : "") : "—",
            "数据正本在医疗插件")
          + statusCell("天气", [weather.city, d.weather_text].filter(Boolean).join(" · ") || "—", "「控制」里可强制重取")
          + '</div>'
          + '<section class="sect"><div class="sect-head"><h3>监控计数</h3></div>'
          + '<div class="stat-grid">'
          + Object.keys(counts).map(key => statusCell(key, String(counts[key]), "")).join("")
          + '</div></section>'
          + '<section class="sect"><div class="sect-head"><h3>数据插件</h3></div>'
          + '<div class="sub">' + ctx.api.esc((d.data_plugin || {}).name || "Astr_Amo_data")
          + " · " + ((d.data_plugin || {}).connected ? "已连接" : "未连接")
          + ((d.data_plugin || {}).synced ? " · 已同步" : "") + '</div></section>';
      } catch (error) {
        const msg = String((error && error.message) || error);
        box.innerHTML = '<div class="empty">读取失败：' + ctx.api.esc(msg.indexOf("closed database") >= 0
          ? "检测到旧插件实例残留，请完全重启 AstrBot（不是重载）后再打开" : msg) + '</div>';
      }
    }

    /* ---------- 控制 ---------- */
    function bindControl(id, endpoint, confirmText, loadingLabel) {
      const btn = $(id);
      if (!btn || btn.dataset.bound) return;
      btn.dataset.bound = "1";
      btn.addEventListener("click", async () => {
        if (confirmText) {
          const ok = await ctx.confirm({title: confirmText.split("\n")[0], body: confirmText, accept: "执行", danger: true});
          if (!ok) return;
        }
        const orig = btn.textContent;
        btn.disabled = true;
        btn.textContent = loadingLabel || "处理中…";
        const stateEl = $("hostCtlState");
        if (stateEl) stateEl.textContent = "执行中…" + endpoint;
        try {
          const res = await api.call(endpoint, {});
          const v = res;
          if (v && typeof v === "object" && v.code !== 0 && v.code !== undefined) {
            if (stateEl) stateEl.textContent = "失败：" + (v.msg || endpoint);
          } else {
            const msg = (v && typeof v === "object" && v.msg) ? String(v.msg) : "完成";
            if (stateEl) stateEl.textContent = msg + " · " + endpoint + " · " + new Date().toLocaleTimeString();
            ctx.toast(msg);
          }
          loadStatus();
        } catch (error) {
          if (stateEl) stateEl.textContent = "失败：" + String((error && error.message) || error);
          ctx.toast(String((error && error.message) || error), true);
        } finally {
          btn.disabled = false;
          btn.textContent = orig;
        }
      });
    }
    function buildControls() {
      const box = viewBox("controls");
      box.innerHTML = '<section class="sect host-first-sect">'
        + '<div class="sect-head"><h3>宿主控制</h3></div>'
        + '<div class="sub">刷新运行状态会强制重取天气（5 秒限频）；重建日程/世界文档是模型任务，耗时耗 token。'
        + '插件不能停止宿主本身——停止/重启请在 AstrBot 管理页操作。</div>'
        + '<div class="btn-row" style="margin-top:10px">'
        + '<button class="btn" id="hostCtlRefresh" type="button">刷新运行状态</button>'
        + '<button class="btn" id="hostCtlSchedule" type="button">重建今日日程</button>'
        + '<button class="btn danger" id="hostCtlWorld" type="button">重建世界文档</button>'
        + '</div>'
        + '<div class="sub" id="hostCtlState" style="margin-top:8px"></div>'
        + '</section>';
      bindControl("hostCtlRefresh", "refresh_status", null, "刷新中…");
      bindControl("hostCtlSchedule", "schedule_regen", "重建今日日程是模型任务（耗时、耗 token），确认重建？", "重建中…");
      bindControl("hostCtlWorld", "worldview_regen", "重建世界文档会重写她的世界设定（耗时、耗 token），确认？", "重建中…");
    }

    /* ---------- 模型 ---------- */
    async function loadProviders() {
      const box = viewBox("models");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await api.call("providers");
        const data = api.objectFrom(res) || {};
        const items = Array.isArray(data.items) ? data.items : [];
        st.providersCache = items;
        box.innerHTML = '<section class="sect host-first-sect">'
          + '<div class="sect-head"><h3>模型连接</h3><span class="sect-sub">' + items.length + ' 个供应商</span></div>'
          + (items.length
            ? '<div class="row-list">' + items.map(it =>
                '<div class="row-line"><span class="grow clip">' + ctx.api.esc(it.name || it.id) + '</span>'
                + '<span class="sub clip">' + ctx.api.esc(it.id) + '</span>'
                + (it.using ? '<span class="badge accent">主对话</span>' : "")
                + (it.judge ? '<span class="badge">判定</span>' : "")
                + (it.enable === false ? '<span class="badge risk">停用</span>' : "")
                + '</div>').join("") + '</div>'
            : '<div class="empty">未配置模型供应商</div>')
          + '</section>';
      } catch (error) {
        box.innerHTML = '<div class="empty">模型连接读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    /* ---------- 监控（AKC 知识库，只读） ---------- */
    function akcChip(text) {
      const chip = document.createElement("span");
      chip.className = "akc-tag";
      chip.textContent = String(text || "");
      return chip;
    }
    function akcClock(ts) {
      const n = Number(ts || 0);
      if (!n) return "";
      const date = new Date(n * 1000);
      const pad = value => String(value).padStart(2, "0");
      return (date.getMonth() + 1) + "-" + pad(date.getDate()) + " "
        + pad(date.getHours()) + ":" + pad(date.getMinutes());
    }
    async function loadKnowledge() {
      const body = viewBox("monitor");
      body.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await api.call("knowledge");
        let payload = res;
        for (let i = 0; i < 3; i += 1) {
          if (payload && typeof payload === "object" && payload.data !== undefined
              && (payload.code === 0 || payload.status === "ok")) {
            payload = payload.data;
          } else break;
        }
        renderKnowledge(payload || {});
      } catch (error) {
        body.innerHTML = '<div class="empty">知识库读取失败：' + ctx.api.esc(error.message || "接口未连接") + '</div>';
      }
    }
    function renderKnowledge(data) {
      const body = viewBox("monitor");
      body.textContent = "";
      const note = document.createElement("div");
      note.className = "akc-note";
      note.textContent = "自主学习数据库（AKC）：只可查看，不可修改。写入只走学习引擎（聊天 / 模块自动提炼）。";
      body.appendChild(note);
      if (data.ok === false) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = data.message || "还没有建立知识库";
        body.appendChild(empty);
        return;
      }
      const grid = document.createElement("div");
      grid.className = "stat-grid";
      [["条目", Number(data.total || 0)], ["已核验", Number(data.verified || 0)],
       ["类别", (data.categories || []).length]].forEach(([label, value]) => {
        const cell = document.createElement("div");
        cell.className = "stat";
        cell.innerHTML = '<div class="label">' + ctx.api.esc(label) + '</div>'
          + '<div class="value">' + value + '</div>';
        grid.appendChild(cell);
      });
      body.appendChild(grid);
      const categories = data.categories || [];
      if (categories.length) {
        const chips = document.createElement("div");
        chips.className = "akc-tags";
        categories.forEach(item => {
          chips.appendChild(akcChip((AKC_CATEGORY[item.category] || item.category || "其他") + " " + item.count));
        });
        body.appendChild(chips);
      }
      const recent = data.recent || [];
      if (!recent.length) {
        const empty = document.createElement("div");
        empty.className = "empty";
        empty.textContent = "还没有学到东西。她聊天里提炼出的可复用知识会出现在这里。";
        body.appendChild(empty);
        return;
      }
      recent.forEach(item => {
        const row = document.createElement("article");
        row.className = "akc-row";
        const head = document.createElement("div");
        head.className = "head";
        const left = document.createElement("span");
        left.textContent = (AKC_CATEGORY[item.category] || item.category || "其他")
          + (item.topic ? " · " + item.topic : "");
        const right = document.createElement("span");
        right.textContent = akcClock(item.updated_at || item.created_at);
        head.appendChild(left);
        head.appendChild(right);
        const title = document.createElement("div");
        title.className = "title";
        title.textContent = String(item.title || item.summary || "").slice(0, 40) || "（无标题）";
        const text = document.createElement("div");
        text.className = "body";
        text.textContent = String(item.summary || "").slice(0, 160);
        const tags = document.createElement("div");
        tags.className = "akc-tags";
        [AKC_VERIFY[item.verification] || item.verification || "未验证",
         item.scope || "global", item.status || ""].filter(Boolean).forEach(tag => tags.appendChild(akcChip(tag)));
        row.appendChild(head);
        row.appendChild(title);
        if (text.textContent) row.appendChild(text);
        row.appendChild(tags);
        body.appendChild(row);
      });
    }

    /* ---------- 开关（bool 配置快切） ---------- */
    async function loadSwitches() {
      const box = viewBox("switches");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const payload = api.objectFrom(await api.call("config")) || {};
        const items = (payload.items || []).filter(item => item && item.type === "bool");
        if (!st.configItems.length) {
          st.configItems = (payload.items || []).filter(item => !HIDDEN_CONFIG_KEYS.has(String((item && item.key) || "")));
          st.configGroupNotes = (payload.groupNotes && typeof payload.groupNotes === "object") ? payload.groupNotes : {};
        }
        box.textContent = "";
        const head = document.createElement("div");
        head.className = "sect-head";
        head.innerHTML = "<h3>快捷开关</h3><span class=\"sect-sub\">" + items.length + " 个</span>"
          + '<div class="sect-tools"><button class="btn primary" id="switchesSave" type="button">保存</button></div>';
        box.appendChild(head);
        if (!items.length) {
          box.innerHTML += '<div class="empty">没有可切换的开关</div>';
          return;
        }
        const list = document.createElement("div");
        list.className = "settings-list";
        list.id = "switchList";
        items.forEach(item => {
          const row = document.createElement("div");
          row.className = "setting-row";
          const left = document.createElement("div");
          const name = document.createElement("div");
          name.className = "name";
          name.textContent = item.description || item.key;
          left.appendChild(name);
          const control = document.createElement("div");
          control.className = "control";
          const toggle = document.createElement("div");
          toggle.className = "toggle-switch";
          const on = item.value === true || item.value === "true" || item.value === 1;
          toggle.dataset.key = item.key;
          toggle.dataset.checked = on ? "1" : "0";
          [["off", "关"], ["on", "开"]].forEach(([value, label]) => {
            const button = document.createElement("button");
            button.type = "button";
            button.className = value + (on === (value === "on") ? " active" : "");
            button.textContent = label;
            button.addEventListener("click", () => {
              toggle.dataset.checked = value === "on" ? "1" : "0";
              toggle.querySelectorAll("button").forEach(node => {
                node.classList.toggle("active", node === button);
              });
            });
            toggle.appendChild(button);
          });
          control.appendChild(toggle);
          row.appendChild(left);
          row.appendChild(control);
          list.appendChild(row);
        });
        box.appendChild(list);
        $("switchesSave").addEventListener("click", async () => {
          const changes = {};
          list.querySelectorAll("[data-key]").forEach(el => {
            changes[el.dataset.key] = String(el.dataset.checked) === "1";
          });
          try {
            const payload = api.objectFrom(await api.call("config_save", {changes})) || {};
            const count = payload.saved ? Object.keys(payload.saved).length : 0;
            ctx.toast(count ? "已保存 " + count + " 项" : "没有改动");
          } catch (error) {
            ctx.toast("保存失败：" + (error.message || error), true);
          }
        });
      } catch (error) {
        box.innerHTML = '<div class="empty">读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    /* ---------- 偏好（完整设置编辑器，旧版移植） ---------- */
    function optionLabel(key, value) {
      const labels = OPTION_LABELS[key];
      return labels && labels[value] ? labels[value] : value;
    }
    function templateDefs(item) {
      return item.templates || {};
    }
    function templateFieldInput(field, value, fieldKey) {
      const type = field && field.type ? field.type : "string";
      let input;
      if (type === "bool") {
        input = document.createElement("input");
        input.type = "checkbox";
        input.checked = Boolean(value);
      } else if (type === "int" || type === "float") {
        input = document.createElement("input");
        input.className = "input";
        input.type = "number";
        input.step = type === "float" ? "0.01" : "1";
        input.value = value === null || value === undefined ? "" : value;
      } else if (type === "text" || String(fieldKey || "").includes("desc")) {
        input = document.createElement("textarea");
        input.className = "input";
        input.rows = 2;
        input.value = value === null || value === undefined ? "" : value;
      } else {
        input = document.createElement("input");
        input.className = "input";
        input.type = "text";
        input.value = value === null || value === undefined ? "" : value;
      }
      return input;
    }
    function appendTemplateCard(container, item, value) {
      const templates = templateDefs(item);
      const entries = Object.entries(templates);
      let templateKey = value && value.__template_key;
      if (!templateKey || !templates[templateKey]) {
        templateKey = entries.length ? entries[0][0] : "";
      }
      const meta = templates[templateKey] || {};
      const card = document.createElement("div");
      card.className = "template-card";
      const head = document.createElement("div");
      head.className = "template-head";
      const title = document.createElement("span");
      title.textContent = meta.name || templateKey || "一项";
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "btn small ghost template-remove";
      remove.textContent = "删除";
      remove.addEventListener("click", () => card.remove());
      head.appendChild(title);
      head.appendChild(remove);
      card.appendChild(head);
      const grid = document.createElement("div");
      grid.className = "template-grid";
      const keyInput = document.createElement("input");
      keyInput.type = "hidden";
      keyInput.dataset.templateField = "__template_key";
      keyInput.dataset.fieldType = "string";
      keyInput.value = templateKey;
      grid.appendChild(keyInput);
      Object.entries(meta.items || {}).forEach(([fieldKey, field]) => {
        const raw = value && value[fieldKey] !== undefined ? value[fieldKey] : field.default;
        const input = templateFieldInput(field, raw, fieldKey);
        input.dataset.templateField = fieldKey;
        input.dataset.fieldType = field.type || "string";
        if (field.invisible) {
          input.type = "hidden";
          grid.appendChild(input);
          return;
        }
        const label = document.createElement("label");
        label.className = "template-field";
        label.textContent = field.description || fieldKey;
        label.appendChild(input);
        if (field.hint) {
          const hint = document.createElement("span");
          hint.className = "sub";
          hint.textContent = field.hint;
          label.appendChild(hint);
        }
        grid.appendChild(label);
      });
      card.appendChild(grid);
      const add = container.querySelector(".template-add");
      if (add) container.insertBefore(card, add);
      else container.appendChild(card);
    }
    function buildTemplateEditor(container, item) {
      container.textContent = "";
      container.className = "template-list";
      const values = Array.isArray(item.value) ? item.value : [];
      values.forEach(value => appendTemplateCard(container, item, value));
      const add = document.createElement("button");
      add.type = "button";
      add.className = "btn template-add";
      add.textContent = "添加一项";
      add.addEventListener("click", () => appendTemplateCard(container, item, {}));
      container.appendChild(add);
    }
    function readTemplateList(container) {
      return Array.from(container.querySelectorAll(".template-card")).map(card => {
        const out = {};
        card.querySelectorAll("[data-template-field]").forEach(input => {
          const key = input.dataset.templateField;
          const type = input.dataset.fieldType || "string";
          if (type === "bool") out[key] = Boolean(input.checked);
          else if (type === "int") out[key] = parseInt(input.value || "0", 10);
          else if (type === "float") out[key] = parseFloat(input.value || "0");
          else out[key] = input.value;
        });
        return out;
      });
    }
    function settingControl(item) {
      const wrap = document.createElement("div");
      wrap.className = "control";
      let input;
      if (item.type === "bool") {
        input = document.createElement("div");
        input.className = "toggle-switch";
        input.dataset.checked = Boolean(item.value) ? "1" : "0";
        [["off", "关"], ["on", "开"]].forEach(([value, label]) => {
          const button = document.createElement("button");
          button.type = "button";
          button.className = value + (input.dataset.checked === (value === "on" ? "1" : "0") ? " active" : "");
          button.textContent = label;
          button.addEventListener("click", () => {
            input.dataset.checked = value === "on" ? "1" : "0";
            input.querySelectorAll("button").forEach(node => {
              node.classList.toggle("active", node === button);
            });
          });
          input.appendChild(button);
        });
      } else if (item.special === "select_provider") {
        input = document.createElement("select");
        input.className = "input";
        const auto = document.createElement("option");
        auto.value = "";
        auto.textContent = "自动选择（优先便宜小模型，避开主对话）";
        input.appendChild(auto);
        st.providersCache.forEach(provider => {
          if (provider.enable === false) return;
          const node = document.createElement("option");
          node.value = String(provider.id || "");
          node.textContent = (provider.id || "?") + (provider.model ? " · " + provider.model : "")
            + (provider.judge ? "（当前判定）" : "") + (provider.using ? "（主对话）" : "");
          input.appendChild(node);
        });
        const current = String(item.value == null ? "" : item.value);
        if (current && !Array.from(input.options).some(node => node.value === current)) {
          const missing = document.createElement("option");
          missing.value = current;
          missing.textContent = current + "（已配置但未检测到）";
          input.appendChild(missing);
        }
        input.value = current;
      } else if (Array.isArray(item.options) && item.options.length) {
        input = document.createElement("select");
        input.className = "input";
        item.options.forEach(option => {
          const node = document.createElement("option");
          node.value = String(option);
          node.textContent = optionLabel(item.key, String(option));
          input.appendChild(node);
        });
        input.value = String(item.value);
      } else if (item.type === "int" || item.type === "float") {
        input = document.createElement("input");
        input.className = "input";
        input.type = "number";
        input.step = item.type === "float" ? "0.01" : "1";
        input.value = item.value === null || item.value === undefined ? "" : item.value;
      } else if (item.type === "list") {
        const values = Array.isArray(item.value) ? item.value : [];
        input = document.createElement("textarea");
        input.className = "input";
        input.rows = 3;
        input.value = values.join("\n");
        input.dataset.configType = "list_text";
      } else if (item.type === "template_list") {
        input = document.createElement("div");
        input.dataset.configType = "template_list";
        input._configItem = item;
        buildTemplateEditor(input, item);
      } else if (item.type === "text") {
        input = document.createElement("textarea");
        input.className = "input";
        input.rows = 2;
        input.value = item.value == null ? "" : item.value;
      } else {
        input = document.createElement("input");
        input.className = "input";
        input.type = "text";
        input.value = item.value == null ? "" : item.value;
      }
      input.dataset.configKey = item.key;
      if (!input.dataset.configType) input.dataset.configType = item.type;
      input._configItem = item;
      wrap.appendChild(input);
      return wrap;
    }

    function collectConfigChanges(root) {
      const changes = {};
      const voiceChanges = {};
      (root || document).querySelectorAll("[data-config-key],[data-voice-key]").forEach(el => {
        const type = el.dataset.configType;
        let value;
        if (type === "bool") value = el.classList.contains("toggle-switch") ? el.dataset.checked === "1" : el.checked;
        else if (type === "int") value = parseInt(el.value || "0", 10);
        else if (type === "float") value = parseFloat(el.value || "0");
        else if (type === "template_list") value = readTemplateList(el);
        else if (type === "list_text") {
          const lines = el.value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
          const numeric = lines.length && lines.every(line => /^-?\d+(?:\.\d+)?$/.test(line));
          value = numeric ? lines.map(Number) : lines;
        } else if (["template_list", "dict", "object"].includes(type)) {
          try { value = JSON.parse(el.value || (type === "dict" || type === "object" ? "{}" : "[]")); }
          catch (error) { throw new Error(el.dataset.configKey + " 的 JSON 格式错误"); }
        } else value = el.value;
        if (el.dataset.voiceKey) voiceChanges[el.dataset.voiceKey] = value;
        else changes[el.dataset.configKey] = value;
      });
      return {changes, voiceChanges};
    }

    async function saveVoiceIfAny(payload) {
      if (Object.keys(payload.voiceChanges).length) {
        const voiceResult = await api.call("voice/save", {changes: payload.voiceChanges});
        if (voiceResult && voiceResult.code && voiceResult.code !== 0) {
          throw new Error(voiceResult.msg || "语音设置保存失败");
        }
      }
    }

    function weatherBriefText(weather) {
      if (!weather || !weather.city) return "天气：还没取到";
      const parts = [weather.city];
      if (weather.text) parts.push(weather.text);
      if (weather.temp !== undefined && weather.temp !== null && weather.temp !== "") parts.push(weather.temp + "℃");
      if (weather.humidity) parts.push("湿度 " + weather.humidity + "%");
      if (weather.wind) parts.push(weather.wind);
      let text = "天气：" + parts.join(" · ");
      if (weather.source === "simulate") text += "（模拟数据，配好和风 Key 才是真实天气）";
      return text;
    }

    let citySearchTimer = null;
    async function searchCityOptions(query) {
      const list = $("amoCityOptions");
      if (!list) return;
      list.textContent = "";
      if (!query) return;
      try {
        const result = api.objectFrom(await api.call("city/search", {q: query})) || {};
        (Array.isArray(result.items) ? result.items : []).slice(0, 20).forEach(item => {
          const option = document.createElement("option");
          option.value = item.id;
          option.label = (item.label || "") + " " + (item.name || "");
          list.appendChild(option);
        });
      } catch (error) {}
    }

    function buildCityRow() {
      const row = document.createElement("div");
      row.className = "setting-row";
      const left = document.createElement("div");
      const name = document.createElement("div");
      name.className = "name";
      name.textContent = "天气城市（中文）";
      const current = st.configItems.find(item => item.key === "weather_city") || {};
      const currentName = st.configItems.find(item => item.key === "weather_city_name") || {};
      const hint = document.createElement("div");
      hint.className = "hint";
      hint.textContent = "填「东莞」点设置，自动写成 LocationID 并回填城市显示名；重名写「北京朝阳」。当前："
        + (current.value
          ? (currentName.value ? currentName.value + "（" + current.value + "）" : current.value)
          : "跟随日程城市");
      const weatherLine = document.createElement("div");
      weatherLine.className = "hint";
      weatherLine.textContent = "天气：读取中…";
      left.appendChild(name);
      left.appendChild(hint);
      left.appendChild(weatherLine);
      row.appendChild(left);
      const control = document.createElement("div");
      control.className = "control";
      const input = document.createElement("input");
      input.className = "input";
      input.style.flex = "1";
      input.style.minWidth = "0";
      input.placeholder = "东莞 / 北京朝阳 / 深圳南山";
      input.setAttribute("list", "amoCityOptions");
      const list = document.createElement("datalist");
      list.id = "amoCityOptions";
      const button = document.createElement("button");
      button.className = "btn";
      button.type = "button";
      button.textContent = "设置";
      button.style.marginLeft = "6px";
      const apply = async () => {
        const value = (input.value || "").trim();
        if (!value) { ctx.toast("先填城市名", true); return; }
        try {
          const result = api.objectFrom(await api.call("city/set", {city: value})) || {};
          st.configItems.forEach(item => {
            if (item.key === "weather_city") item.value = result.id;
            if (item.key === "weather_city_name") item.value = result.name;
          });
          input.value = "";
          let done = "已切到 " + (result.name || result.id) + "（" + result.id + "）";
          if (result.weather && result.weather.temp !== undefined && result.weather.temp !== null) {
            done += " · " + result.weather.temp + "℃" + (result.weather.text || "");
          }
          ctx.toast(done);
          renderSettings();
        } catch (error) {
          ctx.toast(error.message || "设置失败", true);
        }
      };
      input.addEventListener("input", () => {
        clearTimeout(citySearchTimer);
        const value = (input.value || "").trim();
        citySearchTimer = setTimeout(() => searchCityOptions(value), 220);
      });
      input.addEventListener("keydown", (event) => {
        if (event.key === "Enter") { event.preventDefault(); apply(); }
      });
      button.addEventListener("click", apply);
      control.appendChild(input);
      control.appendChild(button);
      control.appendChild(list);
      row.appendChild(control);
      api.call("weather/brief")
        .then(result => {
          const brief = api.objectFrom(result) || {};
          weatherLine.textContent = weatherBriefText(brief.weather);
        })
        .catch(() => { weatherLine.textContent = "天气：读取失败"; });
      return row;
    }

    function renderSettings() {
      const box = $("settingsList");
      if (!box) return;
      box.textContent = "";
      const term = (($("settingsSearch") || {}).value || "").trim().toLowerCase();
      const activeGroup = st.settingsGroup || "基础";
      const groups = {};
      st.configItems.forEach(item => {
        const groupName = item.group || "基础";
        if (groupName !== activeGroup) return;
        if (term) {
          const haystack = (item.key + " " + (item.description || "") + " " + (item.hint || "")).toLowerCase();
          if (!haystack.includes(term)) return;
        }
        if (!groups[groupName]) groups[groupName] = [];
        groups[groupName].push(item);
      });
      const items = (groups[activeGroup] || []).filter(item =>
        item.key !== "weather_city" && item.key !== "weather_city_name");
      if (activeGroup === "基础") {
        const themeRow = document.createElement("div");
        themeRow.className = "setting-row";
        const left = document.createElement("div");
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = "面板主题";
        const hint = document.createElement("div");
        hint.className = "hint";
        hint.textContent = "亮色默认，暗色可选；只影响当前浏览器，立即切换";
        left.appendChild(name);
        left.appendChild(hint);
        themeRow.appendChild(left);
        const control = document.createElement("div");
        control.className = "control";
        const select = document.createElement("select");
        select.id = "themeSelect";
        select.className = "input";
        [["light", "白色"], ["dark", "深色"]].forEach(([value, label]) => {
          const option = document.createElement("option");
          option.value = value;
          option.textContent = label;
          select.appendChild(option);
        });
        select.value = document.documentElement.dataset.theme === "dark" ? "dark" : "light";
        select.addEventListener("change", () => api.applyTheme(select.value, true));
        control.appendChild(select);
        themeRow.appendChild(control);
        box.appendChild(themeRow);
      }
      if (activeGroup === "时间天气" && !term) box.appendChild(buildCityRow());
      if (!term && st.configGroupNotes[activeGroup]) {
        const note = document.createElement("div");
        note.className = "sub";
        note.textContent = st.configGroupNotes[activeGroup];
        box.appendChild(note);
      }
      if (!items.length) {
        if (activeGroup !== "基础") {
          const empty = document.createElement("div");
          empty.className = "empty";
          empty.textContent = "这个分组没有匹配的配置";
          box.appendChild(empty);
        }
        return;
      }
      items.forEach(item => {
        const row = document.createElement("div");
        row.className = "setting-row" + (item.type === "template_list" ? " wide" : "");
        const left = document.createElement("div");
        const name = document.createElement("div");
        name.className = "name";
        name.textContent = item.description || item.key;
        left.appendChild(name);
        if (item.hint || item.type === "list" || item.type === "template_list") {
          const hint = document.createElement("div");
          hint.className = "hint";
          hint.textContent = (item.hint || "")
            + (item.type === "list" ? "（一行一个，直接输入，不用加引号/JSON）"
              : (item.type === "template_list" ? "（在下面逐项填写）" : ""));
          left.appendChild(hint);
        }
        row.appendChild(left);
        const control = settingControl(item);
        if (item.external === "voice") {
          const input = control.querySelector("[data-config-key]");
          if (input) input.dataset.voiceKey = input.dataset.configKey;
        }
        row.appendChild(control);
        box.appendChild(row);
      });
    }

    function buildSettings() {
      const box = viewBox("settings");
      box.innerHTML = '<section class="sect host-first-sect">'
        + '<div class="sect-head"><h3>偏好设置</h3>'
        + '<div class="sect-tools">'
        + '<input class="input" id="settingsSearch" placeholder="搜索配置项…" style="width:180px"/>'
        + '<button class="btn primary" id="btnSaveSettings" type="button">保存</button>'
        + '</div></div>'
        + '<div class="host-group-chips" id="settingsGroups"></div>'
        + '<div class="settings-list" id="settingsList"><div class="empty loading-dots">读取中</div></div>'
        + '</section>';
      $("btnSaveSettings").addEventListener("click", async () => {
        try {
          const payload = collectConfigChanges(box);
          const result = await api.call("config_save", {changes: payload.changes});
          if (result && result.code && result.code !== 0) throw new Error(result.msg || "保存失败");
          await saveVoiceIfAny(payload);
          ctx.toast("设置已保存");
          await loadSettings();
          loadStatus();
        } catch (error) {
          ctx.toast("保存失败：" + (error.message || error), true);
        }
      });
      $("settingsSearch").addEventListener("input", renderSettings);
      renderGroupChips();
    }
    function renderGroupChips() {
      const box = $("settingsGroups");
      if (!box) return;
      const groupNames = [];
      st.configItems.forEach(item => {
        const groupName = item.group || "基础";
        if (groupNames.indexOf(groupName) < 0) groupNames.push(groupName);
      });
      box.textContent = "";
      groupNames.forEach(groupName => {
        const chip = document.createElement("button");
        chip.type = "button";
        chip.className = "rel2-chip" + (st.settingsGroup === groupName ? " active" : "");
        chip.textContent = groupName;
        chip.addEventListener("click", () => {
          st.settingsGroup = groupName;
          renderGroupChips();
          renderSettings();
        });
        box.appendChild(chip);
      });
    }

    async function loadSettings() {
      try {
        const result = await api.call("config");
        const data = api.objectFrom(result);
        st.configItems = (Array.isArray(data.items) ? data.items : [])
          .filter(item => !HIDDEN_CONFIG_KEYS.has(String((item && item.key) || "")));
        st.configGroupNotes = (data.groupNotes && typeof data.groupNotes === "object") ? data.groupNotes : {};
        if (st.configItems.some(item => item.special === "select_provider") && !st.providersCache.length) {
          try {
            const pres = await api.call("providers");
            const pdata = api.objectFrom(pres) || {};
            st.providersCache = Array.isArray(pdata.items) ? pdata.items : [];
          } catch (error) { st.providersCache = []; }
        }
        renderGroupChips();
        renderSettings();
      } catch (error) {
        const box = $("settingsList");
        if (box) box.innerHTML = '<div class="empty">读取配置失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    /* ---------- 输入（文本类配置，改完即存） ---------- */
    function inputConfigItems() {
      return (st.configItems || []).filter(item => {
        if (!item || !item.key) return false;
        const type = String(item.type || "string");
        if (INPUT_TYPES.indexOf(type) < 0) return false;
        if (Array.isArray(item.options) && item.options.length) return false;
        if (item.special === "select_provider") return false;
        if (item.key === "weather_city" || item.key === "weather_city_name") return false;
        return true;
      });
    }
    function buildInput() {
      const box = viewBox("input");
      box.innerHTML = '<section class="sect host-first-sect">'
        + '<div class="sect-head"><h3>输入配置</h3><span class="sect-sub">密钥/地址/模板/名单：改完（失焦/回车）即写回</span></div>'
        + '<div class="settings-list" id="inputList"><div class="empty loading-dots">读取中</div></div>'
        + '</section>';
      loadInputs();
    }
    function renderInputs() {
      const box = $("inputList");
      if (!box) return;
      box.textContent = "";
      if (!st.configItems.length) { box.innerHTML = '<div class="empty">配置还没读到，先去「偏好」页保存一次</div>'; return; }
      const groups = {};
      const order = [];
      inputConfigItems().forEach(item => {
        const groupName = item.group || "基础";
        if (!groups[groupName]) { groups[groupName] = []; order.push(groupName); }
        groups[groupName].push(item);
      });
      if (!order.length) { box.innerHTML = '<div class="empty">没有需要手填的文本配置</div>'; return; }
      order.forEach(groupName => {
        const head = document.createElement("div");
        head.className = "sub";
        head.style.cssText = "margin-top:12px;font-weight:600;opacity:.75";
        head.textContent = groupName;
        box.appendChild(head);
        groups[groupName].forEach(item => {
          const row = document.createElement("div");
          row.className = "setting-row input-row";
          const left = document.createElement("div");
          const name = document.createElement("div");
          name.className = "name";
          const flag = item.sensitive ? (item.configured ? "（已填）" : "（未填）") : "";
          name.textContent = (item.description || item.key) + flag;
          left.appendChild(name);
          const hint = document.createElement("div");
          hint.className = "hint";
          hint.textContent = item.key + (item.hint ? " · " + item.hint : "");
          left.appendChild(hint);
          row.appendChild(left);
          const control = settingControl(item);
          const input = control.querySelector("[data-config-key]");
          if (input) {
            if (item.sensitive) {
              input.type = "password";
              input.value = "";
              input.placeholder = item.configured ? "已填，留空不改" : "未填";
            }
            if (item.external === "voice") input.dataset.voiceKey = input.dataset.configKey;
            input.addEventListener("change", async () => {
              try {
                const payload = collectConfigChanges(control);
                if (!Object.keys(payload.changes).length && !Object.keys(payload.voiceChanges).length) return;
                const result = await api.call("config_save", {changes: payload.changes});
                if (result && result.code && result.code !== 0) throw new Error(result.msg || "保存失败");
                await saveVoiceIfAny(payload);
                ctx.toast("已保存：" + (item.description || item.key));
              } catch (error) {
                ctx.toast("保存失败：" + (error.message || error), true);
              }
            });
          }
          row.appendChild(control);
          box.appendChild(row);
        });
      });
    }
    async function loadInputs() {
      const box = $("inputList");
      try {
        if (!st.configItems.length) {
          const data = api.objectFrom(await api.call("config")) || {};
          st.configItems = (Array.isArray(data.items) ? data.items : [])
            .filter(item => !HIDDEN_CONFIG_KEYS.has(String((item && item.key) || "")));
          st.configGroupNotes = (data.groupNotes && typeof data.groupNotes === "object") ? data.groupNotes : {};
        }
        renderInputs();
      } catch (error) {
        if (box) box.innerHTML = '<div class="empty">读取配置失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    /* ---------- 子视图懒构建 ---------- */
    const built = {};
    function ensureViewBuilt(view) {
      if (built[view]) return;
      built[view] = true;
      if (view === "controls") buildControls();
      else if (view === "models") loadProviders();
      else if (view === "monitor") loadKnowledge();
      else if (view === "switches") loadSwitches();
      else if (view === "settings") { buildSettings(); loadSettings(); }
      else if (view === "input") buildInput();
    }

    $("hostRefresh").addEventListener("click", () => { loadStatus(); });

    loadStatus();
  }

  window.AmoDashRegister({id: "host", mount: build});
})();