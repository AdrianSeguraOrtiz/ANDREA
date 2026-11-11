"""Temporal workloads use the catalog's measured estimation policy."""

from __future__ import annotations

import copy
import json
import math
from dataclasses import replace
from itertools import product
from pathlib import Path

import pytest

from andrea.core.commands.infer_network.commons.catalog import (
    _load_schema_constraints,
    _resolve_catalog_paths,
)
from andrea.core.commands.infer_network.commons.dataset import _parse_dataset_context
from andrea.core.commands.infer_network.commons.planner import (
    _estimate_tool_mode_options,
    _temporal_cost_context,
)
from andrea.core.commands.infer_network.commons.shared import DatasetContext
from andrea.core.commands.infer_network.commons.tools import (
    _load_toolspec,
    _resolve_tool_params,
    _validate_requested_temporal_inputs,
)


ROOT = Path(__file__).resolve().parents[4]
EXAMPLE = ROOT / "wrappers/inference_tools/tests/fixtures/bulk_time_series_complete"


@pytest.fixture(scope="module")
def real_example():
    tools_root, schemas = _resolve_catalog_paths()
    spec = _load_toolspec(tools_root, "dyngenie3")
    dataset = _parse_dataset_context(
        dataset_manifest_path=EXAMPLE / "dataset-manifest.json",
        constraints=_load_schema_constraints(schemas),
    )
    summary, errors, _warnings = _validate_requested_temporal_inputs(
        toolspec=spec, dataset=dataset
    )
    assert errors == []
    assert summary is not None
    context = _temporal_cost_context(
        dataset=dataset,
        temporal_summary=summary,
        observation_types=spec["temporal_requirements"]["observation_types"],
    )
    assert context is not None
    cost = json.loads((tools_root / "dyngenie3/cost.json").read_text())
    valid, params, errors = _resolve_tool_params(
        tool_id="dyngenie3",
        user_params={},
        toolspec_params=spec["params"],
        warnings=[],
    )
    assert valid and errors == []
    return spec, dataset, summary, context, cost, params


def _estimate(spec, dataset, context, cost, params, **overrides):
    return _estimate_tool_mode_options(
        tool_id=spec["id"],
        run_id=spec["id"],
        toolspec=spec,
        cost_profile=cost,
        execution_mode="global",
        resolved_params=params,
        extras_present=set(dataset.extras),
        logical_group_count=0,
        dataset=dataset,
        max_cores=4,
        max_ram_gb=32,
        output_dir="unused-test-output",
        temporal_cost_context=context,
        **{"requested_threads": 1, "requested_ram_gb": 8, **overrides},
    )


@pytest.mark.parametrize("ram_gb", [2, 8])
def test_real_shared_example_uses_measured_anchors_without_claiming_calibration(
    real_example,
    ram_gb,
):
    spec, dataset, _summary, context, cost, params = real_example
    original_cost = copy.deepcopy(cost)
    assert (dataset.genes, dataset.columns) == (8, 132)
    assert (
        context["series_count"],
        context["timepoints_per_series"],
        context["steady_state_samples"],
    ) == (6, 21, 6)

    modes, warnings = _estimate(
        spec, dataset, context, cost, params, requested_ram_gb=ram_gb
    )

    assert modes
    for mode in modes:
        assert mode.eta_source == "cost_profile_extrapolated"
        assert mode.eta_provenance["calibrated"] is False
        provenance = mode.eta_provenance["cost_profile"]
        assert provenance["nearest_runtime_point"]["seconds_p90"] > 0
        assert provenance["profile_id"].startswith("global_tf_list_")
        assert len(provenance["profile_ids"]) == 9
        assert provenance["nearest_runtime_point"]["dimensions"]
        assert math.isfinite(mode.eta_seconds) and mode.eta_seconds > 0
    assert not any("fallback estimation will be used" in item for item in warnings)
    # Planning pools copies of evidence; it must not rewrite measured receipts.
    assert cost == original_cost


def test_unmeasured_tree_count_and_tf_input_combination_retains_normal_fallback(
    real_example,
):
    spec, dataset, _summary, context, cost, params = real_example
    params = {**params, "ntrees": 100}

    modes, warnings = _estimate(spec, dataset, context, cost, params)

    assert modes[0].eta_source == "fallback_no_matching_cost_profile"
    assert any("Cross-parameter scaling is unsupported" in item for item in warnings)


def _context(**overrides):
    return {
        "schema_version": "bulk-temporal/1",
        "time_basis": "observed",
        "time_unit": "hour",
        "sampling_design": "longitudinal",
        "series_count": 3,
        "timepoints_per_series": 6,
        "steady_state_samples": 2,
        "sampling": "regular",
        **overrides,
    }


