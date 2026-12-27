"""Command-line entry point for operator-only cloud shop provisioning."""
from __future__ import annotations

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))


def main() -> int:
    from cloud_service.provisioning import main as provisioning_main
    return provisioning_main()


if __name__ == "__main__":
    raise SystemExit(main())
