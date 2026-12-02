"""Pekerjaan CPU deterministik yang dapat meneruskan perhitungan per blok."""
import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import time

from checkpoint import Checkpoints, atomic_json


def now():
    return datetime.now(timezone.utc).isoformat()


def count_primes(limit):
    return prime_block(2, limit + 1)


def prime_block(start, stop):
    return sum(all(n % d for d in range(2, math.isqrt(n) + 1)) for n in range(start, stop))


def reference_count(limit):
    sieve = bytearray(b'\x01') * (limit + 1)
    sieve[:2] = b'\x00\x00'
    for p in range(2, math.isqrt(limit) + 1):
        if sieve[p]:
            sieve[p*p:limit+1:p] = b'\x00' * (((limit - p*p) // p) + 1)
    return sum(sieve)


def square_block(start, stop):
    return sum(n * n for n in range(start, stop))


def reference_squares(limit):
    return limit * (limit + 1) * (2 * limit + 1) // 6


# Setiap workload menyediakan batas awal, ukuran blok, kontribusi blok, dan referensi.
WORKLOADS = {
    'prime': (2, 512, prime_block, reference_count),
    'sum-squares': (1, 8192, square_block, reference_squares),
}


def compute(args, checkpointer, event):
    first, block_size, block, reference = WORKLOADS[args.workload]
    width = args.limit + 1 - first
    state = dict(cursor=first, partial=0, cycles=0, last_result=None, compute_seconds=0.0)

    def units(value):
        return value['cycles'] * width + value['cursor'] - first

    def valid(count, value):
        return (type(value['cursor']) is int and first <= value['cursor'] <= args.limit
                and type(value['cycles']) is int and value['cycles'] >= 0
                and type(value['partial']) is int and value['partial'] >= 0
                and (value['last_result'] is None if value['cycles'] == 0
                     else type(value['last_result']) is int and value['last_result'] >= 0)
                and isinstance(value['compute_seconds'], (int, float))
                and math.isfinite(value['compute_seconds']) and value['compute_seconds'] >= 0
                and count == units(value))

    loaded = checkpointer.latest(valid) if checkpointer else None
    if loaded:
        state = loaded['state']
    resumed = dict(resumed_units=units(state), resumed_compute_seconds=state['compute_seconds'],
                   resumed_from=loaded['pod_uid'] if loaded else None)
    event('resumed', **resumed)
    last_report = time.monotonic()
    next_save = last_report + args.checkpoint_interval
    saves, save_seconds = 0, 0.0
    while (state['compute_seconds'] < args.seconds or state['cursor'] != first
           or state['last_result'] is None):
        start = state['cursor']
        stop = min(start + block_size, args.limit + 1)
        before = time.monotonic()
        state['partial'] += block(start, stop)
        current = time.monotonic()
        state['compute_seconds'] += current - before
        state['cursor'] = stop
        if stop == args.limit + 1:
            state.update(cursor=first, last_result=state['partial'], partial=0,
                         cycles=state['cycles'] + 1)
        done = state['cursor'] == first and state['compute_seconds'] >= args.seconds
        report_due = current - last_report >= 1 or done
        save_due = checkpointer and (current >= next_save or done)
        if not (report_due or save_due):
            continue
        progress = dict(units=units(state), cycles=state['cycles'],
                        compute_seconds=state['compute_seconds'])
        if args.workload == 'prime':
            progress['prime_count'] = state['last_result']
        if report_due:
            event('progress', **progress)
            last_report = current
        if save_due:
            before = time.monotonic()
            checkpointer.save(progress['units'], state)
            duration = time.monotonic() - before
            saves += 1
            save_seconds += duration
            event('checkpoint', **progress, write_seconds=duration)
            next_save = time.monotonic() + args.checkpoint_interval
    expected = reference(args.limit)
    result = state['last_result']
    if result != expected:
        raise ValueError(f'Hasil {result} != referensi {expected}')
    outcome = dict(**resumed, cycles=state['cycles'], units=units(state),
                   compute_seconds=state['compute_seconds'], checkpoint_count=saves,
                   checkpoint_write_seconds=save_seconds, value=result, expected_value=expected,
                   verified=True)
    if args.workload == 'prime':
        outcome.update(prime_count=result, expected_count=expected)
    return outcome


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--limit', type=int, default=50000)
    parser.add_argument('--seconds', type=int, default=30)
    parser.add_argument('--workload', choices=WORKLOADS, default='prime')
    parser.add_argument('--checkpoint-interval', type=int, default=0)
    args = parser.parse_args()
    if not 2 <= args.limit <= 2000000 or not 1 <= args.seconds <= 1200:
        parser.error('limit harus 2..2000000 dan seconds 1..1200')
    if not 0 <= args.checkpoint_interval <= 1200:
        parser.error('checkpoint-interval harus 0..1200')
    job = os.environ['JOB_NAME']
    uid = os.environ['POD_UID']
    folder = Path(os.environ.get('OUTPUT_ROOT', '/shared/output')) / job / uid
    folder.mkdir(parents=True, exist_ok=True)
    record = dict(job=job, pod_uid=uid, pod=os.environ.get('POD_NAME'),
                  node=os.environ.get('NODE_NAME'), started_at=now(), status='Running',
                  limit=args.limit, minimum_seconds=args.seconds, workload=args.workload,
                  job_uid=os.environ.get('JOB_UID'), checkpoint_interval=args.checkpoint_interval)
    atomic_json(folder / 'attempt.json', record)
    started = time.monotonic()
    with (folder / 'events.jsonl').open('a', buffering=1) as log:
        def event(kind, **fields):
            row = dict(time=now(), event=kind, **fields)
            log.write(json.dumps(row) + '\n')
            print(json.dumps(row), flush=True)
        event('started', **record)
        try:
            checkpointer = None
            if args.checkpoint_interval:
                root = Path(os.environ.get('CHECKPOINT_ROOT', str(folder.parents[2] / 'checkpoints')))
                checkpointer = Checkpoints(root, os.environ['JOB_UID'], uid,
                                           dict(workload=args.workload, limit=args.limit, seconds=args.seconds))
            record.update(compute(args, checkpointer, event))
            record.update(status='Succeeded', finished_at=now(),
                          elapsed_seconds=time.monotonic()-started)
            atomic_json(folder / 'result.json', record)
            atomic_json(folder / 'attempt.json', record)
            event('completed', **record)
        except Exception as exc:
            record.update(status='Failed', finished_at=now(), error=str(exc))
            atomic_json(folder / 'attempt.json', record)
            event('failed', error=str(exc))
            raise


if __name__ == '__main__':
    main()
