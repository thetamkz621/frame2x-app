# 开发

## 1. 环境与依赖

- Python 3.10+（打包校验使用 Python 3.12）
- PySide6 6.12
- 测试与检查使用 pytest、pytest-xdist 和 ruff
- 真实工具端到端测试需要可用的 FFmpeg、RIFE、Real-CUGAN 等外部工具，准备方法见 [外部工具与模型](tools.md)

Linux

```bash
python3 -m venv .venv
source activate
python3 -m pip install -r requirements-dev.lock
python3 -m pip install -e . --no-deps
```

Windows

```powershell
py -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.lock
python -m pip install -e . --no-deps
```

> 请根据平台自行替换后续示例命令
>
> (Windows) `python` <-> `python3` (Linux)

发行名是 `frame2x-app`，导入包是 `frame2x`；GUI 命令为 `frame2x-app`（兼容别名 `frame2x`），无界面命令为 `frame2x-run`。

依赖声明和固定环境分开维护：

- `pyproject.toml` 声明直接运行依赖、可选组件和构建依赖，是依赖需求的来源。普通安装使用 `pip install -e .`。
- 锁文件记录实际解析出的完整环境。开发锁和打包锁都通过 `-r requirements.lock` 引入运行时部分，各自加入的工具互不重叠。

| 文件 | 包含内容 | 用途 |
|---|---|---|
| `requirements.lock` | 运行时依赖闭包 | 供开发锁和打包锁共用 |
| `requirements-dev.lock` | 运行时依赖 + pytest / pytest-xdist / ruff | 本机开发、测试和静态检查 |
| `requirements-package.lock` | 运行时依赖 + PyInstaller / setuptools / 平台打包依赖 | 进行本地打包 |

> 同时需要测试和打包时可一并安装。

修改依赖时，先在 `pyproject.toml` 更新声明，再在**干净环境**中重新生成对应锁文件；保留 Python 和平台条件标记，避免无关版本变化。

## 2. 运行

```bash
frame2x-app                     # GUI
frame2x-run workflow.json       # 无界面运行
frame2x-run --check-env         # 检查工具与模型
```

直接运行 GUI 时可用 `QT_QPA_PLATFORM=offscreen` 做无显示验证；`tests/conftest.py` 已为测试默认设置该变量，并使用临时设置、日志、翻译缓存和工作区隔离用户环境。

## 3. 测试与检查

```bash
pytest
ruff check src tests scripts packaging
python3 scripts/update_translations.py --check --no-compile
```

Qt/GUI 测试应保持单进程，建议不使用 `pytest -n auto`；跨进程启动 Qt 时可能出现偶发的段错误。

真实工具端到端测试默认跳过，需要显式启用：

```bash
FRAME2X_E2E=1 pytest tests/test_e2e.py
```

测试按领域组织：核心图与调度、数据对象与格式校验、缓存与历史、节点组与 Pseudo 节点、各内置节点、工具发现、i18n 与布局、GUI offscreen 行为和打包守卫。外部工具测试会在工具不可用时自动跳过。

## 4. 项目结构

```text
src/frame2x/
├─core/             图模型、注册表、数据、调度、缓存、历史、Pseudo、插件与语言运行时
├─i18n/             语言注册与各语言的 GUI/核心译文资源
├─nodes/            内置节点定义与执行器
├─gui/              PySide6 画布、节点/连线图元、主窗口、设置、历史、预览与主题
├─app.py            GUI 入口
├─cli.py            无界面入口
├─paths.py          用户数据、设置、日志与翻译缓存路径
├─capabilities.py   统一能力探测入口与节点刷新范围
├─tools.py          外部程序、模型目录与 FFmpeg 能力探测
├─vulkan.py         Vulkan 设备枚举
├─anime4kcpp.py     Anime4KCPP 能力探测与选项
└─i18n_pseudo.py    伪本地化辅助
scripts/            检查、翻译、打包、产物守卫与冒烟脚本
packaging/          PyInstaller spec、入口脚本与桌面文件
presets/            内置节点组预设
tests/              单元、节点、GUI offscreen 与端到端测试
docs/               使用、工具、架构、开发、本地化与插件文档
licenses/           第三方许可证、FFmpeg attribution 与 OpenSSL 文本
```

## 5. 新增节点

1. 在 `src/frame2x/nodes/` 中新增模块，定义执行器和 `NodeDefinition`。
2. 执行器实现 `run(node, parameters, inputs, ctx)`，返回 `{输出端口: 数据对象}`。
3. 在 `src/frame2x/nodes/__init__.py` 导入模块以注册节点。
4. 为执行逻辑、参数校验和外部命令参数生成添加测试；调用外部工具时添加受 `FRAME2X_E2E` 保护的端到端测试。

