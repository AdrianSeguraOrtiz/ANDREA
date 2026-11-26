"""Resumption must not hide changed, failed, or dimensionally false evidence."""

import importlib.util
import importlib.machinery
import copy
import json
import sys
from collections import Counter
from contextlib import contextmanager
from pathlib import Path
from threading import Barrier
from types import ModuleType, SimpleNamespace

import pytest


def _extension_namespace(name):
    return (
        name == "shared"
        or name.startswith("shared.")
        or name
        in {
            "benchmark_support",
            "simulator_extension_benchmark",
            "simcost_extension_tests",
        }
    )


@contextmanager
def _isolated_extension():
    """Standalone maintenance scripts must not share imports with other tests."""
    path = (
        Path(__file__).resolve().parents[3]
        / "wrappers/simulation_data_tools/scripts/extend_cost_profiles.py"
    )
    previous_path = list(sys.path)
    previous_modules = {
        name: module
        for name, module in sys.modules.items()
        if _extension_namespace(name)
    }
    try:
        for name in previous_modules:
            del sys.modules[name]
        spec = importlib.util.spec_from_file_location("simcost_extension_tests", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        yield module
    finally:
        sys.path[:] = previous_path
        for name in list(sys.modules):
            if _extension_namespace(name):
                del sys.modules[name]
        sys.modules.update(previous_modules)


@pytest.fixture
def extension():
    with _isolated_extension() as module:
        yield module


@pytest.mark.parametrize("fail_import", [False, True])
def test_extension_import_isolates_and_restores_foreign_script_modules(
    monkeypatch, fail_import
):
    foreign = ModuleType("shared")
    foreign.__path__ = [
        str(
            Path(__file__).resolve().parents[3]
            / "wrappers/inference_tools/scripts/shared"
        )
    ]
    child = ModuleType("shared.catalog")
    partial = ModuleType("simulator_extension_benchmark")
    monkeypatch.setitem(sys.modules, "shared", foreign)
    monkeypatch.setitem(sys.modules, "shared.catalog", child)
    monkeypatch.setitem(sys.modules, "simulator_extension_benchmark", partial)
    before_path = list(sys.path)
    before_modules = {
        name: module
        for name, module in sys.modules.items()
        if _extension_namespace(name)
    }
    if fail_import:
        execute = importlib.machinery.SourceFileLoader.exec_module

        def interrupted_import(loader, module):
            if module.__name__ == "simulator_extension_benchmark":
                sys.path.insert(0, "partial-import-path")
                raise ImportError("Intentional interrupted benchmark import")
            return execute(loader, module)

        monkeypatch.setattr(
            importlib.machinery.SourceFileLoader, "exec_module", interrupted_import
        )
        with pytest.raises(ImportError, match="Intentional interrupted"):
            with _isolated_extension():
                pytest.fail("The benchmark import should have failed")
    else:
        with _isolated_extension() as module:
            assert module.B is not partial
            assert callable(module.B.resolve_simulator_targets)
            assert (
                "simulation_data_tools/scripts/shared" in sys.modules["shared"].__file__
            )
            assert "shared.catalog_simulators" in sys.modules
    assert sys.path == before_path
    after_modules = {
        name: module
        for name, module in sys.modules.items()
        if _extension_namespace(name)
    }
    assert after_modules == before_modules


def test_reuse_requires_unchanged_successful_outputs(extension, tmp_path):
    (tmp_path / "out").mkdir()
    data = tmp_path / "out/expression.tsv"
    data.write_text("gene\tc1\nA\t1\n")
    identity = {"seed": 123, "image_id": "frozen"}
    record = {
        "identity": identity,
        "status": "ok",
        "output_sha256": {"expression.tsv": extension.digest(data)},
    }
    (tmp_path / "observation.json").write_text(json.dumps(record))
    assert extension.verify_observation(tmp_path, identity) == record
    with pytest.raises(ValueError, match="identity changed"):
        extension.verify_observation(tmp_path, {**identity, "seed": 124})
    data.write_text("gene\tc1\nA\t2\n")
    with pytest.raises(ValueError, match="output changed"):
        extension.verify_observation(tmp_path, identity)
    record["status"] = "error"
    (tmp_path / "observation.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="unsuccessful"):
        extension.verify_observation(tmp_path, identity)


def test_dimension_mismatch_cannot_be_published(extension, monkeypatch, tmp_path):
    import jsonschema
    from andrea.core.commands.generate_data import output_validation

    (tmp_path / "out").mkdir()
    (tmp_path / "out/simulator-output-manifest.json").write_text("{}")
    monkeypatch.setattr(
        jsonschema.Draft202012Validator, "validate", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        output_validation,
        "validate_simulator_output_package",
        lambda **kwargs: {"expression": {"genes": 3, "columns": 28}},
    )
    profile = SimpleNamespace(profile_id="boolode", data_axes={}, truth_requirements={})
    with pytest.raises(ValueError, match="Requested 3x4, produced 3x28"):
        extension.validate_dimensions(
            tmp_path, profile, SimpleNamespace(genes=3, cells=4)
        )
    assert (
        extension.validate_dimensions(
            tmp_path, profile, SimpleNamespace(genes=3, cells=28)
        )["expression"]["columns"]
        == 28
    )


def test_dyngen_budget_requires_verified_actual_tf_and_gene_counts(
    extension, monkeypatch, tmp_path
):
    import jsonschema
    from andrea.core.commands.generate_data import output_validation

    (tmp_path / "out/extras").mkdir(parents=True)
    (tmp_path / "out/simulator-output-manifest.json").write_text(
        json.dumps({"extras": {"tf_list": "extras/tf_list.txt"}})
    )
    tf_path = tmp_path / "out/extras/tf_list.txt"
    tf_path.write_text("TF1\nTF2\nTF3\nTF4\n")
    monkeypatch.setattr(
        jsonschema.Draft202012Validator, "validate", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        output_validation,
        "validate_simulator_output_package",
        lambda **kwargs: {"expression": {"genes": 9, "columns": 20}},
    )
    monkeypatch.setattr(
        extension.B,
        "apply_dimensions_to_params",
        lambda **kwargs: {"num_tfs": 2, "num_targets": 3, "num_hks": 2},
    )
    profile = SimpleNamespace(
        simulator_id="dyngen",
        profile_id="budget",
        data_axes={},
        truth_requirements={},
        dimension_profile={},
        params={},
    )
    result = extension.validate_dimensions(
        tmp_path, profile, SimpleNamespace(genes=7, cells=20)
    )
    assert result["dimension_semantics"]["genes"] == "requested_gene_budget"
    assert result["requested_dimensions"]["genes"] == 7
    assert result["expression"]["genes"] == 9
    with pytest.raises(ValueError, match="produced 9x20"):
        extension.validate_dimensions(
            tmp_path, profile, SimpleNamespace(genes=7, cells=30)
        )
    tf_path.write_text("TF1\nTF2\nTF3\n")
    with pytest.raises(ValueError, match="TF/target/housekeeping"):
        extension.validate_dimensions(
            tmp_path, profile, SimpleNamespace(genes=7, cells=20)
        )


def test_dyngen_cell_budget_requires_native_proof_and_keeps_coverage_warning(
    extension, monkeypatch, tmp_path
):
    import jsonschema
    from andrea.core.commands.generate_data import output_validation

    (tmp_path / "out").mkdir()
    (tmp_path / "out/tfs.txt").write_text("TF1\nTF2\n")
    (tmp_path / "out/simulator-output-manifest.json").write_text(
        json.dumps({"extras": {"tf_list": "tfs.txt"}})
    )
    monkeypatch.setattr(
        jsonschema.Draft202012Validator, "validate", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        output_validation,
        "validate_simulator_output_package",
        lambda **kwargs: {"expression": {"genes": 7, "columns": 32}},
    )
    monkeypatch.setattr(
        extension.B,
        "apply_dimensions_to_params",
        lambda **kwargs: {
            "num_tfs": 2,
            "num_targets": 3,
            "num_hks": 2,
            "experiment_params": {"kind": "snapshot"},
        },
    )
    proof = dict(
        kind="snapshot",
        requested_cells=40,
        observed_cells=32,
        expected_cells=32,
        dropped_cells=8,
        missing_segments=1,
        expression_matches_native=True,
    )
    monkeypatch.setattr(
        extension, "verify_dyngen_sampling", lambda *args: copy.deepcopy(proof)
    )
    profile = SimpleNamespace(
        simulator_id="dyngen",
        profile_id="budget",
        data_axes={},
        truth_requirements={},
        dimension_profile={},
        params={},
    )
    size = SimpleNamespace(genes=7, cells=40)
    result = extension.validate_dimensions(
        tmp_path, profile, size, image_id="sha256:measured"
    )
    assert result["dimension_semantics"]["cells"] == "requested_cell_budget"
    assert result["native_sampling"] == proof
    assert result["requested_dimensions"]["columns"] == 40
    assert result["expression"]["columns"] == 32
    assert len(result["warnings"]) == 2
    for key, value in [
        ("expected_cells", 40),
        ("observed_cells", 40),
        ("dropped_cells", 0),
        ("requested_cells", 32),
        ("expression_matches_native", False),
        ("kind", "synchronised"),
    ]:
        previous = proof[key]
        proof[key] = value
        with pytest.raises(ValueError, match="verified native allocation"):
            extension.validate_dimensions(
                tmp_path, profile, size, image_id="sha256:measured"
            )
        proof[key] = previous


def test_explicit_revalidation_keeps_measurement_and_old_receipt(
    extension, monkeypatch, tmp_path
):
    (tmp_path / "out").mkdir()
    (tmp_path / "out/expression.tsv").write_text("gene\tc1\nTF1\t1\n")
    old = {"runner_sha256": "old", "image_id": "sha256:fixed", "seed": 123}
    new = {**old, "runner_sha256": "new"}
    record = dict(
        identity=old,
        status="ok",
        seconds=17.25,
        validation={"old": True},
        output_sha256=extension.output_hashes(tmp_path),
    )
    receipt = tmp_path / "observation.json"
    receipt.write_text(json.dumps(record))
    monkeypatch.setattr(
        extension, "validate_dimensions", lambda *args, **kwargs: {"verified": True}
    )
    with pytest.raises(ValueError, match="identity changed"):
        extension.reuse_observation(tmp_path, new, None, None)
    with pytest.raises(ValueError, match="identity changed"):
        extension.reuse_observation(tmp_path, {**new, "seed": 124}, None, None, ["old"])
    changed = extension.reuse_observation(tmp_path, new, None, None, ["old"])
    assert changed["seconds"] == record["seconds"]
    assert changed["output_sha256"] == record["output_sha256"]
    assert changed["validation"] == {"verified": True}
    archive = tmp_path / changed["revalidated_from"]["receipt"]
    assert json.loads(archive.read_text()) == record
    assert extension.digest(archive) == changed["revalidated_from"]["sha256"]
    assert extension.reuse_observation(tmp_path, new, None, None) == changed
    receipt.write_text(json.dumps({**record, "status": "validation_failed"}))
    with pytest.raises(ValueError, match="unsuccessful"):
        extension.reuse_observation(tmp_path, new, None, None, ["old"])


def test_reuse_rejects_empty_or_expanded_output_inventory(extension, tmp_path):
    (tmp_path / "out").mkdir()
    data = tmp_path / "out/expression.tsv"
    data.write_text("gene\tc1\nA\t1\n")
    identity = {"seed": 1}
    record = {"identity": identity, "status": "ok", "output_sha256": {}}
    (tmp_path / "observation.json").write_text(json.dumps(record))
    with pytest.raises(ValueError, match="inventory is empty"):
        extension.verify_observation(tmp_path, identity)
    record["output_sha256"] = {"expression.tsv": extension.digest(data)}
    (tmp_path / "observation.json").write_text(json.dumps(record))
    (tmp_path / "out/extra.tsv").write_text("new scientific output")
    with pytest.raises(ValueError, match="inventory changed"):
        extension.verify_observation(tmp_path, identity)


def test_complete_profile_requires_every_geometry_and_repetition(extension):
    identity = {"threads": 1, "ram_gb": 8, "repeats": 3}
    profile = SimpleNamespace(
        sizes=[SimpleNamespace(genes=3, cells=20), SimpleNamespace(genes=3, cells=40)],
        dimension_profile={"group_count": 0, "population_count": 1},
    )
    points = [
        {
            "genes": 3,
            "cells": cells,
            "groups": 0,
            "population_count": 1,
            "threads": 1,
            "ram_gb": 8,
            "status": "ok",
            "repeats_ok": 3,
            "repeats_total": 3,
            "repeats_failed": 0,
            "ok_rate": 1,
            "failure_breakdown": {"oom": 0, "error": 0, "timeout": 0},
            "seconds_p50": 10.0,
            "seconds_p90": 12.0,
        }
        for cells in [20, 40]
    ]
    complete = {
        "benchmark_config": {"extension_identity": identity},
        "runtime_points": points,
    }
    assert extension.complete_profile(complete, profile, identity)
    duplicated = copy.deepcopy(complete)
    duplicated["runtime_points"][1] = copy.deepcopy(duplicated["runtime_points"][0])
    assert not extension.complete_profile(duplicated, profile, identity)
    incomplete = copy.deepcopy(complete)
    incomplete["runtime_points"][1]["repeats_total"] = 4
    assert not extension.complete_profile(incomplete, profile, identity)
    assert not extension.complete_profile(
        complete, profile, {**identity, "image_id": "another"}
    )


def test_atomic_publication_preserves_unrelated_concurrent_profiles(
    extension, tmp_path
):
    source = (
        extension.ROOT
        / "andrea/catalog_simulation_data_tools/simulators/boolode/cost.json"
    )
    payload = json.loads(source.read_text())
    previous = copy.deepcopy(payload["profiles"][0])
    updated = copy.deepcopy(previous)
    updated["runtime_points"][0]["seconds_p50"] += 0.01
    payload["profiles"][1]["runtime_points"][0]["seconds_p50"] += 0.02
    unrelated = copy.deepcopy(payload["profiles"][1])
    path = tmp_path / "cost.json"
    path.write_text(json.dumps(payload))
    extension.publish_profiles(path, [(updated, previous)])
    actual = json.loads(path.read_text())
    assert actual["profiles"][0] == updated
    assert actual["profiles"][1] == unrelated
    before = path.read_bytes()
    with pytest.raises(ValueError, match="changed concurrently"):
        extension.publish_profiles(path, [(updated, previous)])
    assert path.read_bytes() == before


def test_invalid_new_profile_never_replaces_valid_cost_file(extension, tmp_path):
    from jsonschema import ValidationError

    source = (
        extension.ROOT
        / "andrea/catalog_simulation_data_tools/simulators/boolode/cost.json"
    )
    path = tmp_path / "cost.json"
    path.write_bytes(source.read_bytes())
    previous = json.loads(path.read_text())["profiles"][0]
    before = path.read_bytes()
    with pytest.raises(ValidationError):
        extension.publish_profiles(
            path, [({"profile_id": previous["profile_id"]}, previous)]
        )
    assert path.read_bytes() == before


def test_requested_extras_and_group_count_are_measured_not_assumed(
    extension, monkeypatch, tmp_path
):
    import jsonschema
    from andrea.core.commands.generate_data import output_validation

    (tmp_path / "out").mkdir()
    manifest = tmp_path / "out/simulator-output-manifest.json"
    manifest.write_text(json.dumps({"extras": {}}))
    monkeypatch.setattr(
        jsonschema.Draft202012Validator, "validate", lambda *args, **kwargs: None
    )
    monkeypatch.setattr(
        output_validation,
        "validate_simulator_output_package",
        lambda **kwargs: {"expression": {"genes": 3, "columns": 4}},
    )
    profile = SimpleNamespace(
        profile_id="example",
        data_axes={},
        truth_requirements={},
        effective_extras=["groups"],
        dimension_profile={"group_count": 2},
    )
    size = SimpleNamespace(genes=3, cells=4)
    with pytest.raises(ValueError, match="extras were not generated"):
        extension.validate_dimensions(tmp_path, profile, size)
    manifest.write_text(json.dumps({"extras": {"groups": "groups.tsv"}}))
    (tmp_path / "out/groups.tsv").write_text(
        "column\tcluster\nc1\tone\nc2\tone\nc3\tone\nc4\tone\n"
    )
    with pytest.raises(ValueError, match="Requested 2 groups, produced 1"):
        extension.validate_dimensions(tmp_path, profile, size)
    profile.dimension_profile["group_count"] = 0
    assert (
        extension.validate_dimensions(tmp_path, profile, size)["observed_groups"] == 1
    )


def test_dyngen_grouped_recipes_leave_native_milestone_counts_unspecified(extension):
    recipes = extension.read(extension.B.DEFAULT_COST_PROFILES_DIR / "dyngen.json")
    grouped = [
        p for p in recipes["profiles"] if "group" in p["truth_requirements"]["contexts"]
    ]
    assert grouped
    for profile in grouped:
        assert (profile["group_count"], profile["population_count"]) == (0, 0), profile["id"]


def test_extension_plan_reports_resources_runs_and_timeout_budget(extension):
    args = SimpleNamespace(threads=1, ram_gb=8, repeats=3, timeout=120, seed=12345)
    targets = extension.B.resolve_simulator_targets(
        selected_simulators=extension.B.discover_catalog_simulator_dirs(
            extension.B.DEFAULT_CATALOG_SIMULATORS_ROOT
        ),
        catalog_simulators_root=extension.B.DEFAULT_CATALOG_SIMULATORS_ROOT,
        cost_profiles_dir=extension.B.DEFAULT_COST_PROFILES_DIR,
        param_overrides_dir=extension.B.DEFAULT_PARAM_OVERRIDES_DIR,
        default_group_count=2,
        profile_filters=["boolode:representative_size_grid"],
    )
    plan = extension.benchmark_plan(targets, args)
    assert plan["total_runs"] == 9
    assert plan["timeout_budget_seconds"] == 1080
    assert plan["resources"]["parallel_measurements"] == 1
    assert plan["profiles"][0]["dimension_profile"]["genes_param"] == {"fixed": 3}


def test_parallel_simulation_pins_native_calls_and_retains_uncertain_leases(
    extension, monkeypatch, tmp_path
):
    size = extension.B.SizePoint(3, 4)
    profile = SimpleNamespace(sizes=[size], simulator_id="boolode", params={})
    identity = {"threads": 1, "ram_gb": 8, "repeats": 2}
    barrier = Barrier(2, timeout=5)
    releases = []
    calls = []

    class Pool:
        def __init__(self):
            self.current = 0

        def reserve(self, cpu, ram):
            k = self.current
            self.current += 1
            assert (cpu, ram) == (1, 8)
            return SimpleNamespace(cpus=(k,), release=lambda: releases.append(k))

    def record(args, **kwargs):
        calls.append(args)
        return args

    def measure(work, slot, *args):
        barrier.wait()
        seed = slot["repeat"]
        extension.run_measurement(simulator_id="boolode", seed=seed)
        return extension.B.run_cmd(["docker", "run", "reference"])

    def verify(work, simulator_id):
        if work.name.endswith("r2"):
            raise RuntimeError("container still live")

    monkeypatch.setattr(extension.B, "run_cmd", record)
    monkeypatch.setattr(
        extension.B,
        "run_container_once",
        lambda **kw: extension.B.run_cmd(["docker", "run", f"seed{kw['seed']}"]),
    )
    monkeypatch.setattr(extension, "verify_worker_exit", verify)
    monkeypatch.setattr(extension, "measure_observation", measure)
    with (
        extension.measurement_commands(),
        pytest.raises(RuntimeError, match="still live"),
    ):
        list(
            extension.profile_observations(
                profile,
                tmp_path,
                identity,
                {(3, 4): {}},
                SimpleNamespace(worker_limit=2),
                Pool(),
            )
        )
    assert releases == [0]
    assert sorted(cmd[3] for cmd in calls if cmd[-1] == "reference") == ["0", "1"]
    assert all("-e" not in cmd for cmd in calls if cmd[-1] == "reference")
    for cpu in range(2):
        assert [
            "docker",
            "run",
            "--cpuset-cpus",
            str(cpu),
            "-e",
            f"PYTHONHASHSEED={cpu + 1}",
            f"seed{cpu + 1}",
        ] in calls


def test_registered_validation_cases_resolve_without_calibration_overlap(
    extension, capsys, tmp_path
):
    from andrea.core.commands.generate_data.cost_planner import (
        _estimate_supported_runtime,
        _nearest_point,
    )

    design = extension.read(extension.VALIDATION_DESIGN)
    assert Counter(case["simulator_id"] for case in design["cases"]) == {
        simulator: 4
        for simulator in (
            "dyngen",
            "genenetweaver",
            "genesnake",
            "genespider2",
            "groundgan",
            "syntren",
        )
    }
    assert len({case["seed"] for case in design["cases"]}) == len(design["cases"])
    assert all(case["seed"] != 12345 for case in design["cases"])
    evidence = tmp_path / "dry-run"
    for case in design["cases"]:
        qualified = f"{case['simulator_id']}:{case['profile_id']}"
        assert (
            extension.main(
                [
                    "--validation-case",
                    case["id"],
                    "--results-dir",
                    str(evidence),
                    "--plan-only",
                ]
            )
            == 0
        )
        holdout = json.loads(capsys.readouterr().out)
        assert holdout["total_runs"] == 3
        assert holdout["timeout_seconds_per_run"] == 1800
        assert holdout["seed"] == case["seed"]
        assert (
            holdout["validation"]["calibration_profile_sha256"]
            == case["calibration_profile_sha256"]
        )
        assert (
            extension.main(
                [
                    "--profile",
                    qualified,
                    "--threads",
                    str(case["threads"]),
                    "--ram-gb",
                    str(case["ram_gb"]),
                    "--results-dir",
                    str(evidence),
                    "--plan-only",
                ]
            )
            == 0
        )
        calibration = json.loads(capsys.readouterr().out)["profiles"][0]
        assert calibration["profile_sha256"] == case["calibration_profile_sha256"]
        (size,) = holdout["profiles"][0]["sizes"]
        assert size not in calibration["sizes"]
        dimensions = calibration["dimension_profile"]
        requested = {
            **size,
            "groups": dimensions["group_count"],
            "threads": case["threads"],
            "ram_gb": case["ram_gb"],
        }
        # Unit-valued points exercise the actual planner geometry without timings.
        points = [
            {
                **requested,
                **anchor,
                "population_count": dimensions["population_count"],
                "status": "ok",
                "seconds_p50": 1.0,
                "seconds_p90": 1.0,
                "repeats_total": 3,
                "repeats_ok": 3,
            }
            for anchor in calibration["sizes"]
        ]
        _, model = _estimate_supported_runtime(
            points=points,
            nearest=_nearest_point(points=points, **requested),
            **requested,
            population_count=dimensions["population_count"],
            configuration_matches=True,
            dimensions_resolved=True,
        )
        assert model["estimation_method"] == "interpolated"
    assert not evidence.exists()


def test_holdout_requires_matching_frozen_prediction_and_never_publishes_cost(
    extension,
    monkeypatch,
    tmp_path,
):
    design = extension.read(extension.VALIDATION_DESIGN)
    case = design["cases"][0]
    results = tmp_path / "holdout"
    cli = ["--validation-case", case["id"], "--results-dir", str(results)]
    with pytest.raises(SystemExit, match="2"):
        extension.main(cli)
    assert not results.exists()
    artifact = tmp_path / "snapshot.json"
    artifact.write_text("{}")
    ref = {"path": artifact.name, "sha256": extension.digest(artifact)}
    size = extension.B.parse_size(case["size"])
    hardware = {
        "platform": "test",
        "cpu_model": "test",
        "logical_cpus": 1,
        "host_memory_bytes": 1024,
        "docker_server": "test",
    }
    identity = {
        "profile_id": case["profile_id"],
        "image_id": "sha256:" + "1" * 64,
        "params_sha256": case["calibration_profile_sha256"],
        "source_sha256": "2" * 64,
        "hardware_id": extension.measurement_hardware_id(hardware),
        "threads": case["threads"],
        "ram_gb": case["ram_gb"],
    }
    forecast = {
        "id": case["id"],
        "kind": case["kind"],
        "dimensions": vars(size),
        "identity": identity,
        "predicted_typical_seconds": 2,
        "predicted_planning_seconds": 3,
        "max_relative_error": design["max_relative_error"],
        "min_planning_coverage": design["min_planning_coverage"],
    }
    plan = {
        "schema_version": 1,
        "training_observations": [{}],
        "estimator": ref,
        "cost": ref,
        "cases": [forecast],
    }
    path = tmp_path / "forecast.json"
    cli += ["--prediction-plan", str(path)]
    path.write_text(json.dumps(plan))
    forecast["dimensions"] = {**forecast["dimensions"], "genes": size.genes + 1}
    path.write_text(json.dumps(plan))
    with pytest.raises(ValueError, match="differs from the registered"):
        extension.main(cli)
    assert not results.exists()
    forecast["dimensions"] = vars(size)
    path.write_text(json.dumps(plan))

    monkeypatch.setattr(
        extension,
        "collect_provenance",
        lambda **kwargs: {
            **identity,
            **hardware,
            "spec_sha256": "spec",
            "timing_scope": "test",
            "build_context_sha256": "context",
        },
    )
    checked = []
    monkeypatch.setattr(
        extension,
        "measure_observation",
        lambda *args: checked.append(args[0]) or {"status": "ok"},
    )
    monkeypatch.setattr(
        extension,
        "publish_profiles",
        lambda *args: pytest.fail("validation writes no costs"),
    )
    assert extension.main(cli) == 0
    assert len(checked) == 3
    assert extension.read(results / "status.json")["planned"]["validation"][
        "prediction_plan_sha256"
    ] == extension.digest(path)


@pytest.mark.parametrize("timeout", [False, True])
def test_bootstrap_simulator_resumes_a_complete_resource_matrix(
    extension, monkeypatch, tmp_path, timeout
):
    benchmark = extension.B
    profile_id = "representative_size_grid"
    catalog = tmp_path / "catalog"
    simulator = catalog / "boolode"
    simulator.mkdir(parents=True)
    source = (
        benchmark.DEFAULT_CATALOG_SIMULATORS_ROOT / "boolode" / "simulatorspec.json"
    )
    (simulator / source.name).write_bytes(source.read_bytes())
    monkeypatch.setattr(benchmark, "DEFAULT_CATALOG_SIMULATORS_ROOT", catalog)
    original_resolve = benchmark.resolve_simulator_targets
    monkeypatch.setattr(
        benchmark,
        "resolve_simulator_targets",
        lambda **kwargs: original_resolve(
            **{**kwargs, "profile_filters": [f"boolode:{profile_id}"]}
        ),
    )
    provenance = extension.read(source.with_name("cost.json"))["profiles"][0][
        "benchmark_config"
    ]["provenance"]
    monkeypatch.setattr(extension, "collect_provenance", lambda **kwargs: provenance)
    attempts = []

    def run(**kwargs):
        work = kwargs["workdir"]
        attempts.append(work)
        status = "timeout" if timeout and len(attempts) == 1 else "ok"
        (work / "out").mkdir()
        (work / "out" / "verified.txt").write_text("output")
        return status, 2.0, 6, None, ""

    def validate(work, profile, size, *, image_id):
        return {
            "dimension_semantics": {
                "genes": "exported_genes",
                "cells": "exported_columns",
            },
            "expression": {"genes": size.genes, "columns": size.cells},
        }

    monkeypatch.setattr(extension, "run_measurement", run)
    monkeypatch.setattr(extension, "validate_dimensions", validate)
    results = tmp_path / "results"
    command = [
        "--simulator",
        "boolode",
        "--ram-gb",
        "8,32",
        "--results-dir",
        str(results),
    ]
    if timeout:
        for _ in range(2):
            with pytest.raises(RuntimeError, match="unsuccessful observations"):
                extension.main(command)
        assert extension.read(attempts[0] / "observation.json")["status"] == "timeout"
        assert not (simulator / "cost.json").exists()
    else:
        assert extension.main(command) == 0
        assert extension.main(command) == 0
        points = extension.read(simulator / "cost.json")["profiles"][0][
            "runtime_points"
        ]
        assert {point["ram_gb"] for point in points} == {8, 32}
        assert len(points) == 6
    assert len(attempts) == 18
