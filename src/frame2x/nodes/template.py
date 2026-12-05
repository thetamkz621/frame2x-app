"""User-authored command templates for the advanced FFmpeg nodes.

A template is a list of lines. Blank lines and lines starting with # are
ignored; every other line is one command. Lines are split into tokens before
the {name} variables are substituted, so a path containing spaces stays a
single argument and no shell quoting is involved. {{ and }} produce literal
braces.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

from ..core.i18n import tr

_NAME_RE = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")
_OPEN = "@@BRACE_OPEN@@"
_CLOSE = "@@BRACE_CLOSE@@"


class TemplateError(Exception):
    """The template is malformed or references an unavailable variable."""


def split_command(line: str) -> list[str]:
    """Split one command line, honouring single and double quotes.

    Inside double quotes a backslash escapes a quote or another backslash;
    inside single quotes everything is literal.
    """
    tokens: list[str] = []
    current: list[str] = []
    quote = ""
    index = 0
    while index < len(line):
        char = line[index]
        if not quote and char in {'"', "'"}:
            quote = char
            index += 1
            continue
        if quote and char == quote:
            quote = ""
            index += 1
            continue
        if (
            char == "\\"
            and quote == '"'
            and index + 1 < len(line)
            and line[index + 1] in {'"', "\\"}
        ):
            current.append(line[index + 1])
            index += 2
            continue
        if char.isspace() and not quote:
            if current:
                tokens.append("".join(current))
                current = []
            index += 1
            continue
        current.append(char)
        index += 1
    if quote:
        raise TemplateError(tr("命令模板中的引号没有闭合: {}", line))
    if current:
        tokens.append("".join(current))
    return tokens


def _substitute(token: str, values: Mapping[str, str]) -> str:
    def replace(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise TemplateError(tr("命令模板引用了未连接或未知的变量: {{{}}}", name))
        return str(values[name])

    return _NAME_RE.sub(replace, token)


def render_commands(template: str, values: Mapping[str, str]) -> list[list[str]]:
    """Expand a template into one argv list per non-comment line."""
    commands: list[list[str]] = []
    for raw_line in template.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        protected = line.replace("{{", _OPEN).replace("}}", _CLOSE)
        tokens = split_command(protected)
        rendered = [
            _substitute(token, values).replace(_OPEN, "{").replace(_CLOSE, "}")
            for token in tokens
        ]
        if rendered:
            commands.append(rendered)
    if not commands:
        raise TemplateError(tr("命令模板为空"))
    return commands
