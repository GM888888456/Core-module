from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugins" / "DeepSeek_Harness_Amo"
UNIFIED = ROOT / "views" / "dashboard"
LEGACY_TERMINAL = ROOT / "amo_terminal" / "views" / "dashboard"


def test_unified_and_legacy_dashboard_documents_remain_identical():
    assert (UNIFIED / "index.html").read_bytes() == (LEGACY_TERMINAL / "index.html").read_bytes()


def test_unified_and_legacy_base_stylesheets_stay_identical():
    assert (UNIFIED / "dashboard-base.css").read_bytes() == (LEGACY_TERMINAL / "dashboard-base.css").read_bytes()


def test_host_bridge_fallback_is_explicitly_unified_only():
    unified = (UNIFIED / "shell.js").read_text(encoding="utf-8")
    terminal = (LEGACY_TERMINAL / "shell.js").read_text(encoding="utf-8")
    assert "const br = haveAuth ? null : officialBridge();" in unified
    assert "const br = haveAuth ? null : officialBridge();" not in terminal
    for source in (unified, terminal):
        assert "window.AmoDashRegister" in source
        assert "bridgeCall" in source


def test_dashboard_entrypoints_reference_existing_shared_assets():
    for dashboard in (UNIFIED, LEGACY_TERMINAL):
        html = (dashboard / "index.html").read_text(encoding="utf-8")
        for asset in ("dashboard-base.css", "shell.js", "page-motion.js"):
            assert (dashboard / asset).is_file(), f"{dashboard}: missing {asset}"
            assert asset in html
        for page in ("profile", "mood", "world", "memory", "life", "photo",
                     "bank", "company", "hospital", "relations", "host"):
            assert (dashboard / f"page-{page}.js").is_file(), f"{dashboard}: missing page-{page}.js"


def test_both_dashboards_share_wechat_palette_and_mobile_safe_area():
    unified = (UNIFIED / "dashboard-base.css").read_text(encoding="utf-8")
    legacy = (LEGACY_TERMINAL / "dashboard-base.css").read_text(encoding="utf-8")
    for css in (unified, legacy):
        assert "--t-accent: #07c160" in css
        assert "@media (max-width: 760px)" in css
        assert "env(safe-area-inset-bottom)" in css
        assert "env(safe-area-inset-top)" in css
        assert "font-size: 16px !important" in css
        assert "nav.rail .rail-link" in css

def test_dashboard_page_assets_retry_after_failed_load():
    for dashboard in (UNIFIED, LEGACY_TERMINAL):
        shell = (dashboard / "shell.js").read_text(encoding="utf-8")
        assert "const assetLoads = new Map()" in shell
        assert "link.onerror = () => fail(\"样式\")" in shell
        assert "script.onerror = () => fail(\"脚本\")" in shell
        assert "assetLoads.delete(id)" in shell
        assert "assets.add(id)" in shell
        assert "injectAssets(id).then(() =>" in shell
        assert "injectAssets(id).catch((error)" in shell


def test_dashboard_page_mount_waits_for_assets_and_can_retry():
    for dashboard in (UNIFIED, LEGACY_TERMINAL):
        shell = (dashboard / "shell.js").read_text(encoding="utf-8")
        mount = shell[shell.index("function mountPage(def)"):shell.index("function navMeta(id)")]
        assert "mounted.add(def.id)" in mount
        assert mount.index("def.mount(host") < mount.index("mounted.add(def.id)")
        assert "typeof def.mount !== \"function\"" in mount
        register = shell[shell.index("function register(def)"):shell.index("function assetFor(id)")]
        assert "pages.set(def.id, def)" in register
        assert "mountPage(def)" not in register

def test_business_dashboard_requests_ignore_stale_responses():
    dashboard = UNIFIED
    checks = {
        "page-bank.js": ("status", "assets", "bank", "history", "credit"),
        "page-company.js": ("company", "brief"),
        "page-hospital.js": ("hospital", "archive"),
    }
    for filename, channels in checks.items():
        source = (dashboard / filename).read_text(encoding="utf-8")
        assert "const requestSeq" in source
        for channel in channels:
            assert f"requestSeq.{channel}" in source
            assert f"requestId !== requestSeq.{channel}" in source

def test_world_dashboard_ignores_stale_cross_module_refreshes():
    source = (UNIFIED / "page-world.js").read_text(encoding="utf-8")
    assert "let loadSeq = 0" in source
    assert "async function fetchOne(key, fn, requestId)" in source
    assert "if (requestId !== loadSeq) return" in source
    assert "fetchOne(\"company\"" in source
    assert "fetchOne(\"bank\"" in source
    assert "fetchOne(\"hospital\"" in source
    assert "fetchOne(\"relations\"" in source
    assert "fetchOne(\"host\"" in source

def test_relationship_dashboard_ignores_stale_profile_and_memory_responses():
    source = (UNIFIED / "page-relations.js").read_text(encoding="utf-8")
    for name in ("loadSeq", "chatSeq", "gmemSeq"):
        assert f"{name}: 0" in source
        assert f"requestId !== st.{name}" in source
