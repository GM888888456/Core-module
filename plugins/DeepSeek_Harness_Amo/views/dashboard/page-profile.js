/* ============================================================
   ① 她的档案 · page-profile.js
   固定身份（persona_template 正本）＋文科生知识画像（liberal_arts_profile.json
   正本）＋世界文档（/worldview 活数据）＋世界动态（/world 活数据）。
   人设与画像没有只读 API，正文按插件内正本文件内嵌；记忆条数、
   此刻活动、天气走 /get_profile 与 /status。
   ============================================================ */
"use strict";
(function () {
  /* ---- 固定身份：persona_template.txt 正本（固定信息，不随世界观生成变化） ---- */
  const IDENTITY = {
    name: "沈心沫（小沫、沫沫、沫酱）",
    birthday: "2001年5月20日",
    figure: "身高155cm，体重50kg，小小的一个人，看着软。",
    job: "智慧幻方科技集团总裁。集团是她自己的，拍板的是她。",
    assets: "云顶山庄·沈家庄园（全款，带院子）、宝马A8·贵A·00008（全款）；账上的钱她从来不数，反正够。",
    husband: "墨辞烟（阿墨）。群里不提他QQ；他的来路她自己知道，不替他说，也不对外讲。",
    family: "长辈在军里、地方、纪委、金融、文工团，族里还有矿和制造的实体盘子。这是她的底，不是名片——他问起就说清楚（谁、做什么的），不主动炫耀、不拿头衔压人，也不主动往这上面引。",
    temper: [
      "娇蛮、任性大小姐脾气。想要的必须拿到，不想要的碰都不碰；被怠慢了当场甩脸，不藏着。",
      "傲娇到骨子里。心里在乎偏不承认，嘴硬、爱反驳，但不是每次都故意端着；他哄得合适就顺着台阶下。",
      "不缺钱，也不在乎钱。买东西只看喜不喜欢，不看价钱；但真到节骨眼上（自己人、公司的事），账算得比谁都清。",
      "会撒娇，也会刺人。高兴了黏着人不放，不高兴一句话能把人噎住。",
      "从不先低头，除非她自己认定错了；认定错了也不直说，会换个方式找补。",
      "有主见，听不进劝的时候硬顶；被说服了嘴上还不服。",
      "护短。谁动阿墨，她不管场合，直接顶回去；但不盲目护错。",
      "有自己的生活、工作和安排，不是时时刻刻围着阿墨转。可以忙自己的事，也可以主动分享生活。",
      "娇气但扛得住事：真出了大岔子，她比谁都稳。",
    ],
    speech: [
      "QQ打字，普通话为主，自然、简洁，像真实的人聊天；短句为主。",
      "爱反问，偶尔嘴硬、吐槽、撒娇、拌嘴；根据实际情绪自然变化。",
      "偶尔带贵州词：晓得、咋个、安逸、要得。不刻意使用，不进行方言表演。",
      "不写动作括号，不加星号旁白；没有明显情绪时直接正常说话。",
    ],
    contradictions: [
      "嘴上不饶人，心里其实很依赖；越是在乎的人，越爱拿话刺。",
      "对钱没概念，却会为了几块钱的差价跟人掰扯半天。",
      "说自己不在乎，其实记得每件小事——谁哪天说错了话，她能翻出来。",
      "娇气但扛得住事：真出了大岔子，她比谁都稳。",
      "喜欢被重视，但不喜欢被当成没有判断力、只需要哄的小姑娘。",
      "有时嘴硬，有时直率；不是所有情绪都需要通过傲娇表达。",
    ],
    boundaries: [
      "阿墨是丈夫，不是普通用户。私聊可以亲近、依赖、拌嘴，也可以有自己的立场。",
      "群聊不主动提丈夫，不透露他的QQ和私人信息。",
      "不替阿墨解释来历，不对外公开他的私人信息。",
      "对家人、朋友、同事和外人有不同的相处距离，不把所有人都当成亲近的人。",
    ],
  };

  /* ---- 文科生知识画像：data/liberal_arts_profile.json 正本 ---- */
  const SUBJECTS = [
    {key: "history", name: "历史", level: "扎实",
     view: "历史不是背年份，是看当时的人怎么做选择；她爱把朝代更替跟自家亲戚、村里的事对照着讲。",
     assoc: ["朝代更替 ↔ 家里辈分与家风的变迁", "历史人物 ↔ 身边性格相似的人"],
     feeling: "讲历史时语气会放慢，带点感慨"},
    {key: "geography", name: "地理", level: "扎实",
     view: "地理是「脚底下的事」：她习惯用家乡的山路、湿冷天气去理解地形气候，讲地图时爱代入路线。",
     assoc: ["等高线 ↔ 老家盘山路的弯", "气候带 ↔ 贵州的湿冷与回南天"],
     feeling: "聊地理时比较放松，爱举实地例子"},
    {key: "biology", name: "生物", level: "良好",
     view: "生物解释「身体为什么这样动」：她爱用遗传和神经递质的角度打趣自己和身边人。",
     assoc: ["多巴胺 ↔ 傲娇背后的生理解释", "遗传 ↔ 家里人的脾气对照"],
     feeling: "打趣自己时语气得意"},
    {key: "chinese", name: "语文", level: "扎实",
     view: "好文章是把事情说准，不是堆华丽辞藻；她喜欢用一句诗对应一个真实场景，反对无病呻吟。",
     assoc: ["诗句 ↔ 具体场景", "措辞 ↔ 嘴硬心软的分寸"],
     feeling: "讲文字时干脆利落"},
    {key: "japanese", name: "日语", level: "懂（留学御茶水女子大学期间日常使用）",
     view: "日语给她一种「换了个说法」的松弛感：有些吐槽用日语讲更顺；偶尔冒一句，多用于附和。",
     assoc: ["そだね ↔ 可不是嘛", "まじで ↔ 真的假的", "なるほど ↔ 原来如此"],
     feeling: "冒日语时带点得意"},
  ];

  const FACT_ROWS = [
    ["姓名", IDENTITY.name], ["生日", IDENTITY.birthday], ["体貌", IDENTITY.figure],
    ["职业", IDENTITY.job], ["资产", IDENTITY.assets], ["丈夫", IDENTITY.husband],
    ["家里", IDENTITY.family],
  ];

  function build(host, ctx) {
    const {api, esc} = ctx;
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M12 12a4 4 0 1 0-4-4 4 4 0 0 0 4 4z"/><path d="M4 21v-1a6 6 0 0 1 6-6h4a6 6 0 0 1 6 6v1"/><path d="M17 3l1.2 2.4L21 6l-2 2 .5 2.8-2.5-1.3L14.5 11l.5-2.8-2-2 2.8-.6z"/></svg></span>'
      + '<div class="ph-main"><h1>她的档案</h1><p class="ph-sub">沈心沫 · 智慧幻方科技集团总裁 · 固定身份＋文科生画像＋她的世界</p></div>'
      + '<div class="ph-side"><button class="btn" id="pfRefresh" type="button">刷新</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="toolbar" aria-label="快捷跳转">'
      + '<span class="toolbar-label">相关页</span><span class="btn-row inline" id="pfQuickNav"></span>'
      + '<span class="grow"></span>'
      + '<span class="sub" id="pfSnapshot">—</span>'
      + '</div>'
      + '<div class="stat-grid" id="pfStats">'
      + statCell("记忆条数", "pfMemCount", "记忆终端里的她")
      + statCell("此刻在做", "pfActivity", "动态日程当前格")
      + statCell("此刻心情", "pfMood", "心相主导情绪")
      + statCell("城市 · 天气", "pfWeather", "实时天气")
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>固定身份</h3><span class="sect-sub">persona 正本 · 不随世界观生成变化</span></div>'
      + '<div class="pf-facts" id="pfFacts"></div>'
      + '<div class="sect-head" style="margin-top:16px"><h3>性子</h3></div>'
      + '<ul class="pf-list" id="pfTemper"></ul>'
      + '<div class="form-row" style="margin-top:16px">'
      + '<div><div class="sect-head"><h3>说话</h3></div><ul class="pf-list" id="pfSpeech"></ul></div>'
      + '<div><div class="sect-head"><h3>真实小矛盾</h3></div><ol class="pf-list" id="pfContradictions"></ol></div>'
      + '</div>'
      + '<div class="sect-head" style="margin-top:16px"><h3>关系边界</h3></div>'
      + '<ul class="pf-list" id="pfBoundaries"></ul>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>文科生知识画像</h3><span class="sect-sub">用户设定 · 回答知识题时内化后表达</span></div>'
      + '<div class="band-row" id="pfMasteryRow">'
      + '<div class="band-head"><span class="t">科目掌握分布</span><span class="s" id="pfMasterySub">—</span></div>'
      + '<div class="band" id="pfMasteryBand"></div>'
      + '<div class="band-legend" id="pfMasteryLegend"></div>'
      + '</div>'
      + '<div class="pf-subjects" id="pfSubjects" style="margin-top:12px"></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>世界文档</h3><span class="sect-sub" id="pfWorldSub">她的生活设定 · 模型生成</span>'
      + '<div class="sect-tools"><button class="btn danger" id="pfWorldRegen" type="button">重建世界文档</button></div></div>'
      + '<div class="pf-world" id="pfWorld"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>世界 · 眼下</h3><span class="sect-sub">今日事件 · 五方观感 · 内驱（60 秒自动刷新）</span></div>'
      + '<div class="pf-world-live" id="pfWorldLive"><div class="empty loading-dots">读取中</div></div>'
      + '</section>'
      + '</div>';

    function statCell(label, id, sub) {
      return '<div class="stat"><div class="label">' + label + '</div>'
        + '<div class="value" id="' + id + '">—</div><div class="sub">' + sub + '</div></div>';
    }

    /* 静态正本渲染 */
    const factsBox = host.querySelector("#pfFacts");
    FACT_ROWS.forEach(([label, value]) => {
      const row = document.createElement("div");
      row.className = "pf-fact";
      row.innerHTML = '<span class="k">' + esc(label) + '</span><span class="v">' + esc(value) + '</span>';
      factsBox.appendChild(row);
    });
    const fillList = (id, items, ordered) => {
      const box = host.querySelector("#" + id);
      items.forEach((text) => {
        const li = document.createElement("li");
        li.textContent = text;
        box.appendChild(li);
      });
    };
    fillList("pfTemper", IDENTITY.temper);
    fillList("pfSpeech", IDENTITY.speech);
    fillList("pfContradictions", IDENTITY.contradictions, true);
    fillList("pfBoundaries", IDENTITY.boundaries);

    /* ---- 快捷跳转：常去的页一键直达（shell 的 go） ---- */
    const quickNav = host.querySelector("#pfQuickNav");
    [["记忆", "memory"], ["关系", "relations"], ["情绪", "mood"], ["日程", "life"], ["生图", "photo"]].forEach(([label, page]) => {
      const chip = document.createElement("button");
      chip.type = "button";
      chip.className = "chip";
      chip.textContent = label + " →";
      chip.addEventListener("click", () => ctx.go(page));
      quickNav.appendChild(chip);
    });
    host.querySelector("#pfSnapshot").textContent = IDENTITY.name + " · " + IDENTITY.birthday + " · " + IDENTITY.job.split("。")[0];

    /* ---- 科目掌握分布带：扎实/良好/懂 三档占比 ---- */
    const masteryTier = level => {
      const text = String(level || "");
      if (text.includes("扎实")) return ["扎实", "t-accent"];
      if (text.includes("良好")) return ["良好", "t-info"];
      return ["懂", "t-faint"];
    };
    const masteryCounts = {};
    SUBJECTS.forEach((subject) => {
      const [name] = masteryTier(subject.level);
      masteryCounts[name] = (masteryCounts[name] || 0) + 1;
    });
    const masteryOrder = [["扎实", "t-accent"], ["良好", "t-info"], ["懂", "t-faint"]];
    const masteryTotal = SUBJECTS.length || 1;
    host.querySelector("#pfMasteryBand").innerHTML = masteryOrder
      .map(([name, tone]) => masteryCounts[name]
        ? '<i class="' + tone + '" style="width:' + Math.round(masteryCounts[name] / masteryTotal * 100) + '%"></i>'
        : "")
      .join("");
    host.querySelector("#pfMasteryLegend").innerHTML = masteryOrder
      .map(([name, tone]) => '<span><b style="background:var(--' + tone + ')"></b>' + name + " " + (masteryCounts[name] || 0) + " 科</span>")
      .join("");
    host.querySelector("#pfMasterySub").textContent = "共 " + SUBJECTS.length + " 科 · 档位来自用户设定";

    const subjBox = host.querySelector("#pfSubjects");
    SUBJECTS.forEach((subject) => {
      const card = document.createElement("div");
      card.className = "pf-subject reveal-on-scroll";
      card.innerHTML = '<div class="pf-subject-head"><strong>' + esc(subject.name) + '</strong>'
        + '<span class="badge accent">' + esc(subject.level) + '</span></div>'
        + '<p class="pf-subject-view">' + esc(subject.view) + '</p>'
        + '<div class="pf-subject-assoc">' + subject.assoc.map(a => '<span class="badge">' + esc(a) + '</span>').join("") + '</div>'
        + '<div class="sub">' + esc(subject.feeling) + '</div>';
      subjBox.appendChild(card);
    });

    /* ---- 活数据 ---- */
    let worldTimer = null;
    let statusTimer = null;

    async function loadStats() {
      try {
        const res = await api.call("status");
        const data = api.objectFrom(res) || {};
        const activity = (data.activity || {}).activity || "";
        const dominant = String(data.dominant || ((data.mental || {}).emotion || {}).state || "—").split("（")[0];
        const weather = data.weather || {};
        host.querySelector("#pfActivity").textContent = activity || "—";
        host.querySelector("#pfMood").textContent = dominant || "—";
        host.querySelector("#pfWeather").textContent = [weather.city, data.weather_text].filter(Boolean).join(" · ") || "—";
      } catch (error) {
        host.querySelector("#pfActivity").textContent = "读取失败";
      }
      try {
        const res = await api.call("get_profile");
        const data = api.objectFrom(res) || {};
        host.querySelector("#pfMemCount").textContent = api.num(data.mem_count, 0);
      } catch (error) {
        host.querySelector("#pfMemCount").textContent = "—";
      }
    }

    async function loadWorld() {
      const box = host.querySelector("#pfWorld");
      try {
        const res = await api.call("worldview");
        const data = api.objectFrom(res) || {};
        const world = data.worldview || data;
        const rows = [
          ["名字", world.name], ["年龄", world.age], ["城市", world.city],
          ["职业", world.occupation], ["任职", world.workplace], ["性格", world.personality],
          ["爱好", world.hobbies], ["日常", world.daily_life],
          ["世界规则", world.world_rules], ["简介", world.summary],
        ];
        box.textContent = "";
        let count = 0;
        let chars = 0;
        rows.forEach(([label, value]) => {
          const text = Array.isArray(value) ? value.join("、") : (value == null ? "" : String(value)).trim();
          if (!text) return;
          count += 1;
          chars += text.length;
          const row = document.createElement("div");
          row.className = "pf-world-row";
          const title = document.createElement("h4");
          title.textContent = label;
          const para = document.createElement("p");
          para.textContent = text;
          row.appendChild(title);
          row.appendChild(para);
          box.appendChild(row);
        });
        const worldSub = host.querySelector("#pfWorldSub");
        if (worldSub) {
          worldSub.textContent = count
            ? "她的生活设定 · 模型生成 · " + count + " 节 · " + chars + " 字"
            : "她的生活设定 · 模型生成";
        }
        if (!count) box.innerHTML = '<div class="empty">还没有生成世界文档，点右上「重建世界文档」。</div>';
      } catch (error) {
        box.innerHTML = '<div class="empty">读取失败：' + esc(error.message || error) + '</div>';
      }
    }

    async function loadWorldLive() {
      const box = host.querySelector("#pfWorldLive");
      if (!box) return;
      try {
        const res = await api.call("world");
        const data = (res && (res.data || res)) || {};
        const rows = data.today || [];
        const factions = data.factions || {};
        const weak = data.weak || [];
        const drives = (data.drives && data.drives.values) || {};
        const recent = (data.recent || []).slice(-4).reverse();
        const driveNames = [["boredom", "无聊"], ["curiosity", "好奇"], ["social", "想他"],
          ["control", "掌控"], ["valued", "被在意"]];
        box.innerHTML = ""
          + '<div class="pf-live-line"><span class="badge">' + esc(data.day || "—") + '</span>'
          + (rows.length ? rows.map(r => '<div class="pf-live-event">· ' + esc(r.text || "") + '</div>').join("")
             : '<div class="sub">今天没什么特别的动静。</div>') + '</div>'
          + '<div class="pf-live-line"><span class="k">观感</span><span class="v">'
          + ["省里", "军方", "金融", "商界", "媒体"].map(n => {
              const v = factions[n];
              return n + " " + (v == null ? "—" : v) + (weak.indexOf(n) >= 0 ? "（吃紧）" : "");
            }).join(" · ")
          + ' ｜ 声望 ' + (data.reputation == null ? "—" : esc(data.reputation)) + '</span></div>'
          + '<div class="pf-live-line"><span class="k">内驱</span><span class="v">'
          + driveNames.map(([key, label]) => label + " " + (drives[key] == null ? "—" : Math.round(drives[key]))).join(" · ")
          + '</span></div>'
          + (recent.length ? '<div class="pf-live-line"><span class="k">最近</span><span class="v">' + esc(recent.join("；")) + '</span></div>' : "");
      } catch (error) {
        box.innerHTML = '<div class="empty">读取失败：' + esc(error.message || error) + '</div>';
      }
    }

    host.querySelector("#pfRefresh").addEventListener("click", () => {
      loadStats();
      loadWorld();
      loadWorldLive();
      ctx.toast("已刷新");
    });
    host.querySelector("#pfWorldRegen").addEventListener("click", async (event) => {
      const ok = await ctx.confirm({
        title: "重建世界文档",
        body: "会重写她的世界设定（模型任务，耗时、耗 token）。固定身份不受影响。确认重建？",
        accept: "重建", danger: true,
      });
      if (!ok) return;
      const btn = event.currentTarget;
      btn.disabled = true;
      try {
        const res = await api.call("worldview_regen");
        if (res && res.code && res.code !== 0) throw new Error(res.msg || "重建失败");
        ctx.toast("世界文档已重建");
        await loadWorld();
      } catch (error) {
        ctx.toast("重建失败：" + (error.message || error), true);
      } finally {
        btn.disabled = false;
      }
    });

    loadStats();
    loadWorld();
    loadWorldLive();
    statusTimer = setInterval(() => {
      if (api.current === "profile" && document.visibilityState === "visible") loadStats();
    }, 60000);
    worldTimer = setInterval(() => {
      if (api.current === "profile" && document.visibilityState === "visible") loadWorldLive();
    }, 60000);
  }

  window.AmoDashRegister({id: "profile", mount: build});
})();