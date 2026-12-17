外部工具与模型准备说明
======================

本发行包不包含 FFmpeg、FFprobe、rife-ncnn-vulkan、realcugan-ncnn-vulkan、Anime4KCPP 及模型文件。
请自行下载并放置到以下任一位置：

1. 直接放在本程序同级目录下的 tools/ 文件夹中（推荐）：

   tools/
     ffmpeg-*/bin/ffmpeg(.exe)
     ffmpeg-*/bin/ffprobe(.exe)
     rife-ncnn-vulkan-*/
       rife-ncnn-vulkan(.exe)
       rife-v4.6/
     realcugan-ncnn-vulkan-*/
       realcugan-ncnn-vulkan(.exe)
       models-se/
       models-pro/
     Anime4KCPP-CLI-*/
       ac_cli(.exe)
       avcodec-*.dll 等 5 个 FFmpeg DLL（仅官方 Windows CLI 发布包；请保留完整目录）

2. 或放到用户数据目录下的 tools/：
   - Windows: %LOCALAPPDATA%\frame2x-app\tools
   - Linux:   ~/.local/share/frame2x-app/tools

3. 或在 GUI「编辑 → 设置…」中显式指定工具与模型路径，也可设置环境变量：
   FRAME2X_TOOLS / FRAME2X_FFMPEG / FRAME2X_FFPROBE / FRAME2X_RIFE / FRAME2X_REALCUGAN / FRAME2X_ANIME4KCPP

验证工具与模型是否被正确识别：

   frame2x-run --check-env
