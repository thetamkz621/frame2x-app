# 外部工具与模型

frame2x-app 不随源码分发 FFmpeg、处理引擎或模型文件，需要按需自行准备。

> 未使用的处理节点不需要对应工具。

## 工具查找

每个工具按以下顺序解析，命中后停止：

1. 对应环境变量。
    > `FRAME2X_FFMPEG`, `FRAME2X_FFPROBE`, `FRAME2X_RIFE`, `FRAME2X_REALCUGAN`, `FRAME2X_ANIME4KCPP`, `FRAME2X_REALESRGAN`,  
    > `FRAME2X_REALSR`, `FRAME2X_SRMD`, `FRAME2X_WAIFU2X`, `FRAME2X_CAIN`, `FRAME2X_DAIN`, `FRAME2X_IFRNET`
2. 设置文件中的显式路径（`<用户数据目录>/settings.json`）。
3. 工具搜索根目录：`FRAME2X_TOOLS`、设置中的 `tool_root`、应用目录下的 `tools/`、用户数据目录下的 `tools/`、当前目录下的 `tools/`。
   - 在每个搜索根中，工具可位于同名子目录、子目录的 `bin/` 或搜索根本身。
   - 工具目录以其可执行文件名前缀识别，例如 `rife-ncnn-vulkan-*`、`realesrgan-ncnn-vulkan-*`、`Anime4KCPP-CLI-*`。
4. 系统 `PATH`。

细节：

- 某个工具的环境变量或设置路径一旦填写，就以该路径为准；路径无效不会继续回退。
- `FRAME2X_TOOLS` 的相对路径按当前目录解析；设置文件中的相对路径按设置文件所在目录解析。
- 未配置 FFprobe 时，优先使用已解析 FFmpeg 同目录下的 `ffprobe`。
- 推荐把完整工具目录放在应用目录同级的 `tools/` 中；也可以放在用户数据目录的 `tools/` 下：
  - Linux：`$XDG_DATA_HOME/frame2x-app/tools` 或 `~/.local/share/frame2x-app/tools`。
  - Windows：`%LOCALAPPDATA%\frame2x-app\tools`。

## 模型目录

需要外部模型的工具包括 RIFE、Real-CUGAN、Real-ESRGAN、RealSR、SRMD、waifu2x、CAIN、DAIN 和 IFRNet。Anime4KCPP 的模型内置于可执行文件，没有模型目录设置。

每个工具在设置页有独立的模型目录项；留空时自动查找。应用以 `*.param` 识别模型目录：文件需直接位于目录中，或位于一层符合下表前缀的子目录中。

| 工具 | 可识别的直接子目录前缀 |
|---|---|
| RIFE | `rife*` |
| Real-CUGAN、Real-ESRGAN、RealSR、SRMD、waifu2x | `models*` |
| CAIN | `cain*`、`models*` |
| DAIN | `best*`、`models*` |
| IFRNet | `ifrnet*`、`models*` |

ncnn-vulkan 工具通常还需要同目录中的配套 `.bin` 权重文件；缺少权重时目录仍可被识别，但工具无法正常执行。

显式填写模型目录时，只在该目录及其直接子目录中按上述规则查找。

模型目录留空时，依次在以下位置查找：

1. 已解析工具可执行文件所在目录
2. `FRAME2X_TOOLS`
3. 设置中的 `tool_root`
4. 应用目录下的 `tools/`
5. 用户数据目录下的 `tools/`
6. 当前目录下的 `tools/`

## 推荐目录结构

```text
tools/
├─ffmpeg-*/bin/
│ ├─ffmpeg(.exe)
│ └─ffprobe(.exe)
├─rife-ncnn-vulkan-*/
│ ├─rife-ncnn-vulkan(.exe)
│ └─rife*/
├─realcugan-ncnn-vulkan-*/
│ ├─realcugan-ncnn-vulkan(.exe)
│ └─models-*/
├─Anime4KCPP-CLI-*/
│ ├─ac_cli(.exe)
│ └─FFmpeg DLL（Windows 官方包）
├─realesrgan-ncnn-vulkan-*/
│ ├─realesrgan-ncnn-vulkan(.exe)
│ └─models/
├─realsr-ncnn-vulkan-*/
│ ├─realsr-ncnn-vulkan(.exe)
│ └─models-*/
├─srmd-ncnn-vulkan-*/
│ ├─srmd-ncnn-vulkan(.exe)
│ └─models-srmd/
├─waifu2x-ncnn-vulkan-*/
│ ├─waifu2x-ncnn-vulkan(.exe)
│ └─models-*/
├─cain-ncnn-vulkan-*/
│ ├─cain-ncnn-vulkan(.exe)
│ └─cain/
├─dain-ncnn-vulkan-*/
│ ├─dain-ncnn-vulkan(.exe)
│ └─best/
└─ifrnet-ncnn-vulkan-*/
  ├─ifrnet-ncnn-vulkan(.exe)
  └─IFRNet_*/
```

