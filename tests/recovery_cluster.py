"""Validasi recovery pada cluster kind lab tanpa menyentuh Job pengguna."""
import argparse
from collections import defaultdict
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import uuid


ROOT = Path(__file__).resolve().parents[1]
CLUSTER = os.environ.get('CLUSTER_NAME', 'hpc')
HEAD = CLUSTER + '-control-plane'
WORKLOADS = ('prime', 'sum-squares')
SCENARIOS = ('head-stop', 'head-crash', 'head-service', 'head-nfs', 'pod-prime', 'pod-squares',
             'worker', 'repeated', 'combined')


def command(*cmd, timeout=15, body=None):
    result = subprocess.run(cmd, check=True, capture_output=True, text=True,
                            timeout=timeout, input=body)
    return result.stdout.strip()


def k(*args, body=None):
    return command('kubectl', '--context', 'kind-' + CLUSTER, '--request-timeout=5s', *args, body=body)


def hpc(*args, timeout=15):
    return command(sys.executable, str(ROOT / 'scripts/hpc.py'), *args, timeout=timeout)


def now():
    return datetime.now(timezone.utc).isoformat()


def seconds(start, end):
    start, end = (datetime.fromisoformat(t.replace('Z', '+00:00')) for t in (start, end))
    return round((end - start).total_seconds(), 3)


def read_lines(path):
    try:
        raw = path.read_text(encoding='utf-8')
    except FileNotFoundError:
        return []
    # Process lain bisa sedang menulis baris terakhir.
    return [json.loads(line) for line in raw.splitlines(keepends=True) if line.endswith('\n')]


def require(condition, message):
    if not condition:
        raise RuntimeError(message)


def poll(predicate, description, timeout=360, interval=1):
    deadline = time.monotonic() + timeout
    last_error = None
    while time.monotonic() < deadline:
        try:
            if result := predicate():
                return result
        except (subprocess.SubprocessError, FileNotFoundError) as exc:
            last_error = exc
        time.sleep(interval)
    raise RuntimeError(f'Timeout menunggu {description}') from last_error


def replacement_metrics(failed_at, before, resumed, checkpoint, observed):
    selected = resumed['resumed_from'] == before['uid']
    case = dict(replacement_pod_uid=resumed['pod_uid'], replacement_node=resumed['node'],
                recovery_seconds=seconds(failed_at, resumed['time']),
                resumed_units=resumed['resumed_units'],
                lost_units_observed_lower_bound=max(0, observed['units'] - resumed['resumed_units']),
                lost_compute_seconds_observed_lower_bound=round(
                    max(0, observed['compute_seconds'] - resumed['resumed_compute_seconds']), 6))
    case['resumed_from_checkpoint'] = bool(selected and resumed['resumed_units'] >= checkpoint['units'] > 0)
    return case


