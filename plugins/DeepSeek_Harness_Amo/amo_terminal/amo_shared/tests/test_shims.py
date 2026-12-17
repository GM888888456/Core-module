# -*- coding: utf-8 -*-
"""公共模块入口（shim）回归测试。

跑法（插件根目录不再写死）：

    cd …/amo_terminal/amo_shared
    python3 -m pytest tests/test_shims.py
    AMO_PLUGINS=/data/astrbot/plugins python3 -m pytest tests/test_shims.py

覆盖：

1. 各插件里**实际存在**的入口都能加载，并且拿到的是同一份公共实现（同一个类对象）；
2. ``Chain`` 行为不变：trace 号、steps、ok、summary、失败打 warning；
3. 记忆层的入口仍然是「成功步骤打 debug」；
4. 终端插件缺失 / 公共实现过旧 / 公共实现缺接口 → 降级成最小实现，导入不抛异常；
5. 入口矩阵与仓库真实文件一致（少一个、多一个都报错）。

2026-12-02（AKC P0.5 基线修复）：

- 原来这里写死「五个插件都有 chain / link / config_watch」，但 Image 插件
  2026-11-28 起就不再用这三个入口（连 ``sp/`` 下的副本一起删了，代码里没有引用），
  于是测试长期红 12 条。这 12 条噪音会把真正的导入问题盖住。
- 现在改成**显式矩阵**：矩阵声明「谁该有哪个入口」，``EntryMatrixTest`` 校验
  文件与矩阵是否对得上——删了入口不同步矩阵会红，偷偷加回一份手改副本也会红。
"""

from __future__ import annotations

import importlib.util
import io
import os
import shutil
import sys
import tempfile
import unittest

TERMINAL = "amo_terminal"
LEGACY_ROOT = "/data/astrbot/plugins"
_LOADED = 0


def _plugins_root():
    """插件根目录：环境变量 > 按本文件位置推 > 老路径兜底。

    amo_shared/tests/test_shims.py → tests → amo_shared → 终端插件目录 → plugins
    """
    env = str(os.environ.get("AMO_PLUGINS") or "").strip()
    if env:
        return env
    here = os.path.dirname(os.path.abspath(__file__))
    derived = os.path.dirname(os.path.dirname(os.path.dirname(here)))
    if os.path.isdir(os.path.join(derived, TERMINAL)):
        return derived
    return LEGACY_ROOT


PLUGINS = _plugins_root()

ALL_PLUGINS = (
    TERMINAL,
    "amo_finance",
    "amo_market",
    "amo_medical",
    "amo_relationship",
)

#: (插件目录, 子目录) —— 每个入口的真实落点。子目录为空串表示插件根目录。
#: Image 只有 config_guard：chain / link / config_watch 在 2026-11-28 已删除且无引用，
#: 恢复它们等于把死文件放回仓库，所以这里按真实状态声明。
CHAIN_ENTRIES = (
    (TERMINAL, ""),
    ("amo_finance", ""),
    ("amo_market", ""),
    ("amo_medical", ""),
    (TERMINAL, "mem"),
)
LINK_ENTRIES = (
    ("amo_finance", ""),
    ("amo_market", ""),
    ("amo_medical", ""),
    (TERMINAL, "mem"),
)
CONFIG_GUARD_ENTRIES = tuple((plugin, "") for plugin in ALL_PLUGINS) + ((TERMINAL, "mem"),)
CONFIG_WATCH_ENTRIES = (
    ("amo_finance", ""),
    ("amo_market", ""),
    ("amo_medical", ""),
    (TERMINAL, "mem"),
)

SHIM_FILES = ("chain.py", "link.py", "config_guard.py", "config_watch.py")
SHIM_DIRS = ("", "mem", "sp")


def entry_path(plugin, sub, filename):
    return os.path.join(PLUGINS, plugin, sub, filename) if sub else os.path.join(PLUGINS, plugin, filename)


