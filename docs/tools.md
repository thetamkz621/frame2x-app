# 外部工具与模型

应用不随安装包分发 FFmpeg、ncnn-vulkan 工具、Anime4KCPP 或模型文件，需要自行准备。

## 可执行文件

按以下顺序查找，找到第一个匹配的文件就停止：

1. 环境变量 `FRAME2X_FFMPEG`、`FRAME2X_FFPROBE`、`FRAME2X_RIFE`、`FRAME2X_REALCUGAN`、`FRAME2X_ANIME4KCPP`、`FRAME2X_REALESRGAN`、`FRAME2X_REALSR`、`FRAME2X_SRMD`、`FRAME2X_WAIFU2X`、`FRAME2X_CAIN`、`FRAME2X_DAIN`、`FRAME2X_IFRNET`
2. 设置文件中的显式路径（默认 `<用户数据目录>/settings.json`，可用 `FRAME2X_SETTINGS` 指定其他文件）
3. 以下搜索根中的工具：目录名以对应工具前缀开头（含其 `bin/`），或直接放在根下的同名可执行文件。搜索根按顺序为：
   - `FRAME2X_TOOLS`
   - 设置文件中的 `tool_root`
   - 应用目录下的 `tools/`
   - 用户数据目录下的 `tools/`
   - 当前目录下的 `tools/`
4. 系统 `PATH`

注意事项：

- 环境变量或设置里的显式路径一旦填写，就以它为准；文件不存在时直接报错，不会继续回退到后面的搜索根。
- 搜索根只保留实际存在的目录，并按解析后的路径去重。
- `FRAME2X_TOOLS` 的相对路径按当前目录解析，设置文件中的相对路径按设置文件所在目录解析。
- 不搜索 `.tools/`。
- 没有显式配置 FFprobe 时，会优先使用已找到的 FFmpeg 同目录下的 `ffprobe`。

## 硬件编码

视频编码节点会复用已配置的 FFmpeg。软件编码始终可用；NVENC、QSV、AMF 硬件编码需要在
当前机器上实际初始化成功后才会显示。

- FFmpeg 构建必须包含对应硬件编码器；仅设置显卡路径不会补上缺失的 FFmpeg 组件。
- NVIDIA 需要可用的 NVIDIA 驱动与受支持的 GPU；AV1 NVENC 还要求较新的硬件。
- Intel QSV 需要受支持的核显/独显与驱动；QSV 编码器直接接收软件帧，HEVC 可探测 4:2:2 输入，不再手动执行 `hwupload`。
- NVENC 的 H.264 10-bit/4:2:2 和 HEVC 4:2:2 由逐格式探测决定，不能仅凭 GPU 型号推断。
- NVENC 的 Tune 选项：H.264 为 `hq`/`ll`/`ull`/`lossless`，HEVC 为 `hq`/`uhq`/`ll`/`ull`/`lossless`，AV1 为 `hq`/`uhq`/`ll`/`ull`；AV1 `lossless` 在 FFmpeg 9 / RTX 5080 实测中无法通过硬件初始化，因此不显示在界面中。
- AMD AMF 需要受支持的 AMD 驱动；不同驱动支持的编码器版本和 10-bit 能力可能不同。
- 首次启动会对当前 FFmpeg 逐编码器和逐像素格式探测一次，结果缓存到设置文件同目录的
  `ffmpeg-hardware.json`；后续启动直接复用缓存。
- 缓存绑定 FFmpeg 的绝对路径、文件大小和修改时间，更换或升级 FFmpeg 后会自动失效。
  驱动或硬件环境变化后，可在「设置 → 工具 → FFmpeg」中点击「重新探测」；该区域也会显示
  缓存时间及各编码器实际支持的像素格式。
- 硬件探测失败不会阻止软件链路；已保存的不可用选项会保留标记，不会静默替换。

## Anime4KCPP

Anime4KCPP 通过其 CLI `ac_cli(.exe)` 的图片模式接入，不调用 `video` 子命令。可执行文件
名也会匹配 `anime4kcpp(.exe)`；目录名以 `anime4kcpp*` 开头，或直接把 `ac_cli(.exe)` 放在
工具根目录下都可以被找到。模型全部内置于可执行文件，因此没有模型目录设置。

应用启动后会在后台运行 `ac_cli --version --lm --lp --ld` 探测版本、内置模型、编译出的
处理器和可用设备，结果写入设置文件同目录的 `anime4kcpp-capabilities.json`，重启后复用。
缓存绑定可执行文件的绝对路径、大小和修改时间，更换或升级工具后自动失效；驱动或设备环境
变化后，可在「设置 → 工具 → Anime4KCPP」中点击「重新探测」，该区域也会显示缓存时间、
版本、可用后端/设备和内置模型数量。

节点选项只读取内存快照或持久缓存，不在 GUI 线程执行外部探测；无界面运行或执行节点时若
尚未探测，会同步完成探测。节点只显示实际可用的后端：

