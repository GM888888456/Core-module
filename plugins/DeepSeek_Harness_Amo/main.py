# -*- coding: utf-8 -*-
"""智慧幻方 · 统一模块（Amo Unified）2.0.0

把原来五个插件融合成一个大模块：

    amo_terminal      ← DeepSeek_Harness_Amo_Terminal（智慧幻方：终端）
    amo_relationship  ← DeepSeek_Harness_Amo_Image    （智慧幻方：关系）
    amo_market        ← DeepSeek_Harness_Amo_Market   （智慧幻方：公司）
    amo_medical       ← DeepSeek_Harness_Amo_Medical  （智慧幻方：医疗）
    amo_finance       ← DeepSeek_Harness_Amo_Finance  （智慧幻方：银行）

加载器只认识本目录的 main.py；各子系统的插件类、事件处理器、LLM 工具由这里
统一实例化并绑定，保持原插件名注册（get_registered_star 跨插件引用照常工作），
配置仍读 config/<原插件名>_config.json，数据目录不变。子系统在插件面板里不再
单列（reserved 标记隐藏），只展示「智慧幻方」一个入口。
"""
from __future__ import annotations

import functools
import importlib
import json
import os

from astrbot.api import logger
from astrbot.api.star import Context, Star

_BASE = os.path.dirname(os.path.abspath(__file__))
_PKG = __package__ or "data.plugins.DeepSeek_Harness_Amo"

# (子包目录, 原注册插件名, 主类属性名, 原配置文件名)
# 顺序沿用原加载顺序（按目录名字母序）：金融 → 关系 → 公司 → 医疗 → 终端
_SUBSYSTEMS = (
    ("amo_finance", "DeepSeek_Harness_Amo_Finance", "AmoFinancePlugin",
     "DeepSeek_Harness_Amo_Finance_config.json"),
    ("amo_relationship", "DeepSeek_Harness_Amo_Relationship", "AmoRelationshipPlugin",
     "DeepSeek_Harness_Amo_Image_config.json"),
    ("amo_market", "DeepSeek_Harness_Amo_Market", "AmoMarketPlugin",
     "DeepSeek_Harness_Amo_Market_config.json"),
    ("amo_medical", "DeepSeek_Harness_Amo_Medical", "AmoMedicalPlugin",
     "DeepSeek_Harness_Amo_Medical_config.json"),
    ("amo_terminal", "DeepSeek_Harness_Amo_Terminal", "HumanCorePlugin",
     "DeepSeek_Harness_Amo_Terminal_config.json"),
)

_AUTHOR = "墨辞烟"


