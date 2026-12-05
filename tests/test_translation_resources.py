"""Translation resources must stay complete and consistent.

The checks reuse scripts/update_translations.py so the developer workflow and
the test suite cannot drift apart.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import update_translations as tool


def test_no_unfinished_or_empty_translations():
    _translations, problems = tool.load_translations()

    assert problems == []


def test_every_gui_message_has_a_translation():
    translations, _problems = tool.load_translations()

    missing = [
        f"[{context}] {source!r}"
        for context, source in tool.gui_messages()
        if (context, source) not in translations
    ]

    assert missing == []


def test_every_core_message_has_a_translation():
    from frame2x.core.i18n_en import ENGLISH

    missing = [
        source
        for source in tool.core_messages()
        if source not in ENGLISH or not ENGLISH[source].strip()
    ]

    assert missing == []


def test_script_check_mode_passes():
    assert tool.main(["--check"]) == 0
