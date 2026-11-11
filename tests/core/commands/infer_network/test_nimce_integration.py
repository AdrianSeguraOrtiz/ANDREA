"""NIMCE joins the existing catalog, temporal validation and planning paths.

These tests use the shared temporal example without fitting models or starting
containers. Declared axes and input availability determine catalog eligibility;
scientific file contents are checked only for requested temporal executions.
"""

from __future__ import annotations

import csv
from dataclasses import replace
import json
from pathlib import Path
import shutil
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
RUN_ID = "nimce_review"


def catalog_entry(tmp_path, **overrides):
    dataset = DatasetContext(
        dataset_id="nimce_contract",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=8,
        columns=132,
        expression_matrix_path=tmp_path / "unreadable-expression.tsv",
        extras={"column_descriptors": tmp_path / "unreadable-descriptors.tsv"},
    )
    with patch(
        "andrea.core.shared.column_metadata.load_column_descriptors",
        side_effect=AssertionError("catalog must not inspect scientific metadata"),
    ):
        return _build_tool_compatibility_entry(
            tool_id="nimce",
            toolspec=_load_toolspec(TOOLS, "nimce"),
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


def test_input_availability_uses_existing_required_extra_rule(tmp_path):
    assert catalog_entry(tmp_path, extras={})["status"] == "blocked"
    assert catalog_entry(tmp_path)["status"] == "eligible"
    assert catalog_entry(tmp_path, genes=1)["status"] == "blocked"


@pytest.fixture
def dataset(tmp_path):
    shutil.copytree(FIXTURE, tmp_path, dirs_exist_ok=True)
    return tmp_path


def request(dataset, *, params=None, mode="global", tool_id="nimce"):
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
    return manifest, params_path, preflight_infer_network(
        dataset_manifest_path=manifest, tools_params_path=params_path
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
        {"window_num": 2},
        {"window_num": 3.5},
        {"time_lag": 1},
        {"h": -0.1},
        {"lamda2": -0.1},
        {"seed": -1},
        {"seed": 4294967296},
    ],
)
def test_invalid_public_parameters_block_requested_run(dataset, params):
    _, _, report = request(dataset, params=params)
    assert report["runs"]["selected"] == []
    assert any(issue["code"] == "invalid_params" for issue in run_issues(report))


@pytest.mark.parametrize(
    "params", [{"window_num": 4}, {"window_num": 4, "time_lag": 3}]
)
def test_extended_recurrences_use_existing_compatibility_warning(dataset, params):
    _, _, report = request(dataset, params=params)
    assert report["runs"]["selected"] == [RUN_ID]
    assert not run_issues(report, severity="block")
    assert any(
        issue["code"] == "compatibility_rule"
        for issue in run_issues(report, severity="warn")
    )


def test_zero_bandwidth_uses_existing_declarative_rule_block(dataset):
    _, _, report = request(dataset, params={"h": 0})
    assert report["runs"]["selected"] == []
    assert any(
        issue["code"] == "compatibility_rule" and "strictly positive" in issue["message"]
        for issue in run_issues(report, severity="block")
    )


@pytest.mark.parametrize("mode", ["group_native", "group_emulated", "column_native"])
def test_unsupported_execution_modes_use_standard_validation(dataset, mode):
    _, _, report = request(dataset, mode=mode)
    assert report["runs"]["selected"] == []
    assert any(issue["code"] == "invalid_execution" for issue in run_issues(report))


def test_temporal_contents_do_not_filter_catalog_or_other_tools(dataset):
    _, _, before = request(dataset)

    def irregular(rows):
        temporal = next(row for row in rows if row["observation_type"] == "time_series")
        temporal["timepoint"] = str(float(temporal["timepoint"]) + 0.1)

    change_metadata(dataset, irregular)
    _, _, after = request(dataset)
    assert before["catalog"] == after["catalog"]
    assert after["runs"]["selected"] == []
    assert any(
        issue["code"] == "temporal_validation" and "regular sampling" in issue["message"]
        for issue in run_issues(after, severity="block")
    )
    _, _, generic = request(dataset, tool_id="genie3")
    assert generic["runs"]["selected"] == [RUN_ID]
    assert generic["runs"]["temporal_validation"] == {}


def test_regular_courses_can_have_different_time_origins(dataset):
    def shift_course(rows):
        course = next(row["series_id"] for row in rows if row["series_id"])
        for row in rows:
            if row["series_id"] == course:
                row["timepoint"] = str(float(row["timepoint"]) + 0.25)

    change_metadata(dataset, shift_course)
    _, _, report = request(dataset)
    assert report["runs"]["selected"] == [RUN_ID]
    assert not run_issues(report, severity="block")