def load(path, name=None):
    """按文件路径加载一个入口模块（模拟 AstrBot 的加载方式）。"""
    global _LOADED
    _LOADED += 1
    name = name or "shim_test_%d" % _LOADED
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    # 子包（Image/sp、Terminal/mem）在生产里是把这个目录插进 sys.path 再 import 的，
    # 所以 sp/link.py 这类「from sp_link import *」的兼容层，测试里也要同样给路径。
    folder = os.path.dirname(path)
    added = folder not in sys.path
    if added:
        sys.path.insert(0, folder)
    try:
        spec.loader.exec_module(module)
    finally:
        if added:
            try:
                sys.path.remove(folder)
            except ValueError:
                pass
    return module


class FakeLog:
    def __init__(self):
        self.lines = []

    def _record(self, level):
        def take(message, *args, **kwargs):
            self.lines.append((level, str(message)))
        return take

    def __getattr__(self, level):
        return self._record(level)


class EntryMatrixTest(unittest.TestCase):
    """入口矩阵：谁该有哪个 shim，文件就得对得上。"""

    def test_plugins_root_is_real(self):
        self.assertTrue(os.path.isdir(PLUGINS), "插件根目录不存在：%s" % PLUGINS)
        missing = [p for p in ALL_PLUGINS if not os.path.isdir(os.path.join(PLUGINS, p))]
        self.assertEqual(missing, [],
                         "插件根目录 %s 下缺少 %s（容器内可用 AMO_PLUGINS 指定）"
                         % (PLUGINS, "、".join(missing)))

    def test_matrix_matches_repo(self):
        expected = set()
        for entries, filename in ((CHAIN_ENTRIES, "chain.py"),
                                  (LINK_ENTRIES, "link.py"),
                                  (CONFIG_GUARD_ENTRIES, "config_guard.py"),
                                  (CONFIG_WATCH_ENTRIES, "config_watch.py")):
            for plugin, sub in entries:
                expected.add((plugin, sub, filename))
        actual = set()
        for plugin in ALL_PLUGINS:
            for sub in SHIM_DIRS:
                for filename in SHIM_FILES:
                    if os.path.isfile(entry_path(plugin, sub, filename)):
                        actual.add((plugin, sub, filename))
        self.assertEqual(sorted(actual - expected), [],
                         "仓库里有矩阵没声明的入口：要么是手改的副本，要么删了没同步矩阵")
        self.assertEqual(sorted(expected - actual), [],
                         "矩阵声明了但文件不存在")


class SharedTest(unittest.TestCase):
    def setUp(self):
        self.terminal = load(os.path.join(PLUGINS, TERMINAL, "chain.py"))
        self.finance = load(os.path.join(PLUGINS, "amo_finance", "chain.py"))
        self.market = load(os.path.join(PLUGINS, "amo_market", "chain.py"))
        self.medical = load(os.path.join(PLUGINS, "amo_medical", "chain.py"))
        self.mem = load(os.path.join(PLUGINS, TERMINAL, "mem", "mem_chain.py"))
        self.modules = (("terminal", self.terminal), ("finance", self.finance),
                        ("market", self.market), ("medical", self.medical),
                        ("mem", self.mem))

    def test_all_use_shared_implementation(self):
        for name, module in self.modules:
            self.assertEqual(getattr(module, "SHIM_SOURCE", ""), "shared", name)
        # 同一个类对象：任何一处 isinstance 判断都不会因为「另一份拷贝」而失效。
        # mem 是例外：mem_chain.py 故意把 Chain 子类化，把成功步骤的默认级别压到 debug，
        # 所以它必须「是子类、但不是同一个对象」——见 test_memory_layer_keeps_debug_level。
        for name, module in self.modules[1:-1]:
            self.assertIs(module.Chain, self.terminal.Chain, name)

    def test_memory_layer_keeps_debug_level(self):
        self.assertTrue(issubclass(self.mem.Chain, self.terminal.Chain))
        self.assertIsNot(self.mem.Chain, self.terminal.Chain)
        log = FakeLog()
        self.mem.Chain("mem.test", logger=log).step("read")
        self.assertEqual([level for level, _ in log.lines], ["debug"])

    def test_chain_behaviour_unchanged(self):
        log = FakeLog()
        chain = self.finance.Chain("medical.treat", event_id="abc123", logger=log)
        chain.step("quote", cost=200, plan="门诊")
        chain.step("pay", ok=False, detail="余额不足", balance=10)
        chain.done(executed=False)
        self.assertEqual(chain.trace, "abc123")
        self.assertEqual([item["stage"] for item in chain.steps], ["quote", "pay", "done"])
        self.assertFalse(chain.ok)
        self.assertIn("quote", chain.summary())
        self.assertIn("余额不足", chain.summary())
        self.assertEqual([level for level, _ in log.lines], ["info", "warning", "info"])
        self.assertIn("[chain] abc123 quote", log.lines[0][1])
        self.assertIn("cost=200", log.lines[0][1])
        self.assertIn(" FAIL:", log.lines[1][1])

    def test_class_reports_version(self):
        self.assertGreaterEqual(getattr(self.terminal.Chain.__module__ and
                                        sys.modules[self.terminal.Chain.__module__],
                                        "SHIM_VERSION", 0), 1)


