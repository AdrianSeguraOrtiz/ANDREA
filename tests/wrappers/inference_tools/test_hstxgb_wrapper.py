"""HSTXGB expression-only workflow, scientific adapter and runtime observations.

The native booster is replaced by a recorder: these tests do not fit models or
generate cost measurements. Optional clone-based checks skip when the supplied
read-only source cache is unavailable.
"""

from __future__ import annotations
import ast
from contextlib import nullcontext
import csv
import importlib.util
import json
import math
import operator
import os
from pathlib import Path
import re
import sys
import time
from types import ModuleType, SimpleNamespace
from zipfile import ZipFile
import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "wrappers/inference_tools/tools/hstxgb/run_tool.py"
UPSTREAM = ROOT / "wrappers/inference_tools/tools/hstxgb/repo/HSTXGB/HSTXGB.zip"
sys.path.insert(0, str(ROOT / "wrappers/inference_tools/scripts/templates/python"))
metadata_spec = importlib.util.spec_from_file_location(
    "_column_metadata", ROOT / "andrea/core/shared/column_metadata.py"
)
metadata = importlib.util.module_from_spec(metadata_spec)
sys.modules["_column_metadata"] = metadata
metadata_spec.loader.exec_module(metadata)
spec = importlib.util.spec_from_file_location("hstxgb_wrapper", SOURCE)
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


