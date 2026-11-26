"""Validate the finite BINGO cost design without collecting native timings."""

from __future__ import annotations

import importlib.util
import json
import sys
from copy import deepcopy
from dataclasses import replace
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "wrappers/inference_tools/scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "templates/python"))

from shared.benchmark_inputs import (BenchmarkInputProfile, BenchmarkInputSize,
                                     write_benchmark_io_dir)
from shared.benchmark_profiles import resolve_benchmark_profiles
from shared.temporal_cost_coverage import temporal_calibration_coverage

from andrea.core.shared import column_metadata
from andrea.core.commands.infer_network.commons.cost_inputs import benchmark_series, benchmark_temporal_columns
from andrea.core.shared.bulk_temporal import (select_temporal_observations,
                                              validate_bulk_temporal_inputs)
from andrea.core.shared.column_metadata import load_column_descriptors

sys.modules.setdefault("_column_metadata", column_metadata)
wrapper_spec = importlib.util.spec_from_file_location(
    "bingo_panel_wrapper", ROOT / "wrappers/inference_tools/tools/bingo/run_tool.py"
)
wrapper = importlib.util.module_from_spec(wrapper_spec)
wrapper_spec.loader.exec_module(wrapper)


def recipe():
    return json.loads(
        (ROOT / "wrappers/inference_tools/cost_profiles/bingo.json").read_text()
    )


def resolved_profiles():
    return resolve_benchmark_profiles(
        tool_id="bingo",
        catalog_tools_root=ROOT / "andrea/catalog_inference_tools/tools",
    )


def test_panel_declares_finite_branches_without_claiming_measurements():
    panel = recipe()
    design = panel["calibration_design"]
    assert len(panel["profiles"]) == 134
    assert sum(len(profile["sizes"]) for profile in panel["profiles"]) == 396
    assert design["total_points_per_resource_stratum"] == 396
    assert design["planned_calibration_runs"] == 7254
    assert design["scientific_defaults"] == wrapper.parse_params({})
    assert design["timeout_seconds"] == 1800
    assert design["repetitions"] == 3
    assert design["resources"] == {
        "threads": [1, 2, 4],
        "ram_gb": [8, 32],
        "strata_count": 6,
    }
    assert set(panel["cost_relevant_params"]) == (
        set(design["scientific_defaults"]) - {"seed"}
    )
    assert {
        name for profile in panel["profiles"] for name in profile["param_overrides"]
    } == set(panel["cost_relevant_params"])
    # The common validator checks every family coordinate and exact parameter
    # identity; an absent set of observations remains uncalibrated.
    coverage = temporal_calibration_coverage({"profiles": []}, panel)
    assert coverage["calibration_adequate_for_planned_range"] is False


def test_every_executable_branch_materializes_existing_normalized_inputs(tmp_path):
    profiles = resolved_profiles()
    assert len(profiles) == 134
    for profile in profiles:
        if profile.profile_id.startswith("global_defaults_"):
            assert (profile.params["nstep"], profile.params["nr_pi"]) == (3, 40)
        elif profile.profile_id.startswith("global_upstream_defaults_"):
            assert (profile.params["nstep"], profile.params["nr_pi"]) == (4, 50)
    observed_sampling = set()
    observed_optional = set()
    for profile in profiles:
        genes, columns = map(int, profile.sizes[-1].split("x"))
        folder = tmp_path / profile.profile_id
        bundle = write_benchmark_io_dir(
            folder,
            BenchmarkInputSize(genes=genes, columns=columns),
            BenchmarkInputProfile.from_cost_input_profile(
                profile.input_profile, seed=123
            ),
        )
        expression = pd.read_csv(folder / "expression.tsv", sep="\t", index_col=0)
        assert expression.shape == (genes, columns)
        assert np.isfinite(expression.to_numpy()).all()
        descriptors = load_column_descriptors(
            folder / "extra/column_descriptors.tsv", list(expression.columns)
        )
        geometry = profile.input_profile["temporal_fixture"]
        observed_sampling.add(geometry["sampling"])
        observed_optional.add(profile.optional_inputs)
        assert columns == benchmark_temporal_columns(geometry)
        assert geometry["steady_state_samples"] == 0
        assert (
            len({row["series_id"] for row in descriptors.values()})
            == geometry["series_count"]
        )
        assert {row["observation_type"] for row in descriptors.values()} == {
            "time_series"
        }
        assert set(bundle.extras) == {"column_descriptors", *profile.optional_inputs}
        assert profile.params["burn_in"] >= 0
        assert profile.params["burn_in"] % 10 == 0
        assert profile.params["its"] >= 10
        assert profile.params["its"] % 10 == 0
        assert profile.params["nstep"] >= 1
        assert profile.params["nr_pi"] >= 1
        assert profile.params["chains"] >= 1
        for name in profile.params["external_input_columns"]:
            assert all(np.isfinite(float(row[name])) for row in descriptors.values())
        prior = profile.params["link_pr"]
        if isinstance(prior, list):
            assert np.asarray(prior).shape == (genes, genes)
            assert np.isfinite(prior).all()
            assert (np.asarray(prior) > 0).all()
        if profile.optional_inputs:
            assert profile.optional_inputs == ("tf_list",)
            tfs = (folder / "extra/tf_list.txt").read_text().splitlines()
            assert tfs
            assert set(tfs) <= set(expression.index)
        prepared = wrapper.prepare_data(
            folder / "expression.tsv", folder / "extra", profile.params
        )
        assert len(prepared["native_data"]) == geometry["series_count"]
        lengths = sorted(visits for visits, _ in benchmark_series(geometry))
        assert sorted(block.shape for block in prepared["native_data"]) == [
            (genes, visits) for visits in lengths
        ]
        assert sorted(block.shape for block in prepared["external_inputs"]) == [
            (len(profile.params["external_input_columns"]), visits) for visits in lengths
        ]
        assert prepared["sure"].shape == (
            genes,
            genes + len(profile.params["external_input_columns"]),
        )
        assert not prepared["unused_steady_state_columns"]
    assert observed_sampling == {"regular", "irregular", "mixed"}
    assert observed_optional == {(), ("tf_list",)}


def test_stationary_columns_do_not_become_native_fitting_dimensions(tmp_path):
    # SS observations are ordinary optional data in the unified expression
    # matrix. They are not an additional BINGO scientific cost axis.
    profile = resolved_profiles()[0]
    inputs = BenchmarkInputProfile.from_cost_input_profile(
        profile.input_profile, seed=123
    )
    geometry = deepcopy(inputs.temporal_fixture)
    geometry["steady_state_samples"] = 3
    inputs = replace(inputs, temporal_fixture=geometry)
    temporal_count = geometry["series_count"] * geometry["timepoints_per_series"]
    bundle = write_benchmark_io_dir(
        tmp_path,
        BenchmarkInputSize(genes=5, columns=temporal_count + 3),
        inputs,
    )
    summary = validate_bulk_temporal_inputs(
        expression_path=bundle.expression_path,
        column_descriptors_path=bundle.extras["column_descriptors"],
    )
    selected = select_temporal_observations(summary, ["time_series"])
    assert selected["columns"] == temporal_count
    assert len(selected["ignored_columns"]) == 3
    assert not selected["steady_state_columns"]
    assert set(selected["selected_columns"]).isdisjoint(selected["ignored_columns"])
    prepared = wrapper.prepare_data(
        bundle.expression_path, bundle.extra_dir, profile.params
    )
    assert set(prepared["unused_steady_state_columns"]) == set(
        selected["ignored_columns"]
    )
    assert sum(block.shape[1] for block in prepared["native_data"]) == temporal_count
