"""Incrementally measure checksum-pinned representative calibration fixtures.

Terminal observations are reused only when their input bytes, immutable image,
parameters, execution mode, resources and hardware agree. Expanding a recipe or
editing the orchestration script does not invalidate identical measurements.
The results directory is resumable; completed receipts survive interruption.
Validation observations must never be imported as calibration evidence.
"""
from __future__ import annotations

import argparse
import copy
import fcntl
from functools import partial
import hashlib
import json
import math
from pathlib import Path
import shutil
import signal
import sys
import threading
import time
from typing import Any, Sequence

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / 'wrappers'))
from benchmark_support import (
    atomic_json, collect_provenance, merge_profiles, runtime_point_errors,
)
from benchmark_costs import (
    BenchmarkInterrupted, UnsafeContainerCleanup, acquire_cost_lock, aggregate_runtime_points,
    docker_container_name, percentile, run_container_once, verify_owned_container_cleanup,
)
from shared.cost_resources import ResourcePool, ResourceStateError, UnsatisfiableResources, default_state_dir
from shared.representative_profiles import (
    DEFAULT_REPRESENTATIVE_DIR, load_representative_profiles, representative_fingerprint,
    verify_fixture,
)

FAILURES = {"timeout", "oom", "error"}


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def timing_scope(provenance: dict) -> str | None:
    value = provenance.get('timing_scope')
    known_container_wall = {
        'docker run wall time including container startup and output writing',
        'Physical container launch through exit collection; measurements made with frozen ANDREA 0.2.0rc1 runtime and unchanged Docker image. Imported by the current source snapshot; host evaluation/postprocessing excluded.',
    }
    return 'container_launch_to_exit_wall' if value in known_container_wall else value


def measurement_context(config: dict) -> dict:
    """Scientific/timing identity; recipe bookkeeping is deliberately excluded."""
    provenance = config.get('provenance', {})
    inputs = {key: value for key, value in config.get('input_profile', {}).items() if key != 'notes'}
    return {
        'execution': config.get('execution_profile'),
        'params': config.get('params_profile', {}).get('resolved_params'),
        'inputs': inputs,
        'timing_scope': timing_scope(provenance),
        'environment': {key: provenance.get(key) for key in (
            'image_id', 'build_context_sha256', 'cpu_model', 'logical_cpus',
            'host_memory_bytes', 'platform', 'docker_server',
        )},
    }


