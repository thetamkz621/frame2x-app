# 架构

## 1. 分层

```text
GUI / PySide6                 编辑、展示、运行观察
  MainWindow
  NodeCanvas / NodeItem / EdgeItem
        │
        │ WorkflowGraph + 回调
        ▼
Core（不依赖 Qt）             图模型、调度、数据、进程
  graph / registry / data / clipboard
  executor / scheduler
        │
        ▼
Nodes（不依赖 Qt）            内置节点的定义与执行器
        │
        ▼
外部程序 · 文件系统 · 工作区
```

约束：

1. `src/frame2x/core/` 和 `src/frame2x/nodes/` 不导入 PySide6。
2. GUI 编辑 `WorkflowGraph`，不直接执行节点。
3. 节点执行器不操作图形项，只通过 `ExecutionContext` 上报日志和进度。
4. 工作流可脱离 GUI 保存、加载和运行。

## 2. 图模型

`WorkflowGraph` 是唯一数据源，包含 `NodeInstance` 和 `Edge`。

- `NodeDefinition`：程序内置的节点类型定义，包含端口、参数、执行器、分类、颜色、
  生命周期和外部工具声明。定义不写入工作流文件。
- `NodeInstance`：节点 ID、类型、画布位置和当前参数值。同一类型可有多个实例。
- `Edge`：源节点/端口、目标节点/端口，全部使用稳定 ID。

端口类型为 `video`、`frame_sequence`、`image_set`、`audio`。每个输入端口最多一条连接，
无论该连接是否有效；新连接会替换旧连接。连接前检查节点/端口存在、非自连接和无环，
循环检查也覆盖未启用连接。端口类型不匹配不会阻止保存：连接以 `enabled=false` 保留；两端端口仍存在时画布显示错误，端口不存在的连接不绘制；
执行与校验只使用活动边。

节点组：`WorkflowGraph.groups` 用 `GroupDefinition` 保存可复用子图，包含内部节点、边
和组内哨兵节点（`__group_input__` / `__group_output__`）的端点。端点不存储类型，
完全由内部连线推导；未连接的端点不对外暴露。组实例的 `type` 就是组 id，
`WorkflowGraph.definition_for()` 会把推导出的端口当作普通节点定义返回。工作流当前格式
版本为 5；没有节点组时不写 `groups` 字段。

参数由 `ParamDef` 描述，`kind` 支持 `text`、`path`、`path_list`、`int`、`float`、`choice`、`bool`。
`choices` 可以是静态元组，也可以是返回元组的函数；后者用于延迟 Vulkan 设备枚举等
昂贵操作，由 GUI 构建设备下拉框时求值。

工作流 JSON：

```json
{
  "format": "frame2x.workflow",
  "version": 1,
  "nodes": [
    {"id": "n...", "type": "rife", "position": [600, 0], "parameters": {}}
  ],
  "edges": [
    {"source_node": "n...", "source_port": "frames",
     "target_node": "n...", "target_port": "frames"}
  ]
}
```

运行前对目标子图的活动边校验：类型已注册、端口存在且类型一致、必填输入已连接、无环。
未启用连接不参与执行和校验；未参与本次运行的其他节点不会阻塞执行。

## 3. 数据对象

| 对象 | 内容 |
|---|---|
| `VideoData` | 路径、宽高、平均/标称帧率、VFR 标记、帧数、时长、是否有音轨、视频/音频编码 |
| `FrameSequence` | 帧目录、帧率、宽高、帧数、编号规则、是否连续；可选 FrameTimeline 与 ChunkPlan |
| `ImageSet` | 有序独立图片项；每项含路径、宽高和源文件名，可选统一输出根目录；无 FPS 或时间语义 |
| `AudioData` | 音频路径、时长、编码、采样率、声道数 |

节点之间传递数据对象，不传递裸路径。端口类型、缓存 payload 名和预览类别由
`core/data_types.py` 的统一注册表维护。工作流 v5 还保存稳定 workflow ID、Edge ID、
node definition version/variant 以及 namespaced metadata/extensions；默认值保持省略。保存时按执行图摘要递增 revision。

