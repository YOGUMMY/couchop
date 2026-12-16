"""couchhop launcher. Works with python, pythonw and as `python launch.pyw <command>`."""

from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from couchhop.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
