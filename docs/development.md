# 开发

## 1. 环境

- Python 3.10+
- 运行 GUI 需要 PySide6
- 端到端测试需要 FFmpeg、RIFE、Real-CUGAN 及模型

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -m pip install -e . --no-deps
```

依赖版本在 `pyproject.toml` 中固定；`requirements.lock` 和
`requirements-dev.lock` 提供完整依赖闭包。

发行名是 `frame2x-app`，import 包是 `frame2x`（模块名不能包含连字符）。

## 2. 运行

```bash
.venv/bin/python -m frame2x      # GUI
.venv/bin/frame2x-run flow.json  # 无界面运行
```

GUI 的发行命令是 `frame2x-app`；`frame2x` 是兼容别名。

## 3. 测试

```bash
.venv/bin/python -m pytest -n auto   # 按 CPU 数并行
.venv/bin/python -m pytest           # 单进程，便于调试
FRAME2X_E2E=1 .venv/bin/python -m pytest tests/test_e2e.py
```

`pytest-xdist` 把用例分发到多个进程，适合日常全量回归；调试单个用例时改用
`-n 0` 或直接指定测试文件。真实工具的端到端测试建议串行运行，避免多个实例争用 GPU。

- `test_graph.py`：图模型、JSON、校验、拓扑排序。
- `test_clipboard.py`：复制快照、ID 重映射、组定义克隆与剪贴板校验。
- `test_execution_signature.py`：输出参数、上游依赖、非缓存参数和连接变化的执行签名。
- `test_history.py`：history v6 图/输出快照、运行日志、产物状态与缓存复现。
- `test_edit_history.py`：图编辑元数据、参数合并、撤销/重做时间线。
- `test_pseudo.py`：历史节点来源、组内回放、产物缺失和 pin 保护。
- `test_scheduler.py`：执行顺序、失败传播、取消、无效图。
- `test_gui.py`：offscreen 窗口、节点编辑、参数、主题、信息面板。
- `test_vulkan.py`：设备选项、延迟求值、探测开关与超时回退。
- `test_e2e.py`：真实 FFmpeg / RIFE / Real-CUGAN 链路，默认跳过。

`tests/conftest.py` 设置 `QT_QPA_PLATFORM=offscreen`，GUI 测试不需要显示器。
GUI 测试关闭窗口前会清除 dirty 状态，避免未保存对话框阻塞；关闭后立即
`deleteLater()`，防止隐藏窗口在整轮测试中累积拖慢后续用例。

## 4. 目录

```text
src/frame2x/
  core/      graph, groups, registry, data, executor, scheduler, demo
  nodes/     内置节点定义与执行器
  gui/       main_window, canvas, node_item, node_info, edge_item, theme
  app.py     GUI 入口
  cli.py     无界面入口
  tools.py   外部程序与模型发现
  vulkan.py  Vulkan 设备枚举
tests/       单元、节点组、GUI、端到端测试
docs/        架构与开发文档
```

## 5. 新增节点

1. 在 `src/frame2x/nodes/` 新建模块，定义执行器和 `NodeDefinition`。
2. 执行器实现 `run(node, parameters, inputs, ctx)`，返回输出端口到数据对象的字典。
3. 在 `src/frame2x/nodes/__init__.py` 导入模块，触发注册。
4. 添加单元测试；调用外部工具时添加端到端测试。
5. 调用外部程序时在 `NodeDefinition.tools` 中声明键名（`ffmpeg`、`rife` 等），
   缓存键会包含该程序的大小与修改时间；替换工具后旧结果自动失效。

```python
from ..core.executor import ExecutionContext, NodeExecutor
from ..core.registry import FRAME_SEQUENCE, REGISTRY, NodeDefinition, PortDef


class MyExecutor(NodeExecutor):
    def run(self, node, parameters, inputs, ctx: ExecutionContext) -> dict:
        frames = inputs["frames"]
        ctx.log("start")
        ctx.progress(0.0)
        # 处理输入，写入 ctx.work_dir
        ctx.progress(1.0)
        return {"frames": frames}


REGISTRY.register(
    NodeDefinition(
        type="my_node",
        label="我的节点",
        category="处理",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        executor=MyExecutor,
        color="#4f7a80",
        tools=("ffmpeg",),
    )
)
```

执行器约定：

- 参数和输入是提交时的快照，不修改 `NodeInstance`。
- 文件写入 `ctx.work_dir` 或显式解析后的路径。启用缓存时 `ctx.work_dir` 指向
  `cache/<key>/products/`，不要假设它在 `runs/` 下。
- 长任务检查 `ctx.check_cancel()`，外部命令优先使用 `run_process`。
- 可预期失败抛 `ExecutionError`；不要抛出裸异常。
- GPU 节点设置 `gpu = True`，调度器会串行化。
- 输出应可重复：缓存按参数、输入、程序版本与工具指纹判断是否复用。
- 不在工作线程操作 Qt。

## 6. 参数与端口

`ParamDef.kind` 支持：

| kind | 控件 | 存储值 |
|---|---|---|
| text | QLineEdit | str |
| path | QLineEdit + 浏览按钮 | str |
| int | QSpinBox | int |
| float | QDoubleSpinBox | float |
| choice | QComboBox | str |
| bool | QCheckBox | bool |

`choices` 可以是静态元组，也可以是返回元组的函数。函数形式用于延迟昂贵求值，
由 GUI 在构建设备下拉框时调用。

新增端口类型：

1. 在 `core/registry.py` 增加类型常量。
2. 在 `gui/theme.py` 的 `PORT_COLORS` 增加颜色。
3. 定义不可变数据对象；连接校验要求类型完全相等。
4. 如需打开输出，在 `gui/canvas.py` 的 `open_output()` 增加分支。

## 7. 代码约定

- `core/`、`nodes/` 不导入 PySide6。
- 工作流 JSON 只保存实例；节点定义由程序注册表提供。
- 参数读取使用 `effective_parameters()`，缺失参数回落到默认值。
- 相对路径基于工作区解析，日志打印绝对路径。
- 修改调度语义、线程模型或状态机时同步更新 `docs/architecture.md`。
- 图编辑必须通过 `gui/canvas.py` 的方法修改 `WorkflowGraph`，撤销历史在那里以
  快照命令记录；直接改图会绕过 Undo/Redo。
- 节点组运行时，内部节点 id 为 `<实例id>::<内部id>`；组内连线使用
  `__group_input__` / `__group_output__` 哨兵节点和端点 ID。修改展开语义或组格式时
  同步更新 `docs/architecture.md` 和工作流格式版本。
- 修改画布交互、节点布局或主题时同步更新本文档或架构文档。
