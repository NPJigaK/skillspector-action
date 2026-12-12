from __future__ import annotations

import sys

from .config import Config, ScanPathError
from .runner import run_action


def main() -> int:
    try:
        return run_action(Config.from_env())
    except ScanPathError as exc:
        print(exc, file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
