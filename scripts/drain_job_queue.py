"""Drain queued JobStore packets one at a time through the local worker API.

Enterprise / multi-subagent clients may enqueue many jobs. This host still runs
exactly one inference worker: park in SQLite, then drain FIFO. Never auto-accepts,
never replays drafting jobs, never executes candidate code.
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.delegation import JobStore, render_packet
from local_worker_bench.pause import require_benchmark_enabled
from local_worker_bench.runner import ask


def drain_one(store, job_id, args, work):
    job = store.claim(job_id)
    folder = work / job_id
    folder.mkdir(parents=True, exist_ok=False)
    prompt = render_packet(job['packet'])
    prompt_path = folder / 'prompt.txt'
    prompt_path.write_text(prompt, encoding='utf-8')
    candidate_path = folder / 'candidate.json'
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
            store.finish(job_id, {'error': str(error)}, 'failed')
        raise
    return store.get(job_id)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--db', type=Path, required=True, help='jobs.sqlite path')
    p.add_argument('--work', type=Path, required=True, help='per-job draft folder')
    p.add_argument('--model', required=True)
    p.add_argument('--endpoint', default='http://127.0.0.1:11438')
    p.add_argument('--threads', type=int, default=5)
    p.add_argument('--context', type=int, default=4096)
    p.add_argument('--max-tokens', type=int, default=2048)
    p.add_argument('--timeout', type=int, default=7200)
    p.add_argument('--limit', type=int, default=0, help='0 = drain until empty')
    p.add_argument('--stop-file', type=Path, default=None)
    args = p.parse_args()
    require_benchmark_enabled(ROOT)
    if not 5 <= args.timeout <= 21600:
        raise ValueError('Timeout must be 5 through 21600 seconds')
    if not 1 <= args.threads <= 128:
        raise ValueError('threads 1..128')
    args.work.mkdir(parents=True, exist_ok=True)
    store = JobStore(args.db)
    done = []
    try:
        while True:
            if args.stop_file and args.stop_file.exists():
                break
            job_id = store.next_queued()
            if job_id is None:
                break
            if args.limit and len(done) >= args.limit:
                break
            record = drain_one(store, job_id, args, args.work)
            done.append({'id': job_id, 'state': record['state']})
            print(json.dumps(record, indent=2), flush=True)
    finally:
        summary = {'drained': done, 'remaining': store.counts()}
        (args.work / 'drain-summary.json').write_text(
            json.dumps(summary, indent=2) + '\n', encoding='utf-8')
        store.close()
        print(json.dumps(summary, indent=2), flush=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
