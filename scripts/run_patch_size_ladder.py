"""Finite Suite-3 patch-size ladder on the winner model (serial, one worker).

Rungs (dose only; same model/resources):
  R1 small  = telemetry (1 file)
  R2 medium = pagination (1 dense file)
  R3 large  = export (2 coupled files)

Optional R4: after R3, if export needs_supervisor, record that a split/queue
is the recommended enterprise pattern (does not auto-rewrite).

Grades each needs_review draft after source inspection of allowed files only.
Never auto-accepts without grade; never counts supervisor rewrites as model wins.
"""
import argparse
import json
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from local_worker_bench.pause import require_benchmark_enabled
from local_worker_bench.project_bench import TASKS, digest_files
from local_worker_bench.paging import default_threads

LADDER = (
    ('R1_small', 'telemetry'),
    ('R2_medium', 'pagination'),
    ('R3_large', 'export'),
)
BACKEND = ROOT / 'results' / 'layer-stream-backend' / 'build' / 'bin' / 'Release' / 'llama-server.exe'


def run(cmd, cwd=ROOT, timeout=None):
    print('+', ' '.join(str(c) for c in cmd), flush=True)
    return subprocess.run(cmd, cwd=cwd, check=False, timeout=timeout)


def grade_trial(task, trial_dir):
    cand = trial_dir / 'candidate'
    if not cand.is_dir():
        return None
    files = {name: (cand / name).read_text(encoding='utf-8') for name in TASKS[task]['files']}
    if set(files) != set(TASKS[task]['files']):
        return {'error': 'file set mismatch'}
    sha = digest_files(files)
    camp = json.loads((trial_dir.parent / 'campaign.json').read_text(encoding='utf-8'))
    key = f'{task}--{trial_dir.name.split("--", 1)[-1]}' if '--' in trial_dir.name else trial_dir.name
    # trial folder is task--model
    rec = camp['trials'].get(trial_dir.name, {})
    if rec.get('source_sha256') and rec['source_sha256'] != sha:
        return {'error': 'hash mismatch', 'sha': sha, 'expected': rec.get('source_sha256')}
    grade_path = trial_dir / 'grade.json'
    if grade_path.exists():
        grade_path.unlink()
    proc = run([
        sys.executable, str(ROOT / 'scripts' / 'check_project_patch.py'),
        '--task', task, '--folder', str(cand),
        '--reviewed-sha256', sha, '--output', str(grade_path),
    ], timeout=60)
    if not grade_path.exists():
        return {'error': 'grade missing', 'returncode': proc.returncode}
    grade = json.loads(grade_path.read_text(encoding='utf-8'))
    ok = grade.get('passed') == grade.get('total') and grade.get('total', 0) > 0
    review = {
        'source_sha256': sha,
        'decision': 'accept' if ok else 'needs_supervisor',
        'reason': f'Ladder grade {grade["passed"]}/{grade["total"]} after source review.',
        'passed': grade['passed'],
        'total': grade['total'],
        'failures': [f['case'] for f in grade.get('failures', [])],
        'seconds': rec.get('seconds'),
    }
    (trial_dir / 'review.json').write_text(json.dumps(review, indent=2) + '\n', encoding='utf-8')
    return review


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--output', type=Path, required=True)
    p.add_argument('--model', default='qwen38-standard-q4')
    p.add_argument('--port', type=int, default=11444)
    p.add_argument('--hours', type=float, default=16)
    p.add_argument('--timeout', type=int, default=7200)
    args = p.parse_args()
    require_benchmark_enabled(ROOT)
    if not BACKEND.is_file():
        raise SystemExit('Missing llama-server backend at ' + str(BACKEND))
    if args.output.exists():
        raise SystemExit('Output exists; choose a new folder')
    args.output.mkdir(parents=True)
    setup = args.output / 'setup'
    matrix = args.output / 'matrix'
    summary_path = args.output / 'ladder-summary.json'

    meta = {
        'model': args.model,
        'ladder': [dict(rung=r, task=t) for r, t in LADDER],
        'started_epoch': time.time(),
        'note': 'Serial patch-size ladder; one worker; Suite-3 grades.',
        'thread_selection': default_threads(),
    }
    (args.output / 'ladder.json').write_text(json.dumps(meta, indent=2) + '\n', encoding='utf-8')

    prep = run([
        sys.executable, str(ROOT / 'scripts' / 'prepare_project_bench.py'),
        '--backend', str(BACKEND), '--output', str(setup),
        '--models', args.model, '--timeout', str(args.timeout), '--max-tokens', '2048',
    ])
    if prep.returncode:
        raise SystemExit('prepare failed')

    tasks = [t for _, t in LADDER]
    camp = run([
        sys.executable, str(ROOT / 'scripts' / 'run_project_bench.py'),
        '--config', str(setup / 'api-config.json'),
        '--output', str(matrix),
        '--models', args.model,
        '--tasks', *tasks,
        '--timeout', str(args.timeout),
        '--max-tokens', '2048',
        '--memory-fraction', '0.66',
        '--hours', str(args.hours),
        '--port', str(args.port),
    ])
    # Grade whatever completed even if campaign returned non-zero
    campaign = json.loads((matrix / 'campaign.json').read_text(encoding='utf-8')) if (matrix / 'campaign.json').exists() else {'trials': {}}
    rungs = []
    for rung, task in LADDER:
        key = f'{task}--{args.model}'
        trial = matrix / key
        rec = campaign.get('trials', {}).get(key, {})
        review = None
        if rec.get('state') == 'needs_review' and trial.is_dir():
            review = grade_trial(task, trial)
        entry = {
            'rung': rung,
            'task': task,
            'state': rec.get('state'),
            'seconds': rec.get('seconds'),
            'error': rec.get('error'),
            'review': review,
        }
        rungs.append(entry)
        print(json.dumps(entry), flush=True)

    accepts = sum(1 for r in rungs if (r.get('review') or {}).get('decision') == 'accept')
    summary = {
        'model': args.model,
        'campaign_returncode': camp.returncode,
        'finished_epoch': time.time(),
        'rungs': rungs,
        'accepted_rungs': accepts,
        'open_fdd_readiness': {
            'small_doses_work': any(r['rung'] == 'R1_small' and (r.get('review') or {}).get('decision') == 'accept' for r in rungs),
            'medium_needs_watch': next((r for r in rungs if r['rung'] == 'R2_medium'), None),
            'large_needs_split_or_queue': next((r for r in rungs if r['rung'] == 'R3_large'), None),
            'recommendation': (
                'Enterprise should enqueue serial micro-doses; local drain is one worker. '
                'Prefer R1-sized packets; split R3-style multi-file work before drafting.'
            ),
        },
    }
    summary_path.write_text(json.dumps(summary, indent=2) + '\n', encoding='utf-8')
    print(json.dumps(summary, indent=2), flush=True)
    return 0 if accepts >= 1 else 1


if __name__ == '__main__':
    raise SystemExit(main())
