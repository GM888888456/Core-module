# -*- coding: utf-8 -*-
"""_scrub_conversation_speak 的单元测试（AstrBot 4.30 事件溯源会话库适配）。

2026-12-07：旧实现查 conversations 表，AstrBot 4.30 起该表没了
（conversations_v3 + conversation_events），每条消息后刷
「no such table: conversations」。本测试直接抽取 main.py 里的真实函数
（ast 提取，不依赖 astrbot），用临时库验证：
  1) 新库：context.rebased 基线 + message.appended 尾巴都被擦，
     user/turn.finished 事件不动，payload 仍是合法 JSON；
  2) 新库无基线（只有 appended）：全部 appended 被擦；
  3) 旧库（conversations 表）：原逻辑不变（字符串双过滤/列表只过滤协议行）；
  4) 空库（两表都没有）：静默跳过，不抛异常；
  5) umo 不存在：无操作；
  6) 幂等：连跑两遍，第二遍无改动。

跑法：python3 tests/test_scrub_conversation_speak.py
"""
import ast
import json
import os
import re
import sqlite3
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAIN_PY = os.path.join(ROOT, "main.py")

PASSED = []


def _check(name, cond, detail=""):
    if cond:
        PASSED.append(name)
        print("  ok  %s" % name)
    else:
        print("  FAIL %s %s" % (name, detail))
        sys.exit(1)


def load_functions():
    """从 main.py 抽出 _scrub_message_content_in_place 与
    HumanCorePlugin._scrub_conversation_speak 的真实源码并 exec。"""
    tree = ast.parse(open(MAIN_PY, encoding="utf-8").read())
    helper = next(n for n in tree.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "_scrub_message_content_in_place")
    cls = next(n for n in tree.body
               if isinstance(n, ast.ClassDef) and n.name == "HumanCorePlugin")
    method = next(n for n in cls.body
                  if isinstance(n, ast.FunctionDef)
                  and n.name == "_scrub_conversation_speak")
    mod = ast.Module(body=[helper, method], type_ignores=[])
    ns = {"os": os, "logger": type("L", (), {"debug": staticmethod(lambda *a: None)})()}
    exec(compile(mod, "<extracted>", "exec"), ns)
    return ns["_scrub_message_content_in_place"], ns["_scrub_conversation_speak"]


def make_new_db(path, umo="aiocqhttp:FriendMessage:123", with_base=True):
    """新架构库：conversations_v3 + conversation_events。"""
    con = sqlite3.connect(path)
    con.execute("create table conversations_v3 (id integer primary key, "
                "conversation_id varchar, platform_id varchar, umo varchar, "
                "title varchar, persona_id varchar)")
    con.execute("create table conversation_events (conversation_ref integer, "
                "seq integer, event_id varchar, type varchar, version integer, "
                "payload text, created_at datetime, primary key (conversation_ref, seq))")
    con.execute("insert into conversations_v3 (id, conversation_id, platform_id, umo) "
                "values (1, 'cid-1', 'aiocqhttp', ?)", (umo,))
    seq = 0

    def add(etype, payload):
        nonlocal seq
        seq += 1
        con.execute("insert into conversation_events (conversation_ref, seq, event_id, "
                    "type, version, payload, created_at) values (1, ?, ?, ?, 1, ?, '2026-12-07')",
                    (seq, "ev-%d" % seq, etype, json.dumps(payload, ensure_ascii=False)))

    if with_base:
        add("context.rebased", {"reason": "legacy_replace", "origin": "plugin", "messages": [
            {"id": "m1", "message": {"role": "user", "content": "在吗"}},
            {"id": "m2", "message": {"role": "assistant", "content": "在的\nSPEAK: 1\n怎么啦"}},
            {"id": "m3", "message": {"role": "assistant", "content": [
                {"type": "text", "text": "半信半疑（盯着看）\nSPEAK: 0\n嗯"}]}},
        ]})
    add("message.appended", {"turn_id": "t1", "message": {
        "role": "assistant",
        "content": [{"type": "text", "text": "SPEAK: 1\n好嘞"}]}})
    add("message.appended", {"turn_id": "t2", "message": {
        "role": "user", "content": "SPEAK: 0 这是用户说的，不该动"}})
    add("turn.finished", {"turn_id": "t2"})
    con.commit()
    con.close()
    return seq


def make_legacy_db(path, umo="aiocqhttp:FriendMessage:999"):
    con = sqlite3.connect(path)
    con.execute("create table conversations (inner_conversation_id integer primary key, "
                "user_id varchar, content text)")
    msgs = [
        {"role": "user", "content": "吃了吗"},
        {"role": "assistant", "content": "吃了\nSPEAK: 1\n你呢\n半信半疑（扒拉饭）"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "SPEAK: 0\n饱"}]},
    ]
    con.execute("insert into conversations (user_id, content) values (?, ?)",
                (umo, json.dumps(msgs, ensure_ascii=False)))
    con.commit()
    con.close()


