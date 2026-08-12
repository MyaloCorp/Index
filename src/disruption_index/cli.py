"""`dvi` — the whole runtime surface (§7.1).

There is no server. GitHub Actions runs this same CLI on a schedule, which is why every
subcommand must be independently runnable and idempotent: the scheduler's only contract
with the pipeline is these four verbs.
"""

from __future__ import annotations

import argparse
import json
import logging
import sys
from dataclasses import replace
from datetime import date
from pathlib import Path
from typing import Any

from disruption_index import __version__
from disruption_index.config import (
    DEFAULT_CONFIG_DIR,
    ConfigError,
    FactorConfig,
    load_factor,
    load_universe,
)
from disruption_index.ingest import AdapterContext, CursorStore, RawStore, registry, run_ingest
from disruption_index.normalize import run_normalize
from disruption_index.paths import DEFAULT_DATA_ROOT, DataLayout
from disruption_index.publish import ValidationFailed, run_publish
from disruption_index.score import available_factors, run_score
from disruption_index.validate import run_backtest, run_validation

log = logging.getLogger("dvi")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="dvi", description="Disruption Vulnerability Index")
    parser.add_argument("--version", action="version", version=f"dvi {__version__}")
    parser.add_argument("--data-root", default=str(DEFAULT_DATA_ROOT))
    parser.add_argument("--config-dir", default=str(DEFAULT_CONFIG_DIR))
    parser.add_argument("-v", "--verbose", action="store_true")
    sub = parser.add_subparsers(dest="command", required=True)

    def stage(name: str, help_: str) -> argparse.ArgumentParser:
        p = sub.add_parser(name, help=help_)
        p.add_argument("--factor", required=True, help="factor config name, e.g. ai_screen_work")
        return p

    ingest = stage("ingest", "fetch new records from the factor's sources into data/raw/")
    ingest.add_argument("--source", help="restrict to one source slug (default: all in config)")
    ingest.add_argument("--limit", type=int, default=None)
    ingest.add_argument("--reset-cursor", action="store_true", help="force a full backfill")
    ingest.add_argument("--dry-run", action="store_true")
    ingest.add_argument(
        "--report",
        help="write a machine-readable summary (touched tickers, counts) for a scheduled job",
    )

    scored = stage("score", "normalize + score the universe into data/interim/")
    scored.add_argument(
        "--only",
        help="comma-separated tickers (ad-hoc reruns). NOTE: cross-sectional normalization "
        "means a partial score is not a publishable ranking",
    )
    published = stage("publish", "write a dated index snapshot to data/processed/")
    published.add_argument("--as-of", default=date.today().isoformat())
    published.add_argument(
        "--skip-validation",
        action="store_true",
        help="publish without the DVI-015 gate (for debugging; never in the scheduled run)",
    )
    validated = stage("validate", "run schema/freshness/range/drift/provenance checks")
    validated.add_argument("--as-of", default=date.today().isoformat())
    stage("backtest", "score past snapshots against realised outcomes")

    sub.add_parser("sources", help="list registered ingest sources")
    sub.add_parser("factors", help="list registered factor plugins")
    return parser