声明式 JSON 插件基础保留为实验性结构缓冲（`FRAME2X_NODE_PLUGINS`），当前不纳入产品计划；
近期只维护内置官方节点，并通过官方节点组进行组合扩展。详见 `docs/plugins.md`。

音频是独立数据流：

- 「视频拆分」输出 `FrameSequence` 和 `AudioData` 两个产物；无音轨时音频输出为 `None`。
- RIFE 只处理帧序列；Real-CUGAN 可处理帧序列或图片集，图片集中每张图独立处理。
- 「视频编码」支持 FrameSequence 或 Video 两种输入模式，并可接收独立 `AudioData`；音频默认 copy，也可 AAC 重编码。
- 拆分使用 `start` / `duration` 裁剪时，帧与音频使用相同范围。

`FrameSequence` 扫描时识别文件编号是否连续：连续时编码使用 FFmpeg image2 输入，
否则写入 `ffconcat` 列表回退。

`ImageSet` 只表示一批互不关联的图片。单张图片是只有一项的图片集；文件队列保持显式
顺序和重复项，文件夹模式使用稳定的自然排序。Real-CUGAN 在运行时按顺序暂存到临时
目录并要求输入输出数量一致；图片导出默认使用 `000001_原名.<ext>`，关闭序号后若重名
则自动追加 `_1`、`_2`。图片输入引用源文件，只有超分临时输入和最终导出会复制文件。

## 4. 执行引擎

默认运行目标是所有终端节点（没有出边的节点）。选中节点运行或「运行到此节点」时，
目标是该节点及其全部祖先。

调度流程：

1. 展开节点组：内部节点 id 变为 `<实例id>::<内部id>`，组输入端点扇出到其内部消费者，
   组输出端点取内部生产者；嵌套组递归展开，组定义之间出现循环时直接报错。
2. 对目标子图做校验和拓扑排序。
3. 在提交节点时快照参数和上游输出。
4. 计算缓存键并查询 `<workspace>/cache/<key>/manifest.json`；命中且产物未变则不执行。
   未命中时把节点的工作目录指向 `cache/<key>/products/`，产物直接写在那里。
5. 就绪节点提交到线程池，默认最多 3 个并发。
6. GPU 节点（RIFE / Real-CUGAN）通过全局信号量串行执行，默认并发 1。
7. 汇总 `RunReport`，并把本次运行写入执行历史（成功、失败、取消都会记录）。

节点状态：

| 状态 | 含义 |
|---|---|
| idle | 未运行 |
| queued | 已进入本次执行计划 |
| running | 正在执行 |
| cancelling | 已收到取消请求，正在等待外部进程退出 |
| skipped | 用户显式跳过 |
| succeeded | 成功并提交输出 |
| cached | 输入和参数未变，复用缓存结果 |
| replayed | 从执行历史加载固定产物，未执行节点 |
| failed | 执行失败 |
| blocked | 上游失败、被跳过或依赖未满足 |
| cancelled | 用户取消 |

上游失败只阻断下游，独立分支继续执行。成功、缓存命中或历史回放节点的输出会被下游使用。
取消会设置取消事件并终止外部进程树；运行中的节点先进入 cancelling，未开始的节点
标记为 cancelled。外部进程的宽限期由 `FRAME2X_CANCEL_TIMEOUT` 控制，默认 5 秒；
默认清理未提交的半成品，设置 `FRAME2X_RETAIN_PARTIAL=1` 可保留用于调试。
跳过节点不会触发失败传播，但其下游因缺少输出而标记为 blocked。

输出缓存以节点类型、有效参数、输入文件状态、上游缓存键、程序版本、节点声明的外部
程序指纹（`NodeDefinition.tools`）及可选源文件树签名（`NodeDefinition.cache_signature`）
计算 SHA-256 键。清单记录参数、输入键和类型化输出；图片集会记录全部文件状态；
读取时要求清单格式/版本匹配、每个产物仍存在且大小与修改时间未变，否则视为未命中。
临时节点的产物先写入 `cache/<key>/products/.stage-<id>/`，提交成功后才由 manifest
引用；失败或取消只清理未提交的 stage，不会覆盖旧缓存结果。清理 `runs/` 不影响缓存；
编码等持久输出仍写到用户指定的路径。同一张图里两个完全相同的节点共享键，调度器用
按键锁让第一个执行、第二个复用清单。命中会刷新清单修改时间；每次运行结束后按容量预算
（默认 8 GiB，`FRAME2X_CACHE_MAX_BYTES`，0 关闭）从最久未使用的条目开始淘汰，
当前运行用到的键始终保留。缓存读写失败只记日志，不影响运行；
`Scheduler(use_cache=False)` 或 `frame2x-run --no-cache` 可强制重新执行。

