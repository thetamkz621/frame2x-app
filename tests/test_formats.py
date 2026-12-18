from __future__ import annotations

from frame2x import nodes  # noqa: F401 - register built-in definitions
from frame2x.core.data import FrameSequence, ImageItem, ImageSet
from frame2x.core.executor import ExecutionContext, NodeExecutor
from frame2x.core.graph import (
    GROUP_INPUT_NODE,
    GROUP_OUTPUT_NODE,
    Edge,
    GroupDefinition,
    GroupEndpoint,
    NodeInstance,
    WorkflowGraph,
)
from frame2x.core.registry import (
    IMAGE_SET,
    REGISTRY,
    NodeDefinition,
    NodeRegistry,
    PortDef,
)
from frame2x.core.scheduler import NodeState, Scheduler


def test_known_webp_output_conflicts_with_anime4kcpp_and_recovers():
    graph = WorkflowGraph()
    extract = graph.add_node(
        "frame_extract", node_id="extract", parameters={"format": "webp"}
    )
    anime = graph.add_node(
        "anime4kcpp", node_id="anime", parameters={"image_format": "png"}
    )

    edge = graph.connect(extract.id, "frames", anime.id, "frames", REGISTRY)

    assert edge.enabled
    assert graph.output_formats(extract.id, "frames", REGISTRY) == {"webp"}
    assert graph.input_accepted_formats(anime.id, "frames", REGISTRY) == {"png", "jpg"}
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert diagnostic.code == "input_format"
    assert not diagnostic.can_enable
    assert diagnostic.summary == "Anime4KCPP 不支持 WebP 输入"
    assert "WebP" in diagnostic.reason
    assert any("图片格式不兼容" in error for error in graph.validate(REGISTRY))

    extract.parameters["format"] = "jpg"
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert diagnostic.code == ""
    assert diagnostic.reason == ""
    assert diagnostic.summary == ""
    assert edge.enabled


def test_known_webp_output_conflicts_for_image_sets_and_pass_through_nodes():
    graph = WorkflowGraph()
    upscale = graph.add_node(
        "realcugan", node_id="upscale", parameters={"image_format": "webp"}
    )
    upscale.variant = "images"
    export = graph.add_node("image_export", node_id="export")
    anime = graph.add_node("anime4kcpp", node_id="anime")
    anime.variant = "images"
    graph.connect(upscale.id, "images", export.id, "images", REGISTRY)
    edge = graph.connect(export.id, "images", anime.id, "images", REGISTRY)

    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert diagnostic.code == "input_format"
    assert "WebP" in diagnostic.summary

    upscale.parameters["image_format"] = "png"
    assert graph.edge_diagnostic(edge, REGISTRY).reason == ""


def test_group_endpoint_composes_pass_through_format_constraints():
    group = GroupDefinition(
        id="g",
        label="Anime 组",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(
            NodeInstance("export", "image_export", parameters={"output_dir": "out"}),
            NodeInstance("anime", "anime4kcpp", variant="images"),
        ),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "export", "images"),
            Edge("export", "images", "anime", "images"),
            Edge("anime", "images", GROUP_OUTPUT_NODE, "out"),
        ),
    )
    graph = WorkflowGraph(groups={"g": group})
    source = graph.add_node(
        "realcugan", node_id="source", parameters={"image_format": "webp"}
    )
    source.variant = "images"
    graph.add_node("g", node_id="group")
    edge = graph.connect(source.id, "images", "group", "in", REGISTRY)

    assert graph.input_accepted_formats("group", "in", REGISTRY) == {"png", "jpg"}
    assert graph.output_formats("group", "out", REGISTRY) == {"png"}
    diagnostic = graph.edge_diagnostic(edge, REGISTRY)
    assert diagnostic.code == "input_format"
    assert "WebP" in diagnostic.summary

    source.parameters["image_format"] = "jpg"
    assert graph.edge_diagnostic(edge, REGISTRY).reason == ""


