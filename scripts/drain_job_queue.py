"""Drain queued JobStore packets one at a time through the local worker API.

Enterprise / multi-subagent clients may enqueue many jobs. This host still runs
exactly one inference worker: park in SQLite, then drain FIFO. Never auto-accepts,
never replays drafting jobs, never executes candidate code.

Optional pre-claim gate: with --min-free-gib the drain waits (without claiming a
job) until the host has that much available RAM, so a busy desktop delays work
instead of burning a queued job on a guard refusal.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
import time
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.delegation import JobStore, render_packet
from local_worker_bench.memory import GIB, available_memory
from local_worker_bench.pause import require_benchmark_enabled
from local_worker_bench.runner import ask


def write_summary(folder, job, record):
    """Small supervisor-facing summary next to the receipts (no candidate execution)."""
    receipt = record.get('receipt', {})
    candidate = folder / 'candidate.py'
    text = candidate.read_text(encoding='utf-8') if candidate.exists() else ''
    usage = (receipt.get('resource_receipt') or {})
    summary = {
        'id': job['id'],
        'ref': job['packet'].get('ref'),
        'repair_of': job['packet'].get('repair_of'),
        'state': record['state'],
        'seconds': receipt.get('seconds'),
        'candidate_lines': len(text.splitlines()) if text else 0,
        'candidate_sha256': receipt.get('candidate_sha256'),
        'needs_context': receipt.get('needs_context'),
        'error': receipt.get('error'),
        'allowed_files': job['packet'].get('allowed_files'),
        'resource_receipt_keys': sorted(usage) if isinstance(usage, dict) else None,
    }
    (folder / 'summary.json').write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    return summary


def drain_one(store, job_id, args, work):
    job = store.claim(job_id)
    folder = work / job_id
    folder.mkdir(parents=True, exist_ok=False)
    prompt = render_packet(job['packet'])
    prompt_path = folder / 'prompt.txt'
    prompt_path.write_text(prompt, encoding='utf-8')
    candidate_path = folder / 'candidate.json'
    started = time.time()
    try:
        result = ask(SimpleNamespace(
            endpoint=args.endpoint, model=args.model, tier=None, allow_lan=False,
            prompt_file=prompt_path, output=candidate_path, threads=args.threads,
            context=args.context, max_tokens=args.max_tokens, timeout=args.timeout,
            thinking='off', response_format='json'))
        candidate = json.loads(candidate_path.read_text(encoding='utf-8'))
        source = candidate.get('answer', {}).get('source')
        missing = candidate.get('answer', {}).get('needs_context')
        if result:
            raise ValueError('Incomplete response; inspect candidate receipt')
        if isinstance(missing, str) and missing.strip():
            store.finish(job_id, {
                'needs_context': missing,
                'resource_receipt': candidate.get('resource_receipt'),
                'seconds': candidate.get('seconds'),
            }, 'needs_context')
        else:
            if not isinstance(source, str):
                raise ValueError('No complete source candidate')
            raw = source.encode()
            (folder / 'candidate.py').write_bytes(raw)
            store.finish(job_id, {
                'candidate_sha256': hashlib.sha256(raw).hexdigest(),
                'resource_receipt': candidate.get('resource_receipt'),
                'seconds': candidate['seconds'],
            })
    except BaseException as error:
        if store.get(job_id)['state'] == 'drafting':
            store.finish(job_id, {'error': str(error), 'seconds': round(time.time() - started, 1)}, 'failed')
        record = store.get(job_id)
        write_summary(folder, job, record)
        if args.keep_going and isinstance(error, Exception):
            return record
        raise
    record = store.get(job_id)
    write_summary(folder, job, record)
    return record


def wait_for_ram(args, log=print, sleep=time.sleep, now=time.time, available=available_memory):
    """Block before claiming until available RAM >= --min-free-gib. Returns False on STOP or timeout."""
    if not args.min_free_gib:
        return True
    deadline = now() + args.max_wait_hours * 3600
    announced = False
    while True:
        if args.stop_file and args.stop_file.exists():
            return False
        free = available()['available_bytes'] / GIB
        if free >= args.min_free_gib:
            return True
        if now() >= deadline:
            log(json.dumps({'waited_out': True, 'free_gib': round(free, 2)}), flush=True)
            return False
        if not announced:
            log(json.dumps({'waiting_for_ram': True, 'free_gib': round(free, 2),
                            'min_free_gib': args.min_free_gib}), flush=True)
            announced = True
        sleep(args.poll_seconds)


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True, help='jobs.sqlite path')
    p.add_argument('--work', type=Path, required=True, help='per-job draft folder')
    p.add_argument('--model', required=True)
    p.add_argument('--endpoint', default='http://127.0.0.1:11438')
    p.add_argument('--threads', type=int, default=4)
    p.add_argument('--context', type=int, default=4096)
    p.add_argument('--max-tokens', type=int, default=2048)
    p.add_argument('--timeout', type=int, default=7200)
    p.add_argument('--limit', type=int, default=0, help='0 = drain until empty')
    p.add_argument('--stop-file', type=Path, default=None)
    p.add_argument('--min-free-gib', type=float, default=0.0,
                   help='Wait before each claim until this much RAM is available (0 = no gate)')
    p.add_argument('--poll-seconds', type=int, default=300)
    p.add_argument('--max-wait-hours', type=float, default=24.0)
    p.add_argument('--keep-going', action='store_true',
                   help='After a failed job, continue with the next (stops after --max-failures in a row)')
    p.add_argument('--max-failures', type=int, default=2)
    args = p.parse_args(argv)
    require_benchmark_enabled(ROOT)
    if not 5 <= args.timeout <= 21600:
        raise ValueError('Timeout must be 5 through 21600 seconds')
    if not 1 <= args.threads <= 128:
        raise ValueError('threads 1..128')
    if args.min_free_gib < 0 or args.poll_seconds < 1 or args.max_wait_hours <= 0:
        raise ValueError('RAM gate settings must be positive')
    args.work.mkdir(parents=True, exist_ok=True)
    store = JobStore(args.db)
    done = []
    failures = 0
    try:
        while True:
            if args.stop_file and args.stop_file.exists():
                break
            if store.next_queued() is None:
                break
            if args.limit and len(done) >= args.limit:
                break
            if not wait_for_ram(args):
                break
            job_id = store.next_queued()
            if job_id is None:
                break
            record = drain_one(store, job_id, args, args.work)
            done.append({'id': job_id, 'state': record['state']})
            print(json.dumps({'id': job_id, 'state': record['state'],
                              'seconds': record['receipt'].get('seconds')}), flush=True)
            failures = failures + 1 if record['state'] == 'failed' else 0
            if failures >= args.max_failures:
                break
    finally:
        summary = {'drained': done, 'remaining': store.counts(), 'finished_epoch': time.time()}
        (args.work / 'drain-summary.json').write_text(
            json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        store.close()
        print(json.dumps(summary, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
