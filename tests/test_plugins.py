"""Declarative node plugin discovery and execution."""

from __future__ import annotations

import json
from pathlib import Path

from frame2x.core.graph import WorkflowGraph
from frame2x.core.plugins import (
    PluginLoadReport,
    load_configured_plugins,
    load_plugin_directory,
    load_plugin_file,
)
from frame2x.core.registry import NodeRegistry
from frame2x.core.scheduler import Scheduler


def touch_manifest(plugin_id: str = "testplugin") -> dict:
    return {
        "format": "frame2x.plugin",
        "version": 1,
        "id": plugin_id,
        "plugin_version": "1.0.0",
        "nodes": [
            {
                "id": "touch",
                "label": "Touch",
                "category": "Plugins",
                "parameters": [
                    {
                        "id": "target",
                        "label": "Target",
                        "kind": "path",
                        "default": "",
                    }
                ],
                "command": (
                    '{python} -c "import pathlib,sys; '
                    "pathlib.Path(sys.argv[1]).write_text('ok')\" {target}"
                ),
            }
        ],
    }


def write_manifest(directory: Path, payload: dict, name: str = "plugin.json") -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_plugin_manifest_registers_namespaced_declarative_node(tmp_path):
    registry = NodeRegistry()
    path = write_manifest(tmp_path, touch_manifest())

    report = load_plugin_file(path, registry)

    assert report.loaded == ["testplugin.touch v1"]
    assert report.errors == []
    definition = registry.require("testplugin.touch")
    assert definition.namespace == "testplugin"
    assert definition.version == 1
    assert definition.cacheable_when is not None
    assert definition.cacheable_when({}) is False


def test_declarative_plugin_node_executes_command(tmp_path):
    registry = NodeRegistry()
    path = write_manifest(tmp_path, touch_manifest())
    load_plugin_file(path, registry)
    marker = tmp_path / "marker.txt"
    graph = WorkflowGraph()
    node = graph.add_node("testplugin.touch", parameters={"target": str(marker)})

    report = Scheduler(registry=registry, workspace=tmp_path / "workspace").run(graph)

    assert report.state == "succeeded", report.error
    assert report.records[node.id].state.value == "succeeded"
    assert marker.read_text(encoding="utf-8") == "ok"


def test_plugin_discovery_isolates_invalid_manifests(tmp_path):
    root = tmp_path / "plugins"
    write_manifest(root, touch_manifest("valid"), name="valid.json")
    (root / "invalid.json").write_text("{", encoding="utf-8")
    registry = NodeRegistry()

    report = load_plugin_directory(root, registry)

    assert report.loaded == ["valid.touch v1"]
    assert len(report.errors) == 1
    assert registry.get("valid.touch") is not None


def test_plugin_versions_are_skipped_when_already_registered(tmp_path):
    registry = NodeRegistry()
    path = write_manifest(tmp_path, touch_manifest())

    first = load_plugin_file(path, registry)
    second = load_plugin_file(path, registry)

    assert first.loaded == ["testplugin.touch v1"]
    assert second.loaded == []
    assert second.skipped == ["testplugin.touch v1"]
    assert registry.versions("testplugin.touch") == (1,)


def test_configured_plugin_paths_load_from_environment(tmp_path, monkeypatch):
    path = write_manifest(tmp_path / "bundle", touch_manifest("envplugin"))
    monkeypatch.setenv("FRAME2X_NODE_PLUGINS", str(path))
    registry = NodeRegistry()

    report = load_configured_plugins(registry)

    assert report.loaded == ["envplugin.touch v1"]
    assert registry.get("envplugin.touch") is not None


def test_invalid_plugin_port_type_is_a_load_error(tmp_path):
    payload = touch_manifest()
    payload["nodes"][0]["inputs"] = [{"id": "bad", "label": "Bad", "type": "nope"}]
    path = write_manifest(tmp_path, payload)
    registry = NodeRegistry()

    report = load_plugin_file(path, registry, PluginLoadReport())

    assert report.loaded == []
    assert any("未注册的数据类型" in error for error in report.errors)
