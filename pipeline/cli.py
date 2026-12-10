"""Commands for running things by hand, from inside the worker container:

  docker compose exec worker python -m pipeline.cli sources
  docker compose exec worker python -m pipeline.cli run clickwell
  docker compose exec worker python -m pipeline.cli reprocess referra
  docker compose exec worker python -m pipeline.cli reprocess all
  docker compose exec worker python -m pipeline.cli preview-rules /tmp/new-rules

preview-rules shows what a changed set of rules files would do to the
numbers already collected, before the change goes live. Nothing is saved.
"""

import argparse
import logging
import sys

from pipeline.db import get_engine, get_session_factory, init_db
from pipeline.ingest import reprocess_source
from pipeline.scheduler import load_current_rules, run_once
from pipeline.settings import schedule_text
from pipeline.sources import SOURCES

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)

BY_NAME = {s.name: s for s in SOURCES}


def main(argv=None):
    parser = argparse.ArgumentParser(prog="pipeline.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("sources", help="list sources and their schedules")
    run = sub.add_parser("run", help="collect from one source right now")
    run.add_argument("source", choices=sorted(BY_NAME))
    again = sub.add_parser("reprocess",
                           help="re-apply current rules to stored raw reports")
    again.add_argument("source", choices=sorted(BY_NAME) + ["all"])
    preview = sub.add_parser("preview-rules",
                             help="show what a folder of edited rules would change; saves nothing")
    preview.add_argument("rules_dir", help="folder holding the edited rules files")
    preview.add_argument("--examples", type=int, default=5, help="examples per brand")
    args = parser.parse_args(argv)

    if args.command == "sources":
        for s in SOURCES:
            print(f"{s.name:12} {schedule_text(s.name).lower()}")
        return 0

    engine = get_engine()
    init_db(engine)
    sessions = get_session_factory(engine)

    if args.command == "run":
        run_once(sessions, BY_NAME[args.source])
        return 0

    if args.command == "preview-rules":
        return preview_rules(sessions, args.rules_dir, args.examples)

    rules, fx = load_current_rules()
    targets = SOURCES if args.source == "all" else [BY_NAME[args.source]]
    for s in targets:
        reprocess_source(sessions, s.name, s.parse, rules, fx,
                         replaces_report_dates=s.replaces_report_dates)
    return 0


def preview_rules(sessions, rules_dir: str, examples: int = 5) -> int:
    """Re-apply the rules in `rules_dir` to everything collected, in a
    transaction that is rolled back, and print what would change."""
    from collections import defaultdict

    from pipeline.engine import load_rules
    from pipeline.engine.rules import load_fx
    try:
        rules, fx = load_rules(rules_dir), load_fx(rules_dir)
    except Exception as exc:  # the same check the worker makes before applying rules
        print(f"These rules can't be used, so nothing would change: {exc}")
        return 1
    changes = []
    for s in SOURCES:
        reprocess_source(sessions, s.name, s.parse, rules, fx,
                         replaces_report_dates=s.replaces_report_dates, preview=changes)
    if not changes:
        print("No conversion would change.")
        return 0
    by_brand = defaultdict(list)
    for c in changes:
        by_brand[c["brand"]].append(c)
    total = sum(c["after_usd"] - c["before_usd"] for c in changes)
    print(f"{len(changes)} conversion(s) would change, revenue {total:+,.2f} USD in all.\n")
    for brand, items in sorted(by_brand.items()):
        delta = sum(c["after_usd"] - c["before_usd"] for c in items)
        print(f"{brand}: {len(items)} change(s), revenue {delta:+,.2f} USD")
        for c in items[:examples]:
            before = f"{c['before_type']} {c['before_usd']:.2f}" if c["before_type"] else "new"
            print(f"  {c['conversion']}: {before} -> {c['after_type']} "
                  f"{c['after_usd']:.2f}  ({c['rule']})")
        if len(items) > examples:
            print(f"  ... and {len(items) - examples} more")
    print("\nNothing was saved. To apply: copy the files into rules/; "
          "the worker recalculates within a minute.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
