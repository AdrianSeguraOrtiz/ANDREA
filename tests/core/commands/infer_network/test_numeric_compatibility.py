"""Catalog rules retain the established metadata/parameter-only language."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator

from andrea.core.commands.infer_network.commons.shared import DatasetContext
from andrea.core.commands.infer_network.commons.tool_rule_eval import (
    _collect_compatibility_rule_issues,
)

ROOT = Path(__file__).resolve().parents[4]


def collect(tmp_path, condition, *, catalog_scan=False):
    dataset = DatasetContext(
        "test",
        "timepoints",
        "bulk",
        "synthetic",
        None,
        4,
        16,
        tmp_path / "expression.tsv",
        {
            "tf_list": tmp_path / "unreadable-tfs.txt",
            "column_descriptors": tmp_path / "unreadable-metadata.tsv",
        },
    )
    return _collect_compatibility_rule_issues(
        tool_id="arbitrary_method",
        toolspec={
            "compatibility_rules": [
                {
                    "conditions": [condition],
                    "action": "block",
                    "message": "invalid dimension",
                }
            ]
        },
        dataset=dataset,
        resolved_params={"width": 3},
        resolved_execution={"mode": "global"},
        catalog_scan=catalog_scan,
    )


def test_declared_dimension_rule_does_not_open_input_files(tmp_path):
    assert collect(
        tmp_path,
        {"field": "dataset.expression.genes", "op": "lt", "value": 5},
        catalog_scan=True,
    ) == (["invalid dimension"], [], [])


def test_mutable_parameter_rule_is_deferred_until_requested_run(tmp_path):
    condition = {"field": "param.width", "op": "lt", "value": 4}
    assert collect(tmp_path, condition, catalog_scan=True) == (
        [],
        [],
        [],
    )
    assert collect(tmp_path, condition) == (["invalid dimension"], [], [])


@pytest.mark.parametrize("action", ["block", "warn"])
@pytest.mark.parametrize("field", ["param.width", "execution.mode"])
def test_catalog_never_evaluates_configuration_or_mixed_rules(tmp_path, action, field):
    from andrea.core.commands.infer_network.commons import tool_rule_eval

    dataset = DatasetContext(
        "test", "timepoints", "bulk", "synthetic", None, 4, 16,
        tmp_path / "unreadable-expression.tsv", {},
    )
    toolspec = {"compatibility_rules": [{
        "conditions": [
            {"field": "dataset.expression.genes", "op": "lt", "value": 5},
            {"field": field, "op": "eq", "value": 3 if field.startswith("param.") else "global"},
        ],
        "action": action,
        "message": "configured run only",
    }]}
    with patch.object(
        tool_rule_eval, "_compatibility_rule_matches",
        side_effect=AssertionError("Discovery must not evaluate configuration rules"),
    ):
        assert _collect_compatibility_rule_issues(
            tool_id="arbitrary_method", toolspec=toolspec, dataset=dataset,
            resolved_params={}, resolved_execution={}, catalog_scan=True,
        ) == ([], [], [])

    blocks, warnings, errors = _collect_compatibility_rule_issues(
        tool_id="arbitrary_method", toolspec=toolspec, dataset=dataset,
        resolved_params={"width": 3}, resolved_execution={"mode": "global"},
    )
    assert not errors
    assert (blocks, warnings) == (
        (["configured run only"], []) if action == "block"
        else ([], ["configured run only"])
    )


@pytest.mark.parametrize("kind,profile", [("timepoints", "bulk"), ("cells", "scrna")])
def test_full_catalog_discovery_does_not_resolve_any_configuration(tmp_path, kind, profile):
    from andrea.core.commands.infer_network.commons import tools
    from andrea.core.commands.infer_network.commons.catalog import (
        _load_schema_constraints, _resolve_catalog_paths,
    )

    tools_root, schemas_dir = _resolve_catalog_paths()
    specs = [json.loads(path.read_text()) for path in tools_root.glob("*/toolspec.json")]
    # Availability is sufficient for discovery; these paths deliberately do not exist.
    extras = {
        row["input"]: tmp_path / (row["input"] + ".tsv")
        for spec in specs
        for rows in spec.get("extra_inputs", {}).values()
        for row in rows
    }
    dataset = DatasetContext(
        "test", kind, profile, "plant", 4530, 10, 21,
        tmp_path / "unreadable-expression.tsv", extras,
    )
    with (
        patch.object(tools, "_resolve_tool_params", side_effect=AssertionError("No parameters in discovery")),
        patch.object(tools, "_resolve_run_execution", side_effect=AssertionError("No execution in discovery")),
        patch.object(tools, "_collect_conditional_input_issues", side_effect=AssertionError("No conditional input evaluation in discovery")),
    ):
        report = tools._scan_catalog_compatibility(
            tools_root=tools_root, dataset=dataset,
            constraints=_load_schema_constraints(schemas_dir),
        )
    assert report["tools_total"] == len(specs)
    assert report["eligible"]
    assert all(
        issue["code"] != "conditional_required"
        for bucket in ("eligible", "warning", "blocked")
        for entry in report[bucket] for issue in entry["issues"]
    )


@pytest.mark.parametrize(
    "field",
    [
        "dataset.temporal.series_count",
        "dataset.temporal.min_timepoints_per_series",
        "input.tf_list.count",
    ],
)
def test_file_content_facts_are_not_supported_compatibility_fields(tmp_path, field):
    blocks, warnings, errors = collect(
        tmp_path, {"field": field, "op": "lt", "value": 2}, catalog_scan=True
    )
    assert not blocks and not warnings
    assert errors and "unsupported compatibility field" in errors[0]


@pytest.mark.parametrize(
    "condition",
    [
        {"field": {"op": "add", "args": [1, 2]}, "op": "gt", "value": 1},
        {"field": "param.width", "op": "gt", "value_from": "param.other"},
        {"field": "param.width", "op": "gt", "value_from": "input.tf_list.count"},
        {"field": "dataset.temporal.series_count", "op": "gt", "value": 1},
    ],
)
def test_toolspec_schema_rejects_new_arithmetic_and_content_language(condition):
    schema = json.loads(
        (
            ROOT / "andrea/catalog_inference_tools/schemas/toolspec.schema.json"
        ).read_text()
    )
    validator = Draft202012Validator(
        {"$defs": schema["$defs"], "$ref": "#/$defs/condition"}
    )
    assert list(validator.iter_errors(condition))


def test_swing_rules_use_only_the_established_schema():
    schema = json.loads(
        (
            ROOT / "andrea/catalog_inference_tools/schemas/toolspec.schema.json"
        ).read_text()
    )
    spec = json.loads(
        (ROOT / "andrea/catalog_inference_tools/tools/swing/toolspec.json").read_text()
    )
    assert not list(Draft202012Validator(schema).iter_errors(spec))
    rules = json.dumps(spec["compatibility_rules"])
    assert "dataset.temporal" not in rules
    assert "input.tf_list.count" not in rules


def test_configuration_warning_stays_out_of_queued_and_runtime_issues(tmp_path):
    from andrea.core.commands.infer_network.commons.shared import ToolExecutionResult
    from andrea.core.commands.infer_network.plan import plan_infer_network
    from andrea.core.commands.infer_network.preflight import preflight_infer_network
    from andrea.core.commands.infer_network.run import run_infer_network_plan

    (tmp_path / "expression.tsv").write_text(
        "gene\tS1\tS2\tS3\nG1\t1\t2\t3\nG2\t3\t1\t2\nG3\t2\t3\t1\n"
    )
    manifest = tmp_path / "dataset-manifest.json"
    manifest.write_text(json.dumps({
        "schema_version": "1.0",
        "id": "warning_routing",
        "dataset": {
            "spec": {
                "schema_version": "1.0",
                "id": "warning_routing",
                "name": "Warning routing",
                "expression": {
                    "genes": 3, "columns": 3,
                    "column_kind": "samples", "expression_profile": "bulk",
                },
                "organism": {"taxonomic_group": "synthetic", "ncbi_taxon_id": None},
            },
            "expression_matrix": "expression.tsv",
        },
        "extras": {},
    }))
    params = tmp_path / "tools_params.json"
    params.write_text(json.dumps({"runs": [{
        "run_id": "pidc_configured",
        "tool_id": "pidc",
        "params": {"estimator": "dirichlet"},
        "resources": {"threads": 1, "ram_gb": 1},
    }]}))
    preflight = preflight_infer_network(
        dataset_manifest_path=manifest, tools_params_path=params,
    )
    config_warnings = [
        issue for issue in preflight["runs"]["issues"]["pidc_configured"]
        if issue["severity"] == "warn" and issue["code"] == "compatibility_rule"
    ]
    assert len(config_warnings) == 1
    message = config_warnings[0]["message"]
    run_dir = plan_infer_network(
        dataset_manifest_path=manifest, tools_params_path=params,
        output_dir=tmp_path / "out", max_cores=1, max_ram_gb=2,
        planner="heuristic", output_profile="canonical", preflight_report=preflight,
    )

    def check_queued_state():
        state = json.loads((run_dir / "runtime/execution_state.json").read_text())
        assert state["tools"]["pidc_configured"]["status"] == "queued"
        assert state["tools"]["pidc_configured"]["warnings"] == []
        assert state["logical_runs"]["pidc_configured"]["warnings"] == []

    def fake_run_wave(*, wave, runtime_io_by_tool, state_writer, **_kwargs):
        entry = state_writer.payload["tools"]["pidc_configured"]
        assert entry["status"] == "running"
        assert entry["warnings"] == []
        assert state_writer.payload["logical_runs"]["pidc_configured"]["warnings"] == []
        network_path = runtime_io_by_tool["pidc_configured"].out_dir / "network.csv"
        network_path.write_text(
            "source,target,score,sign,evidence,context\nG1,G2,0.8,?,association,global\n"
        )
        return {"pidc_configured": ToolExecutionResult(
            tool_id="pidc_configured", status="completed", exit_code=0,
            measurement={"wall_time_seconds": 0.1}, network_path=str(network_path),
            progress_path=None, logs_path=None, error=None,
        )}

    with (
        patch("andrea.core.commands.infer_network.run._ensure_docker_cli", side_effect=check_queued_state),
        patch("andrea.core.commands.infer_network.run._run_wave", side_effect=fake_run_wave) as runner,
    ):
        run_infer_network_plan(run_dir=run_dir)
    runner.assert_called_once()
    report = json.loads((run_dir / "run_report.json").read_text())
    matching = [issue for issue in report["issues"] if message in issue["message"]]
    assert matching == [{
        "severity": "warn", "code": "compatibility_rule",
        "message": f"[pidc_configured] {message}",
    }]
    state = json.loads((run_dir / "runtime/execution_state.json").read_text())
    assert state["tools"]["pidc_configured"]["status"] == "completed"
    assert state["tools"]["pidc_configured"]["warnings"] == []
    assert state["logical_runs"]["pidc_configured"]["warnings"] == []
