#!/usr/bin/env python3
"""Verify that a release tag matches frame2x.__version__."""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from frame2x import __version__


def validate_release_tag(tag: str, app_version: str = __version__) -> str:
    """Return the version encoded by *tag* or raise ValueError when mismatched."""
    normalized = tag.strip().rsplit("/", 1)[-1]
    if not normalized:
        raise ValueError("发布 tag 不能为空")
    if not normalized.startswith("v"):
        raise ValueError(f"发布 tag 必须以 v 开头: {normalized}")
    tag_version = normalized[1:]
    if tag_version != app_version:
        raise ValueError(
            f"发布 tag {normalized} 与应用版本 {app_version} 不一致"
        )
    return tag_version


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Validate release tag against app version")
    parser.add_argument(
        "tag",
        nargs="?",
        default=os.environ.get("GITHUB_REF_NAME"),
        help="release tag, for example v0.0.1 (default: GITHUB_REF_NAME)",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not args.tag:
        print("缺少发布 tag；请传参数或设置 GITHUB_REF_NAME", file=sys.stderr)
        return 2
    try:
        tag_version = validate_release_tag(args.tag)
    except ValueError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    print(f"Release tag matches: v{tag_version}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