只想重算某个节点时，把它的 ID 传给 `Scheduler.run(..., force=[...])`：该节点跳过
清单查询但仍刷新清单，祖先照常命中缓存。GUI 的 Ctrl+Shift+F5 与
`frame2x-run --force` 使用这一入口；`skip=[...]` / `frame2x-run --skip` 可显式跳过
节点，`retry_failed_branch(include_upstream=True)` 可连同上游一起强制重跑。

失败后 GUI 提供「重试失败分支」：以最近一次 `RunReport` 中的失败节点为种子，取其
终端下游为目标，只强制失败节点重新执行；未变化的上游继续命中缓存，被阻断的下游在
上游成功后自然恢复。`Scheduler.run()` 不可重入，GUI 运行期间会拒绝新的运行、重跑
或重试请求。当前阶段运行时还会把画布切为只读：保留平移、缩放、选择和预览，禁止复制、
参数及图结构修改；新建/打开/载入示例会提示取消当前运行，其他会改图的二级操作直接禁用。

失败标记按缓存键记录在对应缓存条目内：节点失败时若旧 manifest 仍存在，写
`cache/<key>/failed.json`；后续运行即使 manifest 有效，也会跳过缓存并重新执行。
成功写入新 manifest 后自动删除标记；只有显式「清除失败状态」才会在保留 manifest 与
产物的情况下删除标记，让下一次运行重新命中旧输出。标记按计算身份（缓存键）记录，
参数或输入变化会得到新键，不会被旧失败误伤。

标记与缓存条目共享生命周期：LRU 淘汰、手动「清理输出缓存」、删除工作区或目录损坏
都会自然带走标记，不再需要独立的台账、容量上限或启动时清理。历史记录同时保存节点的
`cache_key`，重启后可用它和当前缓存标记做只读关联；节点徽标仍来自最近一次 `RunReport`。
旧版 `state/failures.json` 只在首次运行时一次性迁移到仍存在的缓存条目。

外部进程由 `core/executor.py` 统一启动：

- 合并 stdout/stderr，按行写入节点日志。
- 主线程每 100 ms 检查取消。
- POSIX 使用独立进程组，先 SIGTERM，5 秒后 SIGKILL。
- Windows 使用 `CREATE_NO_WINDOW`，取消时使用 `taskkill /T /F`。
- FFmpeg 的 `-progress pipe:1` 输出被解析为进度并从日志中过滤。
- RIFE / Real-CUGAN 的 `-v` 逐帧 `done` 输出被解析为帧进度并从日志过滤；4x 的两遍按保存帧数加权，节点底部显示「执行中 · [x/y]」（4x 为「执行中 · 第 n/N 遍 · [x/y]」）。

## 5. 工作区

`paths.default_workspace()` 使用平台数据目录，可由 `FRAME2X_WORKSPACE` 覆盖。

```text
<workspace>/
  runs/<run-id>/<node-id>/   中间帧、音频、临时视频、ffconcat 列表
  cache/<key>/manifest.json  参数、输入键与类型化输出
  cache/<key>/failed.json    可选：最近一次失败标记；随缓存条目淘汰
  cache/<key>/products/      该结果的中间产物（拆帧、RIFE、CUGAN 等）
  history/<run-id>.json      执行历史、图快照、类型化输出与产物状态
  history/<run-id>.log.jsonl 该次运行的结构化全量日志
  pins.json                  Pseudo 历史节点的产物固定台账
  outputs/                   编码节点默认输出
  tmp/
```

节点参数中的相对路径相对于工作区解析，日志输出绝对路径。每次运行使用新的 run-id，
不覆盖上一次的中间产物。