def _cmd_ingest(args: argparse.Namespace, factor: FactorConfig, layout: DataLayout) -> int:
    slugs = [args.source] if args.source else list(factor.sources)
    if not slugs:
        log.warning("%s: no sources configured", factor.name)
    cursors = CursorStore(layout.state)
    ctx = AdapterContext.from_env(
        config_dir=Path(args.config_dir),
        factor=factor,
        universe=load_universe(args.config_dir),
        cache_dir=layout.cache,
    )
    failed_sources = 0
    reports: list[dict[str, Any]] = []
    for slug in slugs:
        try:
            adapter = registry.create(slug, ctx)
            if args.reset_cursor:
                cursors.reset(adapter.source)
            report = run_ingest(
                adapter,
                RawStore(layout.raw, adapter.source),
                cursors,
                limit=args.limit,
                dry_run=args.dry_run,
            )
        except Exception as exc:
            # One misconfigured or unreachable source must not cost the others their run.
            failed_sources += 1
            log.error("%s: %s", slug, exc)
            print(f"{slug}: FAILED ({exc})", file=sys.stderr)
            continue
        reports.append(
            {
                "source": report.source,
                "written": report.written,
                "deduplicated": report.deduplicated,
                "failures": list(report.failures),
                "touched": list(report.touched),
            }
        )
        failed = f" failed={len(report.failures)}" if report.failures else ""
        print(
            f"{report.source}: written={report.written} deduped={report.deduplicated} "
            f"stale={report.skipped_stale} cursor={report.cursor_after}{failed}"
        )
    if args.report:
        touched = sorted({ticker for r in reports for ticker in r["touched"]})
        Path(args.report).write_text(
            json.dumps(
                {"factor": factor.name, "sources": reports, "touched": touched},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    return 1 if failed_sources else 0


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

    if args.command == "factors":
        print("\n".join(available_factors()) or "(none registered)")
        return 0

    try:
        factor = load_factor(args.factor, args.config_dir)
    except ConfigError as exc:
        print(f"config error: {exc}", file=sys.stderr)
        return 2

    if args.command == "ingest":
        return _cmd_ingest(args, factor, layout)

    if args.command == "score":
        universe = load_universe(args.config_dir)
        if args.only:
            wanted = {t.strip().upper() for t in args.only.split(",") if t.strip()}
            universe = replace(
                universe, companies=tuple(c for c in universe.companies if c.ticker in wanted)
            )
            log.warning(
                "scoring %d of the universe; a partial score is not a publishable ranking",
                len(universe.companies),
            )
        raw_index = run_normalize(factor, layout, universe, args.config_dir)
        scores = run_score(factor, universe, layout, args.config_dir)
        n = len(universe.companies)
        print(f"{factor.name}: normalized -> {raw_index}, scored {n} -> {scores}")
        return 0

    if args.command == "validate":
        validation = run_validation(factor, layout, as_of=date.fromisoformat(args.as_of))
        print(
            f"{factor.name}: {'ok' if validation.ok else 'FAILED'} "
            f"({len(validation.errors)} error(s), {len(validation.warnings)} warning(s))"
        )
        for finding in (*validation.errors, *validation.warnings):
            print(f"  [{finding.severity}] {finding.check} {finding.subject}: {finding.message}")
        # Exit 3 is "the data is not fit to publish", distinct from a crash.
        return 0 if validation.ok else 3

    if args.command == "publish":
        try:
            paths = run_publish(
                factor, layout, date.fromisoformat(args.as_of), validate=not args.skip_validation
            )
        except ValidationFailed as exc:
            # Exit 3, distinct from a crash: the scheduled job can open an issue on this
            # and know the previous index is still the published one (§8).
            print(f"{factor.name}: {exc}", file=sys.stderr)
            print("publication refused; the previous snapshot is untouched", file=sys.stderr)
            return 3
        print(f"{factor.name}: " + ", ".join(str(p) for p in paths))
        return 0

    if args.command == "backtest":
        report = run_backtest(factor, layout)
        if not report.can_backtest:
            print(
                f"{factor.name}: {len(report.snapshots)} snapshot(s); "
                "need >=2 dated snapshots before predictions can be scored (DVI-016)"
            )
            return 0
        first, last = report.snapshots[0], report.snapshots[-1]
        print(f"{factor.name}: {len(report.snapshots)} snapshots {first}..{last}")
        for window in report.result.windows if report.result else ():
            spread = "n/a" if window.spread is None else f"{window.spread:+.2%}"
            print(f"  {window.start} -> {window.end}: low_V minus high_V = {spread}")
            for cohort in window.cohorts:
                mean = "n/a" if cohort.mean_return is None else f"{cohort.mean_return:+.2%}"
                print(
                    f"    {cohort.cohort:>6}: n={cohort.names} measured={cohort.measured} "
                    f"mean={mean}"
                )
            confirmed = sum(1 for h in window.holdings if h.observable_status == "confirmed")
            contradicted = sum(1 for h in window.holdings if h.observable_status == "contradicted")
            print(
                f"    observables: {confirmed} confirmed, {contradicted} contradicted, "
                f"{len(window.holdings) - confirmed - contradicted} unmeasured"
            )
        if report.result:
            print(f"  caveat: {report.result.caveat}")
        return 0

    raise AssertionError(f"unhandled command {args.command}")  # pragma: no cover


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
