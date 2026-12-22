# frame2x-app

frame2x-app 是一个本地运行的节点式视频、帧序列与图片处理工具。它在画布上用有向无环图组织输入、拆帧、插帧、超分、图片导出和视频编码，并可保存为 JSON 工作流，通过桌面界面或无界面命令执行。

## 主要功能

- **可视化工作流编辑**：在画布上创建节点、连接端口并组织处理流程。工作流以带版本的 JSON 保存，可在桌面界面或无界面模式中执行。
- **多源媒体输入**：支持处理视频或已有帧序列，也可导入单张图片、创建图片队列和按照目录批量处理。
- **插帧与超分处理**：提供多种插帧和超分节点，覆盖常规视频、动漫内容等处理场景。节点统一管理模型、处理设备、输出格式等执行参数。
- **画面与结果预览**：内置预览窗口，支持视频和图片。输入节点选择文件后即可预览，处理节点运行时可以即时预览。
- **可靠执行与复用**：执行引擎负责产物依赖分析，存在可重复利用的中间产物时不重复执行。可查看过往运行历史，复用/还原过去的执行流程。
- **节点组与预设**：支持对节点进行分组、自定义节点组的输入输出。节点组可以导出为预设在不同工作流之间复用。
- **桌面体验与自动化**：提供深色/浅色主题和中英文界面；桌面 GUI 与无界面 CLI 共用同一套图模型、调度和缓存机制，便于交互调试与自动化运行。

## 环境要求

- Python 3.10+
- FFmpeg 与 FFprobe
- 按需准备相应处理引擎及其模型文件
- Vulkan / OpenCL / CUDA 驱动（可选；缺失时降级为 CPU 运行）

> 仓库不随源码分发处理引擎和模型。查找规则、目录布局和模型发现方式见 [外部工具与模型](docs/tools.md)。

## 安装

Linux：

```bash
python3 -m venv .venv
source .venv/bin/activate
python3 -m pip install -e .
```

Windows：

```powershell
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e .
```

## 运行

```bash
frame2x-app                          # 启动 GUI
frame2x-run workflow.json            # 无界面运行工作流
frame2x-run --check-env              # 检查外部工具与模型
```

## 文档

- [使用指南](docs/usage.md)
- [外部工具与模型](docs/tools.md)
- [架构](docs/architecture.md)
- [开发](docs/development.md)
- [本地化](docs/i18n.md)
- [声明式插件（实验性）](docs/plugins.md)

## 许可

frame2x-app 本体基于 MIT License 发布，完整文本见 [LICENSE](LICENSE)。

第三方组件与模型许可信息见 [THIRD_PARTY_LICENSES](packaging/THIRD_PARTY_LICENSES.md)