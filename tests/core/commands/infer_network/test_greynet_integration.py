"""GreyNet follows existing catalog, requested-run, planner and GUI contracts."""

from dataclasses import replace
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from andrea.core.commands.infer_network.commons.catalog import (
    _load_schema_constraints,
    _resolve_catalog_paths,
)
from andrea.core.commands.infer_network.commons.shared import DatasetContext
from andrea.core.commands.infer_network.commons.tools import (
    _build_tool_compatibility_entry,
    _load_toolspec,
)
from andrea.core.commands.infer_network.plan import plan_infer_network
from andrea.core.commands.infer_network.preflight import preflight_infer_network
from andrea.gui.infer_network.server import _load_tools_bootstrap

ROOT = Path(__file__).resolve().parents[4]
FIXTURE = ROOT / "wrappers/inference_tools/tests/fixtures/bulk_time_series_complete"
TOOLS, SCHEMAS = _resolve_catalog_paths()
SPEC = _load_toolspec(TOOLS, "greynet")


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({}, "eligible"),
        ({"extras": {}}, "blocked"),
        ({"extras": {"column_descriptors": Path("/unreadable")}}, "eligible"),
        ({"column_kind": "samples"}, "blocked"),
        ({"expression_profile": "scrna"}, "blocked"),
        ({"expression_profile": "mixed"}, "eligible"),
        ({"genes": 1}, "blocked"),
        ({"taxonomic_group": "animal", "ncbi_taxon_id": 9606}, "eligible"),
        ({"taxonomic_group": "bacteria", "ncbi_taxon_id": 562}, "eligible"),
    ],
)
def test_catalog_uses_declared_metadata_without_reading_inputs(overrides, status):
    dataset = DatasetContext(
        dataset_id="greynet_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=Path("/unreadable"),
        extras={
            "column_descriptors": Path("/unreadable"),
        },
    )
    with patch(
        "andrea.core.shared.column_metadata.load_column_descriptors",
        side_effect=AssertionError("Catalog must not inspect file contents"),
    ):
        entry = _build_tool_compatibility_entry(
            tool_id="greynet",
            toolspec=SPEC,
            dataset=replace(dataset, **overrides),
            constraints=_load_schema_constraints(SCHEMAS),
            tool_origin="catalog",
            warning_code="catalog_warning",
        )
    assert entry["status"] == status


def request(tmp_path, params, mode="series_aggregated"):
    params_path = tmp_path / "tools-params.json"
    params_path.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "run_id": "greynet_check",
                        "tool_id": "greynet",
                        "params": params,
                        "execution": {"mode": mode},
                        "resources": {"threads": 2, "ram_gb": 2},
                    }
                ]
            }
        )
    )
    manifest = FIXTURE / "dataset-manifest-single-course.json"
    report = preflight_infer_network(
        dataset_manifest_path=manifest, tools_params_path=params_path
    )
    return manifest, params_path, report


@pytest.mark.parametrize(
    ("params", "mode", "selected", "severity"),
    [
        ({}, "series_aggregated", True, None),
        ({"regressor": "Xgboost"}, "series_aggregated", True, "warn"),
        ({"regressor": "Lasso"}, "series_aggregated", True, None),
        ({"regressor": "Ridge"}, "series_aggregated", True, None),
        ({"regressor": "Lasso", "seed": 17}, "series_aggregated", True, "warn"),
        ({"grey_threshold": 0}, "series_aggregated", True, "warn"),
        ({"rho": 0}, "series_aggregated", True, "warn"),
        ({"win_len": 1}, "series_aggregated", False, "block"),
        ({"win_len": 2}, "series_aggregated", False, "block"),
        ({"win_len": -1}, "series_aggregated", False, "block"),
        ({"lag": 0}, "series_aggregated", False, "block"),
        ({"max_win": 2}, "series_aggregated", False, "block"),
        ({"grey_threshold": 1.1}, "series_aggregated", False, "block"),
        ({"rho": -0.1}, "series_aggregated", False, "block"),
        ({"regressor": "other"}, "series_aggregated", False, "block"),
        ({"seed": -1}, "series_aggregated", False, "block"),
        ({"seed": 4294967296}, "series_aggregated", False, "block"),
        ({}, "global", False, "block"),
        ({}, "group_native", False, "block"),
        ({}, "group_emulated", False, "block"),
    ],
)
def test_requested_run_uses_existing_parameter_and_execution_rules(
    tmp_path, params, mode, selected, severity
):
    _, _, report = request(tmp_path, params, mode)
    assert ("greynet_check" in report["runs"]["selected"]) == selected
    issues = report["runs"]["issues"].get("greynet_check", [])
    if severity:
        assert any(issue["severity"] == severity for issue in issues)
    else:
        assert not any(issue["severity"] == "block" for issue in issues)


