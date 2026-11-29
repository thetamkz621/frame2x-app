"""Built-in node definitions.

Importing this package registers every built-in node in :data:`frame2x.core.registry.REGISTRY`.
"""

from __future__ import annotations

from . import command, encode, frame_extract, realcugan, rife, video_source

__all__ = ["command", "encode", "frame_extract", "realcugan", "rife", "video_source"]
