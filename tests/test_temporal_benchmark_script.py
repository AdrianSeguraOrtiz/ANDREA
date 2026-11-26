"""Safety and partial-result checks for the public CLI benchmark driver."""

from __future__ import annotations

import csv
import importlib.util
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.fixture
def driver():
    path = Path(__file__).resolve().parents[1] / "utils/run_temporal_benchmark.py"
    spec = importlib.util.spec_from_file_location("temporal_benchmark_driver", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_container_ownership_requires_own_resolved_bind_and_known_destination(driver, tmp_path, monkeypatch):
    root = tmp_path / "run"
    root.mkdir()
    outside = tmp_path / "run-other"
    outside.mkdir()
    (root / "escape").symlink_to(outside, target_is_directory=True)

    def container(identifier, source, destination="/io", kind="bind"):
        return {"Id": identifier, "Mounts": [{"Type": kind, "Source": str(source), "Destination": destination}]}

    inspected = [
        container("inference", root / "inference/io"),
        container("simulator", root / ".tmp/staging", "/work/out"),
        container("request", root / ".tmp/request", "/work/request"),
        container("neighbor", outside / "io"),
        container("symlink_escape", root / "escape/io"),
        container("unrelated_destination", root / "data", "/home/data"),
        container("volume", root / "volume", kind="volume"),
    ]
    monkeypatch.setattr(driver.subprocess, "check_output", lambda *a, **kw: "one two\n")
    monkeypatch.setattr(driver.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout=json.dumps(inspected), stderr="", returncode=0))
    assert driver.owned_containers(root) == ["inference", "simulator", "request"]


def test_unknown_docker_ownership_is_an_error(driver, tmp_path, monkeypatch):
    monkeypatch.setattr(driver.subprocess, "check_output", lambda *a, **kw: "one\n")
    monkeypatch.setattr(driver.subprocess, "run", lambda *a, **kw: SimpleNamespace(
        stdout="", stderr="Cannot connect to the Docker daemon", returncode=1))
    with pytest.raises(RuntimeError, match="Cannot inspect Docker ownership"):
        driver.owned_containers(tmp_path)


def test_cleanup_removes_only_owned_containers_and_verifies(driver, tmp_path, monkeypatch):
    snapshots = iter([["own-a", "own-b"], []])
    commands = []
    monkeypatch.setattr(driver, "owned_containers", lambda root: next(snapshots))
    monkeypatch.setattr(driver.subprocess, "run", lambda command, **kw: commands.append((command, kw)))
    driver.cleanup(tmp_path)
    assert commands[0][0] == ["docker", "rm", "-f", "own-a", "own-b"]
    assert commands[0][1]["check"] is False
    assert commands[0][1]["timeout"] > 0


def test_cleanup_accepts_container_that_disappeared_before_remove(driver, tmp_path, monkeypatch):
    snapshots = iter([["already-exited"], []])
    monkeypatch.setattr(driver, "owned_containers", lambda root: next(snapshots))

    def remove(command, **kwargs):
        assert kwargs["check"] is False
        return subprocess.CompletedProcess(command, 1, stdout=b"", stderr=b"No such container: already-exited")

    monkeypatch.setattr(driver.subprocess, "run", remove)
    driver.cleanup(tmp_path)


def test_cleanup_does_not_claim_success_if_owned_container_remains(driver, tmp_path, monkeypatch):
    monkeypatch.setattr(driver, "owned_containers", lambda root: ["still-running"])
    monkeypatch.setattr(driver.subprocess, "run", lambda *a, **kw: None)
    with pytest.raises(RuntimeError, match="remain"):
        driver.cleanup(tmp_path)


