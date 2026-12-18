# frame2x-app

frame2x-app 是一个节点式媒体处理桌面应用。工作流由视频、帧序列、图片集、
RIFE 插帧、Real-CUGAN 超分和视频/图片输出等节点组成，可编辑、保存并执行 DAG。

默认链路：

```text
视频输入 → 视频拆分 → RIFE 插帧 → Real-CUGAN 超分 → 视频编码
```

## 功能

- 节点式工作流编辑：拖动、缩放、框选、连线、改线、删除，支持撤销 / 重做和复制粘贴。
- 节点参数在画布上直接编辑；视频输入选择文件后即时显示格式信息。
- 端口按类型连接，支持 Video、FrameSequence、ImageSet、Audio 四种数据类型。
- DAG 拓扑校验、失败阻断、取消运行、进度和日志。
- 参数校验与输入约束统一由节点定义、图校验和 GUI 共用；两端端口存在但类型不匹配的连接保留在画布上并以错误样式标出，悬停或选中可查看原因，右键可删除或启用；端口不存在的连接不显示。
- 运行支持跳过选中节点、取消中间状态、重试失败分支及可选重跑上游；运行期间画布只读，执行历史可恢复为新的工作流副本。
- 历史节点可以固定某次运行的类型化产物作为只读来源，不重新执行记录中的上游。
- 视频拆分同时输出帧序列和独立音轨，支持 PNG/JPEG/WebP 和图像质量控制。
- 视频编码可接收帧序列或视频，支持 H.264/HEVC/AV1 软件编码，以及可选的 NVENC/QSV/AMF 硬件编码；提供 CRF/恒定质量、VBR、CBR、软件编码器双遍 VBR、平均/最大码率和码率控制缓冲区，以及按编码器动态显示的 Tune 菜单、H.264 10-bit/可用 4:2:2 格式、MP4/MKV/MOV/WebM 和 copy/AAC/Opus/FLAC/无音轨输出。
- 可从磁盘载入已有帧序列；也可导入单图、跨目录有序图片队列或目录中的全部图片，交给 Real-CUGAN 独立超分。
- 超分节点还包括 Anime4KCPP、Real-ESRGAN、RealSR、SRMD 和 waifu2x；插帧节点还包括 CAIN、DAIN 和 IFRNet。
- VFR 视频默认按标称帧率转为 CFR 以保持时长和音画同步，也可选择保留平均帧率或拒绝。
- 右侧预览面板可即时预览图片输入、帧序列输入和视频输入；图片集可切换并浏览懒加载
  缩略图，帧序列可逐帧或按帧率播放，视频支持播放/拖动/静音。处理节点运行中显示已生成
  的临时帧，完成后切换为正式结果；参数修改后，旧结果明确标为上次结果。
- 节点组：双击进入组编辑，组输入/输出端点可增删改名，外部端口随内部连接自动变化；
  支持解散与预设导入导出。预设实例化时会复制成工作流内的独立定义，修改实例不影响预设。
- 输出缓存：参数与输入未变时跳过节点，只重新执行受影响的部分。
- 深色 / 浅色主题，可在「视图 → 外观」切换并记住选择。
- ncnn 节点显示检测到的 Vulkan 设备名称。
- 工作流保存为带版本号的 JSON；提供无界面执行入口。
- 当前产品范围以内置官方节点和节点组为主；自定义命令、用户自定义节点与第三方插件扩展暂缓。

## 环境要求

- Python 3.10+
- FFmpeg / FFprobe
- RIFE、Real-CUGAN、Real-ESRGAN、RealSR、SRMD、waifu2x、CAIN、DAIN、IFRNet 及对应模型
- Anime4KCPP（模型内置于可执行文件）
- Vulkan 驱动；无独立 GPU 时可使用 CPU Vulkan，速度较慢
- Anime4KCPP 的 OpenCL / CUDA 后端需要对应的显卡驱动；不可用时仍可使用 CPU 后端
- 硬件编码为可选项，需要对应显卡驱动和包含 NVENC/QSV/AMF 的 FFmpeg 构建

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

应用不随安装包分发 FFmpeg、ncnn-vulkan 工具、Anime4KCPP 或模型文件；需要自行准备。
查找顺序、推荐目录结构和模型发现规则见 [外部工具与模型](docs/tools.md)。

可用 `frame2x-run --check-env` 检查解析结果。

## 日志