执行历史与 `runs/` 分离存放，清理中间产物不会删除历史。history v6 同时保存运行开始时的
完整工作流快照、组展开后的实际执行子图、节点参数、上游来源、类型化输出和产物路径。
产物状态区分 `available` / `released` / `deleted` / `missing`：文件存在且大小、修改时间
匹配为可用；显式释放或删除优先；被同一路径的新运行覆盖的旧产物记为 `released`
（reason=overwritten）。缓存命中的产物指向 `cache/<key>/products/`，LRU 淘汰时标记为
`released`（reason=cache-evicted），手动清理缓存标记为 `deleted`。默认保留最近 100 次运行，
`FRAME2X_HISTORY_MAX_RUNS` 可调，0 表示不裁剪。`frame2x-run --no-history` 可关闭写入；
GUI 通过「运行 → 执行历史…」查看。

历史窗口只展示执行记录。状态和节点定义类型均支持多选筛选；删除单条记录或清空历史只移除
JSON 与日志，不删除产物、缓存和运行目录；被 Pseudo 历史节点引用的记录会自动保留。窗口底部
只保留打开产物、打开所在目录、恢复到画布和查看日志四个常用按钮，关闭按钮单独放在右下角；
其余操作通过右键菜单提供，右键条目会先选中该项，菜单只显示当前可用的操作。撤销/重做仍
只使用画布内快照。工作流快照可从运行记录恢复为新的未保存副本：新 `workflow_id`、`revision=0`，
不自动运行；节点 ID 和参数保持，因此缓存仍可命中。

每次运行另写 JSONL 日志 sidecar，记录启动、scheduler/executor 输出、取消和结束摘要；
日志与运行历史使用相同的保留策略。运行日志可从历史窗口全文查看、搜索和导出。

`NodeDefinition.lifetime` 标记 temporary / persistent / manual。运行目录视为临时空间：
每次运行开始前删除除最近 K 次（默认 1，`FRAME2X_KEEP_RUNS` 可调）以外的 `runs/`
目录，被删运行的产物在历史中标记为 `released`（reason=run-cleanup）。清理只发生在
运行开始这样的安全点，不在节点执行期间删除文件；最近一次运行保留给预览和排查。
persistent / manual 输出与 `cache/` 不受影响；「文件 → 清理旧的中间产物…」使用同一
策略并显示释放空间；「清理输出缓存…」删除 `cache/`，历史标记为 `deleted`，下次运行重新执行。

## 6. 内置节点

| 节点 | 输入 | 输出 | 说明 |
|---|---|---|---|
| 视频输入 | 无 | Video | ffprobe 读取元信息，不复制文件 |
| 帧序列输入 | 无 | FrameSequence | 扫描磁盘目录并赋予统一 FPS；引用源文件 |
| 图片输入 | 无 | ImageSet | 单张、有序文件队列或目录扫描；支持递归和拖放排序 |
| 视频拆分 | Video | FrameSequence + Audio | FFmpeg 解码帧序列并复制音轨；VFR 默认按标称帧率转 CFR |
| RIFE 插帧 | FrameSequence | FrameSequence | 2x/4x；4x 为两遍 2x（中间遍固定 PNG）；输出图片格式、线程分配默认自动 |
| CAIN 插帧 | FrameSequence | FrameSequence | 固定 2x；模型和输出格式可选；自动线程参数采用保守默认 |
| DAIN 插帧 | FrameSequence | FrameSequence | 目录模式固定 2x；tile、多 GPU、输出格式可选 |
| IFRNet 插帧 | FrameSequence | FrameSequence | 默认 2x；GoPro 模型支持 2x/4x、TTA 和 UHD |
| Real-CUGAN 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 图片集按队列顺序暂存后单次处理；现有倍率、降噪、GPU 等参数共用 |
| Anime4KCPP 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 1x–8x 浮点倍率；内置模型无需模型目录；按探测结果选择 CPU / OpenCL / CUDA 后端和单设备，输入输出均为 PNG/JPEG |
| Real-ESRGAN 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 2x/3x/4x；从模型目录的 `*.param` 文件推导模型名称，合并为一个模型选项 |
| RealSR 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 固定 4x；支持 DF2K / DF2K_JPEG 模型 |
| SRMD 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 2x/3x/4x，降噪等级 -1..10 |
| waifu2x 超分 | FrameSequence 或 ImageSet | 对应输入类型 | 1x/2x/4x/8x/16x/32x，降噪等级 -1..3 |
| 图片导出 | ImageSet | ImageSet | 写持久目录；默认六位序号加原名，同名自动追加编号 |
| 视频编码 | FrameSequence 或 Video + 可选 Audio | Video | 输入模式可变；帧序列走 image2/concat，Video 直接转码；音频默认 copy |