## 编码器

视频编码节点复用已配置的 FFmpeg。软件视频编码器（libx264、libx265、libsvtav1）和音频编码器（AAC、libopus、FLAC）按当前 FFmpeg 的编码器列表自动探测；NVENC、QSV、AMF 只有在当前 FFmpeg 包含对应编码器且本机硬件、驱动可用时才会出现在编码器列表中。

| 编码器 | 要求 |
|---|---|
| NVENC | 受支持的 NVIDIA 显卡和驱动；AV1 NVENC 需要较新的硬件 |
| QSV | 受支持的 Intel 显卡和驱动 |
| AMF | 受支持的 AMD 显卡和驱动 |

- 可用的像素格式由 FFmpeg 构建及本机实测结果决定；Tune 选项按编码器类型提供。
- 启动后会自动检测软件与硬件编码能力；可在「设置 → 工具 → FFmpeg」中重新检测并查看结果，更换 FFmpeg 后会重新检测。
- 已保存但当前构建不支持的编码器仍会保留并标注为不可用；编码器列表读取失败时，节点不会隐藏已知的软件编码器选项。

## ncnn-vulkan 工具

| 工具 | 可执行文件 | 用途 | 说明 |
|---|---|---|---|
| CAIN | `cain-ncnn-vulkan` | 插帧 | 2x |
| DAIN | `dain-ncnn-vulkan` | 插帧 | 2x，支持 Tile |
| IFRNet | `ifrnet-ncnn-vulkan` | 插帧 | 2x；4x 需要 `_GoPro` 模型 |
| RIFE | `rife-ncnn-vulkan` | 插帧 | 支持 2x/4x，可启用空间/时间 TTA 与 UHD 模式 |
| Real-CUGAN | `realcugan-ncnn-vulkan` | 超分、降噪 | 可用倍率和降噪等级由模型目录决定 |
| Real-ESRGAN | `realesrgan-ncnn-vulkan` | 超分 | 一个 `models` 目录可包含多个模型，在节点中选择模型名称 |
| RealSR | `realsr-ncnn-vulkan` | 超分 | 4x |
| SRMD | `srmd-ncnn-vulkan` | 超分、降噪 | 2x/3x/4x |
| waifu2x | `waifu2x-ncnn-vulkan` | 超分、降噪 | 1x/2x/4x/8x/16x/32x |

- 建议保留官方发布包的完整目录，使可执行文件与模型目录维持原有相对位置。
- 插帧工具处理帧序列；超分工具可处理帧序列或图片集。
- 运行设备可选「自动」、CPU 或 Vulkan 探测到的 GPU；支持多显卡的节点可同时选择多个设备。
- 任一 ncnn-vulkan 工具页都会显示共享的 Vulkan 设备探测结果，可查看最近结果并重新探测；设备序号与节点的「运行设备」选项一致。
- 可用倍率、降噪等级、Tile、TTA、UHD 等选项随工具和模型变化，以节点实际显示的选项为准。

## Anime4KCPP

Anime4KCPP 通过独立的 `ac_cli`（也可匹配 `ac_cli.exe` 或 `anime4kcpp`）接入，模型内置于可执行文件，不需要模型目录。

- 启动后会自动检测版本、可用后端、设备和内置模型；可在「设置 → 工具 → Anime4KCPP」中查看结果并重新检测。
- 节点只提供本机可用的后端。选择 OpenCL 或 CUDA 时可进一步指定设备。
- 输入输出支持 PNG 和 JPEG，不支持 WebP；上游格式不兼容时会抛出异常提示。

> 官方 Windows CLI 发布包启用了 video module，需要保留完整目录及同目录下的 5 个 FFmpeg DLL。

## 检查解析结果

```bash
frame2x-run --check-env
```

该命令打印设置文件位置、解析到的工具路径、来源和模型数量；工具或模型缺失时以非零状态退出。
