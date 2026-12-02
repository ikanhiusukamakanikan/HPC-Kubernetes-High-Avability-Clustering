"""Watchdog host untuk container head kind dan layanan di dalamnya."""
import argparse
from datetime import datetime, timezone
import ipaddress
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import time


DELAY = 5
FAILURE_GRACE = 30
BOOT_GRACE = 75
RETRY = 60
SERVICES = ('containerd', 'kubelet', 'control-plane', 'ssh', 'nfs', 'kueue')


def run(*cmd, timeout=8):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, check=True).stdout


def inspect(container):
    return json.loads(run('docker', 'container', 'inspect', container))[0]


def kube(*args):
    return run('kubectl', '--context', 'kind-' + os.environ['CLUSTER_NAME'],
               '--request-timeout=5s', *args)


def valid_head(info, cluster):
    labels = info['Config']['Labels']
    return (labels.get('io.x-k8s.kind.cluster') == cluster
            and labels.get('io.x-k8s.kind.role') == 'control-plane')


def wait_until(check, seconds):
    deadline = time.monotonic() + seconds
    while not check():
        if time.monotonic() >= deadline:
            raise RuntimeError('Waktu tunggu recovery habis.')
        time.sleep(2)


def prepare(path, cluster):
    """Pin IP PV pada adapter Docker yang sudah ada dan catat identitas container."""
    info = inspect(cluster + '-control-plane')
    if not valid_head(info, cluster):
        raise RuntimeError('Container bukan head kind untuk cluster ini.')
    cid = info['Id']
    if path.exists() and (saved := json.loads(path.read_text()))['container'] == cid:
        config = saved
    else:
        ip = ipaddress.IPv4Address(kube('get', 'pv', cluster + '-shared',
                                        '-o', "jsonpath={.spec.nfs.server}").strip())
        matches = [(net, ep) for net, ep in info['NetworkSettings']['Networks'].items()
                   if ep['IPAddress'] == str(ip)]
        if len(matches) != 1:
            raise RuntimeError('IP PV harus sama dengan alamat head pada bridge kind.')
        network, endpoint = matches[0]
        bridge = json.loads(run('docker', 'network', 'inspect', network))[0]
        if bridge['Driver'] != 'bridge' or network == 'bridge':
            raise RuntimeError('Head membutuhkan user-defined bridge Docker milik kind.')
        config = dict(container=cid, cluster=cluster, network=network, ip=str(ip),
                      ipv6=endpoint.get('GlobalIPv6Address'),
                      aliases=endpoint.get('Aliases') or [],
                      ssh_port=int(os.environ['SSH_PORT']))
        temp = path.with_suffix('.tmp')
        temp.write_text(json.dumps(config) + '\n')
        temp.replace(path)
    endpoint = info['NetworkSettings']['Networks'].get(config['network'])
    if not endpoint or (endpoint.get('IPAMConfig') or {}).get('IPv4Address') != config['ip']:
        if info['State']['Running']:
            run('docker', 'stop', '--time', '10', cid, timeout=30)
        if endpoint:
            run('docker', 'network', 'disconnect', config['network'], cid)
        aliases = [item for alias in config['aliases'] for item in ('--alias', alias)]
        ipv6 = ['--ip6', config['ipv6']] if config.get('ipv6') else []
        run('docker', 'network', 'connect', '--ip', config['ip'], *ipv6, *aliases, config['network'], cid)
    if not inspect(cid)['State']['Running']:
        run('docker', 'start', cid, timeout=30)


def check(action):
    try:
        return action()
    except (OSError, subprocess.SubprocessError):
        return False


def ssh_ready(port):
    with socket.create_connection(('127.0.0.1', port), timeout=3) as sock:
        with sock.makefile('rb') as stream:
            return stream.readline(256).startswith(b'SSH-')


def nfs_ready(host):
    # ONC RPC NULL untuk NFSv4 memeriksa respons proses Ganesha pada TCP 2049.
    xid = 0x48504331
    with socket.create_connection((host, 2049), timeout=3) as sock:
        sock.sendall(struct.pack('!11I', 0x80000028, xid, 0, 2, 100003, 4, 0, 0, 0, 0, 0))
        with sock.makefile('rb') as packet:
            header = packet.read(4)
            if len(header) != 4 or struct.unpack('!I', header)[0] != 0x80000018:
                return False
            reply = packet.read(24)
            return reply == struct.pack('!6I', xid, 1, 0, 0, 0, 0)