def test_too_short_courses_block_only_the_requested_run(dataset):
    retained = set()

    def shorten(rows):
        counts = {}
        for row in rows:
            series = row["series_id"]
            if not series or counts.get(series, 0) < 2:
                retained.add(row["column"])
                counts[series] = counts.get(series, 0) + 1
        rows[:] = [row for row in rows if row["column"] in retained]

    change_metadata(dataset, shorten)
    expression = dataset / "expression.tsv"
    with expression.open() as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    indexes = [0] + [i for i, column in enumerate(rows[0]) if column in retained]
    with expression.open("w") as handle:
        csv.writer(handle, delimiter="\t").writerows(
            [row[i] for i in indexes] for row in rows
        )
    manifest_path = dataset / "dataset-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["dataset"]["spec"]["expression"]["columns"] = len(indexes) - 1
    manifest_path.write_text(json.dumps(manifest))
    _, _, report = request(dataset)
    assert report["runs"]["selected"] == []
    assert any(
        item["tool_id"] == "nimce" for item in report["catalog"]["eligible"]
    )
    assert any(
        issue["code"] == "temporal_validation" and "at least 3" in issue["message"]
        for issue in run_issues(report, severity="block")
    )


def test_unused_stationary_technical_duplicates_do_not_block(dataset):
    def duplicate_unused_observation(rows):
        steady = [row for row in rows if row["observation_type"] == "steady_state"]
        for key in ("condition", "replicate", "observation_id"):
            steady[0][key] = steady[1][key]
        steady[0]["technical_replicate"] = "measurement-2"

    change_metadata(dataset, duplicate_unused_observation)
    _, _, report = request(dataset)
    assert report["runs"]["selected"] == [RUN_ID]
    assert not run_issues(report, severity="block")
    assert len(report["runs"]["observation_selection"][RUN_ID]["ignored_columns"]) == 6


def test_selected_technical_duplicates_use_existing_temporal_requirement(dataset):
    original_column = None
    duplicate_column = "temporal_measurement_2"

    def duplicate_selected_observation(rows):
        nonlocal original_column
        temporal = next(row for row in rows if row["observation_type"] == "time_series")
        original_column = temporal["column"]
        rows.append(
            {
                **temporal,
                "column": duplicate_column,
                "technical_replicate": "measurement-2",
            }
        )

    change_metadata(dataset, duplicate_selected_observation)
    expression = dataset / "expression.tsv"
    with expression.open() as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    index = rows[0].index(original_column)
    rows[0].append(duplicate_column)
    for row in rows[1:]:
        row.append(row[index])
    with expression.open("w") as handle:
        csv.writer(handle, delimiter="\t").writerows(rows)
    manifest_path = dataset / "dataset-manifest.json"
    manifest = json.loads(manifest_path.read_text())
    manifest["dataset"]["spec"]["expression"]["columns"] += 1
    manifest_path.write_text(json.dumps(manifest))
    _, _, report = request(dataset)
    assert report["runs"]["selected"] == []
    assert any(
        issue["code"] == "temporal_validation"
        and "rejects technical replicates" in issue["message"]
        for issue in run_issues(report, severity="block")
    )


def test_metadata_needed_only_for_requested_temporal_tool(dataset):
    path = dataset / "dataset-manifest.json"
    manifest = json.loads(path.read_text())
    manifest["extras"].pop("column_descriptors")
    path.write_text(json.dumps(manifest))
    _, _, temporal = request(dataset)
    assert temporal["runs"]["selected"] == []
    assert any(
        item["tool_id"] == "nimce" for item in temporal["catalog"]["blocked"]
    )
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
    assert contract["runs"][RUN_ID]["mounted_extra_inputs"] == ["column_descriptors"]


def test_gui_uses_same_catalog_contract_without_new_input_types():
    from andrea.gui.infer_network.server import _load_tools_bootstrap

    spec = _load_toolspec(TOOLS, "nimce")
    tool = next(
        item for item in _load_tools_bootstrap()["tools"] if item["tool_id"] == "nimce"
    )
    assert tool["spec"] == spec
    assert tool["accepts"] == ["timepoints"]
    assert tool["required_extras"] == ["column_descriptors"]
    assert tool["optional_extras"] == []
    assert tool["conditional_required_extras"] == []
    assert tool["compatibility_rules"] == spec["compatibility_rules"]
    assert tool["params_schema"] == spec["params"]