def read_events(path):
    con = sqlite3.connect(path)
    rows = con.execute("select seq, type, payload from conversation_events order by seq").fetchall()
    con.close()
    return rows


def main():
    helper, scrub = load_functions()
    dummy_self = object()

    # --- helper 单元语义 ---
    pat = re.compile(r"^\s*(?:\*\*)?SPEAK\s*[：:]?\s*[01](?:\*\*)?\s*$", re.I)
    pat_leak = re.compile(r"^(?:半信半疑|吃瓜追问|追问细节|接软的|起哄|跟着骂|撒娇)\s*[（(][^）)]*[）)]\s*$", re.I)
    m = {"role": "assistant", "content": "a\nSPEAK: 1\nb"}
    _check("helper.str_speak", helper(m, pat, pat_leak) and m["content"] == "a\nb", m)
    m = {"role": "assistant", "content": "x\n半信半疑（笑）"}
    _check("helper.str_leak", helper(m, pat, pat_leak) and m["content"] == "x", m)
    m = {"role": "assistant", "content": [{"type": "text", "text": "SPEAK: 0\nc"}]}
    _check("helper.list_speak", helper(m, pat, pat_leak) and m["content"][0]["text"] == "c", m)
    m = {"role": "assistant", "content": [{"type": "text", "text": "半信半疑（笑）"}]}
    _check("helper.list_leak_untouched(旧语义)", not helper(m, pat, pat_leak), m)
    m = {"role": "assistant", "content": "干净文本"}
    _check("helper.noop", not helper(m, pat, pat_leak), m)

    with tempfile.TemporaryDirectory() as td:
        db = os.path.join(td, "data_v4.db")

        # --- 1) 新库：基线 + 尾巴 ---
        make_new_db(db)
        os.environ["AMO_ASTRBOT_DB"] = db
        scrub(dummy_self, "aiocqhttp:FriendMessage:123")
        rows = read_events(db)
        base = json.loads(rows[0][2])
        asst1 = base["messages"][1]["message"]["content"]
        asst2 = base["messages"][2]["message"]["content"][0]["text"]
        user1 = base["messages"][0]["message"]["content"]
        _check("new.baseline_assistant_str", asst1 == "在的\n怎么啦", asst1)
        # 列表内容按旧语义只滤协议行：泄露行「半信半疑（盯着看）」保留
        _check("new.baseline_list_part", asst2 == "半信半疑（盯着看）\n嗯", asst2)
        _check("new.baseline_user_untouched", user1 == "在吗", user1)
        tail1 = json.loads(rows[1][2])["message"]["content"][0]["text"]
        tail2 = json.loads(rows[2][2])["message"]["content"]
        _check("new.tail_assistant", tail1 == "好嘞", tail1)
        _check("new.tail_user_untouched", "SPEAK: 0" in tail2, tail2)
        _check("new.turn_finished_untouched", rows[3][1] == "turn.finished")
        # payload 仍是合法 JSON（可读回）
        for seq, etype, payload in rows:
            json.loads(payload)
        _check("new.payloads_valid_json", True)
        # 幂等
        scrub(dummy_self, "aiocqhttp:FriendMessage:123")
        rows2 = read_events(db)
        _check("new.idempotent", rows == rows2)
        # 别的 umo：无操作
        scrub(dummy_self, "aiocqhttp:FriendMessage:000")
        _check("new.unknown_umo_noop", read_events(db) == rows2)

        # --- 2) 新库无基线（只有 appended）---
        db2 = os.path.join(td, "no_base.db")
        make_new_db(db2, with_base=False)
        os.environ["AMO_ASTRBOT_DB"] = db2
        scrub(dummy_self, "aiocqhttp:FriendMessage:123")
        rows_nob = read_events(db2)
        t1 = json.loads(rows_nob[0][2])["message"]["content"][0]["text"]
        _check("new.no_baseline_tail_scrubbed", t1 == "好嘞", t1)

        # --- 3) 旧库原逻辑 ---
        db3 = os.path.join(td, "legacy.db")
        make_legacy_db(db3)
        os.environ["AMO_ASTRBOT_DB"] = db3
        scrub(dummy_self, "aiocqhttp:FriendMessage:999")
        con = sqlite3.connect(db3)
        msgs = json.loads(con.execute("select content from conversations").fetchone()[0])
        con.close()
        _check("legacy.assistant_str", msgs[1]["content"] == "吃了\n你呢", msgs[1])
        _check("legacy.assistant_list", msgs[2]["content"][0]["text"] == "饱", msgs[2])
        _check("legacy.user_untouched", msgs[0]["content"] == "吃了吗", msgs[0])

        # --- 4) 空库：两表都没有 → 静默跳过 ---
        db4 = os.path.join(td, "empty.db")
        sqlite3.connect(db4).close()
        os.environ["AMO_ASTRBOT_DB"] = db4
        scrub(dummy_self, "aiocqhttp:FriendMessage:123")  # 不抛异常即通过
        _check("empty_db_no_exception", True)

    print("\n%d checks passed" % len(PASSED))
    return 0


if __name__ == "__main__":
    sys.exit(main())