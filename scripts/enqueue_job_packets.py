"""Enqueue one or more packet JSON files into a JobStore (no inference).

For Claude/multi-subagent orchestration: each agent writes a packet and calls
this script; a separate drain_job_queue process runs drafts serially.
"""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.delegation import JobStore


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--packets', type=Path, nargs='+', required=True)
    args = p.parse_args()
    store = JobStore(args.db)
    ids = []
    try:
        for path in args.packets:
            packet = json.loads(path.read_text(encoding='utf-8'))
            ids.append({'packet': str(path), 'id': store.submit(packet)})
        print(json.dumps({'queued': ids, 'counts': store.counts()}, indent=2))
    finally:
        store.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
