"""Native diagnostics through the existing, opt-in common Docker smoke runner.

These cases exercise scientific branches needing a different input shape from
the small canonical smoke fixtures. They do not generate cost measurements.
"""

from __future__ import annotations

import csv
import importlib.util
import json
import math
import os
from pathlib import Path
import shutil
import sys

import pytest

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "wrappers/inference_tools/tests/fixtures"
SCRIPTS = ROOT / "wrappers/inference_tools/scripts"


@pytest.mark.skipif(
    os.environ.get("ANDREA_RUN_DOCKER_SMOKETESTS") != "1",
    reason="set ANDREA_RUN_DOCKER_SMOKETESTS=1 to run inference Docker smoketests",
)
@pytest.mark.parametrize(
    "tool,fixture,params,allow_empty,timeout_s",
    [
        (
            "dyngenie3",
            "quality",
            {
                "alpha": 0.2,
                "ntrees": 32,
                "compute_quality_scores": True,
                "save_models": True,
            },
            False,
            180,
        ),
        (
            "dyngenie3",
            "quality_one_sample",
            {
                "alpha": 0.2,
                "ntrees": 8,
                "compute_quality_scores": True,
                "save_models": True,
            },
            True,
            180,
        ),
        (
            "swing",
            "alpha_cv_default",
            {
                "window_type": "Lasso",
                "window_width": 6,
                "null_alpha": 2.0,
                "n_bootstraps": 2,
                "n_alphas": 3,
                "n_permutations": 0,
            },
            False,
            300,
        ),
    ],
    ids=["dyn-quality", "dyn-one-training-row", "swing-native-ten-fold-cv"],
)
def test_native_temporal_diagnostic_fixture(
    tmp_path, monkeypatch, tool, fixture, params, allow_empty, timeout_s
):
    monkeypatch.syspath_prepend(str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(
        "temporal_diagnostic_smoke", SCRIPTS / "run_smoketests.py"
    )
    runner = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, spec.name, runner)
    spec.loader.exec_module(runner)

    configs = tmp_path / "configs"
    configs.mkdir()
    (configs / f"{tool}.json").write_text(
        json.dumps(
            {
                "name": fixture,
                "execution": {"mode": "global"},
                "extra_files": ["column_descriptors.tsv"],
                "param_overrides": params,
                "checks": {
                    "forbid_self_loops": True,
                    "allow_empty_network": allow_empty,
                },
            }
        ),
        encoding="utf-8",
    )

    # Preserve the common runner's real container lifecycle and production
    # mounts, adding strict limits only to these explicitly requested tests.
    run_cmd = runner.run_cmd

    def bounded_command(command, **kwargs):
        command = list(command)
        if command[:2] == ["docker", "run"]:
            command[2:2] = ["--cpus", "1", "--memory", "2g"]
        return run_cmd(command, **kwargs)

    output = tmp_path / "out"

    def retain_output(out_dir, _max_lines, _artifacts):
        # The common runner removes its temporary IO after validation. Its
        # existing output hook lets assertions inspect real native artifacts.
        shutil.copytree(out_dir, output)

    monkeypatch.setattr(runner, "run_cmd", bounded_command)
    monkeypatch.setattr(runner, "print_output_files", retain_output)
    catalog_tool_dir = runner.DEFAULT_CATALOG_TOOLS_ROOT / tool
    assert (
        runner.run_tool_smoketest(
            tool_id=tool,
            catalog_tool_dir=catalog_tool_dir,
            fixtures_dir=FIXTURES / tool / fixture,
            smoketest_configs_dir=configs,
            catalog_tools_root=runner.DEFAULT_CATALOG_TOOLS_ROOT,
            param_overrides_dir=runner.DEFAULT_PARAM_OVERRIDES_DIR,
            tool_sources_root=runner.DEFAULT_TOOL_SOURCES_ROOT,
            image_tag=runner.load_toolspec(catalog_tool_dir)["docker_image"],
            threads=1,
            skip_image_build=True,
            poll_interval_s=0.1,
            timeout_s=timeout_s,
            show_output=True,
            show_output_lines=0,
        )
        == 0
    )
    progress = json.loads((output / "progress.json").read_text())
    resolved = json.loads((output / "provenance/resolved.json").read_text())
    assert progress["status"] == "completed" and progress["percent"] == 100
    if tool == "dyngenie3":
        quality = json.loads((output / "provenance/quality_scores.json").read_text())
        assert quality["requested"] is True
        assert (output / "provenance/tree_models.joblib").stat().st_size > 0
        assert resolved["regulators"] == "all" and len(resolved["genes"]) > 6
        if fixture == "quality":
            assert resolved["effective_training_rows"] == 22
            assert len(resolved["steady_state_columns"]) == 4
            assert math.isfinite(quality["prediction_score"])
            assert 0 < quality["stability_score"] < 1
        else:
            assert resolved["effective_training_rows"] == 1
            assert quality["prediction_score"] is None
            assert any(
                "prediction_score is undefined" in w for w in progress["warnings"]
            )
            with (output / "network.csv").open(newline="") as handle:
                assert list(csv.DictReader(handle)) == []
    else:
        assert resolved["params"]["alpha"] is None
        assert resolved["params"]["alpha_cv_folds"] == 10
        assert resolved["params"]["alpha_grid"] is None
        assert resolved["dimensions"]["rows_per_window"] == 24
        assert progress["completed"] == progress["total"] == 3
        assert len(resolved["windows"]) == 3
        for window in resolved["windows"]:
            grid_index = window["alpha"] * 49 / 2
            assert 0 <= grid_index <= 49
            assert grid_index == pytest.approx(round(grid_index))