「线程分配」留空时按工具分别推导。RIFE 的瓶颈在保存（图片编码）阶段：加载线程按核数取
1/2/4（8 核起为 2，64 核为 4），保存线程 16 核为 10、32 核 16、64 核 24（低核数按 0.75 倍），
处理线程按显存能容纳的帧数取 1 或 2（每帧约 190 B/像素 + 60 MB，预算为显存的 90% 再留 1 GB）。
Real-CUGAN 的瓶颈同时在保存（PNG 编码）与处理两端：处理线程每卡默认 8，但不超过保存
线程数（16 核 8、8 核 4），显存不足时按 tile 缓冲和每帧约 32 MB 余量下调，显存未知时取 4；
保存线程为逻辑核数的一半（8 核 4、16 核 8、64 核 16），加载线程 1–2 卡为 1、更多卡取
ceil(卡数/2)。3 卡起保存线程再按每卡 8 个放大，上限 cores/2 与 32。接缝修正默认 2（粗略），0 关闭最快、1 精确、3 最粗略，
部分显卡上 3 反而更慢。双 5080 跑 720p 1801 帧时，1:4,4:4 为 202 s、GPU 57%，1:8,8:16 为
121 s、GPU 95%。
tile 留 0 时默认 256（接缝精确模式用 400），显存不足再按 256→64 的阶梯缩小（按每瓦片像素约
6.3 kB、全部在途帧合计不超过显存的 85% 估算），显存未知时交给 ncnn 自动。也可手动填写
加载:处理:保存，格式非法会在执行前拒绝。

「运行设备」可以多选；多卡时 ncnn 的加载/保存线程仍为全局，仅处理线程和 tile 按每张卡分别推导，
命令形如 RIFE 的 `-g 0,1 -j 2:2,2:10` 或 Real-CUGAN 的
`-g 0,1 -j 1:8,8:16 -t 256,256`。软件渲染设备（llvmpipe）不会出现在显卡列表中。

VFR 检测比较 `avg_frame_rate` 与 `r_frame_rate`。默认把 VFR 按标称帧率转成 CFR，
保持源总时长和音轨时长；也可保留平均帧率 passthrough 或拒绝 VFR。当前不保留原生
逐帧时间戳，命令模板模式由模板自行处理时间线。

编码节点支持 H.264/HEVC/AV1 软件编码与 NVENC/QSV/AMF 硬件编码，提供 CRF/原生恒定质量、
VBR/CBR、软件编码器双遍 VBR、平均/最大码率与码率控制缓冲区、8/10-bit 4:2:0/4:2:2 像素格式、
帧率覆盖、按编码器支持的 Tune、音频重编码和容器兼容校验。
硬件能力按 FFmpeg 可执行文件缓存；缓存以路径、大小和修改时间校验，设置页可强制重新探测。
H.264 10-bit 由支持该能力的 libx264 或 NVENC 提供；QSV/AMF H.264 仍限制为 8-bit。
MP4/MOV 输出且音轨编码不能直接复制时会提示
改用 AAC 或 `.mkv`。

### 命令模板

「视频拆分」和「视频编码」都可以打开「使用命令模板」。打开后除输出路径（编码）与
图像格式（拆分）外的结构化参数置灰，节点改用多行命令模板执行：

- 每行一条命令；空白行忽略，`#` 只注释当前行，`{{` / `}}` 表示字面量花括号。
- 变量只替换为路径，`-i`、`-map`、滤镜和编码参数由用户自行组合；不经过 shell，
  路径含空格时也不需要额外引号。
