"""Translation resources must stay complete and consistent.

The checks reuse scripts/update_translations.py so the developer workflow and
the test suite cannot drift apart.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import update_translations as tool

CHANGED_SOURCE = """<?xml version="1.0" encoding="utf-8"?>
<TS version="2.1" language="en_US">
    <context>
        <name>Demo</name>
        <message>
            <location filename="../demo.py" line="12"/>
            <source>输入视频</source>
            <oldsource>视频输入</oldsource>
            <translation type="unfinished">Video input</translation>
        </message>
    </context>
</TS>
"""

REWORDED_WITHOUT_OLDSOURCE = """<?xml version="1.0" encoding="utf-8"?>
<TS version="2.1" language="en_US">
    <context>
        <name>Demo</name>
        <message>
            <location filename="../demo.py" line="12"/>
            <source>输入视频</source>
            <translation type="unfinished"></translation>
        </message>
        <message>
            <source>视频输入</source>
            <translation type="vanished">Video input</translation>
        </message>
    </context>
</TS>
"""

OBSOLETE_SOURCE = """<?xml version="1.0" encoding="utf-8"?>
<TS version="2.1" language="en_US">
    <context>
        <name>Demo</name>
        <message>
            <source>还在用</source>
            <translation>Still used</translation>
        </message>
        <message>
            <source>已删除</source>
            <translation type="vanished">Removed</translation>
        </message>
        <message>
            <source>已改名</source>
            <translation>Renamed</translation>
        </message>
    </context>
</TS>
"""

CANONICAL_MERGE_SOURCE = """<?xml version="1.0" encoding="utf-8"?>
<TS version="2.1" language="en_US">
    <context>
        <name>Demo</name>
        <message>
            <source>待更新</source>
            <translation>Old</translation>
        </message>
        <message>
            <source>待完成</source>
            <translation type="unfinished">Old partial</translation>
        </message>
        <message>
            <source>仍未完成</source>
            <translation type="unfinished">Old pending</translation>
        </message>
        <message>
            <source>空译文</source>
            <translation></translation>
        </message>
    </context>
</TS>
"""

LINGUIST_MERGE_SOURCE = """<?xml version="1.0" encoding="utf-8"?>
<TS version="2.1" language="en_US">
    <context>
        <name>Demo</name>
        <message>
            <location filename="../demo.py" line="10"/>
            <source>待更新</source>
            <translation>Updated</translation>
        </message>
        <message>
            <location filename="../demo.py" line="20"/>
            <source>待完成</source>
            <translation>Confirmed</translation>
        </message>
        <message>
            <location filename="../demo.py" line="30"/>
            <source>仍未完成</source>
            <translation type="unfinished">New partial</translation>
        </message>
        <message>
            <location filename="../demo.py" line="40"/>
            <source>空译文</source>
            <translation type="unfinished"></translation>
        </message>
        <message>
            <location filename="../demo.py" line="50"/>
            <source>仅工作副本</source>
            <translation>Ignored</translation>
        </message>
    </context>
