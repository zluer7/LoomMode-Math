"""Canonical checkout entry; factory import occurs only after workspace ownership."""
import sys
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from loommode.host.canonical import main

if __name__ == "__main__":
    raise SystemExit(main())
