"""Series aggregation uses ordinary planning, execution and evaluation handoffs."""

from __future__ import annotations

import csv
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from andrea.core.commands.evaluate_inference import evaluate_inference
from andrea.core.commands.infer_network import (
    plan_infer_network,
    preflight_infer_network,
    run_infer_network_plan,
)
from andrea.core.commands.infer_network.commons.shared import ToolExecutionResult
from andrea.core.commands.infer_network.run import (
    _aggregate_column_rows_by_group,
    _aggregate_network_rows,
)


def _read_json(path: Path) -> dict:
    return json.loads(path.read_text(encoding="utf-8"))


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _read_rows(path: Path, *, delimiter: str = ",") -> list[dict]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle, delimiter=delimiter))


def _make_plan(tmp_path: Path, *, lengths: tuple[int, ...] = (4, 6)):
    # Interleaved columns and unequal course lengths expose accidental splitting
    # by position or averaging over observations rather than over trajectories.
    trajectories = {
        f"course_{index + 1}": [f"S{index + 1}_T{time}" for time in range(length)]
        for index, length in enumerate(lengths)
    }
    columns = [
        values[time]
        for time in range(max(lengths))
        for values in trajectories.values()
        if time < len(values)
    ]
    columns.insert(1, "steady")
    expression_path = tmp_path / "expression.tsv"
    with expression_path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(["gene", *columns])
        for gene in range(1, 4):
            writer.writerow(
                [f"G{gene}", *[gene + index / 10 for index in range(len(columns))]]
            )
    descriptors = []
    for series_id, trajectory in trajectories.items():
        for time, column in enumerate(trajectory):
            descriptors.append(
                {
                    "column": column,
                    "observation_type": "time_series",
                    "series_id": series_id,
                    "condition": "stimulus",
                    "replicate": f"bio_{series_id}",
                    "observation_id": column,
                    "technical_replicate": "tech1",
                    "timepoint": str(time * 0.5),
                    "time_unit": "hour",
                    "sampling_design": "longitudinal",
                }
            )
    descriptors.append(
        {
            "column": "steady",
            "observation_type": "steady_state",
            "series_id": "",
            "condition": "control",
            "replicate": "bio_steady",
            "observation_id": "steady",
            "technical_replicate": "tech1",
            "timepoint": "",
            "time_unit": "",
            "sampling_design": "",
        }
    )
    with (tmp_path / "column_descriptors.tsv").open(
        "w", encoding="utf-8", newline=""
    ) as handle:
        writer = csv.DictWriter(handle, fieldnames=list(descriptors[0]), delimiter="\t")
        writer.writeheader()
        writer.writerows(descriptors)
    manifest = tmp_path / "dataset-manifest.json"
    _write_json(
        manifest,
        {
            "schema_version": "1.0",
            "id": "series_fixture_manifest",
            "dataset": {
                "spec": {
                    "schema_version": "1.0",
                    "id": "series_fixture",
                    "name": "Series fixture",
                    "expression": {
                        "genes": 3,
                        "columns": len(columns),
                        "column_kind": "timepoints",
                        "expression_profile": "bulk",
                    },
                    "organism": {"taxonomic_group": "synthetic", "ncbi_taxon_id": None},
                },
                "expression_matrix": expression_path.name,
            },
            "extras": {"column_descriptors": "column_descriptors.tsv"},
        },
    )
    request = tmp_path / "tools-params.json"
    _write_json(
        request,
        {
            "runs": [
                {
                    "run_id": "grey",
                    "tool_id": "greynet",
                    "params": {"regressor": "RF", "win_len": 3},
                    "execution": {"mode": "series_aggregated"},
                    "resources": {"threads": 1, "ram_gb": 1, "timeout_seconds": 60},
                }
            ]
        },
    )
    preflight = preflight_infer_network(
        dataset_manifest_path=manifest, tools_params_path=request
    )
    assert preflight["runs"]["selected"] == ["grey"]
    run_dir = plan_infer_network(
        dataset_manifest_path=manifest,
        tools_params_path=request,
        output_dir=tmp_path / "inference",
        max_cores=2,
        max_ram_gb=4,
        planner="heuristic",
        output_profile="canonical",
        preflight_report=preflight,
    )
    return run_dir, trajectories, expression_path, descriptors


