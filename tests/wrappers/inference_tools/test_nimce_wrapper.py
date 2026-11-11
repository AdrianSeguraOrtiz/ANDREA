"""NIMCE normalized routing, pinned native invocation and observed completion.

No algorithm is reimplemented and no calibration is run. Native executions use
the standard opt-in Docker smoke runner, separately from these adapter tests.
"""

from __future__ import annotations

import csv
import importlib.util
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace

import numpy as np
import pytest

ROOT = Path(__file__).resolve().parents[3]
SOURCE = ROOT / "wrappers/inference_tools/tools/nimce/run_tool.py"
UPSTREAM = ROOT / "wrappers/inference_tools/tools/nimce/repo/NIMCE"
sys.path.insert(0, str(ROOT / "wrappers/inference_tools/scripts/templates/python"))
metadata_spec = importlib.util.spec_from_file_location(
    "_column_metadata", ROOT / "andrea/core/shared/column_metadata.py"
)
metadata = importlib.util.module_from_spec(metadata_spec)
sys.modules["_column_metadata"] = metadata
metadata_spec.loader.exec_module(metadata)
spec = importlib.util.spec_from_file_location("nimce_wrapper", SOURCE)
wrapper = importlib.util.module_from_spec(spec)
spec.loader.exec_module(wrapper)


def write_tsv(path, headings, rows):
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle, delimiter="\t")
        writer.writerow(headings)
        writer.writerows(rows)


def mutate_descriptors(extra, mutate):
    path = extra / "column_descriptors.tsv"
    with path.open(encoding="utf-8", newline="") as handle:
        reader = csv.DictReader(handle, delimiter="\t")
        headings, rows = reader.fieldnames, list(reader)
    mutate(rows)
    write_tsv(path, headings, [[row[key] for key in headings] for row in rows])


