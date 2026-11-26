"""GeneSPIDER2 request and native-output regressions without MATLAB execution."""

from __future__ import annotations

import copy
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
GRID_FIELDS = ("column", "timepoint", "condition", "replicate", "series_id", "step")
GENES = ["G001", "G002", "G003"]
NETWORK = np.array([[-1, 0, 0], [0, -1, 0.5], [0, 0, -1]], dtype=float)
NATIVE_TRAJECTORY = np.array(
    [[0, 0, 0, 0], [0, 0, -0.005, -0.014], [0, -0.1, -0.19, -0.271]], dtype=float
)


class Genespider2WrapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = ROOT / "wrappers/simulation_data_tools/simulators/genespider2/run_simulator.py"
        spec = importlib.util.spec_from_file_location("genespider2_wrapper_test", path)
        cls.wrapper = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.wrapper
        spec.loader.exec_module(cls.wrapper)

    def params(self, **time_series):
        return self.wrapper.normalize_params(
            {"num_genes": 3, "average_degree": 1,
             "time_series": {"time_points": 3, **time_series}}
        )

    def request(self, **time_series):
        return {
            "simulator_id": "genespider2",
            "data_axes": {"measurement": "rna_expression", "resolution": "bulk",
                          "column_kind": "timepoints", "experimental_design": "time_series"},
            "truth_requirements": {"contexts": ["global"]},
            "seed": 17,
            "effective_extras": ["tf_list", "column_descriptors", "interventions"],
            "native_outputs": ["perturbation_vectors", "time_grid"],
            "params": self.params(**time_series),
            "runtime_resources": {"threads": 1},
        }

    @staticmethod
    def grid_rows(params, timestep=0.1):
        temporal = params["time_series"]
        steps = temporal["observation_steps"] or list(range(temporal["time_points"] + 1))
        rows = []
        for condition in range(1, (len(temporal["input_vectors"]) or 1) + 1):
            for replicate in range(1, temporal["replicates_per_condition"] + 1):
                for step in steps:
                    rows.append({
                        "column": f"c{condition:03d}_r{replicate:03d}_t{step:03d}",
                        "timepoint": format(step * timestep, ".17g"),
                        "condition": f"condition_c{condition:03d}",
                        "replicate": f"r{replicate:03d}",
                        "series_id": f"c{condition:03d}_r{replicate:03d}",
                        "step": str(step),
                    })
        return rows

    @staticmethod
    def write_table(path, rows, fields=GRID_FIELDS):
        with path.open("w", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, delimiter="\t", extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    @staticmethod
    def read_table(path):
        with path.open(encoding="utf-8", newline="") as handle:
            return list(csv.DictReader(handle, delimiter="\t"))

    def test_temporal_defaults_and_array_overrides_are_independent(self):
        defaults = self.params()["time_series"]
        self.assertEqual(defaults["perturbed_gene_index"], 0)
        self.assertEqual(defaults["replicates_per_condition"], 1)
        for key in ("input_vectors", "input_noise_by_gene", "observation_steps"):
            self.assertEqual(defaults[key], [])
        params = self.params(
            input_vectors=[[0, 0, 0], [-1, 2, 0]],
            input_noise_by_gene=[0.1, 0, 0.3],
            observation_steps=[1, 3], replicates_per_condition=2,
        )
        temporal = params["time_series"]
        self.assertEqual(temporal["input_vectors"], [[0, 0, 0], [-1, 2, 0]])
        self.assertEqual(temporal["input_noise_by_gene"], [0.1, 0, 0.3])
        self.assertEqual(self.wrapper.observed_steps(params), [1, 3])
        temporal["input_vectors"][1][0] = 99
        self.assertEqual(self.params()["time_series"]["input_vectors"], [])

    def test_invalid_temporal_parameters_are_rejected(self):
        cases = [
            {"perturbed_gene_index": value} for value in (-1, 4, True, 1.5)
        ] + [
            {"replicates_per_condition": value} for value in (0, -1, True, 1.5)
        ] + [
            {"input_vectors": value} for value in (None, {}, [1, 2, 3], [[1, 2]], [[1, 2, np.nan]])
        ] + [
            {"input_noise_by_gene": value} for value in (None, [0, 1], [0, -1, 0], [0, np.inf, 0])
        ] + [
            {"observation_steps": value} for value in (None, [1], [0, 0], [2, 1], [-1, 2], [0, 4], [0, 1.5], [False, 2])
        ] + [
            {"input_noise_std": 0.1, "input_noise_by_gene": [0.1, 0, 0]},
            {"input_vectors": [[0, 0, -1]], "perturbed_gene_index": 3},
            {"input_vectors": [[0, 0, -1]], "perturbation_strength": 2},
        ]
        for temporal in cases:
            with self.subTest(temporal=temporal), self.assertRaises(ValueError):
                self.params(**temporal)

    def test_native_scalefree_seed_bounds_use_matlab_rounding(self):
        for degree in (1, 1.49):
            params = self.wrapper.normalize_params(
                {"network_source": "scalefree", "num_genes": 3, "average_degree": degree}
            )
            self.assertEqual(params["average_degree"], degree)
        for degree in (0.9, 1.5, 2):
            with self.subTest(degree=degree), self.assertRaises(ValueError):
                self.wrapper.normalize_params(
                    {"network_source": "scalefree", "num_genes": 3, "average_degree": degree}
                )

    def test_zero_input_requires_noise_and_cannot_claim_interventions(self):
        request = self.request(input_vectors=[[0, 0, 0]])
        with self.assertRaisesRegex(ValueError, "nonzero input vector or input noise"):
            self.wrapper.validate_request(request, request["params"], set(request["effective_extras"]))
        request = self.request(input_vectors=[[0, 0, 0]], input_noise_by_gene=[0, 0.1, 0])
        with self.assertRaisesRegex(ValueError, "interventions cannot be requested"):
            self.wrapper.validate_request(request, request["params"], set(request["effective_extras"]))
        request["effective_extras"].remove("interventions")
        self.assertEqual(
            self.wrapper.validate_request(request, request["params"], set(request["effective_extras"])),
            "bulk_time_series",
        )
        request = self.request(input_vectors=[[0, 0, 0], [0, 0, -1]])
        self.assertEqual(
            self.wrapper.validate_request(request, request["params"], set(request["effective_extras"])),
            "bulk_time_series",
        )

    def test_input_network_preserves_explicit_diagonals_and_isolated_genes(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.tsv"
            path.write_text("target\tregulator\teffect\nB\tA\t0.25\nA\tA\t-2.5\nC\tC\t0\nD\tA\t0\n")
            genes, matrix = self.wrapper.load_input_network(path)
            self.assertEqual(genes, ["A", "B", "C", "D"])
            np.testing.assert_array_equal(np.diag(matrix), [-2.5, -1, 0, -1])
            self.assertEqual(matrix[1, 0], 0.25)
            edges = self.wrapper.truth_edges(matrix, genes)
            self.assertEqual([(edge.source, edge.target) for edge in edges], [("A", "B")])

    def test_duplicate_and_nonfinite_network_coefficients_are_rejected(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.tsv"
            for extra in ("B\tA\t0.5\n", "C\tC\tnan\n"):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    path.write_text("target\tregulator\teffect\nB\tA\t0.25\n" + extra)
                    self.wrapper.load_input_network(path)

    def test_session_requires_the_current_compiled_adapter_contract(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "matlab_session_info.txt"
            for content in ("", "native_api_version=1\n", "matlab_version=R2026a\n"):
                with self.subTest(content=content), self.assertRaisesRegex(ValueError, "compiled adapter"):
                    path.write_text(content)
                    self.wrapper.read_native_session(path)
            path.write_text("native_api_version=2\ntime_step=0.1\n")
            self.assertEqual(self.wrapper.read_native_session(path)["time_step"], "0.1")

    def test_sparse_native_steps_and_multiple_trajectories_preserve_coordinates(self):
        params = self.params(input_vectors=[[0, 0, 0], [0, 0, -1]],
                             replicates_per_condition=2, observation_steps=[1, 3])
        interval = 1.2345678901234567
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "time_grid.tsv"
            self.write_table(path, self.grid_rows(params, interval))
            rows = self.wrapper.read_native_time_grid(path, params, interval)
        self.assertEqual(len(rows), 8)
        self.assertEqual([row["timepoint"] for row in rows], [interval, 3 * interval] * 4)
        self.assertEqual({row["series_id"] for row in rows},
                         {"c001_r001", "c001_r002", "c002_r001", "c002_r002"})
        self.assertEqual(len({row["column"] for row in rows}), 8)

    def test_malformed_or_misaligned_native_grids_are_rejected(self):
        params = self.params()
        valid = self.grid_rows(params)
        cases = [(valid[:-1], GRID_FIELDS), (valid[::-1], GRID_FIELDS),
                 (valid, GRID_FIELDS[::-1]), (valid, ("column", "timepoint"))]
        for field, value in (("column", "incorrect"), ("condition", "condition_c002"),
                             ("replicate", "r002"), ("series_id", "c002_r001"),
                             ("step", "2"), ("timepoint", "0.3"),
                             ("timepoint", "nan"), ("timepoint", "inf"), ("timepoint", "-1")):
            rows = copy.deepcopy(valid)
            rows[1][field] = value
            cases.append((rows, GRID_FIELDS))
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "time_grid.tsv"
            for rows, fields in cases:
                with self.subTest(rows=rows, fields=fields), self.assertRaises(ValueError):
                    self.write_table(path, rows, fields)
                    self.wrapper.read_native_time_grid(path, params, 0.1)
            self.write_table(path, valid)
            for timestep in (0, -0.1, np.nan, np.inf):
                with self.subTest(timestep=timestep), self.assertRaises(ValueError):
                    self.wrapper.read_native_time_grid(path, params, timestep)

    def test_output_validation_allows_controls_but_requires_within_trajectory_signal(self):
        params = self.params(input_vectors=[[0, 0, 0], [0, 0, -1]], replicates_per_condition=2)
        vectors = np.asarray(params["time_series"]["input_vectors"]).T
        matrix = np.concatenate([np.zeros((3, 4)), np.zeros((3, 4)),
                                 NATIVE_TRAJECTORY, NATIVE_TRAJECTORY], axis=1)
        self.wrapper.validate_time_series_output(matrix, params, vectors, NETWORK)
        # Different constant values between conditions are not temporal signal.
        constant_conditions = np.concatenate([np.zeros((3, 8)), np.ones((3, 8))], axis=1)
        with self.assertRaisesRegex(ValueError, "only constant"):
            self.wrapper.validate_time_series_output(constant_conditions, params, vectors, NETWORK)

    def test_one_responsive_gene_is_valid_at_small_and_large_scales(self):
        vectors = np.array([[0], [0], [-1]], dtype=float)
        for scale in (1e-250, 1.0, 1e250):
            matrix = np.zeros((3, 4))
            matrix[2] = np.arange(4) * scale
            with self.subTest(scale=scale):
                self.wrapper.validate_time_series_output(matrix, self.params(), vectors, NETWORK)

    def test_nonfinite_degenerate_wrong_shape_and_mismatched_vectors_are_rejected(self):
        vector = np.array([[0], [0], [-1]], dtype=float)
        near_constant = np.ones((3, 4))
        near_constant[:, 1::2] = np.nextafter(1.0, np.inf)
        for matrix in (np.zeros((3, 4)), near_constant, np.full((3, 4), np.nan),
                       np.full((3, 4), np.inf), np.zeros((2, 4)), np.zeros((3, 3))):
            with self.subTest(matrix=matrix), self.assertRaises(ValueError):
                self.wrapper.validate_time_series_output(matrix, self.params(), vector, NETWORK)
        for wrong in (np.zeros((3, 1)), np.array([[0], [-1], [0]]),
                      np.array([[0], [0], [-2]]), np.array([[0], [0], [np.nan]]),
                      np.zeros((3, 2)), vector[:, 0]):
            with self.subTest(vector=wrong), self.assertRaises(ValueError):
                self.wrapper.validate_time_series_output(NATIVE_TRAJECTORY, self.params(), wrong, NETWORK)
        with self.assertRaisesRegex(ValueError, "requested perturbations"):
            self.wrapper.validate_time_series_output(
                NATIVE_TRAJECTORY, self.params(perturbed_gene_index=2), vector, NETWORK
            )
        with self.assertRaisesRegex(ValueError, "outgoing regulatory edge"):
            self.wrapper.validate_time_series_output(NATIVE_TRAJECTORY, self.params(), vector, -np.eye(3))

    def test_explicit_multiple_input_vectors_are_verified_against_native_output(self):
        params = self.params(input_vectors=[[0, 0, 0], [-1, 2, 0]], observation_steps=[1, 3])
        vectors = np.array([[0, -1], [0, 2], [0, 0]], dtype=float)
        matrix = np.array([[0, 0, -0.1, -0.271], [0, 0, 0.2, 0.542], [0, 0, 0, 0]])
        self.wrapper.validate_time_series_output(matrix, params, vectors, NETWORK)
        with self.assertRaisesRegex(ValueError, "requested perturbations"):
            self.wrapper.validate_time_series_output(matrix, params, vectors[:, ::-1], NETWORK)

    def test_metadata_and_interventions_keep_conditions_and_gene_targets_separate(self):
        params = self.params(input_vectors=[[0, 0, 0], [-1, 2, 0]],
                             replicates_per_condition=2, observation_steps=[1, 3])
        vectors = np.array([[0, -1], [0, 2], [0, 0]], dtype=float)
        rows = self.grid_rows(params)
        for row in rows:
            row["timepoint"] = float(row["timepoint"])
        metadata = self.wrapper.temporal_column_metadata(rows, vectors, GENES)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            self.wrapper.write_column_descriptors(root / "columns.tsv", metadata, mode="bulk_time_series")
            descriptors = self.read_table(root / "columns.tsv")
            self.wrapper.write_temporal_interventions(root / "interventions.tsv", vectors, GENES)
            interventions = self.read_table(root / "interventions.tsv")
        self.assertEqual({row["target"] for row in descriptors}, {""})
        self.assertEqual({row["dose"] for row in descriptors}, {""})
        self.assertEqual({row["perturbation"] for row in descriptors[:4]}, {"control"})
        self.assertEqual({row["control"] for row in descriptors[:4]}, {"true"})
        self.assertEqual({row["perturbation"] for row in descriptors[4:]}, {"combined"})
        self.assertEqual({row["control"] for row in descriptors[4:]}, {"false"})
        self.assertEqual({row["time_unit"] for row in descriptors}, {"model_time"})
        self.assertEqual({row["sampling_design"] for row in descriptors}, {"longitudinal"})
        self.assertEqual(len({row["observation_id"] for row in descriptors}), 8)
        self.assertEqual(len({row["series_id"] for row in descriptors}), 4)
        self.assertEqual(len(interventions), 2)
        self.assertEqual({row["condition"] for row in interventions}, {"condition_c002"})
        self.assertEqual({row["target"] for row in interventions}, {"G001", "G002"})
        self.assertEqual([row["sign"] for row in interventions], ["-1", "1"])
        self.assertEqual(len({row["intervention"] for row in interventions}), 2)

    def test_matlab_request_transmits_expanded_arrays_without_synthetic_files(self):
        request = self.request(input_vectors=[[0, 0, 0], [-1, 2, 0]],
                               input_noise_by_gene=[0.1, 0, 0.2],
                               replicates_per_condition=2, observation_steps=[1, 3])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            payload = self.wrapper.build_matlab_request(
                mode="bulk_time_series", request=request, params=request["params"],
                raw_dir=root, genes=GENES, input_gene_ids=None,
            )
            for key in ("input_vectors", "input_noise_by_gene", "replicates_per_condition", "observation_steps"):
                self.assertEqual(payload[key], request["params"]["time_series"][key])
            self.assertFalse(any("path" in key for key in payload))
            self.assertEqual(list(root.iterdir()), [])

    def native_backend(self, *, matrix=None, vector=None, grid_mutator=None, session_version="2"):
        def run(request_path, output_dir, raw_dir):
            payload = json.loads(request_path.read_text(encoding="utf-8"))
            temporal = {key: payload[key] for key in self.wrapper.DEFAULT_PARAMS["time_series"]}
            params = self.params(**temporal)
            native_vectors = np.zeros((3, 1))
            native_vectors[(payload["perturbed_gene_index"] or 3) - 1] = payload["perturbation_strength"]
            if payload["input_vectors"]:
                native_vectors = np.asarray(payload["input_vectors"], dtype=float).T
            if vector is not None:
                native_vectors = vector
            expression = NATIVE_TRAJECTORY if matrix is None else matrix
            for name, values in (("expression_matrix.tsv", expression),
                                 ("network_matrix.tsv", NETWORK),
                                 ("time_series_perturbation_vectors.tsv", native_vectors)):
                np.savetxt(output_dir / name, values, delimiter="\t", fmt="%.17g")
            rows = self.grid_rows(params)
            if grid_mutator:
                grid_mutator(rows)
            self.write_table(output_dir / "time_grid.tsv", rows)
            (output_dir / "matlab_session_info.txt").write_text(
                f"native_api_version={session_version}\ntime_step=0.1\ntime_series_function=datastruct.simts\n"
            )
            return "recorded-native-output"
        return run

    def run_with_native(self, root, request, **native):
        request_path = root / "request.json"
        request_path.write_text(json.dumps(request), encoding="utf-8")
        output = root / "output"
        with patch.object(self.wrapper, "run_backend", side_effect=self.native_backend(**native)):
            code = self.wrapper.main(["--request", str(request_path), "--output-dir", str(output)])
        return code, output

    def test_packaging_keeps_native_values_single_target_metadata_and_plural_vectors(self):
        for strength, perturbation, sign in ((-1.25, "knockdown", "-1"), (2.25, "overexpression", "1")):
            with self.subTest(strength=strength), tempfile.TemporaryDirectory() as temporary:
                code, output = self.run_with_native(
                    Path(temporary), self.request(perturbation_strength=strength),
                    matrix=NATIVE_TRAJECTORY * -strength,
                )
                self.assertEqual(code, 0)
                descriptors = self.read_table(output / "extras/column_descriptors.tsv")
                self.assertEqual({row["target"] for row in descriptors}, {"G003"})
                self.assertEqual({row["perturbation"] for row in descriptors}, {perturbation})
                self.assertEqual({row["condition"] for row in descriptors}, {"condition_c001"})
                self.assertEqual([row["control"] for row in descriptors], ["true", "false", "false", "false"])
                self.assertEqual([float(row["timepoint"]) for row in descriptors], [step * 0.1 for step in range(4)])
                interventions = self.read_table(output / "extras/interventions.tsv")
                self.assertEqual(len(interventions), 1)
                self.assertEqual(interventions[0]["target"], "G003")
                self.assertEqual(interventions[0]["effect"], perturbation)
                self.assertEqual(interventions[0]["sign"], sign)
                self.assertEqual(float(interventions[0]["dose"]), abs(strength))
                manifest = json.loads((output / "simulator-output-manifest.json").read_text())
                self.assertEqual(manifest["expression"]["columns"], 4)
                self.assertEqual(manifest["expression"]["column_kind"], "timepoints")
                np.testing.assert_array_equal(self.wrapper.read_matrix(output / "native/perturbation_vectors.tsv"),
                                              [[0], [0], [strength]])
                self.assertEqual(json.loads((output / "progress.json").read_text())["status"], "completed")

    def test_packaging_multiple_conditions_replicates_and_sparse_steps(self):
        request = self.request(input_vectors=[[0, 0, 0], [-1, 2, 0]],
                               replicates_per_condition=2, observation_steps=[1, 3])
        response = np.array([[-0.1, -0.271], [0.2, 0.542], [0, 0]])
        matrix = np.concatenate([np.zeros((3, 4)), response, response], axis=1)
        with tempfile.TemporaryDirectory() as temporary:
            code, output = self.run_with_native(Path(temporary), request, matrix=matrix)
            self.assertEqual(code, 0)
            descriptors = self.read_table(output / "extras/column_descriptors.tsv")
            self.assertEqual(len(descriptors), 8)
            self.assertEqual(len({row["series_id"] for row in descriptors}), 4)
            self.assertEqual([float(row["timepoint"]) for row in descriptors], [0.1, 3 * 0.1] * 4)
            self.assertEqual(len(self.read_table(output / "extras/interventions.tsv")), 2)
            expression = self.read_table(output / "expression.tsv")
            self.assertEqual(len(expression), 3)
            manifest = json.loads((output / "simulator-output-manifest.json").read_text())
            self.assertEqual(manifest["expression"]["columns"], 8)

    def test_invalid_native_outputs_fail_before_public_expression_or_manifest(self):
        cases = [
            ({"matrix": np.zeros((3, 4))}, "only constant"),
            ({"matrix": np.full((3, 4), np.nan)}, "finite genes-by-observations"),
            ({"vector": np.array([[0], [-1], [0]])}, "requested perturbations"),
            ({"grid_mutator": lambda rows: rows[1].update(timepoint="0.2")}, "original simts time step"),
            ({"session_version": "1"}, "compiled adapter"),
        ]
        for native, expected in cases:
            with self.subTest(native=native), tempfile.TemporaryDirectory() as temporary:
                code, output = self.run_with_native(Path(temporary), self.request(), **native)
                self.assertEqual(code, 1)
                progress = json.loads((output / "progress.json").read_text())
                self.assertEqual(progress["status"], "failed")
                self.assertIn(expected, progress["message"])
                self.assertFalse((output / "expression.tsv").exists())
                self.assertFalse((output / "simulator-output-manifest.json").exists())
                self.assertIn(expected, (output / "provenance/raw/wrapper_error.log").read_text())


if __name__ == "__main__":
    unittest.main()
