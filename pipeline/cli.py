"""Commands for running things by hand, from inside the worker container:

  docker compose exec worker python -m pipeline.cli sources
  docker compose exec worker python -m pipeline.cli run clickwell
  docker compose exec worker python -m pipeline.cli reprocess referra
  docker compose exec worker python -m pipeline.cli reprocess all
"""

import argparse
import logging
import sys

from pipeline.db import get_engine, get_session_factory, init_db
from pipeline.ingest import reprocess_source
from pipeline.scheduler import interval_for, load_current_rules, run_once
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
    args = parser.parse_args(argv)

    if args.command == "sources":
        for s in SOURCES:
            print(f"{s.name:12} every {interval_for(s.name)} min")
        return 0

    engine = get_engine()
    init_db(engine)
    sessions = get_session_factory(engine)

    if args.command == "run":
        run_once(sessions, BY_NAME[args.source])
        return 0

    rules, fx = load_current_rules()
    targets = SOURCES if args.source == "all" else [BY_NAME[args.source]]
    for s in targets:
        reprocess_source(sessions, s.name, s.parse, rules, fx,
                         replaces_report_dates=s.replaces_report_dates)
    return 0


if __name__ == "__main__":
    sys.exit(main())
