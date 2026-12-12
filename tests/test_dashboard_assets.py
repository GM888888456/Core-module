from pathlib import Path


ROOT = Path(__file__).resolve().parents[1] / "plugins" / "DeepSeek_Harness_Amo"
UNIFIED = ROOT / "views" / "dashboard"
LEGACY_TERMINAL = ROOT / "amo_terminal" / "views" / "dashboard"


def test_unified_and_legacy_dashboard_documents_remain_identical():
    assert (UNIFIED / "index.html").read_bytes() == (LEGACY_TERMINAL / "index.html").read_bytes()


def test_unified_base_stylesheet_is_an_ordered_superset_of_terminal_stylesheet():
    unified = (UNIFIED / "dashboard-base.css").read_text(encoding="utf-8").splitlines()
    terminal = (LEGACY_TERMINAL / "dashboard-base.css").read_text(encoding="utf-8").splitlines()
    cursor = iter(unified)
    for line in terminal:
        assert any(candidate == line for candidate in cursor), f"terminal CSS line drifted: {line}"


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
        assert "nav.rail .rail-link" in css
