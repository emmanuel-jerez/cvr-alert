"""Monitor acceptance scenarios and operator commands."""
import argparse
from datetime import date
from typing import Literal
from .dryrun import NAMES, main
from . import backfill

class Options(argparse.Namespace):
    # Subparsers copy their own fields into the instance; these defaults stay on the class.
    command: Literal['dry-run', 'backfill-history'] = 'dry-run'
    all: bool = False
    scenario: str | None = None
    expect_revision: str = ''
    dry_run: bool = False
    limit: int | None = None
    horizon_days: int = 7
    start_date: date = date(2026, 9, 16)
    pause: int | float = 5
    retries: int = 1
    max_queries_per_hour: int = 300
    backoff: int | float = 120
    max_consecutive_failures: int = 3


parser=argparse.ArgumentParser(description=__doc__)
commands=parser.add_subparsers(dest='command',required=True)
dry=commands.add_parser('dry-run')
select=dry.add_mutually_exclusive_group(required=True)
_ = select.add_argument('--all',action='store_true')
_ = select.add_argument('--scenario',choices=NAMES)
backfill.add_parser(commands)
args=parser.parse_args(namespace=Options())
raise SystemExit(backfill.main(args) if args.command=='backfill-history'
                 else main(NAMES if args.scenario is None else [args.scenario]))
