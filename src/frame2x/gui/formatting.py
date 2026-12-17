"""Locale-aware formatting helpers shared by GUI panels."""

from __future__ import annotations

from datetime import datetime

from PySide6.QtCore import QLocale

_BYTE_UNITS = ("B", "KiB", "MiB", "GiB", "TiB")


def format_bytes(size: int) -> str:
    value = float(max(0, int(size)))
    locale = QLocale()
    for unit in _BYTE_UNITS:
        if value < 1024 or unit == _BYTE_UNITS[-1]:
            if unit == "B":
                return f"{locale.toString(int(value))} B"
            return f"{locale.toString(value, 'f', 1)} {unit}"
        value /= 1024
    return f"{locale.toString(max(0, int(size)))} B"


def format_timestamp(value: float, pattern: str = "yyyy-MM-dd HH:mm:ss") -> str:
    try:
        stamp = datetime.fromtimestamp(value)
    except (OSError, OverflowError, ValueError):
        return ""
    return QLocale().toString(stamp, pattern)