def _synthetic_grid():
    spec = {
        "id": "temporal_estimation_test",
        "docker_image": "example/temporal:1.0.0",
        "runtime_resources": {
            "threading": {
                "supported": True,
                "default_threads": 1,
                "max_threads": 4,
                "upstream_mapping": "Test resource dimension.",
            }
        },
        "extra_inputs": {"required": [], "optional": [], "conditional_required": []},
        "temporal_requirements": {
            "required": True,
            "sampling_designs": ["longitudinal"],
            "observation_types": ["time_series", "steady_state"],
        },
    }
    profiles = []
    for series, timepoints, steady in product((2, 4), (4, 8), (0, 4)):
        context = _context(
            series_count=series,
            timepoints_per_series=timepoints,
            steady_state_samples=steady,
        )
        points = []
        for genes in (50, 100):
            seconds = (genes / 50) * series * timepoints * (steady + 1)
            points.append(
                {
                    "genes": genes,
                    "columns": series * timepoints + steady,
                    "threads": 1,
                    "ram_gb": 8,
                    "status": "ok",
                    "repeats_total": 3,
                    "repeats_ok": 3,
                    "repeats_failed": 0,
                    "ok_rate": 1,
                    "seconds_p50": seconds,
                    "seconds_p90": seconds,
                }
            )
        profiles.append(
            {
                "profile_id": f"s{series}_t{timepoints}_ss{steady}",
                "benchmark_config": {
                    "execution_profile": {"mode": "global", "group_count": 0},
                    "input_profile": {
                        "extras_provided": [],
                        "temporal": {
                            key: context[key]
                            for key in (
                                "schema_version",
                                "time_basis",
                                "time_unit",
                                "sampling_design",
                            )
                        },
                        "temporal_fixture": {
                            key: context[key]
                            for key in (
                                "series_count",
                                "timepoints_per_series",
                                "steady_state_samples",
                                "sampling",
                            )
                        },
                    },
                    "params_profile": {
                        "cost_relevant_params": [],
                        "cost_relevant_values": {},
                    },
                },
                "runtime_points": points,
            }
        )
    dataset = DatasetContext(
        dataset_id="temporal_grid",
        column_kind="timepoints",
        expression_profile="bulk",
        taxonomic_group="synthetic",
        ncbi_taxon_id=None,
        genes=75,
        columns=20,
        expression_matrix_path=Path("unused-expression.tsv"),
        extras={},
    )
    return spec, dataset, {"profiles": profiles}


def test_complete_measured_grid_interpolates_independent_temporal_dimensions():
    spec, dataset, cost = _synthetic_grid()

    modes, _warnings = _estimate(spec, dataset, _context(), cost, {})

    assert modes[0].eta_source == "cost_profile"
    assert modes[0].eta_provenance["calibrated"] is True
    model = modes[0].eta_provenance["cost_profile"]["size_model"]
    assert model["method"] == "measured_axis_interpolation"
    assert 8 < modes[0].eta_seconds < 320


@pytest.mark.parametrize("series,timepoints", [(2, 8), (4, 4)])
def test_exact_temporal_point_requires_all_dimensions_not_just_total_columns(
    series, timepoints
):
    spec, dataset, cost = _synthetic_grid()
    dataset = replace(dataset, genes=50, columns=16)
    context = _context(
        series_count=series, timepoints_per_series=timepoints, steady_state_samples=0
    )

    modes, _warnings = _estimate(spec, dataset, context, cost, {})

    assert modes[0].eta_source == "cost_profile"
    assert modes[0].eta_provenance["calibrated"] is True
    provenance = modes[0].eta_provenance["cost_profile"]
    assert provenance["profile_id"] == f"s{series}_t{timepoints}_ss0"
    assert provenance["size_model"]["method"] == "measured_point"


def test_time_unit_label_does_not_discard_compatible_runtime_measurements():
    spec, dataset, cost = _synthetic_grid()
    modes, _warnings = _estimate(spec, dataset, _context(time_unit="minute"), cost, {})
    assert modes[0].eta_source == "cost_profile"
    assert modes[0].eta_provenance["calibrated"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"schema_version": "bulk-temporal/unknown"},
        {"time_basis": "pseudotime"},
        {"sampling_design": "independent_samples"},
        {"sampling": "irregular"},
    ],
)
def test_incompatible_scientific_branches_do_not_pool_measurements(change):
    spec, dataset, cost = _synthetic_grid()
    modes, warnings = _estimate(spec, dataset, _context(**change), cost, {})
    assert modes[0].eta_source == "fallback_no_matching_cost_profile"
    assert warnings


def test_ignored_steady_state_columns_do_not_become_temporal_cost_samples(real_example):
    spec, dataset, summary, _context_with_steady, cost, params = real_example
    context = _temporal_cost_context(
        dataset=dataset,
        temporal_summary=summary,
        observation_types=["time_series"],
    )
    assert context["steady_state_samples"] == 0
    assert dataset.columns == 132
    assert context["series_count"] * context["timepoints_per_series"] == 126

    modes, _warnings = _estimate(spec, dataset, context, cost, params)

    assert modes[0].eta_source == "cost_profile_extrapolated"
    assert (
        modes[0].eta_provenance["cost_profile"]["temporal_context"][
            "steady_state_samples"
        ]
        == 0
    )