日志写入 `<用户数据目录>/logs/frame2x.log`（轮转）。未捕获的 Python 异常写
`crash-*.log` 并弹出诊断提示；原生致命错误写 `native-crash-*.log`。异常退出后的下次
启动会提示打开日志目录，也可从「帮助 → 打开日志目录」进入。可用 `FRAME2X_LOG_DIR`
指定其他日志目录。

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
编码默认使用 `copy` 复用音轨；也可按目标封装改为 AAC、Opus、FLAC 或丢弃音轨。
视频编码默认使用 `libx264`。软件编码器包括 `libx264`、`libx265` 和 `libsvtav1`；
硬件编码器只有在本地探测确认当前机器可用后才会出现在列表中；首次探测结果会缓存，也可在
设置页重新探测。硬件质量参数按后端显示为 NVENC CQ、QSV ICQ 或 AMF QVBR，不与软件 CRF 混淆。

拆分和编码节点都可以打开「使用命令模板」，用 `{video}`、`{frames}`、`{audio}`、
`{output}` 等路径变量自行拼出完整的 FFmpeg 命令；每行一条命令，不经过 shell。
模板模式不写输出缓存。

### 图片与外部帧序列

- 「帧序列输入」把磁盘目录中的编号图片作为有帧率的 `FrameSequence`，可继续接 RIFE、Real-CUGAN 和视频编码。
- 「图片输入」提供单张、文件队列、文件夹三种模式，统一输出无序时间语义的 `ImageSet`；文件夹模式可选择是否包含子目录。
- 文件队列保持添加顺序，列表内可拖放重排；图片格式支持 PNG、JPEG 和 WebP。
- Real-CUGAN 切换到「图片集」模式后逐图独立超分，不会把图片集当成帧序列。
- 「图片导出」始终写入目录。默认命名为 `000001_原名.<实际扩展名>`，可关闭序号；发生重名时自动追加 `_1`、`_2`，不会覆盖已有文件。
- 图片输入直接引用源文件，不复制到工作区；Real-CUGAN 运行时才会把输入暂存到节点临时目录，图片导出生成持久副本。

运行失败后可用「运行 → 重试失败分支」只重跑失败节点及其下游，未变化的上游继续
命中缓存。失败节点的缓存键会持久记录，后续普通运行也不会回退到旧缓存，直到节点
成功重跑或执行「清除失败状态」；清除只删除标记，保留旧缓存与产物，因此之后仍可
命中旧输出。运行期间不能再次启动运行、单节点重跑或重试，也不允许修改画布；平移、缩放、选择、预览和打开已有产物的操作仍可用。

## 画布操作

| 操作 | 方式 |
|---|---|
| 添加节点 | 工具栏「＋ 添加节点」或右键画布 |
| 连接 | 从输出端口拖到输入端口；类型不匹配时保留为错误连接 |
| 改线 / 断开 | 从已连接的输入端口拖出，重新连接；拖到空白处断开 |
| 删除节点 / 连线 | 选中后按 Delete，或右键删除 |
| 移动节点 | 拖动节点 |
| 平移 / 缩放 | 中键拖动 / 滚轮 |
| 框选 | 在空白处左键拖动 |
| 适应视图 | Ctrl+0 |
| 撤销 / 重做 | Ctrl+Z / Ctrl+Shift+Z |
| 复制 / 粘贴节点 | Ctrl+C / Ctrl+V（画布获得焦点时） |
| 对齐 / 等距分布 | 「编辑 → 对齐与分布」 |
| 节点吸附 | 默认开启，可在「视图 → 节点吸附」切换并记住状态；按住 Alt 临时关闭 |
| 创建节点组 | 选中节点后 Ctrl+G |
| 进入节点组 | 双击组节点 |
| 退出节点组 | Alt+Up / 组内右键空白处 / 点击画布左上角路径 |
| 运行全部 / 运行选中 | F5 / Shift+F5 |
| 重跑选中节点（忽略缓存） | Ctrl+Shift+F5 |
| 取消运行 | Ctrl+. |

节点参数或输入依赖修改后显示为 stale，下次运行生效；只改调优参数不会误报，改回上次执行值会恢复原状态。运行中的任务使用启动时的图和参数快照。拖动节点时会按其他节点的边缘/中心吸附并显示辅助线；对齐和等距分布各形成单步撤销。

复制只写入 frame2x 私有 MIME，不产生可被普通应用读取的文本 JSON。多节点复制保留选区内全部连接，
包括当前未启用的连接；跨工作流粘贴会为新节点重新生成 ID，并一并克隆所需的节点组定义。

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

节点结果按参数、输入和外部工具文件签名缓存在 `cache/<key>/`，产物写入该目录的 `products/`。
再次运行未变化的部分直接复用；「文件 → 清理输出缓存…」可清空缓存。每次运行结束后按
容量上限淘汰最久未使用的条目（默认 8 GiB，`FRAME2X_CACHE_MAX_BYTES` 可调，0 关闭）。