def _execute_mocked(
    run_dir: Path, trajectories: dict, *, failed_series: str | None = None
):
    plan = _read_json(run_dir / "plan.json")
    physical_by_id = {
        task["task_id"]: task for task in plan["runs"][0]["physical_tasks"]
    }
    seen = {}

    def fake_run_wave(*, wave, runtime_io_by_tool, **_kwargs):
        results = {}
        for task in wave.tasks:
            tool_io = runtime_io_by_tool[task.tool_id]
            series_id = physical_by_id[task.tool_id]["series_id"]
            expression = _read_rows(tool_io.io_dir / "expression.tsv", delimiter="\t")
            descriptors = _read_rows(
                tool_io.io_dir / "extra/column_descriptors.tsv", delimiter="\t"
            )
            expression_columns = list(expression[0])[1:]
            assert expression_columns == trajectories[series_id]
            assert [row["column"] for row in descriptors] == expression_columns
            assert {row["series_id"] for row in descriptors} == {series_id}
            assert {row["observation_type"] for row in descriptors} == {"time_series"}
            assert _read_json(tool_io.io_dir / "execution.json") == {"mode": "global"}
            assert not (tool_io.io_dir / "extra/groups.tsv").exists()
            seen[series_id] = (expression, descriptors)
            failed = series_id == failed_series
            network_path = tool_io.out_dir / "network.csv"
            if not failed:
                content = "source,target,score,sign,evidence,context\n"
                # The unequal lengths must not change the equal-trajectory mean.
                content += (
                    "G1,G2,1,?,native,global\n"
                    if series_id == "course_1"
                    else "G1,G2,3,?,native,global\n"
                )
                if series_id == "course_1":
                    content += "G2,G3,2,?,native,global\n"
                network_path.write_text(content, encoding="utf-8")
            log_path = tool_io.tool_dir / "container.log"
            log_path.write_text("mock child\n", encoding="utf-8")
            results[task.tool_id] = ToolExecutionResult(
                tool_id=task.tool_id,
                status="failed" if failed else "completed",
                exit_code=1 if failed else 0,
                measurement={"wall_time_seconds": 0.01},
                network_path=None if failed else str(network_path),
                progress_path=None,
                logs_path=str(log_path),
                error="test child failure" if failed else None,
            )
        return results

    with (
        patch("andrea.core.commands.infer_network.run._ensure_docker_cli"),
        patch(
            "andrea.core.commands.infer_network.run._run_wave",
            side_effect=fake_run_wave,
        ),
    ):
        if failed_series is not None:
            with pytest.raises(ValueError, match="All tool executions failed"):
                run_infer_network_plan(run_dir=run_dir, progress_poll_seconds=0.01)
        else:
            run_infer_network_plan(run_dir=run_dir, progress_poll_seconds=0.01)
    assert set(seen) == set(trajectories)
    return _read_json(run_dir / "run_report.json"), seen


