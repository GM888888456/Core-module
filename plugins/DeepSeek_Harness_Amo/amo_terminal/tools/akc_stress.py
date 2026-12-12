#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""AKC 压测与成本测量（P7）。

跑法（默认写临时目录，不碰生产库）：

    python3 tools/akc_stress.py --entries 1000 --threads 8
    python3 tools/akc_stress.py --entries 500 --threads 4 --base /tmp/akc-stress --keep

输出 JSON：写入延迟分位、检索延迟分位、FTS 命中数、注入文本长度、
库大小、完整性检查。用来回答两个问题：

1. 并发写会不会锁死 / 会不会坏库；
2. 检索一次到底占多少字符（≈ token 的 1/1.5 中文），会不会把每轮输入撑爆。
"""

from __future__ import annotations

import argparse
import json
import os
import random
import shutil
import statistics
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.abspath(__file__))
PLUGIN = os.path.dirname(HERE)
if PLUGIN not in sys.path:
    sys.path.insert(0, PLUGIN)

from amo_core.knowledge import (  # noqa: E402
    KnowledgeDBState,
    KnowledgeEntry,
    KnowledgeManager,
    KnowledgeService,
)

TOPICS = ("SQLite", "AstrBot", "Redis", "Python", "Nginx", "Postgres", "Docker", "Kafka")
CLAUSES = (
    "的 WAL 模式允许读写并发进行，写入不会阻塞读取",
    "的索引结构让范围查询比全表扫快一个数量级",
    "的连接池默认 5 个，压测时要显式调大",
    "的日志级别设为 info 时不会打印每条查询",
    "的事务隔离级别默认是可重复读",
    "的缓存命中率低于 80% 时应该先看 key 设计",
    "的插件热重载不会重建连接池",
    "的时钟同步失败会导致分布式事务超时",
)
SUFFIX = ("（压测样本 %d）", "（第 %d 条）", "——记录于 %d")


def percentile(values, ratio):
    if not values:
        return 0.0
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, int(round(ratio * (len(ordered) - 1)))))
    return round(ordered[index], 2)


def build_text(index: int) -> str:
    topic = TOPICS[index % len(TOPICS)]
    clause = CLAUSES[index % len(CLAUSES)]
    suffix = SUFFIX[index % len(SUFFIX)] % index
    return "%s%s%s，适用于 %d 号环境" % (topic, clause, suffix, index + 1)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--entries", type=int, default=1000)
    parser.add_argument("--threads", type=int, default=8)
    parser.add_argument("--base", default="")
    parser.add_argument("--keep", action="store_true", help="保留压测目录")
    args = parser.parse_args(argv)

    base = args.base or tempfile.mkdtemp(prefix="akc-stress-")
    owner = not args.base
    manager = KnowledgeManager(base_dir=base)
    state = manager.init()
    if state not in (KnowledgeDBState.READY, KnowledgeDBState.DEGRADED):
        print(json.dumps({"ok": False, "errors": manager.errors}, ensure_ascii=False))
        return 1
    service = KnowledgeService(manager, caller="terminal")

    total = max(1, args.entries)
    threads = max(1, args.threads)
    latencies = []
    errors = []
    lock = threading.Lock()

    def worker(begin: int, count: int) -> None:
        for index in range(begin, begin + count):
            started = time.perf_counter()
            try:
                result = service.add(
                    KnowledgeEntry(build_text(index), category="technical"),
                    source={"source_type": "tool", "origin_id": "stress-%d" % index})
            except Exception as exc:  # 并发写失败要计数，不要吞掉
                with lock:
                    errors.append("%s: %s" % (type(exc).__name__, exc))
                continue
            elapsed = (time.perf_counter() - started) * 1000.0
            with lock:
                latencies.append(elapsed)
                if result.get("status") not in ("added", "duplicate"):
                    errors.append("unexpected status %s" % result.get("status"))

    buckets = []
    per = total // threads
    for index in range(threads):
        begin = index * per
        count = per if index < threads - 1 else total - begin
        buckets.append((begin, count))
    started = time.perf_counter()
    workers = [threading.Thread(target=worker, args=bucket) for bucket in buckets]
    for thread in workers:
        thread.start()
    for thread in workers:
        thread.join()
    write_seconds = round(time.perf_counter() - started, 2)

    queries = ["WAL 模式", "索引 范围查询", "连接池 压测", "日志级别", "事务隔离",
               "缓存命中率", "插件 热重载", "时钟同步"]
    query_latencies = []
    hit_counts = []
    char_counts = []
    for _ in range(10):
        for query in queries:
            begin = time.perf_counter()
            out = service.retrieve(query, limit=3, budget_chars=600)
            query_latencies.append((time.perf_counter() - begin) * 1000.0)
            hit_counts.append(len(out["items"]))
            char_counts.append(out["chars"])

    report = {
        "ok": not errors,
        "base": base,
        "entries_requested": total,
        "entries_stored": manager.db.count("knowledge_entries"),
        "fts_rows": int(manager.db.scalar("SELECT COUNT(*) FROM knowledge_fts", (), 0) or 0),
        "threads": threads,
        "write_seconds": write_seconds,
        "write_per_second": round(len(latencies) / write_seconds, 1) if write_seconds else 0,
        "write_p50_ms": percentile(latencies, 0.50),
        "write_p95_ms": percentile(latencies, 0.95),
        "query_p50_ms": percentile(query_latencies, 0.50),
        "query_p95_ms": percentile(query_latencies, 0.95),
        "retrieve_calls": len(char_counts),
        "retrieve_chars_mean": round(statistics.mean(char_counts), 1) if char_counts else 0,
        "retrieve_chars_p95": percentile(char_counts, 0.95),
        "retrieve_hits_mean": round(statistics.mean(hit_counts), 2) if hit_counts else 0,
        "db_bytes": manager.db.file_size(),
        "integrity": manager.db.integrity_check(),
        "errors": errors[:5],
        "error_count": len(errors),
    }
    manager.close()
    if owner and not args.keep:
        shutil.rmtree(base, True)
    print(json.dumps(report, ensure_ascii=False, indent=1))
    return 0 if report["ok"] and report["integrity"] == "ok" else 1


if __name__ == "__main__":
    sys.exit(main())
