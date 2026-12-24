import os

import pytest

# GUI tests must never require a display.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolate_settings(tmp_path, monkeypatch):
    """Keep the developer's real settings file out of the test suite."""
    monkeypatch.setenv("FRAME2X_SETTINGS", str(tmp_path / "settings.json"))
    monkeypatch.setenv("FRAME2X_LOG_DIR", str(tmp_path / "logs"))
    monkeypatch.setenv("FRAME2X_I18N_DIR", str(tmp_path / "i18n"))
    monkeypatch.setenv("FRAME2X_WORKSPACE", str(tmp_path / "workspace"))
    from frame2x import capabilities, tools
    from frame2x.capabilities import PROBE_KINDS
    from frame2x.core.i18n import set_language

    tools.clear_tool_cache()
    for kind in PROBE_KINDS:
        capabilities.clear_memory(kind)
    # Most tests assert the Chinese source messages. Keep that state
    # deterministic; language-specific tests set their target explicitly.
    set_language("zh_CN")
    yield
    tools.clear_tool_cache()
    for kind in PROBE_KINDS:
        capabilities.clear_memory(kind)
    set_language("zh_CN")
