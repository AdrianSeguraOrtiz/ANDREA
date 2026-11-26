"""Validate HSTXGB's complete finite cost design without collecting timings."""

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
from andrea.core.commands.infer_network.commons.cost_inputs import benchmark_tf_count


def recipe():
    return json.loads(
        (ROOT / "wrappers/inference_tools/cost_profiles/hstxgb.json").read_text()
    )


def resolved_profiles():
    return resolve_benchmark_profiles(
        tool_id="hstxgb",
        catalog_tools_root=ROOT / "andrea/catalog_inference_tools/tools",
    )


def test_panel_declares_every_branch_without_claiming_measurements():
    panel = recipe()
    design = panel["calibration_design"]
    assert len(panel["profiles"]) == 57
    assert len(design["families"]) == 20
    assert sum(len(profile["sizes"]) for profile in panel["profiles"]) == 171
    assert design["total_points_per_resource_stratum"] == 171
    assert design["planned_calibration_runs"] == 3150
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
    # The common validator checks exact family membership, parameter identities,
    # independent axes and resource budgets. An unmeasured panel stays incomplete.
    coverage = temporal_calibration_coverage({"profiles": []}, panel)
    assert coverage["calibration_adequate_for_planned_range"] is False


def test_native_search_is_retained_and_profiles_resolve_to_their_declared_defaults():
    panel = recipe()
    design = panel["calibration_design"]
    fixed = design["fixed_model_parameters"]
    assert fixed["search_candidates"] == 20
    assert fixed["cross_validation_folds"] == 3
    assert fixed["cross_validation_shuffle"] is False
    assert fixed["refit"] is True
    assert fixed["final_booster_seed"] == 0
    assert design["scientific_defaults"]["iter_num"] == 500
    assert {
        family["expected_params"]["iter_num"] for family in design["families"]
    } == {200, 500, 1000, 2000}
    assert next(
        family for family in design["families"] if family["id"] == "iter_1000"
    )["profile_ids"] == [
        f"global_iter_1000_t{times}_s2" for times in (21, 42, 84)
    ]
    expected = {profile["id"]: profile for profile in panel["profiles"]}
    profiles = resolved_profiles()
    assert len(profiles) == len(expected)
    for profile in profiles:
        declaration = expected[profile.profile_id]
        assert profile.params == {
            **design["scientific_defaults"],
            **declaration["param_overrides"],
        }
        assert set(profile.params) == {"k", "alpha", "iter_num", "seed"}
        assert profile.execution == {"mode": "global"}
        assert profile.optional_inputs in ((), ("tf_list",))
        assert tuple(profile.sizes) == tuple(declaration["sizes"])


def test_every_registered_size_materializes_valid_native_expression_inputs(tmp_path):
    sys.modules.setdefault("_column_metadata", column_metadata)
    spec = importlib.util.spec_from_file_location(
        "hstxgb_panel_wrapper",
        ROOT / "wrappers/inference_tools/tools/hstxgb/run_tool.py",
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
            data = wrapper.prepare_data(
                folder / "expression.tsv", folder / "extra", profile.params
            )
            geometry = profile.input_profile["temporal_fixture"]
            series = geometry["series_count"]
            times = geometry["timepoints_per_series"]
            assert data["expression_only_data"].shape == (series, genes, times)
            assert data["effective_training_rows"] == series * (
                times - profile.params["k"]
            )
            assert data["effective_training_rows"] >= 3
            assert not data["unused_steady_state_columns"]
            assert set(bundle.extras) == {"column_descriptors", *profile.optional_inputs}
            expected_candidates = (
                benchmark_tf_count(genes, profile.input_profile["tf_count_policy"])
                if profile.optional_inputs else genes
            )
            assert len(data["regulators"]) == expected_candidates
            checked += 1
    assert checked == 171
