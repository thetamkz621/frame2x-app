"""Validated language registry and per-locale metadata helpers."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

MANIFEST_NAME = "locales.json"
DRAFT_METADATA_NAME = "locale.json"
LOCALE_CODE_PATTERN = re.compile(
    r"^[a-z]{2,3}(?:_[A-Z][a-z]{3})?(?:_(?:[A-Z]{2}|[0-9]{3}))?$"
)
RESERVED_CODES = frozenset({"system", "pseudo"})


class LocaleRegistryError(ValueError):
    """The language manifest or one locale's metadata is invalid."""


@dataclass(frozen=True)
class LocaleLabel:
    """One locale code and its native-language display name."""

    code: str
    label: str


@dataclass(frozen=True)
class LocaleManifest:
    """The source, fallback, and registered translated locales."""

    source: LocaleLabel
    fallback: str
    translations: tuple[LocaleLabel, ...]

    @property
    def translated_codes(self) -> tuple[str, ...]:
        return tuple(item.code for item in self.translations)

    @property
    def supported_codes(self) -> tuple[str, ...]:
        return (self.source.code, *self.translated_codes)

    @property
    def labels(self) -> dict[str, str]:
        return {
            item.code: item.label
            for item in (self.source, *self.translations)
        }


def validate_locale_code(code: str) -> str:
    """Return a canonical Qt-style locale code or reject it."""
    if not isinstance(code, str) or not LOCALE_CODE_PATTERN.fullmatch(code):
        raise LocaleRegistryError(
            f"语言代码无效: {code!r}（应类似 fr_FR 或 pt_BR）"
        )
    if code.casefold() in RESERVED_CODES:
        raise LocaleRegistryError(f"语言代码为保留值: {code!r}")
    return code


def _label(value: Any, context: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise LocaleRegistryError(f"{context}缺少显示名称")
    if value != value.strip() or "\n" in value or "\r" in value:
        raise LocaleRegistryError(f"{context}显示名称必须是单行文本且首尾无空白")
    return value


def _locale_label(value: Any, context: str) -> LocaleLabel:
    if not isinstance(value, dict) or set(value) != {"code", "label"}:
        raise LocaleRegistryError(
            f"{context}必须只包含 code 和 label 字段"
        )
    return LocaleLabel(
        validate_locale_code(value["code"]),
        _label(value["label"], context),
    )


def validate_manifest(manifest: LocaleManifest) -> LocaleManifest:
    """Validate relationships that the dataclass alone cannot enforce."""
    validate_locale_code(manifest.source.code)
    _label(manifest.source.label, "源语言")
    if not isinstance(manifest.translations, tuple) or not manifest.translations:
        raise LocaleRegistryError("语言清单至少需要一个已注册的译文语言")
    codes = [manifest.source.code]
    for item in manifest.translations:
        validate_locale_code(item.code)
        _label(item.label, f"语言 {item.code} ")
        codes.append(item.code)
    folded = [code.casefold() for code in codes]
    if len(folded) != len(set(folded)):
        raise LocaleRegistryError("语言清单包含重复的语言代码")
    if manifest.fallback not in manifest.translated_codes:
        raise LocaleRegistryError("回退语言必须属于已注册的译文语言")
    if manifest.fallback == manifest.source.code:
        raise LocaleRegistryError("回退语言不能是源语言")
    return manifest


def load_manifest(path: str | Path) -> LocaleManifest:
    """Read and validate the canonical locale manifest."""
    target = Path(path)
    try:
        payload = json.loads(target.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LocaleRegistryError(f"无法读取语言清单 {target}: {exc}") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LocaleRegistryError(f"语言清单格式无效 {target}: {exc}") from exc
    if not isinstance(payload, dict) or set(payload) != {
        "source",
        "fallback",
        "translations",
    }:
        raise LocaleRegistryError(
            "语言清单必须只包含 source、fallback 和 translations 字段"
        )
    fallback = payload["fallback"]
    if not isinstance(fallback, str):
        raise LocaleRegistryError("语言清单的 fallback 必须是语言代码")
    raw_translations = payload["translations"]
    if not isinstance(raw_translations, list):
        raise LocaleRegistryError("语言清单的 translations 必须是数组")
    manifest = LocaleManifest(
        source=_locale_label(payload["source"], "源语言"),
        fallback=validate_locale_code(fallback),
        translations=tuple(
            _locale_label(item, f"第 {index} 个译文语言")
            for index, item in enumerate(raw_translations, start=1)
        ),
    )
    return validate_manifest(manifest)


def manifest_payload(manifest: LocaleManifest) -> dict[str, Any]:
    """Serialize a validated manifest to JSON-compatible data."""
    validate_manifest(manifest)
    return {
        "source": {
            "code": manifest.source.code,
            "label": manifest.source.label,
        },
        "fallback": manifest.fallback,
        "translations": [
            {"code": item.code, "label": item.label}
            for item in manifest.translations
        ],
    }


def save_manifest(path: str | Path, manifest: LocaleManifest) -> None:
    """Atomically write one validated locale manifest."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    try:
        temporary.write_text(
            json.dumps(manifest_payload(manifest), ensure_ascii=False, indent=2)
            + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
    finally:
        temporary.unlink(missing_ok=True)


def add_translation(manifest: LocaleManifest, locale: LocaleLabel) -> LocaleManifest:
    """Append one translated locale without changing fallback or order."""
    existing = {code.casefold() for code in manifest.supported_codes}
    if locale.code.casefold() in existing:
        raise LocaleRegistryError(f"语言已存在: {locale.code}")
    return validate_manifest(
        replace(
            manifest,
            translations=(*manifest.translations, locale),
        )
    )


def draft_metadata_path(locale_dir: str | Path) -> Path:
    return Path(locale_dir) / DRAFT_METADATA_NAME


def save_draft_metadata(locale_dir: str | Path, locale: LocaleLabel) -> Path:
    """Persist the native label while a locale is still an unregistered draft."""
    validate_locale_code(locale.code)
    _label(locale.label, f"语言 {locale.code} ")
    target = draft_metadata_path(locale_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        json.dumps(
            {"code": locale.code, "label": locale.label},
            ensure_ascii=False,
            indent=2,
        )
        + "\n",
        encoding="utf-8",
    )
    return target


def load_draft_metadata(locale_dir: str | Path) -> LocaleLabel:
    """Read the initialization label retained until locale registration."""
    path = draft_metadata_path(locale_dir)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except OSError as exc:
        raise LocaleRegistryError(f"无法读取语言草稿元数据 {path}: {exc}") from exc
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LocaleRegistryError(f"语言草稿元数据格式无效 {path}: {exc}") from exc
    return _locale_label(payload, "语言草稿")


__all__ = [
    "DRAFT_METADATA_NAME",
    "LOCALE_CODE_PATTERN",
    "MANIFEST_NAME",
    "LocaleLabel",
    "LocaleManifest",
    "LocaleRegistryError",
    "add_translation",
    "draft_metadata_path",
    "load_draft_metadata",
    "load_manifest",
    "manifest_payload",
    "save_draft_metadata",
    "save_manifest",
    "validate_locale_code",
    "validate_manifest",
]