- 模板输入框只在模板模式启用时显示；启用时用当前参数预填一条起始命令。
- 拆分默认只生成拆帧命令，末行是一条被注释的音轨命令，删除行首的 `# ` 即可启用。
- 模板模式跳过输出缓存：用户可能调用未声明外部程序，缓存键无法覆盖这类依赖。

| 节点 | 可用变量 |
|---|---|
| 拆分 | `{video}` `{frames_dir}` `{frames_pattern}` `{frames_start}` `{audio}` `{fps}` `{start}` `{duration}` |
| 编码 | `{frames}`（自动生成的 ffconcat 列表）`{frames_dir}` `{frames_pattern}` `{frames_start}` `{frames_count}` `{fps}` `{duration}` `{audio}` `{output}` |
| 公共 | `{input}`（首个输入）`{workspace}` `{node}` `{output_dir}` `{ffmpeg}` `{ffprobe}` |

编码示例：

```text
{ffmpeg} -y -f concat -safe 0 -i {frames} -map 0:v:0 -c:v libx265 -crf 20 {output}
```

## 7. 节点编辑器

编辑器基于 `QGraphicsView` 自研，`WorkflowGraph` 是模型，图形项只是视图。

- 节点可拖动，滚轮以鼠标为中心缩放，中键平移，空白处框选。
- 选中节点位于其他节点之上；下拉菜单打开时仅将弹出层临时置顶，所属节点层级不变。连线引导线绘制在全部节点上方，建立后的连线位于节点下方。
- 拖动默认吸附其他节点的边缘/中心，显示水平或垂直辅助线；「视图 → 节点吸附」可切换开关并持久化，按住 Alt 临时关闭吸附。
- 「编辑 → 对齐与分布」支持六种对齐和水平/垂直等距，多选拖动作为一个整体，布局操作单步撤销。
- 从输出端口拖到输入端口建立连接；从已连接输入端口拖出可改线或拖到空白处断开，
  错误连接也遵循同样操作。类型不匹配的连接会保留为未启用边，引导线预览错误色，
  画布以红色虚线、警告标志和悬停/选中原因说明该连接不参与执行。
- 节点参数内嵌在节点中，由 `ParamDef` 自动生成控件；`multiline` 文本参数使用
  多行编辑器（命令模板）。切换「使用命令模板」时自动填入当前参数生成的起始命令，
  并把不再生效的结构化参数置灰。
- 节点可声明 `sections`，将端口和参数纵向分组；视频编码节点将音频端口和音频参数
  放在视频参数下方。
- 节点可用 `NodeInterface` 声明多个输入模式；视频编码提供 FrameSequence / Video，
  Real-CUGAN 提供 FrameSequence / ImageSet。模式切换时旧连接保留为未启用边；两端端口仍存在
  但类型不匹配时显示错误，端口不存在的连接暂时不绘制，图执行只使用活动边，切回兼容模式后
  自动恢复显示。
- `path_list` 参数在节点内提供多选添加、删除和拖放排序；图片队列的列表顺序就是
  Real-CUGAN 处理和图片导出的顺序。
- 视频输入节点内嵌信息面板，选择文件后即时显示元信息；无法解析时路径框和面板标红。
- 右侧「预览」坞显示当前选中节点的媒体：图片集使用主图、序号和懒加载缩略图条，
  帧序列提供索引滑条和按帧率播放，视频通过 Qt Multimedia 提供播放、拖动和静音控制。
  图片/帧序列/视频输入由与执行器共用的纯参数解析器即时生成预览，不执行节点。
  Qt Multimedia 及其音频输出仅在用户首次点击播放时惰性加载，启动和仅浏览输入节点时
  不接触平台媒体后端；媒体组件不可用时显示统一的局部降级卡片。播放继续使用低开销的
  QVideoWidget，并在 QStackedWidget 中只切换一次可见性。Linux 上同时存在 PipeWire socket
  和可连接的 PulseAudio 兼容服务时，在首次加载 Qt Multimedia 前默认选择
  `QT_AUDIO_BACKEND=pulseaudio`（用户显式设置优先），避开 Qt 6.12 原生 PipeWire 音频后端
  在 KDE/VNC 会话中初始化 QAudioOutput 导致的整窗阻塞；纯 PulseAudio 或纯 PipeWire 环境
  保持 Qt 默认选择。
