# frame2x-app

frame2x-app 是一个节点式视频处理桌面应用。工作流由视频输入、视频拆分、RIFE 插帧、
Real-CUGAN 超分和视频编码等节点组成，可编辑、保存并执行 DAG。

默认链路：

```text
视频输入 → 视频拆分 → RIFE 插帧 → Real-CUGAN 超分 → 视频编码
```

## 功能

- 节点式工作流编辑：拖动、缩放、框选、连线、改线、删除，支持撤销 / 重做。
- 节点参数在画布上直接编辑；视频输入选择文件后即时显示格式信息。
- 端口按类型连接，支持 Video、FrameSequence、Audio 三种数据类型。
- DAG 拓扑校验、失败阻断、取消运行、进度和日志。
- 视频拆分同时输出帧序列和独立音轨；编码节点默认直接复制音轨。
- 右侧预览面板显示选中帧序列节点的预览、帧数与分辨率；组编辑中会映射到该实例
  上次运行的内部产物。
- 节点组：双击进入组编辑，组输入/输出端点可增删改名，外部端口随内部连接自动变化；
  支持解散与预设导入导出。预设实例化时会复制成工作流内的独立定义，修改实例不影响预设。
- 输出缓存：参数与输入未变时跳过节点，只重新执行受影响的部分。
- 深色 / 浅色主题，可在「视图 → 外观」切换并记住选择。
- ncnn 节点显示检测到的 Vulkan 设备名称。
- 工作流保存为带版本号的 JSON；提供无界面执行入口。

## 环境要求

- Python 3.10+
- FFmpeg / FFprobe
- rife-ncnn-vulkan、realcugan-ncnn-vulkan 及模型
- Vulkan 驱动；无独立 GPU 时可使用 CPU Vulkan，速度较慢

## 安装

```bash
python3 -m venv .venv
.venv/bin/python -m pip install -e .
```

Windows：

```bat
py -m venv .venv
.venv\Scripts\python -m pip install -e .
```

依赖版本在 `pyproject.toml` 中固定，并提供完整锁文件。需要可复现环境时：

```bash
.venv/bin/python -m pip install -r requirements-dev.lock
.venv/bin/python -m pip install -e . --no-deps
```

## 运行

```bash
frame2x-app      # 启动 GUI
frame2x          # 兼容命令，等同于 frame2x-app
frame2x-run      # 无界面运行工作流
```

也可以直接运行模块：

```bash
.venv/bin/python -m frame2x
```

## 外部工具

应用不随安装包分发 FFmpeg、RIFE、Real-CUGAN 或模型文件；需要自行准备。

查找顺序：

1. 环境变量 `FRAME2X_FFMPEG`、`FRAME2X_FFPROBE`、`FRAME2X_RIFE`、`FRAME2X_REALCUGAN`
2. 设置文件中的显式路径（默认 `<用户数据目录>/settings.json`，可用 `FRAME2X_SETTINGS` 指定其他文件）
3. 设置文件中的 `tool_root`、应用目录/用户数据目录/当前目录下的 `tools/`
4. 系统 `PATH`

推荐目录结构：

```text
tools/
  ffmpeg-*/bin/ffmpeg
  ffmpeg-*/bin/ffprobe
  rife-ncnn-vulkan-*/
    rife-ncnn-vulkan
    rife-v4.6/
  realcugan-ncnn-vulkan-*/
    realcugan-ncnn-vulkan
    models-se/
    models-pro/
```

模型目录默认从可执行文件同级目录扫描，也可在设置文件的 `models` 中指定。
工具或模型缺失时，节点会给出明确错误。

```bash
frame2x-run --check-env
```

`--check-env` 会打印设置文件位置、解析到的工具路径、来源和模型数量；缺失时以非零状态退出。

## 日志

日志写入 `<用户数据目录>/logs/frame2x.log`（轮转），崩溃时写 `crash-*.log` 并弹出提示。
可用 `FRAME2X_LOG_DIR` 指定其他日志目录。

## 设置

「编辑 → 设置…」（Ctrl+,）可编辑工作区、工具路径、模型目录和运行上限。
设置保存在 `<用户数据目录>/settings.json`，可用 `FRAME2X_SETTINGS` 指定其他文件。
工具与模型不随应用分发；工作区、界面语言更改在重启后生效。
界面语言支持跟随系统、简体中文和 English。界面文案、节点元数据、运行状态、日志、错误提示和命令行输出都会跟随所选语言；
切换语言需要重启。语言名称本身保持各自母语写法（例如「简体中文」）。
翻译资源的维护流程见 [docs/i18n.md](docs/i18n.md)。

## 快速开始

1. 启动后载入示例工作流。
2. 在「视频输入」节点选择视频；节点会显示分辨率、帧率、时长、编码和音频信息。
3. 按 **F5** 运行全部，或选中节点后按 **Shift+F5** 运行到该节点。
4. 运行完成后双击节点打开输出。
5. 使用「文件 → 保存」保存工作流 JSON。

编码节点默认输出到 `outputs/encoded.mp4`。相对路径相对于工作区解析。

「视频拆分」输出帧序列和音频两个端口。将音频输出接到编码节点的「音频输入」后，
编码默认使用 `copy` 复用音轨；也可改为 AAC 重编码。

拆分和编码节点都可以打开「使用命令模板」，用 `{video}`、`{frames}`、`{audio}`、
`{output}` 等路径变量自行拼出完整的 FFmpeg 命令；每行一条命令，不经过 shell。
模板模式不写输出缓存。

