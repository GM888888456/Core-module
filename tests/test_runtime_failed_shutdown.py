# -*- coding: utf-8 -*-
"""Runtime shutdown must clean up partially initialized components after startup failure."""

import asyncio

from nucleus.terminal.runtime import NexoraConfig, NexoraRuntime, PlatformAdapter, RuntimeState


class TrackingPlatform(PlatformAdapter):
    name = "tracking"

    def __init__(self, data_dir):
        super().__init__(data_dir)
        self.shutdown_called = False

    def shutdown(self):
        self.shutdown_called = True


def test_failed_runtime_can_be_stopped_and_platform_is_cleaned(tmp_path):
    platform = TrackingPlatform(tmp_path)
    runtime = NexoraRuntime(
        NexoraConfig(data_dir=str(tmp_path)),
        platform=platform,
    )
    # start() may fail after creating only a subset of runtime components.
    runtime.state = RuntimeState.FAILED

    asyncio.run(runtime.stop())

    assert platform.shutdown_called is True
    assert runtime.state is RuntimeState.STOPPED


def test_failed_runtime_state_transition_allows_cleanup(tmp_path):
    runtime = NexoraRuntime(NexoraConfig(data_dir=str(tmp_path)))
    runtime.state = RuntimeState.FAILED

    runtime._set_state(RuntimeState.SHUTTING_DOWN)

    assert runtime.state is RuntimeState.SHUTTING_DOWN
