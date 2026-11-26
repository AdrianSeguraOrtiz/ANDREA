"""Measure simulator cost panels with verified, resumable observations.

Existing complete profiles are reused only when their recipe and image identities
match. A simulator's selected profiles enter the catalog atomically after all
their repetitions pass output and dimension validation.
"""

from __future__ import annotations

import argparse
import csv
import fcntl
import hashlib
import json
import math
import subprocess
import sys
import tempfile
import time
from collections import Counter, defaultdict, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager, redirect_stdout
from contextvars import ContextVar
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "wrappers"))
sys.path.insert(0, str(Path(__file__).parent))
from benchmark_support import (
    atomic_json,
    collect_provenance,
    load_script,
    profile_fingerprint,
)

B = load_script(
    Path(__file__).with_name("benchmark_costs.py"), "simulator_extension_benchmark"
)
RESOURCES = load_script(
    ROOT / "wrappers/inference_tools/scripts/shared/cost_resources.py",
    "andrea_simulator_cost_resources",
)
VALIDATION_DESIGN = B.DEFAULT_COST_PROFILES_DIR / "validation" / "osaka.json"
CURRENT_LEASE = ContextVar("simulator_cost_lease", default=None)
MEASUREMENT_SEED = ContextVar("simulator_cost_hash_seed", default=None)


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def runner_fingerprint():
    return hashlib.sha256(
        Path(__file__).read_bytes()
        + b"\0"
        + Path(__file__).with_name("verify_dyngen_sampling.R").read_bytes()
    ).hexdigest()


def read(path):
    return json.loads(path.read_text())


def output_hashes(folder):
    output = (folder / "out").resolve()
    hashes = {}
    for path in sorted(output.rglob("*")):
        if not path.is_file():
            continue
        if not path.resolve().is_relative_to(output):
            raise ValueError(f"Observation output escapes its directory: {path}")
        hashes[path.relative_to(output).as_posix()] = digest(path)
    if not hashes:
        raise ValueError(f"Observation output inventory is empty: {folder}")
    return hashes


def measurement_input_hashes(folder):
    request = folder / "request" / "simulator-run-request.json"
    files = [request] if request.is_file() else []
    files.extend(
        path for path in sorted((folder / "inputs").rglob("*")) if path.is_file()
    )
    if any(not path.resolve().is_relative_to(folder.resolve()) for path in files):
        raise ValueError(f"Observation input escapes its directory: {folder}")
    return {path.relative_to(folder).as_posix(): digest(path) for path in files}


def verify_observation(folder, identity):
    """Do not silently retry failed runs or reuse outputs from another recipe."""
    record = read(folder / "observation.json")
    if record.get("identity") != identity:
        raise ValueError(f"Observation identity changed: {folder}")
    if record.get("status") != "ok":
        raise ValueError(f"Previous unsuccessful observation retained: {folder}")
    if (
        "input_sha256" in record
        and measurement_input_hashes(folder) != record["input_sha256"]
    ):
        raise ValueError(f"Observation input inventory changed: {folder}")
    if not record.get("output_sha256"):
        raise ValueError(f"Observation output inventory is empty: {folder}")
    for name, expected in record["output_sha256"].items():
        path = (folder / "out" / name).resolve()
        if (
            Path(name).is_absolute()
            or not path.is_relative_to((folder / "out").resolve())
            or not path.is_file()
            or digest(path) != expected
        ):
            raise ValueError(f"Observation output changed: {path}")
    if output_hashes(folder) != record["output_sha256"]:
        raise ValueError(f"Observation output inventory changed: {folder}")
    return record


def reuse_observation(folder, identity, profile, size, revalidate_from=()):
    """Explicit validation-only migration; execution identity must not change."""
    previous = read(folder / "observation.json")
    old_identity = previous.get("identity", {})
    if old_identity == identity:
        record = verify_observation(folder, identity)
        validate_dimensions(folder, profile, size, image_id=identity["image_id"])
        return record
    if (
        old_identity.get("runner_sha256") not in revalidate_from
        or {**old_identity, "runner_sha256": identity["runner_sha256"]} != identity
    ):
        raise ValueError(f"Observation identity changed: {folder}")
    verify_observation(folder, old_identity)
    validation = validate_dimensions(
        folder, profile, size, image_id=identity["image_id"]
    )
    # A validator must not modify evidence. Retain the original receipt and
    # every measured duration rather than pretending to have executed again.
    verify_observation(folder, old_identity)
    archive = folder / f"observation.validation-{old_identity['runner_sha256']}.json"
    if archive.exists() and read(archive) != previous:
        raise ValueError(f"Conflicting original validation receipt: {archive}")
    atomic_json(archive, previous)
    record = {
        **previous,
        "identity": identity,
        "validation": validation,
        "revalidated_from": {"receipt": archive.name, "sha256": digest(archive)},
    }
    atomic_json(folder / "observation.json", record)
    return record


