"""Display text for node definitions.

Node and core packages must not import Qt, so their label and description
fields stay in the source language. The GUI translates those strings at the
boundary instead. The catalog below exists so pyside6-lupdate can extract all
node metadata even though the strings are passed to translate() dynamically.
"""

from __future__ import annotations

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

CONTEXT = "NodeText"

# lupdate only sees literal arguments, so list every built-in string here.
CATALOG = (
    QT_TRANSLATE_NOOP("NodeText", "RIFE 插帧"),
    QT_TRANSLATE_NOOP("NodeText", "AI 处理"),
    QT_TRANSLATE_NOOP("NodeText", "使用 rife-ncnn-vulkan 对帧序列进行插帧，输出帧率同步提高。"),
    QT_TRANSLATE_NOOP("NodeText", "帧序列"),
    QT_TRANSLATE_NOOP("NodeText", "插帧倍率"),
    QT_TRANSLATE_NOOP("NodeText", "模型"),
    QT_TRANSLATE_NOOP("NodeText", "空间 TTA"),
    QT_TRANSLATE_NOOP("NodeText", "UHD 模式"),
    QT_TRANSLATE_NOOP("NodeText", "运行设备"),
    QT_TRANSLATE_NOOP("NodeText", "自动"),
    QT_TRANSLATE_NOOP("NodeText", "Real-CUGAN 超分"),
    QT_TRANSLATE_NOOP("NodeText", "使用 realcugan-ncnn-vulkan 放大帧序列。"),
    QT_TRANSLATE_NOOP("NodeText", "放大倍率"),
    QT_TRANSLATE_NOOP("NodeText", "降噪等级"),
    QT_TRANSLATE_NOOP("NodeText", "不降噪 (-1)"),
    QT_TRANSLATE_NOOP("NodeText", "轻 (0)"),
    QT_TRANSLATE_NOOP("NodeText", "中 (1)"),
    QT_TRANSLATE_NOOP("NodeText", "强 (2)"),
    QT_TRANSLATE_NOOP("NodeText", "最强 (3)"),
    QT_TRANSLATE_NOOP("NodeText", "models-pro (保守)"),
    QT_TRANSLATE_NOOP("NodeText", "models-se (通用)"),
    QT_TRANSLATE_NOOP("NodeText", "Tile 大小 (0=自动)"),
    QT_TRANSLATE_NOOP("NodeText", "TTA 模式"),
    QT_TRANSLATE_NOOP("NodeText", "视频拆分"),
    QT_TRANSLATE_NOOP("NodeText", "将视频拆分为帧序列与独立音轨；没有音轨时音频输出为空。"),
    QT_TRANSLATE_NOOP("NodeText", "视频"),
    QT_TRANSLATE_NOOP("NodeText", "音频"),
    QT_TRANSLATE_NOOP("NodeText", "图像格式"),
    QT_TRANSLATE_NOOP("NodeText", "起始时间 (秒)"),
    QT_TRANSLATE_NOOP("NodeText", "时长 (秒，0=全部)"),
    QT_TRANSLATE_NOOP("NodeText", "使用命令模板"),
    QT_TRANSLATE_NOOP("NodeText", "命令模板"),
    QT_TRANSLATE_NOOP("NodeText", "每行一条命令；变量：{video} {frames_pattern} {audio} {ffmpeg}"),
    QT_TRANSLATE_NOOP("NodeText", "视频编码"),
    QT_TRANSLATE_NOOP("NodeText", "输入 / 输出"),
    QT_TRANSLATE_NOOP("NodeText", "把帧序列编码为视频；可选音频输入默认直接复制音轨（copy）。"),
    QT_TRANSLATE_NOOP("NodeText", "音频输入"),
    QT_TRANSLATE_NOOP("NodeText", "输出文件"),
    QT_TRANSLATE_NOOP("NodeText", "视频文件 (*.mp4 *.mkv *.mov);;所有文件 (*)"),
    QT_TRANSLATE_NOOP("NodeText", "编码器"),
    QT_TRANSLATE_NOOP("NodeText", "编码预设"),
    QT_TRANSLATE_NOOP("NodeText", "CRF 质量"),
    QT_TRANSLATE_NOOP("NodeText", "像素格式"),
    QT_TRANSLATE_NOOP("NodeText", "音频处理"),
    QT_TRANSLATE_NOOP("NodeText", "复制音轨 (copy)"),
    QT_TRANSLATE_NOOP("NodeText", "AAC 重编码"),
    QT_TRANSLATE_NOOP("NodeText", "帧率覆盖 (0=自动)"),
    QT_TRANSLATE_NOOP("NodeText", "额外参数"),
    QT_TRANSLATE_NOOP("NodeText", "例如 -tune animation"),
    QT_TRANSLATE_NOOP("NodeText", "每行一条命令；变量：{frames} {audio} {output} {ffmpeg}"),
    QT_TRANSLATE_NOOP("NodeText", "视频输入"),
    QT_TRANSLATE_NOOP("NodeText", "选择要处理的视频文件，并读取其元信息。"),
    QT_TRANSLATE_NOOP("NodeText", "视频文件"),
    QT_TRANSLATE_NOOP("NodeText", "选择或输入视频路径"),
    QT_TRANSLATE_NOOP("NodeText", "视频文件 (*.mp4 *.mkv *.mov *.webm *.avi *.m4v *.flv);;所有文件 (*)"),
    QT_TRANSLATE_NOOP("NodeText", "组输入"),
    QT_TRANSLATE_NOOP("NodeText", "组输出"),
    QT_TRANSLATE_NOOP("NodeText", "节点组"),
    QT_TRANSLATE_NOOP("NodeText", "输入"),
    QT_TRANSLATE_NOOP("NodeText", "输出"),
    QT_TRANSLATE_NOOP("NodeText", "组的外部输入；每个端点对应组外的一个输入端口。"),
    QT_TRANSLATE_NOOP("NodeText", "组的外部输出；每个端点对应组外的一个输出端口。"),
    QT_TRANSLATE_NOOP("NodeText", "拆分并编码"),
    QT_TRANSLATE_NOOP("NodeText", "视频拆分后直接编码，常用最小链路。"),
    QT_TRANSLATE_NOOP("NodeText", "插帧 + 超分"),
    QT_TRANSLATE_NOOP("NodeText", "RIFE 2x 插帧后接 Real-CUGAN 2x 超分。"),
    QT_TRANSLATE_NOOP("NodeText", "选择视频后显示格式信息"),
    QT_TRANSLATE_NOOP("NodeText", "分辨率"),
    QT_TRANSLATE_NOOP("NodeText", "帧率"),
    QT_TRANSLATE_NOOP("NodeText", "帧数"),
    QT_TRANSLATE_NOOP("NodeText", "时长"),
    QT_TRANSLATE_NOOP("NodeText", "未选择视频"),
    QT_TRANSLATE_NOOP("NodeText", "未知"),
    QT_TRANSLATE_NOOP("NodeText", "有音频"),
    QT_TRANSLATE_NOOP("NodeText", "无音频"),
    QT_TRANSLATE_NOOP("NodeText", "无法解析视频"),
    QT_TRANSLATE_NOOP("NodeText", "文件不存在: {}"),
    QT_TRANSLATE_NOOP("NodeText", "不是视频文件: {}"),
    QT_TRANSLATE_NOOP("NodeText", "无法读取视频信息"),
    QT_TRANSLATE_NOOP("NodeText", "通用"),
    QT_TRANSLATE_NOOP("NodeText", "打开后除输出路径外，结构化参数不再生效，只按模板执行。"),
    QT_TRANSLATE_NOOP("NodeText", "每行一条命令，# 只注释当前行。\n常用变量：{frames} {audio} {output} {ffmpeg}\n其余变量与示例见 docs/architecture.md「命令模板」。"),
    QT_TRANSLATE_NOOP("NodeText", "打开后结构化参数（除图像格式）不再生效，只按模板执行。"),
    QT_TRANSLATE_NOOP("NodeText", "每行一条命令，# 只注释当前行。\n常用变量：{video} {frames_pattern} {audio} {ffmpeg}\n其余变量与示例见 docs/architecture.md「命令模板」。"),
)


def translate(value: str) -> str:
    """Translate a node label, description or parameter string."""
    if not value:
        return value
    return QCoreApplication.translate(CONTEXT, value)