每次运行还会在 `history/<run-id>.json` 记录完整工作流快照、实际执行子图、参数、输入来源、
执行 ID、定义版本、输入模式和类型化输出，默认保留最近 100 次
（`FRAME2X_HISTORY_MAX_RUNS` 可调）。「运行 → 执行历史…」支持按运行、状态和节点类型
多选筛选，查看来源与磁盘占用，删除选中记录或清空非固定记录，导出或删除单个产物，并把
历史工作流恢复为新的未保存副本；恢复后不会自动运行，缓存仍有效时会正常命中。

每次运行同时写 `history/<run-id>.log.jsonl` 全量结构化日志。历史节点从某条成功/缓存记录实例化，
输出记录中的类型化产物，不重新执行其来源子图。其产物由工作区 `pins.json` 固定，缓存淘汰、
清理输出缓存和清理旧运行目录都会跳过 pinned 路径。固定记录按工作流路径或当前会话校验；
路径暂时不可访问或尚未重新验证的记录会保留保护并显示为「未验证」，可在「文件 → 历史产物固定…」
中检查；只有能确定失效的孤立固定记录才会进入清理候选。删除历史节点会释放对应固定记录，撤销后自动恢复。`frame2x-run --no-history`
关闭历史与日志写入。失败标记写在对应缓存条目的
`failed.json` 中，用于阻止旧缓存回退，直到清除失败状态或节点成功重跑；标记随缓存条目一起
淘汰或清理。

节点组预设从 `FRAME2X_GROUP_PRESETS`、软件内置 `presets/groups/` 和工作区 `groups/`
读取；「编辑」菜单提供创建、解散、另存为预设和添加预设。添加菜单只列预设，不列当前
文档里的组定义；实例化时会复制出新定义，组内修改不会回写预设。

## 无界面运行

```bash
frame2x-run workflow.json
frame2x-run workflow.json --target <node-id> --workspace ./work
frame2x-run workflow.json --no-cache    # 忽略缓存，强制重新执行
frame2x-run workflow.json --force       # 只重跑目标节点，上游仍用缓存
frame2x-run workflow.json --skip <node-id>  # 跳过节点，下游因缺少输出而阻断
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
  anime4kcpp.py Anime4KCPP 能力探测与选项
  vulkan.py Vulkan 设备枚举
tests/      单元测试、GUI offscreen 测试、端到端测试
docs/       架构、开发与工具文档
```

## 文档

- [架构](docs/architecture.md)
- [开发](docs/development.md)
- [外部工具与模型](docs/tools.md)

## 许可与第三方工具

frame2x-app 以 MIT License 发布，完整文本见 [LICENSE](LICENSE)

第三方组件：

| 项目 | 许可 |
|---|---|
| [PySide6](https://pypi.org/project/PySide6/) |  LGPLv3（上游亦提供 GPLv3 和商业许可） |
| [FFmpeg](https://www.ffmpeg.org/) | LGPLv2.1+/GPLv2+（取决于具体构建） |
| [nihui/rife-ncnn-vulkan](https://github.com/nihui/rife-ncnn-vulkan) | MIT License |
| [nihui/realcugan-ncnn-vulkan](https://github.com/nihui/realcugan-ncnn-vulkan) | MIT License |
| [xinntao/Real-ESRGAN-ncnn-vulkan](https://github.com/xinntao/Real-ESRGAN-ncnn-vulkan) | MIT License |
| [nihui/realsr-ncnn-vulkan](https://github.com/nihui/realsr-ncnn-vulkan) | MIT License |
| [nihui/srmd-ncnn-vulkan](https://github.com/nihui/srmd-ncnn-vulkan) | MIT License |
| [nihui/waifu2x-ncnn-vulkan](https://github.com/nihui/waifu2x-ncnn-vulkan) | MIT License |
| [nihui/cain-ncnn-vulkan](https://github.com/nihui/cain-ncnn-vulkan) | MIT License |
| [nihui/dain-ncnn-vulkan](https://github.com/nihui/dain-ncnn-vulkan) | MIT License |
| [nihui/ifrnet-ncnn-vulkan](https://github.com/nihui/ifrnet-ncnn-vulkan) | MIT License |
| [TianZerL/Anime4KCPP](https://github.com/TianZerL/Anime4KCPP) | MIT License（核心）；GPLv3（启用 video module 的 CLI） |

本仓库不包含上述第三方组件的二进制、模型或权重。使用者需自行获取，并遵守对应版本和
构建的许可证。若分发包含上述组件的产品，请自行核对并履行对应许可证的版权声明、协议
附带及源码/替换义务
