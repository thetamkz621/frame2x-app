from __future__ import annotations

from frame2x.core.node_search import NodeSearchEntry, search_nodes

ENTRIES = [
    NodeSearchEntry("encode", "视频编码", "输入 / 输出", "把帧序列编码为视频"),
    NodeSearchEntry("split", "视频拆分", "输入 / 输出", "从视频生成帧序列"),
    NodeSearchEntry("rife", "RIFE", "插帧", "使用 RIFE 生成中间帧"),
    NodeSearchEntry("cugan", "Real-CUGAN", "超分", "使用神经网络放大图片"),
]


def test_empty_query_preserves_existing_node_order():
    assert search_nodes(ENTRIES, "  ") == ENTRIES


def test_query_normalizes_case_width_and_whitespace():
    assert search_nodes(ENTRIES, "ｒｉｆｅ") == [ENTRIES[2]]
    assert search_nodes(ENTRIES, "  real   cugan ") == [ENTRIES[3]]


def test_multiple_tokens_must_all_match():
    assert search_nodes(ENTRIES, "视频 输出") == [ENTRIES[0], ENTRIES[1]]
    assert search_nodes(ENTRIES, "RIFE 插帧") == [ENTRIES[2]]
    assert search_nodes(ENTRIES, "视频 不存在") == []


def test_ranking_prefers_name_matches_over_category_and_description():
    entries = [
        NodeSearchEntry("description", "编码结果", "其他", "用于视频编码"),
        NodeSearchEntry("category", "处理工具", "视频编码", "处理文件"),
        NodeSearchEntry("contains", "批量视频编码", "输出", "生成文件"),
        NodeSearchEntry("prefix", "视频编码器", "输出", "生成文件"),
        NodeSearchEntry("exact", "视频编码", "输出", "生成文件"),
    ]
    assert [entry.type_id for entry in search_nodes(entries, "视频编码")] == [
        "exact",
        "prefix",
        "contains",
        "category",
        "description",
    ]


def test_ties_keep_original_order():
    entries = [
        NodeSearchEntry("b", "视频工具", "输出", ""),
        NodeSearchEntry("a", "视频处理", "输出", ""),
    ]
    assert [entry.type_id for entry in search_nodes(entries, "视频")] == ["b", "a"]
