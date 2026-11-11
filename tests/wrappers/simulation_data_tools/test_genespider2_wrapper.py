"""GeneSPIDER2 request and native-output regressions without MATLAB execution."""

from __future__ import annotations

import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

ROOT = Path(__file__).resolve().parents[3]


class Genespider2WrapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = (
            ROOT
            / "wrappers/simulation_data_tools/simulators/genespider2/run_simulator.py"
        )
        spec = importlib.util.spec_from_file_location("genespider2_wrapper_test", path)
        cls.wrapper = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.wrapper
        spec.loader.exec_module(cls.wrapper)

    def params(self, **time_series):
        return self.wrapper.normalize_params(
            {
                "num_genes": 3,
                "average_degree": 1,
                "time_series": {"time_points": 3, **time_series},
            }
        )

    def request(self, **time_series):
        return {
            "simulator_id": "genespider2",
            "data_axes": {
                "measurement": "rna_expression",
                "resolution": "bulk",
                "column_kind": "timepoints",
                "experimental_design": "time_series",
            },
            "truth_requirements": {"contexts": ["global"]},
            "seed": 17,
            "effective_extras": ["tf_list", "column_descriptors", "interventions"],
            "native_outputs": ["perturbation_vector", "time_grid"],
            "params": self.params(**time_series),
            "runtime_resources": {"threads": 1},
        }

    @staticmethod
    def write_time_grid(path, times, columns=None, fields=("column", "timepoint")):
        if columns is None:
            columns = [f"timepoint_{index:03d}" for index in range(len(times))]
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.writer(handle, delimiter="\t")
            writer.writerow(fields)
            writer.writerows(
                (column, format(value, ".17g")) for column, value in zip(columns, times)
            )
        return columns

    def test_automatic_gene_selection_is_default_and_explicit_indices_are_bounded(self):
        self.assertEqual(self.params()["time_series"]["perturbed_gene_index"], 0)
        self.assertEqual(
            self.params(perturbed_gene_index=3)["time_series"]["perturbed_gene_index"],
            3,
        )
        for invalid in (-1, 4, True, 1.5):
            with self.subTest(index=invalid), self.assertRaises(ValueError):
                self.params(perturbed_gene_index=invalid)

    def test_zero_strength_is_rejected_only_when_a_time_course_is_requested(self):
        request = self.request(perturbation_strength=0)
        params = request["params"]
        extras = set(request["effective_extras"])
        with self.assertRaisesRegex(
            ValueError, "perturbation_strength must be nonzero"
        ):
            self.wrapper.validate_request(request, params, extras)
        request["data_axes"].update(
            column_kind="perturbations", experimental_design="perturbational"
        )
        self.assertEqual(
            self.wrapper.validate_request(request, params, extras),
            "bulk_perturbational",
        )

    def test_native_time_coordinates_survive_both_reading_and_metadata_writing(self):
        interval = 1.2345678901234567
        times = [index * interval for index in range(4)]
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            columns = self.write_time_grid(root / "time_grid.tsv", times)
            actual = self.wrapper.read_native_time_grid(root / "time_grid.tsv", columns)
            self.assertEqual(actual, times)
            metadata = [
                self.wrapper.ColumnMeta(
                    column=column,
                    condition="knockdown_G002",
                    perturbation="knockdown",
                    target="G002",
                    dose=1,
                    timepoint=timepoint,
                    replicate="r1",
                    control=index == 0,
                )
                for index, (column, timepoint) in enumerate(zip(columns, actual))
            ]
            path = root / "column_descriptors.tsv"
            self.wrapper.write_column_descriptors(
                path, metadata, mode="bulk_time_series"
            )
            with path.open(encoding="utf-8", newline="") as handle:
                rows = list(csv.DictReader(handle, delimiter="\t"))
            self.assertEqual([float(row["timepoint"]) for row in rows], times)
            self.assertEqual({row["time_unit"] for row in rows}, {"model_time"})

    def test_invalid_or_misaligned_native_time_grids_are_rejected(self):
        columns = [f"timepoint_{index:03d}" for index in range(3)]
        cases = [
            ([0, 1, 2], columns, ("timepoint", "column")),
            ([0, 1, 2], columns[::-1], ("column", "timepoint")),
            ([0, 1, 2], [columns[0]] * 3, ("column", "timepoint")),
            ([0, 1], columns[:2], ("column", "timepoint")),
            ([1, 2, 3], columns, ("column", "timepoint")),
            ([0, 0, 0], columns, ("column", "timepoint")),
            ([0, -1, -2], columns, ("column", "timepoint")),
            ([0, 1, 3], columns, ("column", "timepoint")),
            ([0, 1, float("nan")], columns, ("column", "timepoint")),
            ([0, 1, float("inf")], columns, ("column", "timepoint")),
        ]
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "time_grid.tsv"
            for times, native_columns, fields in cases:
                with self.subTest(times=times, columns=native_columns, fields=fields):
                    self.write_time_grid(path, times, native_columns, fields)
                    with self.assertRaises(ValueError):
                        self.wrapper.read_native_time_grid(path, columns)
            self.write_time_grid(path, [0])
            with self.assertRaisesRegex(ValueError, "strictly increasing"):
                self.wrapper.read_native_time_grid(path, ["timepoint_000"])

    def test_resolves_the_actual_native_gene_for_automatic_selection(self):
        matrix = np.array([[0, 1, 2, 3], [0, 0, 0, 0], [5, 5, 5, 5]], dtype=float)
        vector = np.array([[0], [-1], [0]], dtype=float)
        self.assertEqual(
            self.wrapper.validate_time_series_output(matrix, self.params(), vector), 2
        )

    def test_one_genuinely_varying_gene_is_valid_with_other_genes_constant(self):
        # Isolated genes do not invalidate a trajectory with actual dynamics.
        # No artificial minimum fraction of varying genes is imposed.
        vector = np.array([[0], [0], [-1]], dtype=float)
        for scale in (1e-250, 1.0, 1e250):
            with self.subTest(scale=scale):
                matrix = np.array(
                    [[0, 0, 0, 0], [5, 5, 5, 5], [0, 1, 2, 3]], dtype=float
                )
                matrix[2] *= scale
                self.assertEqual(
                    self.wrapper.validate_time_series_output(
                        matrix, self.params(), vector
                    ),
                    3,
                )

    def test_constant_nonfinite_and_wrong_size_trajectories_are_rejected(self):
        vector = np.array([[0], [-1], [0]], dtype=float)
        near_constant = np.ones((3, 4))
        near_constant[:, 1::2] = np.nextafter(1.0, np.inf)
        cases = [
            np.zeros((3, 4)),
            np.ones((3, 4)),
            near_constant,
            np.full((3, 4), np.nan),
            np.full((3, 4), np.inf),
            np.arange(9, dtype=float).reshape(3, 3),
            np.arange(8, dtype=float).reshape(2, 4),
        ]
        for matrix in cases:
            with self.subTest(matrix=matrix), self.assertRaises(ValueError):
                self.wrapper.validate_time_series_output(matrix, self.params(), vector)

    def test_native_perturbation_must_identify_exactly_one_gene_and_requested_strength(
        self,
    ):
        matrix = np.tile(np.arange(4, dtype=float), (3, 1))
        cases = [
            np.zeros((3, 1)),
            np.array([[-1], [-1], [0]], dtype=float),
            np.array([0, -1, 0], dtype=float),
            np.array([[0], [-1]], dtype=float),
            np.array([[0], [1], [0]], dtype=float),
            np.array([[0], [-2], [0]], dtype=float),
            np.array([[0], [np.nan], [0]], dtype=float),
        ]
        for vector in cases:
            with self.subTest(vector=vector), self.assertRaises(ValueError):
                self.wrapper.validate_time_series_output(matrix, self.params(), vector)
        with self.assertRaisesRegex(ValueError, "explicitly requested gene"):
            self.wrapper.validate_time_series_output(
                matrix,
                self.params(perturbed_gene_index=3),
                np.array([[0], [-1], [0]], dtype=float),
            )
        self.assertEqual(
            self.wrapper.validate_time_series_output(
                matrix,
                self.params(perturbed_gene_index=2, perturbation_strength=2.25),
                np.array([[0], [2.25], [0]], dtype=float),
            ),
            2,
        )

    def test_time_course_request_passes_selection_to_matlab_without_inventing_a_vector(
        self,
    ):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            for index in (0, 2):
                request = self.request(
                    perturbed_gene_index=index, perturbation_strength=2.25
                )
                payload = self.wrapper.build_matlab_request(
                    mode="bulk_time_series",
                    request=request,
                    params=request["params"],
                    raw_dir=root,
                    genes=["G001", "G002", "G003"],
                    input_gene_ids=None,
                )
                self.assertEqual(payload["perturbed_gene_index"], index)
                self.assertEqual(payload["perturbation_strength"], 2.25)
                self.assertFalse(any("path" in key for key in payload))
                self.assertEqual(list(root.iterdir()), [])

    def native_backend(self, *, matrix=None, times=None, vector=None):
        def run(request_path, output_dir, raw_dir):
            payload = json.loads(request_path.read_text(encoding="utf-8"))
            expression = (
                np.tile(np.arange(4, dtype=float), (3, 1)) if matrix is None else matrix
            )
            network = -np.eye(3)
            network[1, 2] = 0.5
            native_vector = np.zeros((3, 1)) if vector is None else vector
            if vector is None:
                index = payload["perturbed_gene_index"] or 3
                native_vector[index - 1, 0] = payload["perturbation_strength"]
            for name, values in (
                ("expression_matrix.tsv", expression),
                ("network_matrix.tsv", network),
                ("time_series_perturbation_vector.tsv", native_vector),
            ):
                np.savetxt(output_dir / name, values, delimiter="\t", fmt="%.17g")
            self.write_time_grid(
                output_dir / "time_grid.tsv", [0, 1, 2, 3] if times is None else times
            )
            return "recorded-native-output"

        return run

    def run_with_native(self, root, request, **native):
        request_path = root / "request.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        output = root / "output"
        with patch.object(
            self.wrapper, "run_backend", side_effect=self.native_backend(**native)
        ):
            code = self.wrapper.main(
                ["--request", str(request_path), "--output-dir", str(output)]
            )
        return code, output

    def test_packaging_uses_native_auto_selected_gene_times_and_intervention_sign(self):
        interval = 1.2345678901234567
        times = [index * interval for index in range(4)]
        for strength, intervention, sign in (
            (-1.25, "knockdown", "-1"),
            (2.25, "overexpression", "1"),
        ):
            with (
                self.subTest(strength=strength),
                tempfile.TemporaryDirectory() as temporary,
            ):
                code, output = self.run_with_native(
                    Path(temporary),
                    self.request(perturbation_strength=strength),
                    times=times,
                )
                self.assertEqual(code, 0)
                with (output / "extras/column_descriptors.tsv").open(
                    encoding="utf-8", newline=""
                ) as handle:
                    descriptors = list(csv.DictReader(handle, delimiter="\t"))
                self.assertEqual({row["target"] for row in descriptors}, {"G003"})
                self.assertEqual(
                    {row["perturbation"] for row in descriptors}, {intervention}
                )
                self.assertEqual(
                    {row["condition"] for row in descriptors}, {f"{intervention}_G003"}
                )
                self.assertEqual(
                    [float(row["timepoint"]) for row in descriptors], times
                )
                self.assertEqual(
                    [row["control"] for row in descriptors],
                    ["true", "false", "false", "false"],
                )
                with (output / "extras/interventions.tsv").open(
                    encoding="utf-8", newline=""
                ) as handle:
                    interventions = list(csv.DictReader(handle, delimiter="\t"))
                self.assertEqual(len(interventions), 1)
                self.assertEqual(interventions[0]["target"], "G003")
                self.assertEqual(interventions[0]["effect"], intervention)
                self.assertEqual(interventions[0]["sign"], sign)
                self.assertEqual(float(interventions[0]["dose"]), abs(strength))
                manifest = json.loads(
                    (output / "simulator-output-manifest.json").read_text()
                )
                self.assertEqual(manifest["expression"]["columns"], 4)
                self.assertEqual(manifest["expression"]["column_kind"], "timepoints")
                self.assertEqual(
                    self.wrapper.read_native_time_grid(
                        output / "native/time_grid.tsv",
                        [row["column"] for row in descriptors],
                    ),
                    times,
                )
                np.testing.assert_array_equal(
                    self.wrapper.read_matrix(output / "native/perturbation_vector.tsv"),
                    [[0], [0], [strength]],
                )
                progress = json.loads((output / "progress.json").read_text())
                self.assertEqual(progress["status"], "completed")

    def test_invalid_native_outputs_fail_before_expression_or_manifest_is_published(
        self,
    ):
        cases = [
            ({"matrix": np.zeros((3, 4))}, {}, "degenerate time course"),
            ({"times": [0, 1, 3, 4]}, {}, "Native time grid"),
            (
                {"vector": np.array([[0], [-1], [0]], dtype=float)},
                {"perturbed_gene_index": 3},
                "explicitly requested gene",
            ),
            (
                {"vector": np.array([[0], [-2], [0]], dtype=float)},
                {},
                "strength does not match",
            ),
        ]
        for native, params, expected in cases:
            with (
                self.subTest(native=native, params=params),
                tempfile.TemporaryDirectory() as temporary,
            ):
                code, output = self.run_with_native(
                    Path(temporary), self.request(**params), **native
                )
                self.assertEqual(code, 1)
                progress = json.loads((output / "progress.json").read_text())
                self.assertEqual(progress["status"], "failed")
                self.assertIn(expected, progress["message"])
                self.assertFalse((output / "expression.tsv").exists())
                self.assertFalse((output / "simulator-output-manifest.json").exists())
                self.assertIn(
                    expected, (output / "provenance/raw/wrapper_error.log").read_text()
                )


if __name__ == "__main__":
    unittest.main()