class FallbackTest(unittest.TestCase):
    """终端插件缺失 / 公共实现过旧 / 缺接口：都要能降级，不能把插件带崩。"""

    def setUp(self):
        self.root = tempfile.mkdtemp(prefix="amo-shim-")
        self.addCleanup(shutil.rmtree, self.root, True)
        os.makedirs(os.path.join(self.root, "DeepSeek_Harness_Amo_Image"))
        # 入口模板从还在用 chain 的插件里拷（Image 自己已经没有 chain.py）
        shutil.copy2(os.path.join(PLUGINS, "amo_finance", "chain.py"),
                     os.path.join(self.root, "DeepSeek_Harness_Amo_Image", "chain.py"))

    def _write_shared(self, body):
        folder = os.path.join(self.root, TERMINAL, "amo_shared")
        os.makedirs(folder)
        path = os.path.join(folder, "chain.py")
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(body)
        return path

    def _load_image(self):
        return load(os.path.join(self.root, "DeepSeek_Harness_Amo_Image", "chain.py"))

    def test_missing_terminal_falls_back(self):
        module = self._load_image()
        self.assertEqual(module.SHIM_SOURCE, "fallback")
        log = FakeLog()
        chain = module.Chain("x", logger=log).step("a", cost=1)
        self.assertEqual(chain.steps[0]["stage"], "a")
        self.assertEqual(chain.name, "x")
        self.assertEqual(chain.summary(), "a")
        self.assertEqual(log.lines, [])  # 降级实现不写链日志，但不报错

    def test_old_version_falls_back(self):
        self._write_shared("SHIM_VERSION = 0\nclass Chain:\n    pass\n")
        self.assertEqual(self._load_image().SHIM_SOURCE, "fallback")

    def test_missing_interface_falls_back(self):
        self._write_shared('SHIM_VERSION = 1\n"""没有 Chain"""\n')
        self.assertEqual(self._load_image().SHIM_SOURCE, "fallback")

    def test_broken_shared_falls_back(self):
        self._write_shared("SHIM_VERSION = 1\nraise RuntimeError('boom')\n")
        self.assertEqual(self._load_image().SHIM_SOURCE, "fallback")


class FakeConfig(dict):
    """模拟 AstrBot 的配置对象：dict + config_path。"""

    def __init__(self, path, **values):
        super().__init__(**values)
        self.config_path = path


