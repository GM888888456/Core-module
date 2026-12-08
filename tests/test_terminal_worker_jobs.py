# -*- coding: utf-8 -*-
"""worker_jobs 测试：WorkerJob 状态句柄、WorkerPool 异步消费（submit 立即返回）、
未注册 kind 报 failed、MediaJobDispatcher 媒体识别与不阻塞派发。

断言基于 src/nucleus/terminal/worker_jobs.py 真实 API。
"""
import asyncio

import pytest

from nucleus.terminal.worker_jobs import (
    JOB_KIND_MEDIA_TRANSCRIBE, JOB_KIND_MEDIA_VISION, JobStatus,
    MediaJobDispatcher, WorkerJob, WorkerPool,
)


class TestJobStatus:
    def test_status_values(self):
        assert JobStatus.QUEUED.value == "queued"
        assert JobStatus.RUNNING.value == "running"
        assert JobStatus.DONE.value == "done"
        assert JobStatus.FAILED.value == "failed"
        assert JobStatus.CANCELLED.value == "cancelled"

    def test_status_dict_hides_payload(self):
        job = WorkerJob(kind="media.transcribe", payload={"audio_path": "秘密"},
                        error="x" * 500)
        d = job.to_status_dict()
        assert set(d) == {"id", "kind", "status", "created_at", "elapsed", "error"}
        assert "payload" not in d and "audio_path" not in str(d)
        assert len(d["error"]) == 200               # 错误截断防日志泄漏

    def test_unknown_job_status(self, run_async):
        async def main():
            pool = WorkerPool()
            assert pool.status("nope") == {"id": "nope", "status": "unknown"}
            assert pool.result("nope") is None
        run_async(main())


class TestWorkerPool:
    def test_submit_returns_immediately_and_runs(self, run_async):
        async def main():
            pool = WorkerPool(concurrency=1)
            started = asyncio.Event()

            async def handler(job):
                started.set()
                await asyncio.sleep(0.01)
                return "转写完成"

            pool.register(JOB_KIND_MEDIA_TRANSCRIBE, handler)
            pool.start()
            pool.start()                            # 幂等：不重复起 worker
            job = pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {"audio": "a.wav"})
            assert job.status == JobStatus.QUEUED   # submit 立即返回，不被阻塞
            assert pool.pending_count() == 1
            await asyncio.wait_for(started.wait(), timeout=2)
            for _ in range(300):
                if pool.status(job.id)["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.01)
            status = pool.status(job.id)
            assert status["status"] == "done"
            assert pool.result(job.id) == "转写完成"
            await pool.stop()
            await asyncio.sleep(0)                  # 让取消的 worker 收尾

        run_async(main())

    def test_unregistered_kind_fails_without_crash(self, run_async):
        async def main():
            pool = WorkerPool()
            pool.register(JOB_KIND_MEDIA_TRANSCRIBE,
                          lambda job: asyncio.sleep(0, result="ok"))
            pool.start()
            job = pool.submit("media.unknown_kind", {})
            for _ in range(300):
                if pool.status(job.id)["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.01)
            status = pool.status(job.id)
            assert status["status"] == "failed"
            assert "no handler" in status["error"]
            await pool.stop()
            await asyncio.sleep(0)

        run_async(main())

    def test_handler_exception_marks_failed(self, run_async):
        async def main():
            pool = WorkerPool()

            async def boom(job):
                raise RuntimeError("asr down")

            pool.register(JOB_KIND_MEDIA_TRANSCRIBE, boom)
            pool.start()
            job = pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {})
            for _ in range(300):
                if pool.status(job.id)["status"] in ("done", "failed"):
                    break
                await asyncio.sleep(0.01)
            status = pool.status(job.id)
            assert status["status"] == "failed"
            assert "RuntimeError" in status["error"] and "asr down" in status["error"]
            await pool.stop()
            await asyncio.sleep(0)

        run_async(main())

    def test_events_sink_receives_lifecycle(self, run_async):
        class Events:
            def __init__(self):
                self.seen = []

            def emit(self, event_type, payload):
                self.seen.append(event_type)

        async def main():
            events = Events()
            pool = WorkerPool(events=events)

            async def handler(job):
                return "x"

            pool.register(JOB_KIND_MEDIA_TRANSCRIBE, handler)
            pool.start()
            pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {})
            for _ in range(300):
                if "job.done" in events.seen:
                    break
                await asyncio.sleep(0.01)
            assert "job.submitted" in events.seen
            assert "job.running" in events.seen
            assert "job.done" in events.seen
            await pool.stop()
            await asyncio.sleep(0)

        run_async(main())

    def test_recent_lists_jobs(self, run_async):
        async def main():
            pool = WorkerPool()
            pool.register(JOB_KIND_MEDIA_TRANSCRIBE,
                          lambda job: asyncio.sleep(0, result=None))
            pool.start()
            first = pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {})
            second = pool.submit(JOB_KIND_MEDIA_TRANSCRIBE, {})
            recent = pool.recent(limit=10)
            ids = {row["id"] for row in recent}
            assert {first.id, second.id} <= ids
            await pool.stop(drain=True)
            await asyncio.sleep(0)

        run_async(main())

    def test_unregister(self):
        pool = WorkerPool()

        async def handler(job):
            return None

        pool.register(JOB_KIND_MEDIA_TRANSCRIBE, handler)
        pool.unregister(JOB_KIND_MEDIA_TRANSCRIBE)
        pool.unregister("never")                    # 幂等
        assert JOB_KIND_MEDIA_TRANSCRIBE not in pool._handlers


class TestMediaJobDispatcher:
    def test_detect_media(self):
        dispatcher = MediaJobDispatcher(WorkerPool())
        kinds = dispatcher.detect_media({"media_types": ["voice", "image", "xxx"]})
        assert kinds == [JOB_KIND_MEDIA_TRANSCRIBE, JOB_KIND_MEDIA_VISION]
        assert dispatcher.detect_media({"has_voice": True}) == \
            [JOB_KIND_MEDIA_TRANSCRIBE]
        assert dispatcher.detect_media({"has_image": True}) == \
            [JOB_KIND_MEDIA_VISION]
        assert dispatcher.detect_media({}) == []

    def test_dispatch_does_not_block(self):
        dispatcher = MediaJobDispatcher(WorkerPool())
        outcome = dispatcher.dispatch({
            "media_types": ["voice"], "unified_msg_origin": "umo-1",
            "user_id": "u1", "group_id": "", "message_str": "看下这个",
        })
        assert outcome["awaited"] is False          # 主链不被媒体理解阻塞
        assert outcome["blocked"] is False
        assert len(outcome["jobs"]) == 1
        job = outcome["jobs"][0]
        assert job["kind"] == JOB_KIND_MEDIA_TRANSCRIBE
        assert job["status"] == "queued"

    def test_understanding_text_without_wait(self):
        dispatcher = MediaJobDispatcher(WorkerPool())
        assert dispatcher.understanding_text({"has_voice": True}) == ""
        assert dispatcher.understanding_text({}) == ""   # 无媒体也直接返回