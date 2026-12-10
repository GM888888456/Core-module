from __future__ import annotations

import pytest

from nucleus.terminal.errors import PluginError
from nucleus.terminal.plugin_system import PluginHost, PluginInfo, PluginManifest, PluginState


def _host_with_plugins(*infos):
    host = PluginHost(storage=None)
    for info in infos:
        host._plugins[info.manifest.plugin_id] = info
    return host


def test_enable_rejects_missing_required_dependency():
    consumer = PluginInfo(
        manifest=PluginManifest(
            plugin_id="consumer",
            entry="consumer.py",
            dependencies={"provider-plugin": ">=1.0"},
        ),
        state=PluginState.INSTALLED.value,
        module=object(),
    )
    host = _host_with_plugins(consumer)

    with pytest.raises(PluginError, match="required dependency is not installed"):
        host.enable("consumer")

    assert consumer.state == PluginState.INSTALLED.value


def test_enable_rejects_dependency_version_mismatch():
    dependency = PluginInfo(
        manifest=PluginManifest(plugin_id="provider-plugin", version="1.2.0"),
        state=PluginState.INSTALLED.value,
        module=object(),
    )
    consumer = PluginInfo(
        manifest=PluginManifest(
            plugin_id="consumer",
            entry="consumer.py",
            dependencies={"provider-plugin": ">=2.0"},
        ),
        state=PluginState.INSTALLED.value,
        module=object(),
    )
    host = _host_with_plugins(dependency, consumer)

    with pytest.raises(PluginError, match="dependency not satisfied at enable"):
        host.enable("consumer")

    assert consumer.state == PluginState.INSTALLED.value
