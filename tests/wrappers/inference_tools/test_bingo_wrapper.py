"""BINGO adaptation and scientific invariants; native fits use the smoke runner."""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
from pathlib import Path

import numpy as np
import pytest

from andrea.core.shared import column_metadata

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "wrappers/inference_tools/scripts/templates/python"))
sys.modules.setdefault("_column_metadata", column_metadata)
spec = importlib.util.spec_from_file_location(
    "bingo_wrapper", ROOT / "wrappers/inference_tools/tools/bingo/run_tool.py"
)
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


def write_table(path, headings, rows):
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(headings)
        writer.writerows(rows)


def alter_metadata(extra, mutate):
    path = extra / "column_descriptors.tsv"
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        fields, rows = reader.fieldnames, list(reader)
    mutate(rows)
    write_table(
        path, fields, [[row.get(field, "") for field in fields] for row in rows]
    )


@pytest.fixture
def inputs(tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    genes = ["0001", "TF with spaces", 'β,quote"']
    courses = {"a": [5, 5.5, 8, 9], "b": [0, 0.4, 1, 2, 5]}
    columns = [f"{s}{t}" for s, times in courses.items() for t in range(len(times))]
    columns = list(reversed(columns)) + ["ss1", "ss2"]
    values = []
    for gene_index, gene in enumerate(genes):
        values.append(
            [
                gene,
                *[
                    (
                        999 + gene_index
                        if column.startswith("ss")
                        else 1
                        + gene_index
                        + (gene_index + 1) * (int(column[1:]) + 1) ** 2
                        + (0.2 if column.startswith("b") else 0)
                    )
                    for column in columns
                ],
            ]
        )
    write_table(tmp_path / "expression.tsv", ["gene", *columns], values)
    fields = [
        *column_metadata.TEMPORAL_COLUMNS,
        "temperature",
        "perturbation",
        "target",
        "dose",
        "control",
        "intervention_timepoint",
        "intervention_time_unit",
    ]
    rows = []
    for column in reversed(columns):
        if column.startswith("ss"):
            row = dict(
                column=column,
                observation_type="steady_state",
                condition="baseline",
                replicate="ss",
                observation_id=column,
                technical_replicate="1",
            )
        else:
            series, visit = column[0], int(column[1:])
            row = dict(
                column=column,
                observation_type="time_series",
                series_id=series,
                condition="condition",
                replicate=series,
                observation_id=f"obs:{column}",
                technical_replicate="1",
                timepoint=str(courses[series][visit]),
                time_unit="hour",
                sampling_design="longitudinal",
                temperature=str(20 + visit),
                control="false",
            )
        rows.append([row.get(field, "") for field in fields])
    write_table(extra / "column_descriptors.tsv", fields, rows)
    return tmp_path, extra, genes


def prepared(inputs, **params):
    root, extra, _ = inputs
    return wrapper.prepare_data(root / "expression.tsv", extra, params)


def test_lighter_approximation_defaults_preserve_sampling_budget_and_dynamic_prior():
    params = wrapper.parse_params({})
    assert {
        name: params[name]
        for name in ["burn_in", "its", "nstep", "nr_pi", "etraj", "Theur", "link_pr"]
    } == {
        "burn_in": 3000,
        "its": 10000,
        "nstep": 3,
        "nr_pi": 40,
        "etraj": 0.1,
        "Theur": 1,
        "link_pr": None,
    }
    assert params["chains"] == 1
    assert params["external_input_columns"] == []
    spec = json.loads(
        (ROOT / "andrea/catalog_inference_tools/tools/bingo/toolspec.json").read_text()
    )
    assert params == {name: value["default"] for name, value in spec["params"].items()}


@pytest.mark.parametrize(
    "params",
    [
        {"its": 0},
        {"its": 11},
        {"burn_in": 1},
        {"burn_in": -10},
        {"nstep": 0},
        {"nr_pi": 0},
        {"chains": 0},
        {"chains": True},
        {"Theur": 0},
        {"etraj": 1.1},
        {"ebeta": -0.1},
        {"egamma": -1},
        {"ea": float("nan")},
        {"eq": float("inf")},
        {"link_pr": 0},
        {"seed": -1},
        {"seed": 2**32},
        {"external_input_columns": ["temperature", "temperature"]},
        {"unknown_option": 1},
        {"use_knockout_annotations": True},
    ],
)
def test_rejects_invalid_parameters(params):
    with pytest.raises(ValueError):
        wrapper.parse_params(params)


@pytest.mark.parametrize(
    "chains, its, retained, warns",
    [
        (1, 10000, 1000, True),
        (1, 49990, 4999, True),
        (1, 50000, 5000, False),
        (2, 24990, 4998, True),
        (2, 25000, 5000, False),
        (5, 10000, 5000, False),
        (6, 10000, 6000, False),
    ],
)
def test_sample_recommendation_counts_pooled_retained_samples(chains, its, retained, warns):
    params = wrapper.parse_params({"chains": chains, "its": its})
    warnings = wrapper.parameter_warnings(params)
    sample_warnings = [message for message in warnings if "5000" in message]
    assert bool(sample_warnings) is warns
    if warns:
        assert f"collect {retained} retained network samples in total" in sample_warnings[0]
    assert any("does not establish posterior convergence" in message for message in warnings)


def test_native_positive_boundary_options_are_available():
    params = wrapper.parse_params(
        {
            "nstep": 1,
            "nr_pi": 1,
            "burn_in": 0,
            "its": 10,
            "ebeta": 0,
            "etraj": 1,
            "seed": 2**32 - 1,
        }
    )
    assert params["burn_in"] == 0
    assert params["nr_pi"] == 1
    assert wrapper.parse_params({"etraj": 0})["etraj"] == 0


def chain_summary(*, burn_in=200, sampling=1000, burn_accepted=0, accepted=0, seed=0):
    return {
        "seed": seed,
        "burn_in_iterations": burn_in,
        "sampling_iterations": sampling,
        "burn_in_statistics": {"acctraj": burn_accepted} if burn_in else {},
        "sampling_statistics": {"acctraj": accepted, "acctop": [0, 2, 0]},
    }


def test_frozen_native_trajectory_is_a_runtime_diagnostic_per_chain_and_phase():
    diagnostics, warnings = wrapper.sampling_diagnostics([
        chain_summary(),
        chain_summary(burn_accepted=20, accepted=50, seed=1),
    ])
    assert len(warnings) == 2
    assert "chain 1" in warnings[0] and "burn_in (0/200)" in warnings[0]
    assert "sampling (0/1000)" in warnings[1]
    assert all("phase-start state" in message for message in warnings)
    assert diagnostics[0]["phases"]["sampling"] == {
        "trajectory_proposals": 1000,
        "accepted_trajectory_proposals": 0,
        "trajectory_acceptance_fraction": 0.0,
    }
    assert diagnostics[1]["phases"]["sampling"]["trajectory_acceptance_fraction"] == 0.05
    # Accepted topology-change counts do not reveal attempted topology proposals.
    assert "topology_acceptance_fraction" not in str(diagnostics)


def test_skipped_burn_in_does_not_create_a_zero_acceptance_warning():
    diagnostics, warnings = wrapper.sampling_diagnostics([
        chain_summary(burn_in=0, accepted=1),
    ])
    assert warnings == []
    assert set(diagnostics[0]["phases"]) == {"sampling"}


@pytest.mark.parametrize("accepted", [-1, 1001, 0.5, True, float("nan"), float("inf")])
def test_invalid_native_trajectory_acceptance_count_is_rejected(accepted):
    with pytest.raises(ValueError, match="invalid trajectory acceptance counts"):
        wrapper.sampling_diagnostics([chain_summary(accepted=accepted)])


def test_routes_ragged_irregular_courses_without_creating_transitions(inputs):
    data = prepared(inputs)
    assert data["genes"] == inputs[2]
    assert [list(block.shape) for block in data["native_data"]] == [[3, 4], [3, 5]]
    assert [series["timepoints"] for series in data["series"]] == [
        [5, 5.5, 8, 9],
        [0, 0.4, 1, 2, 5],
    ]
    assert set(data["unused_steady_state_columns"]) == {"ss1", "ss2"}
    assert all(float(block.max()) < 999 for block in data["native_data"])


def test_steady_state_values_cannot_rescue_constant_temporal_courses(inputs):
    root, _, _ = inputs
    path = root / "expression.tsv"
    with path.open() as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    rows[1][1:] = [
        "1000" if column.startswith("ss") else "1" if column.startswith("a") else "2"
        for column in rows[0][1:]
    ]
    write_table(path, rows[0], rows[1:])
    with pytest.raises(ValueError, match="vari|constant|degenerate"):
        prepared(inputs)


def test_declared_numeric_covariates_use_existing_metadata(inputs):
    data = prepared(inputs, external_input_columns=["temperature"])
    assert [block.shape for block in data["external_inputs"]] == [(1, 4), (1, 5)]
    np.testing.assert_array_equal(data["external_inputs"][0], [[20, 21, 22, 23]])
    assert data["sure"].shape == (3, 4)


@pytest.mark.parametrize("bad", ["", "not-a-number", "nan", "inf"])
def test_invalid_selected_covariate_values_fail_before_fitting(inputs, bad):
    alter_metadata(
        inputs[1],
        lambda rows: next(row for row in rows if row["column"] == "a1").update(
            temperature=bad
        ),
    )
    with pytest.raises(ValueError):
        prepared(inputs, external_input_columns=["temperature"])


def test_tf_restriction_encodes_absence_not_signed_regulation(inputs):
    (_, extra, genes) = inputs
    (extra / "tf_list.txt").write_text(genes[0] + "\n")
    data = prepared(inputs, external_input_columns=["temperature"])
    assert data["sure"].shape == (3, 4)
    np.testing.assert_array_equal(data["sure"][:, 1:3], -np.ones((3, 2)))
    np.testing.assert_array_equal(data["sure"][:, [0, 3]], np.zeros((3, 2)))


def test_intervention_metadata_does_not_change_expression_only_fitting(inputs):
    before = prepared(inputs)
    alter_metadata(
        inputs[1],
        lambda rows: [
            row.update(perturbation="knockdown", target="0001", control="true")
            for row in rows
            if row["series_id"] == "a"
        ],
    )
    after = prepared(inputs)
    for original, annotated in zip(before["native_data"], after["native_data"]):
        np.testing.assert_array_equal(original, annotated)
    np.testing.assert_array_equal(before["sure"], after["sure"])
    assert after["warnings"] == before["warnings"]


def test_matrix_prior_keeps_native_target_source_orientation(inputs):
    odds = [[1, 2, 3], [4, 5, 6], [7, 8, 9]]
    data = prepared(inputs, link_pr=odds)
    assert data["genes"] == inputs[2]
    with pytest.raises(ValueError):
        prepared(inputs, link_pr=[[1, 2], [3, 4]])


def test_posterior_export_preserves_ids_and_transposes_native_matrix(tmp_path):
    genes = ["0001", "TF with spaces", 'β,quote"']
    matrix = np.array([[0.8, 0.2, 0], [0, 0.9, 0.75], [0.4, 0, 1]])
    path = tmp_path / "network.csv"
    wrapper.export_network(path, matrix, genes)
    with path.open() as handle:
        rows = list(csv.DictReader(handle))
    assert {(row["source"], row["target"], float(row["score"])) for row in rows} == {
        (genes[1], genes[0], 0.2),
        (genes[2], genes[1], 0.75),
        (genes[0], genes[2], 0.4),
    }
    assert all(row["sign"] == "?" and row["context"] == "global" for row in rows)


def test_octave_literals_cannot_turn_identifiers_into_code():
    assert wrapper.octave_string("it's data") == "'it''s data'"
    with pytest.raises(ValueError):
        wrapper.octave_string("line\nbreak")


def test_constant_data_fail_before_native_launch_and_keep_failed_progress(
    inputs, monkeypatch
):
    root, extra, _ = inputs
    path = root / "expression.tsv"
    with path.open() as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    rows[1][1:] = ["1"] * (len(rows[0]) - 1)
    write_table(path, rows[0], rows[1:])
    (root / "params.json").write_text("{}")
    (root / "execution.json").write_text('{"mode":"global"}')

    def forbidden(*args, **kwargs):
        raise AssertionError("Invalid scientific data must not launch Octave")

    monkeypatch.setattr(wrapper.subprocess, "Popen", forbidden)
    output = root / "out"
    with pytest.raises(ValueError, match="variation|constant|degenerate"):
        wrapper.run(
            input_path=path,
            params_path=root / "params.json",
            extra_dir=extra,
            output_dir=output,
            threads=1,
            upstream_dir=root / "unused-source",
        )
    progress = json.loads((output / "progress.json").read_text())
    assert progress["status"] == "failed"
    assert progress["completed"] == 0
    assert not (output / "network.csv").exists()


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -0.1, 1.1])
def test_invalid_native_posterior_is_not_exported(tmp_path, value):
    output = tmp_path / "network.csv"
    with pytest.raises(ValueError):
        wrapper.export_network(output, [[0, value], [0.4, 0]], ["A", "B"])
    assert not output.exists()


def test_external_covariate_effects_do_not_become_gene_edges(tmp_path):
    output = tmp_path / "network.csv"
    wrapper.export_network(output, [[0, 0.2, 1], [0.4, 0, 0.9]], ["A", "B"])
    with output.open() as handle:
        rows = list(csv.DictReader(handle))
    assert {(row["source"], row["target"]) for row in rows} == {("A", "B"), ("B", "A")}


def test_source_patches_are_guarded_and_confined_to_controls_and_observation():
    native = ROOT / "wrappers/inference_tools/tools/bingo/repo/BINGO/BINGO_files"
    if not native.exists():
        pytest.skip("Optional upstream evidence clone is unavailable")
    for name in wrapper.UPSTREAM_SOURCES:
        raw = (native / name).read_bytes()
        patched = wrapper.patched_source(name, raw)
        if name not in {"BINGO.m", "BINGO_init.m"}:
            assert patched == raw
        else:
            assert patched != raw
        with pytest.raises(ValueError, match="pinned SHA-256"):
            wrapper.patched_source(name, raw + b"\n")