def test_plan_routes_registered_inputs_and_reports_missing_cost(tmp_path):
    manifest, params, report = request(tmp_path, {"regressor": "Ridge"})
    run_dir = plan_infer_network(
        dataset_manifest_path=manifest,
        tools_params_path=params,
        output_dir=tmp_path / "plan",
        max_cores=2,
        max_ram_gb=2,
        planner="heuristic",
        preflight_report=report,
    )
    contract = json.loads((run_dir / "input/runtime-input-contract.json").read_text())
    assert contract["runs"]["greynet_check"]["mounted_extra_inputs"] == [
        "column_descriptors",
    ]
    plan = json.loads((run_dir / "plan.json").read_text())
    assert plan["waves"][0]["tasks"][0]["eta_source"] == "fallback_no_cost"
    assert any("no cost.json" in warning for warning in plan["warnings"])


def test_gui_bootstrap_uses_same_spec_without_special_fields():
    tool = next(
        item
        for item in _load_tools_bootstrap()["tools"]
        if item["tool_id"] == "greynet"
    )
    assert tool["spec"] == SPEC
    assert tool["required_extras"] == ["column_descriptors"]
    assert tool["optional_extras"] == []
    assert tool["conditional_required_extras"] == []
    assert tool["params_schema"] == SPEC["params"]
    assert tool["compatibility_rules"] == SPEC["compatibility_rules"]
    assert tool["default_params"] == {
        key: value["default"] for key, value in SPEC["params"].items()
    }


def test_multicourse_preflight_partitions_complete_trajectories(tmp_path):
    _, params_path, _ = request(tmp_path, {"regressor": "Ridge"})
    report = preflight_infer_network(
        dataset_manifest_path=FIXTURE / "dataset-manifest-no-tf.json",
        tools_params_path=params_path,
    )
    assert report["runs"]["selected"] == ["greynet_check"]
    summary = report["runs"]["temporal_validation"]["greynet_check"]
    partitions = summary["series_partitions"]
    assert len(partitions) == 6
    assert len({part["series_id"] for part in partitions}) == 6
    all_columns = []
    for part in partitions:
        child = part["temporal_summary"]
        assert len(part["columns"]) == 21
        assert child["columns"] == child["observations"] == 21
        assert child["observation_counts"] == {"time_series": 21, "steady_state": 0}
        assert len(child["series"]) == 1
        assert child["steady_state_columns"] == []
        assert "sha256" not in child
        assert set(child["observations_by_column"]) == set(part["columns"])
        assert {
            row["series_id"] for row in child["observations_by_column"].values()
        } == {part["series_id"]}
        assert {edge["series_id"] for edge in child["longitudinal_transitions"]} == {
            part["series_id"]
        }
        all_columns.extend(part["columns"])
    assert len(set(all_columns)) == 126
    assert set(all_columns) == set(summary["time_series_columns"])
    assert not set(all_columns).intersection(summary["steady_state_columns"])


def test_series_capability_requires_descriptors_and_temporal_only_contract():
    from copy import deepcopy
    from andrea.core.commands.infer_network.commons.tools import (
        _parse_execution_capabilities,
    )

    assert _parse_execution_capabilities(tool_id="greynet", toolspec=SPEC) == [
        "series_aggregated"
    ]
    invalid = deepcopy(SPEC)
    invalid["extra_inputs"]["required"] = []
    with pytest.raises(ValueError, match="runtime-delivered column_descriptors"):
        _parse_execution_capabilities(tool_id="greynet", toolspec=invalid)
    invalid = deepcopy(SPEC)
    invalid["temporal_requirements"]["observation_types"].append("steady_state")
    with pytest.raises(ValueError, match="only time_series"):
        _parse_execution_capabilities(tool_id="greynet", toolspec=invalid)