class Campaign:
    def __init__(self, path, key):
        self.path = path
        self.path.mkdir(parents=True)
        self.shared = Path(os.environ['SHARED_DIR'])
        self.key = key
        self.jobs = []
        self.stopped = set()
        self.report = {'scenarios': [], 'baselines': {}}

    def ssh(self):
        known_hosts = self.path.resolve() / 'known_hosts'
        command('ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=4',
                '-o', f'UserKnownHostsFile="{known_hosts}"',
                '-i', str(self.key), '-p', os.environ['SSH_PORT'],
                'hpc@127.0.0.1', 'hpc status >/dev/null')

    def write(self):
        (self.path / 'metrics.json').write_text(json.dumps(self.report, indent=2) + '\n', encoding='utf-8')

    def submit(self, workload, duration, interval=3, queued=False):
        name = 'ha-' + uuid.uuid4().hex[:12]
        args = ('submit', '--name', name, '--workload', workload, '--limit', '20000',
                '--seconds', str(duration), '--checkpoint-interval', str(interval))
        self.jobs.append(name)
        if queued:
            manifest = json.loads(hpc(*args, '--dry-run'))
            resources = manifest['spec']['template']['spec']['containers'][0]['resources']
            queue = json.loads(k('get', 'clusterqueue', 'hpc-queue', '-o', 'json'))
            # Eksperimen antrean tidak mengubah quota. Maksimum request suatu worker
            # juga terlampaui, sehingga fixture tidak bisa mulai saat pemeriksaan.
            cpu = []
            for group in queue['spec']['resourceGroups']:
                for flavor in group['flavors']:
                    for resource in flavor['resources']:
                        if resource['name'] == 'cpu':
                            q = str(resource['nominalQuota'])
                            cpu.append(float(q[:-1])/1000 if q.endswith('m') else float(q))
            require(cpu, 'Kuota CPU tidak ditemukan')
            resources['requests']['cpu'] = resources['limits']['cpu'] = str(int(max(cpu)) + 1)
            k('-n', 'hpc', 'create', '-f', '-', body=json.dumps(manifest))
        else:
            hpc(*args)
        return name

    def checkpointed(self, name, skip=()):
        pods = json.loads(k('-n', 'hpc', 'get', 'pod', '-l', 'hpc.local/job='+name, '-o', 'json'))
        for pod in pods['items']:
            uid = pod['metadata']['uid']
            if uid in skip or pod['status'].get('phase') != 'Running' or pod['metadata'].get('deletionTimestamp'):
                continue
            rows = read_lines(self.shared / 'output' / name / uid / 'events.jsonl')
            saves = [row for row in rows if row['event'] == 'checkpoint']
            if saves:
                return (dict(uid=uid, pod=pod['metadata']['name'], node=pod['spec']['nodeName'],
                             container=pod['status']['containerStatuses'][0]['containerID'].split('://')[1]),
                        saves[-1])
        return None

    def resumed(self, name, before, failure):
        root = self.shared / 'output' / name
        for path in sorted(root.glob('*/events.jsonl')):
            if path.parent.name == before['uid']:
                continue
            rows = read_lines(path)
            if not rows or rows[0]['started_at'] < failure:
                continue
            for row in rows:
                if row['event'] == 'resumed':
                    return dict(row, pod_uid=path.parent.name, node=rows[0]['node'])
        return None

    def result(self, name, timeout=420):
        hpc('wait', name, '--timeout', str(timeout), timeout=timeout+15)
        job = json.loads(k('-n', 'hpc', 'get', 'job', name, '-o', 'json'))
        uid = job['metadata']['uid']
        status = job['status']
        output = self.shared / 'output' / name
        results = [json.loads(p.read_text(encoding='utf-8')) for p in output.glob('*/result.json')]
        verified = [r for r in results if r['job_uid'] == uid and r['verified']]
        require(verified and len({r['value'] for r in verified}) == 1, f'Hasil {name} belum terverifikasi')
        result = verified[0]
        result['completion_seconds'] = seconds(job['metadata']['creationTimestamp'], status['completionTime'])
        saves = [e for p in output.glob('*/events.jsonl') for e in read_lines(p) if e['event'] == 'checkpoint']
        result['checkpoint_count_total'] = len(saves)
        result['checkpoint_write_seconds_total'] = round(sum(e['write_seconds'] for e in saves), 6)
        result['checkpoint_overhead_percent'] = round(100 * result['checkpoint_write_seconds_total'] /
                                                      status_duration(job), 3)
        return result

    def identity(self, job, queued):
        def uids(*args):
            data = json.loads(k(*args, '-o', 'json'))
            return {r['metadata']['name']: r['metadata']['uid'] for r in data.get('items', [data])}

        def resource(*args):
            obj = json.loads(k(*args, '-o', 'json'))
            return dict(uid=obj['metadata']['uid'], spec=obj['spec'])

        items = json.loads(k('-n', 'hpc', 'get', 'workloads', '-o', 'json'))['items']
        queue_workload = [w for w in items if any(r['uid'] == queued[1]
                          for r in w['metadata'].get('ownerReferences', []))]
        if not queue_workload:
            return None
        require(len(queue_workload) == 1 and not queue_workload[0].get('status', {}).get('admission'),
                'Fixture antrean seharusnya belum admitted')
        return dict(jobs=uids('-n', 'hpc', 'get', 'job', job, queued[0]), container=self.head_container(),
                    nodes=uids('get', 'nodes'), pv=uids('get', 'pv', CLUSTER+'-shared'),
                    pvc=uids('-n', 'hpc', 'get', 'pvc', 'shared'),
                    clusterqueue=resource('get', 'clusterqueue', 'hpc-queue'),
                    localqueue=resource('-n', 'hpc', 'get', 'localqueue', 'hpc'),
                    nfs_config=json.loads(k('-n', 'hpc-system', 'get', 'configmap', 'ganesha', '-o', 'json'))['data'],
                    queued_workload=queue_workload[0]['metadata']['uid'])

    @staticmethod
    def head_container():
        return command('docker', 'inspect', '-f', '{{.Id}}', HEAD)

    def inject_head(self, kind, outcome):
        events = ROOT / '.runtime' / ('head-' + CLUSTER + '.jsonl')
        target = {'head-stop': 'container', 'head-crash': 'container',
                  'head-service': 'ssh', 'head-nfs': 'nfs', 'combined': 'container'}[kind]
        outcome['head_failure'] = dict(time=now(), target=target, success=False)
        if kind == 'head-service':
            command('docker', 'exec', HEAD, 'systemctl', 'stop', 'ssh')
        elif kind == 'head-nfs':
            pods = json.loads(k('-n', 'hpc-system', 'get', 'pods', '-l', 'app=hpc-nfs', '-o', 'json'))
            pod, = [p for p in pods['items'] if p['status'].get('phase') == 'Running'
                    and not p['metadata'].get('deletionTimestamp')]
            cid = pod['status']['containerStatuses'][0]['containerID'].split('://')[1]
            info = json.loads(command('docker', 'exec', HEAD, 'crictl', 'inspect', cid))
            command('docker', 'exec', HEAD, 'bash', '-c', 'kill -STOP "$1"', 'bash', str(int(info['info']['pid'])))
        elif kind == 'head-crash':
            command('docker', 'kill', '--signal', 'KILL', HEAD)
        else:
            command('docker', 'stop', '--time', '0', HEAD, timeout=30)
        signal = outcome['head_failure']

        def recovered():
            rows = [e for e in read_lines(events) if e['time'] >= signal['time']]
            unhealthy = next((e for e in rows if e['event'] == 'unhealthy' and target in e['services']), None)
            if unhealthy:
                return next((e for e in rows if e['event'] == 'healthy' and e['time'] > unhealthy['time']), None)
            # Docker bisa melakukan restart crash lebih cepat daripada interval watchdog.
            if kind == 'head-crash':
                started = command('docker', 'inspect', '-f', '{{.State.StartedAt}}', HEAD)
                # Docker uses nine fractional digits and a Z suffix.
                if seconds(signal['time'], started) > 0:
                    command('bash', str(ROOT / 'scripts/head-recovery.sh'), 'probe', timeout=45)
                    return {'time': now()}
            return None

        event = poll(recovered, 'watchdog melaporkan layanan head sehat')
        signal['recovery_seconds'] = seconds(signal['time'], event['time'])
        self.ssh()

    def inject_worker(self, name, mechanism, outcome):
        failures = outcome['job_failures']
        before, checkpoint = poll(lambda: self.checkpointed(name, {f['failed_pod_uid'] for f in failures}),
                                  'checkpoint aktif')
        path = self.shared / 'output' / name / before['uid'] / 'events.jsonl'
        rows = poll(lambda: [r for r in read_lines(path) if r['event'] == 'progress'
                             and r['units'] > checkpoint['units']], 'progres setelah checkpoint', timeout=10)
        failed_at = now()
        evidence = dict(mechanism=mechanism, failure_at=failed_at, failed_node=before['node'],
                        failed_pod_uid=before['uid'], checkpoint_units=checkpoint['units'], success=False)
        failures.append(evidence)
        if mechanism in ('worker', 'combined'):
            label = k('get', 'node', before['node'], '-o', "jsonpath={.metadata.labels.hpc\.local/role}")
            require(label == 'compute' and command('docker', 'inspect', '-f',
                    '{{index .Config.Labels "io.x-k8s.kind.cluster"}}', before['node']) == CLUSTER,
                    'Node target bukan compute kind milik cluster uji')
            self.stopped.add(before['node'])
            command('docker', 'stop', '--time', '0', before['node'], timeout=30)
        else:
            command('docker', 'exec', before['node'], 'crictl', 'stop', '--timeout', '0', before['container'])
        if mechanism == 'combined':
            self.inject_head('combined', outcome)
        resumed = poll(lambda: self.resumed(name, before, failed_at), 'Pod pengganti membaca checkpoint')
        observed = max(rows, key=lambda r: r['units'])
        evidence.update(replacement_metrics(failed_at, before, resumed, checkpoint, observed))
        require(evidence['resumed_from_checkpoint'], 'Pod pengganti gagal menggunakan checkpoint valid')
        if mechanism in ('worker', 'combined'):
            require(before['node'] != resumed['node'], 'Pod pengganti harus berjalan di compute lain')

    def baseline(self, workload):
        metrics = {}
        for interval in (0, 3):
            name = self.submit(workload, 18, interval)
            metrics[str(interval)] = self.result(name)
        require(metrics['0']['value'] == metrics['3']['value'], 'Baseline checkpoint berbeda')
        metrics['completion_delta_seconds'] = round(
            metrics['3']['completion_seconds'] - metrics['0']['completion_seconds'], 3)
        self.report['baselines'][workload] = metrics

    def scenario(self, kind):
        workload = 'sum-squares' if kind in ('pod-squares', 'worker', 'combined') else 'prime'
        outcome = dict(scenario=kind, workload=workload, job_failures=[], success=False)
        self.report['scenarios'].append(outcome)
        print(f'Uji {kind} ({workload})', flush=True)
        try:
            name = self.submit(workload, 25)
            if kind.startswith('head-') or kind == 'combined':
                initial, checkpoint = poll(lambda: self.checkpointed(name), 'checkpoint sebelum head gagal')
                queued_name = self.submit(workload, 25, queued=True)
                queued = (queued_name, k('-n', 'hpc', 'get', 'job', queued_name, '-o', 'jsonpath={.metadata.uid}'))
                before = poll(lambda: self.identity(name, queued), 'Workload pending')
            if kind.startswith('head-'):
                self.inject_head(kind, outcome)
            elif kind == 'repeated':
                self.inject_worker(name, 'worker', outcome)
                self.inject_worker(name, 'pod', outcome)
            else:
                self.inject_worker(name, 'pod' if kind.startswith('pod-') else kind, outcome)
            if 'head_failure' in outcome:
                require(before == self.identity(name, queued), 'Identitas head, antrean, atau konfigurasi berubah')
                event_log = self.shared / 'output' / name / initial['uid'] / 'events.jsonl'
                require(checkpoint in read_lines(event_log), 'Bukti NFS sebelum outage hilang')
                k('-n', 'hpc', 'delete', 'job', queued[0], '--wait=false')
            result = self.result(name)
            expected = self.report['baselines'][workload]['0']['value']
            require(result['value'] == expected, 'Hasil setelah recovery berbeda dari baseline')
            if 'head_failure' in outcome:
                fresh = self.result(self.submit(workload, 1))
                require(fresh['value'] == expected, 'Job baru gagal setelah head pulih')
                outcome['post_recovery_job_uid'] = fresh['job_uid']
            outcome['result'] = result
            outcome['success'] = True
            for entry in outcome['job_failures']:
                entry['success'] = True
            if 'head_failure' in outcome:
                outcome['head_failure']['success'] = True
        except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
            outcome['error'] = getattr(exc, 'stderr', None) or str(exc)
            print(outcome['error'], file=sys.stderr)
        finally:
            self.write()
            self.cleanup()

    def cleanup(self):
        # Pulihkan hanya worker yang memang dihentikan fixture, setelah hasil dinilai.
        for node in list(self.stopped):
            command('docker', 'start', node, timeout=30)
            poll(lambda: k('get', 'node', node, '-o',
                           "jsonpath={.status.conditions[?(@.type=='Ready')].status}") == 'True',
                 f'compute {node} Ready', timeout=180)
            self.stopped.remove(node)
        while self.jobs:
            name = self.jobs[-1]
            k('-n', 'hpc', 'delete', 'job', name, '--ignore-not-found', '--wait=false')
            self.jobs.pop()


