"""Check the declared NIMCE panel using common machinery without fitting models."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import sys

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[3]
SCRIPTS = ROOT / "wrappers/inference_tools/scripts"
sys.path.insert(0, str(SCRIPTS))
sys.path.insert(0, str(SCRIPTS / "templates/python"))

from andrea.core.shared import column_metadata
from andrea.core.shared.column_metadata import load_column_descriptors
from shared.benchmark_inputs import (
    BenchmarkInputProfile,
    BenchmarkInputSize,
    write_benchmark_io_dir,
)
from shared.benchmark_profiles import resolve_benchmark_profiles
from shared.temporal_cost_coverage import temporal_calibration_coverage

sys.modules.setdefault("_column_metadata", column_metadata)
wrapper_spec = importlib.util.spec_from_file_location(
    "nimce_panel_wrapper", ROOT / "wrappers/inference_tools/tools/nimce/run_tool.py"
)
wrapper = importlib.util.module_from_spec(wrapper_spec)
wrapper_spec.loader.exec_module(wrapper)


def test_panel_declares_every_branch_without_claiming_measurements():
    recipe = json.loads(
        (ROOT / "wrappers/inference_tools/cost_profiles/nimce.json").read_text()
    )
    design = recipe["calibration_design"]
    assert len(recipe["profiles"]) == 33
    assert sum(len(profile["sizes"]) for profile in recipe["profiles"]) == 99
    assert design["planned_calibration_runs"] == 1782
    assert design["timeout_seconds"] == 1800
    assert design["resources"] == {
        "threads": [1, 2, 4],
        "ram_gb": [8, 32],
        "strata_count": 6,
    }
    assert design["repetitions"] == 3
    assert set(recipe["cost_relevant_params"]) == {
        "window_num", "time_lag", "h", "lamda2"
    }
    # This checks all family Cartesian products and their parameter identities,
    # while refusing to certify an absent measurement set as complete.
    coverage = temporal_calibration_coverage({"profiles": []}, recipe)
    assert coverage["calibration_adequate_for_planned_range"] is False
    assert not (ROOT / "andrea/catalog_inference_tools/tools/nimce/cost.json").exists()


def test_every_panel_branch_materializes_ordinary_normalized_inputs(tmp_path):
    profiles = resolve_benchmark_profiles(
        tool_id="nimce",
        catalog_tools_root=ROOT / "andrea/catalog_inference_tools/tools",
    )
    assert len(profiles) == 33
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
        series_count = geometry["series_count"]
        timepoints = geometry["timepoints_per_series"]
        assert columns == series_count * timepoints
        assert {row["observation_type"] for row in descriptors.values()} == {
            "time_series"
        }
        assert len({row["series_id"] for row in descriptors.values()}) == series_count
        assert 2 <= profile.params["time_lag"] < profile.params["window_num"]
        assert timepoints >= profile.params["window_num"]
        assert series_count * (timepoints - profile.params["window_num"] + 1) >= 2
        assert set(bundle.extras) == {"column_descriptors"}
        assert not profile.optional_inputs
        data = wrapper.prepare_data(
            folder / "expression.tsv", folder / "extra", profile.params
        )
        assert data["native_data"].shape == (columns, genes)
        assert data["timepoints_per_series"] == timepoints
        assert data["pooled_window_rows"] == series_count * (
            timepoints - profile.params["window_num"] + 1
        )
        assert not data["unused_steady_state_columns"]
