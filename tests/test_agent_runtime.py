# -*- coding: utf-8 -*-
"""agent_runtime 契约层测试：turn 串行链、事件日志回放、结果等待、
steer/cancel/admit/close、终态后禁 emit。

断言基于 src/nucleus/terminal/agent/agent_runtime.py 真实 API。
"""
import asyncio

import pytest

from nucleus.terminal.agent.agent_runtime import (
    AgentInput,
    AgentSession,
    AgentTurn,
    SessionState,
    TurnResult,
    TurnStatus,
)


class _RecordingSession(AgentSession):
    """测试会话：execute_turn 记录时序、可按脚本挂起/失败。"""

    def __init__(self, *, umo="umo-x", script=None):
        super().__init__(umo=umo)
        self.calls: list = []          # 时序记录（串行链验证）
        self._script = script or {}    # turn_id 前缀 → 行为

    async def execute_turn(self, turn):
        self.calls.append(("start", turn.id))
        await asyncio.sleep(self._script.get("delay", 0.01))
        if self._script.get("raise_for") == turn.id:
            raise ValueError("boom: %s" % turn.id)
        self.calls.append(("end", turn.id))
        return TurnResult(status=TurnStatus.COMPLETED,
                          content=({"kind": "text", "text": turn.id},))


def _input(text="你好"):
    return AgentInput(event_view={"message_str": text, "unified_msg_origin": "umo-x"})


class TestSerialChain:
    def test_turns_execute_serially_in_order(self, run_async):
        """一会话 = 一条串行执行链：后一 turn 必在前一终态之后开始。"""
        async def scenario():
            session = _RecordingSession(script={"delay": 0.02})
            t1 = await session.run_turn(_input("a"))
            t2 = await session.run_turn(_input("b"))
            t3 = await session.run_turn(_input("c"))
            r1, r2, r3 = await asyncio.gather(t1.result(), t2.result(), t3.result())
            return session, (r1, r2, r3), (t1.id, t2.id, t3.id)

        session, results, turn_ids = run_async(scenario())
        # 时序：start1 < end1 < start2 < end2 < start3 < end3（严格串行）
        order = [name for name, _ in session.calls]
        assert order == ["start", "end", "start", "end", "start", "end"]
        ids = [tid for _, tid in session.calls]
        assert ids == [turn_ids[0], turn_ids[0], turn_ids[1], turn_ids[1],
                       turn_ids[2], turn_ids[2]]
        assert all(r.status == TurnStatus.COMPLETED for r in results)
        assert session.state == SessionState.IDLE

    def test_state_transitions_queued_running_idle(self, run_async):
        async def scenario():
            session = _RecordingSession(script={"delay": 0.03})
            turn = await session.run_turn(_input())
            assert session.state == SessionState.QUEUED
            await asyncio.sleep(0.005)
            assert session.state == SessionState.RUNNING
            result = await turn.result()
            assert session.state == SessionState.IDLE
            return result

        result = run_async(scenario())
        assert result.status == TurnStatus.COMPLETED
        assert result.content[0]["text"]

    def test_history_snapshot(self, run_async):
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(_input("查一下"))
            await turn.result()
            history = await session.history()
            assert len(history) == 1
            entry = history[0]
            assert entry["turn_id"] == turn.id
            assert entry["status"] == "completed"
            assert entry["input"]["message_str"] == "查一下"
            # 只读快照：改返回列表不影响内部
            history.append({"fake": True})
            assert len(await session.history()) == 1

        run_async(scenario())


class TestEventLog:
    def test_events_replay_includes_pre_iteration_emits(self, run_async):
        """事件日志可回放：迭代前已 emit 的事件不丢。"""
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(_input())
            # 执行极快——先收集日志，再迭代回放
            await turn.result()
            collected = [ev async for ev in turn.events()]
            types = [ev.type for ev in collected]
            assert types[0] == "turn.started"
            assert types[-1] == "turn.finished"
            assert all(ev.turn_id == turn.id for ev in collected)
            return collected

        collected = run_async(scenario())
        assert len(collected) >= 2

    def test_live_streaming_during_execution(self, run_async):
        async def scenario():
            session = _RecordingSession(script={"delay": 0.05})
            turn = await session.run_turn(_input())
            seen = []
            async for ev in turn.events():
                seen.append(ev.type)
                if ev.type == "turn.finished":
                    break
            return seen

        seen = run_async(scenario())
        assert "turn.started" in seen and "turn.finished" in seen

    def test_emit_forbidden_after_terminal(self, run_async):
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(_input())
            await turn.result()
            with pytest.raises(RuntimeError):
                turn.emit("text.delta", text="late")

        run_async(scenario())

    def test_turn_started_event_payload(self, run_async):
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(AgentInput(
                event_view={"message_str": "x", "agent": "demo"}))
            await turn.result()
            started = [ev for ev in turn._events if ev.type == "turn.started"][0]
            assert started.payload["session_id"] == session.id
            assert started.payload["umo"] == "umo-x"
            assert started.payload["agent"] == "demo"

        run_async(scenario())