@pytest.fixture
def inputs(tmp_path):
    extra = tmp_path / "extra"
    extra.mkdir()
    genes = ["0001", "TF with spaces", 'β,quote"']
    columns = [
        f"{series}{point}" for series in ("b", "a") for point in (3, 0, 4, 1, 5, 2)
    ] + ["steady-1", "steady-2"]
    write_tsv(
        tmp_path / "expression.tsv",
        ["gene", *columns],
        [
            [
                gene,
                *(
                    (
                        (100 if column[0] == "b" else 0) + (index + 1) * int(column[1:])
                        if not column.startswith("steady")
                        else 9000 + index
                    )
                    for column in columns
                ),
            ]
            for index, gene in enumerate(genes)
        ],
    )
    descriptors = []
    for column in reversed(columns):
        if column.startswith("steady"):
            # Legitimate technical replication of an ignored steady-state role.
            row = [
                column,
                "steady_state",
                "",
                "baseline",
                "steady-unit",
                "steady-observation",
                column,
                "",
                "",
                "",
            ]
        else:
            row = [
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
        descriptors.append(row)
    write_tsv(extra / "column_descriptors.tsv", metadata.TEMPORAL_COLUMNS, descriptors)
    (tmp_path / "params.json").write_text("{}")
    (tmp_path / "execution.json").write_text('{"mode":"global"}')
    return tmp_path, extra, genes


def prepared(inputs, **params):
    root, extra, _ = inputs
    return wrapper.prepare_data(root / "expression.tsv", extra, params)


def source_bytes(name):
    path = UPSTREAM / name
    if not path.is_file():
        pytest.skip("Optional user-supplied read-only upstream clone is unavailable")
    return path.read_bytes()


def test_native_defaults_and_valid_nondefault_lag_domain():
    assert wrapper.parse_params({}) == {
        "window_num": 3,
        "time_lag": 2,
        "h": 0.45,
        "lamda2": 0.04,
        "seed": 0,
    }
    assert (
        wrapper.parse_params(
            {"window_num": 5, "time_lag": 4, "lamda2": 0, "seed": 2**32 - 1}
        )["time_lag"]
        == 4
    )
    assert (
        len(
            wrapper.parameter_warnings(
                wrapper.parse_params({"window_num": 5, "time_lag": 4})
            )
        )
        == 2
    )


@pytest.mark.parametrize(
    "raw",
    [
        {"window_num": 2},
        {"window_num": True},
        {"window_num": 3.5},
        {"time_lag": 1},
        {"time_lag": 3},
        {"time_lag": True},
        {"h": 0},
        {"h": -0.1},
        {"h": float("nan")},
        {"h": float("inf")},
        {"h": True},
        {"lamda2": -1},
        {"lamda2": float("nan")},
        {"lamda2": False},
        {"seed": -1},
        {"seed": 2**32},
        {"seed": True},
        {"timepoint": 6},
        {"nsample": 2},
        {"lamda1": 0.1},
        {"tf_list": "x"},
        {"threads": 1},
        {"variant": "knockout"},
    ],
)
def test_invalid_and_nonpublic_parameters_are_rejected(raw):
    with pytest.raises(ValueError):
        wrapper.parse_params(raw)


def test_sorts_independent_courses_and_ignores_steady_state_technical_replicates(
    inputs,
):
    data = prepared(inputs)
    assert data["native_data"].shape == (12, 3)
    assert data["genes"] == inputs[2]
    np.testing.assert_array_equal(data["native_data"][:6, 0], np.arange(6))
    np.testing.assert_array_equal(data["native_data"][6:, 0], np.arange(100, 106))
    assert data["series"][1]["timepoints"] == list(range(20, 26))
    assert data["pooled_window_rows"] == 8
    assert set(data["unused_steady_state_columns"]) == {"steady-1", "steady-2"}


def test_explicit_unrelated_extras_do_not_restrict_the_native_all_gene_network(inputs):
    _, extra, _ = inputs
    (extra / "tf_list.txt").write_text("0001\n")
    assert prepared(inputs)["genes"] == inputs[2]


@pytest.mark.parametrize("index_label", ["", "gene"])
def test_expression_index_label_does_not_reserve_an_observation_id(
    tmp_path, index_label
):
    path = tmp_path / "expression.tsv"
    write_tsv(path, [index_label, "gene", "visit 2"], [["0001", 1, 2], ["β", 3, 4]])
    genes, columns, values = wrapper.read_matrix(path)
    assert genes == ["0001", "β"]
    assert columns == ["gene", "visit 2"]
    np.testing.assert_array_equal(values, [[1, 2], [3, 4]])


@pytest.mark.parametrize(
    "change,match",
    [
        (
            lambda rows: [
                row.update(timepoint="1.5") for row in rows if row["column"] == "a1"
            ],
            "regular",
        ),
        (
            lambda rows: [
                row.update(timepoint=str(20 + 2 * int(row["column"][1:])))
                for row in rows
                if row["column"].startswith("b")
            ],
            "common sampling interval",
        ),
        (
            lambda rows: [
                row.update(sampling_design="independent_samples")
                for row in rows
                if row["observation_type"] == "time_series"
            ],
            "longitudinal",
        ),
        (
            lambda rows: [
                row.update(time_unit="minute")
                for row in rows
                if row["column"].startswith("b")
            ],
            "time_unit",
        ),
    ],
)
def test_unrepresentable_temporal_geometry_is_rejected(inputs, change, match):
    _, extra, _ = inputs
    mutate_descriptors(extra, change)
    with pytest.raises(ValueError, match=match):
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
    mutate_descriptors(inputs[1], change)
    if duplicate_visit:
        with pytest.raises(ValueError, match="strictly increasing"):
            prepared(inputs)
    else:
        assert prepared(inputs)["sampling_interval"] == step


def test_time_series_technical_replication_is_not_implicitly_averaged(inputs):
    _, extra, _ = inputs

    def change(rows):
        for row in rows:
            if row["column"] == "a1":
                row.update(
                    observation_id="obs:a0",
                    timepoint="0",
                    technical_replicate="technical-2",
                )

    mutate_descriptors(extra, change)
    with pytest.raises(ValueError, match="technical replicates"):
        prepared(inputs)


def test_lag_windows_need_at_least_two_pooled_observations(inputs):
    # Two independent series with T=W legitimately pool one window each.
    assert prepared(inputs, window_num=6)["pooled_window_rows"] == 2
    with pytest.raises(ValueError, match="window_num"):
        prepared(inputs, window_num=7)


def retain_expression_columns(root, extra, keep):
    path = root / "expression.tsv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    selected = [
        0,
        *(index for index, value in enumerate(rows[0][1:], 1) if keep(value)),
    ]
    write_tsv(
        path,
        [rows[0][index] for index in selected],
        [[row[index] for index in selected] for row in rows[1:]],
    )
    mutate_descriptors(
        extra,
        lambda rows: rows.__setitem__(
            slice(None), [row for row in rows if keep(row["column"])]
        ),
    )


