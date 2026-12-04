"""Validate tracked Python ignore comments and cap their count at a Git ref.

Run from the checkout: python3 devtools/ignore_check.py --base <ref>
Only comment tokens are checked; files being checked are never imported.
"""
import argparse
from io import BytesIO
from pathlib import Path
import re
import subprocess
import sys
import tokenize


TYPE_IGNORE = re.compile(r'#\s*type:\s*ignore\b')
CHECKER_DIRECTIVE = re.compile(r'#\s*(pyright|mypy):')
PYRIGHT_IGNORE = re.compile(r'#\s*pyright:\s*ignore\b')
RULE_LIST = re.compile(r'\[\s*[A-Za-z_]\w*(?:\s*,\s*[A-Za-z_]\w*)*\s*\]')


def git(root: Path, *args: str) -> bytes:
    return subprocess.check_output(['git', '-C', str(root), *args], stderr=subprocess.PIPE)


def decode_git_paths(data: bytes) -> str:
    try:
        return data.decode('utf-8')
    except UnicodeDecodeError as error:
        raise ValueError('Git returned a non-UTF-8 repository path; cannot scan tracked Python files') from error


def inspect_comments(source: bytes, path: str) -> tuple[list[int], list[str]]:
    failures: list[str] = []
    lines: list[int] = []
    for token in tokenize.tokenize(BytesIO(source).readline):
        if token.type != tokenize.COMMENT:
            continue
        if TYPE_IGNORE.search(token.string):
            failures.append(f'{path}:{token.start[0]}: type: ignore is forbidden')
        has_ignore = False
        for directive in CHECKER_DIRECTIVE.finditer(token.string):
            match = PYRIGHT_IGNORE.match(token.string, directive.start())
            if match is None:
                failures.append(f'{path}:{token.start[0]}: {directive.group(1)} directive is forbidden; '
                                + 'only reasoned rule-specific pyright ignores are allowed')
                continue
            has_ignore = True
            rules = RULE_LIST.match(token.string, match.end())
            if rules is None:
                failures.append(f'{path}:{token.start[0]}: pyright: ignore requires a nonempty rule list')
            elif (not token.string[rules.end():rules.end() + 1].isspace()
                  or not token.string[rules.end():].strip().lstrip('#').strip()):
                failures.append(f'{path}:{token.start[0]}: pyright: ignore requires a nonempty reason after the rule list')
        if has_ignore:
            lines.append(token.start[0])
    return lines, failures


class Arguments(argparse.Namespace):
    base: str = ''


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    _ = parser.add_argument('--base', required=True, help='Commit/ref to compare directly to the working tree')
    args = parser.parse_args(argv, namespace=Arguments())
    failures: list[str] = []
    before_counts: dict[str, int] = {}
    after_counts: dict[str, int] = {}
    try:
        root = Path(decode_git_paths(git(Path.cwd(), 'rev-parse', '--show-toplevel')).strip())
        base = git(root, 'rev-parse', '--verify', args.base + '^{commit}').decode().strip()
        for path in decode_git_paths(git(root, 'ls-tree', '-r', '--name-only', '-z', base)).split('\0'):
            if path.endswith('.py'):
                lines, _ = inspect_comments(git(root, 'show', base + ':' + path), path)
                before_counts[path] = len(lines)
        for path in decode_git_paths(git(root, 'ls-files', '-z', '--', '*.py')).split('\0'):
            if not path or not (root / path).is_file():
                continue
            lines, problems = inspect_comments((root / path).read_bytes(), path)
            after_counts[path] = len(lines)
            failures.extend(problems)
    except (OSError, ValueError, subprocess.CalledProcessError, SyntaxError, tokenize.TokenError) as error:
        print(f'Cannot check ignore comments: {error}', file=sys.stderr)
        return 1
    before, after = sum(before_counts.values()), sum(after_counts.values())
    if after > before:
        for path, count in sorted(after_counts.items()):
            previous = before_counts.get(path, 0)
            if count > previous:
                failures.append(f'{path}: pyright: ignore count increased {previous} -> {count} '
                                + f'(base {args.base} -> working tree)')
    for failure in failures:
        print(failure)
    print(f'Pyright ignore comments: {before} -> {after} (base {args.base} -> working tree)')
    if after > before:
        print(f'Pyright ignore count increased against {args.base}; increases are forbidden.')
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
