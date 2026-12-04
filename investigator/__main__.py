"""Offline run/evaluate, packet inspection and explicit opt-in live recording."""
from collections.abc import Callable, Sequence
import argparse
from monitor.decode import loads
import json
from .packet import build, cases
from .bridge import client_call


class Options(argparse.Namespace):
    # Each subparser sets its own fields on the instance; defaults stay on the class.
    command: str = ''
    case: str = ''
    transport: str = 'codex'
    tools: str | None = None
    run_log_file: str | None = None
    evaluate_case: str | None = None
    session: str = ''
    name: str = ''
    args: str = ''


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    read_cases: Callable[[], object] = cases
    for name in ('packet', 'run', 'record'):
        sub = commands.add_parser(name)
        _ = sub.add_argument('--case', required=True, choices=read_cases())  # pyright: ignore[reportArgumentType]  unchecked cases.json value; argparse.add_argument keeps its native failure
        if name == 'run':
            _ = sub.add_argument('--transport', required=True, choices=('codex', 'responses', 'scripted'))
        if name == 'record':
            _ = sub.add_argument('--run-log-file', help='Read monitor_rows from an exported production run_log JSON file')
            _ = sub.add_argument('--tools', help='Comma-separated catalogue tool names (default: all)')
    sub = commands.add_parser('evaluate')
    _ = sub.add_argument('--case', dest='evaluate_case', help='Evaluate only this case (default: all)')
    _ = sub.add_argument('--transport', default='codex', choices=('codex', 'responses', 'scripted'))
    sub = commands.add_parser('tool')
    _ = sub.add_argument('--session', required=True)
    _ = sub.add_argument('--name', required=True)
    _ = sub.add_argument('--args', required=True)
    args = parser.parse_args(argv, namespace=Options())
    if args.command == 'packet':
        print(json.dumps(build(args.case), indent=2, ensure_ascii=False))
        return 0
    if args.command == 'tool':
        print(json.dumps(client_call(args.session, args.name, loads(args.args)), ensure_ascii=False))
        return 0
    if args.command == 'record':
        from .record import record
        try:
            selected = [name.strip() for name in args.tools.split(',')] if args.tools is not None else None
            if args.run_log_file is not None:
                return record(args.case, tools=selected, run_log_file=args.run_log_file)
            return record(args.case, tools=selected)
        except ValueError as error:
            # Filter and credential validation produce safe diagnostics only.
            print(str(error))
            return 1
    from .harness import execute, evaluate
    if args.command == 'evaluate':
        try:
            return (evaluate(args.transport, case=args.evaluate_case)
                    if args.evaluate_case is not None else evaluate(args.transport))
        except ValueError as error:
            print(str(error))
            return 1
    result = execute(args.case, args.transport)
    if result['validation_problems']:
        print('FAIL: ' + '; '.join(result['validation_problems']))
        return 1
    print(result['reply'], end='')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
