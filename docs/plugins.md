# 声明式节点插件（实验性，暂缓）

> 当前产品范围仅支持内置官方节点。以下声明式插件基础作为未来自定义节点/插件方向的实验性结构记录保留，不承诺近期支持，也不提供产品级插件管理界面。

frame2x-app 的实验性代码可从显式配置的目录或 JSON 文件发现**声明式节点**。插件清单不导入任意 Python 模块，但清单中的命令仍会作为外部进程执行，因此只应加载可信文件。

## 启用

设置环境变量 `FRAME2X_NODE_PLUGINS`，值为一个或多个目录/JSON 文件，使用当前平台的路径分隔符：

```bash
# Linux/macOS
FRAME2X_NODE_PLUGINS="$HOME/frame2x-plugins:/opt/frame2x/plugins" frame2x-app

# Windows PowerShell
$env:FRAME2X_NODE_PLUGINS = "D:\frame2x-plugins"
frame2x-app
```

目录中的 `*.json` 会按文件名排序加载；单个清单失败不会阻止其他插件加载。

## 清单格式

```json
{
  "format": "frame2x.plugin",
  "version": 1,
  "id": "example",
  "plugin_version": "1.0.0",
  "nodes": [
    {
      "id": "copy-frame",
      "label": "Copy Frame",
      "category": "Plugins",
      "version": 1,
      "description": "Run a user command and expose a frame directory.",
      "inputs": [
        {"id": "frames", "label": "Frames", "type": "frame_sequence"}
      ],
      "outputs": [
        {
          "id": "frames",
          "label": "Frames",
          "type": "frame_sequence",
          "path": "outputs/plugin-frames"
        }
      ],
      "parameters": [
        {
          "id": "fps",
          "label": "FPS",
          "kind": "float",
          "default": 24,
          "minimum": 1
        }
      ],
      "command": "{python} tools/copy_frames.py {frames} {output}",
      "tools": [],
      "lifetime": "temporary",
      "cacheable": false
    }
  ]
}
```

## 命令变量

- `{python}`：当前应用使用的 Python 解释器。冻结包中该功能可能不可用。
- `{work_dir}`、`{workspace}`、`{node}`：当前节点临时目录、工作区、节点目录。
- 每个输入端口 ID：对应输入数据的文件或目录路径。
- 每个参数 ID：参数的字符串值。
- 第一个输出：`{output}`；所有输出还可使用 `{output_<port-id>}`。
- `tools` 中声明的工具键（如 `ffmpeg`）：对应已验证的二进制路径。

命令按行拆分，不经过 shell；路径含空格时仍作为单个参数传递。

## 输出类型

当前支持：

- `video`：用 ffprobe 包装为 `VideoData`
- `audio`：用 ffprobe 包装为 `AudioData`
- `frame_sequence`：扫描输出目录并按 `fps` 参数（或输入帧率）构建 `FrameSequence`

没有输出的纯命令节点可省略 `outputs`。

## 限制与安全边界

- 只加载 JSON 清单，不导入第三方 Python 代码。
- 命令拥有当前用户权限，可执行任意程序；请只加载可信插件。
- 当前不支持插件依赖安装、版本约束求解、Python hook、输入变体或插件 UI 扩展。
- `cacheable` 默认为 `false`。声明为 `true` 时，缓存键仍只包含参数、输入、应用版本、工具指纹和节点类型。
