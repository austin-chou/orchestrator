"""orchestrator run [--dry-run] [--config PATH]"""

import argparse
import sys
from pathlib import Path

from .config import ConfigError, load_config
from .linear import Linear, LinearError
from .runner import run
from .tickets import StateNotFound

DEFAULT_CONFIG = Path(__file__).parent / "config.yaml"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="orchestrator", description="Run coding agents on Linear tickets.")
    sub = parser.add_subparsers(dest="command", required=True)
    run_cmd = sub.add_parser("run", help="process every ready ticket, then exit")
    run_cmd.add_argument("--dry-run", action="store_true", help="show what would run; change nothing")
    run_cmd.add_argument("--config", default=DEFAULT_CONFIG, help=f"config file (default {DEFAULT_CONFIG})")
    args = parser.parse_args(argv)

    try:
        cfg = load_config(Path(args.config).expanduser())
    except (ConfigError, OSError) as e:
        print(f"config error: {e}", file=sys.stderr)
        return 2
    try:
        run(cfg, Linear(cfg.linear_api_key), dry_run=args.dry_run)
    except (LinearError, StateNotFound) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
