"""Built-in node definitions.

Importing this package registers every built-in node in :data:`frame2x.core.registry.REGISTRY`.
"""

from __future__ import annotations

from . import (
    anime4kcpp,
    encode,
    frame_extract,
    frame_sequence_source,
    image_export,
    image_input,
    interpolation_nodes,
    realcugan,
    rife,
    upscale_nodes,
    video_source,
)

__all__ = [
    "anime4kcpp",
    "encode",
    "frame_extract",
    "frame_sequence_source",
    "image_export",
    "image_input",
    "interpolation_nodes",
    "realcugan",
    "rife",
    "upscale_nodes",
    "video_source",
]