运行失败后可用「运行 → 重试失败分支」只重跑失败节点及其下游，未变化的上游继续
命中缓存。失败节点的缓存键会持久记录，后续普通运行也不会回退到旧缓存，直到节点
成功重跑或执行「清除失败状态」；清除只删除标记，保留旧缓存与产物，因此之后仍可
命中旧输出。运行期间不能再次启动运行、单节点重跑或重试。

## 画布操作

| 操作 | 方式 |
|---|---|
| 添加节点 | 工具栏「＋ 添加节点」或右键画布 |
| 连接 | 从输出端口拖到输入端口 |
| 改线 | 从已连接的输入端口拖出，重新连接 |
| 删除节点 / 连线 | 选中后按 Delete，或右键删除 |
| 移动节点 | 拖动节点 |
| 平移 / 缩放 | 中键拖动 / 滚轮 |
| 框选 | 在空白处左键拖动 |
| 适应视图 | Ctrl+0 |
| 撤销 / 重做 | Ctrl+Z / Ctrl+Shift+Z |
| 创建节点组 | 选中节点后 Ctrl+G |
| 进入节点组 | 双击组节点 |
| 退出节点组 | Alt+Up / 组内右键空白处 / 点击画布左上角路径 |
| 运行全部 / 运行选中 | F5 / Shift+F5 |
| 重跑选中节点（忽略缓存） | Ctrl+Shift+F5 |
| 取消运行 | Ctrl+. |

节点参数修改后显示为 stale，下次运行生效。运行中的任务使用启动时的图和参数快照。

## 工作区

默认位置：

- Linux：`$XDG_DATA_HOME/frame2x-app` 或 `~/.local/share/frame2x-app`
- Windows：`%LOCALAPPDATA%\frame2x-app`
- macOS：`~/Library/Application Support/frame2x-app`

可用 `FRAME2X_WORKSPACE` 覆盖。

每次运行在 `runs/<run-id>/<node-id>/` 下保存未启用缓存时的中间文件。运行目录视为
临时空间：每次运行开始前清理更早的目录，只保留最近一次运行（`FRAME2X_KEEP_RUNS` 可调），
当前运行会新建自己的目录；「文件 → 清理旧的中间产物…」可手动执行同一策略并显示释放
空间。最近一次运行保留给预览与排查，最终输出和输出缓存不受影响。

节点结果按参数、输入和工具版本缓存在 `cache/<key>/`，产物写入该目录的 `products/`。
再次运行未变化的部分直接复用；「文件 → 清理输出缓存…」可清空缓存。每次运行结束后按
容量上限淘汰最久未使用的条目（默认 8 GiB，`FRAME2X_CACHE_MAX_BYTES` 可调，0 关闭）。

每次运行还会在 `history/<run-id>.json` 记录节点参数快照、输入来源和产物状态，默认
保留最近 100 次（`FRAME2X_HISTORY_MAX_RUNS` 可调）。「运行 → 执行历史…」可查看；
`frame2x-run --no-history` 关闭写入。失败缓存键记录在 `state/failures.json`，用于阻止
旧缓存回退，直到清除失败状态或节点成功重跑；缓存条目消失后标记会在启动/下次运行时
自动清理，文件最多保留 500 条。

节点组预设从 `FRAME2X_GROUP_PRESETS`、软件内置 `presets/groups/` 和工作区 `groups/`
读取；「编辑」菜单提供创建、解散、另存为预设和添加预设。添加菜单只列预设，不列当前
文档里的组定义；实例化时会复制出新定义，组内修改不会回写预设。

## 无界面运行

```bash
frame2x-run workflow.json
frame2x-run workflow.json --target <node-id> --workspace ./work
frame2x-run workflow.json --no-cache    # 忽略缓存，强制重新执行
frame2x-run workflow.json --force       # 只重跑目标节点，上游仍用缓存
```

日志写入 stderr，退出码：成功 0，运行失败 1，文件或图错误 2。

## 测试

```bash
.venv/bin/python -m pip install -e ".[dev]"
.venv/bin/python -m pytest -n auto   # 并行
.venv/bin/python -m pytest           # 单进程
```

默认测试包含图模型、调度器和 GUI offscreen 测试。真实工具端到端测试默认跳过：

```bash
FRAME2X_E2E=1 .venv/bin/python -m pytest tests/test_e2e.py
```

## 项目结构

```text
src/frame2x/
  core/     图模型、注册表、数据对象、调度器、缓存、进程执行
  nodes/    内置节点定义与执行器
  gui/      PySide6 画布、节点、主窗口、主题、预览
  cli.py    无界面运行入口
  tools.py  外部程序与模型发现
  vulkan.py Vulkan 设备枚举
tests/      单元测试、GUI offscreen 测试、端到端测试
docs/       架构与开发文档
```

## 文档

- [架构](docs/architecture.md)
- [开发](docs/development.md)

## 许可与第三方工具

frame2x-app 以 MIT License 发布，完整文本见 [LICENSE](LICENSE)

第三方组件：

| 项目 | 许可 |
|---|---|
| [PySide6](https://pypi.org/project/PySide6/) |  LGPLv3（上游亦提供 GPLv3 和商业许可） |
| [FFmpeg](https://www.ffmpeg.org/) | LGPLv2.1+/GPLv2+（取决于具体构建） |
| [nihui/rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) | MIT License |
| [nihui/realcugan-ncnn-vulkan](https://github.com/nihui/realcugan-ncnn-vulkan) | MIT License |

本仓库不包含上述第三方组件的二进制、模型或权重。使用者需自行获取，并遵守对应版本和
构建的许可证。若分发包含上述组件的产品，请自行核对并履行对应许可证的版权声明、协议
附带及源码/替换义务
