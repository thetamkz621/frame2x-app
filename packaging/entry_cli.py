"""PyInstaller entry wrapper for the headless CLI executable."""

from frame2x.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