class AmoUnifiedPlugin(Star):
    """智慧幻方统一入口：负责五个子系统的装载、绑定与生命周期。"""

    def __init__(self, context: Context, config=None) -> None:
        super().__init__(context, config)
        self._instances: list = []
        self._mod_to_inst: dict = {}

    # ------------------------------------------------------------------
    # 装载
    # ------------------------------------------------------------------
    async def initialize(self) -> None:
        from astrbot.core.config.astrbot_config import AstrBotConfig
        from astrbot.core.star.star import StarMetadata, star_map, star_registry
        from astrbot.core.star.star_handler import star_handlers_registry
        from astrbot.core.utils.astrbot_path import get_astrbot_data_path
        from astrbot.core.utils.plugin_scope import plugin_scope

        try:
            cfg_dir = os.path.join(get_astrbot_data_path(), "config")
        except Exception:
            cfg_dir = os.path.join(os.getcwd(), "data", "config")

        for sub, plugin_name, cls_attr, cfg_file in _SUBSYSTEMS:
            # 1) 导入子系统模块
            try:
                mod = importlib.import_module("%s.%s.main" % (_PKG, sub))
                cls = getattr(mod, cls_attr)
            except Exception:
                logger.exception("[amo-unified] 子系统导入失败：%s（%s）", plugin_name, sub)
                continue

            # 2) 配置：仍指向原插件的配置文件与 schema
            sub_config = None
            try:
                schema_path = os.path.join(_BASE, sub, "_conf_schema.json")
                schema = {}
                if os.path.isfile(schema_path):
                    with open(schema_path, encoding="utf-8") as f:
                        schema = json.load(f)
                sub_config = AstrBotConfig(
                    config_path=os.path.join(cfg_dir, cfg_file), schema=schema)
            except Exception:
                logger.exception("[amo-unified] 子系统配置加载失败：%s", plugin_name)

            # 3) 元数据登记（沿用原插件名，跨插件引用靠它）
            meta = star_map.get(cls.__module__)
            if meta is None:
                meta = StarMetadata(star_cls_type=cls, module_path=cls.__module__)
                star_map[cls.__module__] = meta
                star_registry.append(meta)
            meta.name = plugin_name
            meta.author = _AUTHOR
            meta.desc = getattr(mod, "PLUGIN_DESC", None) or meta.desc
            meta.version = getattr(mod, "PLUGIN_VERSION", None) or meta.version
            meta.star_cls_type = cls
            meta.module = mod
            meta.module_path = cls.__module__
            meta.root_dir_name = sub
            meta.activated = True
            # 面板里不单独显示子系统，只留「智慧幻方」一个入口
            meta.reserved = True

            # 4) 实例化（复刻加载器行为：类级 name/author/plugin_id + plugin_scope）
            plugin_id = "%s/%s" % (_AUTHOR, plugin_name)
            setattr(cls, "name", plugin_name)
            setattr(cls, "author", _AUTHOR)
            setattr(cls, "plugin_id", plugin_id)
            try:
                with plugin_scope(plugin_id):
                    if sub_config is not None:
                        try:
                            inst = cls(context=self.context, config=sub_config)
                        except TypeError:
                            inst = cls(context=self.context)
                    else:
                        inst = cls(context=self.context)
            except Exception:
                logger.exception("[amo-unified] 子系统实例化失败：%s", plugin_name)
                continue
            try:
                inst.name = plugin_name
                inst.author = _AUTHOR
                inst.plugin_id = plugin_id
            except Exception:
                pass
            meta.star_cls = inst
            meta.config = sub_config
            self._instances.append(inst)
            self._mod_to_inst[cls.__module__] = inst
            logger.info("[amo-unified] 子系统已装载：%s（%s）", plugin_name, sub)

        # 5) 事件处理器绑定：加载器只会绑定本模块（main）的处理器，
        #    子系统模块里的 @filter.* 处理器要在这里绑到各自实例。
        bound = 0
        for h in list(star_handlers_registry):
            mp = h.handler_module_path
            inst = self._mod_to_inst.get(mp)
            if inst is None or mp == __name__:
                continue
            cur = h.handler
            if (isinstance(cur, functools.partial) and cur.args
                    and cur.args[0] is inst):
                continue  # 已绑定（热重载残留）
            raw = cur.func if isinstance(cur, functools.partial) else cur
            h.handler = functools.partial(raw, inst)
            bound += 1
        logger.info("[amo-unified] 事件处理器绑定：%d 个", bound)

        # 6) LLM 工具绑定 + 激活
        try:
            from astrbot.core.provider.register import llm_tools
            tools = 0
            for ft in llm_tools.func_list:
                mp = (getattr(ft, "handler_module_path", None)
                      or getattr(getattr(ft, "handler", None), "__module__", None))
                inst = self._mod_to_inst.get(mp)
                if inst is None:
                    continue
                cur = ft.handler
                if not (isinstance(cur, functools.partial) and cur.args
                        and cur.args[0] is inst):
                    raw = cur.func if isinstance(cur, functools.partial) else cur
                    ft.handler = functools.partial(raw, inst)
                ft.active = True
                tools += 1
            logger.info("[amo-unified] LLM 工具绑定并激活：%d 个", tools)
        except Exception:
            logger.exception("[amo-unified] LLM 工具绑定失败")

        # 7) 逐个初始化子系统（一个失败不影响其它）
        for sub, plugin_name, _cls_attr, _cfg in _SUBSYSTEMS:
            inst = None
            for m, i in self._mod_to_inst.items():
                if getattr(i, "__class__", None) and m.endswith("." + sub + ".main"):
                    inst = i
                    break
            if inst is None:
                continue
            try:
                await inst.initialize()
                logger.info("[amo-unified] 子系统初始化完成：%s", plugin_name)
            except Exception:
                logger.exception("[amo-unified] 子系统初始化失败：%s", plugin_name)

        logger.info("[amo-unified] 智慧幻方统一模块就绪：%d/5 子系统",
                    len(self._instances))

    # ------------------------------------------------------------------
    # 卸载
    # ------------------------------------------------------------------
    async def terminate(self) -> None:
        from astrbot.core.star.star import star_map
        from astrbot.core.star.star_handler import star_handlers_registry

        for inst in self._instances:
            try:
                await inst.terminate()
            except Exception:
                logger.exception("[amo-unified] 子系统 terminate 失败：%s",
                                 getattr(inst, "name", inst))
        # 让子系统的事件处理器立即停发（禁用/重载场景）
        inst_modules = set(self._mod_to_inst.keys())
        for h in list(star_handlers_registry):
            if h.handler_module_path in inst_modules:
                meta = star_map.get(h.handler_module_path)
                if meta is not None:
                    meta.activated = False
        # LLM 工具同步停用
        try:
            from astrbot.core.provider.register import llm_tools
            for ft in llm_tools.func_list:
                mp = (getattr(ft, "handler_module_path", None)
                      or getattr(getattr(ft, "handler", None), "__module__", None))
                if mp in inst_modules:
                    ft.active = False
        except Exception:
            pass
        self._instances = []
        self._mod_to_inst = {}
        logger.info("[amo-unified] 智慧幻方统一模块已卸载")