```python
from ..core.executor import ExecutionContext, NodeExecutor
from ..core.i18n import tr
from ..core.registry import FRAME_SEQUENCE, REGISTRY, NodeDefinition, PortDef


class MyExecutor(NodeExecutor):
    def run(
        self,
        node,
        parameters: dict,
        inputs: dict,
        ctx: ExecutionContext,
    ) -> dict:
        frames = inputs["frames"]
        ctx.log(tr("开始处理"))
        ctx.progress(0.0)
        ctx.check_cancel()
        # 示例直接透传输入；实际节点应将产物写入 ctx.work_dir，
        # 并返回相应的类型化数据对象。
        ctx.progress(1.0)
        return {"frames": frames}


REGISTRY.register(
    NodeDefinition(
        type="my_node",
        label="我的节点",
        category="帧序列",
        description="示例处理节点",
        inputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        outputs=(PortDef("frames", "帧序列", FRAME_SEQUENCE),),
        executor=MyExecutor,
    )
)
```

### 执行器约定

- 参数和输入在提交时已快照，执行器不得修改 `NodeInstance` 或上游数据对象。
- 产物写入 `ctx.work_dir`，或通过 `ctx.resolve()` 解析到工作区内的目标路径；启用缓存时 `ctx.work_dir` 指向缓存 staging 目录。
- 长任务检查 `ctx.check_cancel()`，外部命令优先使用 `run_process()`。
- 可预期失败抛出 `ExecutionError`，消息面向用户；进度和日志通过 `ctx.progress()`、`ctx.log()` 上报。
- 需要独占 GPU 的执行器设置 `gpu = True`，由调度器的 GPU 信号量串行化。
- 不在工作线程中操作 Qt。

### 参数与节点能力

- `ParamDef.kind` 支持 `text`、`path`、`path_list`、`int`、`float`、`choice`、`multi_choice` 和 `bool`。
- `choices` 可为静态元组或回调；`visible_when`、`validator`、`depends_on`、`affects_cache`、`required` 和 `section` 等字段控制可见性、校验、依赖与缓存语义。
- `NodeInterface` 用于声明多种输入形态，`sections` 用于多段布局；`template_builder` 和 `template_active_params` 用于命令模板；`cacheable_when` 可按参数跳过缓存。
- 声明式 JSON 插件的字段较少且仍属实验性，见 [声明式节点插件](plugins.md)。

### 新增端口类型

1. 在 `core/registry.py` 定义类型常量。
2. 在 `core/data_types.py` 注册 `DataTypeSpec`（序列化 ID、预览类别、路径与格式信息等）。
3. 在 `gui/theme.py` 补充端口颜色。
4. 为数据对象、连接校验和执行器补充测试。

## 6. 打包

当前打包流程用于本地构建和验证，不依赖 CI：

```bash
pip install -r requirements-package.lock
pip install -e . --no-deps
python3 scripts/build_package.py --clean --archive
python3 scripts/smoke_bundle.py dist/frame2x-app --gui-smoke
```

`requirements-package.lock` 已包含运行时依赖，可以从干净环境直接建立打包环境，不需要先安装开发锁。`build_package.py` 会校验 `.ts`，将其编译到 `build/i18n/`，再由 `packaging/frame2x.spec` 把翻译源和预编译的 `.qm` 一并放入 onedir 包（GUI 与无界面 CLI）。脚本还会复制 `LICENSE`、`README.md`、`THIRD_PARTY_LICENSES.md`、完整 `docs/` 与 `licenses/` 目录和 Linux desktop 文件，写入 `build-info.json`，并默认运行产物守卫。`--archive` 会生成当前平台的 `.zip` / `.tar.gz` 和 `.sha256`。

- `--clean`：清理旧的 bundle、PyInstaller 工作目录和当前平台归档。
- `--prepare-only`：只校验和编译翻译，不运行 PyInstaller。
- `--strict-python`：要求当前 Python 与打包版本（3.12）一致。
- `--skip-translations-check`、`--no-guard`：仅用于本地调试时跳过对应检查。
- `scripts/package_guard.py <bundle>`：单独复核分发文档、资源、翻译和禁止打包的文件。
- `scripts/smoke_bundle.py <bundle> --gui-smoke`：在隔离设置和工作区下验证 CLI、Vulkan 探测与 GUI 启动。
- `scripts/check_release_version.py vX.Y.Z`：可选地校验发布 tag 与 `frame2x.__version__` 一致。

## 7. 代码约定

- `core/`、`nodes/`、`tools.py`、`paths.py`、`vulkan.py` 和 `anime4kcpp.py` 不依赖 PySide6；GUI、CLI 和测试共用同一套图模型与执行引擎。
- 参数读取使用 `effective_parameters()` / `current_parameters()`，缺失值回落到定义中的默认值；执行器不要直接修改节点实例。
- 节点参数和输出中的相对路径以工作区为基准解析，日志记录绝对路径。
- 画布编辑通过 `NodeCanvas` / `gui/commands.py` 的快照命令修改 `WorkflowGraph`，不要在界面外直接改图。
- 修改图格式、组格式、历史格式、缓存键或调度语义时，同步更新格式版本、迁移和 `docs/architecture.md`。
- 新增或修改用户可见文本时，按 [本地化](i18n.md) 更新源文本与 `.ts`，并运行翻译校验。
- 修改核心行为或界面交互时补充对应测试；提交前运行测试、ruff 和 `git diff --check`。