@pytest.mark.parametrize("stage_limit,remaining,expected", [(600, 40, 40), (10, 40, 10), (None, 40, 40)])
def test_cli_uses_remaining_global_budget_and_private_tmpdir(driver, tmp_path, monkeypatch, stage_limit, remaining, expected):
    calls = {}

    class Child:
        def wait(self, *, timeout):
            calls["timeout"] = timeout
            return 0

    def popen(command, **kwargs):
        calls.update(command=command, **kwargs)
        return Child()

    monkeypatch.setattr(driver.time, "monotonic", lambda: 100)
    monkeypatch.setattr(driver.subprocess, "Popen", popen)
    driver.run_command(["andrea", "infer-network"], root=tmp_path, deadline=100 + remaining,
                       log=tmp_path / "logs/run.log", timeout=stage_limit)
    assert calls["timeout"] == expected
    assert calls["env"]["TMPDIR"] == str(tmp_path / ".tmp")
    assert calls["env"]["PYTHONUNBUFFERED"] == "1"
    assert calls["start_new_session"] is True
    assert calls["cwd"] == driver.PROJECT


def test_expired_global_budget_starts_no_process(driver, tmp_path, monkeypatch):
    monkeypatch.setattr(driver.time, "monotonic", lambda: 101)
    monkeypatch.setattr(driver.subprocess, "Popen", lambda *a, **kw: pytest.fail("Must not launch after deadline"))
    with pytest.raises(TimeoutError, match="Global benchmark deadline"):
        driver.run_command(["andrea"], root=tmp_path, deadline=100, log=tmp_path / "run.log")


@pytest.mark.skipif(not Path("/proc").exists(), reason="Linux process-group regression check")
def test_timeout_terminates_descendant_even_after_cli_leader_exits(driver, tmp_path):
    """The detached CLI session must not leave a TERM-resistant descendant."""
    (tmp_path / ".tmp").mkdir()
    receipt = tmp_path / "descendant.pid"
    grandchild = "import signal,time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(60)"
    program = (
        "import pathlib,subprocess,sys,time; "
        f"p=subprocess.Popen([sys.executable,'-c',{grandchild!r}]); "
        "pathlib.Path(sys.argv[1]).write_text(str(p.pid)); time.sleep(60)"
    )
    pid = None
    try:
        with pytest.raises(subprocess.TimeoutExpired):
            driver.run_command([sys.executable, "-c", program, str(receipt)], root=tmp_path,
                               deadline=time.monotonic() + 20, timeout=1, log=tmp_path / "run.log")
        pid = int(receipt.read_text())
        stopped = False
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except FileNotFoundError:
                stopped = True
                break
            if state == "Z":
                stopped = True
                break
            time.sleep(0.02)
        assert stopped, "The CLI descendant survived the benchmark timeout"
    finally:
        if pid is None and receipt.exists():
            pid = int(receipt.read_text())
        if pid is not None:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass


def _fake_networks(driver, root, deadline, cores):
    """Stand in for native Docker topology extraction, not CLI orchestration."""
    networks = []
    genes = sorted(f"G{i}" for i in range(1, 31))
    for index, name in enumerate(("ecoli30", "yeast30", "fflatt30")):
        directory = root / "networks" / name
        directory.mkdir(parents=True)
        edges = [[f"G{i}", f"G{i + 1}", "+" if (i + index) % 2 else "-"] for i in range(1, 30)]
        sbml = directory / f"{name}.xml"
        sbml.write_text("<sbml/>")
        shared = directory / "shared_signed_network.tsv"
        weighted = directory / "genespider2_weighted_network.tsv"
        for path in (shared, weighted):
            with path.open("w", newline="") as handle:
                writer = csv.writer(handle, delimiter="\t")
                writer.writerow(["target", "regulator", "effect"])
                writer.writerows((target, source, 1 if sign == "+" else -1) for source, target, sign in edges)
        networks.append(dict(name=name, genes=genes, targets=genes[:8], stride=13 - index * 3,
                             sbml=str(sbml), shared_network=str(shared), weighted_network=str(weighted), edges=edges))
    return networks


def _mock_networks(driver, monkeypatch):
    monkeypatch.setattr(driver, "prepare_networks", lambda root, deadline, cores:
                        _fake_networks(driver, root, deadline, cores))


