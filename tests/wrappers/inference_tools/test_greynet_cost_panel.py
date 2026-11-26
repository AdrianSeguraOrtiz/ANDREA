"""Validate GreyNet's single-course panel without collecting native timings."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "wrappers/inference_tools/scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "templates/python"))

from shared.benchmark_inputs import (
    BenchmarkInputProfile,
    BenchmarkInputSize,
    write_benchmark_io_dir,
)
from shared.benchmark_profiles import resolve_benchmark_profiles
from shared.temporal_cost_coverage import temporal_calibration_coverage

from andrea.core.shared import column_metadata


def recipe():
    return json.loads(
        (ROOT / "wrappers/inference_tools/cost_profiles/greynet.json").read_text()
    )


def resolved_profiles():
    return resolve_benchmark_profiles(
        tool_id="greynet",
        catalog_tools_root=ROOT / "andrea/catalog_inference_tools/tools",
    )


def test_panel_covers_native_backends_and_parameters_with_an_explicit_fixed_axis():
    panel = recipe()
    design = panel["calibration_design"]
    assert len(panel["profiles"]) == 70
    assert len(design["families"]) == 28
    assert sum(len(profile["sizes"]) for profile in panel["profiles"]) == 210
    assert design["total_points_per_resource_stratum"] == 210
    assert design["planned_calibration_runs"] == 3780
    assert design["timeout_seconds"] == 1800
    assert design["repetitions"] == 3
    assert design["resources"] == {
        "threads": [1, 2, 4],
        "ram_gb": [8, 32],
        "strata_count": 6,
    }
    assert design["fixed_axes"] == {"independent_series": 1}
    assert design["independent_series_levels"] == [1]
    assert design["constraint_reason"].strip()
    assert set(panel["cost_relevant_params"]) == set(design["scientific_defaults"]) - {
        "seed"
    }
    assert {
        key for profile in panel["profiles"] for key in profile["param_overrides"]
    } == set(panel["cost_relevant_params"])
    expected = {(genes, times) for genes in (50, 100, 200) for times in (21, 42, 84)}
    for backend in ("RF", "Xgboost", "Lasso", "Ridge"):
        family = next(
            row
            for row in design["families"]
            if row["id"] == f"{backend.lower()}_defaults"
        )
        assert family["expected_params"] == {
            **design["scientific_defaults"],
            "regressor": backend,
        }
        actual = {
            tuple(map(int, size.split("x")))
            for profile in panel["profiles"]
            if profile["id"] in family["profile_ids"]
            for size in profile["sizes"]
        }
        assert actual == expected
    coverage = temporal_calibration_coverage({"profiles": []}, panel)
    assert coverage["fixed_scientific_axes"] == {"independent_series": 1}
    assert not coverage["calibration_adequate_for_planned_range"]
    assert coverage["required_successful_repetitions"] == 3780
    assert not (
        ROOT / "andrea/catalog_inference_tools/tools/greynet/cost.json"
    ).exists()


def test_profiles_resolve_native_defaults_without_hidden_training_reductions():
    panel = recipe()
    defaults = panel["calibration_design"]["scientific_defaults"]
    declarations = {profile["id"]: profile for profile in panel["profiles"]}
    profiles = resolved_profiles()
    assert len(profiles) == len(declarations)
    for profile in profiles:
        declaration = declarations[profile.profile_id]
        assert profile.params == {**defaults, **declaration["param_overrides"]}
        assert profile.execution == {"mode": "global"}
        assert profile.optional_inputs == ()
        assert tuple(profile.sizes) == tuple(declaration["sizes"])
        assert profile.input_profile["temporal_fixture"]["series_count"] == 1
    fixed = panel["calibration_design"]["fixed_model_parameters"]
    assert fixed["RF"]["n_estimators"] == 1000
    assert fixed["Lasso"]["normalize"] is True
    assert fixed["Ridge"]["normalize"] is True
    assert fixed["Xgboost"]["effective_defaults"]["n_estimators"] == 100


def test_every_registered_size_materializes_the_real_single_course_contract(tmp_path):
    sys.modules.setdefault("_column_metadata", column_metadata)
    spec = importlib.util.spec_from_file_location(
        "greynet_panel_wrapper",
        ROOT / "wrappers/inference_tools/tools/greynet/run_tool.py",
    )
    wrapper = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(wrapper)
    checked = 0
    for profile in resolved_profiles():
        for size in profile.sizes:
            genes, columns = map(int, size.split("x"))
            folder = tmp_path / profile.profile_id / size
            bundle = write_benchmark_io_dir(
                folder,
                BenchmarkInputSize(genes=genes, columns=columns),
                BenchmarkInputProfile.from_cost_input_profile(
                    profile.input_profile, seed=123
                ),
            )
            prepared = wrapper.prepare_data(
                folder / "expression.tsv", folder / "extra", profile.params
            )
            assert prepared["time_series"].shape == (columns, genes)
            assert len(prepared["series"]) == 1
            assert (
                prepared["effective_training_rows"] == columns - profile.params["lag"]
            )
            assert prepared["effective_training_rows"] >= 2
            assert prepared["effective_win_len"] == (
                profile.params["win_len"] or int(0.66 * columns)
            )
            assert not prepared["unused_steady_state_columns"]
            assert set(bundle.extras) == {"column_descriptors"}
            checked += 1
    assert checked == 210
