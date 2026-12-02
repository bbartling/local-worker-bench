"""Cheap per-wake status for a supervisor: queue, recent jobs, hit rate, RAM and API. No inference.

Also records a project-task disposition with --record JOB --outcome ... --note ...
(local credit requires --sha matching the reviewed candidate).
"""
import argparse
import json
from pathlib import Path
import sys
import time
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.delegation import OUTCOMES, JobStore
from local_worker_bench.memory import GIB, available_memory


def api_state(endpoint, timeout=3):
    try:
        with urllib.request.urlopen(endpoint.rstrip('/') + '/health', timeout=timeout) as reply:
            body = json.loads(reply.read().decode('utf-8'))
        return {'up': True, 'active': body.get('active')}
    except Exception as error:  # status only; never fatal
        return {'up': False, 'error': type(error).__name__}


def job_lines(store, work, limit):
    rows = []
    for item in store.list_jobs()[-limit:]:
        job = store.get(item['id'])
        receipt = job['receipt']
        summary_path = Path(work) / item['id'] / 'summary.json' if work else None
        summary = json.loads(summary_path.read_text(encoding='utf-8')) if summary_path and summary_path.exists() else {}
        rows.append({
            'id': item['id'][:8],
            'ref': job['packet'].get('ref'),
            'state': job['state'],
            'seconds': receipt.get('seconds'),
            'lines': summary.get('candidate_lines'),
            'outcome': (receipt.get('outcome') or {}).get('outcome'),
            'note': (receipt.get('error') or receipt.get('needs_context') or '')[:120] or None,
        })
    return rows


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True)
    p.add_argument('--work', type=Path, default=None)
    p.add_argument('--endpoint', default='http://127.0.0.1:11438')
    p.add_argument('--limit', type=int, default=12)
    p.add_argument('--withdraw', default=None, help='job id (full) of a queued job to withdraw (needs --note)')
    p.add_argument('--record', default=None, help='job id (full) to record an outcome for')
    p.add_argument('--outcome', choices=OUTCOMES)
    p.add_argument('--sha', default=None)
    p.add_argument('--note', default='')
    args = p.parse_args(argv)
    store = JobStore(args.db)
    try:
        if args.withdraw:
            store.withdraw(args.withdraw, args.note)
        if args.record:
            store.record_outcome(args.record, args.outcome, args.sha, args.note)
        status = {
            'at': time.strftime('%Y-%m-%d %H:%M'),
            'free_gib': round(available_memory()['available_bytes'] / GIB, 1),
            'api': api_state(args.endpoint),
            'counts': store.counts(),
            'stats': store.stats(),
            'jobs': job_lines(store, args.work, args.limit),
        }
    finally:
        store.close()
    print(json.dumps(status, indent=1))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
