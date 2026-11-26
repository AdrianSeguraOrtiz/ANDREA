"""GeneSNAKE wrapper contract regressions without replacing the native solver."""

from __future__ import annotations

import copy
import csv
import importlib.util
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pandas as pd

from andrea.core.commands.generate_data.output_validation import (
    validate_simulator_output_package,
)

ROOT = Path(__file__).resolve().parents[3]


class GeneSnakeWrapperTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = (
            ROOT
            / "wrappers/simulation_data_tools/simulators/genesnake/run_simulator.py"
        )
        spec = importlib.util.spec_from_file_location("genesnake_wrapper_test", path)
        cls.wrapper = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = cls.wrapper
        spec.loader.exec_module(cls.wrapper)

    def test_nested_overrides_do_not_modify_other_requests(self):
        supplied = {
            "perturbation": {"targets": [["A", "B"]]},
            "model_parameters": {"alphas": {"mina": 0.7}},
        }
        original = copy.deepcopy(self.wrapper.DEFAULT_PARAMS)
        params = self.wrapper.normalize_params(supplied)
        self.assertEqual(
            params["model_parameters"]["alphas"], {"mina": 0.7, "maxa": 1.0}
        )
        params["network"]["fflatt"]["edge_bias"] = 0
        self.assertEqual(self.wrapper.DEFAULT_PARAMS, original)
        self.assertEqual(
            self.wrapper.normalize_params({})["network"], original["network"]
        )

    def test_runtime_controls_and_unknown_parameter_names_are_rejected(self):
        for supplied in (
            {"threads": 8},
            {"n_jobs": 8},
            {"network": {"fflatt": {"n_cores_to_use": 8}}},
            {"perturbation": {"replica": 3}},
        ):
            with (
                self.subTest(supplied=supplied),
                self.assertRaisesRegex(ValueError, "Unknown"),
            ):
                self.wrapper.normalize_params(supplied)

    def test_impossible_network_sizes_are_rejected_before_native_sampling(self):
        cases = [
            {"network_source": "dag", "num_genes": 5, "average_degree": 2.1},
            {"network_source": "random", "num_genes": 4, "average_degree": 2},
            {"network_source": "random", "num_genes": 4, "average_degree": 0.1},
            {"network_source": "scalefree", "num_genes": 5, "average_degree": 0.5},
            {"network_source": "scalefree", "num_genes": 5, "average_degree": 6},
        ]
        for supplied in cases:
            with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                self.wrapper.normalize_params(supplied)
        self.wrapper.normalize_params(
            {"network_source": "dag", "num_genes": 5, "average_degree": 2}
        )

    def test_zero_effect_combinatorial_design_cannot_enter_native_filling_loop(self):
        for scheme in ("multi", "random"):
            for effect, noise in ((0, 0), (0, 0.004), ([0, 0.004], 0.004)):
                supplied = {
                    "perturbation": {"scheme": scheme, "effect": effect, "noise": noise}
                }
                with (
                    self.subTest(scheme=scheme, effect=effect),
                    self.assertRaisesRegex(ValueError, "always zero"),
                ):
                    self.wrapper.normalize_params(supplied)
            self.wrapper.normalize_params(
                {"perturbation": {"scheme": scheme, "effect": 0.2, "noise": 0.1}}
            )

    def test_excluded_native_all_design_is_not_silently_substituted(self):
        with self.assertRaisesRegex(ValueError, "native all is excluded"):
            self.wrapper.normalize_params({"perturbation": {"scheme": "all"}})

    def test_invalid_ode_generator_ranges_fail_before_simulation(self):
        cases = [
            {"start_rna": {"low_exp": 10, "high_exp": 10}},
            {"start_prot": {"low_exp": 10, "high_exp": 5}},
            {"hill_coef": {"Emin": 2, "Emax": 2}},
            {"hill_coef": {"Emin": 1, "Emax": 3}},
            {"hill_coef": {"Emin": 2.1, "Emax": 4}},
            {"lambda_RNA": {"Emin": -0.1}},
            {"lambda_prot": {"Emax": float("nan")}},
            {"dis_const": {"Emin": 0}},
            {"max_rna_exp": {"Emin": -0.1}},
            {"combinations": {"comb_prob": 1.1}},
        ]
        for supplied in cases:
            with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                self.wrapper.normalize_params({"model_parameters": supplied})

    def test_nonfinite_parameters_and_boolean_counts_are_rejected(self):
        cases = [
            {"num_genes": True},
            {"time_points": 1},
            {"time_points": 3.5},
            {"snr": 0},
            {"snr": float("inf")},
            {"perturbation": {"replicates": False}},
            {"perturbation": {"effect": [0.5, 0.5]}},
            {"perturbation": {"effect": -0.1}},
            {"perturbation": {"effect": [0, float("nan")]}},
            {"perturbation": {"sign": True}},
        ]
        for supplied in cases:
            with self.subTest(supplied=supplied), self.assertRaises(ValueError):
                self.wrapper.normalize_params(supplied)

    def test_input_network_preserves_direction_signed_weights_and_isolates(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.tsv"
            path.write_text(
                "target\tregulator\teffect\nMYC\tTP53-x\t0.25\n"
                "TP53-x\tTP53-x\t-2.5\nISO\tISO\t0\n"
            )
            genes, matrix = self.wrapper.load_input_network(path)
        self.assertEqual(genes, ["TP53-x", "MYC", "ISO"])
        np.testing.assert_array_equal(matrix, [[-2.5, 0.25, 0], [0, 0, 0], [0, 0, 0]])

    def test_invalid_network_edges_fail_instead_of_being_combined(self):
        with tempfile.TemporaryDirectory() as temporary:
            path = Path(temporary) / "network.tsv"
            for extra in ("B\tA\t0.5\n", "C\tC\tnan\n", "\tA\t0.1\n"):
                with self.subTest(extra=extra), self.assertRaises(ValueError):
                    path.write_text("target\tregulator\teffect\nB\tA\t0.25\n" + extra)
                    self.wrapper.load_input_network(path)

    def test_automatic_target_uses_outgoing_edges_excluding_self_regulation(self):
        params = self.wrapper.normalize_params({})
        genes = ["TP53-x", "MYC", "ISO"]
        matrix = np.array([[-2, 0, 0], [0.25, 0, -0.5], [0, 0, 0]])
        original = matrix.copy()
        arguments, selected = self.wrapper.perturbation_arguments(params, genes, matrix)
        self.assertEqual(selected, ["MYC"])
        self.assertEqual(arguments["targets"], ["G2"])
        np.testing.assert_array_equal(matrix, original)

    def test_public_target_names_are_mapped_without_becoming_native_python(self):
        public = ["A-1", "B.x", "C 3"]
        params = self.wrapper.normalize_params(
            {"perturbation": {"targets": [["A-1", "C 3"], "B.x"]}}
        )
        arguments, selected = self.wrapper.perturbation_arguments(
            params, public, np.zeros((3, 3))
        )
        self.assertEqual(selected, [["A-1", "C 3"], "B.x"])
        self.assertEqual(arguments["targets"], [["G1", "G3"], "G2"])
        for targets in (["unknown"], [["A-1", "A-1"]], [[]]):
            params["perturbation"]["targets"] = targets
            with self.subTest(targets=targets), self.assertRaises(ValueError):
                self.wrapper.perturbation_arguments(params, public, np.zeros((3, 3)))

    def test_linear_sampling_uses_native_positions_without_interpolation(self):
        params = self.wrapper.normalize_params({"time_points": 3})
        indices = self.wrapper.selected_indices(params, 6, None)
        np.testing.assert_array_equal(indices, [0, 2, 5])
        params["time_points"] = 7
        with self.assertRaisesRegex(ValueError, "duplicate, missing or unordered"):
            self.wrapper.selected_indices(params, 6, None)

    def test_observer_preserves_solver_call_and_result_and_restores_on_failure(self):
        times = np.array([0, 0.25, 0.75, 1.0])
        result = SimpleNamespace(
            success=True, t=times, y=np.ones((2, 4)), message="success"
        )
        solver = Mock(return_value=result)
        module = SimpleNamespace(
            solve_ivp=solver, simulators=SimpleNamespace(converged=lambda y: True)
        )
        func, initial, arguments = object(), np.array([1, 2]), (object(),)
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            with self.wrapper.SolverObserver(module, output, 1) as observer:
                observed = module.solve_ivp(
                    func,
                    (0, 1),
                    initial,
                    args=arguments,
                    method="LSODA",
                    rtol=1e-8,
                    t_eval=times,
                )
                self.assertIs(observed, result)
                call = solver.call_args
                self.assertIs(call.args[0], func)
                self.assertIs(call.args[2], initial)
                self.assertIs(call.kwargs["args"], arguments)
                self.assertIs(call.kwargs["t_eval"], times)
                self.assertEqual(call.kwargs["method"], "LSODA")
                self.assertEqual(call.kwargs["rtol"], 1e-8)
                observer.finish()
            self.assertIs(module.solve_ivp, solver)
            self.assertEqual(observer.courses[0]["times"], [0, 0.25, 0.75, 1])
            self.assertTrue(observer.courses[0]["converged"])
            solver.return_value = SimpleNamespace(
                success=False, t=times, y=np.ones((2, 4)), message="native failure"
            )
            with self.assertRaisesRegex(RuntimeError, "native failure"):
                with self.wrapper.SolverObserver(module, output, 1):
                    module.solve_ivp(func, (0, 1), initial, t_eval=times)
            self.assertIs(module.solve_ivp, solver)

    @staticmethod
    def native_fixture(temporal=True):
        experiments = ["E1R1", "E1R2", "E2R1"]
        columns = (
            [f"{name}_T{i}" for name in experiments for i in (1, 2, 3)]
            if temporal
            else experiments
        )
        values = np.arange(2 * len(columns)).reshape(2, -1) + 1.0
        model = SimpleNamespace(
            genes=["G1", "G2"],
            perturbation=pd.DataFrame(
                [[-0.4, -0.5, 0], [0, 0, 0.6]], index=["G1", "G2"], columns=experiments
            ),
            data=pd.DataFrame(values, index=["G1", "G2"], columns=columns),
            noise_free_data=pd.DataFrame(
                values - 0.25, index=["G1", "G2"], columns=columns
            ),
            steady_state_RNA=pd.Series([1.0, 2.0], index=["G1", "G2"]),
            noise_free_steady_state_RNA=pd.Series([0.9, 1.9], index=["G1", "G2"]),
        )
        observer = SimpleNamespace(
            courses=[{"times": [0, 0.5, 2], "converged": True} for _ in range(4)]
        )
        return model, observer

    def test_normalized_observations_preserve_conditions_replicates_times_and_control(
        self,
    ):
        model, observer = self.native_fixture()
        params = self.wrapper.normalize_params(
            {"time_points": 3, "include_control": True}
        )
        values, noiseless, columns, metadata = self.wrapper.normalize_observations(
            model, observer, params, ["TP53-x", "MYC"], None
        )
        self.assertEqual(values.shape, (2, 10))
        np.testing.assert_array_equal(values[:, :9], model.data.to_numpy())
        np.testing.assert_array_equal(
            noiseless[:, :9], model.noise_free_data.to_numpy()
        )
        self.assertEqual(
            columns,
            [f"{name}_t{i}" for name in ("c1_r1", "c1_r2", "c2_r1") for i in (1, 2, 3)]
            + ["control_1"],
        )
        self.assertEqual([row["timepoint"] for row in metadata[:3]], [0, 0.5, 2])
        self.assertEqual(
            [metadata[i]["condition"] for i in (0, 3, 6)],
            ["condition_1", "condition_1", "condition_2"],
        )
        self.assertEqual(
            [metadata[i]["replicate"] for i in (0, 3, 6)],
            ["replicate_1", "replicate_2", "replicate_1"],
        )
        self.assertEqual(metadata[1]["target"], "TP53-x")
        self.assertEqual(metadata[7]["perturbation"], "overexpression")
        for index in (0, 3, 6):
            baseline = metadata[index]
            self.assertEqual(baseline["perturbation"], "control")
            self.assertEqual(baseline["control"], "true")
            self.assertEqual(baseline["target"], "")
            self.assertEqual(baseline["dose"], "")
            self.assertEqual(baseline["intervention_timepoint"], "")
            self.assertEqual(baseline["intervention_time_unit"], "")
        for index in (1, 4, 7):
            self.assertEqual(metadata[index]["intervention_timepoint"], 0)
            self.assertEqual(metadata[index]["intervention_time_unit"], "model_time")
            self.assertEqual(metadata[index]["control"], "false")
        self.assertEqual(metadata[-1]["observation_type"], "steady_state")
        self.assertEqual(metadata[-1]["series_id"], "")
        self.assertEqual(metadata[-1]["timepoint"], "")
        self.assertEqual(metadata[-1]["control"], "true")

    def test_nonconverged_initial_control_is_not_exported_as_steady_state(self):
        model, observer = self.native_fixture()
        params = self.wrapper.normalize_params(
            {"time_points": 3, "include_control": False}
        )
        observer.courses[0]["converged"] = False
        values, _, _, _ = self.wrapper.normalize_observations(
            model, observer, params, ["A", "B"], None
        )
        self.assertEqual(values.shape, (2, 9))
        params["include_control"] = True
        with self.assertRaisesRegex(ValueError, "initial control did not converge"):
            self.wrapper.normalize_observations(
                model, observer, params, ["A", "B"], None
            )

    def test_nonconverged_endpoint_cannot_be_exported_as_steady_state(self):
        model, observer = self.native_fixture(temporal=False)
        params = self.wrapper.normalize_params({"experiment_type": "ss"})
        observer.courses[2]["converged"] = False
        with self.assertRaisesRegex(
            ValueError, "did not pass its convergence criterion"
        ):
            self.wrapper.normalize_observations(
                model, observer, params, ["A", "B"], None
            )

    def test_inconsistent_native_expression_order_is_rejected(self):
        model, observer = self.native_fixture()
        params = self.wrapper.normalize_params({"time_points": 3})
        model.data = model.data.iloc[:, ::-1]
        with self.assertRaisesRegex(ValueError, "Native expression order"):
            self.wrapper.normalize_observations(
                model, observer, params, ["A", "B"], None
            )

    def test_exported_truth_and_extras_share_public_identifiers(self):
        model, observer = self.native_fixture()
        params = self.wrapper.normalize_params({"time_points": 3})
        genes, matrix = ["TP53-x", "MYC"], np.array([[-0.3, 0.8], [0, -0.4]])
        original_matrix = matrix.copy()
        values, noiseless, columns, metadata = self.wrapper.normalize_observations(
            model, observer, params, genes, None
        )
        model.save = lambda filename: Path(filename).write_bytes(b"native-model")
        request = {
            "data_axes": {
                "measurement": "rna_expression",
                "resolution": "bulk",
                "column_kind": "timepoints",
                "experimental_design": "time_series",
            },
            "truth_requirements": {"contexts": ["global"]},
            "seed": 17,
        }
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "extras").mkdir()
            self.wrapper.export_outputs(
                output,
                request,
                params,
                self.wrapper.SUPPORTED_EXTRAS,
                {"network_matrix"},
                genes,
                matrix,
                model,
                observer,
                values,
                noiseless,
                columns,
                metadata,
            )
            with (output / "truth/networks.csv").open() as handle:
                truth = list(csv.DictReader(handle))
            self.assertEqual(
                [(row["source"], row["target"], row["sign"]) for row in truth],
                [("TP53-x", "MYC", "+")],
            )
            self.assertTrue(
                all(
                    row["score"] == "1.0" and row["context"] == "global"
                    for row in truth
                )
            )
            self.assertTrue(all(row["evidence"] == "simulated_truth" for row in truth))
            self.assertEqual(
                (output / "truth/gene_universe.txt").read_text().splitlines(), genes
            )
            self.assertEqual(
                (output / "extras/tf_list.txt").read_text().splitlines(), ["TP53-x"]
            )
            with (output / "extras/prior_grn.tsv").open() as handle:
                prior = list(csv.DictReader(handle, delimiter="\t"))
            self.assertEqual(
                [(row["source"], row["target"]) for row in prior], [("TP53-x", "MYC")]
            )
            for relative in (
                "native/network_matrix.tsv",
                "provenance/raw/network_matrix.tsv",
            ):
                native_matrix = pd.read_csv(
                    output / relative,
                    sep="\t",
                    index_col=0,
                    float_precision="round_trip",
                )
                self.assertEqual(list(native_matrix.index), genes)
                self.assertEqual(list(native_matrix.columns), genes)
                np.testing.assert_array_equal(native_matrix.to_numpy(), original_matrix)
            np.testing.assert_array_equal(matrix, original_matrix)
            with (output / "extras/interventions.tsv").open() as handle:
                interventions = list(csv.DictReader(handle, delimiter="\t"))
            self.assertEqual(
                [row["target"] for row in interventions], ["TP53-x", "TP53-x", "MYC"]
            )
            manifest = json.loads(
                (output / "simulator-output-manifest.json").read_text()
            )
            self.assertEqual(manifest["expression"]["columns"], 9)
            self.assertEqual(
                manifest["native_outputs"],
                {"network_matrix": "native/network_matrix.tsv"},
            )
            self.assertTrue(
                (output / manifest["native_outputs"]["network_matrix"]).is_file()
            )
            validation = validate_simulator_output_package(
                stage_dir=output,
                dataset_id="genesnake-wrapper-test",
                data_axes=request["data_axes"],
                truth_requirements=request["truth_requirements"],
                simulator_manifest=manifest,
            )
            self.assertEqual(validation["expression"]["genes"], 2)
            self.assertEqual(validation["expression"]["columns"], 9)
            self.assertEqual(validation["contexts"], ["global"])

    def test_requesting_interventions_for_control_only_design_fails_clearly(self):
        model, observer = self.native_fixture()
        model.perturbation.iloc[:, :] = 0
        model.save = lambda filename: Path(filename).write_bytes(b"native-model")
        params = self.wrapper.normalize_params({"time_points": 3})
        values, noiseless, columns, metadata = self.wrapper.normalize_observations(
            model, observer, params, ["A", "B"], None
        )
        self.assertTrue(all(row["perturbation"] == "control" for row in metadata))
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary)
            (output / "extras").mkdir()
            with self.assertRaisesRegex(
                ValueError, "at least one effective intervention"
            ):
                self.wrapper.export_outputs(
                    output,
                    {},
                    params,
                    {"interventions"},
                    set(),
                    ["A", "B"],
                    np.array([[0, 1], [0, 0]]),
                    model,
                    observer,
                    values,
                    noiseless,
                    columns,
                    metadata,
                )
            self.assertFalse((output / "simulator-output-manifest.json").exists())


if __name__ == "__main__":
    unittest.main()
