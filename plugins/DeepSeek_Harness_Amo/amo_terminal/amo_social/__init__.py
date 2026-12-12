# -*- coding: utf-8 -*-
"""Amo 社交身份与 QQ 空间（独立子包）。

设计口径（开发方案 V1.0）：

- 身份以本地 SQLite 为准，不靠模型猜；
- 只提供能力（解析 / 写入 / 记录），不替换现有受话判定；
- QQ 空间只经过 QZoneAdapter 一层，action 名与参数照 NapCat 实际实现；
- 本包 import 时不碰 astrbot，宿主机可以直接跑测试。

对外门面是 ``amo_social.core.SocialCore``，由插件懒加载。
"""

from __future__ import annotations

__version__ = "1.0.0"

__all__ = ["__version__"]
