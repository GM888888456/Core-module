/* ============================================================
   智慧幻方：终端 · 页面动效（抄陪伴小屋 page-motion.js 的骨架）
   - 切页时 panelHead 与内容体做方向性位移＋淡入；
   - stat 格按序 stagger 浮现（IntersectionObserver 触发进入视口的行）；
   - prefers-reduced-motion / data-motion="off" 下全部退化为瞬时终态，
     信息不丢，只是不动。
   ============================================================ */
"use strict";
window.AmoPageMotion = (() => {
  const pages = new WeakMap();
  const animations = new Map();
  const navigation = new WeakMap();
  const systemMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  const ease = "cubic-bezier(.22, .72, .24, 1)";
  let observedMode = "";

  function mode() {
    const preference = document.documentElement.dataset.motion;
    if (systemMotion.matches || preference === "off") return "off";
    return preference === "low" ? "low" : "full";
  }
  function duration() {
    const value = getComputedStyle(document.documentElement).getPropertyValue("--dur").trim();
    const parsed = parseFloat(value);
    return Number.isFinite(parsed) ? parsed * (value.endsWith("ms") ? 1 : 1000) : 240;
  }
  function cancel(element) {
    animations.get(element)?.cancel();
    animations.delete(element);
  }
  function cancelWithin(host) {
    for (const element of animations.keys()) if (element === host || host.contains(element)) cancel(element);
  }
  function animate(element, frames, options = {}) {
    cancel(element);
    if (!element?.animate || mode() === "off" || !element.getClientRects().length) return null;
    const animation = element.animate(frames, {duration: duration(), easing: ease, fill: "both", ...options});
    animations.set(element, animation);
    const release = () => {
      if (animations.get(element) === animation) animations.delete(element);
      animation.cancel();
    };
    animation.finished.then(release, release);
    return animation;
  }

  /* 单个元素入场：淡入＋轻微位移；low 档只淡入 */
  function reveal(element, {enabled = true, direction = 1, delay = 0, distance = 7} = {}) {
    if (!enabled || !element || mode() === "off") return;
    for (let parent = element.parentElement; parent; parent = parent.parentElement) {
      if (animations.has(parent)) return;   // 外层已在入场，不叠第二遍
    }
    const reduced = mode() === "low";
    const frames = reduced ? [{opacity: .72}, {opacity: 1}]
      : [{opacity: .5, transform: `translate(${direction * distance}px, ${distance}px)`},
         {opacity: 1, transform: "translate(0, 0)"}];
    animate(element, frames, {delay: reduced ? 0 : delay});
  }

  /* stat 格 stagger：同一容器里的 .stat 按索引错开 */
  function revealStats(host) {
    if (!host || mode() === "off") return;
    const stats = host.querySelectorAll(".stat-grid .stat");
    stats.forEach((stat, index) => reveal(stat, {delay: Math.min(index * 36, 260), distance: 5}));
  }

  /* 切页：提交新 DOM 后，头与体按导航方向做位移淡入 */
  function paintPage(host, key, commit) {
    const previous = pages.get(host);
    cancelWithin(host);
    if (typeof commit === "function") commit();
    const links = Array.from(document.querySelectorAll('.rail-link[data-page]'));
    const index = links.findIndex((link) => link.dataset.page === key);
    pages.set(host, {key, index});
    if (!previous || previous.key === key || host.hidden) return;
    const direction = index < previous.index ? -1 : 1;
    const head = host.querySelector(".panel-head");
    if (head) reveal(head, {direction, distance: 3});
    const body = host.querySelector(".page-body");
    if (body) reveal(body, {direction, delay: 24});
    revealStats(host);
  }

  /* 左栏激活指示：跟随选中项平移（ResizeObserver 兜底尺寸变化） */
  function syncNavigation(host, {motion = true} = {}) {
    if (!host) return;
    let state = navigation.get(host);
    if (!state || state.indicator.parentElement !== host) {
      state?.observer.disconnect();
      const indicator = document.createElement("span");
      indicator.className = "rail-indicator";
      indicator.setAttribute("aria-hidden", "true");
      host.append(indicator);
      const observer = new ResizeObserver(() => syncNavigation(host, {motion: false}));
      observer.observe(host);
      state = {indicator, observer, selected: null};
      navigation.set(host, state);
      host.dataset.motionNav = "";
    }
    const {indicator} = state;
    const selected = host.querySelector('.rail-link[data-page][aria-pressed="true"]');
    const old = !indicator.hidden && state.selected ? state.selected.getBoundingClientRect() : null;
    cancel(indicator);
    indicator.hidden = !selected;
    if (!selected) { state.selected = null; return; }
    const x = selected.offsetLeft, y = selected.offsetTop;
    const width = selected.offsetWidth, height = selected.offsetHeight;
    const transform = `translate(${x}px, ${y}px)`;
    indicator.style.width = width + "px";
    indicator.style.height = height + "px";
    indicator.style.transform = transform;
    if (motion && old && selected !== state.selected && mode() === "full") {
      const bounds = host.getBoundingClientRect();
      animate(indicator, [
        {transform: `translate(${old.left - bounds.left + host.scrollLeft}px, ${old.top - bounds.top + host.scrollTop}px) scale(${old.width / width}, ${old.height / height})`},
        {transform},
      ]);
    }
    state.selected = selected;
  }

  function stop() {
    for (const element of animations.keys()) cancel(element);
  }
  function preferencesChanged() {
    const currentMode = mode();
    if (currentMode === observedMode) return;
    observedMode = currentMode;
    stop();
    syncNavigation(document.getElementById("shellRail"), {motion: false});
  }

  /* 滚动进入视口的 .reveal-on-scroll 元素淡入（懒内容用） */
  let scrollObserver = null;
  function bindScrollReveal() {
    if (!("IntersectionObserver" in window)) return;
    scrollObserver = new IntersectionObserver((entries) => {
      entries.forEach((entry) => {
        if (!entry.isIntersecting) return;
        reveal(entry.target, {distance: 5});
        scrollObserver.unobserve(entry.target);
      });
    }, {rootMargin: "0px 0px -6% 0px"});
    const scan = (root) => {
      (root || document).querySelectorAll(".reveal-on-scroll:not([data-revealed])").forEach((el) => {
        el.dataset.revealed = "1";
        scrollObserver.observe(el);
      });
    };
    scan(document);
    new MutationObserver((mutations) => {
      for (const mutation of mutations) {
        mutation.addedNodes.forEach((node) => {
          if (node.nodeType === 1) scan(node.nodeType === 1 && node.matches?.(".reveal-on-scroll") ? node.parentElement : node);
        });
      }
    }).observe(document.body, {childList: true, subtree: true});
  }

  function bind() {
    observedMode = mode();
    const preferences = new MutationObserver(preferencesChanged);
    preferences.observe(document.documentElement, {attributes: true, attributeFilter: ["data-motion", "data-theme"]});
    systemMotion.addEventListener("change", preferencesChanged);
    window.addEventListener("resize", () => syncNavigation(document.getElementById("shellRail"), {motion: false}));
    document.addEventListener("visibilitychange", () => { if (document.hidden) stop(); });
    window.addEventListener("pagehide", stop);
    bindScrollReveal();
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", bind, {once: true});
  else bind();

  return {mode, paintPage, reveal, revealStats, syncNavigation, stop};
})();