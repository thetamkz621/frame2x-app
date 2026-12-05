"""Versioned migration chains for persisted data."""

from __future__ import annotations

import json

import pytest

from frame2x.core.graph import WorkflowGraph
from frame2x.core.groups import load_group_preset
from frame2x.core.migrations import (
    MigrationError,
    backup_file,
    backup_if_older,
    migrate,
    register_format,
)


def test_migration_chain_runs_in_order():
    register_format(
        "test.format",
        3,
        {
            1: lambda payload: {**payload, "a": 1},
            2: lambda payload: {**payload, "b": 2},
        },
        "测试",
    )

    result = migrate({"format": "test.format", "version": 1}, "test.format")

    assert result["version"] == 3
    assert result["a"] == 1
    assert result["b"] == 2


def test_newer_version_is_rejected():
    register_format("test.format", 2, {1: lambda payload: payload}, "测试")

    with pytest.raises(MigrationError, match="高于"):
        migrate({"format": "test.format", "version": 3}, "test.format")


def test_missing_step_is_rejected():
    register_format("test.format", 3, {}, "测试")

    with pytest.raises(MigrationError, match="缺少"):
        migrate({"format": "test.format", "version": 1}, "test.format")


def test_wrong_format_is_rejected():
    register_format("test.format", 1, {}, "测试")

    with pytest.raises(MigrationError, match="格式标识"):
        migrate({"format": "other", "version": 1}, "test.format")


def test_backup_file_keeps_first_copy(tmp_path):
    source = tmp_path / "data.json"
    source.write_text("first", encoding="utf-8")
    backup = backup_file(source)
    assert backup is not None and backup.read_text(encoding="utf-8") == "first"

    source.write_text("second", encoding="utf-8")
    assert backup_file(source) == backup
    assert backup.read_text(encoding="utf-8") == "first"


def test_backup_if_older_only_backs_up_old_files(tmp_path):
    path = tmp_path / "data.json"
    path.write_text(json.dumps({"version": 1}), encoding="utf-8")
    backup = backup_if_older(path, 3)
    assert backup is not None and backup.read_text(encoding="utf-8") == path.read_text(encoding="utf-8")

    path.write_text(json.dumps({"version": 3}), encoding="utf-8")
    assert backup_if_older(path, 3) is None


def test_workflow_version_1_still_loads():
    graph = WorkflowGraph.from_dict(
        {"format": "frame2x.workflow", "version": 1, "nodes": [], "edges": []}
    )

    assert graph.nodes == {}
    assert graph.groups == {}


def test_group_preset_version_1_migrates(tmp_path):
    path = tmp_path / "preset.json"
    path.write_text(
        json.dumps(
            {
                "format": "frame2x.group",
                "version": 1,
                "group": {"id": "g1", "label": "Group", "nodes": [], "edges": []},
            }
        ),
        encoding="utf-8",
    )

    preset = load_group_preset(path)

    assert preset.root == "g1"
    assert [group.id for group in preset.groups] == ["g1"]
