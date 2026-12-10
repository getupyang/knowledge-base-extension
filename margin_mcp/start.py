"""Absolute-path launcher for clients whose working directory is not the repo."""

import sys
from pathlib import Path

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
    from margin_mcp.__main__ import main

    main()
