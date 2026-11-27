import os

# GUI tests must never require a display.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