- `auto`：由 Anime4KCPP 按 CUDA → OpenCL → CPU 顺序自动选择。
- `cpu`：CPU SIMD，始终可用，速度较慢。
- `opencl`：需要 OpenCL 1.2+ 和对应显卡驱动。
- `cuda`：需要 NVIDIA Compute Capability 5.0+ 驱动；官方发布包已静态包含 CUDA runtime。

显式选择 OpenCL/CUDA 时还需选择设备；列表包含「自动（最快设备）」以及 `--ld` 返回的
设备序号和名称。Anime4KCPP 没有分块参数，`线程数` 控制同时处理的图片数量；大图或显存
不足时保持 1（0 表示由工具自动决定）。

输入只支持 PNG/JPEG，输出可选 PNG/JPEG（JPEG 质量为上游固定的 95）。WebP 输入会在
节点执行时、启动 `ac_cli` 之前明确报错。节点使用 ASCII 序号暂存输入输出，因此 Windows
工作区路径包含非 ASCII 字符时也能正常处理。

官方 Windows CLI 发布包启用了 video module，以 GPLv3 发布，并需要保留同目录下的 5 个
FFmpeg DLL；不能只复制 `ac_cli.exe`。如果自行编译，关闭 `AC_BUILD_VIDEO` 可得到 MIT
版本且不需要这些 DLL。

## 推荐目录结构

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
  Anime4KCPP-CLI-*/
    ac_cli(.exe)
    avcodec-*.dll 等 5 个 FFmpeg DLL（仅官方 Windows CLI 发布包）
  realesrgan-ncnn-vulkan-*/
    realesrgan-ncnn-vulkan
    models/                 # 包含各 Real-ESRGAN 模型文件
  realsr-ncnn-vulkan-*/
    realsr-ncnn-vulkan
    models-DF2K/
    models-DF2K_JPEG/
  srmd-ncnn-vulkan-*/
    srmd-ncnn-vulkan
    models-srmd/
  waifu2x-ncnn-vulkan-*/
    waifu2x-ncnn-vulkan
    models-cunet/
    models-upconv_7_anime_style_art_rgb/
    models-upconv_7_photo/
  cain-ncnn-vulkan-*/
    cain-ncnn-vulkan
    cain/
  dain-ncnn-vulkan-*/
    dain-ncnn-vulkan
    best/
  ifrnet-ncnn-vulkan-*/
    ifrnet-ncnn-vulkan
    IFRNet_GoPro/
    IFRNet_Vimeo90K/
    IFRNet_L_GoPro/
    IFRNet_L_Vimeo90K/
    IFRNet_S_GoPro/
    IFRNet_S_Vimeo90K/
```

## 模型目录

设置界面的「工具」页采用“左侧工具列表 + 右侧详情”的布局，按基础、超分和插帧分组。
每个模型型工具都有独立的模型目录覆盖项；留空时沿用下面的自动搜索规则。节点中的模型
下拉框只负责选择具体模型，不会改变工具级搜索目录。

设置文件中的 `models` 支持以下工具键：`rife`、`realcugan`、`realesrgan`、`realsr`、
`srmd`、`waifu2x`、`cain`、`dain`、`ifrnet`。每个键只影响对应工具，不同工具不会共享
模型搜索根。Anime4KCPP 的模型内置于可执行文件，不接受模型目录覆盖，其模型列表由
`ac_cli --lm` 动态读取。

模型目录留空时，按以下顺序查找：

1. 已解析到的工具可执行文件所在目录
2. `FRAME2X_TOOLS`
3. 设置文件中的 `tool_root`
4. 应用目录下的 `tools/`
5. 用户数据目录下的 `tools/`
6. 当前目录下的 `tools/`

每个目录只向下看一层：

- 目录自身直接包含 `*.param`：它就是一个模型目录。
- 否则按名字顺序检查一级子目录，且子目录必须直接包含 `*.param`。各工具识别的前缀为：
  - RIFE：`rife`
  - Real-CUGAN、Real-ESRGAN、RealSR、SRMD、waifu2x：`models`
  - CAIN：`cain` / `models`
  - DAIN：`best` / `models`
  - IFRNet：`IFRNet` / `models`
- 不会继续向更深层递归；同一路径只保留第一次出现。

如果为某个工具显式指定了模型目录，该工具就只在这个目录中查找，不再自动搜索。显式目录
可以是模型目录本身，也可以是包含模型子目录的父目录（只看一层）。相对路径按设置文件所在
目录解析。

工具或模型缺失时，节点会给出明确错误。

## 检查解析结果

```bash
frame2x-run --check-env
```

`--check-env` 会打印设置文件位置、解析到的工具路径、来源和模型数量（没有外部模型目录
的工具不显示模型数量）；缺失时以非零状态退出。

工具发现实现位于 `src/frame2x/tools.py` 的 `_search_roots()`、`_resolve_binary()` 和
`_model_dirs()`；Anime4KCPP 的能力探测与选项位于 `src/frame2x/anime4kcpp.py`。
