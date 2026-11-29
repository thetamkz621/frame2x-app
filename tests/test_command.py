from __future__ import annotations

import shlex
import sys

from frame2x import nodes  # noqa: F401
from frame2x.core.graph import NodeInstance, WorkflowGraph
from frame2x.core.registry import REGISTRY
from frame2x.core.scheduler import Scheduler


def run_command(tmp_path, parameters: dict):
    graph = WorkflowGraph()
    node = graph.add_node("custom_command", node_id="cmd")
    node.parameters = parameters
    return Scheduler(workspace=tmp_path, registry=REGISTRY).run(graph)


def test_output_port_follows_the_output_type():
    graph = WorkflowGraph()
    node = NodeInstance("c1", "custom_command", parameters={"output_type": "video"})
    definition = graph.node_definition(node, REGISTRY)
    assert definition is not None
    assert [(port.id, port.type) for port in definition.outputs] == [("out", "video")]

    node.parameters["output_type"] = "none"
    definition = graph.node_definition(node, REGISTRY)
    assert definition is not None
    assert definition.outputs == ()


def test_command_without_output_uses_variables(tmp_path):
    script = tmp_path / "write.py"
    script.write_text(
        "import pathlib, sys\npathlib.Path(sys.argv[1]).write_text('done', encoding='utf-8')\n",
        encoding="utf-8",
    )
    target = tmp_path / "result.txt"
    template = (
        f"{shlex.quote(sys.executable)} {shlex.quote(str(script))} {{output}}"
    )
    report = run_command(
        tmp_path,
        {"template": template, "output_type": "none", "output": str(target)},
    )
    assert report.state == "succeeded", report.error
    assert target.read_text(encoding="utf-8") == "done"
    assert report.outputs["cmd"] == {}


def test_unknown_template_variable_fails_clearly(tmp_path):
    report = run_command(
        tmp_path,
        {"template": "echo {missing}", "output_type": "none", "output": ""},
    )
    assert report.state == "failed"
    assert "未知变量" in report.records["cmd"].error


def test_declared_output_must_exist(tmp_path):
    script = tmp_path / "noop.py"
    script.write_text("pass\n", encoding="utf-8")
    template = f"{shlex.quote(sys.executable)} {shlex.quote(str(script))}"
    target = tmp_path / "missing.mp4"
    report = run_command(
        tmp_path,
        {"template": template, "output_type": "video", "output": str(target)},
    )
    assert report.state == "failed"
    assert "没有生成输出" in report.records["cmd"].error