def _fake_generation(driver, command):
    """Produce normalized CLI artifacts and check native input handoff contracts."""
    output = Path(command[command.index("--output-dir") + 1])
    simulator = output.name
    scenario = driver.load(command[command.index("--scenario") + 1])
    runs = driver.load(command[command.index("--simulator-runs") + 1])["runs"]
    assert len(runs) == 1 and runs[0]["replicates"] == 1
    assert runs[0]["simulator_id"] == simulator
    if simulator == "genenetweaver":
        network = scenario["inputs"]["gnw_dynamical_network"]
        assert network["format"] == "xml"
        params = runs[0]["params"]
        assert params["network_preset"] == "custom_xml"
        assert params["time_series"]["num_time_series"] == 3
        assert params["time_series"]["maxt"] // params["time_series"]["dt"] + 1 == 12
    else:
        params = runs[0]["params"]
        assert params["num_genes"] == 30
        if simulator == "genespider2":
            assert len(params["time_series"]["observation_steps"]) == 12
            assert params["time_series"]["replicates_per_condition"] == 3
            assert len(params["time_series"]["input_vectors"]) == 1
            assert len(params["time_series"]["input_vectors"][0]) == 30
        else:
            assert params["time_points"] == 12
            assert params["perturbation"]["replicates"] == 3
            assert len(params["perturbation"]["targets"]) == 1
        network = scenario["inputs"]["regulatory_network"]
        assert network["format"] == "tsv"
    path = Path(network["path"])
    assert path.is_file()
    assert path.is_relative_to(output.parents[2] / "networks")
    shared = path.parent / "shared_signed_network.tsv"
    with shared.open() as handle:
        edges = list(csv.DictReader(handle, delimiter="\t"))
    genes = sorted({r["target"] for r in edges} | {r["regulator"] for r in edges})
    benchmark = output / "generated"
    dataset_id = scenario["id"]
    dataset = benchmark / "datasets" / dataset_id
    driver.dump(dataset / "dataset-manifest.json", {
        "dataset": {"expression_matrix": "expression.tsv"},
        "extras": {"column_descriptors": "extras/column_descriptors.tsv"},
    })
    columns = [f"series_{series}_t_{point}" for series in range(3) for point in range(12)]
    with (dataset / "expression.tsv").open("w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["gene", *columns])
        writer.writerows([gene, *[1 + index / 100 + value / 10 for value in range(36)]]
                         for index, gene in enumerate(genes))
    (dataset / "extras").mkdir()
    with (dataset / "extras/column_descriptors.tsv").open("w", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["column", "observation_type", "sampling_design", "series_id", "timepoint", "time_unit"])
        writer.writerows([f"series_{series}_t_{point}", "time_series", "longitudinal", f"series_{series}", point, "model_time"]
                         for series in range(3) for point in range(12))
    driver.dump(dataset / "ground-truth-manifest.json", {})
    (dataset / "truth").mkdir()
    (dataset / "truth/gene_universe.txt").write_text("\n".join(genes))
    with (dataset / "truth/networks.csv").open("w", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["source", "target", "sign"])
        writer.writerows((r["regulator"], r["target"], "+" if float(r["effect"]) > 0 else "-") for r in edges)
    driver.dump(benchmark / "benchmark-manifest.json", {"datasets": [{
        "dataset_id": dataset_id,
        "dataset_manifest": f"datasets/{dataset_id}/dataset-manifest.json",
        "ground_truth_manifest": f"datasets/{dataset_id}/ground-truth-manifest.json",
    }]})


def _fake_preflight(driver, command):
    output = Path(command[command.index("--output-json") + 1])
    driver.dump(output, {"runs": {"selected": list(driver.TOOLS)}})


def _partial_report(driver, command):
    output = Path(command[command.index("--output-dir") + 1])
    driver.dump(output / "attempt/run_report.json", {"tools": {
        "status_by_tool": {"dyngenie3": "completed", "swing": "running"},
        "results": {"dyngenie3": {"measurement": {"wall_time_seconds": 2.5}}},
        "skipped": {}, "failed": [],
    }})


@pytest.mark.parametrize("failure", ["timeout", "cli_error", "interrupted"])
def test_orchestration_failure_preserves_partial_tool_results(driver, tmp_path, monkeypatch, failure):
    cleaned = []
    _mock_networks(driver, monkeypatch)
    monkeypatch.setattr(driver, "tool_runs", lambda *a: {"runs": []})
    monkeypatch.setattr(driver, "cleanup", lambda root: cleaned.append(root))

    def cli(command, **kwargs):
        stage = command[3]
        if stage == "generate-data":
            _fake_generation(driver, command)
        elif stage == "infer-network" and command[4] == "preflight":
            _fake_preflight(driver, command)
        elif stage == "infer-network":
            _partial_report(driver, command)
            if failure == "timeout":
                raise subprocess.TimeoutExpired(command, 1)
            if failure == "interrupted":
                raise KeyboardInterrupt("operator cancelled")
            raise RuntimeError("CLI exited with 1; see the retained log")
        else:
            pytest.fail(f"Should not evaluate a failed CLI without a complete result: {stage}")

    monkeypatch.setattr(driver, "run_command", cli)
    previous_handler = signal.getsignal(signal.SIGTERM)
    assert driver.main(["--smoke", "--output-dir", str(tmp_path)]) == 1
    assert signal.getsignal(signal.SIGTERM) == previous_handler
    root = next(tmp_path.glob("temporal_*"))
    report = driver.load(root / "benchmark_report.json")
    assert report["status"] == ("interrupted" if failure == "interrupted" else "incomplete")
    first = report["datasets"][0]
    assert first["status"] == {"timeout": "timeout", "cli_error": "failed", "interrupted": "interrupted"}[failure]
    assert Path(first["run_report"]).is_file()
    with (root / "tool_status.csv").open() as handle:
        rows = list(csv.DictReader(handle))
    rows = {row["tool"]: row for row in rows if row["dataset"] == "ecoli30_gnw"}
    assert rows["dyngenie3"]["status"] == "completed"
    assert rows["dyngenie3"]["task_wall_seconds"] == "2.5"
    assert rows["swing"]["status"] == first["status"]
    assert cleaned and all(path == root for path in cleaned)


def test_generation_failure_still_reports_and_cleans(driver, tmp_path, monkeypatch):
    cleaned = []
    _mock_networks(driver, monkeypatch)
    monkeypatch.setattr(driver, "tool_runs", lambda *a: {"runs": []})
    monkeypatch.setattr(driver, "cleanup", lambda root: cleaned.append(root))
    monkeypatch.setattr(driver, "run_command", lambda *a, **kw: (_ for _ in ()).throw(RuntimeError("generation failed")))
    assert driver.main(["--smoke", "--output-dir", str(tmp_path)]) == 1
    root = next(tmp_path.glob("temporal_*"))
    report = driver.load(root / "benchmark_report.json")
    assert report["status"] == "incomplete"
    assert report["error"] == "generation failed"
    assert report["datasets"] == []
    assert (root / "tool_status.csv").is_file()
    assert cleaned == [root]


def test_cleanup_failure_cannot_be_reported_as_completed(driver, tmp_path, monkeypatch):
    _mock_networks(driver, monkeypatch)
    monkeypatch.setattr(driver, "tool_runs", lambda *a: {"runs": []})

    def cli(command, **kwargs):
        stage = command[3]
        if stage == "infer-network" and command[4] == "preflight":
            _fake_preflight(driver, command)
            return
        output = Path(command[command.index("--output-dir") + 1])
        if stage == "generate-data":
            _fake_generation(driver, command)
        elif stage == "infer-network":
            driver.dump(output / "attempt/run_report.json", {"tools": {
                "status_by_tool": {tool: "completed" for tool in driver.TOOLS},
                "results": {}, "failed": [], "skipped": {},
            }})
        elif stage == "evaluate-inference":
            driver.dump(output / "evaluation/evaluation_report.json", {"metrics": []})
        elif stage == "compare-networks":
            driver.dump(output / "comparison/comparison_report.json", {})
        else:
            pytest.fail(f"Unexpected CLI stage: {stage}")

    monkeypatch.setattr(driver, "run_command", cli)
    monkeypatch.setattr(driver, "cleanup", lambda root: (_ for _ in ()).throw(RuntimeError("container remains")))
    assert driver.main(["--smoke", "--output-dir", str(tmp_path)]) == 1
    root = next(tmp_path.glob("temporal_*"))
    report = driver.load(root / "benchmark_report.json")
    assert report["status"] != "completed"
    assert report["cleanup_error"] == "container remains"
    assert all(case["status"] == "completed" for case in report["datasets"])


@pytest.mark.parametrize("hours", ["24.001", "nan", "inf"])
def test_budget_cannot_exceed_twenty_four_hours(driver, tmp_path, hours):
    with pytest.raises(SystemExit) as exc:
        driver.main(["--output-dir", str(tmp_path), "--max-hours", hours])
    assert exc.value.code == 2
    assert list(tmp_path.iterdir()) == []


@pytest.mark.parametrize("report_kind", ["planned", "truncated"])
@pytest.mark.parametrize("case_status", ["timeout", "failed"])
def test_live_execution_state_preserves_finished_peers_without_final_report(driver, tmp_path, report_kind, case_status):
    report = tmp_path / "inference/run_report.json"
    driver.dump(report, {"status": "planned", "tools": {
        "status_by_tool": {tool: "pending" for tool in driver.TOOLS},
        "results": {}, "skipped": {},
    }})
    if report_kind == "truncated":
        report.write_text('{"tools": {')
    logical_runs = {}
    for tool, status, errors, warnings in (
        ("dyngenie3", "completed", [], []),
        ("nimce", "completed_with_warnings", [], ["Some targets were constant"]),
        ("hstxgb", "failed", ["Container exited with code 1"], []),
        ("swing", "running", [], []),
    ):
        logical_runs[tool] = {
            "run_id": tool, "tool_id": tool, "execution_mode": "global", "status": status,
            "phase": "done" if status.startswith("completed") else status,
            "percent": 100 if status != "running" else 20, "message": status,
            "waves": [1], "physical_tasks": [tool], "errors": errors, "warnings": warnings,
        }
    driver.dump(report.parent / "runtime/execution_state.json", {"logical_runs": logical_runs})
    case = {"simulator": "genesnake", "topology": "ecoli30", "dataset_id": "sample", "run_report": str(report),
            "status": case_status, "error": "CLI interrupted before final report"}
    state = {"topologies": ["ecoli30"], "datasets": [case], "status": "incomplete"}
    driver.export_results(tmp_path, state)
    with (tmp_path / "tool_status.csv").open() as handle:
        rows = {row["tool"]: row for row in csv.DictReader(handle)}
    assert rows["dyngenie3"]["status"] == "completed"
    assert rows["dyngenie3"]["reason"] == ""
    assert rows["nimce"]["status"] == "completed_with_warnings"
    assert json.loads(rows["nimce"]["warnings"]) == ["Some targets were constant"]
    assert rows["hstxgb"]["status"] == "failed"
    assert rows["hstxgb"]["reason"] == "Container exited with code 1"
    assert rows["swing"]["status"] == case_status
    saved = driver.load(tmp_path / "benchmark_report.json")["datasets"][0]
    if report_kind == "truncated":
        assert str(report) in saved["report_errors"]
        assert report.read_text() == '{"tools": {'
    else:
        assert "report_errors" not in saved


def test_final_run_report_takes_precedence_over_older_live_status(driver, tmp_path):
    report = tmp_path / "inference/run_report.json"
    driver.dump(report, {"tools": {"status_by_tool": {"dyngenie3": "completed"},
                                    "results": {}, "skipped": {}}})
    driver.dump(report.parent / "runtime/execution_state.json", {
        "logical_runs": {"dyngenie3": {"status": "running", "errors": [], "warnings": []}},
    })
    driver.export_results(tmp_path, {"topologies": ["ecoli30"], "datasets": [{
        "simulator": "genesnake", "topology": "ecoli30", "dataset_id": "sample", "run_report": str(report),
        "status": "failed", "error": "Comparison failed after inference completed",
    }]})
    with (tmp_path / "tool_status.csv").open() as handle:
        rows = {row["tool"]: row for row in csv.DictReader(handle)}
    assert rows["dyngenie3"]["status"] == "completed"
    assert rows["dyngenie3"]["reason"] == ""


@pytest.mark.parametrize("generate_only", [False, True])
def test_nine_dataset_panel_chains_public_cli_with_matched_truth(driver, tmp_path, monkeypatch, generate_only):
    """Every topology is simulated by every engine, then handed to the same four-stage flow."""
    _mock_networks(driver, monkeypatch)
    monkeypatch.setattr(driver, "cleanup", lambda root: None)
    calls = []

    def cli(command, **kwargs):
        stage = command[3]
        operation = command[4] if stage in {"generate-data", "infer-network"} else None
        calls.append((stage, operation))
        if stage == "generate-data":
            _fake_generation(driver, command)
            return
        if stage == "infer-network" and operation == "preflight":
            _fake_preflight(driver, command)
            return
        assert not generate_only, "Generating data must not launch the inference campaign"
        output = Path(command[command.index("--output-dir") + 1])
        if stage == "infer-network":
            manifest = Path(command[command.index("--dataset-manifest") + 1])
            assert manifest.parent.name == output.parent.name
            tools = driver.load(command[command.index("--tools-params") + 1])["runs"]
            assert {run["tool_id"] for run in tools} == set(driver.TOOLS)
            assert all(run["resources"]["timeout_seconds"] == 1800 for run in tools)
            driver.dump(output / "run/run_report.json", {"tools": {
                "status_by_tool": {tool: "completed" for tool in driver.TOOLS},
                "results": {}, "failed": [], "skipped": {},
            }})
        elif stage == "evaluate-inference":
            inference = Path(command[command.index("--run-report") + 1])
            truth = Path(command[command.index("--ground-truth-manifest") + 1])
            assert inference.is_file() and truth.is_file()
            assert truth.parent.name == output.parent.name == inference.parents[2].name
            driver.dump(output / "evaluation/evaluation_report.json", {"metrics": [
                {"context": "global", "catalog_tool_id": tool, "level": "directed", "status": "ok",
                 "aupr": 0.2, "auroc": 0.6}
                for tool in driver.TOOLS
            ]})
        elif stage == "compare-networks":
            request = driver.load(command[command.index("--request") + 1])
            assert request["id"] == output.parent.name
            assert len(request["sources"]) == 1
            source = request["sources"][0]
            assert Path(source["evaluation_report"]).is_file()
            assert Path(source["run_report"]).is_file()
            assert Path(source["run_report"]).parents[2] == output.parent
            driver.dump(output / "comparison/comparison_report.json", {})
        else:
            pytest.fail(f"Unexpected CLI stage: {stage}")

    monkeypatch.setattr(driver, "run_command", cli)
    args = ["--output-dir", str(tmp_path)] + (["--generate-only"] if generate_only else [])
    assert driver.main(args) == 0
    root = next(tmp_path.glob("temporal_*"))
    report = driver.load(root / "benchmark_report.json")
    assert report["status"] == ("generated" if generate_only else "completed")
    assert report["expected_datasets"] == len(report["datasets"]) == 9
    assert len({case["dataset_id"] for case in report["datasets"]}) == 9
    assert {(case["topology"], case["simulator"]) for case in report["datasets"]} == {
        (topology, simulator) for topology in ("ecoli30", "yeast30", "fflatt30") for simulator in driver.SIMULATORS
    }
    assert calls.count(("generate-data", "execute")) == 9
    assert calls.count(("infer-network", "preflight")) == 9
    assert calls.count(("infer-network", "execute")) == (0 if generate_only else 9)
    assert calls.count(("evaluate-inference", None)) == (0 if generate_only else 9)
    assert calls.count(("compare-networks", None)) == (0 if generate_only else 9)
    with (root / "summary.csv").open() as handle:
        summaries = list(csv.DictReader(handle))
    assert all(row["n_planned"] == "3" for row in summaries)
    if generate_only:
        assert not (root / "analysis").exists()
        assert all("run_report" not in case for case in report["datasets"])
        assert all(row["n_valid"] == "0" for row in summaries)
    else:
        assert all(row["n_valid"] == "3" for row in summaries if row["level"] == "directed")
        assert all(Path(case["comparison_report"]).is_file() for case in report["datasets"])


def test_incompatible_preflight_stops_before_inference(driver, tmp_path, monkeypatch):
    _mock_networks(driver, monkeypatch)
    monkeypatch.setattr(driver, "cleanup", lambda root: None)

    def cli(command, **kwargs):
        if command[3] == "generate-data":
            _fake_generation(driver, command)
        elif command[3:5] == ["infer-network", "preflight"]:
            driver.dump(Path(command[command.index("--output-json") + 1]), {
                "runs": {"selected": list(driver.TOOLS[1:])},
            })
        else:
            pytest.fail("An incomplete eligible tool set must not proceed to inference")

    monkeypatch.setattr(driver, "run_command", cli)
    assert driver.main(["--output-dir", str(tmp_path)]) == 1
    root = next(tmp_path.glob("temporal_*"))
    assert driver.load(root / "benchmark_report.json")["status"] == "incomplete"
    assert not (root / "analysis").exists()


@pytest.mark.parametrize("defect", ["signed_truth", "nonfinite_expression", "constant_expression", "series_shape", "metadata_column"])
def test_generated_panel_validation_rejects_invalid_handoffs(driver, tmp_path, defect):
    topology = _fake_networks(driver, tmp_path, time.monotonic() + 30, 2)[0]
    config = tmp_path / "configs/ecoli30/genenetweaver"
    driver.dump(config / "scenario.json", {
        "id": "ecoli30_gnw",
        "inputs": {"gnw_dynamical_network": {"path": topology["sbml"], "format": "xml"}},
    })
    driver.dump(config / "runs.json", {"runs": [{
        "simulator_id": "genenetweaver", "replicates": 1,
        "params": driver.simulation_params("genenetweaver", topology),
    }]})
    output = tmp_path / "generated/ecoli30/genenetweaver"
    _fake_generation(driver, ["--scenario", str(config / "scenario.json"), "--simulator-runs", str(config / "runs.json"),
                              "--output-dir", str(output)])
    dataset = output / "generated/datasets/ecoli30_gnw"
    case = {"dataset_id": "ecoli30_gnw", "topology": "ecoli30", "simulator": "genenetweaver",
            "dataset_manifest": str(dataset / "dataset-manifest.json"),
            "ground_truth_manifest": str(dataset / "ground-truth-manifest.json")}
    driver.validate_dataset(case, topology)
    if defect == "signed_truth":
        path = dataset / "truth/networks.csv"
        text = path.read_text()
        path.write_text(text.replace("G1,G2,+", "G1,G2,-"))
    elif defect in {"nonfinite_expression", "constant_expression"}:
        path = dataset / "expression.tsv"
        rows = list(csv.reader(path.open(), delimiter="\t"))
        if defect == "nonfinite_expression":
            rows[1][1] = "nan"
        else:
            rows[1][1:] = ["0"] * 36
        with path.open("w", newline="") as handle:
            csv.writer(handle, delimiter="\t").writerows(rows)
    else:
        path = dataset / "extras/column_descriptors.tsv"
        rows = list(csv.reader(path.open(), delimiter="\t"))
        rows[1][0 if defect == "metadata_column" else 3] = "not_in_the_dataset"
        with path.open("w", newline="") as handle:
            csv.writer(handle, delimiter="\t").writerows(rows)
    with pytest.raises((RuntimeError, ValueError)):
        driver.validate_dataset(case, topology)