def test_one_native_copula_observation_is_rejected_even_if_window_fits(inputs):
    root, extra, _ = inputs
    retain_expression_columns(root, extra, lambda column: column.startswith("a"))
    with pytest.raises(ValueError, match="two pooled"):
        prepared(inputs, window_num=6)


def test_unequal_series_lengths_are_rejected_instead_of_padding_or_truncating(inputs):
    root, extra, _ = inputs
    retain_expression_columns(root, extra, lambda column: column != "b5")
    with pytest.raises(ValueError, match="same number of timepoints"):
        prepared(inputs)


def change_first_gene_expression(inputs, value_for_column):
    root, _, _ = inputs
    path = root / "expression.tsv"
    with path.open(encoding="utf-8", newline="") as handle:
        rows = list(csv.reader(handle, delimiter="\t"))
    rows[1][1:] = [str(value_for_column(column)) for column in rows[0][1:]]
    write_tsv(path, rows[0], rows[1:])


@pytest.mark.parametrize("constant", [0.0, 1.0, -1.0])
def test_constant_temporal_genes_are_rejected_even_when_steady_state_varies(
    inputs, constant
):
    change_first_gene_expression(
        inputs,
        lambda column: 100 + int(column[-1])
        if column.startswith("steady")
        else constant,
    )
    with pytest.raises(ValueError, match="constant or numerically degenerate.*0001"):
        prepared(inputs)


@pytest.mark.parametrize("baseline", [1.0, -1.0, 1e200, 1e-200])
def test_variation_at_floating_point_precision_is_rejected(inputs, baseline):
    adjacent = np.nextafter(baseline, np.inf if baseline > 0 else -np.inf)
    change_first_gene_expression(
        inputs,
        lambda column: baseline
        if column.startswith("steady") or int(column[1:]) % 2 == 0
        else adjacent,
    )
    with pytest.raises(ValueError, match="floating-point precision"):
        prepared(inputs)


@pytest.mark.parametrize("scale", [1e-250, 1.0, 1e250])
def test_proportional_variation_is_valid_regardless_of_expression_units(inputs, scale):
    change_first_gene_expression(
        inputs,
        lambda column: scale * (1 + int(column[1:]))
        if not column.startswith("steady")
        else 0,
    )
    data = prepared(inputs)
    assert data["native_data"].shape == (12, 3)
    assert data["repeated_time_series_values_per_gene"][inputs[2][0]] == 6


def test_global_variation_cannot_hide_a_constant_native_lag_window(inputs):
    change_first_gene_expression(
        inputs,
        lambda column: 2
        if not column.startswith("steady") and int(column[1:]) == 0
        else 1,
    )
    with pytest.raises(ValueError, match="lag-window position 1"):
        prepared(inputs)


def test_constant_unused_shift_does_not_restrict_a_nondefault_native_delay(inputs):
    # W=5,L=4 consumes native blocks 0,1,2,4, whose chronological starts are
    # 4,3,2,0. Native block 3 (chronological start 1) is never rank-transformed.
    values = [0, 1, 1, 2, 3, 4]
    change_first_gene_expression(
        inputs,
        lambda column: values[int(column[1:])]
        if not column.startswith("steady")
        else 0,
    )
    data = prepared(inputs, window_num=5, time_lag=4)
    assert data["pooled_window_rows"] == 4


def test_constant_shift_consumed_only_by_causation_entropy_is_rejected(inputs):
    # With W=5,L=4, native block 2 enters causation entropy, although transfer
    # entropy references only native blocks 0,1,4. Its chronological start is 2.
    values = [0, 1, 2, 2, 3, 4]
    change_first_gene_expression(
        inputs,
        lambda column: values[int(column[1:])]
        if not column.startswith("steady")
        else 0,
    )
    with pytest.raises(ValueError, match="lag-window position 3"):
        prepared(inputs, window_num=5, time_lag=4)


def test_pooled_variation_between_independent_courses_remains_valid(inputs):
    change_first_gene_expression(
        inputs, lambda column: 1 if column.startswith("a") else 2
    )
    data = prepared(inputs)
    np.testing.assert_array_equal(data["native_data"][:6, 0], np.ones(6))
    np.testing.assert_array_equal(data["native_data"][6:, 0], np.full(6, 2))
    assert data["repeated_time_series_values_per_gene"][inputs[2][0]] == 10


