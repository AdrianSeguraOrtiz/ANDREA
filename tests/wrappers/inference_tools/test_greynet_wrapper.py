"""GreyNet input contract and preservation of the published algorithms.

The regression tests replace estimators with recorders; no cost measurement or
model fitting occurs here. Original-source checks use the optional local clone.
"""

from __future__ import annotations

import ast
from contextlib import nullcontext
import csv
import importlib.util
import json
from pathlib import Path
import sys
from types import ModuleType, SimpleNamespace

import numpy as np
import pandas as pd
import pytest


ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "wrappers/inference_tools/tools/greynet/run_tool.py"
UPSTREAM = ROOT / "wrappers/inference_tools/tools/greynet/repo/GreyNet"
sys.path.insert(0, str(ROOT / "wrappers/inference_tools/scripts/templates/python"))
metadata_spec = importlib.util.spec_from_file_location(
    "_column_metadata", ROOT / "andrea/core/shared/column_metadata.py"
)
metadata = importlib.util.module_from_spec(metadata_spec)
sys.modules["_column_metadata"] = metadata
metadata_spec.loader.exec_module(metadata)
spec = importlib.util.spec_from_file_location("greynet_wrapper", SOURCE)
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
        return reader.fieldnames, list(reader)


def mutate_table(path, change):
    header, rows = read_tsv(path)
    change(rows)
    write_tsv(path, header, [[row[name] for name in header] for row in rows])


