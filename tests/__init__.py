"""AirRelay tests."""

import sys
from pathlib import Path

# Source lives in src/; make `airrelay` importable for `unittest discover`.
SRC = Path(__file__).resolve().parent.parent / "src"
if SRC.is_dir() and str(SRC) not in sys.path:
    sys.path.insert(0, str(SRC))