def complete_profile(previous, profile, identity):
    """A count alone cannot prove that every requested geometry was measured."""
    if (
        not previous
        or previous.get("benchmark_config", {}).get("extension_identity") != identity
    ):
        return False
    dimensions = profile.dimension_profile
    expected = {
        (
            size.genes,
            size.cells,
            dimensions["group_count"],
            dimensions["population_count"],
            threads,
            float(ram_gb),
        )
        for size in profile.sizes
        for threads in resource_levels(identity["threads"])
        for ram_gb in resource_levels(identity["ram_gb"])
    }
    if len(expected) != len(profile.sizes) * len(
        resource_levels(identity["threads"])
    ) * len(resource_levels(identity["ram_gb"])):
        raise ValueError("Benchmark size grid contains duplicate points.")
    points = previous.get("runtime_points", [])
    actual = {
        (
            point["genes"],
            point["cells"],
            point["groups"],
            point["population_count"],
            point["threads"],
            float(point["ram_gb"]),
        )
        for point in points
    }
    repeats = identity["repeats"]
    return (
        actual == expected
        and len(points) == len(expected)
        and all(
            point["status"] == "ok"
            and point["repeats_ok"] == point["repeats_total"] == repeats
            and point["repeats_failed"] == 0
            and point["ok_rate"] == 1
            and not any(point["failure_breakdown"].values())
            and all(
                isinstance(point.get(key), (int, float))
                and math.isfinite(point[key])
                and point[key] > 0
                for key in ["seconds_p50", "seconds_p90"]
            )
            for point in points
        )
    )


def publish_profiles(cost_path, updates):
    """Merge all validated profiles under one lock, including the first cost."""
    from jsonschema import Draft202012Validator

    lock_root = Path(tempfile.gettempdir()) / "andrea-simulator-cost-locks"
    lock_root.mkdir(exist_ok=True)
    lock_name = hashlib.sha256(str(cost_path.resolve()).encode()).hexdigest() + ".lock"
    with (lock_root / lock_name).open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        current = read(cost_path) if cost_path.exists() else {"profiles": []}
        profiles = {item["profile_id"]: item for item in current["profiles"]}
        if len(profiles) != len(current["profiles"]) or any(
            profiles.get(new["profile_id"]) != previous for new, previous in updates
        ):
            raise ValueError(
                "The measured cost profile changed concurrently; refusing to overwrite it."
            )
        profiles.update((new["profile_id"], new) for new, _ in updates)
        current = B.make_cost_payload(profile_entries=list(profiles.values()))
        Draft202012Validator(
            read(
                ROOT
                / "andrea/catalog_simulation_data_tools/schemas/simulatorcost.schema.json"
            )
        ).validate(current)
        atomic_json(cost_path, current)
    return current


def verify_dyngen_sampling(folder, image_id):
    if not image_id or not image_id.startswith("sha256:"):
        raise ValueError(
            "Native dyngen validation requires the measured immutable image ID"
        )
    script = Path(__file__).with_name("verify_dyngen_sampling.R").resolve()
    name = validation_container_name(folder)
    command = [
        "docker",
        "run",
        "--rm",
        "--name",
        name,
        "--network",
        "none",
        "--cpus",
        "1",
        "--memory",
        "8g",
        "-v",
        f"{(folder / 'out').resolve()}:/evidence:ro",
        "-v",
        f"{script}:/verify.R:ro",
        "--entrypoint",
        "Rscript",
        image_id,
        "/verify.R",
        "/evidence",
    ]
    try:
        result = B.run_cmd(command, timeout_s=120)
    except subprocess.TimeoutExpired:
        verify_worker_exit(folder, "dyngen")
        raise
    if result.returncode:
        raise ValueError(
            f"Native dyngen sampling verification failed: {result.stderr[-3000:]}"
        )
    return json.loads(result.stdout)