@pytest.mark.parametrize("name", list(wrapper.UPSTREAM_SOURCES))
def test_observation_patch_keeps_original_numerical_statements(name):
    raw = source_bytes(name)
    patched = wrapper.patched_source(name, raw)
    # Only inserted standalone progress statements may differ.
    numerical = b"".join(
        line
        for line in patched.splitlines(keepends=True)
        if b"ANDREA_NIMCE_PROGRESS" not in line
    )
    assert numerical == raw
    with pytest.raises(ValueError, match="SHA-256"):
        wrapper.patched_source(name, raw + b"\n")


def test_unchanged_native_source_retains_all_first_neighbor_and_window_semantics():
    raw = source_bytes("creatGcmi.m")
    patched = wrapper.patched_source("creatGcmi.m", raw)
    assert b"adj_num=size(adj_gene_set,1);" in patched
    assert b"cemax=max(ce_value,a);" in patched
    assert source_bytes("NIMCE.m") == wrapper.patched_source(
        "NIMCE.m", source_bytes("NIMCE.m")
    )


def test_archive_is_verified_before_creating_source_directory(tmp_path):
    archive = tmp_path / "source.tar.gz"
    archive.write_bytes(b"untrusted source")
    output = tmp_path / "native"
    with pytest.raises(ValueError, match="archive"):
        wrapper.prepare_upstream(output_dir=output, archive_path=archive)
    assert not output.exists()


def test_build_source_fetch_is_from_public_pinned_repository(monkeypatch, tmp_path):
    requested = []

    def fetch(url, timeout):
        requested.append((url, timeout))
        return io.BytesIO(b"untrusted source")

    monkeypatch.setattr(wrapper.urllib.request, "urlopen", fetch)
    with pytest.raises(ValueError, match="archive"):
        wrapper.prepare_upstream(output_dir=tmp_path / "native")
    assert requested == [
        (
            f"https://codeload.github.com/CSUBioGroup/NIMCE/tar.gz/{wrapper.UPSTREAM_COMMIT}",
            60,
        )
    ]


def test_driver_passes_data_as_numbers_and_safely_quotes_paths(tmp_path):
    driver = tmp_path / "driver.m"
    wrapper.write_driver(
        driver,
        upstream_dir=Path("/app/nimce"),
        input_path=Path("/io/a 'quote'/data.tsv"),
        matrix_path=tmp_path / "matrix.tsv",
        resources_path=tmp_path / "resources.json",
        params=wrapper.parse_params({"window_num": 5, "time_lag": 4, "seed": 17}),
        timepoints_per_series=21,
        threads=2,
    )
    source = driver.read_text()
    assert "'/io/a ''quote''/data.tsv'" in source
    assert "rng(17, 'twister')" in source
    assert "NIMCE(data, 21, 5, 4, 0.45, 0.04)" in source
    assert "statistics_packages{1}.version" in source
    assert "'requested_threads', 2" in source
    assert "'blas_version', version('-blas')" in source
    with pytest.raises(ValueError, match="line breaks"):
        wrapper.octave_string("path\ncode")


def test_export_retains_native_direction_and_only_positive_offdiagonal_scores(tmp_path):
    path = tmp_path / "network.csv"
    genes = ["0001", "TF with spaces", 'β,quote"']
    count = wrapper.export_network(
        path, [[1, 0.4, -0.1], [0.2, 0, 0], [0.9, 0, 0]], genes
    )
    with path.open(newline="", encoding="utf-8") as handle:
        rows = list(csv.DictReader(handle))
    assert count == 3
    assert [(row["source"], row["target"]) for row in rows] == [
        (genes[2], genes[0]),
        (genes[0], genes[1]),
        (genes[1], genes[0]),
    ]
    assert all(
        row["sign"] == "?"
        and row["evidence"] == "association"
        and row["context"] == "global"
        for row in rows
    )
    with pytest.raises(ValueError, match="finite"):
        wrapper.export_network(path, [[0, float("nan")], [0, 0]], ["a", "b"])