- 处理中的帧由执行器通过临时 `PreviewStream` 发布，GUI 只展示连续两次检查大小与修改
  时间均稳定且可完整解码的图片；该流不是类型化输出，不进入缓存、历史或下游。
  调度器在节点完成或命中缓存时立即发送输出，正式结果替换临时流；失败或取消会清除临时流。
- 预览扫描和缩放解码在后台执行，请求代次丢弃过期结果。组节点仍按展开后的节点 id
  解析内部产物，Pseudo 节点直接展示历史快照；组定义修改后的自动重跑不在当前范围。
- 提示分两类：状态栏左侧常驻显示当前上下文的键位/操作提示，不会被临时消息覆盖；
  操作结果、警告和错误以 Toast 叠放在画布右上角，信息/成功 3.5 秒、警告 7 秒后消失，
  错误常驻并提供「查看日志」；检测到上次未正常退出时显示不会自动消失的警告，并提供
  「打开日志目录」，最多同时显示 3 条，相同文本会合并并重置计时。
- Python 主线程和工作线程的未捕获异常会写独立 `crash-*.log`，工作线程事件通过 Qt 信号
  转交主线程弹出诊断提示；`faulthandler` 为本进程写 `native-crash-*.log`，覆盖段错误和
  Qt 原生 abort 等无法经过 Python 异常钩子的退出路径。
- 状态栏中部只显示运行状态（运行中/成功/失败），成功和失败分别使用绿色、红色文字。
- 主窗口最小尺寸为 1024×700 逻辑像素；若当前屏幕可用区域更小（高 DPI 缩放或小屏
  笔记本），最小尺寸会收敛到屏幕可用区域。切换屏幕或系统缩放变化时重新计算，
  初始窗口也不会超过可用区域；屏幕几何尚未初始化时不会把最小尺寸降为 0。
- 节点状态颜色、进度条、结果摘要直接显示在节点上。
- 节点标题栏使用分类默认色；定义可提供合法的 `#RRGGBB` 覆盖，缺失或非法颜色会回退到
  对应分类色，未知分类使用通用蓝灰色。
- 主题由 `gui/theme.py` 统一提供深色和浅色调色板与 QSS。
- 图编辑由 `gui/commands.py` 的 `GraphSnapshotCommand` 记录到 `QUndoStack`：添加/删除
  节点、连接/改线/删除连线、拖动节点、对齐/分布、参数修改和节点组操作都可撤销；同一字段的连续
  参数编辑合并为一步。加载工作流会清空历史。运行期间画布锁定，以上编辑操作和复制均不可用。
- 双击组节点进入组编辑：画布只显示组内部节点和「组输入」「组输出」边界节点，
  画布左上角的面包屑可直接点击跳到任一级祖先，也支持「退出节点组」（Alt+Up）。
- 边界端点可添加、重命名、删除、上移/下移；顺序决定组外端口的顺序。类型由内部
  连线推导，未连接的端点不出现在组外。删除端点或改变其类型时，引用旧端口的外部连线
  会保留为未启用边并显示错误；恢复兼容或撤销后重新生效。
- 「创建节点组…」（Ctrl+G）把选中节点封装为组，边界连线变成组端点；「解散节点组」
  恢复内部节点与连线。工作流内的组定义只属于当前文档，不会出现在添加菜单。
- 添加菜单只列出节点组预设：内置 `presets/groups`、工作区 `groups` 和
  `FRAME2X_GROUP_PRESETS`。预设文件包含根组及所有嵌套组定义；实例化时克隆全部定义
  并重映射 id，因此修改一个实例不会影响预设或其他实例。

复制粘贴使用 Qt `QClipboard` 和 `application/x-frame2x-nodes+json` 私有 MIME；payload 是
版本化的节点、选区内边和节点组定义快照，不写普通文本格式。粘贴会重新生成节点、边和组 ID，
保留活动与未启用连接，跨工作流仅依赖快照本身。未知节点类型继续显示缺失占位。

