"""CLI entry point: ``python -m market_intelligence --transport {stdio,http}``."""

from __future__ import annotations

import argparse
import sys

from market_intelligence.config import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="market-intelligence-mcp")
    parser.add_argument("--transport", choices=["stdio", "http"], default=None)
    args = parser.parse_args()

    try:
        settings = load_settings(args.transport)
    except ValueError as exc:
        print(f"Configuration error: {exc}", file=sys.stderr)
        sys.exit(2)

    from market_intelligence.server import serve

    serve(settings)


if __name__ == "__main__":
    main()
