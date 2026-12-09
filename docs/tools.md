# 外部工具与模型

应用不随安装包分发 FFmpeg、RIFE、Real-CUGAN 或模型文件，需要自行准备。

## 可执行文件

按以下顺序查找，找到第一个匹配的文件就停止：

1. 环境变量 `FRAME2X_FFMPEG`、`FRAME2X_FFPROBE`、`FRAME2X_RIFE`、`FRAME2X_REALCUGAN`
2. 设置文件中的显式路径（默认 `<用户数据目录>/settings.json`，可用 `FRAME2X_SETTINGS` 指定其他文件）
3. 以下搜索根中的工具：名字以 `ffmpeg`、`rife`、`realcugan` / `real-cugan` 开头的目录（含其 `bin/`），或直接放在根下的同名可执行文件。搜索根按顺序为：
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
```

## 模型目录

模型目录留空时，按以下顺序查找：

1. 已解析到的工具可执行文件所在目录
2. `FRAME2X_TOOLS`
3. 设置文件中的 `tool_root`
4. 应用目录下的 `tools/`
5. 用户数据目录下的 `tools/`
6. 当前目录下的 `tools/`

每个目录只向下看一层：

- 目录自身直接包含 `*.param`：它就是一个模型目录。
- 否则按名字顺序检查一级子目录：RIFE 只认名字以 `rife` 开头且直接包含 `*.param` 的目录；Real-CUGAN 只认名字以 `models` 开头且直接包含 `*.param` 的目录。
- 不会继续向更深层递归；同一路径只保留第一次出现。

如果在设置文件里显式指定了模型目录，就只在该目录中查找，不再自动搜索。显式目录可以是模型目录本身，也可以是包含模型子目录的父目录（只看一层）。相对路径按设置文件所在目录解析。

工具或模型缺失时，节点会给出明确错误。

## 检查解析结果

```bash
frame2x-run --check-env
```

`--check-env` 会打印设置文件位置、解析到的工具路径、来源和模型数量；缺失时以非零状态退出。

实现位于 `src/frame2x/tools.py` 的 `_search_roots()`、`_resolve_binary()` 和 `_model_dirs()`。