Pseudo 历史节点（`frame2x.pseudo`）只能在执行历史窗口从成功或缓存命中的记录实例化。
它没有输入和执行器，输出端口由记录中的类型化产物动态生成；调度到该节点时只校验并发布
产物，状态显示为 `replayed`，不会把记录中的来源子图加入本次执行计划。必需输出缺失时节点
失败并阻断下游。历史节点用独立颜色、虚线边框和 HIST 徽标区分，双击打开只读来源图窗口，
显示实际执行形式的上游节点、连线、参数、状态和产物。

历史节点的产物由 `pins.json` v2 按 workflow/node/pin 记录固定，owner 保存工作流路径、
会话、来源运行和输出信息。缓存淘汰、输出缓存清理和旧运行目录清理都会跳过 active、
missing-artifact 和 unverified owner 的路径；只有能确定工作流/节点归属已失效的孤立 owner
才不参与保护，并可由「文件 → 历史产物固定…」确认后清理。节点删除、撤销、重做、保存和正常退出
会同步 owner；历史节点不能跨工作区粘贴，因为目标工作区无法保证来源路径的清理安全。

节点执行状态使用依赖感知签名：接口、输出相关参数、活动输入端口和上游执行签名共同
决定节点是否 stale；`affects_cache=False` 的调优参数不参与签名，参数改回上次执行值后
可恢复上次状态。该签名用于 UI 提示，实际缓存命中仍由调度器计算。当前仍不支持节点搜索和
多视图。

## 8. 外部工具与 Vulkan

工具与模型的查找顺序、目录规则见 [外部工具与模型](tools.md)；实现位于
`tools.py` 的 `_search_roots()`、`_resolve_binary()`
和 `_model_dirs()`。

设置对话框通过 `tools.inspect_tool()` 使用内存中的设置快照即时检查未保存的工具路径，
不会替换进程级工具缓存。工具页以分组列表展示每个工具的实际状态，右侧详情只为当前工具
显示可执行文件和模型目录，避免工具数量增加后形成纵向堆叠的长表单。

Vulkan 设备由 `vulkan.py` 通过系统 loader 枚举，返回设备下标、名称、类型、
vendor/device ID。枚举顺序与 ncnn 的 `-g` 下标一致。

- 探测在带超时的子进程中执行，驱动崩溃或卡死不会影响主程序。
- 节点注册和默认参数生成不探测；GUI 首次构建设备下拉框时求值并缓存。
- 枚举失败时回退到 `GPU 0` / `GPU 1`；也可设置 `FRAME2X_NO_VULKAN_PROBE=1` 跳过，
  或用 `FRAME2X_VULKAN_TIMEOUT` 调整探测超时。
- 设备名仅用于选择提示，实际行为由保存的 `-g` 下标决定。

## 9. 扩展

新增节点：

1. 在 `src/frame2x/nodes/` 新建模块，定义执行器和 `NodeDefinition`。
2. 执行器实现 `run(node, parameters, inputs, ctx)`，返回 `{output_port: data_object}`。
3. 在 `src/frame2x/nodes/__init__.py` 导入模块以触发注册。
4. 添加单元测试；调用外部工具时添加受 `FRAME2X_E2E` 保护的端到端测试。

执行器约定：

- 参数和输入已是快照，不修改 `NodeInstance`。
- 文件写入 `ctx.work_dir` 或显式解析后的输出路径。
- 耗时操作检查 `ctx.check_cancel()` 或使用 `run_process`。
- 可预期失败抛 `ExecutionError`，消息面向用户。
- GPU 节点设置 `gpu = True`。
- 不在工作线程操作 Qt。

必须保持的不变量：

- core 和 nodes 不依赖 Qt。
- 活动连接的端口类型兼容，输入端口最多一条连接；不兼容连接保留为未启用边。
- 只校验和执行目标子图。
- 提交前快照参数和输入，运行中编辑不影响本次运行。
- 只有成功节点的输出进入报告。
- 失败只阻断下游，独立分支继续。
- 取消应终止外部进程树。

当前未实现：自定义命令节点、音频处理节点、VFR 原生时间戳保留、分块流水线、
按设备区分的并发调度。
