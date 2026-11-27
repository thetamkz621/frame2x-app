"""Built-in node definitions.

Importing this package registers every built-in node in :data:`frame2x.core.registry.REGISTRY`.
"""

from __future__ import annotations

from . import encode, frame_extract, realcugan, rife, video_output, video_source

__all__ = ["encode", "frame_extract", "realcugan", "rife", "video_output", "video_source"]