def validate_dimensions(folder, profile, size, *, image_id=None):
    from andrea.core.commands.generate_data.output_validation import (
        validate_simulator_output_package,
    )
    from jsonschema import Draft202012Validator

    manifest = read(folder / "out/simulator-output-manifest.json")
    schema = read(
        ROOT
        / "andrea/catalog_simulation_data_tools/schemas/simulator-output-manifest.schema.json"
    )
    Draft202012Validator(schema).validate(manifest)
    validation = validate_simulator_output_package(
        stage_dir=folder / "out",
        dataset_id=profile.profile_id,
        data_axes=profile.data_axes,
        truth_requirements=profile.truth_requirements,
        simulator_manifest=manifest,
    )
    actual = validation["expression"]
    gene_semantics = "exported_genes"
    cell_semantics = "exported_columns"
    if getattr(profile, "simulator_id", None) == "dyngen":
        # dyngen allocates at least one TF to each backbone module. A requested
        # TF budget below that minimum is expanded by the native simulator;
        # even the number of modules can depend on the seed. The calibration
        # coordinate is the requested budget, never a false output shape.
        params = B.apply_dimensions_to_params(
            base_params=profile.params,
            dimension_profile=profile.dimension_profile,
            size=size,
        )
        tf_ids = (
            (folder / "out" / manifest["extras"]["tf_list"]).read_text().splitlines()
        )
        requested_tfs = params["num_tfs"] or 0
        if (
            requested_tfs + params["num_targets"] + params["num_hks"] != size.genes
            or len(set(tf_ids)) != len(tf_ids)
            or len(tf_ids) < requested_tfs
            or actual["genes"]
            != len(tf_ids) + params["num_targets"] + params["num_hks"]
        ):
            raise ValueError(
                "Dyngen exported gene count violates its TF/target/housekeeping allocation"
            )
        gene_semantics = "requested_gene_budget"
        if params.get("experiment_params", {}).get("kind") == "snapshot":
            native = verify_dyngen_sampling(folder, image_id)
            if (
                native["kind"] != "snapshot"
                or native["requested_cells"] != size.cells
                or native["observed_cells"] != actual["columns"]
                or native["expected_cells"] != actual["columns"]
                or not native["expression_matches_native"]
                or native["dropped_cells"] != size.cells - actual["columns"]
                or not 0 < actual["columns"] <= size.cells
            ):
                raise ValueError(
                    "Dyngen exported cells violate its verified native allocation"
                )
            cell_semantics = "requested_cell_budget"
            validation["native_sampling"] = native
            validation["warnings"] = []
            if native["missing_segments"]:
                validation["warnings"].append(
                    "Native trajectories do not cover every backbone segment."
                )
            if native["dropped_cells"]:
                validation["warnings"].append(
                    f"Native snapshot sampling returned {actual['columns']} of {size.cells} requested cells; "
                    "singleton branches were omitted. This is not full requested cell coverage."
                )
    if (cell_semantics == "exported_columns" and actual["columns"] != size.cells) or (
        gene_semantics == "exported_genes" and actual["genes"] != size.genes
    ):
        raise ValueError(
            f"Requested {size.genes}x{size.cells}, produced {actual['genes']}x{actual['columns']}"
        )
    validation["dimension_semantics"] = {
        "genes": gene_semantics,
        "cells": cell_semantics,
    }
    validation["requested_dimensions"] = {"genes": size.genes, "columns": size.cells}
    missing = [
        name
        for name in getattr(profile, "effective_extras", ())
        if not manifest.get("extras", {}).get(name)
    ]
    if missing:
        raise ValueError(f"Requested extras were not generated: {missing}")
    expected_groups = getattr(profile, "dimension_profile", {}).get("group_count", 0)
    groups_path = manifest.get("extras", {}).get("groups")
    if groups_path:
        with (folder / "out" / groups_path).open(newline="") as stream:
            groups = {row["cluster"] for row in csv.DictReader(stream, delimiter="\t")}
        if expected_groups and len(groups) != expected_groups:
            raise ValueError(
                f"Requested {expected_groups} groups, produced {len(groups)}"
            )
        validation["observed_groups"] = len(groups)
    return validation


def validation_container_name(work):
    return B.docker_container_name(simulator_id="dyngen", workdir=work) + "_verify"


@contextmanager
def measurement_commands():
    """Install a single dispatcher. Worker-local options cannot leak between fits."""
    run_command = B.run_cmd

    def command(args, **options):
        if args[:2] == ["docker", "run"]:
            flags = []
            lease = CURRENT_LEASE.get()
            if lease is not None:
                cpus = lease.cpus[:1] if "--entrypoint" in args else lease.cpus
                flags.extend(["--cpuset-cpus", ",".join(map(str, cpus))])
            seed = MEASUREMENT_SEED.get()
            if seed is not None:
                flags.extend(["-e", f"PYTHONHASHSEED={seed}"])
            args = [*args[:2], *flags, *args[2:]]
        return run_command(args, **options)

    with patch.object(B, "run_cmd", command):
        yield


def run_measurement(**kwargs):
    # The public generate backend also fixes the BoolODE hash seed.
    seed = kwargs["seed"] if kwargs["simulator_id"] == "boolode" else None
    token = MEASUREMENT_SEED.set(seed)
    try:
        return B.run_container_once(**kwargs)
    finally:
        MEASUREMENT_SEED.reset(token)


def parse_resources(value):
    try:
        levels = sorted({int(item) for item in value.split(",")})
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            "Pass comma-separated positive integers"
        ) from exc
    if not levels or levels[0] < 1:
        raise argparse.ArgumentTypeError("Pass comma-separated positive integers")
    return levels[0] if len(levels) == 1 else levels


def resource_levels(value):
    return [value] if isinstance(value, int) else value


def resources_for_target(target, args):
    threads = B.filter_threads_for_simulator(
        simulator_id=target.simulator_id,
        spec=target.spec,
        requested_threads=resource_levels(args.threads),
    )
    return threads, resource_levels(args.ram_gb)


def measurement_hardware_id(environment):
    fields = (
        "platform",
        "cpu_model",
        "logical_cpus",
        "host_memory_bytes",
        "docker_server",
    )
    payload = {key: environment[key] for key in fields}
    return hashlib.sha256(json.dumps(payload, sort_keys=True).encode()).hexdigest()


