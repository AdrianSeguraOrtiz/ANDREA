"""BINGO joins the existing catalog, temporal validation and planning paths.

These tests use the shared temporal example without fitting models or starting
containers. Declared axes and input availability determine catalog eligibility;
scientific file contents are checked only for requested temporal executions.
"""

from __future__ import annotations

import csv
import json
import shutil
from dataclasses import replace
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

ROOT = Path(__file__).resolve().parents[4]
FIXTURE = ROOT / "wrappers/inference_tools/tests/fixtures/bulk_time_series_complete"
TOOLS, SCHEMAS = _resolve_catalog_paths()
CONSTRAINTS = _load_schema_constraints(SCHEMAS)
RUN_ID = "bingo_review"


def catalog_entry(tmp_path, **overrides):
    dataset = DatasetContext(
        dataset_id="bingo_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=tmp_path / "unreadable-expression.tsv",
        extras={
            "column_descriptors": tmp_path / "unreadable-descriptors.tsv",
            "tf_list": tmp_path / "unreadable-tfs.txt",
        },
    )
    with patch(
        "andrea.core.shared.column_metadata.load_column_descriptors",
        side_effect=AssertionError("catalog must not inspect scientific metadata"),
    ):
        return _build_tool_compatibility_entry(
            tool_id="bingo",
            toolspec=_load_toolspec(TOOLS, "bingo"),
            dataset=replace(dataset, **overrides),
            constraints=CONSTRAINTS,
            tool_origin="catalog",
            warning_code="catalog_warning",
        )


@pytest.mark.parametrize(
    "kind,profile,expected",
    [
        ("timepoints", "bulk", "eligible"),
        ("timepoints", "mixed", "eligible"),
        ("timepoints", "scrna", "blocked"),
        ("timepoints", "spatial", "blocked"),
        ("timepoints", "unknown", "blocked"),
        ("samples", "bulk", "blocked"),
        ("conditions", "bulk", "blocked"),
        ("perturbations", "bulk", "blocked"),
        ("cells", "scrna", "blocked"),
        ("spots", "spatial", "blocked"),
        ("metacells", "scrna", "blocked"),
    ],
)
def test_declared_axes_use_standard_catalog_compatibility(
    tmp_path, kind, profile, expected
):
    entry = catalog_entry(tmp_path, column_kind=kind, expression_profile=profile)
    assert entry["status"] == expected


@pytest.mark.parametrize("group", sorted(CONSTRAINTS.taxonomic_groups))
def test_general_gene_algorithm_adds_no_species_restriction(tmp_path, group):
    entry = catalog_entry(
        tmp_path,
        taxonomic_group=group,
        ncbi_taxon_id=None if group in {"synthetic", "unknown"} else 1,
    )
    assert entry["status"] == "eligible"
    assert not any("5000" in issue["message"] for issue in entry["issues"])


def test_input_availability_uses_existing_required_extra_rule(tmp_path):
    assert catalog_entry(tmp_path, extras={})["status"] == "blocked"
    assert catalog_entry(tmp_path)["status"] == "eligible"
    missing_optional = catalog_entry(
        tmp_path, extras={"column_descriptors": tmp_path / "unreadable-descriptors.tsv"}
    )
    assert missing_optional["status"] == "warning"
    assert not any("5000" in issue["message"] for issue in missing_optional["issues"])
    assert catalog_entry(tmp_path, genes=1)["status"] == "blocked"


@pytest.fixture
def dataset(tmp_path):
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    return tmp_path


def request(dataset, *, params=None, mode="global", tool_id="bingo"):
    params_path = dataset / "review-tools-params.json"
    params_path.write_text(
        json.dumps(
            {
                "runs": [
                    {
                        "run_id": RUN_ID,
                        "tool_id": tool_id,
                        "params": params or {},
                        "execution": {"mode": mode},
                        "resources": {"threads": 1, "ram_gb": 2},
                    }
                ]
            }
        )
    )
    manifest = dataset / "dataset-manifest.json"
    return (
        manifest,
        params_path,
        preflight_infer_network(
            dataset_manifest_path=manifest, tools_params_path=params_path
        ),
    )


def run_issues(report, *, severity=None):
    return [
        issue
        for issue in report["runs"]["issues"].get(RUN_ID, [])
        if severity is None or issue["severity"] == severity
    ]


def change_metadata(dataset, transform):
    path = dataset / "column_descriptors.tsv"
    with path.open() as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        headings, rows = reader.fieldnames, list(reader)
    transform(rows)
    with path.open("w") as handle:
        writer = csv.DictWriter(handle, fieldnames=headings, delimiter="\t")
        writer.writeheader()
        writer.writerows(rows)


def test_shared_example_selects_only_temporal_observations(dataset):
    _, _, report = request(dataset)
    assert report["runs"]["selected"] == [RUN_ID]
    assert not run_issues(report, severity="block")
    selection = report["runs"]["observation_selection"][RUN_ID]
    assert selection["columns"] == 126
    assert len(selection["time_series_columns"]) == 126
    assert selection["steady_state_columns"] == []
    assert len(selection["ignored_columns"]) == 6
    assert any("ignores 6 columns" in issue["message"] for issue in run_issues(report))


