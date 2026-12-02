"""Checkpoint aplikasi yang dapat dibaca oleh Pod pengganti pada NFS."""
import hashlib
import hmac
import json
import os
from pathlib import Path
import tempfile
import uuid


def encode(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(',', ':')).encode('utf-8')


def atomic_json(path, value, durable=False):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix='.partial-', delete=False) as f:
            tmp = Path(f.name)
            if not durable and os.name == 'posix':
                os.fchmod(f.fileno(), 0o644)
            payload = encode(value) if durable else json.dumps(value, indent=2).encode('utf-8')
            f.write(payload + b'\n')
            if durable:
                f.flush()
                os.fsync(f.fileno())
        tmp.replace(path)
        if durable and os.name == 'posix':
            # Sinkronkan metadata jika filesystem mendukungnya. NFS mengandalkan
            # server untuk durabilitas operasi namespace setelah rename.
            fd = os.open(path.parent, os.O_RDONLY | os.O_DIRECTORY)
            try:
                os.fsync(fd)
            finally:
                os.close(fd)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


class Checkpoints:
    def __init__(self, root, job_uid, pod_uid, spec):
        self.job_uid = str(uuid.UUID(job_uid))
        self.pod_uid = str(uuid.UUID(pod_uid))
        self.root = root / self.job_uid
        self.folder = self.root / self.pod_uid
        self.folder.mkdir(parents=True, exist_ok=True)
        self.spec = spec
        self.slot = 0

    def save(self, units, state):
        data = dict(version=1, job_uid=self.job_uid, pod_uid=self.pod_uid,
                    spec=self.spec, units=units, state=state)
        digest = hashlib.sha256(encode(data)).hexdigest()
        atomic_json(self.folder / f'slot-{self.slot}.json', {'data': data, 'sha256': digest},
                    durable=True)
        self.slot = 1 - self.slot

    def latest(self, valid):
        best = None
        for folder in self.root.iterdir():
            for slot in ('slot-0.json', 'slot-1.json'):
                try:
                    envelope = json.loads((folder / slot).read_bytes())
                    data = envelope['data']
                    if not hmac.compare_digest(envelope['sha256'], hashlib.sha256(encode(data)).hexdigest()):
                        continue
                    if (data['version'] != 1 or data['spec'] != self.spec
                            or data['job_uid'] != self.job_uid or data['pod_uid'] != folder.name
                            or type(data['units']) is not int or data['units'] < 0
                            or not valid(data['units'], data['state'])):
                        continue
                except (FileNotFoundError, NotADirectoryError, KeyError, TypeError, ValueError, OverflowError):
                    continue
                # Stale writers can only change their own slots. Never select lower progress.
                key = (data['units'], data['pod_uid'])
                if best is None or key > (best['units'], best['pod_uid']):
                    best = data
        return best
