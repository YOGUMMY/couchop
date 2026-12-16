"""Entry point for the windowed couchhop.exe. With no arguments it opens the control window."""

from __future__ import annotations

import sys

if len(sys.argv) == 1:
    sys.argv.append("ui")

from couchhop.cli import main  # noqa: E402

raise SystemExit(main())