class ConfigWatchTest(unittest.TestCase):
    """config_watch 的入口：同一份实现，行为照旧（mtime 变了才并进来）。"""

    def _module(self, plugin, sub=""):
        return load(entry_path(plugin, sub, "config_watch.py"))

    def test_all_use_shared_implementation(self):
        modules = [self._module(plugin, sub) for plugin, sub in CONFIG_WATCH_ENTRIES]
        for module in modules:
            self.assertEqual(module.SHIM_SOURCE, "shared")
        for module in modules[1:]:
            self.assertIs(module.reload_if_changed, modules[0].reload_if_changed)

    def test_reload_merges_new_values_once(self):
        module = self._module("amo_finance")
        folder = tempfile.mkdtemp(prefix="amo-cfg-")
        self.addCleanup(shutil.rmtree, folder, True)
        path = os.path.join(folder, "x_config.json")
        with io.open(path, "w", encoding="utf-8") as handle:
            handle.write(u'{"a": 1, "b": "x"}')
        config = FakeConfig(path, a=0, b="")
        module.reset()
        self.assertTrue(module.reload_if_changed(config))
        self.assertEqual(config["a"], 1)
        self.assertEqual(config["b"], "x")
        # mtime 没变：第二次不再并、也不重复报「已更新」
        self.assertFalse(module.reload_if_changed(config))

    def test_missing_config_path_is_noop(self):
        module = self._module("amo_medical")
        self.assertFalse(module.reload_if_changed({}))
        self.assertFalse(module.reload_if_changed(None))


class ConfigWatchFallbackTest(unittest.TestCase):
    def test_missing_terminal_falls_back(self):
        root = tempfile.mkdtemp(prefix="amo-cfg-fb-")
        self.addCleanup(shutil.rmtree, root, True)
        plugin = os.path.join(root, "DeepSeek_Harness_Amo_Image")
        os.makedirs(plugin)
        shutil.copy2(os.path.join(PLUGINS, "amo_finance", "config_watch.py"),
                     os.path.join(plugin, "config_watch.py"))
        module = load(os.path.join(plugin, "config_watch.py"))
        self.assertEqual(module.SHIM_SOURCE, "fallback")
        self.assertFalse(module.reload_if_changed(FakeConfig("/nonexistent")))
        self.assertIsNone(module.reset())


class FakeSavedConfig(dict):
    """模拟带 save_config 的配置对象。"""

    def __init__(self, path, **values):
        super().__init__(**values)
        self.config_path = path
        self.saves = 0

    def save_config(self):
        self.saves += 1
        return True


class ConfigGuardTest(unittest.TestCase):
    """config_guard：同一份实现 + 配置自愈行为不变。"""

    PLUGINS_WITH_GUARD = tuple(plugin for plugin, _ in CONFIG_GUARD_ENTRIES)

    def _module(self, plugin):
        return load(os.path.join(PLUGINS, plugin, "config_guard.py"))

    def test_all_use_shared_implementation(self):
        modules = [self._module(p) for p in self.PLUGINS_WITH_GUARD]
        for module in modules:
            self.assertEqual(module.SHIM_SOURCE, "shared")
        for module in modules[1:]:
            self.assertIs(module.heal, modules[0].heal)
            self.assertIs(module.fallback_data_dir, modules[0].fallback_data_dir)

    def test_fallback_data_dir_matches_layout(self):
        module = self._module("amo_market")
        root = tempfile.mkdtemp(prefix="amo-guard-")
        self.addCleanup(shutil.rmtree, root, True)
        plugins_root = os.path.join(root, "plugins")
        plugin_dir = os.path.join(plugins_root, "amo_market")
        os.makedirs(plugin_dir)
        expected = os.path.join(root, "plugin_data", "amo_market")
        self.assertEqual(module.fallback_data_dir(plugin_dir, "amo_market"),
                         expected)

    def test_heal_restores_from_snapshot(self):
        module = self._module("amo_finance")
        root = tempfile.mkdtemp(prefix="amo-heal-")
        self.addCleanup(shutil.rmtree, root, True)
        plugin_dir = os.path.join(root, "plugins", "X")
        data_dir = os.path.join(root, "plugin_data", "X")
        config_dir = os.path.join(root, "config")
        for folder in (plugin_dir, data_dir, config_dir):
            os.makedirs(folder)
        with io.open(os.path.join(plugin_dir, "_conf_schema.json"), "w", encoding="utf-8") as fh:
            fh.write(u'{"greeting": {}, "api_key": {}}')
        cfg_path = os.path.join(config_dir, "X_config.json")
        with io.open(cfg_path, "w", encoding="utf-8") as fh:
            fh.write(u'{"greeting": "hi", "api_key": "k1"}')

        first = FakeSavedConfig(cfg_path, greeting="hi", api_key="k1")
        report = module.heal(first, plugin_name="X", plugin_dir=plugin_dir, data_dir=data_dir)
        self.assertTrue(report["snapshot_written"])

        second = FakeSavedConfig(cfg_path, greeting="", api_key="")
        report2 = module.heal(second, plugin_name="X", plugin_dir=plugin_dir, data_dir=data_dir)
        self.assertEqual(second["api_key"], "k1")
        self.assertIn("api_key", report2["from_snapshot"])
        self.assertEqual(second.saves, 1)

    def test_bare_dict_config_is_noop(self):
        module = self._module("amo_medical")
        report = module.heal({"a": ""}, plugin_name="X", plugin_dir="/tmp", data_dir="/tmp")
        self.assertEqual(report["restored"], [])
        self.assertFalse(report["snapshot_written"])


