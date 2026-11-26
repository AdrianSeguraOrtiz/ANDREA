"""HSTXGB follows existing catalog, requested-run, planner and GUI contracts."""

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
SPEC = _load_toolspec(TOOLS, "hstxgb")


@pytest.mark.parametrize(
    ("overrides", "status"),
    [
        ({}, "eligible"),
        ({"extras": {}}, "blocked"),
        ({"extras": {"column_descriptors": Path("/unreadable")}}, "warning"),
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
        dataset_id="hstxgb_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=Path("/unreadable"),
        extras={
            "column_descriptors": Path("/unreadable"),
            "tf_list": Path("/unreadable"),
        },
    )
    with patch(
        "andrea.core.shared.column_metadata.load_column_descriptors",
        side_effect=AssertionError("Catalog must not inspect file contents"),
    ):
        entry = _build_tool_compatibility_entry(
            tool_id="hstxgb",
            toolspec=SPEC,
            dataset=replace(dataset, **overrides),
            constraints=_load_schema_constraints(SCHEMAS),
            tool_origin="catalog",
            warning_code="catalog_warning",
        )
    assert entry["status"] == status


def request(tmp_path, params, mode="global"):
    params_path = tmp_path / "tools-params.json"
    params_path.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "run_id": "hstxgb_check",
                        "tool_id": "hstxgb",
                        "params": params,
                        "execution": {"mode": mode},
                        "resources": {"threads": 2, "ram_gb": 2},
                    }
                ]
            }
        )
    )
    manifest = FIXTURE / "dataset-manifest.json"
    report = preflight_infer_network(
        dataset_manifest_path=manifest, tools_params_path=params_path
    )
    return manifest, params_path, report


@pytest.mark.parametrize(
    ("params", "mode", "selected", "severity"),
    [
        ({}, "global", True, None),
        ({"k": 0}, "global", True, "warn"),
        ({"alpha": 0}, "global", True, "warn"),
        ({"k": -1}, "global", False, "block"),
        ({"k": 1.5}, "global", False, "block"),
        ({"alpha": 1.1}, "global", False, "block"),
        ({"iter_num": 0}, "global", False, "block"),
        ({"seed": -1}, "global", False, "block"),
        ({"seed": 4294967296}, "global", False, "block"),
        ({}, "group_native", False, "block"),
        ({}, "group_emulated", False, "block"),
    ],
)
def test_requested_run_uses_existing_parameter_and_execution_rules(
    tmp_path, params, mode, selected, severity
):
    _, _, report = request(tmp_path, params, mode)
    assert ("hstxgb_check" in report["runs"]["selected"]) == selected
    issues = report["runs"]["issues"].get("hstxgb_check", [])
    if severity:
        assert any(issue["severity"] == severity for issue in issues)
    else:
        assert not any(issue["severity"] == "block" for issue in issues)


def test_plan_routes_registered_inputs_and_reports_missing_cost(tmp_path):
    manifest, params, report = request(tmp_path, {"iter_num": 50})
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
    assert contract["runs"]["hstxgb_check"]["mounted_extra_inputs"] == [
        "column_descriptors",
        "tf_list",
    ]
    plan = json.loads((run_dir / "plan.json").read_text())
    assert plan["waves"][0]["tasks"][0]["eta_source"] == "fallback_no_cost"
    assert any("no cost.json" in warning for warning in plan["warnings"])


def test_gui_bootstrap_uses_same_spec_without_special_fields():
    tool = next(
        item for item in _load_tools_bootstrap()["tools"] if item["tool_id"] == "hstxgb"
    )
    assert tool["spec"] == SPEC
    assert tool["required_extras"] == ["column_descriptors"]
    assert tool["optional_extras"] == ["tf_list"]
    assert tool["conditional_required_extras"] == []
    assert tool["params_schema"] == SPEC["params"]
    assert tool["compatibility_rules"] == SPEC["compatibility_rules"]
    assert tool["default_params"] == {
        key: value["default"] for key, value in SPEC["params"].items()
    }