@pytest.mark.parametrize(
    "params",
    [
        {"its": 0},
        {"nstep": 0},
        {"nr_pi": 0},
        {"Theur": -1},
        {"chains": 0},
        {"seed": -1},
        {"seed": 4294967296},
        {"etraj": 2},
        {"ebeta": -0.1},
    ],
)
def test_invalid_public_parameters_block_requested_run(dataset, params):
    _, _, report = request(dataset, params=params)
    assert report["runs"]["selected"] == []
    assert any(issue["severity"] == "block" for issue in run_issues(report))


@pytest.mark.parametrize(
    "params, warns",
    [
        ({"chains": 1, "its": 10000}, True),
        ({"chains": 1, "its": 49990}, True),
        ({"chains": 1, "its": 50000}, False),
        ({"chains": 5, "its": 10000}, False),
    ],
)
def test_sample_recommendation_belongs_to_requested_run_not_catalog(dataset, params, warns):
    _, _, report = request(dataset, params=params)
    assert report["runs"]["selected"] == [RUN_ID]
    sample_warnings = [
        issue for issue in run_issues(report, severity="warn")
        if "5000 retained network samples" in issue["message"]
    ]
    assert bool(sample_warnings) is warns
    for entries in report["catalog"].values():
        if isinstance(entries, list):
            for entry in entries:
                if isinstance(entry, dict) and entry.get("tool_id") == "bingo":
                    assert not any("5000" in issue["message"] for issue in entry["issues"])


def test_heuristic_temperature_uses_existing_warning_rules(dataset):
    _, _, report = request(dataset, params={"Theur": 2})
    assert report["runs"]["selected"] == [RUN_ID]
    assert any(
        issue["code"] == "compatibility_rule"
        for issue in run_issues(report, severity="warn")
    )


def test_irregular_observed_times_do_not_change_catalog_filtering(dataset):
    _, _, before = request(dataset)

    def irregular(rows):
        temporal = next(row for row in rows if row["observation_type"] == "time_series")
        temporal["timepoint"] = str(float(temporal["timepoint"]) + 0.1)

    change_metadata(dataset, irregular)
    _, _, after = request(dataset)
    assert before["catalog"] == after["catalog"]
    assert after["runs"]["selected"] == [RUN_ID]
    assert not run_issues(after, severity="block")
    _, _, generic = request(dataset, tool_id="genie3")
    assert generic["runs"]["selected"] == [RUN_ID]
    assert generic["runs"]["temporal_validation"] == {}


@pytest.mark.parametrize("mode", ["group_native", "group_emulated", "column_native"])
def test_unsupported_execution_modes_use_standard_validation(dataset, mode):
    _, _, report = request(dataset, mode=mode)
    assert report["runs"]["selected"] == []
    assert any(issue["code"] == "invalid_execution" for issue in run_issues(report))


def test_metadata_needed_only_for_requested_temporal_tool(dataset):
    path = dataset / "dataset-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["extras"].pop("column_descriptors")
    path.write_text(json.dumps(manifest))
    _, _, temporal = request(dataset)
    assert temporal["runs"]["selected"] == []
    assert any(item["tool_id"] == "bingo" for item in temporal["catalog"]["blocked"])
    _, _, generic = request(dataset, tool_id="genie3")
    assert generic["runs"]["selected"] == [RUN_ID]


def test_plan_uses_standard_missing_cost_and_runtime_input_firewall(dataset):
    manifest, params, report = request(dataset)
    run_dir = plan_infer_network(
        dataset_manifest_path=manifest,
        tools_params_path=params,
        output_dir=dataset / "plan-only",
        max_cores=1,
        max_ram_gb=2,
        planner="heuristic",
        preflight_report=report,
    )
    plan = json.loads((run_dir / "plan.json").read_text())
    contract = json.loads((run_dir / "input/runtime-input-contract.json").read_text())
    assert len(plan["waves"]) == 1
    assert len(plan["waves"][0]["tasks"]) == 1
    assert plan["waves"][0]["tasks"][0]["eta_source"] == "fallback_no_cost"
    assert any("no cost.json" in warning for warning in plan["warnings"])
    assert contract["runs"][RUN_ID]["mounted_extra_inputs"] == [
        "column_descriptors",
        "tf_list",
    ]


def test_gui_uses_same_catalog_contract_without_new_input_types():
    from andrea.gui.infer_network.server import _load_tools_bootstrap

    spec = _load_toolspec(TOOLS, "bingo")
    tool = next(
        item for item in _load_tools_bootstrap()["tools"] if item["tool_id"] == "bingo"
    )
    assert tool["spec"] == spec
    assert tool["accepts"] == ["timepoints"]
    assert tool["required_extras"] == ["column_descriptors"]
    assert tool["optional_extras"] == ["tf_list"]
    assert tool["conditional_required_extras"] == []
    assert tool["compatibility_rules"] == spec["compatibility_rules"]
    assert tool["params_schema"] == spec["params"]
