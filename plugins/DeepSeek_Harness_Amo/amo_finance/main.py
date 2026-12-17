# -*- coding: utf-8 -*-
"""智慧幻方：银行（Astrbot_Amo_Finance）。

给「智慧幻方：终端」做账本。它只做三件事：

1. **记账**：每一笔收入支出都留一条流水，余额永远等于流水之和；
2. **算钱**：个税、五险一金、月结、固定支出（房租物业水电车险）；
3. **被调用**：终端通过 `charge()` / `income()` 调它，不自己做账。

它**不做**：不调模型、不发消息、不判断剧情。所有「该不该花」的判断在终端那边，
这里只回答「钱够不够」和「扣完还剩多少」。
"""

from __future__ import annotations

import asyncio
import json
import random
import os
import time
from datetime import date, datetime
from typing import Any

from astrbot.api import logger

try:
    from . import config_watch as _config_watch
except ImportError:
    import config_watch as _config_watch  # type: ignore

try:
    from .chain import Chain
except ImportError:
    from chain import Chain  # type: ignore
from astrbot.api.event import AstrMessageEvent, filter
from astrbot.api.star import Context, Star

try:
    from astrbot.api.web import error_response, json_response, request as web_request
except Exception:  # pragma: no cover
    error_response = json_response = web_request = None

try:
    from .ledger import (
        Ledger,
        average_salary,
        anxiety_from,
        city_level,
        monthly_fixed,
        run_fixed_expense,
        plan_assets,
        payroll,
        DEFAULT_PRICES,
    )
except Exception:  # pragma: no cover - 以脚本方式加载时
    from ledger import (  # type: ignore
        Ledger,
        average_salary,
        anxiety_from,
        city_level,
        monthly_fixed,
        run_fixed_expense,
        plan_assets,
        payroll,
        DEFAULT_PRICES,
    )

try:
    from .link import probe as _link_probe
except Exception:  # pragma: no cover
    from link import probe as _link_probe  # type: ignore

try:
    from . import market as market_mod
    from . import portfolio as pf
    from . import futures as fut
except Exception:  # pragma: no cover - 直接以脚本方式加载时
    import market as market_mod  # type: ignore
    import portfolio as pf  # type: ignore
    import futures as fut  # type: ignore

try:
    from . import money as _money
except ImportError:  # 直接按文件加载时
    import money as _money  # type: ignore

try:
    from . import idempotency as _idem
except ImportError:  # 直接按文件加载时
    import idempotency as _idem  # type: ignore

try:  # 吃饭相关的表和纯函数都在 ledger 里
    from . import ledger as _ledger_mod
except ImportError:  # 直接按文件加载时
    import ledger as _ledger_mod  # type: ignore

PLUGIN_NAME = "DeepSeek_Harness_Amo_Finance"
PLUGIN_VERSION = "1.0.0"
DISPLAY_NAME = "DeepSeek Harness Amo Finance"

try:  # 版本号以 metadata.yaml 为准
    import yaml as _meta_yaml

    with open(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "metadata.yaml"),
        encoding="utf-8",
    ) as _fh:
        _meta = _meta_yaml.safe_load(_fh) or {}
    if _meta.get("version"):
        PLUGIN_VERSION = str(_meta["version"])
except Exception:
    pass

FOOTER_GROUP = "100000006"
HISTORY_LIMIT = 300


def _now() -> float:
    return time.time()


def _today() -> str:
    return date.today().isoformat()


def _month() -> str:
    return datetime.now().strftime("%Y-%m")


