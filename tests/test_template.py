"""Command-template parsing and starter templates."""

from __future__ import annotations

import pytest

from frame2x.nodes.encode import default_template as encode_template
from frame2x.nodes.frame_extract import default_template as split_template
from frame2x.nodes.template import TemplateError, render_commands, split_command


def test_split_command_honours_quotes():
    assert split_command('a "b c" d') == ["a", "b c", "d"]
    assert split_command('a "b \\"c\\""') == ["a", 'b "c"']
    assert split_command("select='not(mod(n\\,5))'") == ["select=not(mod(n\\,5))"]
    assert split_command("a 'b c'") == ["a", "b c"]


def test_substitution_keeps_paths_as_single_tokens():
    commands = render_commands('echo {path} "{path}"', {"path": "/tmp/a b.mp4"})
    assert commands == [["echo", "/tmp/a b.mp4", "/tmp/a b.mp4"]]


def test_unknown_variable_is_reported():
    with pytest.raises(TemplateError, match="video"):
        render_commands("echo {video}", {})


def test_comments_blank_lines_and_escaped_braces():
    template = "\n# 注释\necho {{literal}}\n"
    assert render_commands(template, {}) == [["echo", "{literal}"]]


def test_comment_only_affects_its_own_line():
    assert render_commands("# echo hidden\necho shown", {}) == [["echo", "shown"]]


def test_unclosed_quote_is_reported():
    with pytest.raises(TemplateError):
        render_commands('echo "unfinished', {})


def test_encode_template_uses_the_connected_audio_input():
    without = encode_template({"codec": "libx264", "preset": "fast"}, set())
    active = [line for line in without.splitlines() if not line.startswith("#")]
    assert all("{audio}" not in line for line in active)
    assert "{frames}" in active[0]
    assert "-c:v libx264" in active[0]

    with_audio = encode_template(
        {"codec": "libx264", "preset": "fast", "audio_mode": "copy"}, {"audio"}
    )
    assert "-i {audio}" in with_audio
    assert "-map 1:a:0" in with_audio


def test_split_template_offers_an_audio_command():
    template = split_template({"format": "jpg", "start": 1.5, "duration": 2}, set())
    assert "-q:v 2" in template
    assert "{frames_pattern}" in template
    assert "{audio}" in template
    comments = [line for line in template.splitlines() if line.startswith("#")]
    assert len(comments) == 1
    assert comments[0].startswith("# {ffmpeg}")
    assert "{audio}" in comments[0]


def test_concat_file_does_not_repeat_the_last_frame(tmp_path):
    from frame2x.core.data import FrameSequence
    from frame2x.nodes.encode import _write_concat_file

    frames_dir = tmp_path / "frames"
    frames_dir.mkdir()
    for number in range(1, 4):
        (frames_dir / f"frame_{number:08d}.png").write_bytes(b"png")
    frames = FrameSequence(
        directory=frames_dir,
        fps=8.0,
        width=32,
        height=32,
        frame_count=3,
        pattern="frame_%08d.png",
        first_number=1,
        contiguous=True,
    )
    target = tmp_path / "frames.ffconcat"
    _write_concat_file(frames, 8.0, target)
    text = target.read_text(encoding="utf-8")
    assert text.count("file '") == 3
    assert text.count("duration ") == 3