class ConfigGuardFallbackTest(unittest.TestCase):
    def test_missing_terminal_falls_back(self):
        root = tempfile.mkdtemp(prefix="amo-guard-fb-")
        self.addCleanup(shutil.rmtree, root, True)
        plugin = os.path.join(root, "amo_finance")
        os.makedirs(plugin)
        shutil.copy2(os.path.join(PLUGINS, "amo_finance", "config_guard.py"),
                     os.path.join(plugin, "config_guard.py"))
        module = load(os.path.join(plugin, "config_guard.py"))
        self.assertEqual(module.SHIM_SOURCE, "fallback")
        report = module.heal({}, plugin_name="X", plugin_dir="/tmp", data_dir="/tmp")
        self.assertEqual(report["restored"], [])
        # 降级时仍然算得出数据目录，插件不会因为没有公共实现而拿错路径
        self.assertTrue(module.fallback_data_dir("/a/plugins/X", "X").endswith("plugin_data/X"))
        # 认不出实现时按敏感处理，宁可不回填
        self.assertTrue(module.is_sensitive_key("api_key"))


class LinkTest(unittest.TestCase):
    """link：同一份实现 + 面板字段不变（终端不在时如实说没连上）。"""

    PANEL_KEYS = ("terminal_connected", "terminal_name", "terminal_version",
                  "data_connected", "bot_id", "last_heartbeat", "error")

    def _module(self, plugin, sub=""):
        return load(entry_path(plugin, sub, "link.py"))

    def test_all_use_shared_implementation(self):
        modules = [self._module(plugin, sub) for plugin, sub in LINK_ENTRIES]
        for module in modules:
            self.assertEqual(module.SHIM_SOURCE, "shared")
        for module in modules[1:]:
            self.assertIs(module.probe, modules[0].probe)
            self.assertIs(module._find, modules[0]._find)

    def test_probe_without_context_reports_disconnected(self):
        module = self._module("amo_market")

        class Bare:
            pass

        payload = module.probe(Bare())
        for key in self.PANEL_KEYS:
            self.assertIn(key, payload)
        self.assertFalse(payload["terminal_connected"])
        self.assertFalse(payload["data_connected"])
        self.assertTrue(payload["error"])
        self.assertIn("终端", module.summary(payload))

    def test_helpers_degrade_quietly(self):
        module = self._module("amo_medical")
        self.assertIsNone(module._find(None, ("x",), ("y",)))
        self.assertEqual(module.version_of(None), "")
        self.assertEqual(module.bot_id_of(None, None), module.DEFAULT_BOT_ID)

    def test_market_import_style_still_works(self):
        """Market 是 `from .link import _find, TERMINAL_NAMES, TERMINAL_MARKERS`。"""
        module = self._module("amo_market")
        for name in ("_find", "TERMINAL_NAMES", "TERMINAL_MARKERS", "probe", "summary"):
            self.assertTrue(hasattr(module, name), name)
            self.assertIn(name, module.__all__)