def run_with_recorded_native(inputs, monkeypatch, events=None, returncode=0):
    root, extra, _ = inputs
    out = root / "out"
    captured = {}
    monkeypatch.setattr(
        wrapper,
        "verify_installed_sources",
        lambda path: {"upstream_commit": wrapper.UPSTREAM_COMMIT},
    )
    if events is None:
        events = [
            *(f"ANDREA_NIMCE_PROGRESS\tte\t{index}\t3\n" for index in range(1, 4)),
            "ANDREA_NIMCE_PROGRESS\tclustering\n",
            *(f"ANDREA_NIMCE_PROGRESS\tce\t{index}\t3\n" for index in range(1, 4)),
        ]

    def popen(args, **kwargs):
        captured.update(args=args, **kwargs)
        np.savetxt(
            out / "provenance/native-score-matrix.tsv",
            [[0, 0.4, 0], [0.2, 0, 0], [0, 0, 0]],
            delimiter="\t",
        )
        return SimpleNamespace(
            stdout=iter(events),
            pid=999999999,
            wait=lambda: returncode,
            poll=lambda: returncode,
        )

    monkeypatch.setattr(wrapper.subprocess, "Popen", popen)
    resolved = wrapper.run(
        input_path=root / "expression.tsv",
        params_path=root / "params.json",
        extra_dir=extra,
        output_dir=out,
        threads=2,
    )
    return resolved, captured, out


def test_runtime_observes_each_native_completion_and_exports_canonical_network(
    inputs, monkeypatch
):
    resolved, captured, out = run_with_recorded_native(inputs, monkeypatch)
    assert captured["args"][:4] == ["octave-cli", "--quiet", "--no-gui", "--no-history"]
    assert captured["env"]["OPENBLAS_NUM_THREADS"] == "2"
    assert captured["env"]["OMP_NUM_THREADS"] == "2"
    assert captured["stderr"] == wrapper.subprocess.STDOUT
    assert resolved["network_edge_count"] == 2
    events = [
        json.loads(line)
        for line in (out / "provenance/progress-events.jsonl").read_text().splitlines()
    ]
    assert [event["percent"] for event in events] == sorted(
        event["percent"] for event in events
    )
    assert any(event["phase"] == "clustering" for event in events)
    assert events[-1]["completed"] == events[-1]["total"] == 6
    assert events[-1]["status"] == "completed" and events[-1]["percent"] == 100


def test_native_backend_intrinsic_thread_bound_is_enforced_before_inference(
    inputs, monkeypatch
):
    root, extra, _ = inputs
    monkeypatch.setattr(
        wrapper.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail(
            "Native inference must not start above the backend thread bound"
        ),
    )
    with pytest.raises(ValueError, match="at most 128 threads"):
        wrapper.run(
            input_path=root / "expression.tsv",
            params_path=root / "params.json",
            extra_dir=extra,
            output_dir=root / "out",
            threads=129,
        )
    assert wrapper.MAX_THREADS == 128
    assert json.loads((root / "out/progress.json").read_text())["status"] == "failed"


def test_constant_input_fails_before_native_launch_and_never_exports_network(
    inputs, monkeypatch
):
    root, extra, _ = inputs
    change_first_gene_expression(inputs, lambda column: 0)
    monkeypatch.setattr(
        wrapper.subprocess,
        "Popen",
        lambda *args, **kwargs: pytest.fail(
            "Native inference must not start with degenerate expression"
        ),
    )
    with pytest.raises(ValueError, match="constant or numerically degenerate"):
        wrapper.run(
            input_path=root / "expression.tsv",
            params_path=root / "params.json",
            extra_dir=extra,
            output_dir=root / "out",
            threads=1,
        )
    progress = json.loads((root / "out/progress.json").read_text())
    assert progress["status"] == "failed"
    assert "0001" in progress["error"]
    assert not (root / "out/network.csv").exists()
    assert not (root / "out/provenance/native-timeseries.tsv").exists()


@pytest.mark.parametrize(
    "events,returncode,match",
    [
        (["ANDREA_NIMCE_PROGRESS\tte\t2\t3\n"], 0, "Inconsistent"),
        (["ANDREA_NIMCE_PROGRESS\tce\t1\t3\n"], 0, "Inconsistent"),
        (["ANDREA_NIMCE_PROGRESS\tclustering\n"], 0, "before"),
        ([], 0, "without every"),
        (["native kernel failure\n"], 1, "native kernel failure"),
    ],
)
def test_native_failure_or_incomplete_observation_never_reports_success(
    inputs, monkeypatch, events, returncode, match
):
    with pytest.raises((ValueError, RuntimeError), match=match):
        run_with_recorded_native(
            inputs, monkeypatch, events=events, returncode=returncode
        )
    out = inputs[0] / "out"
    assert not (out / "network.csv").exists()
    assert json.loads((out / "progress.json").read_text())["status"] == "failed"