def test_runtime_format_check_handles_unknown_source_metadata(tmp_path):
    path = tmp_path / "picture.webp"
    path.write_bytes(b"webp")
    value = ImageSet(items=(ImageItem(path, 8, 6),))
    graph = WorkflowGraph()
    graph.add_node("image_input", node_id="input")
    graph.add_node("anime4kcpp", node_id="anime").variant = "images"

    assert graph.output_formats("input", "images", REGISTRY) is None
    assert "WebP" in (
        graph.input_format_error("anime", {"images": value}, REGISTRY) or ""
    )
    jpeg = ImageSet(
        items=(ImageItem(path.with_name("picture.jpeg"), 8, 6),)
    )
    assert graph.input_format_error("anime", {"images": jpeg}, REGISTRY) is None

    frame_path = tmp_path / "00000001.webp"
    frame_path.write_bytes(b"webp")
    frames = FrameSequence(
        directory=tmp_path,
        fps=24.0,
        width=8,
        height=6,
        frame_count=1,
        _paths=(frame_path,),
    )
    sequence_graph = WorkflowGraph()
    sequence_graph.add_node("anime4kcpp", node_id="sequence_anime")
    assert "WebP" in (
        sequence_graph.input_format_error(
            "sequence_anime", {"frames": frames}, REGISTRY
        )
        or ""
    )


def test_scheduler_rejects_concrete_webp_before_starting_downstream(tmp_path):
    class StaticSource(NodeExecutor):
        def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
            path = tmp_path / "source.webp"
            path.write_bytes(b"webp")
            return {
                "images": ImageSet(items=(ImageItem(path, 8, 6),)),
            }

    registry = NodeRegistry()
    registry.register(
        NodeDefinition(
            type="static_images",
            label="Static images",
            outputs=(PortDef("images", "Images", IMAGE_SET),),
            executor=StaticSource,
        )
    )
    registry.register(REGISTRY.require("anime4kcpp"))
    graph = WorkflowGraph()
    source = graph.add_node("static_images", node_id="source")
    target = graph.add_node(
        "anime4kcpp", node_id="target", parameters={"image_format": "png"}
    )
    target.variant = "images"
    edge = graph.connect(source.id, "images", target.id, "images", registry)
    assert edge.enabled
    assert graph.edge_diagnostic(edge, registry).reason == ""

    report = Scheduler(
        registry=registry,
        workspace=tmp_path / "workspace",
        record_history=False,
        use_cache=False,
        max_workers=1,
    ).run(graph)

    assert report.records[source.id].state == NodeState.SUCCEEDED
    assert report.records[target.id].state == NodeState.FAILED
    assert "WebP" in report.records[target.id].error
    assert report.state == "failed"


def test_group_output_follows_upstream_format_through_pass_through_member():
    group = GroupDefinition(
        id="pass",
        label="透传组",
        inputs=(GroupEndpoint("in", "输入"),),
        outputs=(GroupEndpoint("out", "输出"),),
        nodes=(
            NodeInstance(
                "export", "image_export", parameters={"output_dir": "out"}
            ),
        ),
        edges=(
            Edge(GROUP_INPUT_NODE, "in", "export", "images"),
            Edge("export", "images", GROUP_OUTPUT_NODE, "out"),
        ),
    )
    graph = WorkflowGraph(groups={"pass": group})
    source = graph.add_node(
        "realcugan", node_id="source", parameters={"image_format": "webp"}
    )
    source.variant = "images"
    graph.add_node("pass", node_id="group")
    anime = graph.add_node("anime4kcpp", node_id="anime")
    anime.variant = "images"
    graph.connect(source.id, "images", "group", "in", REGISTRY)
    edge = graph.connect("group", "out", anime.id, "images", REGISTRY)

    assert graph.output_formats("group", "out", REGISTRY) == {"webp"}
    assert graph.edge_diagnostic(edge, REGISTRY).code == "input_format"

    source.parameters["image_format"] = "png"
    assert graph.edge_diagnostic(edge, REGISTRY).reason == ""
