外部工具与模型准备说明
======================

本发行包不包含 FFmpeg、处理引擎及模型文件。
请自行获取并准备所需工具；未使用的处理节点不需要对应工具。

一、工具查找
------------

应用按以下顺序查找每个工具：

1. 对应环境变量。
2. GUI「编辑 → 设置…」中设置的路径。
3. 工具搜索根，按顺序为：
   - FRAME2X_TOOLS 环境变量
   - 设置中的工具根目录
   - 应用目录下的 tools/
   - 用户数据目录下的 tools/
   - 当前目录下的 tools/
4. 系统 PATH。

工具可以放在搜索根本身、以其名称前缀命名的子目录，或该子目录的 bin/ 下。

推荐把完整工具目录放在本程序同级目录的 tools/ 中：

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
  │ └─avcodec-*.dll （如有）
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

也可把 tools/ 放在用户数据目录：

  Windows: %LOCALAPPDATA%\frame2x-app\tools
  Linux:   ~/.local/share/frame2x-app/tools

可用环境变量指定工具根目录或单个工具：

  FRAME2X_TOOLS

  FRAME2X_FFMPEG       FRAME2X_FFPROBE
  FRAME2X_RIFE         FRAME2X_REALCUGAN     FRAME2X_ANIME4KCPP
  FRAME2X_REALESRGAN   FRAME2X_REALSR        FRAME2X_SRMD
  FRAME2X_WAIFU2X      FRAME2X_CAIN          FRAME2X_DAIN
  FRAME2X_IFRNET

二、模型目录
------------

RIFE、Real-CUGAN、Real-ESRGAN、RealSR、SRMD、waifu2x、CAIN、DAIN 和
IFRNet 需要外部模型；Anime4KCPP 的模型内置于 ac_cli。

每个工具可在设置中使用独立的模型目录。留空时，应用会在以下位置自动查找：

  1. 已解析工具可执行文件所在目录
  2. FRAME2X_TOOLS
  3. 设置中的工具根目录
  4. 应用目录下的 tools/
  5. 用户数据目录下的 tools/
  6. 当前目录下的 tools/

模型目录需直接包含 *.param 文件；否则只检查一层子目录，子目录名需匹配：

  RIFE                         rife*
  Real-CUGAN、Real-ESRGAN、
  RealSR、SRMD、waifu2x        models*
  CAIN                         cain*、models*
  DAIN                         best*、models*
  IFRNet                       ifrnet*、models*

显式设置模型目录后，只在该目录及其直接子目录中按上述前缀查找。

三、注意事项
------------

- FFmpeg 硬件编码（NVENC/QSV/AMF）需要所用 FFmpeg 构建包含对应编码器，且本机
  驱动和硬件可用。首次启动会自动探测，结果缓存为设置文件同目录下的
  ffmpeg-hardware.json；可在「设置 → 工具 → FFmpeg」中重新探测。
- Anime4KCPP 输入支持 PNG/JPEG，不支持 WebP。官方 Windows CLI 包启用了 video
  module，请保留完整目录及其 5 个 FFmpeg DLL，不能只复制 ac_cli.exe。
- 详细规则见项目仓库中的 docs/tools.md。

验证工具与模型是否被正确识别：

  frame2x-run --check-env
