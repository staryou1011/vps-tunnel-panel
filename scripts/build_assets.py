"""Build assets (multi-resolution Windows .ico) for vps-tunnel-panel."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.config import ICON_PATH
from app.icons import save_ico


def main() -> int:
    out = save_ico(ICON_PATH)
    print(f"Generated icon: {out} ({out.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