def validation_settings(args, parser):
    if args.validation_case is None:
        if args.prediction_plan is not None:
            parser.error("--prediction-plan requires --validation-case")
        args.threads = 1 if args.threads is None else args.threads
        args.ram_gb = 8 if args.ram_gb is None else args.ram_gb
        args.repeats = 3 if args.repeats is None else args.repeats
        args.seed = 12345 if args.seed is None else args.seed
        args.timeout = 1800 if args.timeout is None else args.timeout
        return None
    if (
        args.profile
        or args.simulator
        or args.revalidate_from_runner
        or any(
            value is not None
            for value in (
                args.threads,
                args.ram_gb,
                args.repeats,
                args.seed,
                args.timeout,
            )
        )
    ):
        parser.error(
            "--validation-case already fixes profile, resources, repeats, seed and deadline"
        )
    design_bytes = VALIDATION_DESIGN.read_bytes()
    design = json.loads(design_bytes)
    matches = [case for case in design["cases"] if case["id"] == args.validation_case]
    if len(matches) != 1:
        parser.error(f"Unknown validation case: {args.validation_case}")
    case = matches[0]
    args.simulator = [case["simulator_id"]]
    args.profile = [f"{case['simulator_id']}:{case['profile_id']}"]
    args.threads, args.ram_gb = case["threads"], case["ram_gb"]
    args.repeats, args.seed, args.timeout = (
        design["repetitions"],
        case["seed"],
        design["timeout_seconds"],
    )
    return {
        **case,
        "design_sha256": hashlib.sha256(design_bytes).hexdigest(),
        "max_relative_error": design["max_relative_error"],
        "min_planning_coverage": design["min_planning_coverage"],
    }


def validate_frozen_prediction(path, case, size):
    from validate_cost_predictions import artifact, identity, positive

    plan_bytes = path.read_bytes()
    plan = json.loads(plan_bytes)
    matches = [row for row in plan.get("cases", []) if row.get("id") == case["id"]]
    if (
        plan.get("schema_version") != 1
        or not plan.get("training_observations")
        or len(matches) != 1
    ):
        raise ValueError(
            "Frozen prediction plan must include training evidence and this validation case"
        )
    forecast = matches[0]
    stratum = forecast["identity"]
    identity(stratum)
    dimensions = forecast["dimensions"]
    typical = forecast["predicted_typical_seconds"]
    planning = forecast["predicted_planning_seconds"]
    if (
        forecast["kind"] != case["kind"]
        or stratum["profile_id"] != case["profile_id"]
        or stratum["params_sha256"] != case["calibration_profile_sha256"]
        or stratum["threads"] != case["threads"]
        or stratum["ram_gb"] != case["ram_gb"]
        or dimensions.get("genes") != size.genes
        or dimensions.get("columns", dimensions.get("cells")) != size.cells
        or forecast["max_relative_error"] != case["max_relative_error"]
        or forecast["min_planning_coverage"] != case["min_planning_coverage"]
        or not positive(typical)
        or not positive(planning)
        or planning < typical
    ):
        raise ValueError(
            "Frozen prediction differs from the registered validation case"
        )
    artifact(plan["cost"], path.parent)
    artifact(plan["estimator"], path.parent)
    return hashlib.sha256(plan_bytes).hexdigest(), stratum


def benchmark_plan(targets, args):
    profiles = []
    for target in targets:
        threads, memory = resources_for_target(target, args)
        for profile in target.profiles:
            geometries = {(size.genes, size.cells) for size in profile.sizes}
            if not geometries or len(geometries) != len(profile.sizes):
                raise ValueError(
                    "Benchmark size grid must be nonempty and contain no duplicate points."
                )
            profiles.append(
                {
                    "simulator_id": target.simulator_id,
                    "profile_id": profile.profile_id,
                    "sizes": [vars(size) for size in profile.sizes],
                    "runs": len(profile.sizes)
                    * len(threads)
                    * len(memory)
                    * args.repeats,
                    **(
                        {"threads": threads, "ram_gb": memory}
                        if isinstance(args.threads, list)
                        or isinstance(args.ram_gb, list)
                        else {}
                    ),
                    "profile_sha256": profile_fingerprint(
                        profile, root=ROOT, kind="simulation"
                    ),
                    "image_reference": target.spec["docker_image"],
                    "dimension_profile": profile.dimension_profile,
                    "data_axes": profile.data_axes,
                    "truth_requirements": profile.truth_requirements,
                    "resolved_base_params": profile.params,
                }
            )
    if not profiles:
        raise ValueError("No simulator profiles matched the requested selection")
    runs = sum(profile["runs"] for profile in profiles)
    return {
        "schema_version": 1,
        "profiles": profiles,
        "total_runs": runs,
        "resources": {
            "parallel_measurements": (
                "auto"
                if getattr(args, "concurrency", None) == 0
                else getattr(args, "concurrency", None) or 1
            ),
            "threads": args.threads,
            "ram_gb": args.ram_gb,
            "repeats": args.repeats,
        },
        "timeout_seconds_per_run": args.timeout,
        "timeout_budget_seconds": runs * args.timeout,
        "budget_scope": "Sum of native timeout allocations before verified reuse. Concurrent measurements can overlap; setup and output/native validation add time.",
        "seed": args.seed,
    }


def observation_slots(profile, folder, identity):
    threads = resource_levels(identity["threads"])
    memory = resource_levels(identity["ram_gb"])
    for cpu in threads:
        for ram in memory:
            resource_folder = folder
            if len(threads) * len(memory) > 1:
                resource_folder = folder / f"t{cpu}-m{ram}"
            for size in profile.sizes:
                for repeat in range(1, identity["repeats"] + 1):
                    yield (
                        size,
                        resource_folder / f"g{size.genes}-c{size.cells}-r{repeat}",
                        {
                            **identity,
                            "threads": cpu,
                            "ram_gb": ram,
                            "genes": size.genes,
                            "cells": size.cells,
                            "repeat": repeat,
                        },
                    )