def test_series_plan_estimates_each_complete_course_and_separates_aggregation(tmp_path):
    run_dir, trajectories, _expression, _descriptors = _make_plan(tmp_path)
    plan = _read_json(run_dir / "plan.json")
    logical = plan["runs"][0]
    assert logical["execution"] == {"mode": "series_aggregated"}
    assert {
        task["series_id"]: task["columns"] for task in logical["physical_tasks"]
    } == {series_id: len(columns) for series_id, columns in trajectories.items()}
    assert logical["physical_tasks_total"] == 2
    assert logical["postprocess"]["rule"] == "mean_signed_effect_by_series"
    assert logical["postprocess"]["eta_seconds"] > 0
    assert len(plan["waves"]) == 1
    assert plan["eta_total_seconds"] == pytest.approx(
        plan["waves"][0]["eta_seconds"] + logical["postprocess"]["eta_seconds"]
    )
    for task in plan["waves"][0]["tasks"]:
        features = task["eta_provenance"]["cost_features"]
        temporal = features["temporal_context"]
        assert features["n_genes"] == 3
        assert features["execution_mode"] == "global"
        assert features["n_columns"] == temporal["timepoints_per_series"]
        assert temporal["series_count"] == 1
        assert temporal["steady_state_samples"] == 0
        assert temporal["timepoints_per_series"] in {4, 6}
        assert task["timeout_seconds"] == 60
        assert "series_aggregation" not in task["eta_provenance"]


def test_series_execution_slices_both_inputs_retains_children_and_evaluates_global(
    tmp_path,
):
    run_dir, trajectories, expression_path, descriptor_rows = _make_plan(tmp_path)
    report, seen = _execute_mocked(run_dir, trajectories)
    expression_rows = _read_rows(expression_path, delimiter="\t")
    original_descriptors = {row["column"]: row for row in descriptor_rows}
    for series_id, (expression, descriptors) in seen.items():
        for actual, original in zip(expression, expression_rows):
            assert actual == {
                key: original[key] for key in ["gene", *trajectories[series_id]]
            }
        assert descriptors == [
            original_descriptors[column] for column in trajectories[series_id]
        ]
    result = report["tools"]["results"]["grey"]
    assert result["status"] == "completed"
    assert report["tools"]["completed_contexts"]["grey"] == ["global"]
    assert result["aggregation"] == {
        "rule": "mean_signed_effect_by_series",
        "series_count": 2,
        "completed_series_count": 2,
        "weighting": "equal_per_series",
    }
    network = _read_rows(run_dir / "tools/grey/io/out/network.csv")
    assert {(row["source"], row["target"]): float(row["score"]) for row in network} == {
        ("G1", "G2"): 2.0,
        ("G2", "G3"): 1.0,
    }
    assert {row["context"] for row in network} == {"global"}
    assert {row["sign"] for row in network} == {"?"}
    assert {row["evidence"] for row in network} == {"andrea_series_agg_mean_effect"}
    for child in result["child_results"].values():
        path = run_dir / child["network_path"]
        assert path.is_file()
        assert child["series_id"] in trajectories
        assert {row["context"] for row in _read_rows(path)} == {"global"}
    assert {
        row["context"] for row in _read_rows(run_dir / "merged_network_raw.csv")
    } == {"global"}

    truth_dir = tmp_path / "truth"
    truth_dir.mkdir()
    (truth_dir / "genes.txt").write_text("G1\nG2\nG3\n", encoding="utf-8")
    (truth_dir / "network.csv").write_text(
        "source,target,score,sign,evidence,context\nG1,G2,1,+,truth,global\n",
        encoding="utf-8",
    )
    manifest = truth_dir / "ground-truth-manifest.json"
    _write_json(
        manifest,
        {
            "schema_version": "1.0",
            "dataset_id": report["dataset"]["id"],
            "dataset_fingerprint": report["dataset"]["fingerprint"],
            "simulator_id": "fixture",
            "data_axes": {
                "measurement": "rna_expression",
                "resolution": "bulk",
                "column_kind": "timepoints",
                "experimental_design": "time_series",
            },
            "truth_requirements": {"contexts": ["global"]},
            "outputs": {"gene_universe": "genes.txt", "networks": "network.csv"},
            "candidate_space": {
                "sources": "genes.txt",
                "targets": "genes.txt",
                "allow_self_edges": False,
            },
        },
    )
    evaluation = evaluate_inference(
        run_report_path=run_dir / "run_report.json",
        ground_truth_manifest_path=manifest,
        output_dir=tmp_path / "evaluation",
        generate_view=False,
    )
    directed = next(row for row in evaluation["metrics"] if row["level"] == "directed")
    assert directed["tool_id"] == "grey"
    assert directed["context"] == "global"
    assert directed["status"] == "ok"


