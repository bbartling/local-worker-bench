import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest

from local_worker_bench.delegation import JobStore
from local_worker_bench.memory import GIB

ROOT = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / 'scripts' / f'{name}.py')
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def packet(**extra):
    return dict(task='One function', base_revision='abc', allowed_files=['x.py'], excerpt='def x(): pass',
                acceptance=['Returns a bool'], non_goals=['No I/O'], **extra)


class OutcomeTests(unittest.TestCase):
    def drafted(self, store, source=b'x = 1\n'):
        job = store.submit(packet(ref='demo#1'))
        store.claim(job)
        sha = hashlib.sha256(source).hexdigest()
        store.finish(job, {'candidate_sha256': sha, 'seconds': 5})
        return job, sha

    def test_local_credit_needs_matching_sha_and_note(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / 'jobs.sqlite')
            job, sha = self.drafted(store)
            with self.assertRaises(ValueError):
                store.record_outcome(job, 'local_accept', 'bad', 'ok')
            with self.assertRaises(ValueError):
                store.record_outcome(job, 'local_accept', sha, '')
            with self.assertRaises(ValueError):
                store.record_outcome(job, 'merged', sha, 'ok')
            store.record_outcome(job, 'local_accept', sha, 'tests pass')
            self.assertEqual(store.get(job)['state'], 'accepted')
            with self.assertRaises(ValueError):
                store.record_outcome(job, 'rejected', None, 'again')
            store.close()

    def test_rewrite_is_not_local_success(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / 'jobs.sqlite')
            first, sha = self.drafted(store)
            second, _ = self.drafted(store)
            store.record_outcome(first, 'local_accept', sha, 'ok')
            store.record_outcome(second, 'supervisor_rewrite', None, 'took over')
            stats = store.stats()
            self.assertEqual(stats['decided'], 2)
            self.assertEqual(stats['local_accepted'], 1)
            self.assertEqual(stats['local_hit_rate'], 0.5)
            self.assertEqual(store.get(second)['state'], 'closed')
            store.close()

    def test_failed_job_cannot_get_local_credit(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / 'jobs.sqlite')
            job = store.submit(packet())
            store.claim(job)
            store.finish(job, {'error': 'timeout'}, 'failed')
            with self.assertRaises(ValueError):
                store.record_outcome(job, 'local_accept', None, 'no')
            store.record_outcome(job, 'abandoned', None, 'timed out')
            self.assertEqual(store.stats()['local_hit_rate'], 0.0)
            store.close()


class WithdrawTests(unittest.TestCase):
    def test_only_queued_jobs_withdraw_and_drain_skips_them(self):
        with tempfile.TemporaryDirectory() as directory:
            store = JobStore(Path(directory) / 'jobs.sqlite')
            first = store.submit(packet())
            second = store.submit(packet())
            with self.assertRaises(ValueError):
                store.withdraw(first, '')
            store.withdraw(first, 'reassigned')
            self.assertEqual(store.get(first)['state'], 'withdrawn')
            self.assertEqual(store.next_queued(), second)
            store.claim(second)
            with self.assertRaises(ValueError):
                store.withdraw(second, 'too late')
            store.finish(second, {'error': 'x'}, 'failed')
            store.close()


class DrainGateTests(unittest.TestCase):
    def args(self, **kw):
        base = dict(min_free_gib=8.0, poll_seconds=60, max_wait_hours=1.0, stop_file=None)
        base.update(kw)
        return SimpleNamespace(**base)

    def test_gate_waits_without_claiming_then_admits(self):
        drain = load('drain_job_queue')
        frees = iter([2, 3, 9])
        sleeps = []
        ok = drain.wait_for_ram(self.args(), log=lambda *a, **k: None, sleep=sleeps.append,
                                now=lambda: 0.0, available=lambda: {'available_bytes': next(frees) * GIB})
        self.assertTrue(ok)
        self.assertEqual(sleeps, [60, 60])

    def test_gate_times_out_and_honours_stop(self):
        drain = load('drain_job_queue')
        clock = iter([0.0, 0.0, 4000.0])
        ok = drain.wait_for_ram(self.args(), log=lambda *a, **k: None, sleep=lambda s: None,
                                now=lambda: next(clock), available=lambda: {'available_bytes': GIB})
        self.assertFalse(ok)
        with tempfile.TemporaryDirectory() as directory:
            stop = Path(directory) / 'STOP'
            stop.write_text('x')
            self.assertFalse(drain.wait_for_ram(self.args(stop_file=stop), available=lambda: {'available_bytes': 0}))

    def test_gate_off_by_default(self):
        drain = load('drain_job_queue')
        self.assertTrue(drain.wait_for_ram(self.args(min_free_gib=0.0), available=lambda: 1 / 0))


class MakePacketTests(unittest.TestCase):
    def test_excerpt_pins_revision_and_range(self):
        make = load('make_packet')
        with tempfile.TemporaryDirectory() as directory:
            repo = Path(directory)
            run = lambda *a: subprocess.run(['git', '-C', str(repo), *a], check=True, capture_output=True)
            run('init', '-q')
            (repo / 'm.py').write_text('a = 1\nb = 2\nc = 3\n', encoding='utf-8')
            run('add', 'm.py')
            run('-c', 'user.name=t', '-c', 'user.email=t@example.invalid', 'commit', '-qm', 'one')
            (repo / 'm.py').write_text('changed\n', encoding='utf-8')
            out = repo / 'p.json'
            make.main(['--repo', str(repo), '--rev', 'HEAD', '--allowed', 'm.py', '--excerpt', 'm.py:2-3',
                       '--task', 'Edit b', '--accept', 'b is 4', '--ref', 'demo#2', '--output', str(out)])
            data = json.loads(out.read_text(encoding='utf-8'))
            self.assertIn('b = 2\nc = 3', data['excerpt'])
            self.assertNotIn('a = 1', data['excerpt'])
            self.assertEqual(len(data['base_revision']), 40)
            self.assertEqual(data['ref'], 'demo#2')
            with self.assertRaises(SystemExit):
                make.main(['--repo', str(repo), '--rev', 'HEAD', '--allowed', 'm.py', '--excerpt', 'm.py',
                           '--task', 'x', '--accept', 'y', '--output', str(out)])
            with self.assertRaises(ValueError):
                make.build(SimpleNamespace(repo=repo, rev='HEAD', allowed=['m.py'], excerpt=['m.py:2-9'],
                                           task='x', accept=['y'], non_goal=None, ref=None, repair_of=None))


if __name__ == '__main__':
    unittest.main()
