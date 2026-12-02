"""Build a validated draft packet from a project checkout at a pinned revision. No inference.

Excerpts are read with `git show REV:PATH`, so the packet matches the pinned
revision even when the working tree has moved on. Each --excerpt is
PATH or PATH:START-END (1-based, inclusive).

Example:
  python scripts/make_packet.py --repo ../open-fdd --rev 634b2dc6 \
    --allowed tests/test_x.py --excerpt open_fdd/parity/policy.py:120-160 \
    --task "Write tests/test_x.py ..." --accept "..." --non-goal "..." \
    --ref open-fdd#1832/x --output packets/x.json
"""
import argparse
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.delegation import validate_packet

DEFAULT_NON_GOALS = [
    'No edits outside the allowed files, no new dependencies, no network or file I/O beyond what the task names.',
    'Do not claim that tests ran.',
]


def excerpt(repo, rev, spec):
    path, _, span = spec.partition(':')
    text = subprocess.run(['git', '-C', str(repo), 'show', f'{rev}:{path}'], capture_output=True,
                          text=True, encoding='utf-8', check=True).stdout
    lines = text.splitlines()
    if span:
        start, _, end = span.partition('-')
        start, end = int(start), int(end or start)
        if not 1 <= start <= end <= len(lines):
            raise ValueError(f'{spec}: range outside 1..{len(lines)}')
        lines = lines[start - 1:end]
        header = f'# {path} lines {start}-{end} at {rev}'
    else:
        header = f'# {path} at {rev}'
    return header + '\n' + '\n'.join(lines) + '\n'


def build(args):
    rev = subprocess.run(['git', '-C', str(args.repo), 'rev-parse', args.rev], capture_output=True,
                         text=True, check=True).stdout.strip()
    packet = {
        'task': args.task,
        'base_revision': rev,
        'allowed_files': args.allowed,
        'excerpt': ''.join(excerpt(args.repo, rev, spec) for spec in args.excerpt),
        'acceptance': args.accept,
        'non_goals': (args.non_goal or []) + DEFAULT_NON_GOALS,
    }
    if args.ref:
        packet['ref'] = args.ref
    if args.repair_of:
        packet['repair_of'] = args.repair_of
    return validate_packet(packet)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--repo', type=Path, required=True)
    p.add_argument('--rev', required=True)
    p.add_argument('--allowed', nargs='+', required=True)
    p.add_argument('--excerpt', action='append', required=True)
    p.add_argument('--task', required=True)
    p.add_argument('--accept', action='append', required=True)
    p.add_argument('--non-goal', action='append')
    p.add_argument('--ref')
    p.add_argument('--repair-of')
    p.add_argument('--output', type=Path, required=True)
    args = p.parse_args(argv)
    packet = build(args)
    if args.output.exists():
        raise SystemExit(f'{args.output} exists; keep earlier packets')
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(packet, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    print(json.dumps({'output': str(args.output), 'chars': len(json.dumps(packet)), 'rev': packet['base_revision'][:10]}))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
