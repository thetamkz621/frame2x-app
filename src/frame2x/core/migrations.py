"""Versioned migrations for persisted data formats.

Each format registers its current version and a chain of steps keyed by the
source version. A payload at version N is passed through step N, N + 1, ...
until it reaches the current version. Migration happens in memory; callers
that write the result back should keep a backup first.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

from .i18n import tr

MigrationStep = Callable[[dict[str, Any]], dict[str, Any]]
_FORMATS: dict[str, tuple[int, dict[int, MigrationStep], str]] = {}


class MigrationError(ValueError):
    """A payload cannot be migrated to the current format version."""


def identity(payload: dict[str, Any]) -> dict[str, Any]:
    """A no-op step for formats whose old payloads are already compatible."""
    return payload


def group_v1_to_v2(payload: dict[str, Any]) -> dict[str, Any]:
    """Turn the single-group v1 preset into the groups/root v2 shape."""
    group = payload.get("group")
    if not isinstance(group, dict) or not isinstance(group.get("id"), str):
        raise MigrationError(tr("节点组预设 v1 缺少 group 内容"))
    result = dict(payload)
    result.pop("group", None)
    result["root"] = group["id"]
    result["groups"] = [group]
    return result


def register_format(
    name: str,
    current_version: int,
    steps: Mapping[int, MigrationStep] | None = None,
    label: str = "",
) -> None:
    """Register (or replace) a format and its migration steps."""
    _FORMATS[name] = (int(current_version), dict(steps or {}), label or name)


def migrate(payload: Any, format_name: str) -> dict[str, Any]:
    """Validate and migrate *payload* to the registered current version."""
    info = _FORMATS.get(format_name)
    if info is None:
        raise MigrationError(tr("未注册的数据格式: {}", format_name))
    current, steps, label = info
    if not isinstance(payload, dict):
        raise MigrationError(tr("{}内容不是对象", tr(label)))
    if payload.get("format") != format_name:
        raise MigrationError(tr("{}格式标识无效", tr(label)))
    try:
        version = int(payload.get("version", 1))
    except (TypeError, ValueError) as exc:
        raise MigrationError(tr("{}版本无效", tr(label))) from exc
    if version < 1:
        raise MigrationError(tr("{}版本无效: {}", tr(label), version))
    if version > current:
        raise MigrationError(
            tr(
                "{}版本 {} 高于当前程序支持的版本 {}",
                tr(label),
                version,
                current,
            )
        )

    data = dict(payload)
    while version < current:
        step = steps.get(version)
        if step is None:
            raise MigrationError(
                tr("{}缺少 {}→{} 迁移", tr(label), version, version + 1)
            )
        data = step(data)
        version += 1
        data["version"] = version
    return data


def backup_file(path: str | Path) -> Path | None:
    """Copy an existing file to name.bak if no backup exists yet."""
    source = Path(path).expanduser()
    if not source.is_file():
        return None
    backup = source.with_name(source.name + ".bak")
    if backup.exists():
        return backup
    try:
        shutil.copy2(source, backup)
    except OSError:
        return None
    return backup


def backup_if_older(path: str | Path, current_version: int) -> Path | None:
    """Back up a JSON file only when its stored version is older than current."""
    source = Path(path).expanduser()
    try:
        payload = json.loads(source.read_text(encoding="utf-8"))
        version = int(payload.get("version", current_version))
    except (OSError, ValueError, TypeError, AttributeError):
        return backup_file(source)
    return backup_file(source) if version < current_version else None