@pytest.fixture
def inputs(tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    genes = ["0001", "TF,alpha", 'β(quote")']
    visits = [3, 0, 4, 1, 5, 2]
    columns = [*(f"t{visit}" for visit in visits), "stationary-a", "stationary-b"]
    expression = []
    for index, gene in enumerate(genes):
        expression.append(
            [gene, *[(index + 1) * (visit + 1) ** 1.3 for visit in visits], 9999, 8888]
        )
    write_tsv(tmp_path / "expression.tsv", ["gene", *columns], expression)
    descriptors = []
    for column in reversed(columns):
        if column.startswith("t"):
            descriptors.append(
                [column, "time_series", "course-a", "condition-a", "unit-a",
                 f"obs:{column}", "technical-a", int(column[1:]), "hour", "longitudinal"]
            )
        else:
            descriptors.append(
                [column, "steady_state", "", "baseline", column,
                 f"obs:{column}", "technical-a", "", "", ""]
            )
    write_tsv(extra / "column_descriptors.tsv", metadata.TEMPORAL_COLUMNS, descriptors)
    return tmp_path, extra, genes


def prepared(inputs, **raw):
    return wrapper.prepare_data(
        inputs[0] / "expression.tsv", inputs[1], wrapper.parse_params(raw)
    )


def upstream_raw(filename):
    path = UPSTREAM / filename
    if not path.is_file():
        pytest.skip("Optional user-provided GreyNet clone is unavailable")
    return path.read_bytes()


def native_namespace(source, extra=None):
    """Use actual class/functions without importing host sklearn or XGBoost."""
    tree = ast.parse(source)
    nodes = [node for node in tree.body if not isinstance(node, (ast.Import, ast.ImportFrom))]
    namespace = {"np": np, "pd": pd}
    if extra:
        namespace.update(extra)
    exec(compile(ast.Module(body=nodes, type_ignores=[]), "GreyNet.py", "exec"), namespace)
    return namespace


def test_native_public_surface_and_example_defaults():
    assert wrapper.parse_params({}) == {
        "regressor": "RF", "grey_threshold": 0.4, "max_win": 15,
        "win_len": 0, "lag": 1, "rho": 0.5, "seed": 0,
    }


@pytest.mark.parametrize("regressor", ["RF", "Xgboost", "Lasso", "Ridge"])
def test_each_published_regressor_is_available(regressor):
    assert wrapper.parse_params({"regressor": regressor})["regressor"] == regressor


@pytest.mark.parametrize("field", ["grey_threshold", "rho"])
@pytest.mark.parametrize("value", [0, 1])
def test_native_fraction_boundaries_remain_available(field, value):
    assert wrapper.parse_params({field: value})[field] == value


@pytest.mark.parametrize("raw", [
    {"regressor": "rf"}, {"regressor": "XGBoost"}, {"regressor": "auto"},
    {"grey_threshold": -0.01}, {"grey_threshold": 1.01},
    {"grey_threshold": True}, {"grey_threshold": float("nan")},
    {"rho": -1}, {"rho": 2}, {"rho": float("inf")}, {"rho": True},
    {"max_win": 2}, {"max_win": 4.5}, {"max_win": True},
    {"win_len": 1}, {"win_len": 2}, {"win_len": -1}, {"win_len": True},
    {"lag": 0}, {"lag": -1}, {"lag": 1.5}, {"lag": True},
    {"seed": -1}, {"seed": 2**32}, {"seed": True},
    {"n_estimators": 5}, {"alpha": 0.1}, {"threads": 3},
    {"numpoint": 21}, {"iteration": 1}, {"variant": "knockout"},
])
def test_unknown_or_invalid_parameters_are_rejected(raw):
    with pytest.raises(ValueError):
        wrapper.parse_params(raw)


def test_stationary_columns_do_not_enter_native_temporal_data(inputs):
    data = prepared(inputs)
    matrix = data["time_series"]
    assert matrix.shape == (6, 3)
    np.testing.assert_array_equal(matrix[:, 0], [visit ** 1.3 for visit in range(1, 7)])
    assert data["unused_steady_state_columns"] == ["stationary-a", "stationary-b"]
    assert data["genes"] == inputs[2]
    assert not np.any(matrix == 9999)
    assert not np.any(matrix == 8888)


def test_more_than_one_course_is_rejected_instead_of_silent_selection(inputs):
    def split(rows):
        for row in rows:
            if row["column"] in {"t3", "t4", "t5"}:
                row.update(series_id="course-b", replicate="unit-b")
    mutate_table(inputs[1] / "column_descriptors.tsv", split)
    with pytest.raises(ValueError, match="one|single|1"):
        prepared(inputs)


@pytest.mark.parametrize("field,value", [
    ("sampling_design", "independent_samples"),
    ("timepoint", "1.5"), ("time_unit", "minute"),
])
def test_invalid_selected_temporal_geometry_rejects(inputs, field, value):
    def change(rows):
        for row in rows:
            if row["column"] == "t2":
                row[field] = value
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    with pytest.raises(ValueError):
        prepared(inputs)


@pytest.mark.parametrize("step", [1.0, 1e-13])
@pytest.mark.parametrize("duplicate_visit", [False, True])
def test_all_time_intervals_are_positive_even_in_tiny_units(inputs, step, duplicate_visit):
    def change(rows):
        for row in rows:
            if row["observation_type"] == "time_series":
                visit = int(row["column"][1:])
                if duplicate_visit and visit == 2:
                    visit = 1
                row["timepoint"] = str(visit * step)
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    if duplicate_visit:
        with pytest.raises(ValueError, match="strictly increasing"):
            prepared(inputs)
    else:
        prepared(inputs)


def test_unused_stationary_technical_duplicates_do_not_block(inputs):
    def change(rows):
        previous = next(row for row in rows if row["column"] == "stationary-a")
        other = next(row for row in rows if row["column"] == "stationary-b")
        other.update(previous, column="stationary-b", technical_replicate="technical-b")
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    prepared(inputs)


def test_selected_temporal_technical_duplicates_are_rejected(inputs):
    def change(rows):
        previous = next(row for row in rows if row["column"] == "t1")
        other = next(row for row in rows if row["column"] == "t2")
        other.update(previous, column="t2", technical_replicate="technical-b")
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    with pytest.raises(ValueError):
        prepared(inputs)


def test_regression_lag_leaves_at_least_two_pairs(inputs):
    prepared(inputs, lag=4)
    with pytest.raises(ValueError):
        prepared(inputs, lag=5)


def test_native_window_order_does_not_require_maximum_above_initial_window(inputs):
    prepared(inputs, win_len=13, max_win=3)


def test_four_points_require_an_explicit_valid_initial_window(inputs):
    def change(rows):
        for row in rows:
            if row["column"] in {"t4", "t5"}:
                row.update(
                    observation_type="steady_state", series_id="", timepoint="",
                    time_unit="", sampling_design="",
                )
    mutate_table(inputs[1] / "column_descriptors.tsv", change)
    with pytest.raises(ValueError, match="window|win_len|three|3"):
        prepared(inputs)
    prepared(inputs, win_len=3)


def test_constant_lagged_expression_is_rejected_before_regression(inputs):
    def change(rows):
        for column in [f"t{i}" for i in range(6)]:
            rows[0][column] = "1"
    mutate_table(inputs[0] / "expression.tsv", change)
    with pytest.raises(ValueError, match="constant|variance|standard"):
        prepared(inputs)


@pytest.mark.parametrize("value", ["nan", "inf", "not-numeric"])
def test_invalid_expression_is_rejected(inputs, value):
    mutate_table(inputs[0] / "expression.tsv", lambda rows: rows[0].update(t0=value))
    with pytest.raises(ValueError):
        prepared(inputs)


def test_required_descriptors_are_not_inferred_from_column_names(inputs):
    (inputs[1] / "column_descriptors.tsv").unlink()
    with pytest.raises((ValueError, FileNotFoundError)):
        prepared(inputs)


@pytest.mark.parametrize("identifier", ["", "0001", " gene "])
def test_duplicate_or_inexact_gene_ids_are_rejected(inputs, identifier):
    def change(rows):
        rows[1]["gene"] = identifier
    mutate_table(inputs[0] / "expression.tsv", change)
    with pytest.raises(ValueError):
        prepared(inputs)


@pytest.mark.parametrize("filename", ["DyGreyAssociation.py", "Regression.py"])
def test_native_patches_require_exact_source_identity(filename):
    raw = upstream_raw(filename)
    compile(wrapper.patched_source(raw, filename), filename, "exec")
    with pytest.raises(ValueError, match="SHA-256|hash|identity"):
        wrapper.patched_source(raw + b"\n", filename)


@pytest.mark.parametrize("points,window,maximum", [(21, None, 15), (42, None, 15), (6, 13, 3)])
def test_grey_windows_and_scores_match_the_unmodified_algorithm(points, window, maximum):
    raw = upstream_raw("DyGreyAssociation.py")
    original = native_namespace(raw.decode())
    adapted = native_namespace(wrapper.patched_source(raw, "DyGreyAssociation.py"))
    values = np.random.default_rng(82).uniform(0.01, 1, (points, 4))
    columns = np.array(["A", "B", "C", "D"])
    args = dict(data=values, columns=columns, numpoint=points, win_len=window, max_win=maximum)
    expected = original["ASW_GRA"](**args)
    actual = adapted["ASW_GRA"](**args)
    for target in range(4):
        data, _ = expected.data_process(target)
        assert expected.adaptive_sliding_window(data) == actual.adaptive_sliding_window(data)
    expected_index, expected_value = expected.ADAPATIVE_GRA()
    actual_index, actual_value = actual.ADAPATIVE_GRA()
    np.testing.assert_array_equal(actual_index, expected_index)
    np.testing.assert_array_equal(actual_value, expected_value)
    expected_series = original["GRA_Series"](expected_index, expected_value, columns)
    actual_series = adapted["GRA_Series"](actual_index, actual_value, columns)
    pd.testing.assert_series_equal(expected_series, actual_series)
    pd.testing.assert_series_equal(
        original["normalize"](expected_series, 0.4), adapted["normalize"](actual_series, 0.4)
    )


def test_canonical_export_preserves_source_target_direction_and_identifiers(tmp_path):
    genes = ["0001", "a,b", 'β(quote")']
    weights = np.array([[0, 0.25, 0], [0.5, 0, 0], [0, 0.75, 0]])
    output = tmp_path / "network.csv"
    wrapper.export_network(output, weights, genes)
    with output.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert {(row["source"], row["target"]): float(row["score"]) for row in rows} == {
        (genes[0], genes[1]): 0.25, (genes[1], genes[0]): 0.5, (genes[2], genes[1]): 0.75,
    }
    assert all(row["sign"] == "?" and row["context"] == "global" for row in rows)
    assert all(row["evidence"] == "association" for row in rows)


def test_an_empty_valid_network_is_preserved(tmp_path):
    output = tmp_path / "network.csv"
    wrapper.export_network(output, np.zeros((2, 2)), ["A", "B"])
    with output.open(newline="", encoding="utf-8") as handle:
        assert list(csv.DictReader(handle)) == []


class EstimatorRecorder:
    def __init__(self, family, events, **kwargs):
        self.family, self.events, self.parameters = family, events, kwargs
        events.append(("construct", family, kwargs))

    def fit(self, predictors, target):
        self.events.append(("fit", self.family, predictors.copy(), target.copy()))
        count = predictors.shape[1]
        self.feature_importances_ = np.arange(1, count + 1, dtype=float)
        self.coef_ = -self.feature_importances_
        return self

    def get_params(self, deep=True):
        return dict(self.parameters)


def regression_recorders(events):
    def zscore(array):
        return (array - array.mean(axis=0)) / array.std(axis=0)

    return {
        "zscore": zscore,
        **{
            family: (lambda _family=family, **kwargs: EstimatorRecorder(_family, events, **kwargs))
            for family in ("RandomForestRegressor", "XGBRegressor", "Lasso", "Ridge")
        },
    }


@pytest.mark.parametrize("regressor", ["RF", "Xgboost", "Lasso", "Ridge"])
def test_all_native_regressors_keep_lagged_standardization_and_score_orientation(regressor):
    raw = upstream_raw("Regression.py")
    original_events, adapted_events = [], []
    original = native_namespace(raw.decode(), regression_recorders(original_events))
    adapted = native_namespace(
        wrapper.patched_source(raw, "Regression.py"), regression_recorders(adapted_events)
    )
    frame = pd.DataFrame(np.random.default_rng(78).normal(size=(9, 4)), columns=list("ABCD"))
    expected = original["Regression"](frame, type=regressor).fit()
    actual = adapted["Regression"](frame, type=regressor).fit()
    pd.testing.assert_series_equal(actual, expected)
    expected_fits = [event for event in original_events if event[0] == "fit"]
    actual_fits = [event for event in adapted_events if event[0] == "fit"]
    assert len(actual_fits) == len(frame.columns)
    for expected_fit, actual_fit in zip(expected_fits, actual_fits):
        np.testing.assert_array_equal(actual_fit[2], expected_fit[2])
        np.testing.assert_array_equal(actual_fit[3], expected_fit[3])
        assert actual_fit[2].shape == (8, 3)
    native_parameters = original_events[0][2]
    adapted_parameters = adapted_events[0][2]
    for name, value in native_parameters.items():
        assert adapted_parameters[name] == value
    assert actual["(A,B)"] == 1
    assert actual["(D,B)"] == 3
    assert actual["(B,B)"] == 0


def test_xgboost_unknown_native_keywords_are_not_reinterpreted():
    raw = upstream_raw("Regression.py")
    events = []
    adapted = native_namespace(wrapper.patched_source(raw, "Regression.py"), regression_recorders(events))
    frame = pd.DataFrame(np.random.default_rng(9).normal(size=(6, 3)), columns=list("ABC"))
    adapted["Regression"](frame, type="Xgboost").fit()
    settings = events[0][2]
    assert {name: settings[name] for name in ("lr", "ntrees", "bylevel", "bytree")} == {
        "lr": 0.0001, "ntrees": 1000, "bylevel": 0.6, "bytree": 0.6,
    }
    assert "learning_rate" not in settings
    assert "n_estimators" not in settings
    assert "colsample_bylevel" not in settings
    assert "colsample_bytree" not in settings


@pytest.fixture
def recording_modules(monkeypatch):
    events = []
    association = ModuleType("GreyNet_recording_association")
    regression = ModuleType("GreyNet_recording_regression")
    association.__dict__.update(native_namespace(
        wrapper.patched_source(upstream_raw("DyGreyAssociation.py"), "DyGreyAssociation.py")
    ))
    regression.__dict__.update(native_namespace(
        wrapper.patched_source(upstream_raw("Regression.py"), "Regression.py"),
        regression_recorders(events),
    ))
    monkeypatch.setitem(sys.modules, "threadpoolctl", SimpleNamespace(
        threadpool_info=lambda: [], threadpool_limits=lambda **kwargs: nullcontext(),
    ))
    return events, {"association": association, "regression": regression}


def run_recording(inputs, modules, raw=None):
    root, extra, _ = inputs
    (root / "params.json").write_text(json.dumps(raw or {}))
    (root / "execution.json").write_text('{"mode":"global"}')
    return wrapper.run(
        input_path=root / "expression.tsv", params_path=root / "params.json",
        extra_dir=extra, output_dir=root / "out", threads=2, upstream=modules,
    )


@pytest.mark.parametrize("regressor", ["RF", "Xgboost", "Lasso", "Ridge"])
def test_native_pipeline_forwards_lag_and_preserves_fitted_target_progress(inputs, recording_modules, regressor):
    events, modules = recording_modules
    run_recording(inputs, modules, {"regressor": regressor, "lag": 2, "seed": 17})
    fits = [event for event in events if event[0] == "fit"]
    assert len(fits) == 3
    expected = prepared(inputs, lag=2)
    for target, fit in enumerate(fits):
        np.testing.assert_array_equal(fit[2], np.delete(expected["lagged_predictors"], target, axis=1))
        np.testing.assert_array_equal(fit[3], expected["lagged_targets"][:, target])
    if regressor in ("RF", "Xgboost"):
        assert events[0][2]["n_jobs"] == 2
        assert events[0][2]["random_state"] == 17
    journal = [json.loads(line) for line in
               (inputs[0] / "out/provenance/progress-events.jsonl").read_text().splitlines()]
    grey = [item["completed"] for item in journal if item["phase"] == "grey_association"]
    regression = [item["completed"] for item in journal if item["phase"] == "regression"]
    assert grey == [0, 1, 2, 3]
    assert regression == [3, 4, 5, 6]
    assert journal[-1]["status"] == "completed" and journal[-1]["percent"] == 100
    assert journal[-1]["completed"] == journal[-1]["total"] == 6
    with (inputs[0] / "out/network.csv").open(newline="", encoding="utf-8") as handle:
        edges = list(csv.DictReader(handle))
    assert edges
    assert set(row["source"] for row in edges) <= set(inputs[2])
    assert set(row["target"] for row in edges) <= set(inputs[2])
    assert not any("ANDREA_GENE_" in row["source"] + row["target"] for row in edges)


def test_distinguished_coefficient_reaches_the_native_grey_calculation(inputs, recording_modules):
    _, modules = recording_modules
    run_recording(inputs, modules, {"rho": 0.8})
    data = prepared(inputs)
    original = native_namespace(upstream_raw("DyGreyAssociation.py").decode())
    grey = original["ASW_GRA"](
        data["time_series"], np.array(data["native_genes"]), numpoint=6
    )
    original_calculation = grey.gra_cal
    grey.gra_cal = lambda co, target: original_calculation(co, target, rho=0.8)
    indices, values = grey.ADAPATIVE_GRA()
    expected = np.asarray(original["GRA_Series"](indices, values, np.array(data["native_genes"]))).reshape(3, 3)
    actual = pd.read_csv(inputs[0] / "out/provenance/grey-association.tsv", sep="\t", index_col=0).values
    np.testing.assert_allclose(actual, expected, rtol=0, atol=1e-16)


def test_nonfinite_grey_coefficients_are_not_hidden_by_binary_threshold(inputs, recording_modules):
    def identical_time_courses(rows):
        for row in rows[1:]:
            for column in [f"t{i}" for i in range(6)]:
                row[column] = rows[0][column]
    mutate_table(inputs[0] / "expression.tsv", identical_time_courses)
    events, modules = recording_modules
    with pytest.raises(ValueError, match="grey association|numerical"):
        run_recording(inputs, modules)
    assert not [event for event in events if event[0] == "fit"]
    progress = json.loads((inputs[0] / "out/progress.json").read_text())
    assert progress["status"] == "failed" and progress["completed"] == 0
    assert not (inputs[0] / "out/network.csv").exists()


def test_failed_regression_counts_only_completed_native_targets(inputs, recording_modules, monkeypatch):
    events, modules = recording_modules
    original_fit = EstimatorRecorder.fit

    def failing_fit(self, predictors, target):
        if len([event for event in events if event[0] == "fit"]) == 1:
            raise RuntimeError("native fit failed")
        return original_fit(self, predictors, target)

    monkeypatch.setattr(EstimatorRecorder, "fit", failing_fit)
    with pytest.raises(RuntimeError, match="native fit failed"):
        run_recording(inputs, modules)
    progress = json.loads((inputs[0] / "out/progress.json").read_text())
    assert progress["status"] == "failed" and progress["percent"] < 100
    assert progress["completed"] == 4 and progress["total"] == 6
    assert not (inputs[0] / "out/network.csv").exists()


def test_export_failure_never_reports_success(inputs, recording_modules, monkeypatch):
    _, modules = recording_modules

    def fail_export(*args, **kwargs):
        raise ValueError("invalid export")

    monkeypatch.setattr(wrapper, "export_network", fail_export)
    with pytest.raises(ValueError, match="invalid export"):
        run_recording(inputs, modules)
    progress = json.loads((inputs[0] / "out/progress.json").read_text())
    assert progress["status"] == "failed" and progress["percent"] < 100
    assert progress["completed"] == progress["total"] == 6