class TestResultAndErrors:
    def test_execute_exception_becomes_failed_result(self, run_async):
        async def scenario():
            class BoomSession(AgentSession):
                async def execute_turn(self, turn):
                    raise TimeoutError("model timed out")

            session = BoomSession(umo="umo-err")
            turn = await session.run_turn(_input())
            return await turn.result()

        result = run_async(scenario())
        assert result.status == TurnStatus.FAILED
        assert result.error_kind == "timeout"   # tool_registry.classify_error 口径
        assert "timed out" in result.error

    def test_result_shield_survives_outer_cancel(self, run_async):
        """result() shield：外部等待被取消不破坏 turn 终态落定。"""
        async def scenario():
            session = _RecordingSession(script={"delay": 0.05})
            turn = await session.run_turn(_input())
            waiter = asyncio.ensure_future(turn.result())
            await asyncio.sleep(0.01)
            waiter.cancel()
            with pytest.raises(asyncio.CancelledError):
                await waiter
            result = await turn.result()   # 再等仍可得终态
            return result

        result = run_async(scenario())
        assert result.status == TurnStatus.COMPLETED


class TestSteerCancelAdmitClose:
    def test_steer_receipt_while_running(self, run_async):
        async def scenario():
            session = _RecordingSession(script={"delay": 0.05})
            turn = await session.run_turn(_input())
            await asyncio.sleep(0.01)  # 进入 RUNNING
            receipt = turn.steer(_input("追加信息"))
            assert receipt is not None and receipt["accepted"] is True
            assert receipt["turn_id"] == turn.id
            steers = turn.consume_steers()
            assert len(steers) == 1
            assert steers[0].event_view["message_str"] == "追加信息"
            assert turn.consume_steers() == []  # 排空
            await turn.result()
            # 终态后 steer 拒绝
            assert turn.steer(_input("太迟")) is None

        run_async(scenario())

    def test_steer_rejected_when_not_running(self, run_async):
        session = _RecordingSession()
        turn = AgentTurn(session, _input())  # 未经 run_turn：不在运行
        assert turn.steer(_input()) is None

    def test_admit_rejection_skips_turn(self, run_async):
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(_input(), admit=lambda inp: False)
            result = await turn.result()
            assert result.status == TurnStatus.SKIPPED
            assert "admit" in result.reason
            assert session.calls == []      # 未执行
            assert await session.history() == []  # 不占历史

        run_async(scenario())

    def test_admit_acceptance_runs_turn(self, run_async):
        async def scenario():
            session = _RecordingSession()
            turn = await session.run_turn(_input(), admit=lambda inp: True)
            result = await turn.result()
            assert result.status == TurnStatus.COMPLETED
            assert len(session.calls) == 2

        run_async(scenario())

    def test_cancel_running_turn(self, run_async):
        async def scenario():
            session = _RecordingSession(script={"delay": 0.2})
            turn = await session.run_turn(_input())
            await asyncio.sleep(0.02)
            await turn.cancel()
            result = await turn.result()
            assert result.status == TurnStatus.CANCELLED
            assert turn.stop_requested is True
            assert session.state in (SessionState.IDLE, SessionState.CLOSED)

        run_async(scenario())

    def test_close_refuses_new_turns(self, run_async):
        async def scenario():
            session = _RecordingSession()
            await session.close()
            assert session.closed and session.state == SessionState.CLOSED
            with pytest.raises(RuntimeError):
                await session.run_turn(_input())

        run_async(scenario())

    def test_follow_up_queues_after_current(self, run_async):
        async def scenario():
            session = _RecordingSession(script={"delay": 0.03})
            t1 = await session.run_turn(_input("first"))
            t2 = t1.follow_up(_input("second"))
            r1, r2 = await asyncio.gather(t1.result(), t2.result())
            assert r1.status == r2.status == TurnStatus.COMPLETED
            ids = [tid for _, tid in session.calls]
            assert ids == [t1.id, t1.id, t2.id, t2.id]  # 串行：second 在 first 之后

        run_async(scenario())