class AmoFinancePlugin(Star):
    def __init__(self, context: Context, config: Any = None) -> None:
        super().__init__(context)
        self.context = context
        self.config = config or {}

        # 配置自愈：升级/重装/改目录名之后，把空掉的 key 从快照补回来。
        # 快照在 plugin_data/<插件名>/config_snapshot.json（0600），升级不覆盖、
        # schema 重写也删不到它。
        try:
            from .config_guard import heal as _cfg_heal, fallback_data_dir as _cfg_data_dir
        except ImportError:
            try:
                from config_guard import heal as _cfg_heal, fallback_data_dir as _cfg_data_dir
            except Exception:
                _cfg_heal = None
        if _cfg_heal is not None:
            try:
                _guard_dir = os.path.dirname(os.path.abspath(__file__))
                _healed = _cfg_heal(self.config, plugin_name=PLUGIN_NAME,
                                    plugin_dir=_guard_dir,
                                    data_dir=_cfg_data_dir(_guard_dir, PLUGIN_NAME),
                                    logger=logger)
                if _healed.get("restored"):
                    logger.info("[config] 本次启动补回 %d 项配置（%s）"
                                % (len(_healed["restored"]), ", ".join(_healed["restored"])))
            except Exception as exc:
                logger.debug("[config] 配置自愈失败: %s" % exc)
        self._started_at = _now()
        self._ledger = Ledger()
        # 月结 / 固定支出的「上次执行」标记，防止重启重复扣
        self._state: dict[str, Any] = {}
        self._history: list[dict[str, Any]] = []
        self._rng = random.Random()
        self._load()
        self.ensure_tick_task()
        self._register_web_apis()
        # 市场已经是金融的一部分：开机就把内嵌实例起起来，/market/* 路由随之注册，
        # 不然第一次访问会先 404（惰性创建之前没有路由）。
        # 世态（市场）与医院已拆回独立插件：金融只留账本 / 资产 / 股票。
        logger.info(
            "[amo_fin] %s %s 已加载：余额 %.2f，流水 %d 条"
            % (DISPLAY_NAME, PLUGIN_VERSION, self._ledger.balance, len(self._history))
        )

    # ---------- Module-database 长期记忆接口 ----------

    def _knowledge_memory_link(self):
        """获取本模块独立命名空间的记忆客户端；连接失败不影响业务模块启动。"""
        link = getattr(self, "_amo_knowledge_memory_link", None)
        if link is not None:
            return link
        try:
            from .knowledge_link import get_link
        except Exception:
            try:
                from knowledge_link import get_link
            except Exception as exc:
                logger.warning("[amo_finance] 记忆客户端不可用: %s", exc)
                return None
        try:
            link = get_link(self, module="finance", logger=logger)
            self._amo_knowledge_memory_link = link
            return link
        except Exception as exc:
            logger.warning("[amo_finance] 记忆客户端初始化失败: %s", exc)
            return None

    def memory_search(self, query: str, limit: int = 5, budget_chars: int = 1200) -> dict:
        """从 Module-database 读取本模块可见的长期记忆。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "items": [], "text": "", "reason": "memory_client_unavailable"}
        return link.search(query, limit=limit, budget_chars=budget_chars)

    def memory_remember(self, content: str, kind: str = "MODULE_RESULT",
                        origin_id: str = "", metadata: dict | None = None) -> dict:
        """将本模块产生的可长期复用信息写入 module.finance 域。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "reason": "memory_client_unavailable"}
        return link.remember(
            content, kind=kind, origin_id=origin_id, metadata=metadata or {},
        )

    def memory_status(self) -> dict:
        """返回真实远端状态；不会把本地缓存误报成数据库已连接。"""
        link = self._knowledge_memory_link()
        if link is None:
            return {"ok": False, "available": False, "reason": "memory_client_unavailable"}
        return {
            "ok": True,
            "available": bool(link.available()),
            "module": "finance",
            "configuration": link.configuration_status(),
            "stats": link.stats(),
        }

    # ------------------------------------------------------------------
    # 配置
    # ------------------------------------------------------------------

    def _cfg(self, key: str, default: Any = None) -> Any:
        try:
            value = self.config.get(key, default)
        except Exception:
            return default
        return default if value is None else value

    def _bool(self, key: str, default: bool) -> bool:
        value = self._cfg(key, default)
        if isinstance(value, bool):
            return value
        return str(value).strip().lower() in ("1", "true", "yes", "on")

    def _int(self, key: str, default: int) -> int:
        try:
            return int(float(self._cfg(key, default)))
        except Exception:
            return default

    def _float(self, key: str, default: float) -> float:
        try:
            return float(self._cfg(key, default))
        except Exception:
            return default

    def _str(self, key: str, default: str = "") -> str:
        value = self._cfg(key, default)
        return default if value is None else str(value)

    # ------------------------------------------------------------------
    # 「FX 战士」：她自己的激进交易设定
    # ------------------------------------------------------------------

    def _aggressive(self) -> bool:
        return self._bool("invest_aggressive", True)

    def _leverage(self) -> int:
        """杠杆倍数：1–50。她自己调过就用她的，否则用配置。"""
        value = self._state.get("leverage_override")
        if value is None:
            value = self._cfg("invest_leverage", 10)
        try:
            value = int(float(value or 3))
        except Exception:
            value = 3
        return max(1, min(50, value))

    def set_leverage(self, times: int) -> dict[str, Any]:
        """她自己决定开多大杠杆（1–50）。"""
        try:
            value = max(1, min(50, int(float(times or 0))))
        except Exception:
            return {"ok": False, "reason": "倍数不对"}
        self._state["leverage_override"] = value
        self._save()
        logger.info("[amo_fin] 她把杠杆调成 %d 倍" % value)
        return {"ok": True, "leverage": value}

    def _anytime(self) -> bool:
        """非交易时段也允许下单（用最新价/收盘价成交）。"""
        return self._bool("invest_anytime", True)

    def _futures_enabled(self) -> bool:
        return self._bool("futures_enable", True)

    def _board(self):
        board = getattr(self, "_quote_board", None)
        needs_rebuild = board is None
        if board is not None and hasattr(board, "allow_closed"):
            needs_rebuild = (
                getattr(board, "allow_closed", None) != self._anytime()
                or getattr(board, "prefer", "") != str(self._cfg("quote_source", "ths")))
        if needs_rebuild:
            board = market_mod.QuoteBoard(
                ttl=float(self._int("invest_quote_ttl", 60)),
                cache_path=os.path.join(self._data_dir(), "quotes.json"),
                prefer=str(self._cfg("quote_source", "ths") or "ths"),
                allow_closed=self._anytime())
            self._quote_board = board
        return board

    def _max_weight(self) -> float:
        # 激进模式：单只能占到「杠杆倍数」那么多（1x 就是 100%，500x 就是 500 倍）
        if self._aggressive():
            return float(self._leverage())
        default = pf.MAX_WEIGHT
        try:
            value = float(self._cfg("invest_max_weight", default) or default)
        except Exception:
            value = default
        return max(0.10, min(0.95, value))

    def _max_positions(self) -> int:
        if self._aggressive():
            return 10  # 老配置里的 6 不再生效
        default = pf.MAX_POSITIONS
        try:
            value = int(float(self._cfg("invest_max_positions", default) or default))
        except Exception:
            value = default
        return max(1, min(20, value))

    def _apply_market_prices(self) -> None:
        """把市场插件的当天菜价同步给计价模块（10 分钟一次，拿不到就保持上次）。"""
        now = time.time()
        if now - float(getattr(self, "_market_price_ts", 0) or 0) < 600:
            return
        prices = {}
        try:
            for meta in self.context.get_all_stars():
                text = (str(getattr(meta, "name", "") or "") + " "
                        + str(getattr(meta, "module_path", "") or ""))
                if "Marketplace" not in text and "市场" not in text:
                    continue
                inst = None
                for attr in ("star_cls", "star", "instance"):
                    obj = getattr(meta, attr, None)
                    if obj is None:
                        continue
                    inst = obj() if isinstance(obj, type) else obj
                    break
                items = getattr(inst, "items", None) if inst is not None else None
                takeout = {}
                if callable(items):
                    for row in items("groceries") or []:
                        name = str(row.get("name") or "")
                        price = float(row.get("price") or 0)
                        if name and price > 0:
                            prices[name] = price
                    for row in items("takeout") or []:
                        name = str(row.get("name") or "")
                        price = float(row.get("price") or 0)
                        if name and price > 0:
                            takeout[name] = price
                    _ledger_mod.set_market_takeout(takeout)
                    break
        except Exception as exc:
            logger.debug("[amo_fin] 同步市场价失败: %s" % exc)
            return
        if prices:
            self._market_price_ts = now
            try:
                _ledger_mod.set_market_prices(prices)
                logger.debug("[amo_fin] 已同步市场菜价 %d 种" % len(prices))
            except Exception as exc:
                logger.debug("[amo_fin] 写入市场价失败: %s" % exc)

    def _prices(self) -> dict[str, float]:
        """物价表：配置里写成 JSON 字符串，解析失败就用内置价格。"""
        raw = self._cfg("prices", "")
        merged = dict(DEFAULT_PRICES)
        data = None
        if isinstance(raw, dict):
            data = raw
        elif isinstance(raw, str) and raw.strip():
            try:
                data = json.loads(raw)
            except Exception:
                data = None
        if isinstance(data, dict):
            for key, value in data.items():
                try:
                    merged[str(key)] = float(value)
                except Exception:
                    continue
        return merged

    def set_persona_city(self, city: str) -> dict:
        """终端从人格读到的城市：写进状态，房车/房租按它重算。"""
        city = str(city or "").strip()
        if not city:
            return {"ok": False, "reason": "空城市"}
        changed = str(self._state.get("persona_city") or "") != city
        self._state["persona_city"] = city
        if changed:
            try:
                plan_assets(self._ledger, city, self._salary_net(),
                            persona_car=str(self._state.get("persona_car") or ""),
                            persona_house=str(self._state.get("persona_house") or ""))
                self._save()
            except Exception as exc:
                logger.debug("[amo_fin] 按城市重算房车失败: %s" % exc)
        return {"ok": True, "changed": changed, "city": city}

    def _city(self) -> str:
        """城市：终端推来的人格城市优先，其次天气，最后默认。"""
        persona_city = str(self._state.get("persona_city") or "").strip()
        if persona_city:
            return persona_city
        value = self._str("city").strip()
        if value:
            return value
        try:
            companion = self._companion()
            if companion is not None:
                weather = getattr(getattr(companion, "state", None), "weather", None) or {}
                city = str((weather or {}).get("city") or "").strip()
                if city:
                    return city
        except Exception:
            pass
        return ""

    # ------------------------------------------------------------------
    # 持久化
    # ------------------------------------------------------------------

    def _data_dir(self) -> str:
        base = ""
        for getter in ("get_plugin_data_dir", "plugin_data_dir"):
            try:
                value = getattr(self.context, getter, None)
                value = value() if callable(value) else value
                value = str(value or "").strip()
                if value:
                    base = value
                    break
            except Exception:
                continue
        if not base:
            # amo-merge patch：不再依赖 cwd，用 AstrBot 数据路径 API。
            try:
                from astrbot.core.utils.astrbot_path import get_astrbot_data_path
                base = os.path.join(get_astrbot_data_path(), "plugin_data")
            except Exception:
                base = os.path.join(os.getcwd(), "data", "plugin_data")
        path = os.path.join(base, PLUGIN_NAME)
        try:
            os.makedirs(path, exist_ok=True)
        except Exception:
            pass
        return path

    def _book_path(self) -> str:
        return os.path.join(self._data_dir(), "book.json")

    def _load(self) -> None:
        try:
            with open(self._book_path(), encoding="utf-8") as fh:
                data = json.load(fh)
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        led = data.get("ledger") or {}
        self._ledger = Ledger(
            balance=float(led.get("balance") or 0.0),
            savings=float(led.get("savings") or 0.0),
            own_house=bool(led.get("own_house")),
            own_car=bool(led.get("own_car")),
            mortgage=float(led.get("mortgage") or 0.0),
            car_loan=float(led.get("car_loan") or 0.0),
            medical_account=float(led.get("medical_account") or 0.0),
            owed_to_user=float(led.get("owed_to_user") or 0.0),
            month_spent=float(led.get("month_spent") or 0.0),
            month_income=float(led.get("month_income") or 0.0),
            house_kind=str(led.get("house_kind") or ""),
            house_desc=str(led.get("house_desc") or ""),
            house_rent=float(led.get("house_rent") or 0.0),
            car_kind=str(led.get("car_kind") or ""),
            car_desc=str(led.get("car_desc") or ""),
            car_rent=float(led.get("car_rent") or 0.0),
            asset_seed=str(led.get("asset_seed") or ""),
        )
        self._state = data.get("state") if isinstance(data.get("state"), dict) else {}
        history = data.get("history")
        self._history = list(history) if isinstance(history, list) else []
        del self._history[:-HISTORY_LIMIT]
        try:
            if self._backfill_history_reasons():
                self._save()
        except Exception as exc:
            logger.debug("[amo_fin] 流水原因回填失败: %s" % exc)
        try:
            self._backfill_stock_flow()
        except Exception as exc:
            logger.debug("[amo_fin] 股票流水回填失败: %s" % exc)
        # 首次安装：按配置给一笔起点，只做一次
        if not data and not self._state.get("inited"):
            self._ledger.balance = round(self._float("initial_balance", 8000.0), 2)
            self._ledger.savings = round(self._float("initial_savings", 30000.0), 2)
            self._ledger.own_house = self._bool("own_house", False)
            self._ledger.own_car = self._bool("own_car", False)
            self._ledger.mortgage = self._float("mortgage", 0.0)
            self._ledger.car_loan = self._float("car_loan", 0.0)
            self._state["inited"] = True
            self._log({"kind": "init", "amount": self._ledger.balance,
                       "reason": "初始化", "balance": self._ledger.balance})
            self._save()
        # 房车没规划过就按工资 + 城市自动安排（老账本也会补上）
        if not str(self._ledger.house_desc or "").strip():
            try:
                plan_assets(self._ledger, self._city(), self._salary_net(),
                            persona_car=str(self._state.get("persona_car") or ""),
                            persona_house=str(self._state.get("persona_house") or ""))
                self._save()
                logger.info("[amo_fin] 房车自动安排：%s｜%s",
                            self._ledger.house_desc, self._ledger.car_desc)
            except Exception as exc:
                logger.warning("[amo_fin] 房车自动安排失败: %s" % exc)

    def _backfill_history_reasons(self) -> bool:
        """老流水里 borrow/transfer_in 没写原因：补成中文，面板不再显示英文 kind。"""
        changed = False
        for entry in self._history:
            if not isinstance(entry, dict):
                continue
            kind = str(entry.get("kind") or "")
            reason = str(entry.get("reason") or "").strip()
            if kind == "borrow" and not reason:
                channel = str(entry.get("channel") or "transfer")
                entry["reason"] = "借款：%s" % ("红包" if channel == "red" else "转账")
                changed = True
            elif kind == "transfer_in" and reason in ("", "用户转账"):
                entry["reason"] = "借款：他转给我的"
                changed = True
        return changed

    def _backfill_stock_flow(self) -> None:
        """1.9.1 之前股票买卖没写流水：把已有的补进来，只补一次。

        银行要能查到每一笔：以后每笔买卖都会实时写；历史的那几笔在这里补齐。
        """
        if self._state.get("stock_flow_backfilled"):
            return
        rows = self._state.get("invest_history") or []
        for item in rows:
            if not isinstance(item, dict):
                continue
            action = str(item.get("action") or "")
            if action not in ("buy", "sell"):
                continue
            try:
                ts = float(item.get("ts") or 0)
                amount = float(item.get("amount") or 0)
            except Exception:
                continue
            if amount <= 0:
                continue
            self._history.append({
                "kind": "stock_buy" if action == "buy" else "stock_sell",
                "amount": round(amount, 2),
                "reason": ("买入 %s %d 股" if action == "buy" else "卖出 %s %d 股")
                          % (item.get("name") or item.get("symbol"), int(item.get("qty") or 0)),
                "symbol": item.get("symbol"), "qty": item.get("qty"),
                "price": item.get("price"), "balance": None, "ts": ts,
                "time": datetime.fromtimestamp(ts).strftime("%m-%d %H:%M"),
                "backfilled": True,
            })
        self._history.sort(key=lambda row: float(row.get("ts") or 0))
        del self._history[:-HISTORY_LIMIT]
        self._state["stock_flow_backfilled"] = True
        self._save()

    def _save(self) -> None:
        payload = {
            "ledger": {
                "balance": self._ledger.balance,
                "savings": self._ledger.savings,
                "own_house": self._ledger.own_house,
                "own_car": self._ledger.own_car,
                "mortgage": self._ledger.mortgage,
                "car_loan": self._ledger.car_loan,
                "medical_account": self._ledger.medical_account,
                "owed_to_user": self._ledger.owed_to_user,
                "month_spent": self._ledger.month_spent,
                "month_income": self._ledger.month_income,
                "house_kind": self._ledger.house_kind,
                "house_desc": self._ledger.house_desc,
                "house_rent": self._ledger.house_rent,
                "car_kind": self._ledger.car_kind,
                "car_desc": self._ledger.car_desc,
                "car_rent": self._ledger.car_rent,
                "asset_seed": self._ledger.asset_seed,
            },
            "state": self._state,
            "history": self._history[-HISTORY_LIMIT:],
        }
        try:
            tmp = self._book_path() + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, ensure_ascii=False, indent=2)
            os.replace(tmp, self._book_path())
        except Exception as exc:
            logger.warning("[amo_fin] 账本写入失败: %s" % exc)

    def _log(self, entry: dict[str, Any]) -> None:
        """流水：只落盘，不打日志。正常交易不该刷屏。"""
        entry.setdefault("ts", _now())
        entry.setdefault("time", datetime.now().strftime("%m-%d %H:%M"))
        self._history.append(entry)
        del self._history[:-HISTORY_LIMIT]
        # 股票动作留一份给终端：她得知道自己为什么买/卖
        kind = str(entry.get("kind") or "")
        if kind.startswith("stock_"):
            buy = kind.endswith("buy")
            self._last_trade = {
                "action": "buy" if buy else "sell",
                "symbol": entry.get("symbol"),
                "amount": entry.get("amount"),
                "reason": entry.get("reason"),
                "ts": entry.get("ts"),
            }
            # 股票决策也进「记录」：为什么买、为什么卖
            companion = self._companion()
            record = getattr(companion, "_record", None) if companion is not None else None
            if callable(record):
                try:
                    record("stock",
                           ("买入 " if buy else "卖出 ") + str(entry.get("symbol") or ""),
                           "价格 %s × %s 股" % (entry.get("price"), entry.get("qty")),
                           "激进模式：看好就上（可用到 100%、含储蓄）" if buy else "落袋/止损",
                           float(entry.get("amount") or 0))
                except Exception as exc:
                    logger.debug("[amo_fin] 股票记录失败: %s" % exc)

    # ------------------------------------------------------------------
    # 给终端用的公开接口（三个入口，不多）
    # ------------------------------------------------------------------

    def balance(self) -> float:
        return round(self._ledger.balance, 2)

    # ------------------------------------------------------------------
    # 薪资：人格里写了就用人格的，没写按城市平均
    # ------------------------------------------------------------------

    def set_persona_assets(self, car: str = "", house: str = "") -> dict[str, Any]:
        """终端从人格里读到的房/车（比如「奔驰」）。

        人格写了就用它，别再随机一套。
        """
        car = str(car or "").strip()
        house = str(house or "").strip()
        changed = False
        if car and str(self._state.get("persona_car") or "") != car:
            self._state["persona_car"] = car
            changed = True
        if house and str(self._state.get("persona_house") or "") != house:
            self._state["persona_house"] = house
            changed = True
        if not changed:
            return {"ok": True, "changed": False}
        try:
            plan_assets(self._ledger, self._city(), self._salary_net(), force=True,
                        persona_car=str(self._state.get("persona_car") or ""),
                        persona_house=str(self._state.get("persona_house") or ""))
            self._save()
            logger.info("[amo_fin] 按人格安排房车：%s｜%s",
                        self._ledger.house_desc, self._ledger.car_desc)
        except Exception as exc:
            logger.warning("[amo_fin] 按人格安排房车失败: %s" % exc)
            return {"ok": False, "reason": str(exc)}
        return {"ok": True, "changed": True,
                "house_desc": self._ledger.house_desc, "car_desc": self._ledger.car_desc}

    def _salary_net(self) -> float:
        """到手月薪：房车规划按到手算，别拿税前虚高。"""
        try:
            info = self.salary_info() or {}
            value = info.get("net")
            if value is None:
                value = info.get("gross") or 0
            return float(value or 0.0)
        except Exception:
            return 0.0

    def salary_info(self) -> dict[str, Any]:
        """这个月拿多少、哪来的、到手多少。

        优先级：手动设置 > 人格设定 > 城市平均。人格没写薪资是很常见的事，
        这时候不能凭空编一个 25000，也不能不给钱——按她所在城市的平均发。
        """
        manual = self._float("salary", 0)
        persona = 0.0
        try:
            persona = float(self._state.get("salary_persona") or 0)
        except Exception:
            persona = 0.0
        level = city_level(self._city())
        if manual > 0:
            gross, source = manual, "手动设置"
        elif persona > 0:
            gross, source = persona, "人格设定"
        else:
            gross, source = average_salary(self._city()), "城市平均（%s）" % level
        pay = payroll(gross)
        return {
            "gross": round(gross, 2),
            "net": pay["net"],
            "tax": pay["tax"],
            "social": pay["social_total"],
            "source": source,
            "city_level": level,
            "pay_day": max(1, min(28, self._int("pay_day", 10))),
        }

    def set_salary(self, gross: float, source: str = "persona") -> dict[str, Any]:
        """终端从人格里读到的月薪推过来。

        手动配置优先：用户在面板/配置里填过，就不让人格里的旧数字覆盖它。
        """
        try:
            value = round(float(gross or 0), 2)
        except Exception:
            value = 0.0
        if value <= 0:
            return {"ok": False, "reason": "金额不对"}
        if source == "manual":
            self.config["salary"] = value
            try:
                saver = getattr(self.config, "save_config", None)
                if callable(saver):
                    saver()
            except Exception:
                pass
        elif self._float("salary", 0) > 0:
            return {"ok": True, "skipped": True, "reason": "已手动设置月薪",
                    "salary": self.salary_info()}
        else:
            self._state["salary_persona"] = value
            self._save()
        logger.info("[amo_fin] 月薪已设置：%.0f（%s）" % (value, source))
        return {"ok": True, "salary": self.salary_info()}

    def _anxiety(self, data: dict[str, Any]) -> float:
        """FX 战士不焦虑：只有单只仓位到九成半以上才慌一下。"""
        if not self._aggressive():
            return anxiety_from(self._ledger, float(data.get("fixed_total") or 0))
        invest = data.get("invest") or {}
        try:
            equity = max(1.0, float(invest.get("equity") or 0))
            heaviest = max([float(row.get("market_value") or 0)
                            for row in (invest.get("positions") or [])] or [0.0])
            weight = heaviest / equity
        except Exception:
            weight = 0.0
        if weight < 0.95:
            return 0.0
        return round(min(0.3, (weight - 0.95) * 2), 3)

    def snapshot(self, refresh: bool = True) -> dict[str, Any]:
        data = self._ledger.snapshot()
        data["city"] = self._city()
        data["city_level"] = city_level(self._city())
        data["fixed"] = monthly_fixed(self._ledger, self._prices(), self._city())
        data["fixed_total"] = round(sum(item["amount"] for item in data["fixed"]), 2)
        data["anxiety"] = self._anxiety(data)
        data["salary"] = self.salary_info()
        data["borrow"] = self.borrow_info()
        try:
            invest = self.invest_summary(refresh=refresh)
        except Exception as exc:
            logger.debug("[amo_fin] 投资快照失败: %s" % exc)
            invest = {"positions": [], "count": 0, "total_value": 0,
                      "total_cost": 0, "total_pnl": 0, "total_pnl_pct": 0,
                      "day_pnl": 0, "equity": self._ledger.balance,
                      "cash": self._ledger.balance}
        data["invest"] = invest
        try:
            data["gift"] = self.money_gift()
        except Exception:
            data["gift"] = {}
        try:
            data["repay"] = self.money_repay()
        except Exception:
            data["repay"] = {}
        return data

    def recent(self, limit: int = 5) -> list[dict[str, Any]]:
        return list(self._history[-max(1, int(limit)):])

    #: 每个幂等桶最多记多少条（book.json 里，跟着余额一起落盘）
    CHARGE_ID_KEEP = 300

    # ---- 幂等（F005）：扣钱 / 进账 / 转账共用一套 ----

    def _replay_txn(self, bucket: str, request_id: str, amount=None,
                    reason=None, payee=None) -> dict[str, Any] | None:
        """这个幂等号之前成功过吗？成功过就把原结果原样返回，不再动钱。

        同一个号必须是**同一笔账**：金额/理由/收款方对不上，说明调用方拿错了号，
        这时返回 ``idempotency_conflict``，绝不能把旧结果静默当成这笔的结果
        （否则旅游那笔能和医疗扣款撞号，账就乱了）。
        """
        status, payload = _idem.check(self._state, bucket, request_id,
                                      amount=amount, reason=reason, payee=payee)
        if status == "replay":
            return payload
        if status == "conflict":
            return {
                "ok": False, "code": "idempotency_conflict", "replayed": True,
                "request_id": str(request_id or "").strip(),
                "reason": str((payload or {}).get("reason") or "幂等号冲突"),
                "balance": self._ledger.balance,
            }
        return None

    def _remember_txn(self, bucket: str, request_id: str, result: dict[str, Any],
                      amount=None, reason: str = "", payee: str = "") -> None:
        """成功的写账才记账号：失败的单不锁死，补钱之后还能重试。"""
        _idem.remember(self._state, bucket, request_id, result,
                       amount=amount, reason=reason, payee=payee,
                       max_items=self.CHARGE_ID_KEEP)

    # 老名字保留：charge 里的调用点不用动
    def _replay_charge(self, request_id: str, amount=None, reason=None,
                       payee=None) -> dict[str, Any] | None:
        return self._replay_txn("charge_ids", request_id, amount=amount,
                                reason=reason, payee=payee)

    def _remember_charge(self, request_id: str, result: dict[str, Any],
                         amount=None, reason: str = "", payee: str = "") -> None:
        self._remember_txn("charge_ids", request_id, result, amount=amount,
                           reason=reason, payee=payee)

    def record_order(self, note: str, amount: float = 0.0) -> None:
        """兼容旧调用：账单已由 charge() 写进 history，这里不再重复记。"""
        logger.debug("[amo_fin] record_order 跳过（charge 已记账）：%s" % note)

    def charge(self, amount: float, reason: str = "", payee: str = "",
               from_savings: bool = False, request_id: str = "") -> dict[str, Any]:
        """花钱。返回 {ok, balance, short?...}。失败不抛异常。

        ``request_id`` 幂等号：同一笔扣过就不扣第二次（终端重启也认）。
        只记成功——失败单不锁死，补钱后还能重试。
        """
        rid = str(request_id or "").strip()
        amount = _money.q2f(amount)          # F004：nan/inf/乱码不进账本
        if amount is None:
            return {"ok": False, "reason": "金额不对",
                    "balance": round(self._ledger.balance, 2)}
        chain = Chain("finance.charge", event_id=rid, logger=logger)
        replay = self._replay_charge(rid, amount=amount, reason=reason, payee=payee)
        if replay is not None:
            conflict = str(replay.get("code") or "") == "idempotency_conflict"
            if conflict:
                chain.fail("idempotent", replay.get("reason") or "幂等号冲突",
                           amount=amount, payee=payee)
            else:
                chain.step("idempotent", detail="重放，沿用上次结果",
                           ok=bool(replay.get("ok")), balance=replay.get("balance"))
                chain.done(replayed=True, balance=replay.get("balance"))
            return replay
        chain.step("idempotent", detail="新流水", amount=round(float(amount), 2), payee=payee)
        # 卡里不够时默认从储蓄补：她不该因为「钱存在储蓄里」而被当成没钱。
        use_savings = bool(from_savings) or self.savings_auto_cover()
        result = self._ledger.apply(
            amount, "expense", reason=reason, from_savings=use_savings
        )
        if result.get("ok"):
            self._log({
                "kind": "expense", "amount": round(float(amount), 2),
                "reason": reason, "payee": payee,
                "balance": result.get("balance"),
                "savings": result.get("savings"),
                "from_savings": result.get("from_savings"),
                "request_id": rid,
            })
            self._remember_charge(rid, result, amount=amount, reason=reason, payee=payee)
            self._save()
            chain.step("apply", balance=result.get("balance"),
                       from_savings=result.get("from_savings"),
                       savings=result.get("savings"), reason=reason)
            chain.step("ledger", detail="已记流水", request_id=rid)
            chain.done(amount=round(float(amount), 2), balance=result.get("balance"))
        else:
            # 扣款失败是要让人看见的
            logger.warning(
                "[amo_fin] 扣款失败：%s 需 %.2f，余额 %.2f，差 %.2f"
                % (reason or "?", float(amount), self._ledger.balance,
                   float(result.get("short") or 0))
            )
            self._log({
                "kind": "expense_failed", "amount": round(float(amount), 2),
                "reason": reason, "payee": payee,
                "short": result.get("short"), "balance": self._ledger.balance,
            })
            self._save()
            chain.fail("apply", result.get("reason") or "余额不足",
                       short=result.get("short"), balance=self._ledger.balance)
        return result

    def income(self, amount: float, reason: str = "", source: str = "",
               request_id: str = "") -> dict[str, Any]:
        """进账。``request_id`` 同上：同一个号只入一次，重放原样返回上次结果。"""
        rid = str(request_id or "").strip()
        replay = self._replay_txn("income_ids", rid, amount=amount, reason=reason)
        if replay is not None:
            return replay
        result = self._ledger.apply(amount, "income", reason=reason)
        if result.get("ok"):
            self._log({
                "kind": "income", "amount": round(float(amount), 2),
                "reason": reason, "source": source,
                "balance": result.get("balance"),
                "request_id": rid,
            })
            self._remember_txn("income_ids", rid, result, amount=amount, reason=reason)
            self._save()
        return result

    def transfer_in(self, amount: float, from_user: str = "",
                    request_id: str = "") -> dict[str, Any]:
        """用户转来的钱：记成「欠着」，不算收入，不计税。"""
        rid = str(request_id or "").strip()
        replay = self._replay_txn("transfer_ids", rid, amount=amount,
                                  reason="用户转账", payee=from_user)
        if replay is not None:
            return replay
        result = self._ledger.apply(amount, "transfer_in", reason="用户转账")
        if result.get("ok"):
            self._log({
                "kind": "transfer_in", "amount": round(float(amount), 2),
                "from": from_user, "balance": result.get("balance"),
                "reason": "借款：他转给我的", "request_id": rid,
            })
            self._note_gift(float(amount), "transfer")
            self._remember_txn("transfer_ids", rid, result, amount=amount,
                               reason="用户转账", payee=from_user)
            self._save()
        return result

    #: 借钱的两条通道：转账按天封顶，红包单个封顶、累计封顶
    BORROW_TRANSFER_DAILY = 10000.0
    BORROW_RED_MAX = 1000.0
    BORROW_RED_TOTAL = 10000.0

    def _borrow_day(self) -> dict[str, Any]:
        today = date.today().isoformat()
        row = self._state.get("borrow_day")
        if not isinstance(row, dict) or row.get("date") != today:
            row = {"date": today, "transfer": 0.0}
            self._state["borrow_day"] = row
        return row

    def red_packet(self, amount: float, from_user: str = "") -> dict[str, Any]:
        """他发的红包：礼物，不用还；单个上限 1000。"""
        try:
            value = round(float(amount or 0), 2)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "金额不对"}
        if value <= 0:
            return {"ok": False, "reason": "金额不对"}
        if value > self.BORROW_RED_MAX:
            return {"ok": False, "reason": "单个红包最多 %.0f" % self.BORROW_RED_MAX}
        result = self._ledger.apply(value, "gift_in", reason="红包")
        if not result.get("ok"):
            return result
        self._log({
            "kind": "gift_in", "channel": "red", "amount": value,
            "from": from_user, "balance": result.get("balance"),
            "reason": "红包：他给的（不用还）",
        })
        self._note_gift(value, "red")
        self._save()
        logger.info("[amo_fin] 收到红包 %.2f（礼物，不用还），余额 %.2f"
                    % (value, self._ledger.balance))
        return {"ok": True, "channel": "red", "amount": value, "gift": True,
                "balance": round(self._ledger.balance, 2),
                "owed": round(self._ledger.owed_to_user, 2),
                "left": self.borrow_info()}

    def borrow_info(self) -> dict[str, Any]:
        """她还能借多少：转账按天，红包按次与累计。"""
        day = self._borrow_day()
        used = float(day.get("transfer") or 0)
        red_used = float(self._state.get("borrow_red_total") or 0)
        return {
            "owed": round(self._ledger.owed_to_user, 2),
            "transfer_today": round(used, 2),
            "transfer_left": round(max(0.0, self.BORROW_TRANSFER_DAILY - used), 2),
            "red_total": round(red_used, 2),
            "red_left": round(max(0.0, self.BORROW_RED_TOTAL - red_used), 2),
            "red_max_once": self.BORROW_RED_MAX,
        }

    #: 收到钱之后多久内她还记得说句好听的
    GIFT_NOTE_TTL = 900

    def _note_gift(self, amount: float, channel: str) -> None:
        self._state["money_gift"] = {
            "ts": _now(), "amount": round(float(amount or 0), 2),
            "channel": channel, "owed": round(self._ledger.owed_to_user, 2),
        }

    def money_gift(self) -> dict[str, Any]:
        """最近一次收到钱的记录（15 分钟内有效），终端用它让她说句好听的。"""
        note = self._state.get("money_gift")
        if not isinstance(note, dict):
            return {}
        try:
            age = _now() - float(note.get("ts") or 0)
        except Exception:
            age = 1e9
        if age < 0 or age > self.GIFT_NOTE_TTL:
            return {}
        return {
            "amount": round(float(note.get("amount") or 0), 2),
            "channel": str(note.get("channel") or "transfer"),
            "owed": round(float(note.get("owed") or 0), 2),
            "seconds": int(age),
        }

    def borrow(self, amount: float, kind: str = "transfer", from_user: str = "") -> dict[str, Any]:
        """她开口借的钱：算欠款，不算收入。

        两条通道各自有上限——不设上限的话，一次「借」就能把账本刷爆，
        而且她本来就该为钱发愁，不是想借多少有多少。
        """
        try:
            value = round(float(amount or 0), 2)
        except (TypeError, ValueError):
            return {"ok": False, "reason": "金额不对"}
        if value <= 0:
            return {"ok": False, "reason": "金额不对"}
        channel = "red" if str(kind or "").lower() in ("red", "redpacket", "红包") else "transfer"
        if channel == "red":
            # 红包是礼物，不进欠款；老调用方也走同一条路
            return self.red_packet(value, from_user)
        day = self._borrow_day()
        used = float(day.get("transfer") or 0)
        if used + value > self.BORROW_TRANSFER_DAILY:
            return {"ok": False, "reason": "今天转账到上限了",
                    "left": round(max(0.0, self.BORROW_TRANSFER_DAILY - used), 2)}
        result = self._ledger.apply(value, "transfer_in", reason="借款")
        if not result.get("ok"):
            return result
        day = self._borrow_day()
        day["transfer"] = round(float(day.get("transfer") or 0) + value, 2)
        self._log({
            "kind": "borrow", "channel": channel, "amount": value,
            "from": from_user, "owed": round(self._ledger.owed_to_user, 2),
            "balance": result.get("balance"),
            "reason": "借款：转账",
        })
        self._note_gift(value, channel)
        self._save()
        logger.info("[amo_fin] 她借了 %.2f（转账），共欠 %.2f"
                    % (value, self._ledger.owed_to_user))
        return {"ok": True, "channel": channel, "amount": value,
                "balance": round(self._ledger.balance, 2),
                "owed": round(self._ledger.owed_to_user, 2),
                "left": self.borrow_info()}

    #: 还完钱之后多久内她还记得提一句
    REPAY_NOTE_TTL = 900

    def _note_repay(self, amount: float, remaining: float) -> None:
        self._state["money_repay"] = {
            "ts": _now(), "amount": round(float(amount or 0), 2),
            "remaining": round(float(remaining or 0), 2),
        }

    def money_repay(self) -> dict[str, Any]:
        """最近一次还款记录（15 分钟内有效），终端用它让她说「我还你钱了」。"""
        note = self._state.get("money_repay")
        if not isinstance(note, dict):
            return {}
        try:
            age = _now() - float(note.get("ts") or 0)
        except Exception:
            age = 1e9
        if age < 0 or age > self.REPAY_NOTE_TTL:
            return {}
        return {
            "amount": round(float(note.get("amount") or 0), 2),
            "remaining": round(float(note.get("remaining") or 0), 2),
            "seconds": int(age),
            "ts": float(note.get("ts") or 0),
        }

    def repay(self, amount: float, notify: bool = True) -> dict[str, Any]:
        result = self._ledger.repay_user(amount)
        if result.get("ok"):
            self._log({"kind": "repay", "amount": result["paid"], "reason": "还他的钱",
                       "balance": result.get("balance"),
                       "remaining": result.get("remaining")})
            self._note_repay(result["paid"], result.get("remaining"))
            if notify:
                self._notify_repay(result["paid"], result.get("remaining") or 0)
            self._save()
        return result

    def _notify_repay(self, amount: float, remaining: float) -> None:
        """自动还款后给终端发一条消息；手动工具自己会回，不重复发。"""
        companion = self._companion()
        notifier = getattr(companion, "notify_repay", None) if companion is not None else None
        if not callable(notifier):
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        try:
            loop.create_task(notifier(float(amount or 0), float(remaining or 0)))
        except Exception as exc:
            logger.debug("[amo_fin] 还款通知失败: %s" % exc)

    # ------------------------------------------------------------------
    # 定时：发薪、固定支出
    # ------------------------------------------------------------------

    TICK_INTERVAL = 300  # 每 5 分钟看一眼：该发薪/该交固定支出没有

    def ensure_tick_task(self) -> None:
        """起定时器。

        以前 ``tick()`` 写好了但没有任何地方调用——工资永远发不出来，
        固定支出也永远不扣。这里让金融插件自己跑，不依赖终端是否在跑。
        """
        task = getattr(self, "_tick_task", None)
        if task is not None and not task.done():
            return
        try:
            self._tick_task = asyncio.create_task(self._tick_loop())
        except Exception as exc:  # 没有事件循环（单测/导入期）就静默跳过
            logger.debug("[amo_fin] 定时器启动失败: %s" % exc)

    async def _tick_loop(self) -> None:
        # 先等 20 秒：终端在 on_astrbot_loaded 里推人格月薪，别抢在它前面按城市平均发一遍
        await asyncio.sleep(20)
        try:
            await asyncio.to_thread(self._seed_invest_once)
        except Exception as exc:
            logger.warning("[amo_fin] 首次建仓失败: %s" % exc)
        while True:
            try:
                await asyncio.to_thread(self.tick)
            except Exception as exc:
                logger.warning("[amo_fin] 月度结算失败: %s" % exc)
            await asyncio.sleep(self.TICK_INTERVAL)

    # ------------------------------------------------------------------
    # 投资：模拟普通人炒股
    # ------------------------------------------------------------------

    def _fx(self) -> dict[str, float]:
        usd = self._float("fx_usd", 7.15)
        hkd = self._float("fx_hkd", 0.92)
        # 每天抓一次实时汇率；抓不到就用配置值，绝不因为网络挂掉
        if not self._bool("fx_live_fetch", True):
            return {"CNY": 1.0, "HKD": hkd, "USD": usd}
        try:
            from datetime import date as _date
            day = _date.today().isoformat()
            cache = self._state.get("fx_live") or {}
            if isinstance(cache, dict) and str(cache.get("day") or "") == day:
                usd = float(cache.get("USD") or usd)
                hkd = float(cache.get("HKD") or hkd)
            else:
                import json as _json
                import urllib.request as _url
                with _url.urlopen(
                        "https://api.frankfurter.app/latest?from=USD&to=CNY,HKD",
                        timeout=3) as resp:
                    data = _json.loads(resp.read().decode("utf-8") or "{}")
                rates = (data or {}).get("rates") or {}
                if rates.get("CNY"):
                    usd = float(rates["CNY"])
                if rates.get("HKD"):
                    # frankfurter 给的是 USD→HKD，换算成 HKD→CNY
                    hkd = round(usd / float(rates["HKD"]), 4)
                self._state["fx_live"] = {"day": day, "USD": usd, "HKD": hkd}
                self._save()
        except Exception as exc:
            logger.debug("[amo_fin] 实时汇率抓取失败，用配置值: %s" % exc)
        return {"CNY": 1.0, "HKD": hkd, "USD": usd}

    def fx_rate(self, currency: str) -> float:
        """港币/美元折人民币的汇率：给聊天里的「[转账]100 USD」用。"""
        code = str(currency or "CNY").strip().upper()
        try:
            return float(self._fx().get(code, 1.0) or 1.0)
        except Exception:
            return 1.0

    def _watchlist(self) -> list[str]:
        raw = self._cfg("invest_watchlist", list(pf.DEFAULT_WATCHLIST))
        if isinstance(raw, str):
            raw = [item for item in raw.replace("，", ",").split(",") if item.strip()]
        out = []
        for item in raw or []:
            code = market_mod.normalize(str(item))
            if code and code not in out:
                out.append(code)
        return out or list(pf.DEFAULT_WATCHLIST)

    def _positions(self) -> dict[str, dict[str, Any]]:
        invest = self._state.get("invest")
        if not isinstance(invest, dict):
            invest = {}
            self._state["invest"] = invest
        positions = invest.get("positions")
        if not isinstance(positions, dict):
            positions = {}
            invest["positions"] = positions
        # 老数据：成本还按美元记的，加载时折成人民币，只迁一次
        fx = self._fx()
        fixed = False
        for pos in positions.values():
            if not isinstance(pos, dict):
                continue
            currency = str(pos.get("currency") or "CNY")
            if currency == "CNY" or pos.get("cost_cny"):
                continue
            rate = float(fx.get(currency, 1.0) or 1.0)
            pos["cost"] = round(float(pos.get("cost") or 0) * rate, 2)
            pos["cost_cny"] = True
            fixed = True
        if fixed:
            logger.info("[amo_fin] 美股/港股成本已折算成人民币（%d 只）" %
                        len([p for p in positions.values() if p.get("cost_cny")]))
            try:
                self._save()
            except Exception:
                pass
        return positions

    def _invest_refresh(self, force: bool = False) -> None:
        """刷新持仓的最新价；拿不到行情的股票保留上一次价格，不编。"""
        positions = self._positions()
        if not positions:
            return
        # 拆股检测：价格按整数倍腰斩时，股数×k、单价÷k，成本不变
        # （行情源给的是拆股后价格，旧价格还留在持仓里，不处理就会显示成暴跌）
        quotes = self._board().quotes(list(positions), force=force)
        changed = False
        for code, pos in positions.items():
            data = quotes.get(code)
            if not data:
                continue
            pos["name"] = data.get("name") or pos.get("name") or code
            old_price = float(pos.get("last") or 0)
            new_price = float(data.get("price") or 0)
            ratio = pf.split_ratio(old_price, new_price)
            if ratio:
                pos["qty"] = int(pos.get("qty") or 0) * ratio
                pos["split_history"] = list(pos.get("split_history") or [])[-9:] + [ratio]
                logger.info("[amo_fin] 检测到拆股 %s：%s 拆 1，股数 %.2f → %s，成本不变" %
                            (code, ratio, old_price, pos.get("qty")))
                companion = self._companion()
                record = getattr(companion, "_record", None) if companion is not None else None
                if callable(record):
                    try:
                        record("stock", "拆股 %s" % (pos.get("name") or code),
                               "%d 拆 1，股数变为 %s" % (ratio, pos.get("qty")),
                               "拆股不改总成本", 0)
                    except Exception:
                        pass
            pos["last"] = new_price
            pos["prev_close"] = data.get("prev_close")
            changed = True
        if changed:
            self._save()

    def invest_summary(self, force: bool = False,
                       with_stance: bool = True,
                       refresh: bool = True) -> dict[str, Any]:
        try:
            self._repair_fx_underpaid()
            self._backfill_fx_flow()
        except Exception as exc:
            logger.debug("[amo_fin] 汇率差额补扣失败: %s" % exc)
        if refresh:
            self._invest_refresh(force=force)
        summary = pf.summarize(self._positions(), self._fx())
        cash = round(float(self._ledger.balance), 2)
        savings = round(float(self._ledger.savings or 0), 2)
        debt = round(float(self._state.get("margin_debt") or 0), 2)
        try:
            futures = self.futures_summary(refresh=refresh)
        except Exception as exc:
            logger.debug("[amo_fin] 期货快照失败: %s" % exc)
            futures = {"positions": [], "count": 0, "margin": 0.0, "pnl": 0.0, "equity": 0.0}
        # 权益必须把储蓄和期货算进来：以前只算活期，她才「看不见」储蓄的钱
        equity = round(cash + savings + summary["total_value"]
                       + float(futures.get("pnl") or 0) - debt, 2)
        summary["equity"] = equity
        summary["cash"] = cash
        summary["savings"] = savings
        summary["leverage"] = self._leverage()
        summary["margin_debt"] = debt
        summary["buying_power"] = round((cash + savings) * self._leverage()
                                       + float(futures.get("equity") or 0) - debt, 2)
        summary["futures"] = futures
        if with_stance:
            try:
                try:
                    stance_row = self.market_stance(refresh=refresh)
                except TypeError:
                    stance_row = self.market_stance()
                summary["stance"] = (stance_row or {}).get("stance") or ""
            except Exception:
                summary["stance"] = ""
        summary["leek"] = dict(self._state.get("invest_leek") or {})
        summary["bankrupt"] = self._bankrupt_from(summary)
        summary["aggressive"] = self._aggressive()
        summary["max_weight"] = round(self._max_weight(), 3)
        summary["max_positions"] = self._max_positions()
        return summary

    def _bankrupt_from(self, summary: dict[str, Any]) -> dict[str, Any]:
        """她离「破产」还有多远——终端据此让她哭。

        现金见底、权益也很小 → broke；浮亏 -12% 以上 → losing；-25% 以上 → ruined。
        """
        try:
            pnl_pct = float(summary.get("total_pnl_pct") or 0)
            cash = float(summary.get("cash") or 0)
            equity = float(summary.get("equity") or 0)
        except Exception:
            pnl_pct = cash = equity = 0.0
        level = "ok"
        if cash < 100 and equity < 1500:
            level = "broke"
        elif pnl_pct <= -25.0:
            level = "ruined"
        elif pnl_pct <= -12.0:
            level = "losing"
        return {"level": level, "pnl_pct": round(pnl_pct, 2),
                "cash": round(cash, 2), "equity": round(equity, 2),
                "owed": round(self._ledger.owed_to_user, 2)}

    def _backfill_fx_flow(self) -> None:
        """补扣做过了但流水没记的，补一条（只补一次，按理由判重）。"""
        positions = self._positions()
        history = self._state.get("invest_history") or []
        reasons = " ".join(str(row.get("reason") or "") for row in self._history)
        for code, pos in list(positions.items()):
            if not isinstance(pos, dict) or not pos.get("fx_settled"):
                continue
            name = pos.get("name") or code
            if ("补扣：" + name) in reasons:
                continue
            cost = float(pos.get("cost") or 0)
            paid = 0.0
            for row in history:
                if (str(row.get("symbol") or "") == str(code)
                        and str(row.get("action") or "") == "buy"):
                    paid += float(row.get("amount") or 0)
            owed = round(cost - paid, 2)
            if owed <= 1.0:
                continue
            self._log({
                "kind": "expense", "amount": owed,
                "reason": "补扣：%s 买入汇率差额" % name,
                "balance": round(float(self._ledger.balance), 2),
            })
            self._save()

    def _repair_fx_underpaid(self) -> None:
        """把历史美股/港股「按原币扣了人民币」的差额补扣掉。

        旧代码 `can_buy` 用美元金额直接和人民币余额比，NVDA 10 股只扣了 1596，
        实际应扣 ≈10648。折算成本后必须把差额从账上补回来，否则资产凭空多出来。
        幂等：每只持仓修完打 `fx_settled`。
        """
        positions = self._positions()
        history = self._state.get("invest_history") or []
        fixed = []
        for code, pos in list(positions.items()):
            if not isinstance(pos, dict) or pos.get("fx_settled"):
                continue
            cost = float(pos.get("cost") or 0)
            if cost <= 0:
                continue
            paid = 0.0
            for row in history:
                if (str(row.get("symbol") or "") == str(code)
                        and str(row.get("action") or "") == "buy"):
                    paid += float(row.get("amount") or 0)
            owed = round(cost - paid, 2)
            if owed <= 1.0:
                pos["fx_settled"] = True
                continue
            from_savings = owed > float(self._ledger.balance)
            result = self._ledger.apply(
                owed, "transfer_out",
                reason="补扣：%s 买入汇率差额" % (pos.get("name") or code),
                from_savings=from_savings,
            )
            if result.get("ok"):
                pos["fx_settled"] = True
                fixed.append((code, owed, from_savings))
                # 流水也要留下这一笔，不然账扣了、面板看不到
                self._log({
                    "kind": "expense", "amount": owed,
                    "reason": "补扣：%s 买入汇率差额" % (pos.get("name") or code),
                    "balance": result.get("balance"),
                })
        if fixed:
            for code, owed, saved in fixed:
                logger.info("[amo_fin] 补扣汇率差额 %s：%.2f（%s）" %
                            (code, owed, "储蓄" if saved else "余额"))
            self._save()

    # ---------- 房 / 车：可以卖，也可以再买 ----------

    def asset_quote(self) -> dict[str, Any]:
        """房/车现在大概值多少：房价按当地租金 20 年估，车按落地价。"""
        try:
            profile = _ledger_mod.city_profile(self._city())
            rent_base = float(profile.get("rent") or 2000.0)
        except Exception:
            rent_base = 2000.0
        return {
            "house": round(rent_base * 260.0, 2),
            "car": float(getattr(_ledger_mod, "CAR_PRICE", 128000.0)),
            "own_house": bool(self._ledger.own_house),
            "own_car": bool(self._ledger.own_car),
        }

    def sell_asset(self, kind: str = "house") -> dict[str, Any]:
        """卖房/卖车：钱进卡里，房贷/车贷月供清掉（算作用卖房款结清）。"""
        which = "car" if any(word in str(kind) for word in ("车", "car")) else "house"
        quote = self.asset_quote()
        if which == "house":
            if not self._ledger.own_house:
                return {"ok": False, "reason": "没有房子可卖", "asset": which}
            price = float(quote["house"])
            self._ledger.own_house = False
            self._ledger.mortgage = 0.0
        else:
            if not self._ledger.own_car:
                return {"ok": False, "reason": "没有车可卖", "asset": which}
            price = round(float(quote["car"]) * 0.7, 2)  # 车落地打七折
            self._ledger.own_car = False
            self._ledger.car_loan = 0.0
        self._ledger.balance = round(float(self._ledger.balance) + price, 2)
        self._log({"kind": "sell_asset", "amount": price,
                   "reason": "卖掉%s" % ("房子" if which == "house" else "车"),
                   "balance": self._ledger.balance})
        self._save()
        logger.info("[amo_fin] 卖掉%s，到账 %.2f" % ("房子" if which == "house" else "车", price))
        return {"ok": True, "asset": which, "price": price,
                "balance": round(float(self._ledger.balance), 2)}

    def buy_asset(self, kind: str = "house", full: bool = False) -> dict[str, Any]:
        """买房/买车：全款或三成首付，剩下的走贷款月供。"""
        which = "car" if any(word in str(kind) for word in ("车", "car")) else "house"
        quote = self.asset_quote()
        if which == "house" and self._ledger.own_house:
            return {"ok": False, "reason": "已经有房子了", "asset": which}
        if which == "car" and self._ledger.own_car:
            return {"ok": False, "reason": "已经有车了", "asset": which}
        price = float(quote["house"] if which == "house" else quote["car"])
        need = price if full else round(price * 0.3, 2)
        if float(self._ledger.balance) < need:
            return {"ok": False, "reason": "钱不够", "asset": which,
                    "need": round(need, 2), "balance": round(float(self._ledger.balance), 2)}
        self._ledger.balance = round(float(self._ledger.balance) - need, 2)
        if which == "house":
            self._ledger.own_house = True
            self._ledger.mortgage = 0.0 if full else round(_ledger_mod.monthly_loan(price * 0.7), 2)
            self._ledger.house_rent = 0.0
        else:
            self._ledger.own_car = True
            self._ledger.car_loan = 0.0 if full else round(_ledger_mod.monthly_loan(price * 0.7), 2)
        self._log({"kind": "buy_asset", "amount": need,
                   "reason": "%s%s" % ("全款买" if full else "首付买",
                                       "房" if which == "house" else "车"),
                   "balance": self._ledger.balance})
        self._save()
        logger.info("[amo_fin] %s%s，付了 %.2f" % ("全款买" if full else "首付买",
                                                 "房" if which == "house" else "车", need))
        return {"ok": True, "asset": which, "paid": round(need, 2), "price": price,
                "balance": round(float(self._ledger.balance), 2),
                "monthly": round(float(self._ledger.mortgage or self._ledger.car_loan), 2)}

    def invest_buy(self, symbol: str, qty: int = 0, budget: float = 0.0) -> dict[str, Any]:
        """买入。先看行情、再看钱、再落账——行情拿不到就明确失败。"""
        code = market_mod.normalize(symbol)
        if not code:
            return {"ok": False, "reason": "认不出这只股票"}
        quotes = self._board().quotes([code])
        data = quotes.get(code)
        if not data:
            return {"ok": False, "reason": "行情拿不到，先不买"}
        price = float(data["price"])
        market = market_mod.market_of(code)
        if budget and not qty:
            qty = pf.qty_from_budget(float(budget), price, market)
        try:
            qty = int(qty)
        except (TypeError, ValueError):
            qty = 0
        # 可用资金 =（活期 + 储蓄）× 杠杆；不够就记账成保证金借款
        cash = round(float(self._ledger.balance) + float(self._ledger.savings or 0), 2)
        leverage = self._leverage()
        # 留 0.5% 给手续费，不然刚好买满会被「余额不够」挡下
        buying_power = round(cash * leverage * 1.005, 2)
        check = pf.can_buy(qty, price, buying_power, market)
        if not check.get("ok"):
            return check
        # 成本统一折人民币：之前美股按美元记账、市值按人民币算，盈亏会虚高约 7 倍
        currency = str(data.get("currency") or market_mod.currency_of(code) or "CNY")
        rate = float(self._fx().get(currency, 1.0) or 1.0)
        cost_cny = round(float(check["cost"]) * rate, 2)
        if cost_cny > buying_power + 0.001:
            return {"ok": False, "reason": "连杠杆都用上了还不够", "need": cost_cny,
                    "short": round(cost_cny - buying_power, 2),
                    "leverage": leverage}
        # 单只上限跟配置走：激进模式放得更宽，但仍有顶
        summary = self.invest_summary()
        equity = max(summary["equity"], 1.0)
        positions = self._positions()
        held_count = len([p for p in positions.values() if int(p.get("qty") or 0) > 0])
        if code not in positions and held_count >= self._max_positions():
            return {"ok": False,
                    "reason": "已经拿了 %d 只，先卖一只再买" % self._max_positions()}
        holding = self._positions().get(code) or {}
        rate = float(self._fx().get(str(holding.get("currency") or "CNY"), 1.0) or 1.0)
        held_value = float(holding.get("qty") or 0) * float(holding.get("last") or price) * rate
        after = held_value + cost_cny
        if after / equity > self._max_weight() * 1.01 + 0.001:
            return {"ok": False, "reason": "这只占得太多了，别一把梭",
                    "limit": round(equity * self._max_weight(), 2)}
        # 自有资金先付；超出的部分记成保证金借款（杠杆）
        pay = round(min(cost_cny, cash), 2)
        borrow = round(max(0.0, cost_cny - pay), 2)
        if pay > 0:
            result = self._ledger.apply(
                pay, "transfer_out",
                reason="买入 %s %d 股" % (data.get("name") or code, qty),
                from_savings=pay > float(self._ledger.balance) + 0.001,
            )
            if not result.get("ok"):
                return result
        else:
            result = {"ok": True, "balance": round(float(self._ledger.balance), 2)}
        if borrow > 0:
            self._state["margin_debt"] = round(
                float(self._state.get("margin_debt") or 0) + borrow, 2)
        positions = self._positions()
        pos = positions.get(code)
        if pos is None:
            pos = {"symbol": code, "name": data.get("name") or code,
                   "qty": 0, "cost": 0.0, "last": price,
                   "prev_close": data.get("prev_close"),
                   "currency": currency, "cost_cny": True}
            positions[code] = pos
        pos["qty"] = int(pos.get("qty") or 0) + qty
        pos["cost"] = round(float(pos.get("cost") or 0) + cost_cny, 2)
        pos["cost_cny"] = True
        pos["last"] = price
        pos["prev_close"] = data.get("prev_close")
        self._state.setdefault("invest_history", []).append({
            "action": "buy", "symbol": code, "name": data.get("name"),
            "qty": qty, "price": price, "amount": cost_cny, "ts": _now(),
        })
        del self._state["invest_history"][:-200]
        self._log({
            "kind": "stock_buy", "amount": cost_cny,
            "reason": "买入 %s %d 股" % (data.get("name") or code, qty),
            "symbol": code, "qty": qty, "price": price,
            "balance": result.get("balance"),
        })
        self._save()
        self._report_to_companion()
        return {"ok": True, "symbol": code, "name": data.get("name"), "qty": qty,
                "price": price, "cost": cost_cny, "borrowed": borrow,
                "leverage": leverage,
                "margin_debt": round(float(self._state.get("margin_debt") or 0), 2),
                "balance": round(self._ledger.balance, 2),
                "savings": round(float(self._ledger.savings or 0), 2)}

    def invest_sell(self, symbol: str, qty: int = 0, all_out: bool = False) -> dict[str, Any]:
        code = market_mod.normalize(symbol)
        positions = self._positions()
        pos = positions.get(code) if code else None
        if not pos:
            return {"ok": False, "reason": "没有这只"}
        quotes = self._board().quotes([code])
        data = quotes.get(code)
        if not data:
            return {"ok": False, "reason": "行情拿不到，先不卖"}
        price = float(data["price"])
        market = market_mod.market_of(code)
        holding = int(pos.get("qty") or 0)
        if all_out or not qty:
            qty = holding
        check = pf.can_sell(int(qty or 0), holding, price, market)
        if not check.get("ok"):
            return check
        rate = float(self._fx().get(str(pos.get("currency") or "CNY"), 1.0) or 1.0)
        proceeds_cny = round(float(check["proceeds"]) * rate, 2)
        debt = round(float(self._state.get("margin_debt") or 0), 2)
        repay = round(min(debt, proceeds_cny), 2)
        if repay > 0:
            self._state["margin_debt"] = round(debt - repay, 2)
        net = round(proceeds_cny - repay, 2)
        if net > 0:
            result = self._ledger.apply(
                net, "refund",
                reason="卖出 %s %d 股" % (pos.get("name") or code, int(qty)),
            )
            if not result.get("ok"):
                return result
        else:
            result = {"ok": True, "balance": round(self._ledger.balance, 2)}
        qty = int(qty)
        avg_cost = float(pos.get("cost") or 0) / holding if holding else 0.0
        pos["qty"] = holding - qty
        pos["cost"] = round(max(0.0, float(pos.get("cost") or 0) - avg_cost * qty), 2)
        pos["last"] = price
        pos["prev_close"] = data.get("prev_close")
        if pos["qty"] <= 0:
            positions.pop(code, None)
        self._state.setdefault("invest_history", []).append({
            "action": "sell", "symbol": code, "name": pos.get("name"),
            "qty": qty, "price": price, "amount": proceeds_cny, "ts": _now(),
        })
        del self._state["invest_history"][:-200]
        self._log({
            "kind": "stock_sell", "amount": proceeds_cny,
            "reason": "卖出 %s %d 股" % (pos.get("name") or code, qty),
            "symbol": code, "qty": qty, "price": price,
            "cost": round(avg_cost * qty, 2),
            "pnl": round(proceeds_cny - avg_cost * qty, 2),
            "balance": result.get("balance"),
        })
        self._save()
        self._report_to_companion()
        return {"ok": True, "symbol": code, "name": pos.get("name"), "qty": qty,
                "price": price, "proceeds": proceeds_cny, "repaid": repay,
                "margin_debt": round(float(self._state.get("margin_debt") or 0), 2),
                "balance": round(self._ledger.balance, 2)}

    # ------------------------------------------------------------------
    # 期货（内盘主力连续，保证金交易，T+0）
    # ------------------------------------------------------------------

    def _futures_positions(self) -> dict[str, dict[str, Any]]:
        data = self._state.get("futures_positions")
        if not isinstance(data, dict):
            data = {}
            self._state["futures_positions"] = data
        return data

    def _futures_quote(self, code: str) -> dict[str, Any]:
        item = fut.spec(code)
        if not item:
            return {}
        return market_mod.futures_quote(item["market_code"]) or {}

    def futures_summary(self, refresh: bool = True) -> dict[str, Any]:
        positions = self._futures_positions()
        quotes: dict[str, dict[str, Any]] = {}
        if refresh:
            for key, pos in positions.items():
                quote = self._futures_quote(pos.get("code") or key)
                if quote:
                    quotes[key] = quote
                    pos["last"] = quote.get("price")
        return fut.summarize(positions, quotes)

    def futures_buy(self, code: str, contracts: int = 1, side: str = "long") -> dict[str, Any]:
        """开一手期货：保证金从活期/储蓄扣，盈亏按合约乘数算。"""
        if not self._futures_enabled():
            return {"ok": False, "reason": "期货没开"}
        item = fut.spec(code)
        if not item:
            return {"ok": False, "reason": "认不出这个合约（RB/IF/AU/SC…）"}
        quote = self._futures_quote(item["code"])
        if not quote:
            return {"ok": False, "reason": "行情拿不到，先不开"}
        try:
            contracts = max(1, int(contracts or 1))
        except (TypeError, ValueError):
            contracts = 1
        price = float(quote["price"])
        margin = fut.margin_for(price, contracts, item["code"])
        cash = round(float(self._ledger.balance) + float(self._ledger.savings or 0), 2)
        if margin > cash + 0.001:
            return {"ok": False, "reason": "保证金不够", "need": margin, "cash": cash}
        result = self._ledger.apply(
            margin, "transfer_out",
            reason="开仓 %s %s %d 手" % (item["name"], "多" if side == "long" else "空", contracts),
            from_savings=margin > float(self._ledger.balance) + 0.001,
        )
        if not result.get("ok"):
            return result
        positions = self._futures_positions()
        key = "%s-%s" % (item["code"], "long" if side == "long" else "short")
        pos = positions.get(key)
        if pos is None:
            positions[key] = {
                "key": key, "code": item["code"], "name": item["name"],
                "side": "long" if side == "long" else "short",
                "contracts": contracts, "entry": price, "last": price, "margin": margin,
            }
        else:
            total = int(pos.get("contracts") or 0) + contracts
            pos["entry"] = round(
                (float(pos.get("entry") or price) * int(pos.get("contracts") or 0)
                 + price * contracts) / max(1, total), 3)
            pos["contracts"] = total
            pos["margin"] = round(float(pos.get("margin") or 0) + margin, 2)
            pos["last"] = price
        self._state.setdefault("futures_history", []).append({
            "action": "open", "code": item["code"], "contracts": contracts,
            "side": side, "price": price, "margin": margin, "ts": _now(),
        })
        del self._state["futures_history"][:-200]
        self._log({"kind": "futures_open", "amount": margin,
                   "reason": "开仓 %s %s %d 手" % (item["name"], side, contracts),
                   "code": item["code"], "price": price,
                   "balance": result.get("balance")})
        self._save()
        self._report_to_companion()
        return {"ok": True, "code": item["code"], "name": item["name"], "side": side,
                "contracts": contracts, "price": price, "margin": margin,
                "balance": round(self._ledger.balance, 2),
                "savings": round(float(self._ledger.savings or 0), 2)}

    def futures_close(self, code: str, contracts: int = 0) -> dict[str, Any]:
        """平仓：保证金退回，盈亏落到账本；亏穿保证金就是爆仓。"""
        item = fut.spec(code)
        if not item:
            return {"ok": False, "reason": "认不出这个合约"}
        positions = self._futures_positions()
        keys = [key for key, pos in positions.items() if pos.get("code") == item["code"]]
        if not keys:
            return {"ok": False, "reason": "没这个仓位"}
        key = keys[0]
        pos = positions[key]
        quote = self._futures_quote(item["code"])
        price = float((quote or {}).get("price") or pos.get("last") or 0)
        if price <= 0:
            return {"ok": False, "reason": "行情拿不到，先不平"}
        total = int(pos.get("contracts") or 0)
        qty = total if not contracts else max(1, min(total, int(contracts)))
        part = dict(pos, contracts=qty, margin=round(float(pos.get("margin") or 0) * qty / max(1, total), 2))
        pnl = fut.pnl_for(part, price)
        margin_part = float(part["margin"])
        proceeds = round(margin_part + pnl, 2)
        if proceeds > 0:
            result = self._ledger.apply(
                proceeds, "refund",
                reason="平仓 %s %s %d 手" % (item["name"], pos.get("side"), qty))
        else:
            loss = round(-proceeds, 2)
            result = self._ledger.apply(
                loss, "transfer_out",
                reason="平仓亏损 %s %s %d 手" % (item["name"], pos.get("side"), qty))
        if not result.get("ok"):
            return result
        if qty >= total:
            positions.pop(key, None)
        else:
            pos["contracts"] = total - qty
            pos["margin"] = round(float(pos.get("margin") or 0) - margin_part, 2)
        self._state.setdefault("futures_history", []).append({
            "action": "close", "code": item["code"], "contracts": qty,
            "side": pos.get("side"), "price": price, "pnl": pnl, "ts": _now(),
        })
        del self._state["futures_history"][:-200]
        self._log({"kind": "futures_close", "amount": proceeds,
                   "reason": "平仓 %s %d 手（%s %.0f）" % (item["name"], qty,
                                                        "赚" if pnl >= 0 else "亏", pnl),
                   "code": item["code"], "price": price, "pnl": pnl,
                   "balance": result.get("balance")})
        self._save()
        self._report_to_companion()
        return {"ok": True, "code": item["code"], "name": item["name"],
                "contracts": qty, "price": price, "pnl": pnl,
                "proceeds": proceeds, "balance": round(self._ledger.balance, 2)}

    def margin_check(self) -> dict[str, Any]:
        """爆仓检查：期货亏穿保证金就强平；股票杠杆权益见底就全部清仓。"""
        closed = []
        for key, pos in list(self._futures_positions().items()):
            quote = self._futures_quote(pos.get("code") or key)
            price = float((quote or {}).get("price") or pos.get("last") or 0)
            if price <= 0:
                continue
            pnl = fut.pnl_for(pos, price)
            if pnl <= -float(pos.get("margin") or 0) * 0.8:
                result = self.futures_close(pos.get("code"), 0)
                if result.get("ok"):
                    closed.append(result)
        debt = float(self._state.get("margin_debt") or 0)
        if debt > 0:
            summary = self.invest_summary(refresh=True)
            equity = float(summary.get("equity") or 0)
            # 维持保证金率：权益 ÷ 持仓市值。低于 5% 才强平。
            # 旧算法是「权益 ≤ 借款×30%」，在 10 倍杠杆下买入那一刻就不达标
            # （借 51 万、权益 5.7 万 → 立刻爆仓），杠杆等于没法用。
            # 现在按维持保证金率算：10 倍杠杆时标的跌约 5% 触及（真实券商的量级），
            # 涨的时候杠杆照样放大收益，紧迫感来自「真会被平」而不是「一买就平」。
            market_value = float(summary.get("total_value") or 0)
            ratio = (equity / market_value) if market_value > 0 else 0.0
            if market_value > 0 and ratio <= 0.05:
                for code in list(self._positions().keys()):
                    self.invest_sell(code, all_out=True)
                self._state["margin_debt"] = 0.0
                self._log({"kind": "margin_call", "amount": equity,
                           "reason": "杠杆爆仓：维持保证金率只剩 %.1f%%（权益 %.0f，借款 %.0f）"
                                     % (ratio * 100.0, equity, debt),
                           "balance": self._ledger.balance})
                self._save()
                closed.append({"ok": True, "margin_call": True})
        return {"closed": closed}

    def _seed_invest_once(self) -> None:
        """第一次装好：让她真的「有股票」，不是只有个空账户。

        激进模式下不再只买一手：最多挑 3 只各买一手，受单只上限和现金约束。
        用户不用替她买；她自己开户、自己下单。
        """
        if self._state.get("invest_seeded"):
            return
        if self._positions():
            self._state["invest_seeded"] = True
            self._save()
            return
        bought = 0
        target = min(3, self._max_positions())
        for code in self._watchlist():
            if bought >= target:
                break
            quotes = self._board().quotes([code])
            data = quotes.get(code)
            if not data:
                continue
            price = float(data.get("price") or 0)
            market = market_mod.market_of(code)
            check = pf.can_buy(100, price, self._ledger.balance, market)
            if not check.get("ok"):
                continue
            if check["cost"] > self._ledger.balance * self._max_weight():
                continue          # 一手就超过上限：这只太贵，换一只
            result = self.invest_buy(code, qty=100)
            if result.get("ok"):
                bought += 1
                self._state["invest_seed_info"] = {
                    "symbol": result.get("symbol"), "name": result.get("name"),
                    "qty": result.get("qty"), "price": result.get("price"),
                    "cost": result.get("cost"), "ts": _now(),
                }
                self._save()
                logger.info("[amo_fin] 建仓：买了 100 股 %s（¥%.2f）"
                            % (result.get("name"), float(result.get("cost") or 0)))
        if bought:
            self._state["invest_seeded"] = True
            self._save()
            return
        logger.info("[amo_fin] 这次没买成（行情或余额不够），下次再试")

    #: 韭菜档位阈值：涨/跌超过这个百分比就进入相应的情绪档
    LEEK_UP_PCT = 3.0
    LEEK_DOWN_PCT = -3.0

    def _today(self) -> str:
        return date.today().isoformat()

    def market_stance(self, refresh: bool = True) -> dict[str, Any]:
        """今天她是什么「韭菜状态」：过度自信 / 死扛 / 正常。

        一旦当天触发过就锁住：上午跌 4% 死扛，下午涨回来也还是死扛——
        情绪不是实时跟随，这才像人。
        """
        today = self._today()
        record = self._state.get("invest_stance")
        if isinstance(record, dict) and record.get("date") == today:
            return record
        try:
            signal = self.mood_signal(refresh=refresh)
        except TypeError:
            signal = self.mood_signal()
        pct = float(signal.get("day_pnl_pct") or 0)
        stance = ""
        if pct >= self.LEEK_UP_PCT:
            stance = "overconfident"
        elif pct <= self.LEEK_DOWN_PCT:
            stance = "hodl"
        record = {"date": today, "stance": stance, "pct": pct}
        self._state["invest_stance"] = record
        self._save()
        return record

    def _leek_add_position(self) -> None:
        """上头的日子里，她自己加仓——没有审批、没有按钮。

        守死三成上限；卡里没钱就记一笔「想买买不了」，终端据此让她撒娇要钱。
        """
        today = self._today()
        row = self._state.get("invest_leek")
        if isinstance(row, dict) and row.get("date") == today:
            return
        positions = self._positions()
        candidates = []
        if positions:
            candidates.append(max(positions, key=lambda code: int((positions[code] or {}).get("qty") or 0)))
        for code in self._watchlist():
            if code not in candidates:
                candidates.append(code)
        summary = self.invest_summary()
        equity = max(summary["equity"], 1.0)
        record = {"date": today, "kind": "", "reason": "", "ts": _now()}
        for symbol in candidates:
            data = self._board().quotes([symbol]).get(symbol)
            if not data:
                continue
            price = float(data["price"])
            market = market_mod.market_of(symbol)
            held = float((positions.get(symbol) or {}).get("qty") or 0) * price
            room = max(0.0, equity * self._max_weight() - held)
            if room <= 0:
                continue
            budget = min(self._ledger.balance * 0.95, room * 0.98)
            qty = pf.qty_from_budget(budget, price, market)
            if qty <= 0:
                continue
            result = self.invest_buy(symbol, qty=qty)
            record["symbol"] = symbol
            record["name"] = data.get("name")
            record["qty"] = qty
            if result.get("ok"):
                record["kind"] = "bought"
            else:
                record["kind"] = "failed"
                record["reason"] = result.get("reason") or ""
            self._state["invest_leek"] = record
            self._save()
            logger.info("[amo_fin] 上头加仓：%s %s 股 → %s"
                        % (record.get("name"), qty, record["kind"]))
            return
        # 一只都加不了：仓位到顶 or 没钱
        record["kind"] = "no_room" if self._ledger.balance > 1000 else "no_money"
        record["reason"] = "仓位到顶" if record["kind"] == "no_room" else "卡里没钱了"
        self._state["invest_leek"] = record
        self._save()
        logger.info("[amo_fin] 想加仓但加不了：%s" % record["reason"])

    def _invest_tick(self) -> None:
        """收盘后（或插件定时器里）做两件事：刷新行情、按规则决定今天动不动手。"""
        if not self._bool("invest_enable", True):
            return
        self._invest_refresh()
        try:
            self.margin_check()
        except Exception as exc:
            logger.debug("[amo_fin] 爆仓检查失败: %s" % exc)
        today = date.today().isoformat()
        day = self._state.get("invest_day")
        if (not isinstance(day, dict) or day.get("date") != today
                or "open_value" not in day):
            # 只记「开盘持仓市值」：权益里含现金，转账/还款/工资一进来就会被
            # 当成炒股盈利，之前就是这么把 7150 借款算成 +24.54% 的。
            summary = pf.summarize(self._positions(), self._fx())
            open_value = round(max(0.0, summary["total_value"] - summary["day_pnl"]), 2)
            self._state["invest_day"] = {
                "date": today, "open": open_value, "open_value": open_value,
            }
            self._save()
        stance = str((self.market_stance() or {}).get("stance") or "")
        try:
            total_pct = float(self.mood_signal().get("total_pnl_pct") or 0)
        except Exception:
            total_pct = 0.0
        if stance == "overconfident" or (self._aggressive() and total_pct <= -10.0):
            # 上头 / 亏红了眼：她自己加仓（守配置上限），没人替她点按钮
            self._leek_add_position()

        if self._state.get("invest_auto_date") == today:
            return
        # 用户定的口径：投资只提醒、不替她动手（想做她自己调 amo_invest）
        if not self._bool("invest_auto_trade", False):
            return
        self._state["invest_auto_date"] = today
        self._save()
        if stance == "overconfident":
            actions = []
        else:
            actions = pf.suggest_actions(
                self._positions(), self._ledger.balance, self._watchlist(), self._fx(),
                self._rng, aggressive=self._aggressive(),
                max_weight=self._max_weight(), max_positions=self._max_positions(),
            )
            if stance == "hodl":
                # 死扛：赚了也不卖、亏了更不卖（这次连止盈都不执行）
                actions = [a for a in actions if a.get("action") != "sell"]
        for item in actions[:(4 if self._aggressive() else 2)]:
            if item.get("action") == "sell":
                result = self.invest_sell(item["symbol"], item.get("qty") or 0)
            else:
                result = self.invest_buy(item["symbol"], budget=item.get("budget") or 0)
            if result.get("ok"):
                logger.info("[amo_fin] 模拟交易：%s %s（%s）"
                            % (item.get("action"), item.get("symbol"), item.get("why") or ""))

    def mood_signal(self, refresh: bool = True) -> dict[str, Any]:
        """今天的盈亏，给终端拿去影响心情。

        **只看持仓的行情波动**（`summary["day_pnl"]` = 现价 vs 昨收），
        绝不拿「权益 − 开盘权益」算：那里面混着现金，用户一转钱就会
        被误判成股市大涨（曾把 7150 借款算成 +24.54%、¥5985）。
        """
        summary = self.invest_summary(with_stance=False, refresh=refresh)
        day = self._state.get("invest_day") or {}
        base = float(day.get("open_value") or 0) if isinstance(day, dict) else 0.0
        day_pnl = round(float(summary.get("day_pnl") or 0), 2)
        if base <= 0:
            base = round(float(summary.get("total_value") or 0) - day_pnl, 2)
        pct = round(day_pnl / base * 100.0, 2) if base > 0 else 0.0
        equity = summary["equity"]
        return {
            "day_pnl": day_pnl,
            "day_pnl_pct": pct,
            "total_pnl": summary["total_pnl"],
            "total_pnl_pct": summary["total_pnl_pct"],
            "equity": equity,
            "cash": summary["cash"],
            "positions": summary["count"],
        }

    def tick(self, now: datetime | None = None) -> dict[str, Any]:
        """检查该不该发工资 / 该不该交固定支出。幂等，重启不会重复扣。"""
        now = now or datetime.now()
        today = now.date().isoformat()
        month = now.strftime("%Y-%m")
        actions: list[str] = []

        # 每月 10 号发工资
        pay_day = max(1, min(28, self._int("pay_day", 10)))
        if now.day >= pay_day and self._state.get("last_pay") != month:
            gross = self.salary_info()["gross"]
            bonus = 0.0
            if self._bool("bonus_enable", True) and self._state.get("last_pay") is None:
                bonus = round(gross * 0.1, 2)  # 首月给一笔，之后按月随机
            pay = self._ledger.settle_month(gross, bonus)
            self._state["last_pay"] = month
            self._log({
                "kind": "payroll", "amount": pay["net"], "gross": pay["gross"],
                "bonus": pay["bonus"], "tax": pay["tax"],
                "social": pay["social_total"], "balance": self._ledger.balance,
                "reason": "%s 月工资" % month,
            })
            actions.append("发薪")
            self._save()

        # 每月固定支出：逐项缴，全部付清才算这个月完成（F001，2026-12-02）
        if self._bool("auto_fixed_expense", True):
            month_state = self._state.get("fixed_expense")
            if (not isinstance(month_state, dict)
                    or str(month_state.get("month") or "") != month):
                month_state = {"month": month, "items": {}, "completed": False}
                self._state["fixed_expense"] = month_state
            if not month_state.get("completed"):
                items = monthly_fixed(self._ledger, self._prices(), self._city())
                paid, failed, changed = run_fixed_expense(
                    self._ledger, items, month_state, now)
                if changed:
                    for name in paid:
                        record = month_state["items"].get(name) or {}
                        self._log({
                            "kind": "fixed", "amount": record.get("amount"),
                            "reason": name, "balance": record.get("balance"),
                        })
                    if paid:
                        actions.append("固定支出")
                    if failed:
                        logger.warning("[amo_fin] 固定支出还有 %d 项没缴上：%s（本月继续重试）"
                                       % (len(failed), "、".join(failed)))
                    self._state["last_fixed_failed"] = list(failed)
                    if month_state.get("completed"):
                        self._state["last_fixed"] = month    # 兼容老字段/面板
                    self._save()

        try:
            interest = self._credit_savings_interest()
            if interest > 0:
                actions.append("利息")
        except Exception as exc:
            logger.warning("[amo_fin] 利息结算失败: %s" % exc)

        try:
            repaid = self._auto_repay()
            if repaid > 0:
                actions.append("还款")
        except Exception as exc:
            logger.warning("[amo_fin] 自动还款失败: %s" % exc)

        try:
            self._invest_tick()
        except Exception as exc:
            logger.warning("[amo_fin] 投资结算失败: %s" % exc)

        return {"actions": actions, "today": today, "month": month}

    # ------------------------------------------------------------------
    # 银行：储蓄利息 / 自动还款
    # ------------------------------------------------------------------

    SAVINGS_RATE_DEFAULT = 1.5
    REPAY_KEEP_MIN = 800.0
    REPAY_RESERVE_EXTRA = 300.0
    REPAY_DAY_MAX = 5000.0
    REPAY_MIN = 50.0

    def savings_auto_cover(self) -> bool:
        """卡里不够时自动从储蓄补。

        她的钱就是她的钱：卡里 0、储蓄 2 万，不代表她「没钱」。
        关掉就退回「卡里不够就花不了」的老行为。
        """
        return self._bool("savings_auto_cover", True)

    def savings_rate(self) -> float:
        """储蓄年化利率（%）。借款没有利息——情侣之间不收。"""
        try:
            value = float(self._cfg("savings_rate", self.SAVINGS_RATE_DEFAULT) or 0)
        except Exception:
            value = self.SAVINGS_RATE_DEFAULT
        return max(0.0, min(10.0, value))

    def _credit_savings_interest(self) -> float:
        """储蓄利息：按年化、按天算，停机漏掉的天数一起补。

        只进储蓄，不动余额；同一天只结算一次。
        """
        savings = float(self._ledger.savings or 0)
        rate = self.savings_rate()
        if savings <= 0 or rate <= 0:
            self._state["last_interest_date"] = _today()
            return 0.0
        today = date.today()
        last_raw = self._state.get("last_interest_date")
        try:
            last = (date.fromisoformat(str(last_raw)) if last_raw
                    else date.fromordinal(today.toordinal() - 1))
        except Exception:
            last = date.fromordinal(today.toordinal() - 1)
        days = (today - last).days
        if days <= 0:
            return 0.0
        days = min(days, 366)
        interest = round(savings * rate / 100.0 / 365.0 * days, 2)
        self._state["last_interest_date"] = today.isoformat()
        if interest < 0.01:
            self._save()
            return 0.0
        result = self._ledger.credit_interest(interest)
        if not result.get("ok"):
            return 0.0
        self._log({
            "kind": "interest", "amount": interest,
            "reason": "储蓄利息（年化 %.2f%%，%d 天）" % (rate, days),
            "savings": result.get("savings"),
            "balance": round(self._ledger.balance, 2),
        })
        self._save()
        logger.info("[amo_fin] 储蓄利息 %.2f（年化 %.2f%%，%d 天）" % (interest, rate, days))
        return interest

    def auto_repay_enabled(self) -> bool:
        return self._bool("auto_repay", True)

    def _auto_repay(self) -> float:
        """她有钱了会主动还他：留够固定支出和一点生活费，剩下的拿一半还。

        借款没有利息；一天最多还一次，还清后 owed 归零。
        """
        if not self.auto_repay_enabled():
            return 0.0
        owed = float(self._ledger.owed_to_user or 0)
        if owed <= 0:
            return 0.0
        today = _today()
        if self._state.get("last_repay_date") == today:
            return 0.0
        try:
            fixed_total = sum(item["amount"] for item in
                              monthly_fixed(self._ledger, self._prices(), self._city()))
        except Exception:
            fixed_total = 0.0
        reserve = max(self.REPAY_KEEP_MIN, fixed_total) + self.REPAY_RESERVE_EXTRA
        spare = round(float(self._ledger.balance) - reserve, 2)
        if spare < self.REPAY_MIN * 2:
            return 0.0
        amount = round(min(owed, spare * 0.5, self.REPAY_DAY_MAX), 2)
        if amount < self.REPAY_MIN:
            return 0.0
        result = self.repay(amount)
        if not result.get("ok"):
            return 0.0
        self._state["last_repay_date"] = today
        self._save()
        logger.info("[amo_fin] 她还了他 %.2f，还欠 %.2f" %
                    (float(result.get("paid") or 0), float(result.get("remaining") or 0)))
        return float(result.get("paid") or 0)

    # ------------------------------------------------------------------
    # 和终端联动
    # ------------------------------------------------------------------

    COMPANION_NAMES = ("DeepSeek_Harness_Amo_Terminal", "deepseek_harness_amo_terminal",
                       "Astrbot_Amo_forever", "astrbot_plugin_amo_forever", "amo_forever")

    def _market_plugin(self):
        """找市场插件；没有就返回 None。"""
        try:
            for meta in self.context.get_all_stars():
                text = (str(getattr(meta, "name", "") or "") + " "
                        + str(getattr(meta, "module_path", "") or ""))
                if "Marketplace" not in text and "市场" not in text:
                    continue
                for attr in ("star_cls", "star", "instance"):
                    obj = getattr(meta, attr, None)
                    if obj is None:
                        continue
                    return obj() if isinstance(obj, type) else obj
        except Exception:
            return None
        return None

    def _groceries_closed(self) -> bool:
        market = self._market_plugin()
        checker = getattr(market, "groceries_open", None) if market is not None else None
        if not callable(checker):
            return False
        try:
            return not bool(checker())
        except Exception:
            return False

    def _companion(self):
        for name in self.COMPANION_NAMES:
            try:
                meta = self.context.get_registered_star(name)
            except Exception:
                meta = None
            star = self._instance(meta)
            if star is not None:
                return star
        try:
            for meta in self.context.get_all_stars():
                marker = ((getattr(meta, "name", "") or "") + " "
                          + (getattr(meta, "module_path", "") or "")).lower()
                if "amo_terminal" not in marker and "amo_forever" not in marker:
                    continue
                star = self._instance(meta)
                if star is not None:
                    return star
        except Exception:
            pass
        return None

    @staticmethod
    def _instance(meta):
        if meta is None:
            return None
        for attr in ("star_cls", "instance", "star", "plugin"):
            value = getattr(meta, attr, None)
            if value is not None:
                return value
        return None

    async def _report_to_companion_async(self) -> None:
        """异步路径专用：snapshot 里可能抓汇率/行情，必须丢线程池。"""
        await asyncio.to_thread(self._report_to_companion)

    def _report_to_companion(self) -> None:
        """把最新账本推给终端的状态里，让她说话时心里有数。"""
        companion = self._companion()
        if companion is None:
            return
        try:
            state = getattr(companion, "state", None)
            if state is None:
                return
            snap = self.snapshot(refresh=False)
            state.finance = {
                "balance": snap["balance"],
                "fixed_total": snap["fixed_total"],
                "anxiety": snap["anxiety"],
                "owed": snap["owed_to_user"],
                "month_spent": snap["month_spent"],
                "last_trade": getattr(self, "_last_trade", {}) or {},
            }
        except Exception as exc:
            logger.debug("[amo_fin] 上报终端失败: %s" % exc)

    # ------------------------------------------------------------------
    # 指令
    # ------------------------------------------------------------------

    @filter.command("money", alias={"钱包", "余额"})
    async def cmd_money(self, event: AstrMessageEvent):
        """/money：看她还有多少钱。"""
        snap = await asyncio.to_thread(self.snapshot)
        fixed = "、".join("%s %d" % (i["name"], i["amount"]) for i in snap["fixed"][:4])
        yield event.plain_result(
            "余额 %.2f｜储蓄 %.2f｜本月已花 %.2f\n固定支出 %.2f（%s）"
            % (snap["balance"], snap["savings"], snap["month_spent"],
               snap["fixed_total"], fixed or "无")
        )

    @filter.command("bill", alias={"账单"})
    async def cmd_bill(self, event: AstrMessageEvent):
        """/bill：最近 8 笔流水。"""
        items = self.recent(8)
        if not items:
            yield event.plain_result("还没有账。")
            return
        lines = []
        for item in reversed(items):
            mark = "-" if item.get("kind") in ("expense", "fixed", "repay") else "+"
            lines.append("%s %s%.2f %s" % (
                item.get("time", ""), mark, float(item.get("amount") or 0),
                item.get("reason", "")))
        yield event.plain_result("\n".join(lines))

    @filter.permission_type(filter.PermissionType.ADMIN)
    @filter.command("setmoney")
    async def cmd_setmoney(self, event: AstrMessageEvent, *args):
        """/setmoney <金额>：直接改余额（管理员）。"""
        if not args:
            yield event.plain_result("用法：/setmoney 5000")
            return
        try:
            value = float(args[0])
        except Exception:
            yield event.plain_result("金额要填数字。")
            return
        delta = round(value - self._ledger.balance, 2)
        self._ledger.balance = round(value, 2)
        self._log({"kind": "adjust", "amount": delta, "reason": "管理员调整",
                   "balance": self._ledger.balance})
        self._save()
        await self._report_to_companion_async()
        yield event.plain_result("余额已设为 %.2f" % self._ledger.balance)

    # ------------------------------------------------------------------
    # 面板
    # ------------------------------------------------------------------

    @staticmethod
    def _json(payload):
        if json_response is not None:
            try:
                return json_response(payload)
            except Exception:
                pass
        return payload

    @staticmethod
    def _fail(message):
        if error_response is not None:
            try:
                return error_response(message)
            except Exception:
                pass
        return {"code": 1, "message": message}

    # ------------------------------------------------------------------
    # 吃饭：报价 → 审批 → 扣款 → 记饱食度
    # ------------------------------------------------------------------
    # 挂载插件和终端都不许直接改饱食度，只能走 food_propose；钱只在账本里动。

    def _data(self):
        """找记忆库（饱食度、食材柜都在它那儿）。找不到返回 None。"""
        try:
            from . import link as _l
        except ImportError:
            import link as _l  # type: ignore
        try:
            return _l._find(getattr(self, "context", None),
                            _l.DATA_NAMES, _l.DATA_MARKERS, require_mem=True)
        except Exception:
            return None

    def _pantry_map(self) -> dict[str, float]:
        data = self._data()
        getter = getattr(data, "pantry", None) if data is not None else None
        if not callable(getter):
            return {}
        try:
            items = getter() or []
        except Exception:
            return {}
        out: dict[str, float] = {}
        for item in items:
            try:
                out[str(item.get("item"))] = float(item.get("qty") or 0)
            except Exception:
                continue
        return out

    def vitals(self) -> dict[str, Any]:
        """当前饱食度/水分（只读）。"""
        data = self._data()
        getter = getattr(data, "vitals", None) if data is not None else None
        if not callable(getter):
            return {}
        try:
            return getter() or {}
        except Exception:
            return {}

    def _groceries(self):
        """菜价/药价模块（Finance 自己的 groceries.py）。"""
        return getattr(_ledger_mod, "_groceries", lambda: None)()

    def market_today(self) -> dict[str, Any]:
        """今天的菜价：城市档位 × 季节 × 天气 × 节假日，同一天问几次都一样。"""
        module = self._groceries()
        if module is None:
            return {"ok": False, "reason": "没有菜价模块"}
        city = self._city()
        level = _ledger_mod.city_level(city)
        weather = ""
        try:
            companion = self._companion()
            state = getattr(companion, "state", None)
            weather = str(((getattr(state, "weather", None) or {}) or {}).get("text") or "")
        except Exception:
            weather = ""
        try:
            data = module.market_day(city_level=level, weather=weather)
        except Exception as exc:
            logger.debug("[amo_fin] 取菜价失败: %s" % exc)
            return {"ok": False, "reason": str(exc)}
        data["ok"] = True
        data["city"] = city
        return data

    def drug_price(self, key: str, channel: str = "药店") -> float:
        module = self._groceries()
        if module is None:
            return 0.0
        try:
            return float(module.drug_price(key, channel))
        except Exception:
            return 0.0

    def drugs_for(self, illness: str) -> list:
        module = self._groceries()
        if module is None:
            return []
        try:
            return module.drugs_for(illness)
        except Exception:
            return []

    def food_quote(self) -> dict[str, Any]:
        """现在能吃什么、多少钱、能回多少饱食度、自己做饭缺什么料。"""
        city = self._city()
        options = _ledger_mod.food_options(city, self._prices(), self._pantry_map())
        options["balance"] = round(self.balance(), 2)
        options["vitals"] = self.vitals()
        return options

    def food_buy(self, want: dict[str, Any], request_id: str = "") -> dict[str, Any]:
        """买菜：先算钱、扣到钱才往食材柜里放。"""
        if self._groceries_closed():
            return {"ok": False, "code": "market_closed",
                    "reason": "菜市场这个点关门了，只能点外卖"}
        city = self._city()
        total, items = _ledger_mod.grocery_cost(want or {}, city)
        if not items:
            return {"ok": False, "code": "bad_request", "reason": "没说要买什么"}
        rid = str(request_id or "").strip() or "food-buy-%d" % int(_now() // 60)
        result = self.charge(total, reason="买菜", payee="菜场", request_id=rid)
        if not result.get("ok"):
            return {
                "ok": False, "code": "no_money", "reason": "买菜的钱不够",
                "total": total, "items": items, "balance": round(self.balance(), 2),
                "short": round(float(result.get("short") or 0), 2),
            }
        data = self._data()
        stored = []
        adder = getattr(data, "pantry_add", None) if data is not None else None
        if callable(adder):
            for line in items:
                try:
                    adder(line["item"], line["qty"])
                    stored.append(line["item"])
                except Exception as exc:
                    logger.debug("[amo_fin] 食材入库失败 %s: %s" % (line.get("item"), exc))
        return {
            "ok": True, "total": total, "items": items, "stored": stored,
            "balance": round(self.balance(), 2),
            "pantry": self._pantry_map(),
        }

    def food_propose(self, name: str, method: str = "order",
                     request_id: str = "") -> dict[str, Any]:
        """进食提案（审批器）。

        - ``order``：买现成的，按物价表扣钱，再回记忆库加饱食度；
        - ``cook``：自己做饭，先看食材柜够不够，够了才扣食材、加饱食度（不再扣钱，
          食材的钱在买的时候已经付过）；
        - ``drink``：喝水/奶茶，加水分（奶茶顺带一点饱食度）；
        - ``grocery``：只买菜，等同 :meth:`food_buy`。

        余额不够一律返回 ``code="no_money"``，**不扣、不加**，让终端把它变成情绪。
        """
        dish = str(name or "").strip()
        if not dish:
            return {"ok": False, "code": "bad_request", "reason": "没说要吃什么"}
        try:
            self._apply_market_prices()
        except Exception:
            pass
        mode = str(method or "order").strip().lower()
        mode = {"eat": "order", "吃": "order", "做饭": "cook", "做": "cook",
                "喝": "drink", "喝水": "drink", "买": "grocery", "买菜": "grocery",
                "auto": "auto", "随便": "auto", "看情况": "auto"}.get(mode, mode)
        closed = self._groceries_closed()
        if closed and mode in ("grocery", "cook"):
            if mode == "cook" and dish in _ledger_mod.READY_FOODS:
                mode = "order"
                switched = "菜市场关门了，改点外卖"
            else:
                return {"ok": False, "code": "market_closed", "dish": dish,
                        "reason": "菜市场这个点关门了，只能点外卖"}
        if mode == "grocery":
            return self.food_buy({dish: 1.0}, request_id=request_id)

        city = self._city()
        data = self._data()
        weather = ""
        place = ""
        try:
            companion = self._companion()
            state = getattr(companion, "state", None)
            weather = str(((getattr(state, "weather", None) or {}) or {}).get("text") or "")
            activity = getattr(state, "activity", None) or {}
            if callable(getattr(state, "current_activity", None)):
                activity = state.current_activity() or activity
            place = str((activity or {}).get("place") or "")
        except Exception:
            weather = ""
            place = ""
        at_home = any(word in place for word in ("家", "小窝", "住处", "公寓", "宿舍", "卧室"))
        if mode == "auto" and dish in _ledger_mod.DRINKS:
            mode = "drink"
        switched = ""
        if mode == "auto":
            cookable = dish in _ledger_mod.RECIPES
            orderable = dish in _ledger_mod.READY_FOODS
            if not at_home and orderable:
                mode = "order"
                switched = "现在在外面（%s），点外卖" % (place or "外面")
            elif not at_home and cookable:
                return {"ok": False, "code": "not_home", "dish": dish,
                        "reason": "在外面做不了%s，得回家或点外卖" % dish,
                        "switched": "现在在外面（%s）" % (place or "外面")}
            elif cookable and orderable:
                cook_cost = _ledger_mod.recipe_cost(dish, city, weather)
                order_price = _ledger_mod.ready_price(dish, self._prices(), city)
                if order_price > 0 and cook_cost <= order_price:
                    mode = "cook"
                    switched = "今日菜价算下来，自己做约 %.1f 元，外卖 %.1f 元，自己做" % (
                        cook_cost, order_price)
                else:
                    mode = "order"
                    switched = "今日菜价算下来，自己做约 %.1f 元，外卖 %.1f 元，点外卖" % (
                        cook_cost, order_price)
            elif cookable:
                mode = "cook"
                switched = "外卖没有%s，自己做" % dish
            elif orderable:
                mode = "order"
            else:
                return {"ok": False, "code": "unknown", "reason": "菜单里没有这道菜"}
        if closed and mode == "cook":
            if dish in _ledger_mod.READY_FOODS:
                mode = "order"
                switched = "菜市场关门了，改点外卖"
            else:
                return {"ok": False, "code": "market_closed", "dish": dish,
                        "reason": "菜市场这个点关门了，只能点外卖"}
        if mode == "cook" and not at_home:
            return {"ok": False, "code": "not_home", "dish": dish,
                    "reason": "在外面做不了%s，得回家或点外卖" % dish,
                    "switched": "现在在外面（%s）" % (place or "外面")}
        if mode in ("cook", "order"):
            cookable = dish in _ledger_mod.RECIPES
            orderable = dish in _ledger_mod.READY_FOODS
            if mode == "cook" and cookable and orderable:
                cook_cost = _ledger_mod.recipe_cost(dish, city, weather)
                order_price = _ledger_mod.ready_price(dish, self._prices(), city)
                if order_price > 0 and order_price < cook_cost:
                    mode = "order"
                    switched = "做饭约 %.1f 元，外卖 %.1f 元，改点外卖" % (
                        cook_cost, order_price)
            elif mode == "order" and not orderable and cookable:
                if not at_home:
                    return {"ok": False, "code": "not_home", "dish": dish,
                            "reason": "外卖没有%s，在外面也做不了，得回家" % dish,
                            "switched": "现在在外面（%s）" % (place or "外面")}
                mode = "cook"
                switched = "外卖没有%s，改自己做" % dish
        cost = 0.0
        satiety = 0
        hydration = 0
        payee = "饭馆"
        reason = ""

        if mode == "drink":
            spec = _ledger_mod.DRINKS.get(dish)
            if spec is None:
                return {"ok": False, "code": "unknown", "reason": "没有这种喝的"}
            cost = _ledger_mod.drink_price(dish, self._prices(), city)
            hydration = int(spec.get("hydration") or 0)
            satiety = int(spec.get("satiety") or 0)
            payee = "小卖部" if cost > 0 else "家里"
            reason = "喝的：%s" % dish
        elif mode == "cook":
            spec = _ledger_mod.RECIPES.get(dish)
            if spec is None:
                return {"ok": False, "code": "unknown", "reason": "不会做这道菜"}
            pantry = self._pantry_map()
            missing = []
            for item, need in (spec.get("items") or {}).items():
                have = float(pantry.get(item, 0.0))
                if have + 1e-9 < float(need):
                    missing.append({"item": item, "need": round(float(need), 2),
                                    "have": round(have, 2)})
            if missing:
                want = {m["item"]: round(float(m["need"]) - float(m["have"]), 2)
                        for m in missing}
                grocery_cost = _ledger_mod.grocery_cost(want, city)[0]
                auto = True
                try:
                    auto = bool(self._cfg("auto_grocery", True))
                except Exception:
                    auto = True
                if auto:
                    # 缺什么顺路买什么：买齐再做饭，不再让她「先去买」等下一次
                    rid = "meal-grocery:%s:%d" % (dish, int(_now() // 86400))
                    try:
                        bought = self.food_buy(want, request_id=rid)
                    except Exception as exc:
                        logger.debug("[amo_fin] 自动补菜失败: %s" % exc)
                        bought = None
                    if not isinstance(bought, dict) or not bought.get("ok"):
                        return {"ok": False, "code": "need_grocery", "reason": "食材不够，买菜也没成",
                                "dish": dish, "switched": switched, "missing": missing,
                                "grocery": grocery_cost}
                    pantry = self._pantry_map()
                    left = []
                    for item, need in (spec.get("items") or {}).items():
                        if float(pantry.get(item, 0.0)) + 1e-9 < float(need):
                            left.append(item)
                    if left:
                        return {"ok": False, "code": "need_grocery", "reason": "补了菜还是不够",
                                "dish": dish, "switched": switched, "missing": missing,
                                "grocery": grocery_cost}
                    switched = ((switched + "；") if switched else "") + \
                        "缺的菜顺路买齐了（%.1f 元）" % float(bought.get("total") or 0)
                else:
                    return {"ok": False, "code": "need_grocery", "reason": "食材不够",
                            "dish": dish, "switched": switched, "missing": missing,
                            "grocery": grocery_cost}
            satiety = int(spec.get("satiety") or 0)
            payee = "家里"
            reason = "自己做饭：%s" % dish
        else:
            spec = _ledger_mod.READY_FOODS.get(dish)
            if spec is None:
                return {"ok": False, "code": "unknown", "reason": "没这道菜"}
            cost = _ledger_mod.ready_price(dish, self._prices(), city)
            satiety = int(spec.get("satiety") or 0)
            reason = "吃饭：%s" % dish

        rid = str(request_id or "").strip()
        if not rid:
            rid = "food-%s-%s-%d" % (mode, dish, int(_now() // 60))
        if cost > 0:
            result = self.charge(cost, reason=reason, payee=payee, request_id=rid)
            if not result.get("ok"):
                return {
                    "ok": False, "code": "no_money", "reason": "没钱了",
                    "dish": dish, "price": round(cost, 2),
                    "short": round(float(result.get("short") or 0), 2),
                    "balance": round(self.balance(), 2), "satiety": satiety,
                }

        if mode == "cook" and data is not None:
            taker = getattr(data, "pantry_take", None)
            if callable(taker):
                for item, need in (_ledger_mod.RECIPES.get(dish, {}).get("items") or {}).items():
                    try:
                        taker(item, float(need))
                    except Exception as exc:
                        logger.debug("[amo_fin] 扣食材失败 %s: %s" % (item, exc))

        after: dict[str, Any] = {}
        if data is None:
            # 2026-11-20：这一步以前是静默跳过的 —— 结果「自动喝水」返回 ok、水分一分没加。
            # 找不到记忆库必须吵一句，否则面板上的饱食度/水分永远是假的。
            logger.warning("[amo_fin] 没连上记忆库，这一顿的饱食度/水分没写进库（%s）" % dish)
        else:
            try:
                if satiety > 0:
                    after = data.eat(satiety, note=dish) or {}
                if hydration > 0:
                    after = data.drink(hydration, note=dish) or after
            except Exception as exc:
                logger.warning("[amo_fin] 记饱食度/水分失败（%s）: %s" % (dish, exc))

        return {
            "ok": True, "dish": dish, "method": mode,
            "price": round(cost, 2), "satiety": satiety, "hydration": hydration,
            "reason": reason, "balance": round(self.balance(), 2),
            "vitals": after, "pantry": self._pantry_map() if mode == "cook" else None,
            "switched": switched,
        }

    #: 只接受 POST 的写接口（读接口不套守卫，避免给面板轮询加开销）
    WRITE_PATHS = frozenset({
        "/bank", "/salary", "/borrow", "/assets", "/charge", "/income",
        "/food/propose", "/food/buy", "/trade",
        "/memory/search", "/memory/remember",
    })

    @staticmethod
    def _guard_has_action() -> bool:
        """这次请求是不是带写动作（action 参数）。

        面板的读请求是裸 GET，写请求才带 action；_web_guard 据此决定放不放行。
        """
        try:
            q = getattr(web_request, "query", None)
            if q:
                return bool(str(dict(q).get("action") or "").strip())
        except Exception:
            pass
        return False

    def _web_guard(self, handler):
        """写接口前置检查：只收 POST + 拒绝跨站来源。

        这不是鉴权（AstrBot 有自己的登录态），挡的是「浏览器带着登录态被
        <img src> / 链接预览 / 跨站表单顺手指到扣款接口」这类 CSRF。
        """
        async def wrapper(*args, **kwargs):
            method, site = "", ""
            try:
                if web_request is not None:
                    method = str(getattr(web_request, "method", "") or "").upper()
                    headers = getattr(web_request, "headers", None)
                    if headers is not None:
                        site = str(headers.get("sec-fetch-site") or "").strip().lower()
            except Exception:
                method, site = "", ""
            if method and method != "POST":
                # Amo（2026-12-03）：GET 只读必须放行——面板读数据用的就是 GET，
                # 之前一刀切「只收 POST」，结果 amo_fin 页面全是空的。带 action 的 GET 仍然拒绝。
                if not self._guard_has_action():
                    return await handler(*args, **kwargs)
                logger.warning("[amo_fin] 拒绝非 POST 的写操作：%s" % method)
                return {"code": 403, "message": "写操作只接受 POST"}
            if site == "cross-site":
                logger.warning("[amo_fin] 拒绝跨站写操作")
                return {"code": 403, "message": "拒绝跨站请求"}
            return await handler(*args, **kwargs)
        return wrapper

    async def api_memory_status(self):
        return self.memory_status()

    async def api_memory_search(self):
        body = await self._payload()
        query = str(body.get("query") or body.get("q") or "").strip()
        if not query:
            return {"ok": False, "items": [], "text": "", "reason": "query_required"}
        return await asyncio.to_thread(
            self.memory_search, query,
            int(body.get("limit") or 5),
            int(body.get("budget_chars") or 1200),
        )

    async def api_memory_remember(self):
        body = await self._payload()
        content = str(body.get("content") or body.get("text") or "").strip()
        if not content:
            return {"ok": False, "reason": "content_required"}
        metadata = body.get("metadata") if isinstance(body.get("metadata"), dict) else {}
        return await asyncio.to_thread(
            self.memory_remember, content,
            str(body.get("kind") or "MODULE_RESULT"),
            str(body.get("origin_id") or ""),
            metadata,
        )

    def _register_web_apis(self) -> None:
        routes = [
            ("/status", self.api_status, ["GET"]),
            ("/bank", self.api_bank, ["GET", "POST"]),
            ("/health", self.api_health, ["GET"]),
            ("/salary", self.api_salary, ["POST"]),
            ("/invest", self.api_invest, ["GET", "POST"]),
            ("/borrow", self.api_borrow, ["POST"]),
            ("/history", self.api_history, ["GET"]),
            ("/assets", self.api_assets, ["POST"]),
            ("/charge", self.api_charge, ["POST"]),
            ("/income", self.api_income, ["POST"]),
            ("/food/quote", self.api_food_quote, ["GET", "POST"]),
            ("/food/propose", self.api_food_propose, ["POST"]),
            ("/food/buy", self.api_food_buy, ["POST"]),
            ("/market", self.api_market, ["GET"]),
            ("/trade", self.api_trade, ["POST"]),
            ("/memory/status", self.api_memory_status, ["GET"]),
            ("/memory/search", self.api_memory_search, ["POST"]),
            ("/memory/remember", self.api_memory_remember, ["POST"]),
        ]
        for path, handler, methods in routes:
            if path in self.WRITE_PATHS:
                # 读写混用（声明了 GET）的接口保留 GET；守卫里只拦写动作
                if "GET" not in methods:
                    methods = ["POST"]
                handler = self._web_guard(handler)
            try:
                self.context.register_web_api("/" + PLUGIN_NAME + path, handler, methods, path)
            except TypeError:
                try:
                    self.context.register_web_api("/" + PLUGIN_NAME + path, methods, path, handler)
                except Exception as exc:
                    logger.warning("[amo_fin] 接口 %s 注册失败: %s" % (path, exc))
            except Exception as exc:
                logger.warning("[amo_fin] 接口 %s 注册失败: %s" % (path, exc))

    @staticmethod
    async def _payload() -> dict[str, Any]:
        if web_request is None:
            return {}
        try:
            raw = await web_request.json(default=None)
        except Exception:
            raw = None
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except Exception:
                raw = None
        return raw if isinstance(raw, dict) else {}

    # ------------------------------------------------------------------
    # 交易接口（POST /trade）：只有拿着 token 才能下单
    # ------------------------------------------------------------------

    async def api_trade(self):
        """下单：{"op": "sell"|"buy", "symbol": "AAPL", "qty": 10, "all_out": true}

        这是**模拟盘**（假钱、假持仓、记账本流水），和面板上点按钮是一回事，
        所以不再额外加令牌：AstrBot 自己的 WebUI 登录已经把整个
        ``/api/plug/<插件>/`` 前缀挡住了（没登录态一律「未授权」），
        和 ``/charge``、``/assets`` 这些写接口同一道门。
        """
        data = await self._payload()
        op = str(data.get("op") or "").strip().lower()
        symbol = str(data.get("symbol") or "").strip()
        try:
            qty = int(float(data.get("qty") or 0))
        except Exception:
            qty = 0
        all_out = bool(data.get("all_out"))
        try:
            budget = float(data.get("budget") or 0)
        except Exception:
            budget = 0.0
        if op == "sell":
            result = await asyncio.to_thread(self.invest_sell, symbol, qty, all_out)
        elif op == "buy":
            result = await asyncio.to_thread(self.invest_buy, symbol, qty, budget)
        elif op == "sell_all":
            results = []
            for code in list((self._positions() or {}).keys()):
                results.append(await asyncio.to_thread(self.invest_sell, code, 0, True))
            result = {"ok": all(r.get("ok") for r in results), "results": results}
        else:
            return self._fail("op 只能是 buy / sell / sell_all")
        if isinstance(result, dict) and result.get("ok") is False:
            return self._json({"code": 1, "message": result.get("reason") or "没成交",
                               "data": result})
        return self._json({"code": 0, "data": result})

    async def api_market(self):
        return self._json({"code": 0, "data": self.market_today()})

    async def api_food_quote(self):
        return self._json({"code": 0, "data": self.food_quote()})

    async def api_food_propose(self):
        payload = await self._payload()
        name = str(payload.get("name") or payload.get("dish") or "").strip()
        method = str(payload.get("method") or "order").strip()
        return self._json(self.food_propose(name, method,
                                           str(payload.get("request_id") or "")))

    async def api_food_buy(self):
        payload = await self._payload()
        want = payload.get("items") if isinstance(payload.get("items"), dict) else None
        if not want:
            name = str(payload.get("item") or "").strip()
            if not name:
                return self._json({"ok": False, "code": "bad_request", "reason": "没说要买什么"})
            try:
                qty = float(payload.get("qty") or 1)
            except (TypeError, ValueError):
                qty = 1.0
            want = {name: qty}
        return self._json(self.food_buy(want, str(payload.get("request_id") or "")))

    def _sync_config(self) -> None:
        """AstrBot 原生设置页改完，把配置文件的新值并进内存（面板与接口立刻一致）。"""
        try:
            _config_watch.reload_if_changed(self.config, logger)
        except Exception as exc:
            logger.debug("[config] 同步配置文件失败: %s" % exc)

    async def api_health(self):
        """我自己连没连上终端/记忆库。面板顶部那一行就看这个。"""
        self._sync_config()
        return self._json({"code": 0, "data": _link_probe(self)})

    def _bank_live(self):
        """银行实时业务层：账户/存款/授信/放款/还款。"""
        try:
            from . import bank_live as _bl  # type: ignore
            return _bl
        except Exception:
            pass
        try:
            import bank_live as _bl  # type: ignore
            return _bl
        except Exception:
            return None

    def _bank_mod(self):
        """银行数据层（bank.py，跟着插件走）。"""
        try:
            from . import bank as _b  # type: ignore
            return _b
        except Exception:
            pass
        try:
            import bank as _b  # type: ignore
            return _b
        except Exception:
            pass
        try:
            import importlib.util as _ilu
            path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "bank.py")
            spec = _ilu.spec_from_file_location("amo_bank_fin", path)
            mod = _ilu.module_from_spec(spec)
            spec.loader.exec_module(mod)  # type: ignore[union-attr]
            return mod
        except Exception as exc:
            logger.debug("[amo_fin] 银行数据层加载失败: %s" % exc)
            return None

    def _book_path(self):
        """账本路径：优先用插件自己的 data_dir，拿不到再退回 plugin_data。"""
        try:
            base = self._data_dir()
        except Exception:
            base = ""
        if not base:
            base = "/AstrBot/data/plugin_data/DeepSeek_Harness_Amo_Finance"
        return os.path.join(base, "book.json")

    def _sync_loaded(self):
        """确保账本已经读进内存（self._ledger / self._state / self._history）。"""
        if getattr(self, "_ledger", None) is None:
            try:
                self._load()
            except Exception:
                pass

    def _load_book(self):
        """给只读用途：插件内存里那份账本的 dict 视图。"""
        self._sync_loaded()
        return {
            "ledger": {
                "balance": self._ledger.balance,
                "savings": self._ledger.savings,
                "saving_rate": 1.5,
                "own_car_full": bool(self._state.get("own_car_full")),
                "own_house_full": bool(self._state.get("own_house_full")),
                "car_desc": str(self._state.get("persona_car") or "宝马A8·贵A·00008"),
                "house_desc": str(self._state.get("persona_house") or "云顶山庄·沈家庄园"),
            },
            "state": self._state,
            "history": list(self._history),
        }

    def _save_book(self, book):
        """把 dict 写回插件自己的账本并落盘（只动这几个字段，不再整份覆盖）。"""
        self._sync_loaded()
        led = (book or {}).get("ledger") or {}
        if "balance" in led:
            self._ledger.balance = round(float(led["balance"] or 0), 2)
        if "savings" in led:
            self._ledger.savings = round(float(led["savings"] or 0), 2)
        for k in ("own_car_full", "own_house_full"):
            if k in led:
                self._state[k] = bool(led[k])
        self._save()
        return True

    def _stocks_data(self, book=None):
        """股票：直接用插件自带的行情与持仓（腾讯/大A 实时价、浮盈浮亏）。"""
        rows = []
        try:
            sm = self.invest_summary(refresh=True)
        except Exception as exc:
            logger.debug("[amo_fin] 取行情失败: %s" % exc)
            sm = {}
        try:
            rows.append({"name": "总市值", "code": "", "price": 0,
                         "shares": 0, "value": round(float(sm.get("total_value") or 0), 2),
                         "pnl": round(float(sm.get("total_pnl") or 0), 2),
                         "category": "股票", "source": "bank", "summary": True})
            _pct = sm.get("total_pnl_pct")
            rows.append({"name": "浮动盈亏", "code": "", "price": 0,
                         "shares": 0, "value": round(float(sm.get("total_pnl") or 0), 2),
                         "pnl": round(float(sm.get("total_pnl") or 0), 2),
                         "pnl_pct": _pct,
                         "category": "股票", "source": "bank", "summary": True})
            if sm.get("equity") is not None:
                rows.append({"name": "总权益", "code": "", "price": 0, "shares": 0,
                             "value": round(float(sm.get("equity") or 0), 2), "pnl": 0,
                             "category": "股票", "source": "bank", "summary": True})
        except Exception:
            pass
        for pos in (sm.get("positions") or []):
            qty = int(pos.get("qty") or 0)
            if qty <= 0:
                continue
            rows.append({
                "name": pos.get("name") or pos.get("symbol") or "",
                "code": pos.get("symbol") or "",
                "price": round(float(pos.get("last") or 0), 2),
                "shares": qty,
                "value": round(float(pos.get("value") or 0), 2),
                "cost": round(float(pos.get("cost") or 0), 2),
                "pnl": round(float(pos.get("pnl") or 0), 2),
                "pnl_pct": pos.get("pnl_pct"),
                "currency": pos.get("currency") or "CNY",
                "category": "股票", "source": "bank",
            })
        return rows

    def _trade(self, code, shares, side="buy"):
        """买卖走插件自己的投资接口（腾讯/大A 都能下），失败退回本地账本。"""
        shares = max(1, int(shares or 0))
        name = str(code or "").strip()
        if not name:
            return {"ok": False, "msg": "要买哪只？"}
        try:
            if side == "buy":
                res = self.invest_buy(name, qty=shares)
            else:
                res = self.invest_sell(name, qty=shares)
            if isinstance(res, dict) and res.get("ok"):
                self._save()
                return {"ok": True, "msg": res.get("reason") or res.get("msg") or "%s %s %d 股" % (side, name, shares),
                        "balance": self._ledger.balance}
            if isinstance(res, dict) and res.get("reason"):
                return {"ok": False, "msg": res.get("reason")}
        except Exception as exc:
            logger.debug("[amo_fin] invest_%s 失败: %s" % (side, exc))
        # 兜底：旧逻辑（只动账本与 state.stocks）
        b = self._bank_mod()
        st_ = b.stock(name) if b is not None else None
        if not st_:
            return {"ok": False, "msg": "行情里没有这只"}
        price = float(st_["price"])
        amount = round(price * shares, 2)
        led, state, hist = self._ledger, self._state, self._history
        held = state.setdefault("stocks", {})
        if side == "buy":
            if led.balance < amount:
                return {"ok": False, "msg": "钱包不够：要 %.2f" % amount}
            led.balance = round(led.balance - amount, 2)
            held[st_["code"]] = int(held.get(st_["code"]) or 0) + shares
        else:
            have = int(held.get(st_["code"]) or 0)
            if have < shares:
                return {"ok": False, "msg": "只持有 %d 股" % have}
            led.balance = round(led.balance + amount, 2)
            held[st_["code"]] = have - shares
        hist.append({"kind": "expense" if side == "buy" else "income", "amount": amount,
                     "reason": "%s %s %d 股" % ("买入" if side == "buy" else "卖出", st_["name"], shares),
                     "time": time.strftime("%m-%d %H:%M"), "ts": time.time(), "balance": led.balance})
        del hist[:-HISTORY_LIMIT]
        self._save()
        return {"ok": True, "msg": "%s %s %d 股" % (side, st_["name"], shares), "balance": led.balance}

    def _ensure_income(self):
        """工资与年度分红入账（走插件自己的账本，一个月/一年各一次）。"""
        try:
            import time as _time
            self._sync_loaded()
            led, st, hist = self._ledger, self._state, self._history
            month = _time.strftime("%Y-%m")
            changed = False
            def _push(amount, reason):
                hist.append({"kind": "income", "amount": round(amount, 2), "reason": reason,
                             "time": _time.strftime("%m-%d %H:%M"), "ts": _time.time(),
                             "balance": led.balance})
                del hist[:-HISTORY_LIMIT]
            if st.get("last_salary_month") != month:
                salary = float(st.get("salary_persona") or 150000)
                net = round(salary * 0.78, 2)
                led.balance = round(led.balance + net, 2)
                st["salary_persona"] = salary
                _push(net, "本月工资（税后）")
                st["last_salary_month"] = month
                changed = True
            if not st.get("dividend_paid"):
                div = 40000000.0
                led.balance = round(led.balance + div, 2)
                _push(div, "智慧幻方科技集团 2026 年度分红（持股 35%）")
                st["dividend_paid"] = True
                changed = True
            if changed:
                self._save()
                logger.info("[amo_fin] 入账完成，余额 %.2f" % led.balance)
        except Exception as exc:
            logger.debug("[amo_fin] 入账失败: %s" % exc)

    def bank_data(self) -> dict:
        """给面板用的银行数据：总览 / 部门 / 对公 / 对私 / 利率 / 信贷。"""
        b = self._bank_mod()
        if b is None:
            return {"sections": [], "items": {}, "counts": {}}
        prof = b.profile()
        defs = b.departments()
        items = {}
        sections = []

        overview = [
            {"name": "总资产", "price": prof["assets"], "unit": "亿元", "note": "%s · %d 年" % (prof["type"], prof["since"])},
            {"name": "存款余额", "price": prof["deposits"], "unit": "亿元", "note": "个人与对公合计"},
            {"name": "贷款余额", "price": prof["loans"], "unit": "亿元", "note": "不良率 %.2f%%" % prof["npl"]},
            {"name": "网点", "price": prof["branches"], "unit": "个", "note": "员工 %d 人" % prof["staff"]},
            {"name": "集团授信", "price": b.GROUP_CREDIT["line"], "unit": "万元",
             "note": "已用 %.0f 万 · 利率 %.2f%%" % (b.GROUP_CREDIT["used"], b.GROUP_CREDIT["rate"])},
            {"name": "授信可用", "price": b.GROUP_CREDIT["line"] - b.GROUP_CREDIT["used"], "unit": "万元",
             "note": "流动/固贷/银承都能用"},
        ]
        for x in overview:
            x.update({"category": "总览", "source": "bank"})
        items["group"] = overview
        sections.append({"id": "group", "title": "经营总览", "count": len(overview), "items": overview})

        depts = []
        for d in defs:
            depts.append({"name": d["name"], "price": d["headcount"], "unit": "人",
                          "note": "%s · %s" % (d["head"], d["duty"]), "category": "部门",
                          "head": d["head"], "kpi": d["kpi"], "duty": d["duty"], "source": "bank"})
        items["departments"] = depts
        sections.append({"id": "departments", "title": "总行架构 · %d 个部门" % len(depts),
                         "count": len(depts), "items": depts})

        corp = []
        for p_ in b.products("corporate"):
            corp.append({"name": p_["name"], "price": 0, "unit": "",
                         "note": "%s · %s · %s｜%s" % (p_["limit"], p_["term"], p_["rate"], p_["need"]),
                         "category": "对公", "source": "bank"})
        items["corporate"] = corp
        sections.append({"id": "corporate", "title": "对公产品 · %d 个" % len(corp),
                         "count": len(corp), "items": corp})

        retail = []
        for p_ in b.products("retail"):
            retail.append({"name": p_["name"], "price": 0, "unit": "",
                           "note": "%s · %s · %s｜%s" % (p_["limit"], p_["term"], p_["rate"], p_["note"]),
                           "category": "对私", "source": "bank"})
        items["retail"] = retail
        sections.append({"id": "retail", "title": "对私产品 · %d 个" % len(retail),
                         "count": len(retail), "items": retail})

        rates = []
        for k, v in b.rates().items():
            rates.append({"name": k, "price": v, "unit": "%", "note": "年化",
                          "category": "利率", "source": "bank"})
        items["rates"] = rates
        sections.append({"id": "rates", "title": "利率表 · %d 项" % len(rates),
                         "count": len(rates), "items": rates})

        risk = []
        for k, v in b.RISK.items():
            risk.append({"name": k, "price": 0, "unit": "", "note": str(v),
                         "category": "风控", "source": "bank"})
        items["risk"] = risk
        sections.append({"id": "risk", "title": "风控口径", "count": len(risk), "items": risk})

        # 她自己的私人资产（读本插件的账本）
        private = []
        try:
            import json as _json
            import glob as _glob
            _path = None
            _cands = _glob.glob("/AstrBot/data/plugin_data/*Amo_Finance/book.json")
            # 优先读本插件目录（DeepSeek_Harness_Amo_Finance），别读到旧的 Astrbot_Amo_Finance
            _cands = sorted(_cands, key=lambda x: 0 if "DeepSeek_Harness" in x else 1)
            _cands.append(self._book_path())
            for _cand in _cands:
                if _cand and os.path.exists(_cand):
                    _path = _cand
                    break
            if _path is None:
                raise RuntimeError("book.json 没找到")
            with open(_path, encoding="utf-8") as _f:
                _book = _json.load(_f) or {}
            _led = _book.get("ledger") or {}
            _state = _book.get("state") or {}
            def _n(v):
                try:
                    return round(float(v or 0), 2)
                except Exception:
                    return 0.0
            private = [
                {"name": "现金", "price": _n(_led.get("balance")), "unit": "元",
                 "note": "钱包里能动的", "category": "私人", "source": "bank"},
                {"name": "储蓄", "price": _n(_led.get("savings") or _led.get("saving")), "unit": "元",
                 "note": "年化 %.1f%%" % _n(_led.get("saving_rate") or 1.5),
                 "category": "私人", "source": "bank"},
                {"name": "车子", "price": 0, "unit": "",
                 "note": "%s（%s）" % (_led.get("car_desc") or "宝马A8·贵A·00008",
                                      "全款" if (_led.get("own_car_full") or _state.get("persona_car")) else "按揭"),
                 "category": "私人", "source": "bank"},
                {"name": "房子", "price": 0, "unit": "",
                 "note": "%s（%s）" % (_led.get("house_desc") or "云顶山庄·沈家庄园",
                                      "全款" if (_led.get("own_house_full") or _state.get("persona_house")) else "按揭"),
                 "category": "私人", "source": "bank"},
            ]
        except Exception as exc:
            logger.debug("[amo_fin] 读私人账本失败: %s" % exc)
        _book = self._load_book()
        stocks = self._stocks_data(_book)
        items["stocks"] = stocks
        sections.append({"id": "stocks", "title": "股票 · %d 只" % len(stocks),
                         "count": len(stocks), "items": stocks})

        bills = []
        for h in reversed((_book.get("history") or [])[-60:]):
            kind = str(h.get("kind") or "expense")
            income = kind in ("income", "interest")
            note = "%s %s" % (h.get("time") or "", h.get("reason") or "")
            if h.get("payee"):
                note += "·" + str(h.get("payee"))
            bills.append({"name": h.get("time") or "", "price": h.get("amount") or 0,
                          "unit": "元", "note": note.strip(),
                          "sign": "+" if income else "-",
                          "category": "账单", "source": "bank"})
        for o in reversed((_book.get("orders") or [])[-40:]):
            note = "%s %s" % (o.get("ts", ""), o.get("note", ""))
            income = str(o.get("note") or "").startswith("卖出")
            bills.append({"name": o.get("ts", ""), "price": o.get("amount") or 0, "unit": "元",
                          "note": note.strip(), "sign": "+" if income else "-",
                          "category": "账单", "source": "bank"})
        items["bills"] = bills
        sections.append({"id": "bills", "title": "账单 · %d 条" % len(bills),
                         "count": len(bills), "items": bills})

        if not private:
            private = [
                {"name": "现金", "price": 0, "unit": "元", "note": "账本没读到",
                 "category": "私人", "source": "bank"},
                {"name": "储蓄", "price": 0, "unit": "元", "note": "账本没读到",
                 "category": "私人", "source": "bank"},
            ]
        items["private"] = private
        sections.append({"id": "private", "title": "她的私人资产", "count": len(private),
                         "items": private})

        return {"sections": sections, "items": items,
                "counts": {k: len(v) for k, v in items.items()},
                "bank": {"name": prof["name"], "president": prof["president"], "note": prof["note"]}}

    async def api_bank(self):
        """银行面板的数据与动作。

        action=credit 时用 amount/months/kind/debt/collateral 试算一笔企业贷。
        """
        params = {}
        try:
            if web_request is not None and hasattr(web_request, "query"):
                params.update(dict(web_request.query))
        except Exception:
            pass
        try:
            body = await self._payload()
            if isinstance(body, dict):
                params.update(body)
        except Exception:
            pass
        action = str(params.get("action") or "").strip().lower()
        b = self._bank_mod()
        if b is None:
            return self._json({"code": 1, "msg": "银行数据层没加载上"})
        if action == "owned":
            book = self._load_book()
            led = book.setdefault("ledger", {})
            for key, flag in (("own_car_full", "car"), ("own_house_full", "house")):
                val = params.get(flag)
                if val is not None:
                    led[key] = str(val).lower() in ("1", "true", "on", "yes", "是")
            self._save_book(book)
            return self._json({"code": 0, "data": {
                "ok": True,
                "car": bool(led.get("own_car_full")),
                "house": bool(led.get("own_house_full")),
                "msg": "车子：%s；房子：%s" % (
                    "全款" if led.get("own_car_full") else "按揭",
                    "全款" if led.get("own_house_full") else "按揭")}})

        if action in ("buy", "sell"):
            res = self._trade(params.get("code"), params.get("shares") or 100, action)
            return self._json({"code": 0, "data": res})

        live = self._bank_live()
        data_dir = self._data_dir()
        if action in ("open_account", "account"):
            res = live.open_account(data_dir, str(params.get("owner") or "阿墨"), str(params.get("kind") or "个人结算账户")) if live else {"ok": False, "reason": "实时银行层未加载"}
            return self._json({"code": 0 if res.get("ok") else 1, "data": res})
        if action == "deposit":
            try: amount = float(params.get("amount") or 0)
            except Exception: amount = 0
            res = live.deposit(data_dir, str(params.get("owner") or "阿墨"), amount, str(params.get("term") or "活期")) if live else {"ok": False, "reason": "实时银行层未加载"}
            return self._json({"code": 0 if res.get("ok") else 1, "data": res})
        if action in ("loan_apply", "loan"):
            try:
                amount = float(params.get("amount") or 0); months = int(float(params.get("months") or 12))
                debt = float(params.get("debt") or 52); cover = float(params.get("collateral") or 1.2)
            except Exception:
                return self._json({"code": 1, "msg": "参数不对"})
            res = live.apply_loan(data_dir, str(params.get("borrower") or "智慧幻方科技集团"), amount, months,
                                  str(params.get("kind") or "流动资金贷款"), debt, cover) if live else {"ok": False, "reason": "实时银行层未加载"}
            return self._json({"code": 0 if res.get("ok") else 1, "data": res})
        if action == "loan_disburse":
            res = live.disburse(data_dir, str(params.get("loan_id") or "")) if live else {"ok": False, "reason": "实时银行层未加载"}
            return self._json({"code": 0 if res.get("ok") else 1, "data": res})
        if action == "loan_repay":
            try: amount = float(params.get("amount") or 0)
            except Exception: amount = 0
            res = live.repay(data_dir, str(params.get("loan_id") or ""), amount) if live else {"ok": False, "reason": "实时银行层未加载"}
            return self._json({"code": 0 if res.get("ok") else 1, "data": res})
        if action == "credit":
            try:
                amount = float(params.get("amount") or 0)
                months = int(float(params.get("months") or 12))
                kind = str(params.get("kind") or "流动资金贷款")
                debt = float(params.get("debt") or 52)
                cover = float(params.get("collateral") or 1.2)
            except Exception:
                return self._json({"code": 1, "msg": "参数不对"})
            res = b.credit_apply(amount, months, kind, debt, cover)
            return self._json({"code": 0, "data": res})
        data = self.bank_data()
        if live:
            data["live"] = live.snapshot(data_dir)
        return self._json({"code": 0, "data": data})

    async def api_status(self):
        self._sync_config()
        self.ensure_tick_task()
        snap = await asyncio.to_thread(self.snapshot)
        return self._json({"code": 0, "data": {
            "name": PLUGIN_NAME, "version": PLUGIN_VERSION, "display_name": DISPLAY_NAME,
            "link": _link_probe(self),
            "city": snap["city"], "city_level": snap["city_level"],
            "balance": snap["balance"], "savings": snap["savings"],
            "owed_to_user": snap["owed_to_user"],
            "month_spent": snap["month_spent"], "month_income": snap["month_income"],
            "fixed": snap["fixed"], "fixed_total": snap["fixed_total"],
            "anxiety": snap["anxiety"], "own_house": snap["own_house"],
            "own_car": snap["own_car"],
            "house_kind": snap.get("house_kind"), "house_desc": snap.get("house_desc"),
            "house_rent": snap.get("house_rent"), "mortgage": snap.get("mortgage"),
            "car_kind": snap.get("car_kind"), "car_desc": snap.get("car_desc"),
            "car_rent": snap.get("car_rent"), "car_loan": snap.get("car_loan"),
            "persona_car": str(self._state.get("persona_car") or ""),
            "persona_house": str(self._state.get("persona_house") or ""),
            "salary": snap.get("salary") or self.salary_info(),
            "invest": snap.get("invest") or {},
            "borrow": snap.get("borrow") or self.borrow_info(),
            "gift": snap.get("gift") or {},
            "repay": snap.get("repay") or {},
            "savings_rate": self.savings_rate(),
            "auto_repay": self.auto_repay_enabled(),
            "uptime": int(_now() - self._started_at),
        }})

    async def api_salary(self):
        """读/改月薪。改了就按手动设置算，不再跟人格或城市平均。"""
        data = await self._payload()
        if "salary" in data:
            try:
                gross = float(data.get("salary") or 0)
            except (TypeError, ValueError):
                return self._json({"code": 1, "message": "月薪要是数字"})
            result = self.set_salary(gross, source="manual")
            if not result.get("ok"):
                return self._json({"code": 1, "message": result.get("reason") or "设置失败"})
        return self._json({"code": 0, "data": self.salary_info()})

    async def api_invest(self):
        """持仓与盈亏。带 ``refresh=1`` 会强制拉一次行情。"""
        data = await self._payload()
        force = bool(data.get("refresh"))
        invest = await asyncio.to_thread(self.invest_summary, force)
        return self._json({"code": 0, "data": invest})

    async def api_history(self):
        return self._json({"code": 0, "data": {"items": self.recent(100)}})

    async def api_assets(self):
        """资产登记：有没有房、有没有车、有没有贷款。"""
        data = await self._payload()
        if "own_house" in data:
            self._ledger.own_house = bool(data["own_house"])
        if "own_car" in data:
            self._ledger.own_car = bool(data["own_car"])
        # 月供/租金不再由面板填写：按工资+城市自动规划（全款=自，没勾=租/贷）
        if "savings" in data:
            try:
                self._ledger.savings = round(float(data["savings"]), 2)
            except Exception:
                pass
        try:
            plan_assets(self._ledger, self._city(), self._salary_net(),
                        force=("own_house" in data or "own_car" in data),
                        persona_car=str(self._state.get("persona_car") or ""),
                        persona_house=str(self._state.get("persona_house") or ""))
        except Exception as exc:
            logger.debug("[amo_fin] 房车重新规划失败: %s" % exc)
        self._save()
        await self._report_to_companion_async()
        snap = await asyncio.to_thread(self.snapshot)
        return self._json({"code": 0, "data": snap})

    async def api_charge(self):
        data = await self._payload()
        try:
            amount = float(data.get("amount") or 0)
        except Exception:
            return self._fail("金额格式不对")
        result = self.charge(
            amount,
            reason=str(data.get("reason") or ""),
            payee=str(data.get("payee") or ""),
            from_savings=bool(data.get("from_savings")),
            request_id=str(data.get("request_id") or ""),
        )
        await self._report_to_companion_async()
        return self._json({"code": 0, "data": result})

    async def api_borrow(self):
        """她开口要钱：{amount, kind: transfer|red}。算欠款，不算收入。"""
        data = await self._payload()
        try:
            amount = float(data.get("amount") or 0)
        except (TypeError, ValueError):
            return self._fail("金额格式不对")
        result = self.borrow(amount, kind=str(data.get("kind") or "transfer"),
                             from_user=str(data.get("from_user") or ""))
        if not result.get("ok"):
            return self._json({"code": 1, "message": result.get("reason") or "借不了",
                               "data": result})
        await self._report_to_companion_async()
        return self._json({"code": 0, "data": result})

    async def api_income(self):
        data = await self._payload()
        try:
            amount = float(data.get("amount") or 0)
        except Exception:
            return self._fail("金额格式不对")
        result = self.income(amount, reason=str(data.get("reason") or ""),
                             source=str(data.get("source") or ""))
        await self._report_to_companion_async()
        return self._json({"code": 0, "data": result})

    # ------------------------------------------------------------------

    async def terminate(self) -> None:
        self._save()

