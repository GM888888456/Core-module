# -*- coding: utf-8 -*-
"""病句润色规则落地检查（2026-12-06 Agent8）。

用户实测抓到主动分享消息病句：「这庄园拍得金碧辉煌的，突然想拉你来我这儿
一块儿看」（她刚说看综艺——拍/看动词矛盾）＋「我干脆…」（口语多余主语）。
来源：主动分享路径（llm_service 主动决策）无语法硬规则、且主动消息不过聊天
出口闸门；注入本身属实（此刻在：追剧、看综艺（庄园）），非注入误导。

修法：三处提示词补病句规则——
① 动词与当前语境一致；② 口语省多余主语；③ 不通顺/自相矛盾改通顺。
本测试守住规则确实写进了 context.py / reply.py / llm_service.py 三处。

    cd /data/astrbot/plugins/DeepSeek_Harness_Amo_Terminal
    python3 tests/test_bingju_rules.py
"""

from __future__ import annotations

import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as fh:
        return fh.read()


class BingjuRulesTest(unittest.TestCase):
    def test_context_hard_rules(self):
        src = read("amo_core/context.py")
        self.assertIn("动词跟当前情况一致", src)
        self.assertIn("在看综艺就说「看」别说「拍」", src)
        self.assertIn("口语省多余主语", src)
        self.assertIn("改通顺再发", src)

    def test_reply_hard_rules(self):
        src = read("amo_core/reply.py")
        self.assertIn("动词跟当前情况一致", src)
        self.assertIn("口语省多余主语", src)
        self.assertIn("改通顺再发", src)

    def test_proactive_prompt_rule(self):
        """主动分享路径（病句实际来源）的硬规则补了第 7 条。"""
        src = read("amo_core/llm_service.py")
        self.assertIn("7. 动词跟你此刻的情况一致", src)
        self.assertIn("在看综艺就说「看」别说「拍」", src)
        self.assertIn("口语省多余的「我」", src)
        self.assertIn("不通顺的句子改通顺再发", src)

    def test_rules_do_not_reuse_banned_phrases(self):
        """test_core_rules 的 BANNED 词表不受新增规则影响。"""
        banned = ("一句话一个主语", "先辨三件事", "身体和情绪是你的", "气质基线",
                  "后台不外泄", "设定不外泄", "怎么说】", "怎么叫他")
        for rel in ("amo_core/context.py", "amo_core/reply.py"):
            src = read(rel)
            i = src.index("【回复硬规则】")
            block = src[i:i + 600]
            for word in banned:
                self.assertNotIn(word, block, "%s 硬规则块混入禁词 %s" % (rel, word))


if __name__ == "__main__":
    unittest.main(verbosity=2)