def status_duration(job):
    duration = seconds(job['status']['startTime'], job['status']['completionTime'])
    # Timestamp Kubernetes hanya beresolusi detik.
    return max(duration, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--yes', action='store_true', help='Izin injeksi kegagalan pada cluster lab.')
    parser.add_argument('--scenario', choices=SCENARIOS, action='append')
    parser.add_argument('--reps', type=int, default=1)
    parser.add_argument('--out', type=Path)
    parser.add_argument('--ssh-key', type=Path, default=Path(os.environ.get('SSH_PUBLIC_KEY', '').removesuffix('.pub')))
    args = parser.parse_args()
    if not args.yes or args.reps < 1 or not args.ssh_key.is_file():
        parser.error('Gunakan --yes, --reps positif, dan private key SSH yang valid.')
    path = args.out or ROOT / 'results' / ('ha-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ'))
    command('systemctl', 'is-active', f'hpc-head-recovery-{CLUSTER}.service')
    command('bash', str(ROOT / 'scripts/head-recovery.sh'), 'probe', timeout=45)
    suite = Campaign(path, args.ssh_key)
    scenarios = args.scenario or SCENARIOS
    try:
        suite.ssh()
        for workload in WORKLOADS:
            suite.baseline(workload)
        suite.cleanup()
        for _ in range(args.reps):
            for scenario in scenarios:
                suite.scenario(scenario)
    finally:
        rates = defaultdict(list)
        for item in suite.report['scenarios']:
            rates[item['scenario']].append(item['success'])
            rates['job_recovery'].extend(entry['success'] for entry in item['job_failures'])
            if 'head_failure' in item:
                rates['head_recovery'].append(item['head_failure']['success'])
        suite.report['recovery_success'] = {key: dict(successes=sum(values), cases=len(values),
            rate=sum(values)/len(values)) for key, values in rates.items() if values}
        suite.write()
        suite.cleanup()
        print(path / 'metrics.json')
    return all(item['success'] for item in suite.report['scenarios'])


if __name__ == '__main__':
    raise SystemExit(not main())
