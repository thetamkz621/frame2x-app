"""Node definition strings must all have English translations."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from frame2x import nodes  # noqa: F401  (registers built-in nodes)
from frame2x.core.groups import load_group_preset
from frame2x.core.registry import REGISTRY

ROOT = Path(__file__).resolve().parents[1]
TS_PATH = ROOT / "src" / "frame2x" / "i18n" / "en_US" / "gui.ts"
PRESET_DIR = ROOT / "presets" / "groups"
CJK = re.compile(r"[\u3000-\u303f\u4e00-\u9fff\uff01-\uff60]")


def node_text_translations() -> dict[str, str]:
    root = ET.parse(TS_PATH).getroot()
    result: dict[str, str] = {}
    for context in root.findall("context"):
        if context.findtext("name") != "NodeText":
            continue
        for message in context.findall("message"):
            translation = message.find("translation")
            if translation is None or translation.get("type") == "unfinished":
                continue
            result[message.findtext("source") or ""] = translation.text or ""
    return result


def registry_strings() -> set[str]:
    strings: set[str] = set()
    for definition in REGISTRY.all():
        strings.update(
            {
                definition.label,
                definition.category,
                definition.description,
            }
        )
        for port in (*definition.inputs, *definition.outputs):
            strings.add(port.label)
        for param in definition.params:
            strings.update(
                {param.label, param.placeholder, param.file_filter, param.help}
            )
            for label, _value in param.resolved_choices():
                strings.add(label)
        for interface in definition.interfaces:
            for param in interface.params:
                strings.update(
                    {param.label, param.placeholder, param.file_filter, param.help}
                )
                for label, _value in param.resolved_choices():
                    strings.add(label)
    return {text for text in strings if text and CJK.search(text)}


def preset_strings() -> set[str]:
    strings: set[str] = set()
    for path in PRESET_DIR.glob("*.json"):
        preset = load_group_preset(path)
        for group in preset.groups:
            strings.update({group.label, group.description})
            strings.update(endpoint.label for endpoint in group.inputs)
            strings.update(endpoint.label for endpoint in group.outputs)
    return {text for text in strings if text and CJK.search(text)}


@pytest.mark.parametrize("source", sorted(registry_strings() | preset_strings()))
def test_node_text_has_english_translation(source: str):
    translations = node_text_translations()
    assert source in translations, f"missing NodeText catalog entry: {source!r}"
    assert translations[source], f"empty translation for {source!r}"
    assert translations[source] != source, f"untranslated NodeText entry: {source!r}"
