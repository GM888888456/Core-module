/* ============================================================
   ④ 日程生活 · page-life.js
   数据面：/schedule（按日期）· /schedule/detail（整点展开小日记）·
   /schedule/regen（重建，模型任务）· /status（生理期/身体/天气）·
   /weather/brief。
   呈现：stat 格（日程格数/当前活动/天气/生理期/身体）＋日期导航
   ＋时间轴（旧版 schedule-tree 渲染移植，点小时卡展开/收起小日记）
   ＋三餐与睡眠摘录（按活动关键词从日程里筛）。
   ============================================================ */
"use strict";
(function () {
  const MEAL_WORDS = ["早餐", "午饭", "午餐", "晚餐", "晚饭", "吃饭", "外卖", "下厨", "做饭", "食堂", "聚餐"];
  const SLEEP_WORDS = ["睡觉", "午睡", "补觉", "失眠", "起床", "熬夜"];

  let st = null;

  function build(host, ctx) {
    st = {day: "", full: [], items: [], current: null, context: {}};
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="4" width="18" height="18" rx="2"/><path d="M16 2v4M8 2v4M3 10h18"/></svg></span>'
      + '<div class="ph-main"><h1>日程生活</h1><p class="ph-sub">今天 · 三餐 · 睡眠 · 生理期（动态日程引擎）</p></div>'
      + '<div class="ph-side">'
      + '<button class="btn" id="mlPrev" type="button" aria-label="前一天">‹ 前一天</button>'
      + '<button class="btn" id="mlToday" type="button">今天</button>'
      + '<button class="btn" id="mlNext" type="button" aria-label="后一天">后一天 ›</button>'
      + '<button class="btn danger" id="mlRegen" type="button">重建今日日程</button>'
      + '</div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="stat-grid">'
      + statCell("今日日程", "mlStatCount", "动态日程格数")
      + statCell("当前在做", "mlStatCurrent", "此刻的活动")
      + statCell("天气", "mlStatWeather", "实时天气")
      + statCell("生理期", "mlStatPeriod", "医疗插件同步")
      + statCell("身体", "mlStatHealth", "健康状况")
      + '</div>'
      + '<div class="sub" id="mlDayMeta" style="margin-top:10px"></div>'
      + '<div class="week-strip" id="mlWeek" aria-label="日期导航：前后三天"></div>'
      + '<div class="band-row" id="mlDaypartRow" hidden>'
      + '<div class="band-head"><span class="t">当日时段分布</span><span class="s" id="mlDaypartSub">—</span></div>'
      + '<div class="band" id="mlDaypartBand"></div>'
      + '<div class="band-legend" id="mlDaypartLegend"></div>'
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>时间轴</h3><span class="sect-sub">点每小时卡片展开/收起小日记（生成时已写好）· ←/→ 翻日</span></div>'
      + '<div id="mlList" class="ml-groups"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>三餐</h3><span class="sect-sub" id="mlMealsSub">从当日日程里摘出的吃饭格子</span></div>'
      + '<div class="row-list" id="mlMeals"><div class="empty">—</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>睡眠与休息</h3><span class="sect-sub" id="mlSleepSub">睡觉/午睡/起床相关格子</span></div>'
      + '<div class="row-list" id="mlSleep"><div class="empty">—</div></div>'
      + '</section>'
      + '</div>';

    function statCell(label, id, sub) {
      return '<div class="stat"><div class="label">' + label + '</div>'
        + '<div class="value" id="' + id + '">—</div><div class="sub">' + sub + '</div></div>';
    }

    /* ---- 生理期/身体/天气（/status） ---- */
    async function loadStatusBits() {
      try {
        const res = await ctx.api.call("status");
        const data = ctx.api.objectFrom(res) || {};
        const period = data.period || {};
        const health = data.health || {};
        const weather = data.weather || {};
        const cycle = Number(period.cycle_days || 28);
        const day = Number(period.day || 0);
        host.querySelector("#mlStatPeriod").textContent = period.phase
          ? period.phase + (period.day ? " · 第" + period.day + "天" : "") : "—";
        host.querySelector("#mlStatHealth").textContent = health.status || "—";
        host.querySelector("#mlStatWeather").textContent = [weather.city, data.weather_text].filter(Boolean).join(" · ") || "—";
      } catch (error) { /* 轻提示：不阻塞日程主流程 */ }
    }

    /* ---- 日程 ---- */
    function eventTagText(kind) {
      if (kind === "overtime") return "突发事件 · 临时加班";
      if (kind === "friend_dinner") return "突发事件 · 朋友聚餐";
      if (kind === "business_trip") return "突发事件 · 临时外派";
      return "突发事件";
    }

    function slotsForHour(hour) {
      const list = Array.isArray(st.full) ? st.full : [];
      const begin = String(hour.start || "").slice(0, 2);
      if (!begin) return [];
      const rows = list.filter((item) => String(item.start || "").slice(0, 2) === begin);
      if (rows.length <= 1 && rows[0] && String(rows[0].start || "") === String(hour.start || "")) return [];
      return rows;
    }

    async function toggleHourDiary(row, hour) {
      if (row.classList.contains("open")) {
        row.classList.remove("open");
        return;
      }
      row.classList.add("open");
      const box = row.querySelector(".ml-diary");
      if (!box || box.dataset.loaded === "1" || row.dataset.loading === "1") return;
      row.dataset.loading = "1";
      box.textContent = "";
      const loading = document.createElement("div");
      loading.className = "sub loading-dots";
      loading.textContent = "这一小时的小日记正在生成";
      box.appendChild(loading);
      try {
        const response = await ctx.api.call("schedule_detail", {date: st.day, start: hour.start});
        const data = ctx.api.objectFrom(response) || {};
        const diary = String(data.diary || "").trim();
        if (!diary) throw new Error("模型没有返回内容");
        box.textContent = "";
        const meta = document.createElement("div");
        meta.className = "sub";
        meta.textContent = [
          (data.start || hour.start) + "-" + (data.end || hour.end),
          data.place || hour.place || "",
          data.mood ? "心情 " + data.mood : "",
        ].filter(Boolean).join(" · ");
        const text = document.createElement("div");
        text.className = "ml-diary-text";
        text.textContent = diary;
        box.appendChild(meta);
        box.appendChild(text);
        box.dataset.loaded = "1";
        delete row.dataset.loading;
      } catch (error) {
        delete row.dataset.loading;
        box.textContent = "";
        const err = document.createElement("div");
        err.className = "sub";
        err.style.color = "var(--t-risk)";
        err.textContent = "生成失败：" + (error && error.message ? error.message : error) + "（再点一次重试）";
        box.appendChild(err);
        delete box.dataset.loaded;
      }
    }

    function renderSchedule(data) {
      const box = host.querySelector("#mlList");
      st.day = data.day || ctx.api.todayStr();
      st.full = Array.isArray(data.full) ? data.full : [];
      st.items = Array.isArray(data.items) ? data.items : [];
      st.current = data.current || null;
      st.context = data.context || {};
      renderWeek();
      const meta = data.meta || {};
      const contextEvent = (st.context.event) || {};
      const eventText = contextEvent.kind && contextEvent.kind !== "none"
        ? " · " + (contextEvent.title || "突发事件") : "";
      host.querySelector("#mlDayMeta").textContent = data.day
        ? "日期：" + data.day + (meta.label ? " · " + meta.label : "") + (meta.rest ? " · 休息日" : "") + eventText
        : "";
      host.querySelector("#mlStatCount").textContent = st.items.length ? st.items.length + " 格" : "—";
      host.querySelector("#mlStatCurrent").textContent = (st.current && st.current.activity) || "—";

      const tree = Array.isArray(data.tree) ? data.tree : [];
      box.textContent = "";
      if (!tree.length) {
        box.innerHTML = '<div class="empty">暂无日程，点「重建今日日程」。</div>';
        renderMealsSleep([]);
        return;
      }
      tree.forEach((block) => {
        const details = document.createElement("details");
        details.className = "ml-group";
        details.open = Boolean(block.current);
        const summary = document.createElement("summary");
        const time = document.createElement("span");
        time.className = "ml-time";
        time.textContent = (block.start || "") + "-" + (block.end || "");
        const label = document.createElement("span");
        label.className = "ml-title";
        label.textContent = block.title || block.activity || "";
        const place = document.createElement("span");
        place.className = "ml-place";
        place.textContent = block.activity && block.title && block.activity !== block.title ? " · " + block.activity : "";
        summary.appendChild(time);
        summary.appendChild(label);
        summary.appendChild(place);
        details.appendChild(summary);
        (block.children || []).forEach((hour) => {
          const hourBox = document.createElement("div");
          hourBox.className = "ml-hour" + (hour.current ? " current" : "");
          hourBox.tabIndex = 0;
          hourBox.setAttribute("role", "button");
          hourBox.setAttribute("aria-label", (hour.start || "") + "-" + (hour.end || "") + " " + (hour.activity || "") + "，点击展开小日记");
          const line = document.createElement("div");
          line.className = "ml-hour-row";
          const chev = document.createElement("span");
          chev.className = "ml-chev";
          chev.textContent = "›";
          const hourTime = document.createElement("span");
          hourTime.className = "ml-time";
          hourTime.textContent = (hour.start || "") + "-" + (hour.end || "");
          const activity = document.createElement("span");
          activity.className = "ml-a";
          activity.textContent = hour.activity || "";
          if (hour.event) {
            const tag = document.createElement("span");
            tag.className = "badge warn";
            tag.textContent = eventTagText(hour.event);
            activity.appendChild(tag);
          }
          const metaText = [hour.place || "", hour.vehicle ? "开车" : "", hour.current ? "现在" : ""].filter(Boolean).join(" · ");
          const metaLine = document.createElement("span");
          metaLine.className = "ml-meta";
          metaLine.textContent = metaText;
          line.appendChild(chev);
          line.appendChild(hourTime);
          line.appendChild(activity);
          line.appendChild(metaLine);
          hourBox.appendChild(line);
          const wear = hour.outfit ? document.createElement("div") : null;
          if (wear) {
            wear.className = "ml-wear";
            wear.textContent = "穿 " + hour.outfit;
          }
          if (wear) hourBox.appendChild(wear);
          const slots = Array.isArray(hour.slots) && hour.slots.length ? hour.slots : slotsForHour(hour);
          if (slots.length) {
            const slotBox = document.createElement("div");
            slotBox.className = "ml-slots";
            slots.forEach((slot) => {
              const row = document.createElement("div");
              row.className = "ml-slot";
              const t = document.createElement("span");
              t.className = "ml-time";
              t.textContent = (slot.start || "") + "-" + (slot.end || "");
              const a = document.createElement("span");
              a.textContent = (slot.activity || "") + (slot.detail ? "｜" + slot.detail : "") + (slot.place ? "（" + slot.place + "）" : "");
              row.appendChild(t);
              row.appendChild(a);
              slotBox.appendChild(row);
            });
            hourBox.appendChild(slotBox);
          }
          const diary = document.createElement("div");
          diary.className = "ml-diary";
          diary.addEventListener("click", (event) => event.stopPropagation());
          hourBox.appendChild(diary);
          const open = () => toggleHourDiary(hourBox, hour);
          hourBox.addEventListener("click", open);
          hourBox.addEventListener("keydown", (event) => {
            if (event.key === "Enter" || event.key === " ") {
              event.preventDefault();
              open();
            }
          });
          details.appendChild(hourBox);
        });
        box.appendChild(details);
      });
      renderMealsSleep(tree);
    }

    /* ---- 周日期条：以当前日为中心前后三天，点即切日 ---- */
    const WEEK_CN = ["日", "一", "二", "三", "四", "五", "六"];
    function renderWeek() {
      const box = host.querySelector("#mlWeek");
      if (!box) return;
      const center = new Date((st.day || ctx.api.todayStr()) + "T12:00:00");
      const today = ctx.api.todayStr();
      box.textContent = "";
      for (let delta = -3; delta <= 3; delta += 1) {
        const d = new Date(center);
        d.setDate(d.getDate() + delta);
        const iso = d.getFullYear() + "-" + String(d.getMonth() + 1).padStart(2, "0") + "-" + String(d.getDate()).padStart(2, "0");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "week-day" + (iso === st.day ? " on" : "");
        btn.setAttribute("aria-pressed", iso === st.day ? "true" : "false");
        btn.innerHTML = '<span class="w">周' + WEEK_CN[d.getDay()] + (iso === today ? " · 今" : "") + '</span>'
          + '<span class="d">' + (d.getMonth() + 1) + "/" + d.getDate() + '</span>';
        btn.addEventListener("click", () => loadSchedule(iso));
        box.appendChild(btn);
      }
    }

    /* ---- 当日时段分布带：格子按起始小时归入五个时段 ---- */
    const DAYPARTS = [
      ["凌晨", 0, 5, "t-faint"], ["上午", 5, 11, "t-info"], ["午间", 11, 14, "t-warn"],
      ["下午", 14, 18, "t-accent"], ["晚间", 18, 24, "t-ok"],
    ];
    function renderDaypart(hours) {
      const row = host.querySelector("#mlDaypartRow");
      if (!row) return;
      const counts = DAYPARTS.map(() => 0);
      hours.forEach((hour) => {
        const h = parseInt(String(hour.start || "").slice(0, 2), 10);
        if (!Number.isFinite(h)) return;
        const idx = DAYPARTS.findIndex(([, from, to]) => h >= from && h < to);
        if (idx >= 0) counts[idx] += 1;
      });
      const total = counts.reduce((sum, n) => sum + n, 0);
      row.hidden = !total;
      if (!total) return;
      host.querySelector("#mlDaypartBand").innerHTML = DAYPARTS
        .map(([name, , , tone], i) => counts[i] ? '<i class="' + tone + '" style="width:' + Math.round(counts[i] / total * 100) + '%"></i>' : "")
        .join("");
      host.querySelector("#mlDaypartLegend").innerHTML = DAYPARTS
        .map(([name, , , tone], i) => '<span><b style="background:var(--' + tone + ')"></b>' + name + " " + counts[i] + " 格</span>")
        .join("");
      host.querySelector("#mlDaypartSub").textContent = "共 " + total + " 格 · 按起始小时归类";
    }

    function renderMealsSleep(tree) {
      const hours = [];
      tree.forEach((block) => (block.children || []).forEach((hour) => hours.push(hour)));
      const match = (hour, words) => {
        const text = [hour.activity, hour.title, hour.detail, (hour.slots || []).map(s => s.activity).join("")].filter(Boolean).join(" ");
        return words.some(w => text.includes(w));
      };
      const mealBox = host.querySelector("#mlMeals");
      const sleepBox = host.querySelector("#mlSleep");
      const fill = (box, list, emptyText) => {
        box.textContent = "";
        if (!list.length) {
          box.innerHTML = '<div class="empty">' + emptyText + '</div>';
          return;
        }
        list.forEach((hour) => {
          const row = document.createElement("div");
          row.className = "row-line";
          row.innerHTML = '<span class="ml-time">' + ctx.api.esc((hour.start || "") + "-" + (hour.end || "")) + '</span>'
            + '<span class="grow clip">' + ctx.api.esc(hour.activity || hour.title || "") + '</span>'
            + (hour.place ? '<span class="sub">' + ctx.api.esc(hour.place) + '</span>' : "")
            + (hour.current ? '<span class="badge accent">现在</span>' : "");
          box.appendChild(row);
        });
      };
      const meals = hours.filter(h => match(h, MEAL_WORDS));
      const sleeps = hours.filter(h => match(h, SLEEP_WORDS));
      fill(mealBox, meals, "这天日程里没有吃饭格子");
      fill(sleepBox, sleeps, "这天日程里没有睡眠格子");
      /* 摘要行：格数＋首末时间，不用点开就能知道三餐齐不齐 */
      const span = (list) => {
        const times = list.map(h => String(h.start || "")).filter(Boolean).sort();
        return times.length ? times[0] + " – " + times[times.length - 1] : "";
      };
      const mealSub = host.querySelector("#mlMealsSub");
      const sleepSub = host.querySelector("#mlSleepSub");
      if (mealSub) mealSub.textContent = meals.length
        ? meals.length + " 格 · " + span(meals) + (meals.length < 3 ? " · 不足三餐，注意吃饭" : " · 三餐有着落")
        : "从当日日程里摘出的吃饭格子";
      if (sleepSub) sleepSub.textContent = sleeps.length
        ? sleeps.length + " 格 · " + span(sleeps)
        : "睡觉/午睡/起床相关格子";
      renderDaypart(hours);
    }

    async function loadSchedule(date) {
      const box = host.querySelector("#mlList");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const payload = date ? {date} : {};
        const result = await ctx.api.call("schedule", payload);
        renderSchedule(ctx.api.objectFrom(result));
      } catch (error) {
        box.innerHTML = '<div class="empty">读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
      loadStatusBits();
    }

    function shiftDay(delta) {
      const base = new Date((st.day || ctx.api.todayStr()) + "T12:00:00");
      base.setDate(base.getDate() + delta);
      const next = base.getFullYear() + "-" + String(base.getMonth() + 1).padStart(2, "0") + "-" + String(base.getDate()).padStart(2, "0");
      loadSchedule(next);
    }

    host.querySelector("#mlPrev").addEventListener("click", () => shiftDay(-1));
    host.querySelector("#mlNext").addEventListener("click", () => shiftDay(1));
    host.querySelector("#mlToday").addEventListener("click", () => loadSchedule(ctx.api.todayStr()));
    /* ←/→ 翻日：输入框聚焦时不抢按键 */
    document.addEventListener("keydown", (e) => {
      if (ctx.api.current !== "life" || e.altKey || e.ctrlKey || e.metaKey) return;
      const t = e.target;
      if (t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.tagName === "SELECT" || t.isContentEditable)) return;
      if (e.key === "ArrowLeft") { e.preventDefault(); shiftDay(-1); }
      else if (e.key === "ArrowRight") { e.preventDefault(); shiftDay(1); }
    });
    host.querySelector("#mlRegen").addEventListener("click", async (event) => {
      const ok = await ctx.confirm({
        title: "重建今日日程",
        body: "重建今日日程是模型任务（耗时、耗 token），会覆盖今天的安排。确认重建？",
        accept: "重建", danger: true,
      });
      if (!ok) return;
      const btn = event.currentTarget;
      btn.disabled = true;
      try {
        await ctx.api.call("schedule_regen");
        await loadSchedule(ctx.api.todayStr());
        ctx.toast("日程已重建");
      } catch (error) {
        ctx.toast("重建失败：" + (error.message || error), true);
      } finally {
        btn.disabled = false;
      }
    });

    loadSchedule(ctx.api.todayStr());
  }

  window.AmoDashRegister({id: "life", mount: build});
})();