def test_physical_series_limit_does_not_block_aggregated_request():
    from andrea.core.commands.infer_network.commons.tools import (
        _validate_requested_temporal_inputs,
    )

    # Use the real fixture axes while exercising the native-vs-orchestrated
    # scientific contract without reading any files during catalog filtering.
    dataset = DatasetContext(
        dataset_id="series_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=FIXTURE / "expression.tsv",
        extras={"column_descriptors": FIXTURE / "column_descriptors.tsv"},
    )
    _, errors, _ = _validate_requested_temporal_inputs(
        toolspec=SPEC,
        dataset=dataset,
        resolved_execution={"mode": "global"},
    )
    assert errors == ["tool accepts at most 1 series per physical execution"]
    summary, errors, _ = _validate_requested_temporal_inputs(
        toolspec=SPEC,
        dataset=dataset,
        resolved_execution={"mode": "series_aggregated"},
    )
    assert errors == []
    assert len(summary["series_partitions"]) == 6


@pytest.mark.parametrize(
    "extra",
    ["groups", "column_phenotypes", "chromatin_accessibility", "prior_grn_by_group"],
)
def test_aggregation_blocks_only_active_unsliced_column_dependent_inputs(extra):
    from copy import deepcopy
    from andrea.core.commands.infer_network.commons.tools import (
        _validate_requested_temporal_inputs,
    )

    dataset = DatasetContext(
        dataset_id="series_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=FIXTURE / "expression.tsv",
        extras={
            "column_descriptors": FIXTURE / "column_descriptors.tsv",
            extra: Path("/unreadable"),
        },
    )
    spec = deepcopy(SPEC)
    # Supplied but undeclared inputs are not mounted and do not block a run.
    _, errors, _ = _validate_requested_temporal_inputs(
        toolspec=spec,
        dataset=dataset,
        resolved_execution={"mode": "series_aggregated"},
    )
    assert errors == []
    spec["params"]["use_extra"] = {"type": "bool", "default": False}
    spec["extra_inputs"].setdefault("conditional_required", []).append(
        {
            "input": extra,
            "param": "use_extra",
            "op": "eq",
            "value": True,
            "delivery": "runtime",
            "usage": "Additional runtime metadata.",
            "message": "The selected configuration needs this metadata.",
        }
    )
    _, errors, _ = _validate_requested_temporal_inputs(
        toolspec=spec,
        dataset=dataset,
        resolved_execution={"mode": "series_aggregated"},
        resolved_params={"use_extra": False},
    )
    assert errors == []
    _, errors, _ = _validate_requested_temporal_inputs(
        toolspec=spec,
        dataset=dataset,
        resolved_execution={"mode": "series_aggregated"},
        resolved_params={"use_extra": True},
    )
    assert len(errors) == 1
    assert "cannot partition these active column-dependent inputs" in errors[0]
    assert extra in errors[0]
    _, errors, _ = _validate_requested_temporal_inputs(
        toolspec=spec,
        dataset=replace(dataset, extras={**dataset.extras, extra: None}),
        resolved_execution={"mode": "series_aggregated"},
        resolved_params={"use_extra": True},
    )
    # Missing required inputs are handled by the ordinary requirement validator;
    # a null path must not be reported as an unsupported supplied partition.
    assert errors == []


def test_aggregation_keeps_conditional_descriptors_in_physical_mounts():
    from copy import deepcopy
    from andrea.core.commands.infer_network.commons.tools import (
        _build_runtime_input_snapshot,
    )

    spec = deepcopy(SPEC)
    spec["extra_inputs"]["required"] = []
    spec["extra_inputs"]["conditional_required"] = [
        {
            "input": "column_descriptors",
            "execution": "mode",
            "op": "eq",
            "value": "series_aggregated",
            "delivery": "runtime",
            "usage": "Partition and validate complete trajectories.",
            "message": "Descriptors are required for trajectory inference.",
        }
    ]
    snapshot = _build_runtime_input_snapshot(
        run_id="series_request",
        catalog_tool_id="greynet",
        tool_origin="catalog",
        toolspec=spec,
        resolved_params={},
        resolved_execution={"mode": "series_aggregated"},
        available_extra_inputs={"column_descriptors", "groups"},
    )
    assert snapshot["active_extra_inputs"] == ["column_descriptors"]
    assert snapshot["mounted_extra_inputs"] == ["column_descriptors"]