class KnowledgeLinkTest(unittest.TestCase):
    """五个插件的知识库 shim 必须共享同一客户端，并尊重模块开关/独立凭据。"""

    KNOWLEDGE_ENTRIES = (
        (TERMINAL, ""),
        ("amo_finance", ""),
        ("amo_market", ""),
        ("amo_medical", ""),
        ("amo_relationship", ""),
    )

    def _module(self, plugin, sub=""):
        return load(entry_path(plugin, sub, "knowledge_link.py"))

    def test_all_modules_share_one_implementation(self):
        modules = [self._module(plugin, sub) for plugin, sub in self.KNOWLEDGE_ENTRIES]
        for module in modules:
            self.assertEqual(module.SHIM_SOURCE, "shared")
        for module in modules[1:]:
            self.assertIs(module.KnowledgeLink, modules[0].KnowledgeLink)
            self.assertIs(module.get_link, modules[0].get_link)

    def test_enable_flag_is_respected_for_dict_config(self):
        module = self._module("amo_finance")

        class Plugin:
            def __init__(self, enabled):
                self.config = {"enable_knowledge_module": enabled}

        self.assertFalse(module.get_link(Plugin(False), module="finance").enabled())
        self.assertTrue(module.get_link(Plugin(True), module="finance").enabled())
        self.assertTrue(module.get_link(object(), module="finance").enabled())

    def test_module_token_and_owner_are_isolated(self):
        module = self._module("amo_medical")
        keys = (
            "AMO_DATA_API_URL", "AMO_DATA_API_TOKEN_MEDICAL",
            "AMO_DATA_API_TOKEN", "AMO_DATA_OWNER_ENTITY_ID_MEDICAL",
            "AMO_DATA_OWNER_ENTITY_ID",
        )
        previous = {key: os.environ.get(key) for key in keys}
        try:
            os.environ["AMO_DATA_API_URL"] = "https://data.example.test"
            os.environ["AMO_DATA_API_TOKEN_MEDICAL"] = "medical-token"
            os.environ["AMO_DATA_API_TOKEN"] = "shared-token"
            os.environ["AMO_DATA_OWNER_ENTITY_ID_MEDICAL"] = "medical-owner"
            os.environ["AMO_DATA_OWNER_ENTITY_ID"] = "shared-owner"
            link = module.get_link(None, module="medical")
            base, token, owner, _timeout = link._config()
            self.assertEqual(base, "https://data.example.test")
            self.assertEqual(token, "medical-token")
            self.assertEqual(owner, "medical-owner")
        finally:
            for key, value in previous.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


class LinkFallbackTest(unittest.TestCase):
    def test_missing_terminal_falls_back(self):
        root = tempfile.mkdtemp(prefix="amo-link-fb-")
        self.addCleanup(shutil.rmtree, root, True)
        plugin = os.path.join(root, "DeepSeek_Harness_Amo_Image")
        os.makedirs(plugin)
        shutil.copy2(os.path.join(PLUGINS, "amo_market", "link.py"),
                     os.path.join(plugin, "link.py"))
        module = load(os.path.join(plugin, "link.py"))
        self.assertEqual(module.SHIM_SOURCE, "fallback")
        payload = module.probe(object())
        self.assertFalse(payload["terminal_connected"])
        self.assertIn("公共实现不可用", payload["error"])
        self.assertIsNone(module._find(None, (), ()))
        self.assertEqual(module.bot_id_of(None, None), "陪伴")
        self.assertIn("终端未连接", module.summary(payload))


if __name__ == "__main__":
    unittest.main(verbosity=2)
