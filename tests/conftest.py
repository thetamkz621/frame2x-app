import os

import pytest

# GUI tests must never require a display.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def isolate_settings(tmp_path, monkeypatch):
    """Keep the developer's real settings file out of the test suite."""
    monkeypatch.setenv("FRAME2X_SETTINGS", str(tmp_path / "settings.json"))
    from frame2x import tools

    tools.clear_tool_cache()
    yield
    tools.clear_tool_cache()
