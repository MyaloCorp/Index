"""`dvi` entry point.

Minimal stand-in for DVI-000: only the `ingest` verb is wired, and only far enough to
exercise the Stage-1 spine. `score|publish|backtest` and real config loading land with
their own issues.
"""

from __future__ import annotations

import argparse
import logging
import sys

from dvi import __version__
from dvi.ingest import CursorStore, RawStore, registry, run_ingest
from dvi.paths import DEFAULT_DATA_ROOT, DataLayout


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dvi", description="Disruption Vulnerability Index")
    parser.add_argument("--version", action="version", version=f"dvi {__version__}")
    parser.add_argument("--data-root", default=str(DEFAULT_DATA_ROOT))
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    ingest = sub.add_parser("ingest", help="fetch new records from a source into data/raw/")
    ingest.add_argument("--source", required=True, help=f"one of: {', '.join(registry.available()) or '(none registered)'}")
    ingest.add_argument("--factor", default="ai_screen_work")
    ingest.add_argument("--limit", type=int, default=None)
    ingest.add_argument("--reset-cursor", action="store_true", help="force a full backfill")
    ingest.add_argument("--dry-run", action="store_true")

    sub.add_parser("sources", help="list registered ingest sources")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )
    layout = DataLayout.at(args.data_root)

    if args.command == "sources":
        print("\n".join(registry.available()) or "(none registered)")
        return 0

    adapter = registry.create(args.source)
    cursors = CursorStore(layout.state)
    if args.reset_cursor:
        cursors.reset(adapter.source)

    report = run_ingest(
        adapter,
        RawStore(layout.raw, adapter.source),
        cursors,
        limit=args.limit,
        dry_run=args.dry_run,
    )
    print(
        f"{report.source}: written={report.written} deduped={report.deduplicated} "
        f"stale={report.skipped_stale} cursor={report.cursor_after}"
    )
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