class Head:
    def __init__(self, config):
        self.config = config
        self.cluster = config['cluster']
        self.name = self.cluster + '-control-plane'
        self.cid = config['container']

    def exec(self, *args, timeout=8):
        return run('docker', 'exec', self.cid, *args, timeout=timeout)

    def poll(self):
        info = inspect(self.cid)
        if not valid_head(info, self.cluster):
            raise RuntimeError('Identitas head berubah.')
        state = info['State']
        if state['Paused']:
            return ['paused'], state['StartedAt']
        if not state['Running'] or state['Restarting']:
            return ['container'], state['StartedAt']
        endpoint = info['NetworkSettings']['Networks'].get(self.config['network'], {})
        if endpoint.get('IPAddress') != self.config['ip']:
            raise RuntimeError('Alamat head berbeda dari IP PV yang dipin.')
        broken = [name for name in SERVICES[:2]
                  if check(lambda: self.exec('systemctl', 'is-active', name)) != 'active\n']
        if broken:
            return broken, state['StartedAt']
        if not check(self.control_plane_ready):
            return ['control-plane'], state['StartedAt']
        if not check(lambda: ssh_ready(self.config['ssh_port'])):
            broken.append('ssh')
        if not check(lambda: nfs_ready(self.config['ip'])) or not check(
                lambda: self.deployment_ready('hpc-system', 'nfs')):
            broken.append('nfs')
        if not check(lambda: self.deployment_ready('kueue-system', 'kueue-controller-manager')):
            broken.append('kueue')
        return broken, state['StartedAt']

    def control_plane_ready(self):
        if kube('get', '--raw=/readyz').strip() != 'ok':
            return False
        pods = [name + '-' + self.name for name in ('kube-controller-manager', 'kube-scheduler')]
        items = json.loads(kube('-n', 'kube-system', 'get', 'pod', *pods, '-o', 'json'))['items']
        return len(items) == len(pods) and all(
            any(c['type'] == 'Ready' and c['status'] == 'True' for c in p['status'].get('conditions', []))
            for p in items)

    def deployment_ready(self, namespace, name):
        deploy = json.loads(kube('-n', namespace, 'get', 'deployment', name, '-o', 'json'))
        status = deploy['status']
        return (status.get('observedGeneration', 0) >= deploy['metadata']['generation']
                and status.get('readyReplicas', 0) == deploy['spec']['replicas']
                and status.get('updatedReplicas', 0) == deploy['spec']['replicas']
                and deploy['spec']['replicas'] > 0)

    def recover(self, target):
        if target == 'container':
            run('docker', 'start', self.cid, timeout=30)
        elif target == 'paused':
            run('docker', 'unpause', self.cid)
        elif target == 'control-plane':
            run('docker', 'restart', '--time', '10', self.cid, timeout=45)
        elif target in ('ssh', 'kubelet', 'containerd'):
            self.exec('systemctl', 'restart', target, timeout=30)
        elif target == 'nfs':
            kube('-n', 'hpc-system', 'rollout', 'restart', 'deployment/nfs')
        elif target == 'kueue':
            kube('-n', 'kueue-system', 'rollout', 'restart', 'deployment/kueue-controller-manager')


def watch(head, report, sleep=time.sleep, clock=time.monotonic):
    failures = {}
    retry = {}
    previous = None
    started_at = None
    boot_until = 0
    while True:
        try:
            broken, boot = head.poll()
            now = clock()
            if started_at and boot != started_at:
                boot_until = now + BOOT_GRACE
            started_at = boot
            if previous != broken:
                report('unhealthy' if broken else 'healthy', services=broken)
                previous = broken
            failures = {target: failures.get(target, now) for target in broken}
            retry = {target: retry[target] for target in broken if target in retry}
            for target in broken:
                urgent = target in ('container', 'paused')
                due = urgent or (now >= boot_until and now - failures[target] >= FAILURE_GRACE)
                if due and now >= retry.get(target, 0):
                    retry[target] = now + RETRY
                    action = target
                    if target in SERVICES[:2] and now - failures[target] >= 2 * RETRY:
                        action = 'control-plane'
                    report('recovery_requested', target=target, action=action)
                    try:
                        head.recover(action)
                    except (OSError, subprocess.SubprocessError) as exc:
                        report('recovery_error', target=target, action=action, error=error_message(exc))
                    else:
                        report('recovery_action', target=target, action=action)
                        if action == 'control-plane':
                            break
        except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
            if previous != ['probe-error']:
                report('probe_error', error=error_message(exc))
                previous = ['probe-error']
            failures.clear()
        sleep(DELAY)


def error_message(exc):
    return getattr(exc, 'stderr', None) or str(exc)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('command', choices=('prepare', 'probe', 'wait', 'run', 'unit'))
    args = parser.parse_args()
    root = Path(os.environ['ROOT'])
    cluster = os.environ['CLUSTER_NAME']
    path = root / '.runtime' / ('head-' + cluster + '.json')
    if args.command == 'prepare':
        prepare(path, cluster)
        return
    if args.command == 'unit':
        # Prefix ':' disables systemd environment substitution. Escape '%' specifiers.
        script = json.dumps(str(root / 'scripts/head-recovery.sh').replace('%', '%%'), ensure_ascii=False)
        path_env = json.dumps(('PATH=' + os.environ['RECOVERY_PATH']).replace('%', '%%'), ensure_ascii=False)
        print(f'''[Unit]
Description=HPC kind head recovery ({cluster})
After=docker.service
Wants=docker.service

[Service]
User={os.environ['RECOVERY_USER']}
Environment={path_env}
ExecStart=:/usr/bin/env bash {script} run {cluster}
Restart=always
RestartSec=5
UMask=0077

[Install]
WantedBy=multi-user.target''')
        return
    head = Head(json.loads(path.read_text()))
    if args.command == 'probe':
        broken, _ = head.poll()
        print(json.dumps({'healthy': not broken, 'services': broken}))
        raise SystemExit(bool(broken))
    if args.command == 'wait':
        wait_until(lambda: not head.poll()[0], 300)
        return

    def report(kind, **fields):
        line = json.dumps(dict(time=datetime.now(timezone.utc).isoformat(), event=kind, **fields))
        with path.with_suffix('.jsonl').open('a', encoding='utf-8') as log:
            print(line, file=log)
        print(line, flush=True)

    watch(head, report)


if __name__ == '__main__':
    try:
        main()
    except (RuntimeError, OSError, subprocess.SubprocessError) as exc:
        raise SystemExit(error_message(exc)) from exc