</TS>
"""


def test_no_unfinished_or_empty_translations():
    _translations, problems = tool.load_translations()

    assert problems == []


def test_canonical_translations_have_no_source_locations():
    assert tool.location_problems() == []


def test_location_problems_detects_source_references(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(CHANGED_SOURCE, encoding="utf-8")

    problems = tool.location_problems(path)

    assert len(problems) == 1
    assert "1 个 <location>" in problems[0]


def test_every_gui_message_is_in_the_table():
    assert tool.missing_gui_problems(tool.read_messages(), tool.gui_messages()) == []


def test_no_obsolete_entries():
    assert tool.obsolete_problems(tool.read_messages(), tool.gui_messages()) == []


def test_core_table_matches_the_sources():
    assert tool.core_problems() == []


def test_node_text_catalog_matches_the_sources():
    assert tool.node_text_problems() == []


def test_node_text_catalog_is_generated_consistently():
    assert tool.node_text_sources() == tool.node_text_catalog()


def test_sync_node_text_leaves_a_synced_catalog_untouched():
    assert tool.sync_node_text() is False


def test_render_catalog_roundtrips_special_characters():
    entries = ["普通", '带 "引号"', "换行\n第二行"]

    tree = ast.parse(tool.render_catalog(entries))
    values = [
        ast.literal_eval(node.args[1])
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    ]

    assert values == entries


def test_sync_node_text_rewrites_only_the_catalog_block(tmp_path):
    path = tmp_path / "node_text.py"
    path.write_text(
        '"""Doc."""\n\n'
        "CATALOG = (\n"
        '    QT_TRANSLATE_NOOP("NodeText", "旧"),\n'
        ")\n\n\n"
        "def translate(value):\n"
        "    return value\n",
        encoding="utf-8",
    )

    assert tool.sync_node_text(path, entries=["新", "条目"]) is True
    text = path.read_text(encoding="utf-8")
    assert '"新"' in text and '"条目"' in text
    assert '"旧"' not in text
    assert "def translate(value):" in text


def test_prune_obsolete_removes_vanished_and_stale_entries(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(OBSOLETE_SOURCE, encoding="utf-8")
    sources = [tool.SourceMessage("Demo", "还在用", "src/frame2x/gui/demo.py", 3)]

    removed = tool.prune_obsolete(path, sources)

    assert [message.source for message in removed] == ["已删除", "已改名"]
    text = path.read_text(encoding="utf-8")
    assert "还在用" in text
    assert "已删除" not in text
    assert "已改名" not in text
    assert "<name>Demo</name>" in text


def test_prune_obsolete_drops_an_emptied_context(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(
        '<?xml version="1.0" encoding="utf-8"?>\n'
        '<TS version="2.1" language="en_US">\n'
        "<context>\n"
        "    <name>Demo</name>\n"
        "    <message>\n"
        "        <source>已删除</source>\n"
        '        <translation type="vanished">Removed</translation>\n'
        "    </message>\n"
        "</context>\n"
        "</TS>\n",
        encoding="utf-8",
    )

    removed = tool.prune_obsolete(path, [])

    assert [message.source for message in removed] == ["已删除"]
    text = path.read_text(encoding="utf-8")
    assert "<name>Demo</name>" not in text
    assert "<TS version=" in text


def test_prune_obsolete_is_a_no_op_without_obsolete_entries(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(CHANGED_SOURCE, encoding="utf-8")
    before = path.read_bytes()
    sources = [tool.SourceMessage("Demo", "输入视频", "src/frame2x/gui/demo.py", 12)]

    assert tool.prune_obsolete(path, sources) == []
    assert path.read_bytes() == before


def test_prune_obsolete_rejects_check_mode():
    with pytest.raises(SystemExit):
        tool.main(["--check", "--prune"])


def test_script_check_mode_passes():
    assert tool.main(["--check"]) == 0


def test_script_selects_canonical_translated_locale():
    assert tool.ts_path("en_US").name == "gui.ts"
    assert tool.ts_path("en_US").parent.name == "en_US"
    with pytest.raises(SystemExit):
        tool.main(["--check", "--language", "en"])


def test_unfinished_entry_reports_the_previous_wording(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(CHANGED_SOURCE, encoding="utf-8")

    _translations, problems = tool.load_translations(path)

    assert problems == [
        (
            "未翻译: [Demo] '输入视频'，旧原文 '视频输入'，现有译文 'Video input'，"
            "位置 ../demo.py:12"
        )
    ]


def test_unfinished_entry_uses_source_location_when_ts_has_none(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(
        CHANGED_SOURCE.replace(
            '            <location filename="../demo.py" line="12"/>\n', ""
        ),
        encoding="utf-8",
    )
    sources = [
        tool.SourceMessage("Demo", "输入视频", "src/frame2x/gui/demo.py", 12)
    ]

    _translations, problems = tool.load_translations(path, sources=sources)

    assert problems == [
        (
            "未翻译: [Demo] '输入视频'，旧原文 '视频输入'，现有译文 'Video input'，"
            "位置 src/frame2x/gui/demo.py:12"
        )
    ]


def test_unfinished_entry_without_oldsource_points_at_a_vanished_entry(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(REWORDED_WITHOUT_OLDSOURCE, encoding="utf-8")

    _translations, problems = tool.load_translations(path)

    assert problems == [
        (
            "未翻译: [Demo] '输入视频'，旧原文可能是 '视频输入'，可参考译文 'Video input'，"
            "位置 ../demo.py:12"
        )
    ]


def test_merge_linguist_translations_imports_finished_entries_only(tmp_path):
    target = tmp_path / "canonical.ts"
    source = tmp_path / "linguist.ts"
    target.write_text(CANONICAL_MERGE_SOURCE, encoding="utf-8")
    source.write_text(LINGUIST_MERGE_SOURCE, encoding="utf-8")

    changed = tool.merge_linguist_translations(source, target)

    messages = {
        (message.context, message.source): message
        for message in tool.read_messages(target)
    }
    assert changed == 2
    assert messages[("Demo", "待更新")].translation == "Updated"
    assert messages[("Demo", "待更新")].status == "finished"
    assert messages[("Demo", "待完成")].translation == "Confirmed"
    assert messages[("Demo", "待完成")].status == "finished"
    assert messages[("Demo", "仍未完成")].translation == "Old pending"
    assert messages[("Demo", "仍未完成")].status == "unfinished"
    assert messages[("Demo", "空译文")].translation == ""
    assert messages[("Demo", "空译文")].status == "empty"
    assert "仅工作副本" not in target.read_text(encoding="utf-8")
    assert "<location" not in target.read_text(encoding="utf-8")


def test_export_linguist_refuses_to_overwrite_the_canonical_file():
    assert tool.export_linguist(tool.TS_PATH) is False


def test_export_linguist_uses_requested_location_mode(tmp_path, monkeypatch):
    calls = []

    def fake_run_lupdate(path, locations):
        calls.append((path, locations))
        return True

    monkeypatch.setattr(tool, "run_lupdate", fake_run_lupdate)
    target = tmp_path / "en_US.ts"

    assert tool.export_linguist(target) is True
    assert tool.export_linguist(target, relative_locations=True) is True

    assert calls == [
        (target.resolve(), "absolute"),
        (target.resolve(), "relative"),
    ]


def test_relative_locations_requires_export():
    with pytest.raises(SystemExit):
        tool.main(["--relative-locations"])


def test_linguist_actions_require_a_language():
    with pytest.raises(SystemExit):
        tool.main(["--export-linguist", "build/en_US.ts"])


def test_obsolete_entries_are_reported(tmp_path):
    path = tmp_path / "demo_en.ts"
    path.write_text(OBSOLETE_SOURCE, encoding="utf-8")
    sources = [tool.SourceMessage("Demo", "还在用", "src/frame2x/gui/demo.py", 3)]

    assert tool.obsolete_problems(tool.read_messages(path), sources) == [
        "已废弃（源码中已删除）: [Demo] '已删除'，现有译文 'Removed'",
        "源码中已不存在: [Demo] '已改名'，现有译文 'Renamed'",
    ]


def test_missing_gui_entry_reports_its_location():
    sources = [tool.SourceMessage("Demo", "新文案", "src/frame2x/gui/demo.py", 7)]

    assert tool.missing_gui_problems([], sources) == [
        "缺少 Qt 翻译: [Demo] '新文案'（位置 src/frame2x/gui/demo.py:7）"
    ]


def test_reworded_core_message_points_at_the_previous_wording():
    problems = tool.core_problems(
        literals=["拆分后编码"],
        catalog={"拆分并编码": "Split and encode"},
        mentions=set(), dynamic=set(),
    )

    assert problems == [
        "缺少核心翻译: '拆分后编码'（旧原文可能是 '拆分并编码' → 'Split and encode'）",
        "核心翻译未使用（原文已改或已删）: '拆分并编码' → 'Split and encode'",
    ]


def test_core_message_reached_through_a_variable_is_not_unused():
    problems = tool.core_problems(
        literals=["缓存"],
        catalog={"缓存": "Cache", "视频输入": "Video input"},
        mentions={"视频输入"},
        dynamic=set(),
    )

    assert problems == []


def test_core_translator_aliases_are_detected(tmp_path):
    module = tmp_path / "module.py"
    module.write_text(
        "from frame2x.core.i18n import tr as _t\n"
        "from ..core import i18n\n"
        '_t("别名")\n'
        'i18n.tr("属性")\n',
        encoding="utf-8",
    )

    assert tool.core_messages([module]) == ["别名", "属性"]


def test_placeholder_mismatch_is_reported():
    problems = tool.core_problems(
        literals=["{} 帧"], catalog={"{} 帧": "{} frames {}"}, mentions=set(), dynamic=set()
    )

    assert problems == [
        "核心译文占位符不一致: '{} 帧' → '{} frames {}'（原文 ['']，译文 ['', '']）"
    ]


def test_unbalanced_braces_in_a_translation_are_reported():
    problems = tool.core_problems(
        literals=["缓存"], catalog={"缓存": "Cache {"}, mentions=set(), dynamic=set()
    )

    assert problems == ["核心译文花括号不配对: '缓存' → 'Cache {'"]


def test_untranslated_core_message_is_reported():
    problems = tool.core_problems(
        literals=["缓存"], catalog={"缓存": "缓存"}, mentions=set(), dynamic=set()
    )

    assert problems == ["核心译文与原文相同（未翻译）: '缓存'"]


def test_dynamic_core_key_without_translation_is_reported():
    problems = tool.core_problems(
        literals=["输入"],
        catalog={"输入": "Input"},
        mentions=set(),
        dynamic={"临时节点标签"},
    )

    assert problems == ["缺少核心翻译: '临时节点标签'"]


def test_core_dynamic_keys_cover_registered_labels():
    from frame2x.core.registry import REGISTRY

    keys = tool.core_dynamic_keys()

    for definition in REGISTRY.all():
        # Brand labels such as "RIFE" read the same in every language, so only
        # CJK labels need a core table entry.
        if tool.CJK.search(definition.label):
            assert definition.label in keys
        for port in (*definition.inputs, *definition.outputs):
            assert port.label in keys


def test_format_labels_are_required():
    assert "执行历史" in tool.core_dynamic_keys()


def test_empty_core_translation_is_reported():
    problems = tool.core_problems(literals=["缓存"], catalog={"缓存": "  "}, mentions=set(), dynamic=set())

    assert problems == ["核心翻译为空: '缓存'"]


def test_node_text_catalog_reports_missing_and_orphan_entries():
    problems = tool.node_text_problems(
        catalog=["在用文案", "孤儿文案"],
        live={"在用文案", "新增文案"},
        mentions={"在用文案"},
        translations={("NodeText", "孤儿文案"): "Orphan"},
    )

    assert problems == [
        "NodeText 目录缺少条目: '新增文案'（注册表或预设在用）",
        "NodeText 目录孤儿条目: '孤儿文案' → 'Orphan'",
    ]