def measure_observation(work, identity, profile, size, params, args):
    receipt = work / "observation.json"
    if receipt.exists():
        previous = read(receipt)
        if previous.get("status") in {"timeout", "oom", "error", "validation_failed"}:
            if previous.get("identity") != identity:
                raise ValueError(f"Observation identity changed: {work}")
            if "Container cleanup warning" in (previous.get("error") or ""):
                raise RuntimeError(f"Container cleanup requires verification: {work}")
            return previous
        return reuse_observation(
            work, identity, profile, size, args.revalidate_from_runner
        )
    if work.exists() and any(work.iterdir()):
        raise RuntimeError(
            f"Interrupted observation retained; inspect before retry: {work}"
        )
    work.mkdir(parents=True, exist_ok=True)
    record = {
        "identity": identity,
        "status": "running",
        "run_id": uuid4().hex,
        "role": (
            "validation" if getattr(args, "validation_case", None) else "calibration"
        ),
        **{
            key: identity[key]
            for key in ("genes", "cells", "repeat", "threads", "ram_gb")
        },
        "groups": profile.dimension_profile["group_count"],
        "population_count": profile.dimension_profile["population_count"],
    }
    lease = CURRENT_LEASE.get()
    if lease is not None:
        record["resource_lease"] = {
            "lease_id": lease.lease_id,
            "cpus": list(lease.cpus),
            "blocked_cpus": lease.context["blocked_cpus"],
        }
    atomic_json(receipt, record)
    print(
        profile.simulator_id,
        profile.profile_id,
        size,
        identity["threads"],
        identity["ram_gb"],
        identity["repeat"],
        flush=True,
    )
    status, seconds, byte_count, memory, error = run_measurement(
        image_tag=identity["image_id"],
        workdir=work,
        simulator_id=profile.simulator_id,
        profile=profile,
        params=params,
        threads=identity["threads"],
        ram_gb=identity["ram_gb"],
        seed=identity["seed"],
        timeout_s=identity["timeout"],
    )
    if status == "ok" and seconds > identity["timeout"]:
        status, error = (
            "timeout",
            f"Measured wall time exceeded {identity['timeout']}s.",
        )
    record.update(
        status=status,
        seconds=seconds,
        output_bytes=byte_count,
        peak_memory_mb=memory,
        error=error,
        input_sha256=measurement_input_hashes(work),
    )
    if status == "ok":
        try:
            record["validation"] = validate_dimensions(
                work, profile, size, image_id=identity["image_id"]
            )
            record["output_sha256"] = output_hashes(work)
        except Exception as exc:
            record.update(
                status="error",
                error=f"Output validation failed: {type(exc).__name__}: {exc}",
            )
    atomic_json(receipt, record)
    if "Container cleanup warning" in (record["error"] or ""):
        raise RuntimeError(f"Container cleanup requires verification: {work}")
    return record


def verify_worker_exit(work, simulator_id):
    """Keep the lease if either of this observation's containers could still run."""
    name = B.docker_container_name(simulator_id=simulator_id, workdir=work)
    owned = {name}
    if simulator_id == "dyngen":
        owned.add(validation_container_name(work))
    filters = [
        value for item in sorted(owned) for value in ("--filter", f"name=^/{item}$")
    ]
    command = ["docker", "ps", *filters, "--format", "{{.Names}}"]
    for attempt in range(2):
        result = B.run_cmd(command, timeout_s=15)
        if result.returncode:
            raise RuntimeError(
                f"Cannot verify container exit at {work}: {result.stderr}"
            )
        running = set(result.stdout.splitlines())
        if not running:
            return
        if running <= owned and attempt == 0:
            B.run_cmd(["docker", "rm", "-f", *sorted(running)], timeout_s=30)
            continue
        raise RuntimeError(f"Cannot verify container exit at {work}: {running}")


def profile_observations(profile, folder, identity, parameters, args, pool):
    slots = observation_slots(profile, folder, identity)

    def measure(slot):
        size, work, run_identity = slot
        return measure_observation(
            work, run_identity, profile, size, parameters[size.genes, size.cells], args
        )

    if pool is None:
        for slot in slots:
            yield measure(slot)
        return

    def measure_with_lease(slot, lease):
        token = CURRENT_LEASE.set(lease)
        try:
            return measure(slot)
        finally:
            CURRENT_LEASE.reset(token)
            verify_worker_exit(slot[1], profile.simulator_id)
            lease.release()

    pending = defaultdict(deque)
    native_validation_ram = (
        8
        if profile.simulator_id == "dyngen"
        and profile.params.get("experiment_params", {}).get("kind") == "snapshot"
        else 0
    )
    for slot in slots:
        requested_ram = max(slot[2]["ram_gb"], native_validation_ram)
        pending[slot[2]["threads"], requested_ram].append(slot)
    active = set()
    # Try each distinct request once when resources are busy. Repeatedly
    # probing all observations would contend on the shared registry lock.
    with ThreadPoolExecutor(max_workers=args.worker_limit) as executor:
        while active or pending:
            for resources in sorted(pending, key=lambda item: (-item[0], item[1])):
                queue = pending[resources]
                while queue and len(active) < args.worker_limit:
                    lease = pool.reserve(*resources)
                    if lease is None:
                        break
                    try:
                        active.add(
                            executor.submit(measure_with_lease, queue.popleft(), lease)
                        )
                    except BaseException:
                        lease.release()
                        raise
                if not queue:
                    del pending[resources]
            if active:
                done, active = wait(active, timeout=1, return_when=FIRST_COMPLETED)
                for future in done:
                    yield future.result()
            elif pending:
                time.sleep(1)


