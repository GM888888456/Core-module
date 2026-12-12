/* ============================================================
   ⑤ 生图 · page-photo.js
   接线与旧版完全一致（agent9 在改 photo 后端，这里只动 UI 层）：
   - callImage("photo/self", {kind:"self"|"id", clothes}) → {job}
   - callImage("photo/job", {id}) → {status, data:{image}, msg}（jobFrom 剥壳）
   - callImage("photo/last") → {image}；callImage("photo/clear")
   - /wardrobe 列表 + wardrobe/save|delete|wear；/weather/brief
   呈现：照片档案（拍一张/证件照/清除＋任务轮询）＋衣柜（含汉服/JK
   场景标签、穿上）＋天气穿搭建议。
   ============================================================ */
"use strict";
(function () {
  const WORLD_PHOTO_KEY = "amo_world_portrait";

  /* 任务返回体剥壳：桥接已剥外层 data，任务体里自己还有 data 字段
     （旧版 jobFrom 原样移植——再剥一层轮询就永远等不到 done） */
  function jobFrom(res) {
    let cur = res;
    for (let i = 0; i < 4; i += 1) {
      if (!cur || typeof cur !== "object") return {};
      if (cur.status !== undefined) return cur;
      if (cur.data && typeof cur.data === "object") { cur = cur.data; continue; }
      return cur;
    }
    return cur && typeof cur === "object" ? cur : {};
  }

  let st = null;

  function build(host, ctx) {
    st = {photo: "", busy: false, wardrobe: null, tapCount: 0, tapTimer: null};
    host.innerHTML =
      '<div class="panel-head">'
      + '<span class="ph-ico" aria-hidden="true"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3l-2.5-3z"/><circle cx="12" cy="13" r="3"/></svg></span>'
      + '<div class="ph-main"><h1>生图</h1><p class="ph-sub">照片档案 · 天气穿搭 · 汉服/JK（生成在生图引擎，这里只做面板）</p></div>'
      + '<div class="ph-side"><button class="btn" id="mpRefreshWardrobe" type="button">刷新衣柜</button></div>'
      + '</div>'
      + '<div class="page-body">'
      + '<div class="mp-layout">'
      + '<section class="sect mp-photo-sect">'
      + '<div class="sect-head"><h3>照片档案</h3><span class="sect-sub">单击照片＝拍一张 · 三击＝清除</span></div>'
      + '<div class="mp-photo" id="mpPhoto" role="button" tabindex="0" title="单击：拍一张；三击：清掉">'
      + '<img id="mpPhotoImg" alt="" loading="lazy" hidden/>'
      + '<div class="mp-photo-empty" id="mpPhotoEmpty">还没有照片<br/><span class="sub">点下面「拍一张」</span></div>'
      + '<div class="mp-photo-state" id="mpPhotoState"></div>'
      + '</div>'
      + '<div class="btn-row" style="margin-top:10px">'
      + '<button class="btn primary" id="mpTake" type="button">拍一张</button>'
      + '<button class="btn" id="mpIdPhoto" type="button">生成证件照</button>'
      + '<button class="btn danger" id="mpClear" type="button">清除照片</button>'
      + '</div>'
      + '<div class="sub" id="mpPhotoNote" style="margin-top:8px"></div>'
      + '</section>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>天气穿搭</h3><span class="sect-sub">按当前天气与场景推荐衣柜里的衣服</span>'
      + '<div class="sect-tools"><button class="btn" id="mpWeather" type="button">读天气</button></div></div>'
      + '<div id="mpWeatherBox"><div class="empty">点「读天气」取当前天气与穿搭建议</div></div>'
      + '</section>'
      + '</div>'

      + '<section class="sect">'
      + '<div class="sect-head"><h3>衣柜</h3><span class="sect-sub" id="mpWardrobeSub">服装库（记忆库 wardrobe 表）</span></div>'
      + '<div class="mp-wardrobe" id="mpWardrobe"><div class="empty loading-dots">读取中</div></div>'
      + '<div class="sect-head" style="margin-top:16px"><h3>加一件 / 改一件</h3></div>'
      + '<div class="form-row">'
      + '<div class="form-field"><label for="mpWName">名字</label><input class="input" id="mpWName" placeholder="例如：藏青 JK 制服"/></div>'
      + '<div class="form-field"><label for="mpWGender">性别</label><select class="select" id="mpWGender">'
      + '<option>通用</option><option>女</option><option>男</option></select></div>'
      + '<div class="form-field"><label for="mpWNote">备注</label><input class="input" id="mpWNote" placeholder="可空"/></div>'
      + '</div>'
      + '<div class="form-field" style="margin-top:10px"><label>场景（可多选）</label>'
      + '<div class="mp-scenes" id="mpWScenes"><span class="sub loading-dots">读取中</span></div></div>'
      + '<div class="btn-row" style="margin-top:10px">'
      + '<button class="btn primary" id="mpWSave" type="button">保存</button>'
      + '<button class="btn" id="mpWReset" type="button">清空表单</button>'
      + '</div>'
      + '<input type="hidden" id="mpWId" value=""/>'
      + '</section>'
      + '</div>';

    const photoEl = host.querySelector("#mpPhoto");
    const photoImg = host.querySelector("#mpPhotoImg");
    const photoEmpty = host.querySelector("#mpPhotoEmpty");
    const photoState = host.querySelector("#mpPhotoState");

    function applyPhoto(src) {
      st.photo = src || "";
      if (src) {
        photoImg.src = src;
        photoImg.hidden = false;
        photoEmpty.hidden = true;
        try { localStorage.setItem(WORLD_PHOTO_KEY, src); } catch (error) {}
      } else {
        photoImg.removeAttribute("src");
        photoImg.hidden = true;
        photoEmpty.hidden = false;
        try { localStorage.removeItem(WORLD_PHOTO_KEY); } catch (error) {}
      }
    }
    function setState(text, isError) {
      photoState.textContent = text || "";
      photoState.className = "mp-photo-state" + (isError ? " error" : "");
      photoState.hidden = !text;
    }

    /* ---- 任务轮询（旧版 pollPhotoJob 原样） ---- */
    async function pollPhotoJob(jobId, timeoutMs) {
      const started = Date.now();
      let lastError = "";
      while (Date.now() - started < timeoutMs) {
        await new Promise((resolve) => setTimeout(resolve, 1500));
        let payload = {};
        try {
          payload = jobFrom(await ctx.api.callImage("photo/job", {id: jobId}));
        } catch (error) {
          const msg = String((error && error.message) || error);
          if (/任务不存在|未授权|Missing API key|\b40[13]\b/.test(msg)) throw new Error(msg.slice(0, 80));
          lastError = msg;
          continue;
        }
        if (payload.status === "done") return payload.data || {};
        if (payload.status === "error") throw new Error(payload.msg || "生成失败");
      }
      throw new Error(lastError ? ("生成超时：" + lastError.slice(0, 40)) : "生成超时，稍后再试");
    }

    async function requestPhoto(kind, clothes) {
      if (st.busy) return;
      st.busy = true;
      photoEl.classList.add("loading");
      setState(kind === "id" ? "正在生成证件照…" : "正在拍照…");
      host.querySelector("#mpTake").disabled = true;
      host.querySelector("#mpIdPhoto").disabled = true;
      try {
        const start = ctx.api.objectFrom(await ctx.api.callImage("photo/self", {kind, clothes: clothes || ""})) || {};
        const jobId = start.job;
        if (!jobId) throw new Error("后端没返回任务号");
        const data = await pollPhotoJob(jobId, 200000);
        if (!data.image) throw new Error("没拿到图片");
        applyPhoto(data.image);
        setState("");
        ctx.toast(kind === "id" ? "证件照生成好了" : "照片生成好了");
      } catch (error) {
        const msg = String((error && error.message) || error).slice(0, 60);
        setState(msg, true);
        ctx.toast("照片生成失败：" + msg, true);
      } finally {
        photoEl.classList.remove("loading");
        st.busy = false;
        host.querySelector("#mpTake").disabled = false;
        host.querySelector("#mpIdPhoto").disabled = false;
      }
    }

    /* 单击＝拍一张；三击＝清除（双击留给「她的档案·世界」导航） */
    photoEl.addEventListener("click", () => {
      st.tapCount += 1;
      if (st.tapTimer) clearTimeout(st.tapTimer);
      st.tapTimer = setTimeout(() => {
        const count = st.tapCount;
        st.tapCount = 0;
        st.tapTimer = null;
        if (count >= 3) {
          clearPhoto();
        } else if (count === 2) {
          ctx.go("profile");
        } else if (count === 1) {
          requestPhoto("self", "");
        }
      }, 300);
    });
    photoEl.addEventListener("keydown", (event) => {
      if (event.key === "Enter" || event.key === " ") { event.preventDefault(); requestPhoto("self", ""); }
    });

    async function clearPhoto() {
      const ok = await ctx.confirm({
        title: "清除照片",
        body: "清掉服务端存的这张照片？本地预览也会一起清掉。",
        accept: "清除", danger: true,
      });
      if (!ok) return;
      applyPhoto("");
      setState("已清除");
      setTimeout(() => setState(""), 1400);
      try { await ctx.api.callImage("photo/clear"); } catch (error) {}
    }

    host.querySelector("#mpTake").addEventListener("click", () => requestPhoto("self", ""));
    host.querySelector("#mpClear").addEventListener("click", clearPhoto);
    host.querySelector("#mpIdPhoto").addEventListener("click", () => {
      const clothes = window.prompt("证件照的衣服（脸、五官、身材不变，只换衣服）：\n例如：白衬衫 / 深色西装 / 藏青针织衫", "");
      if (clothes === null) return;
      requestPhoto("id", clothes.trim());
    });

    /* 刷新/重开面板后取回服务端存的那张图 */
    async function loadSavedPhoto() {
      try {
        const res = await ctx.api.callImage("photo/last");
        const data = ctx.api.objectFrom(res) || {};
        const src = data.image || "";
        if (src && !photoImg.getAttribute("src")) applyPhoto(src);
      } catch (error) {
        try {
          const saved = localStorage.getItem(WORLD_PHOTO_KEY) || "";
          if (saved && !photoImg.getAttribute("src")) applyPhoto(saved);
        } catch (inner) {}
      }
    }

    /* ---- 衣柜 ---- */
    let editingId = "";
    async function loadWardrobe() {
      const box = host.querySelector("#mpWardrobe");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.call("wardrobe");
        const data = ctx.api.objectFrom(res) || {};
        st.wardrobe = data;
        const items = Array.isArray(data.items) ? data.items : [];
        const scenes = Array.isArray(data.scenes) ? data.scenes : [];
        const current = String(data.current || "");
        host.querySelector("#mpWardrobeSub").textContent =
          "服装库 · " + (data.count != null ? data.count + " 件" : items.length + " 件")
          + (current ? " · 今天穿：" + current : "") + " · " + (data.backend || "");
        box.textContent = "";
        if (!items.length) {
          box.innerHTML = '<div class="empty">衣柜还是空的，下面加一件</div>';
        } else {
          items.forEach((item) => {
            const row = document.createElement("div");
            row.className = "row-line mp-wrow";
            const sceneLabels = (item.scenes || []).map((key) => {
              const found = scenes.find(s => s.key === key);
              return found ? found.label : key;
            });
            row.innerHTML = '<div class="grow" style="min-width:0">'
              + '<div class="clip" style="font-weight:600">' + ctx.api.esc(item.name || "")
              + (String(item.name || "") === current ? ' <span class="badge accent">今天穿的</span>' : "") + '</div>'
              + '<div class="sub clip">' + ctx.api.esc(sceneLabels.join(" · ") || "未选场景")
              + (item.gender && item.gender !== "通用" ? " · " + ctx.api.esc(item.gender) : "")
              + (item.note ? " · " + ctx.api.esc(item.note) : "") + '</div></div>';
            const acts = document.createElement("div");
            acts.className = "btn-row";
            const wear = document.createElement("button");
            wear.className = "btn small primary";
            wear.type = "button";
            wear.textContent = "穿上";
            wear.addEventListener("click", async () => {
              try {
                const r = await ctx.api.call("wardrobe/wear", {name: item.name});
                if (r && r.code && r.code !== 0) throw new Error(r.msg || "换装失败");
                ctx.toast(r.msg || ("换好了：" + item.name));
                loadWardrobe();
              } catch (error) {
                ctx.toast(error.message || "换装失败", true);
              }
            });
            const edit = document.createElement("button");
            edit.className = "btn small";
            edit.type = "button";
            edit.textContent = "编辑";
            edit.addEventListener("click", () => {
              editingId = String(item.id || "");
              host.querySelector("#mpWId").value = editingId;
              host.querySelector("#mpWName").value = item.name || "";
              host.querySelector("#mpWGender").value = item.gender || "通用";
              host.querySelector("#mpWNote").value = item.note || "";
              renderSceneChecks(item.scenes || []);
              host.querySelector("#mpWName").focus();
            });
            const del = document.createElement("button");
            del.className = "btn small danger";
            del.type = "button";
            del.textContent = "删除";
            del.addEventListener("click", async () => {
              const ok = await ctx.confirm({
                title: "删除衣服",
                body: "从衣柜删掉「" + (item.name || "") + "」？",
                accept: "删除", danger: true,
              });
              if (!ok) return;
              try {
                const r = await ctx.api.call("wardrobe/delete", {id: item.id});
                if (r && r.code && r.code !== 0) throw new Error(r.msg || "删除失败");
                ctx.toast("已删除");
                loadWardrobe();
              } catch (error) {
                ctx.toast(error.message || "删除失败", true);
              }
            });
            acts.appendChild(wear);
            acts.appendChild(edit);
            acts.appendChild(del);
            row.appendChild(acts);
            box.appendChild(row);
          });
        }
        renderSceneChecks(editingId ? undefined : []);
      } catch (error) {
        box.innerHTML = '<div class="empty">衣柜读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    }

    let sceneDefs = [];
    function renderSceneChecks(selected) {
      const box = host.querySelector("#mpWScenes");
      const defs = (st.wardrobe && Array.isArray(st.wardrobe.scenes) && st.wardrobe.scenes.length)
        ? st.wardrobe.scenes
        : sceneDefs;
      if (!defs.length) {
        box.innerHTML = '<span class="sub">场景目录还没读到（衣柜接口未返回）</span>';
        return;
      }
      sceneDefs = defs;
      box.textContent = "";
      defs.forEach((scene) => {
        const label = document.createElement("label");
        label.className = "mp-scene";
        const input = document.createElement("input");
        input.type = "checkbox";
        input.value = scene.key;
        input.checked = Array.isArray(selected) && selected.includes(scene.key);
        label.appendChild(input);
        label.appendChild(document.createTextNode(scene.label || scene.key));
        box.appendChild(label);
      });
    }

    host.querySelector("#mpWSave").addEventListener("click", async () => {
      const name = host.querySelector("#mpWName").value.trim();
      if (!name) { ctx.toast("名字太短", true); return; }
      const scenes = Array.from(host.querySelectorAll("#mpWScenes input:checked")).map(i => i.value);
      if (!scenes.length) { ctx.toast("场景没选", true); return; }
      const payload = {
        name, scenes,
        gender: host.querySelector("#mpWGender").value,
        note: host.querySelector("#mpWNote").value.trim(),
      };
      const id = host.querySelector("#mpWId").value.trim();
      if (id) payload.id = id;
      try {
        const res = await ctx.api.call("wardrobe/save", payload);
        if (res && res.code && res.code !== 0) throw new Error(res.msg || "保存失败");
        ctx.toast(res.msg || ("已保存：" + name));
        editingId = "";
        host.querySelector("#mpWId").value = "";
        host.querySelector("#mpWName").value = "";
        host.querySelector("#mpWNote").value = "";
        renderSceneChecks([]);
        loadWardrobe();
      } catch (error) {
        ctx.toast(error.message || "保存失败", true);
      }
    });
    host.querySelector("#mpWReset").addEventListener("click", () => {
      editingId = "";
      host.querySelector("#mpWId").value = "";
      host.querySelector("#mpWName").value = "";
      host.querySelector("#mpWNote").value = "";
      renderSceneChecks([]);
    });
    host.querySelector("#mpRefreshWardrobe").addEventListener("click", loadWardrobe);

    /* ---- 天气穿搭 ---- */
    host.querySelector("#mpWeather").addEventListener("click", async () => {
      const box = host.querySelector("#mpWeatherBox");
      box.innerHTML = '<div class="empty loading-dots">读取中</div>';
      try {
        const res = await ctx.api.call("weather/brief");
        const data = ctx.api.objectFrom(res) || {};
        const weather = data.weather || {};
        if (!weather || !weather.city) {
          box.innerHTML = '<div class="empty">天气：还没取到（要在设置里配好和风 Key 与城市）</div>';
          return;
        }
        const parts = [weather.city];
        if (weather.text) parts.push(weather.text);
        if (weather.temp !== undefined && weather.temp !== null && weather.temp !== "") parts.push(weather.temp + "℃");
        if (weather.humidity) parts.push("湿度 " + weather.humidity + "%");
        if (weather.wind) parts.push(weather.wind);
        let note = parts.join(" · ");
        if (weather.source === "simulate") note += "（模拟数据，配好和风 Key 才是真实天气）";
        /* 穿搭建议：按温度挑场景（冷→外套，热→清爽），从衣柜里找对应衣服 */
        const temp = Number(weather.temp);
        let advice = "常温，衣柜里当季的衣服都合适。";
        const items = (st.wardrobe && Array.isArray(st.wardrobe.items)) ? st.wardrobe.items : [];
        if (Number.isFinite(temp)) {
          const wantScenes = temp <= 10 ? ["cold", "winter", "外套"]
            : temp <= 20 ? ["mild", "autumn", "春秋"]
            : temp <= 26 ? ["mild", "summer", "清爽"]
            : ["hot", "summer", "清爽"];
          const picks = items.filter(item => (item.scenes || []).some(s => wantScenes.some(w => String(s).includes(w) || String(s) === w)));
          if (picks.length) {
            advice = "现在 " + weather.temp + "℃（" + (weather.text || "") + "），衣柜里合适的是："
              + picks.slice(0, 4).map(i => i.name).join("、") + "。点「穿上」可以直接换。";
          } else {
            advice = "现在 " + weather.temp + "℃（" + (weather.text || "") + "），衣柜里还没有对应场景的衣服，下面加一件。";
          }
        }
        box.innerHTML = '<div class="mp-weather-line">' + ctx.api.esc(note) + '</div>'
          + '<div class="mp-weather-advice">' + ctx.api.esc(advice) + '</div>';
      } catch (error) {
        box.innerHTML = '<div class="empty">天气读取失败：' + ctx.api.esc(error.message || error) + '</div>';
      }
    });

    loadSavedPhoto();
    loadWardrobe();
  }

  window.AmoDashRegister({id: "photo", mount: build});
})();