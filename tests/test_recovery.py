"""Regresi checkpoint dan keputusan watchdog tanpa Docker."""
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
import uuid


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'images/compute'))
from checkpoint import Checkpoints


def load(name, relative):
    spec = importlib.util.spec_from_file_location(name, ROOT / relative)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


watchdog = load('watchdog', 'scripts/head-recovery.py')
cluster_test = load('cluster_test', 'tests/recovery_cluster.py')
cli = load('hpc', 'scripts/hpc.py')


def uid():
    return str(uuid.uuid4())


class RecoveryTests(unittest.TestCase):
    def test_manifest_has_stable_job_uid_and_explicit_opt_out(self):
        job = cli.manifest('lab', 1000, 10, cli.settings(), 'sum-squares', 0)
        container = job['spec']['template']['spec']['containers'][0]
        self.assertEqual(container['args'][-4:], ['--workload', 'sum-squares', '--checkpoint-interval', '0'])
        self.assertIn({'name': 'JOB_UID', 'valueFrom': {'fieldRef':
            {'fieldPath': "metadata.labels['batch.kubernetes.io/controller-uid']"}}}, container['env'])

    def test_failed_publish_and_corrupt_slot_fall_back_without_cross_job_state(self):
        with tempfile.TemporaryDirectory() as tmp:
            root, job, spec = Path(tmp), uid(), {'workload': 'prime'}
            old = Checkpoints(root, job, uid(), spec)
            reader = Checkpoints(root, job, uid(), spec)
            old.save(10, {'value': 10})
            old.save(20, {'value': 20})
            with patch.object(Path, 'replace', side_effect=OSError('injected before rename')):
                with self.assertRaises(OSError):
                    old.save(30, {'value': 30})
            (old.folder / '.partial-crash').write_text('{"not":"committed"}')
            valid = lambda units, state: units == state['value']
            self.assertEqual(reader.latest(valid)['units'], 20)
            damaged = old.folder / 'slot-1.json'
            damaged.write_text(damaged.read_text().replace('"units":20', '"units":25'))
            reader.save(9, {'value': 9})
            self.assertEqual(reader.latest(valid)['units'], 10)
            self.assertIsNone(Checkpoints(root, uid(), uid(), spec).latest(valid))
            self.assertIsNone(Checkpoints(root, job, uid(), {'workload': 'other'}).latest(valid))

    def test_repeated_process_death_both_workloads_match_baseline(self):
        for workload, value in (('prime', 2262), ('sum-squares', 2666866670000)):
            with self.subTest(workload=workload), tempfile.TemporaryDirectory() as tmp:
                shared = Path(tmp)
                job_uid = uid()

                def launch(pod_uid, job='job', interval=1):
                    env = dict(os.environ, OUTPUT_ROOT=str(shared/'output'), JOB_NAME=job,
                               JOB_UID=job_uid, POD_UID=pod_uid)
                    return subprocess.Popen([sys.executable, str(ROOT / 'images/compute/worker.py'),
                        '--limit', '20000', '--seconds', '4', '--checkpoint-interval', str(interval),
                        '--workload', workload], env=env, stdout=subprocess.DEVNULL)

                last = None
                last_units = 0
                for _ in range(2):
                    pod = uid()
                    with launch(pod) as proc:
                        try:
                            events = shared / 'output' / 'job' / pod / 'events.jsonl'
                            rows = cluster_test.poll(
                                lambda: [row for row in cluster_test.read_lines(events)
                                         if row['event'] == 'checkpoint'],
                                'checkpoint', timeout=5, interval=0.05)
                            resumed = next(row for row in cluster_test.read_lines(events)
                                           if row['event'] == 'resumed')
                            self.assertEqual(resumed['resumed_from'], last)
                            self.assertGreaterEqual(resumed['resumed_units'], last_units)
                            last, last_units = pod, rows[-1]['units']
                        finally:
                            if proc.poll() is None:
                                proc.kill()
                            proc.wait(timeout=5)
                pod, fresh = uid(), uid()
                with launch(pod) as proc, launch(fresh, job='baseline', interval=0) as baseline:
                    self.assertEqual(proc.wait(timeout=12), 0)
                    self.assertEqual(baseline.wait(timeout=12), 0)
                recovered_result = json.loads((shared / 'output' / 'job' / pod / 'result.json').read_text())
                baseline_result = json.loads((shared / 'output' / 'baseline' / fresh / 'result.json').read_text())
                self.assertTrue(recovered_result['verified'] and baseline_result['verified'])
                self.assertEqual(recovered_result['resumed_from'], last)
                self.assertGreaterEqual(recovered_result['resumed_units'], last_units)
                self.assertEqual(recovered_result['value'], baseline_result['value'])
                self.assertEqual(recovered_result['value'], value)

    def test_watchdog_recovers_same_head_and_waits_for_service_threshold(self):
        actions, reports = [], []
        clock = 0
        samples = {0: (['container'], 'boot1'), 5: (['control-plane'], 'boot2'),
                   10: ([], 'boot2'), 15: (['ssh'], 'boot2'), 90: ([], 'boot2'),
                   95: (['container'], 'boot2'), 100: ([], 'boot3')}

        class FakeHead:
            def poll(self):
                return samples[max(moment for moment in samples if moment <= clock)]

            def recover(self, target):
                actions.append((clock, target))

        def advance(delay):
            nonlocal clock
            clock += delay
            if clock > 100:
                raise StopIteration

        with self.assertRaises(StopIteration):
            watchdog.watch(FakeHead(), lambda event, **fields: reports.append((event, fields)),
                           sleep=advance, clock=lambda: clock)
        self.assertEqual(actions, [(0, 'container'), (80, 'ssh'), (95, 'container')])
        self.assertEqual(sum(event == 'healthy' for event, _ in reports), 3)

    def test_head_recovery_commands_preserve_identity(self):
        head = watchdog.Head(dict(cluster='lab', container='existing-id'))
        with patch.object(watchdog, 'run') as run:
            head.recover('container')
            run.assert_called_once_with('docker', 'start', 'existing-id', timeout=30)
            run.reset_mock()
            head.recover('control-plane')
            run.assert_called_once_with('docker', 'restart', '--time', '10', 'existing-id', timeout=45)

    def test_head_install_pins_the_existing_pv_address_before_start(self):
        original = dict(Id='existing-id', Config={'Labels': {'io.x-k8s.kind.role': 'control-plane',
            'io.x-k8s.kind.cluster': 'lab'}}, State={'Running': True},
            NetworkSettings={'Networks': {'kind': {'IPAddress': '172.18.0.2', 'Aliases': ['head-alias']}}})
        stopped = {**original, 'State': {'Running': False}}
        calls = []

        def docker(*args, **kwargs):
            calls.append(args)
            return '[{"Driver":"bridge"}]' if args[:3] == ('docker', 'network', 'inspect') else ''

        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'head-lab.json'
            with patch.dict(os.environ, {'SSH_PORT': '2222'}), \
                    patch.object(watchdog, 'inspect', side_effect=[original, stopped]), \
                    patch.object(watchdog, 'kube', return_value='172.18.0.2'), \
                    patch.object(watchdog, 'run', side_effect=docker):
                watchdog.prepare(path, 'lab')
            self.assertEqual(calls, [
                ('docker', 'network', 'inspect', 'kind'),
                ('docker', 'stop', '--time', '10', 'existing-id'),
                ('docker', 'network', 'disconnect', 'kind', 'existing-id'),
                ('docker', 'network', 'connect', '--ip', '172.18.0.2', '--alias', 'head-alias', 'kind', 'existing-id'),
                ('docker', 'start', 'existing-id'),
            ])
            self.assertEqual(json.loads(path.read_text())['container'], 'existing-id')

    def test_recovery_metrics_use_resume_timestamp_and_observed_progress(self):
        result = cluster_test.replacement_metrics('2026-12-02T10:00:00+00:00', {'uid': 'old'},
            dict(time='2026-12-02T10:00:04+00:00', pod_uid='new', node='worker2', resumed_from='old',
                 resumed_units=40, resumed_compute_seconds=2.5),
            {'units': 40}, {'units': 50, 'compute_seconds': 3})
        self.assertEqual(result['recovery_seconds'], 4)
        self.assertEqual(result['lost_units_observed_lower_bound'], 10)
        self.assertEqual(result['lost_compute_seconds_observed_lower_bound'], 0.5)
        self.assertTrue(result['resumed_from_checkpoint'])


if __name__ == '__main__':
    unittest.main()
