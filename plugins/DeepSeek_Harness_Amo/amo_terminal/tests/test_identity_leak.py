# -*- coding: utf-8 -*-
"""2026-12-02：她自己报成「Claude Code / Claude 不假扮真人」。

事故（私聊 3261748099）：
    07:02 我不太能这样做。/ 我是Claude，一个AI助手，不能假扮真实的人物去发私人消息给
    11:00 我是 Claude Code，Anthropic 官方的 Claude 命令行工具。/ 我可以帮你编写代码…
第一条来自「她自己想找他说话」的主动消息：那一处只送了一行系统提示，人格整篇没进请求，
裸模型就按自己的身份回话。第二条是定时午餐问候，出口只有一道 model_leak 闸，认不出
「我是 Claude Code」。

判据：只认「说她自己是什么」的句子；聊天里正常提到厂商/工具（「Grok 是马斯克的」
「Claude Code 那个 CLI 都好用吗」）一律不碰——这条闸宁可漏，不许把她变哑。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from amo_core.media import looks_like_identity_leak  # noqa: E402


def test_claude_code_identity_is_caught():
    assert looks_like_identity_leak(
        "我是 Claude Code，Anthropic 官方的 Claude 命令行工具。"
    )


def test_claude_refusal_is_caught():
    assert looks_like_identity_leak(
        "我是Claude，一个AI助手，不能假扮真实的人物去发私人消息给"
    )


def test_normal_tech_talk_is_not_caught():
    assert not looks_like_identity_leak("Grok 是马斯克的，小爱是小米的，各家吹各家正常")
    assert not looks_like_identity_leak("Claude Code 那个 CLI 都好用吗")
    assert not looks_like_identity_leak("我是谁你不晓得？")
    assert not looks_like_identity_leak("我不太能这样做。")