def test_series_failure_preserves_completed_children_without_partial_or_stale_global(
    tmp_path,
):
    run_dir, trajectories, _expression, _descriptors = _make_plan(tmp_path)
    _execute_mocked(run_dir, trajectories)
    parent_network = run_dir / "tools/grey/io/out/network.csv"
    assert parent_network.is_file()
    report, _seen = _execute_mocked(run_dir, trajectories, failed_series="course_2")
    result = report["tools"]["results"]["grey"]
    assert result["status"] == "failed"
    assert result["network_path"] is None
    assert not parent_network.exists()
    assert "requires all trajectories" in result["error"]
    assert report["tools"]["completed"] == []
    assert report["tools"]["completed_contexts"] == {}
    assert result["aggregation"]["completed_series_count"] == 1
    completed = next(
        child
        for child in result["child_results"].values()
        if child["status"] == "completed"
    )
    assert completed["series_id"] == "course_1"
    assert (run_dir / completed["network_path"]).is_file()


def test_one_series_aggregate_preserves_individual_scores(tmp_path):
    run_dir, trajectories, _expression, _descriptors = _make_plan(
        tmp_path, lengths=(4,)
    )
    report, _seen = _execute_mocked(run_dir, trajectories)
    result = report["tools"]["results"]["grey"]
    child = next(iter(result["child_results"].values()))
    individual = _read_rows(run_dir / child["network_path"])
    aggregate = _read_rows(run_dir / "tools/grey/io/out/network.csv")
    fields = ("source", "target", "score", "sign", "context")
    assert [[row[field] for field in fields] for row in aggregate] == [
        [row[field] for field in fields] for row in individual
    ]


@pytest.mark.parametrize("tampering", ["series_id", "duplicate_series", "columns"])
def test_series_execution_rejects_plan_partition_tampering(tmp_path, tampering):
    run_dir, _trajectories, _expression, _descriptors = _make_plan(tmp_path)
    plan_path = run_dir / "plan.json"
    plan = _read_json(plan_path)
    children = plan["runs"][0]["physical_tasks"]
    if tampering == "columns":
        children[0]["columns"] += 1
    else:
        children[0]["series_id"] = (
            children[1]["series_id"] if tampering == "duplicate_series" else "unplanned"
        )
    _write_json(plan_path, plan)
    with (
        patch("andrea.core.commands.infer_network.run._ensure_docker_cli"),
        patch("andrea.core.commands.infer_network.run._run_wave") as run_wave,
        pytest.raises(ValueError, match="planned series|distinct task and series_id"),
    ):
        run_infer_network_plan(run_dir=run_dir)
    run_wave.assert_not_called()


def test_shared_mean_retains_group_aggregation_signed_and_missing_edge_semantics():
    rows = [
        {
            "source": "G1",
            "target": "G2",
            "score": 1,
            "sign": "+",
            "context": "column:A",
        },
        {
            "source": "G1",
            "target": "G2",
            "score": 0.5,
            "sign": "-",
            "context": "column:B",
        },
        {
            "source": "G2",
            "target": "G1",
            "score": 2,
            "sign": "?",
            "context": "column:A",
        },
    ]
    grouped = list(
        _aggregate_column_rows_by_group(rows=rows, group_to_columns={"all": ["A", "B"]})
    )
    temporal = list(
        _aggregate_network_rows(
            rows=rows,
            context_to_output={"column:A": "global", "column:B": "global"},
            output_sizes={"global": 2},
            evidence="andrea_series_agg_mean_effect",
        )
    )
    fields = ("source", "target", "score", "sign")
    expected = [("G1", "G2", 0.25, "+"), ("G2", "G1", 1.0, "?")]
    assert [tuple(row[field] for field in fields) for row in grouped] == expected
    assert [tuple(row[field] for field in fields) for row in temporal] == expected