def measured_profile(profile, records, identity, provenance, args):
    dimension_semantics = records[0]["validation"]["dimension_semantics"]
    if any(
        record["validation"]["dimension_semantics"] != dimension_semantics
        for record in records
    ):
        raise ValueError(f"Inconsistent measured dimensions in {profile.profile_id}")
    config = B.build_benchmark_config(
        simulator_id=profile.simulator_id,
        profile=profile,
        sizes=list(profile.sizes),
        threads=resource_levels(identity["threads"]),
        ram_gb=resource_levels(identity["ram_gb"]),
        args=args,
    )
    config.update(
        provenance=provenance,
        profile_sha256=identity["profile_sha256"],
        extension_identity=identity,
        dimension_semantics=dimension_semantics,
    )
    points = B.aggregate_runtime_points(profile=profile, all_runs=records)
    by_coordinate = {}
    coordinate_keys = ("genes", "cells", "threads", "ram_gb")
    for record in records:
        coordinate = tuple(record[key] for key in coordinate_keys)
        by_coordinate.setdefault(coordinate, []).append(record)
    for point in points:
        matching = by_coordinate[tuple(point[key] for key in coordinate_keys)]
        feature = point["feature_vector"]
        feature["dimension_semantics"] = dimension_semantics
        feature["observed_dimensions"] = [
            {key: r["validation"]["expression"][key] for key in ("genes", "columns")}
            for r in matching
        ]
        if dimension_semantics["cells"] == "requested_cell_budget":
            feature["native_sampling"] = [
                r["validation"]["native_sampling"] for r in matching
            ]
        feature["validation_warnings"] = sorted(
            {
                warning
                for r in matching
                for warning in r["validation"].get("warnings", [])
            }
        )
    return B.make_cost_profile_entry(
        profile_id=profile.profile_id, benchmark_config=config, runtime_points=points
    )


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--profile", action="append", default=[], help="SIMULATOR:PROFILE_ID"
    )
    parser.add_argument(
        "--simulator",
        action="append",
        default=[],
        help="Measure all registered profiles for this simulator",
    )
    parser.add_argument("--results-dir", type=Path, required=True)
    parser.add_argument(
        "--cost-profiles-dir", type=Path, default=B.DEFAULT_COST_PROFILES_DIR
    )
    parser.add_argument("--threads", type=parse_resources)
    parser.add_argument("--ram-gb", type=parse_resources)
    parser.add_argument("--repeats", type=int)
    parser.add_argument("--seed", type=int)
    parser.add_argument("--timeout", type=int)
    parser.add_argument(
        "--validation-case",
        help="Select a preregistered Osaka holdout without updating costs",
    )
    parser.add_argument(
        "--prediction-plan",
        type=Path,
        help="Frozen cost predictions required to measure a holdout",
    )
    parser.add_argument("--plan-only", action="store_true")
    parser.add_argument(
        "--concurrency",
        type=int,
        help="Run observations with shared CPU/RAM leases. 0 uses detected capacity.",
    )
    parser.add_argument(
        "--max-concurrent-jobs", type=int,
        help="Maximum simultaneous measurements across all cost executors sharing the resource registry.",
    )
    parser.add_argument("--resource-state-dir", type=Path)
    parser.add_argument("--max-cpu", type=int)
    parser.add_argument("--max-ram-gb", type=float)
    parser.add_argument("--cpu-headroom", type=int, default=0)
    parser.add_argument("--ram-headroom-gb", type=float, default=1)
    parser.add_argument("--ram-headroom-fraction", type=float, default=0.1)
    parser.add_argument(
        "--revalidate-from-runner",
        action="append",
        default=[],
        help="Explicitly revalidate successful receipts from this reviewed runner hash; "
        "all execution identity fields and output hashes must still match.",
    )
    args = parser.parse_args(argv)
    if args.max_concurrent_jobs is not None and args.max_concurrent_jobs < 1:
        parser.error("--max-concurrent-jobs must be positive")
    if args.concurrency is not None and args.concurrency < 0:
        parser.error("--concurrency must be nonnegative")
    if args.concurrency is None and (
        args.max_concurrent_jobs is not None
        or args.max_cpu is not None
        or args.max_ram_gb is not None
        or args.resource_state_dir is not None
        or args.cpu_headroom != 0
        or args.ram_headroom_gb != 1
        or args.ram_headroom_fraction != 0.1
    ):
        parser.error("Operational resource options require --concurrency")
    validation_case = validation_settings(args, parser)
    if not args.simulator and not args.profile:
        parser.error("Select --simulator, --profile, or --validation-case")
    if args.timeout < 1 or args.repeats < 3:
        raise ValueError(
            "Positive resources/deadline and at least three repetitions are required."
        )
    targets = B.resolve_simulator_targets(
        selected_simulators=B.select_simulators(
            B.discover_catalog_simulator_dirs(B.DEFAULT_CATALOG_SIMULATORS_ROOT),
            args.simulator,
        ),
        catalog_simulators_root=B.DEFAULT_CATALOG_SIMULATORS_ROOT,
        cost_profiles_dir=args.cost_profiles_dir,
        param_overrides_dir=B.DEFAULT_PARAM_OVERRIDES_DIR,
        default_group_count=2,
        profile_filters=args.profile,
    )
    forecast_hash = None
    forecast_identity = None
    if validation_case:
        (target,) = targets
        (profile,) = target.profiles
        size = B.parse_size(validation_case["size"])
        calibration_hash = profile_fingerprint(profile, root=ROOT, kind="simulation")
        if calibration_hash != validation_case["calibration_profile_sha256"]:
            raise ValueError(f"Calibration recipe changed for {validation_case['id']}")
        if size in profile.sizes:
            raise ValueError(
                f"Validation size appears in the calibration grid for {validation_case['id']}"
            )
        validation_case["resolved_params"] = B._resolve_simulator_params(
            simulator_id=target.simulator_id,
            user_params=B.apply_dimensions_to_params(
                base_params=profile.params,
                dimension_profile=profile.dimension_profile,
                size=size,
            ),
            spec_params=target.spec["params"],
        )
        targets = [replace(target, profiles=(replace(profile, sizes=(size,)),))]
        if args.prediction_plan:
            forecast_hash, forecast_identity = validate_frozen_prediction(
                args.prediction_plan, validation_case, size
            )
        elif not args.plan_only:
            parser.error(
                "--prediction-plan must freeze costs and predictions before measuring a holdout"
            )
    with redirect_stdout(sys.stderr):
        planned = benchmark_plan(targets, args)
    if args.max_concurrent_jobs is not None:
        planned["resources"]["max_concurrent_jobs"] = args.max_concurrent_jobs
    if validation_case:
        planned["validation"] = {
            **validation_case,
            "prediction_plan_sha256": forecast_hash,
        }
    if args.plan_only:
        print(json.dumps(planned, indent=2))
        return 0
    pool = None
    if args.concurrency is not None:
        pool = RESOURCES.ResourcePool(
            args.resource_state_dir or RESOURCES.default_state_dir(),
            max_threads=args.max_cpu,
            max_concurrent_jobs=args.max_concurrent_jobs,
            max_ram_gb=args.max_ram_gb,
            cpu_headroom=args.cpu_headroom,
            ram_headroom_gb=args.ram_headroom_gb,
            ram_headroom_fraction=args.ram_headroom_fraction,
        )
        resources = pool.snapshot()
        if resources["orphaned_leases"]:
            raise RuntimeError("Orphaned cost leases require verified cleanup")
        args.worker_limit = args.concurrency or max(1, resources["cpu_budget"])
    args.results_dir.mkdir(parents=True, exist_ok=True)
    with (args.results_dir / "campaign.lock").open("a") as lock, measurement_commands():
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan_path = args.results_dir / "plan.json"
        if plan_path.exists() and read(plan_path) != planned:
            raise ValueError(
                "Campaign plan changed; retain this evidence and start a new results directory."
            )
        atomic_json(plan_path, planned)
        state = {
            "status": "running",
            "profiles": {},
            "outcomes": {},
            "planned": planned,
        }
        if pool is not None:
            state["executor"] = {
                "concurrency_limit": args.worker_limit,
                "resource_state_dir": str(pool.state_dir.resolve()),
                "policy": resources["policy"],
                "cpu_budget": resources["cpu_budget"],
                "ram_budget_bytes": resources["ram_budget_bytes"],
            }
        atomic_json(args.results_dir / "status.json", state)
        try:
            for target in targets:
                spec = target.spec
                provenance = collect_provenance(
                    root=ROOT,
                    spec_path=target.catalog_simulator_dir / "simulatorspec.json",
                    image=spec["docker_image"],
                    seed=args.seed,
                    source_dir=B.DEFAULT_WRAPPERS_ROOT / target.simulator_id,
                )
                if forecast_identity and any(
                    provenance[key] != forecast_identity[key]
                    for key in ("image_id", "source_sha256")
                ):
                    raise ValueError(
                        "Frozen prediction uses a different immutable image or source"
                    )
                environment_path = (
                    args.results_dir
                    / target.simulator_id
                    / "measurement-environment.json"
                )
                environment = {
                    field: provenance[field]
                    for field in (
                        "image_id",
                        "platform",
                        "cpu_model",
                        "logical_cpus",
                        "host_memory_bytes",
                        "docker_server",
                        "timing_scope",
                    )
                }
                if forecast_identity and forecast_identity[
                    "hardware_id"
                ] != measurement_hardware_id(environment):
                    raise ValueError(
                        "Frozen prediction uses a different measurement hardware stratum"
                    )
                if environment_path.exists() and read(environment_path) != environment:
                    raise ValueError(
                        f"[{target.simulator_id}] Image or timing environment changed. "
                        "Use a new results directory."
                    )
                atomic_json(environment_path, environment)
                threads, memory = resources_for_target(target, args)
                cost_path = target.catalog_simulator_dir / "cost.json"
                existing = (
                    read(cost_path)["profiles"]
                    if not validation_case and cost_path.exists()
                    else []
                )
                profiles_by_id = {p["profile_id"]: p for p in existing}
                updates = []
                target_has_failures = False
                for profile in target.profiles:
                    key = f"{target.simulator_id}:{profile.profile_id}"
                    previous = profiles_by_id.get(profile.profile_id)
                    identity = {
                        "profile_sha256": profile_fingerprint(
                            profile, root=ROOT, kind="simulation"
                        ),
                        "image_id": provenance["image_id"],
                        "spec_sha256": provenance["spec_sha256"],
                        "seed": args.seed,
                        "threads": threads[0] if len(threads) == 1 else threads,
                        "ram_gb": memory[0] if len(memory) == 1 else memory,
                        "repeats": args.repeats,
                        "timeout": args.timeout,
                        "runner_sha256": runner_fingerprint(),
                        "support_sha256": digest(
                            ROOT / "wrappers/benchmark_support.py"
                        ),
                        "validation_sha256": hashlib.sha256(
                            b"\0".join(
                                path.read_bytes()
                                for path in [
                                    ROOT
                                    / "andrea/core/commands/generate_data/output_validation.py",
                                    ROOT
                                    / "andrea/catalog_simulation_data_tools/schemas/simulator-output-manifest.schema.json",
                                ]
                            )
                        ).hexdigest(),
                        "build_context_sha256": provenance["build_context_sha256"],
                    }
                    if validation_case:
                        identity.update(
                            profile_id=validation_case["profile_id"],
                            params_sha256=validation_case["calibration_profile_sha256"],
                            prediction_plan_sha256=forecast_hash,
                            source_sha256=provenance["source_sha256"],
                            hardware_id=measurement_hardware_id(environment),
                        )
                    folder = args.results_dir / target.simulator_id / profile.profile_id
                    parameters = {
                        (size.genes, size.cells): B._resolve_simulator_params(
                            simulator_id=target.simulator_id,
                            user_params=B.apply_dimensions_to_params(
                                base_params=profile.params,
                                dimension_profile=profile.dimension_profile,
                                size=size,
                            ),
                            spec_params=spec["params"],
                        )
                        for size in profile.sizes
                    }
                    records = []
                    current_outcomes = Counter()
                    state.update(
                        current=key, completed_observations=0, current_outcomes={}
                    )
                    atomic_json(args.results_dir / "status.json", state)
                    for record in profile_observations(
                        profile, folder, identity, parameters, args, pool
                    ):
                        records.append(record)
                        current_outcomes[record["status"]] += 1
                        state.update(
                            completed_observations=len(records),
                            current_outcomes=dict(current_outcomes),
                        )
                        atomic_json(args.results_dir / "status.json", state)
                    state["outcomes"][key] = dict(current_outcomes)
                    if any(record["status"] != "ok" for record in records):
                        state["profiles"][key] = "incomplete_coverage"
                        target_has_failures = True
                    elif validation_case:
                        state["profiles"][key] = "validation_measured"
                    elif complete_profile(previous, profile, identity):
                        state["profiles"][key] = "reused_complete"
                    else:
                        records.sort(
                            key=lambda r: tuple(
                                r[k]
                                for k in (
                                    "threads",
                                    "ram_gb",
                                    "genes",
                                    "cells",
                                    "repeat",
                                )
                            )
                        )
                        updates.append(
                            (
                                measured_profile(
                                    profile, records, identity, provenance, args
                                ),
                                previous,
                            )
                        )
                        state["profiles"][key] = "validated"
                    atomic_json(args.results_dir / "status.json", state)
                if updates and not target_has_failures:
                    if not args.profile:
                        from validate_simulator_costs import calibration_coverage

                        proposed = [measured for measured, _ in updates] + [
                            profiles_by_id[p.profile_id]
                            for p in target.profiles
                            if state["profiles"][
                                f"{target.simulator_id}:{p.profile_id}"
                            ]
                            == "reused_complete"
                        ]
                        coverage = calibration_coverage(
                            {"profiles": proposed},
                            {p.profile_id: p for p in target.profiles},
                        )
                        if not coverage["calibration_adequate_for_planned_range"]:
                            raise RuntimeError(
                                f"[{target.simulator_id}] measured panel lacks coverage"
                            )
                    publish_profiles(cost_path, updates)
                    for measured, _ in updates:
                        state["profiles"][
                            f"{target.simulator_id}:{measured['profile_id']}"
                        ] = "completed"
            if "incomplete_coverage" in state["profiles"].values():
                raise RuntimeError(
                    "Some simulator profiles have unsuccessful observations retained in evidence."
                )
            state["status"] = "completed"
        except BaseException as exc:
            state.update(status="failed", error=f"{type(exc).__name__}: {exc}")
            raise
        finally:
            atomic_json(args.results_dir / "status.json", state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
