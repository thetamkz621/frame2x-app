"""Release tag and package version consistency checks."""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import check_release_version


def test_matching_release_tag_is_accepted():
    assert check_release_version.validate_release_tag("v0.0.1", "0.0.1") == "0.0.1"
    assert (
        check_release_version.validate_release_tag("refs/tags/v0.0.1", "0.0.1")
        == "0.0.1"
    )


@pytest.mark.parametrize(
    ("tag", "message"),
    [
        ("0.0.1", "必须以 v 开头"),
        ("v0.2.0", "不一致"),
        ("", "不能为空"),
    ],
)
def test_invalid_release_tags_are_rejected(tag, message):
    with pytest.raises(ValueError, match=message):
        check_release_version.validate_release_tag(tag, "0.0.1")


def test_cli_uses_explicit_tag(capsys):
    assert check_release_version.main([f"v{check_release_version.__version__}"]) == 0
    assert "matches" in capsys.readouterr().out


def test_cli_requires_tag(monkeypatch, capsys):
    monkeypatch.delenv("GITHUB_REF_NAME", raising=False)
    assert check_release_version.main([]) == 2
    assert "缺少发布 tag" in capsys.readouterr().err