def write_tsv(path, header, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(header)
        writer.writerows(rows)


def read_tsv(path):
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        return (reader.fieldnames, list(reader))


def mutate_table(path, change):
    header, rows = read_tsv(path)
    change(rows)
    write_tsv(path, header, [[row[name] for name in header] for row in rows])


@pytest.fixture
def inputs(tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    genes = ["0001", "TF_alpha", 'β,quote"']
    time_columns = [
        f"{series}{point}" for series in ("b", "a") for point in (3, 0, 4, 1, 5, 2)
    ]
    stationary = ["stationary-1", "stationary-2", "stationary-3", "stationary"]
    columns = [*time_columns, *stationary]
    values = []
    for index, gene in enumerate(genes):
        row = [
            (
                (100 if col[0] == "b" else 0) + (index + 1) * int(col[1:])
                if col in time_columns
                else 9000 + index
            )
            for col in columns
        ]
        values.append([gene, *row])
    write_tsv(tmp_path / "expression.tsv", ["gene", *columns], values)
    descriptors = []
    for column in reversed(columns):
        if column in time_columns:
            descriptor = [
                column,
                "time_series",
                column[0],
                "condition-a",
                column[0],
                f"obs:{column}",
                "technical-1",
                int(column[1:]) + (20 if column[0] == "b" else 0),
                "hour",
                "longitudinal",
            ]
        else:
            descriptor = [
                column,
                "steady_state",
                "",
                "baseline",
                f"unit:{column}",
                f"obs:{column}",
                "technical-1",
                "",
                "",
                "",
            ]
        descriptors.append(descriptor)
    write_tsv(extra / "column_descriptors.tsv", metadata.TEMPORAL_COLUMNS, descriptors)
    (tmp_path / "params.json").write_text("{}")
    (tmp_path / "execution.json").write_text('{"mode":"global"}')
    return (tmp_path, extra, genes)


def prepared(inputs, **raw):
    root, extra, _ = inputs
    return wrapper.prepare_data(
        root / "expression.tsv", extra, wrapper.parse_params(raw)
    )


def upstream_raw():
    if not UPSTREAM.is_file():
        pytest.skip("Optional user-provided HSTXGB upstream archive is unavailable")
    with ZipFile(UPSTREAM) as archive:
        return archive.read("Ecoli/PXBNet_Ecoli.py")


def function_namespace(source):
    """Load actual function bodies without importing an installed XGBoost."""
    tree = ast.parse(source)
    functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
    namespace = {
        "np": np,
        "math": math,
        "operator": operator,
        "re": re,
        "time": time,
        "uniform": lambda *args: ("uniform", args),
        "randint": lambda *args: ("randint", args),
    }
    exec(
        compile(ast.Module(body=functions, type_ignores=[]), "HSTXGB.py", "exec"),
        namespace,
    )
    return namespace


def test_affordable_defaults_match_catalog_and_keep_example_budget_selectable():
    params = wrapper.parse_params({})
    assert params == {"k": 2, "alpha": 0.49, "iter_num": 500, "seed": 42}
    toolspec = json.loads(
        (ROOT / "andrea/catalog_inference_tools/tools/hstxgb/toolspec.json").read_text()
    )
    assert params == {
        name: definition["default"] for name, definition in toolspec["params"].items()
    }
    assert wrapper.parse_params({"iter_num": 1000})["iter_num"] == 1000


@pytest.mark.parametrize("alpha", [0, 0.49, 1])
def test_native_decay_domain_includes_both_endpoints(alpha):
    params = wrapper.parse_params({"alpha": alpha})
    assert params["alpha"] == alpha


@pytest.mark.parametrize(
    "raw",
    [
        {"k": -1},
        {"k": True},
        {"k": 1.5},
        {"alpha": -0.1},
        {"alpha": 1.1},
        {"alpha": True},
        {"alpha": float("nan")},
        {"alpha": float("inf")},
        {"iter_num": 0},
        {"iter_num": True},
        {"iter_num": 1.2},
        {"seed": -1},
        {"seed": 2**32},
        {"seed": True},
        {"variant": "expression_only"},
        {"variant": "knockout"},
        {"variant": "dream4"},
        {"variant": "auto"},
        {"samples": 2},
        {"sample_num": 2},
        {"feature_num": 2},
        {"gamma": 0},
        {"max_depth": 2},
        {"n_estimators": 5},
        {"nthread": 4},
        {"n_iter": 1},
        {"cv": 2},
        {"use_knockout_annotations": True},
    ],
)
def test_invalid_or_nonpublic_parameters_are_rejected(raw):
    with pytest.raises(ValueError):
        wrapper.parse_params(raw)


def test_expression_only_needs_no_perturbation_table_and_ignores_stationary_roles(
    inputs,
):
    _, extra, _ = inputs
    data = prepared(inputs)
    assert data["expression_only_data"].shape == (2, 3, 6)
    assert data["accumulation_offsets"] == [0, 1, 2]
    assert data["accumulation_durations"] == [0, 1, 2]
    np.testing.assert_array_equal(data["expression_only_data"][0, 0], range(6))
    np.testing.assert_array_equal(data["expression_only_data"][1, 0], range(100, 106))
    assert set(data["unused_steady_state_columns"]) == {
        "stationary-1",
        "stationary-2",
        "stationary-3",
        "stationary",
    }


def test_expression_only_regulators_are_reordered_to_native_prefix(inputs):
    _, extra, genes = inputs
    (extra / "tf_list.txt").write_text(f"{genes[2]}\n{genes[0]}\n", encoding="utf-8")
    data = prepared(inputs)
    assert set(data["regulators"]) == {genes[2], genes[0]}
    assert data["native_genes"][:2] == data["regulators"]
    assert data["native_genes"][2] == genes[1]
    for position, gene in enumerate(data["native_genes"]):
        np.testing.assert_array_equal(
            data["time_series"][:6, position], np.arange(6) * (genes.index(gene) + 1)
        )


def test_tf_list_uses_existing_txt_list_whitespace_and_blank_line_semantics(inputs):
    _, extra, genes = inputs
    (extra / "tf_list.txt").write_text(
        f"\n  {genes[2]}  \n\n{genes[0]}\n\n", encoding="utf-8"
    )
    data = prepared(inputs)
    assert data["regulators"] == [genes[2], genes[0]]
    assert data["native_genes"] == [genes[2], genes[0], genes[1]]


@pytest.mark.parametrize("contents", ["absent\n0001\n", "0001\n0001\n", "0001\n"])
def test_invalid_native_regulator_prefix_rejects(inputs, contents):
    (inputs[1] / "tf_list.txt").write_text(contents)
    with pytest.raises(ValueError):
        prepared(inputs)


def test_technical_measurements_in_unused_stationary_columns_do_not_block(inputs):
    _, extra, _ = inputs
    header, rows = read_tsv(extra / "column_descriptors.tsv")
    prior = next((row for row in rows if row["column"] == "stationary-1"))
    unused = next((row for row in rows if row["column"] == "stationary"))
    unused.update(prior, column="stationary", technical_replicate="technical-2")
    write_tsv(
        extra / "column_descriptors.tsv",
        header,
        [[row[key] for key in header] for row in rows],
    )
    data = prepared(inputs)
    assert "stationary" in data["unused_steady_state_columns"]


@pytest.mark.parametrize(
    "change",
    [
        lambda rows: [
            row.update(timepoint="2.2") for row in rows if row["column"] == "a2"
        ],
        lambda rows: [
            row.update(timepoint=str(float(row["timepoint"]) * 2))
            for row in rows
            if row["series_id"] == "b"
        ],
        lambda rows: [
            row.update(sampling_design="independent_samples")
            for row in rows
            if row["observation_type"] == "time_series"
        ],
        lambda rows: [
            row.update(replicate="different") for row in rows if row["column"] == "a1"
        ],
        lambda rows: [
            row.update(
                observation_id="obs:a1",
                technical_replicate="technical-2",
                timepoint="1",
            )
            for row in rows
            if row["column"] == "a2"
        ],
        lambda rows: [
            row.update(time_unit="second") for row in rows if row["column"] == "a1"
        ],
        lambda rows: [
            row.update(
                observation_type="steady_state",
                series_id="",
                timepoint="",
                time_unit="",
                sampling_design="",
            )
            for row in rows
            if row["column"] == "b5"
        ],
    ],
)
def test_invalid_temporal_geometry_is_rejected_by_requested_run(inputs, change):
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    with pytest.raises(ValueError):
        prepared(inputs)


@pytest.mark.parametrize("step", [1.0, 1e-13])
@pytest.mark.parametrize("duplicate_visit", [False, True])
def test_every_observed_interval_is_positive_even_in_small_units(
    inputs, step, duplicate_visit
):
    def change(rows):
        for row in rows:
            if row["observation_type"] == "time_series":
                visit = int(row["column"][1:])
                if duplicate_visit and visit == 2:
                    visit = 1
                row["timepoint"] = str(visit * step)

    # Distinct observation IDs at the same later visit must not become valid
    # through the ordinary absolute tolerance for regular spacing.
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    if duplicate_visit:
        with pytest.raises(ValueError, match="strictly increasing"):
            prepared(inputs)
    else:
        assert prepared(inputs)["sampling_interval"] == step


def test_lag_requires_more_observed_timepoints_than_k(inputs):
    with pytest.raises(ValueError):
        prepared(inputs, k=6)


def test_constant_temporal_target_does_not_invent_a_prefit_variance_requirement(inputs):
    path = inputs[0] / "expression.tsv"
    header, rows = read_tsv(path)
    for column in header[1:]:
        if column.startswith(("a", "b")):
            rows[0][column] = "1"
    write_tsv(path, header, [[row[name] for name in header] for row in rows])
    data = prepared(inputs)
    np.testing.assert_array_equal(data["time_series"][:, 0], np.ones(12))


@pytest.mark.parametrize("invalid", ["nan", "inf", "not-a-number", "1e40"])
def test_invalid_or_float32_overflow_expression_rejects_before_booster(inputs, invalid):
    path = inputs[0] / "expression.tsv"
    header, rows = read_tsv(path)
    rows[0]["a0"] = invalid
    write_tsv(path, header, [[row[name] for name in header] for row in rows])
    with pytest.raises(ValueError):
        prepared(inputs)


@pytest.mark.parametrize("identifier", ["", "0001", " gene "])
def test_duplicate_or_nonexact_gene_identifiers_are_rejected(inputs, identifier):
    path = inputs[0] / "expression.tsv"
    header, rows = read_tsv(path)
    rows[1][header[0]] = identifier
    write_tsv(path, header, [[row[name] for name in header] for row in rows])
    with pytest.raises(ValueError):
        prepared(inputs)


def test_duplicate_expression_column_identifiers_are_rejected(inputs):
    path = inputs[0] / "expression.tsv"
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    rows[0][2] = rows[0][1]
    write_tsv(path, rows[0], rows[1:])
    with pytest.raises(ValueError):
        prepared(inputs)


def test_upstream_source_patches_are_guarded_by_exact_identity():
    raw = upstream_raw()
    source = wrapper.patched_source(raw)
    compile(source, "HSTXGB.py", "exec")
    assert "get_fscore()" in source
    assert not any(
        (
            isinstance(node, ast.keyword) and node.arg == "importance_type"
            for node in ast.walk(ast.parse(source))
        )
    )
    with pytest.raises(ValueError, match="SHA-256"):
        wrapper.patched_source(raw + b"\n")


def test_verified_archive_preparation_installs_only_active_expression_module(tmp_path):
    raw = upstream_raw()
    output = tmp_path / "native"
    receipt = wrapper.prepare_upstream(output_dir=output, archive_path=UPSTREAM)
    assert receipt["workflow"] == "expression_only"
    assert (output / "PXBNet_Ecoli.original.py").read_bytes() == raw
    assert {path.name for path in output.glob("*.py")} == {
        "PXBNet_Ecoli.original.py",
        "PXBNet_Ecoli.py",
    }
    corrupt = tmp_path / "corrupt.zip"
    corrupt.write_bytes(UPSTREAM.read_bytes() + b"\n")
    with pytest.raises(ValueError, match="SHA-256"):
        wrapper.prepare_upstream(output_dir=tmp_path / "invalid", archive_path=corrupt)


def test_zero_order_is_native_current_observation_only(inputs):
    data = prepared(inputs, k=0)
    assert data["accumulation_offsets"] == [0]
    native = function_namespace(wrapper.patched_source(upstream_raw()))
    actual = native["time_series"](data["expression_only_data"], 0, 0.49)
    np.testing.assert_array_equal(actual, data["time_series"])


def test_native_three_fold_cv_needs_at_least_three_accumulated_rows(inputs):
    # Two independent six-point courses with k=5 leave only two rows.
    with pytest.raises(ValueError, match="3|three"):
        prepared(inputs, k=5)


def test_current_observation_mode_still_requires_observed_temporal_intervals(inputs):
    def one_observation_per_course(rows):
        for row in rows:
            if row["observation_type"] == "time_series":
                row["series_id"] = row["column"]

    mutate_table(inputs[1] / "column_descriptors.tsv", one_observation_per_course)
    with pytest.raises(ValueError, match="two|2"):
        prepared(inputs, k=0)


def test_generic_intervention_metadata_does_not_select_a_knockout_mode(inputs):
    path = inputs[1] / "column_descriptors.tsv"
    before = prepared(inputs)
    header, rows = read_tsv(path)
    header += ["perturbation", "target", "dose", "control"]
    for row in rows:
        row.update(perturbation="knockout", target="0001", dose="0", control="false")
    write_tsv(path, header, [[row[key] for key in header] for row in rows])
    after = prepared(inputs)
    np.testing.assert_array_equal(
        after["expression_only_data"], before["expression_only_data"]
    )


def test_original_three_course_main_keeps_native_accumulation_and_weighting():
    raw = upstream_raw()
    original = function_namespace(raw.decode())
    patched = function_namespace(wrapper.patched_source(raw))
    data = np.random.default_rng(881).normal(size=(3, 5, 6))
    scores = np.random.default_rng(822).uniform(0.1, 2, size=(5, 3))
    observations = []

    def record_weights(matrix, feature_num, iter_num, **kwargs):
        observations.append(np.array(matrix, copy=True))
        assert matrix.shape == (12, 5)
        assert feature_num == 3 and iter_num == 2
        return scores.copy()

    original["xgboost_weight"] = patched["xgboost_weight"] = record_weights
    expected = original["main"](data, 5, 6, 2, 0.49, 3, 2)
    actual = patched["main"](data, 5, 6, 2, 0.49, 3, 2)
    np.testing.assert_array_equal(observations[0], observations[1])
    np.testing.assert_array_equal(expected, actual)
    # Source-row sample variance and original split-count scale survive export.
    np.testing.assert_array_equal(
        actual, scores.T * np.var(scores.T, axis=1, ddof=1)[:, None]
    )


@pytest.mark.parametrize("series_count,gene_count", [(1, 3), (2, 5), (4, 3)])
@pytest.mark.parametrize("k,alpha", [(0, 0), (2, 0.49), (2, 1)])
def test_arbitrary_course_counts_retain_exact_native_window_order(
    series_count, gene_count, k, alpha
):
    native = function_namespace(wrapper.patched_source(upstream_raw()))
    data = np.arange(series_count * gene_count * 6, dtype=float).reshape(
        series_count, gene_count, 6
    )
    actual = native["time_series"](data, k, alpha)
    expected = np.concatenate(
        [
            sum(
                alpha ** (k - offset) * course[:, offset : 6 - k + offset]
                for offset in range(k + 1)
            ).T
            for course in data
        ]
    )
    np.testing.assert_array_equal(actual, expected)


class RecordingDMatrix:
    def __init__(self, data, label=None, **kwargs):
        self.data = np.array(data, copy=True)
        self.label = None if label is None else np.array(label, copy=True)


class RecordingBooster:
    def __init__(self, feature_count, round_count):
        self.feature_count, self.round_count = feature_count, round_count

    def get_fscore(self):
        return {f"f{index}": index + 1 for index in range(self.feature_count)}

    def num_boosted_rounds(self):
        return self.round_count

    def save_config(self):
        return json.dumps({"recording": True})


class RecordingXGBoost:
    __version__ = "recording-no-fits"
    DMatrix = RecordingDMatrix

    def __init__(self):
        self.fitted, self.bases, self.searches = [], [], []
        self.fail_at = None

    def XGBRegressor(self, **kwargs):
        self.bases.append(kwargs)
        return kwargs

    def train(self, params, data, num_boost_round=10, **kwargs):
        if len(self.fitted) == self.fail_at:
            raise RuntimeError("native fit failed")
        self.fitted.append(
            (data.data.copy(), data.label.copy(), dict(params), num_boost_round)
        )
        return RecordingBooster(data.data.shape[1], num_boost_round)

    def RandomizedSearchCV(self, estimator, **kwargs):
        recorder = self

        class Search:
            def __init__(self):
                self.estimator = estimator
                self.options = kwargs
                self.best_params_ = {
                    "max_depth": 6,
                    "min_child_weight": 3,
                    "learning_rate": 0.0015,
                    "alpha": 0.1,
                    "lambda": 0,
                    "gamma": 0.25,
                    "subsample": 0.7,
                    "colsample_bytree": 0.9,
                }
                self.best_index_ = 0
                self.best_score_ = -0.5
                self.n_splits_ = 3
                self.cv_results_ = {
                    "params": [self.best_params_.copy() for _ in range(20)],
                    "mean_test_score": np.full(20, -0.5),
                    "std_test_score": np.zeros(20),
                    "rank_test_score": np.ones(20, dtype=int),
                }

            def fit(self, x, y):
                self.x, self.y = np.array(x, copy=True), np.array(y, copy=True)
                self.worker_openmp_environment = os.environ.get("OMP_NUM_THREADS")
                recorder.searches.append(self)
                return self

        return Search()


@pytest.fixture
def recording_module(monkeypatch):
    recorder = RecordingXGBoost()
    module = ModuleType("HSTXGB_recording_expression_only")
    namespace = function_namespace(wrapper.patched_source(upstream_raw()))
    namespace["xgb"] = recorder
    namespace["RandomizedSearchCV"] = recorder.RandomizedSearchCV
    module.__dict__.update(namespace)
    monkeypatch.setitem(
        sys.modules,
        "threadpoolctl",
        SimpleNamespace(
            threadpool_info=lambda: [],
            threadpool_limits=lambda **kwargs: nullcontext(),
        ),
    )
    return recorder, module


def run_recording(inputs, implementation, raw):
    root, extra, _ = inputs
    (root / "params.json").write_text(json.dumps(raw))
    return wrapper.run(
        input_path=root / "expression.tsv",
        params_path=root / "params.json",
        extra_dir=extra,
        output_dir=root / "out",
        threads=2,
        upstream=implementation,
    )


@pytest.mark.parametrize("seed", [0, 12, 2**31, 2**32 - 1])
def test_search_and_final_fit_keep_scientific_seed_and_resource_boundaries(
    inputs, recording_module, seed, monkeypatch
):
    recorder, module = recording_module
    monkeypatch.setenv("OMP_NUM_THREADS", "8")
    run_recording(inputs, module, {"iter_num": 5, "seed": seed})
    assert len(recorder.searches) == len(recorder.fitted) == 3
    for base, search, (_, _, final, rounds) in zip(
        recorder.bases, recorder.searches, recorder.fitted
    ):
        assert base["n_estimators"] == rounds == 5
        assert base["random_state"] == search.options["random_state"] == seed
        assert base["objective"] == "reg:squarederror"
        assert base["n_jobs"] == 1
        assert search.options["n_jobs"] == 2
        assert search.worker_openmp_environment == "1"
        assert search.options["n_iter"] == 20 and search.options["cv"] == 3
        assert search.options["scoring"] == "neg_mean_squared_error"
        assert final["nthread"] == 2 and final.get("seed", 0) == 0
        for key, value in search.best_params_.items():
            assert final[key] == value


def test_native_search_distributions_keep_fixed_support(inputs, recording_module):
    recorder, module = recording_module
    run_recording(inputs, module, {"iter_num": 1})
    expected = {
        "max_depth": ("randint", (5, 8)),
        "min_child_weight": ("randint", (3, 4)),
        "learning_rate": ("uniform", (0.001, 0.001)),
        "alpha": ("uniform", (0, 0.2)),
        "lambda": ("uniform", (0, 0)),
        "gamma": ("uniform", (0.2, 0.1)),
        "subsample": ("uniform", (0.7, 0)),
        "colsample_bytree": ("uniform", (0.89, 0.02)),
    }
    distributions = recorder.searches[0].options["param_distributions"]
    assert distributions == expected


def test_predictors_labels_and_tf_remapping_match_same_accumulated_native_rows(
    inputs, recording_module
):
    root, extra, genes = inputs
    (extra / "tf_list.txt").write_text(f"{genes[2]}\n{genes[0]}\n", encoding="utf-8")
    recorder, module = recording_module
    run_recording(inputs, module, {"iter_num": 5})
    data = prepared(inputs)
    blocks = data["time_series"].reshape(2, 6, 3)
    accumulated = np.concatenate(
        [0.49**2 * series[:-2] + 0.49 * series[1:-1] + series[2:] for series in blocks]
    )
    for target, ((x, y, _, _), search) in enumerate(
        zip(recorder.fitted, recorder.searches)
    ):
        candidate_indices = [index for index in range(2) if index != target]
        np.testing.assert_array_equal(x, accumulated[:, candidate_indices])
        np.testing.assert_array_equal(y, accumulated[:, target])
        np.testing.assert_array_equal(search.x, x)
        np.testing.assert_array_equal(search.y, y)
    with (root / "out/network.csv").open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {row["source"] for row in rows} == set(data["regulators"])
    assert {row["target"] for row in rows} == set(genes)
    assert all(row["source"] != row["target"] for row in rows)
    assert all(
        row["sign"] == "?"
        and row["evidence"] == "association"
        and row["context"] == "global"
        for row in rows
    )


def test_completed_progress_counts_target_models_and_finishes_after_export(
    inputs, recording_module
):
    _, module = recording_module
    run_recording(inputs, module, {"iter_num": 1})
    events = [
        json.loads(line)
        for line in (inputs[0] / "out/provenance/progress-events.jsonl")
        .read_text()
        .splitlines()
    ]
    inference_counts = [
        event["completed"] for event in events if event["phase"] == "inference"
    ]
    assert sorted(set(inference_counts)) == [0, 1, 2, 3]
    assert all(event["total"] == 3 for event in events if event["phase"] == "inference")
    assert any(event["phase"] == "aggregation" for event in events)
    assert events[-1]["status"] == "completed" and events[-1]["percent"] == 100


def test_failed_native_target_retains_only_completed_fit_count(
    inputs, recording_module
):
    recorder, module = recording_module
    recorder.fail_at = 2
    with pytest.raises(RuntimeError, match="native fit failed"):
        run_recording(inputs, module, {"iter_num": 1})
    progress = json.loads((inputs[0] / "out/progress.json").read_text())
    assert progress["status"] == "failed" and progress["percent"] < 100
    assert progress["completed"] == 2 and progress["total"] == 3
    assert not (inputs[0] / "out/network.csv").exists()


def test_export_failure_never_reports_success(inputs, recording_module, monkeypatch):
    recorder, module = recording_module

    def fail_export(*args, **kwargs):
        raise ValueError("invalid native scores")

    monkeypatch.setattr(wrapper, "export_network", fail_export)
    with pytest.raises(ValueError, match="invalid native scores"):
        run_recording(inputs, module, {"iter_num": 1})
    assert len(recorder.fitted) == 3
    progress = json.loads((inputs[0] / "out/progress.json").read_text())
    assert progress["status"] == "failed" and progress["percent"] < 100
    assert progress["completed"] == progress["total"] == 3


def test_export_preserves_source_target_direction_native_scale_and_exact_ids(tmp_path):
    path = tmp_path / "network.csv"
    sources = ['TF,"β', "0001"]
    targets = ["0001", 'TF,"β', "gene_three"]
    wrapper.export_network(
        path, np.array([[0, 1.25, 3], [2.5, 0, 4.5]]), sources, targets
    )
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {(row["source"], row["target"]): float(row["score"]) for row in rows} == {
        (sources[0], targets[2]): 3,
        (sources[1], targets[2]): 4.5,
    }


def test_no_supported_native_splits_exports_a_valid_empty_network(tmp_path):
    path = tmp_path / "network.csv"
    assert wrapper.export_network(path, np.zeros((2, 2)), ["A", "B"], ["A", "B"]) == 0
    with path.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        assert reader.fieldnames == [
            "source",
            "target",
            "score",
            "sign",
            "evidence",
            "context",
        ]
        assert list(reader) == []


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), -1])
def test_export_rejects_undefined_or_negative_scores(tmp_path, bad):
    with pytest.raises(ValueError):
        wrapper.export_network(
            tmp_path / "network.csv",
            np.array([[0, bad], [1, 0]]),
            ["A", "B"],
            ["A", "B"],
        )