def fixture_identity(config: dict, fixture: dict, threads: int, ram_gb: float) -> str:
    context = measurement_context(config)
    # Preserve the original on-disk identity format. Timing scope is checked
    # explicitly against the receipt's provenance before reusing any sample.
    context.pop('timing_scope')
    payload = {'context': context, 'input_sha256': fixture['input_sha256'],
               'genes': fixture['genes'], 'columns': fixture['columns'],
               'threads': threads, 'ram_gb': float(ram_gb)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def point_key(point: dict) -> tuple:
    return point['genes'], point['columns'], point['threads'], float(point['ram_gb'])


def valid_seconds(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value) and value > 0


def reusable_observations(old: dict | None, config: dict, fixture: dict) -> tuple[list[dict], dict | None]:
    """Import measured observations, never substitute a percentile for a repeat."""
    if old is None or measurement_context(old.get('benchmark_config', {})) != measurement_context(config):
        return [], None
    old_config = old['benchmark_config']
    # Legacy evidence has no resources per observation, so its profile must be
    # unambiguous. Newly generated representative profiles retain this contract.
    if (old_config.get('threads_tested') != config['threads_tested'] or
            old_config.get('ram_gb_tested') != config['ram_gb_tested']):
        return [], None
    key = fixture['genes'], fixture['columns'], config['threads_tested'][0], float(config['ram_gb_tested'][0])
    points = [p for p in old.get('runtime_points', []) if point_key(p) == key]
    if len(points) > 1:
        raise ValueError(f'Duplicate measured point for {fixture["fixture_key"]}')
    samples, seen = [], set()
    for sample in old_config.get('calibration_evidence', []):
        if sample.get('fixture_key') != fixture['fixture_key']:
            continue
        identity = sample.get('report_sha256'), sample.get('task_id')
        if (sample.get('role') != 'calibration' or sample.get('status') != 'completed'
                or sample.get('input_sha256') != fixture['input_sha256']
                or not all(identity) or identity in seen or not valid_seconds(sample.get('seconds'))):
            raise ValueError(f'Unverifiable calibration evidence for {fixture["fixture_key"]}')
        seen.add(identity)
        report = sample.get('report_path')
        if report and Path(report).exists() and file_hash(Path(report)) != sample['report_sha256']:
            raise ValueError(f'Changed retained measurement receipt: {report}')
        samples.append(copy.deepcopy(sample))
    point = points[0] if points else None
    if point is not None and samples:
        seconds = [sample['seconds'] for sample in samples]
        if (point.get('repeats_ok') != len(samples)
                or not math.isclose(point.get('seconds_p50', -1), percentile(seconds, 50), rel_tol=1e-6, abs_tol=1e-6)
                or not math.isclose(point.get('seconds_p90', -1), percentile(seconds, 90), rel_tol=1e-6, abs_tol=1e-6)):
            raise ValueError(f'Cost summary disagrees with its observations: {fixture["fixture_key"]}')
    observations = (point or {}).get('measurement_evidence', {}).get('observations')
    if observations is not None:
        if runtime_point_errors(point, repeats=old_config['repeats'], require_attempts=True) or any(
            observation.get('fixture_key') != fixture['fixture_key']
            or observation.get('role') != 'calibration'
            or observation.get('input_sha256') != fixture['input_sha256']
            or not observation.get('report_sha256')
            for observation in observations
        ):
            raise ValueError(f'Unverifiable terminal attempts for {fixture["fixture_key"]}')
        if {(s['task_id'], s['report_sha256'], s['seconds']) for s in samples} != {
            (observation['task_id'], observation['report_sha256'], observation['seconds'])
            for observation in observations if observation['status'] == 'ok'
        }:
            raise ValueError(f'Cost summary disagrees with its observations: {fixture["fixture_key"]}')
        samples = [
            {**sample, 'status': 'completed' if sample['status'] == 'ok' else sample['status']}
            for sample in observations
        ]
    compatible = [
        {**sample, 'repeat': sample.get('repeat', repeat)}
        for repeat, sample in enumerate(samples, start=1)
        if observation_compatible(sample, old_config.get('timeout_seconds'), config['timeout_seconds'])
    ]
    return compatible, point if len(compatible) == len(samples) else None


def observation_compatible(sample: dict, measured_cap: int | None, requested_cap: int) -> bool:
    status = sample.get('status')
    seconds = sample.get('seconds')
    if not valid_seconds(seconds):
        return False
    if status in {'ok', 'completed'}:
        return seconds <= requested_cap
    return (
        status in FAILURES and measured_cap == requested_cap
        and (status != 'timeout' or seconds >= requested_cap)
    )


def sample_from_receipt(path: Path, fixture: dict, identity: str,
                        expected_scope: str | None, *, timeout_seconds: int,
                        repeat: int) -> dict | None:
    if not path.is_file():
        return None
    receipt = json.loads(path.read_text())
    if (receipt.get('measurement_identity') != identity
            or receipt.get('input_sha256') != fixture['input_sha256']
            or receipt.get('role') != 'calibration' or not receipt.get('task_id')
            or receipt.get('repeat', repeat) != repeat
            or not observation_compatible(receipt, receipt.get('timeout_seconds'), timeout_seconds)):
        return None
    if timing_scope(receipt.get('provenance', {})) != expected_scope:
        return None
    # Reuse must be backed by the actual retained inputs, not only hashes claimed
    # by the receipt. Changed/deleted evidence must be measured again.
    try:
        verify_fixture(path.parent / 'io', fixture['input_sha256'])
    except ValueError:
        return None
    return {'fixture_key': fixture['fixture_key'], 'role': 'calibration',
            'status': 'completed' if receipt['status'] == 'ok' else receipt['status'],
            'report_path': str(path.resolve()), 'report_sha256': file_hash(path),
            'task_id': receipt['task_id'], 'seconds': receipt['seconds'], 'repeat': repeat,
            'input_sha256': fixture['input_sha256']}


def make_point(fixture: dict, config: dict, samples: list[dict]) -> dict:
    observations = [
        {**sample, 'genes': fixture['genes'], 'columns': fixture['columns'],
         'threads': config['threads_tested'][0], 'ram_gb': config['ram_gb_tested'][0],
         'status': 'ok' if sample.get('status', 'completed') == 'completed' else sample['status'],
         'repeat': sample.get('repeat', repeat)}
        for repeat, sample in enumerate(samples, start=1)
    ]
    point, = aggregate_runtime_points(
        observations,
        execution_profile=config.get('execution_profile', {}),
        input_profile=config.get('input_profile', {}),
    )
    point['measurement_evidence'] = {
        'version': 1,
        'input_sha256': fixture.get('input_sha256', {}),
        'observations': observations,
    }
    return point


def successful_samples(samples: list[dict]) -> list[dict]:
    return [sample for sample in samples if sample['status'] == 'completed']


def run_reserved_fixture(*, pool, cancelled, image_tag, io_dir, threads, ram_gb, timeout_s):
    container = docker_container_name(image_tag=image_tag, io_dir=io_dir, threads=threads, ram_gb=ram_gb)
    last_report = None
    while not cancelled.is_set():
        lease = pool.reserve(threads, ram_gb)
        if lease is not None:
            break
        now = time.monotonic()
        if last_report is None or now - last_report >= 60:
            print(f'Waiting for representative fixture resources: {threads} CPU, {ram_gb} GiB', flush=True)
            last_report = now
        cancelled.wait(1)
    else:
        raise BenchmarkInterrupted('Representative measurement cancelled while waiting for resources.')
    try:
        atomic_json(io_dir.parent / 'resource-allocation.json', {**lease.context, 'lease_id': lease.lease_id})
    except BaseException:
        lease.release()
        raise
    try:
        return run_container_once(image_tag=image_tag, io_dir=io_dir, threads=threads, ram_gb=ram_gb,
                                  timeout_s=timeout_s, cpuset_cpus=lease.cpus, container_name=container,
                                  cancel_event=cancelled)
    finally:
        # Verification failure leaves the reservation in place for the potentially live worker.
        verify_owned_container_cleanup(container_name=container, cidfile=io_dir / '.docker-container.cid')
        lease.release()


def measure_profile(*, recipe: dict, old: dict | None, provenance: dict, fixture_root: Path,
                    results_dir: Path, plan_only: bool = False, run_once=None,
                    reuse_results_dirs: Sequence[Path] = (), on_progress=None,
                    resource_pool=None, cancel_event=None) -> tuple[dict, dict]:
    if run_once is None and not plan_only:
        pool = resource_pool if resource_pool is not None else ResourcePool(default_state_dir())
        cancelled = cancel_event if cancel_event is not None else threading.Event()
        run_once = partial(run_reserved_fixture, pool=pool, cancelled=cancelled)
    config = copy.deepcopy(recipe['benchmark_config'])
    config.update(provenance=provenance, profile_sha256=representative_fingerprint(recipe), calibration_evidence=[])
    if len(config['threads_tested']) != 1 or len(config['ram_gb_tested']) != 1:
        raise ValueError('Representative fixtures require one explicit resource assignment per profile.')
    if config['repeats'] < 3:
        raise ValueError('Representative calibration requires at least three repeats.')
    threads, ram = config['threads_tested'][0], config['ram_gb_tested'][0]
    old_keys = {point_key(p) for p in (old or {}).get('runtime_points', [])}
    requested = {(f['genes'], f['columns'], threads, float(ram)) for f in recipe['fixtures']}
    if len(requested) != len(recipe['fixtures']):
        raise ValueError('A representative profile must have one fixture per size/resource point.')
    if old_keys - requested:
        raise ValueError('The expanded recipe would discard historical points; keep their fixtures in the recipe.')
    points = []
    old_fixtures = {}
    retained_points, retained_samples = {}, {}
    for fixture in recipe['fixtures']:
        verify_fixture(fixture_root / fixture['fixture_key'], fixture['input_sha256'])
        samples, point = reusable_observations(old, config, fixture)
        old_fixtures[fixture['fixture_key']] = samples, point
        if len(samples) == config['repeats'] and point is not None:
            retained_points[fixture['fixture_key']] = make_point(fixture, config, samples)
            retained_samples[fixture['fixture_key']] = successful_samples(samples)
    summary = {'profile_id': recipe['profile_id'], 'planned_repeats': 0, 'reused_repeats': 0,
               'new_repeats': 0, 'pending_repeats': 0, 'reused_points': 0, 'new_points': 0}
    for fixture in recipe['fixtures']:
        source = fixture_root / fixture['fixture_key']
        verify_fixture(source, fixture['input_sha256'])
        samples, original_point = copy.deepcopy(old_fixtures[fixture['fixture_key']])
        by_repeat = {sample['repeat']: sample for sample in samples}
        planned_repeats = set(range(1, config['repeats'] + 1))
        if len(by_repeat) != len(samples) or not set(by_repeat) <= planned_repeats:
            raise ValueError('Recipe repeats cannot discard or duplicate existing calibration observations.')
        originally_complete = len(samples) == config['repeats'] and original_point is not None
        summary['planned_repeats'] += config['repeats']
        summary['reused_repeats'] += len(samples)
        identity = fixture_identity(config, fixture, threads, ram)
        for repeat in sorted(planned_repeats - by_repeat.keys()):
            relative = Path(recipe['profile_id']) / fixture['fixture_key'] / identity / f'repeat{repeat}' / 'measurement.json'
            receipt_path = results_dir / relative
            work = receipt_path.parent
            receipt_scope = timing_scope(provenance)
            receipt_context = {'timeout_seconds': config['timeout_seconds'], 'repeat': repeat}
            sample = sample_from_receipt(receipt_path, fixture, identity, receipt_scope, **receipt_context)
            if sample is None:
                for previous in reuse_results_dirs:
                    # Accept either a representative phase root or one tool root.
                    for base in (previous, previous / provenance.get('tool_id', results_dir.name)):
                        sample = sample_from_receipt(base / relative, fixture, identity, receipt_scope, **receipt_context)
                        if sample is not None:
                            break
                    if sample is not None:
                        break
            if sample is not None:
                by_repeat[repeat] = sample
                summary['reused_repeats'] += 1
                continue
            if plan_only:
                summary['pending_repeats'] += 1
                continue
            if receipt_path.exists():
                attempt = 1
                while receipt_path.with_name(f'measurement.failed-{attempt}.json').exists():
                    attempt += 1
                receipt_path.rename(receipt_path.with_name(f'measurement.failed-{attempt}.json'))
                if (work / 'io').exists():
                    (work / 'io').rename(work / f'io.failed-{attempt}')
            io = work / 'io'
            if (io / 'out').exists():
                shutil.rmtree(io / 'out')
            (io / 'out').mkdir(parents=True, exist_ok=True)
            # The inference container contract always mounts/passes /io/extra,
            # including expression-only fixtures with no supplementary files.
            (io / 'extra').mkdir(parents=True, exist_ok=True)
            for name in fixture['input_sha256']:
                target = io / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes((source / name).read_bytes())
            print(f'[{recipe["profile_id"]}/{fixture["fixture_key"]}] repeat {repeat}/{config["repeats"]}', flush=True)
            status, elapsed, error = run_once(image_tag=provenance['image_id'], io_dir=io,
                                            threads=threads, ram_gb=ram, timeout_s=config['timeout_seconds'])
            receipt = {'status': status, 'seconds': elapsed, 'error': error, 'role': 'calibration',
                       'task_id': f'{identity}/{config["timeout_seconds"]}s/repeat{repeat}', 'measurement_identity': identity,
                       'image_id': provenance['image_id'], 'input_sha256': fixture['input_sha256'],
                       'provenance': provenance, 'threads': threads, 'ram_gb': ram, **receipt_context}
            atomic_json(receipt_path, receipt)
            sample = sample_from_receipt(receipt_path, fixture, identity, receipt_scope, **receipt_context)
            if sample is None:
                raise RuntimeError(f'Invalid representative timing receipt: {receipt_path}')
            by_repeat[repeat] = sample
            if status != 'ok':
                print(f'Calibration attempt ended as {status}; evidence retained: {receipt_path}', flush=True)
            summary['new_repeats'] += 1
        samples = [by_repeat[repeat] for repeat in sorted(by_repeat)]
        successful = successful_samples(samples)
        config['calibration_evidence'].extend(successful)
        if len(samples) == config['repeats']:
            points.append(make_point(fixture, config, samples))
            summary['reused_points' if originally_complete else 'new_points'] += 1
            if on_progress is not None and not plan_only:
                retained_points[fixture['fixture_key']] = copy.deepcopy(points[-1])
                retained_samples[fixture['fixture_key']] = successful
                checkpoint_config = copy.deepcopy(config)
                checkpoint_config['calibration_evidence'] = [sample
                    for f in recipe['fixtures'] for sample in retained_samples.get(f['fixture_key'], [])]
                on_progress({'profile_id': recipe['profile_id'], 'benchmark_config': checkpoint_config,
                             'runtime_points': [retained_points[f['fixture_key']]
                                for f in recipe['fixtures'] if f['fixture_key'] in retained_points]})
    return {'profile_id': recipe['profile_id'], 'benchmark_config': config, 'runtime_points': points}, summary


def main(argv: Sequence[str] | None = None, *, cancel_event=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--tool', required=True)
    parser.add_argument('--fixture-root', type=Path, required=True)
    parser.add_argument('--results-dir', type=Path, required=True)
    parser.add_argument('--reuse-results-dir', type=Path, action='append', default=[],
                        help='Reuse verified successful receipts from a previous representative phase/tool directory.')
    parser.add_argument('--recipes-dir', type=Path, default=DEFAULT_REPRESENTATIVE_DIR)
    parser.add_argument('--profile', action='append', default=[])
    parser.add_argument('--resource-state-dir', type=Path)
    parser.add_argument(
        "--max-concurrent-jobs", type=int,
        help="Maximum simultaneous measurements across all cost executors sharing the resource registry.",
    )
    parser.add_argument('--max-cpu', type=int)
    parser.add_argument('--max-ram-gb', type=float)
    parser.add_argument('--cpu-headroom', type=int, default=0)
    parser.add_argument('--ram-headroom-gb', type=float, default=1)
    parser.add_argument('--ram-headroom-fraction', type=float, default=0.1)
    parser.add_argument('--plan-only', action='store_true', help='Verify inputs and report missing observations without executing or changing costs.')
    args = parser.parse_args(argv)
    if args.max_concurrent_jobs is not None and args.max_concurrent_jobs < 1:
        parser.error("--max-concurrent-jobs must be positive")
    pool = None if args.plan_only else ResourcePool(
        args.resource_state_dir or default_state_dir(), max_threads=args.max_cpu,
        max_concurrent_jobs=args.max_concurrent_jobs,
        max_ram_gb=args.max_ram_gb, cpu_headroom=args.cpu_headroom,
        ram_headroom_gb=args.ram_headroom_gb, ram_headroom_fraction=args.ram_headroom_fraction,
    )
    recipes = load_representative_profiles(args.tool, args.recipes_dir)
    if args.profile:
        unknown = set(args.profile) - {r['profile_id'] for r in recipes}
        if unknown:
            parser.error(f'Unknown profiles: {sorted(unknown)}')
        recipes = [r for r in recipes if r['profile_id'] in args.profile]
    if not recipes:
        parser.error('No registered representative fixtures for this tool.')
    args.results_dir.mkdir(parents=True, exist_ok=True)
    lock = (args.results_dir / f'{args.tool}.lock').open('a')
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        parser.error('Another representative calibration is using this results directory.')
    spec_path = ROOT / 'andrea/catalog_inference_tools/tools' / args.tool / 'toolspec.json'
    spec = json.loads(spec_path.read_text())
    target = spec_path.with_name('cost.json')
    cost_lock = acquire_cost_lock(target) if not args.plan_only else None
    old_payload = json.loads(target.read_text()) if target.exists() else {'profiles': []}
    snapshot = args.results_dir / f'{args.tool}-cost-before-{file_hash(target) if target.exists() else "none"}.json'
    if not snapshot.exists():
        atomic_json(snapshot, old_payload)
    provenance = collect_provenance(root=ROOT, spec_path=spec_path, image=spec['docker_image'], seed=1729)
    atomic_json(args.results_dir / f'{args.tool}-provenance.json', provenance)
    existing = {p['profile_id']: p for p in old_payload['profiles']}
    summaries = []
    errors = []
    for recipe in recipes:
        def checkpoint(profile):
            atomic_json(target, merge_profiles(target, {'schema_version': '1.0', 'profiles': [profile]}))
        try:
            measured, summary = measure_profile(recipe=recipe, old=existing.get(recipe['profile_id']), provenance=provenance,
                                                fixture_root=args.fixture_root, results_dir=args.results_dir, plan_only=args.plan_only,
                                                reuse_results_dirs=args.reuse_results_dir, on_progress=checkpoint,
                                                resource_pool=pool, cancel_event=cancel_event)
        except BenchmarkInterrupted:
            return 130
        except UnsatisfiableResources as exc:
            print(f'Fixed representative resource request is pending: {exc}', file=sys.stderr, flush=True)
            return 75
        except (ResourceStateError, UnsafeContainerCleanup):
            raise
        except RuntimeError as exc:
            errors.append({'profile_id': recipe['profile_id'], 'error': str(exc)})
            print(str(exc), file=sys.stderr, flush=True)
            continue
        summaries.append(summary)
        if not args.plan_only:
            atomic_json(target, merge_profiles(target, {'schema_version': '1.0', 'profiles': [measured]}))
        print(json.dumps(summary, sort_keys=True), flush=True)
        atomic_json(args.results_dir / f'{args.tool}-summary.json', {'plan_only': args.plan_only, 'profiles': summaries, 'errors': errors})
    atomic_json(args.results_dir / f'{args.tool}-summary.json', {'plan_only': args.plan_only, 'profiles': summaries, 'errors': errors})
    if cost_lock is not None:
        cost_lock.close()
    return 1 if errors else 0


if __name__ == '__main__':
    cancelled = threading.Event()
    for signum in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signum, lambda *_: cancelled.set())
    sys.exit(main(cancel_event=cancelled))
