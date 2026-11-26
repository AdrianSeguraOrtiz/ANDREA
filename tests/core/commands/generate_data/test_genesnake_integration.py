from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path

from jsonschema import Draft202012Validator

from andrea.core.commands.generate_data.catalog import get_semantic_capability
from andrea.core.commands.generate_data.request import (
    _resolve_simulator_params,
    collect_simulator_compatibility_rule_issues,
    resolve_simulator_runtime_resources,
    validate_simulator_inputs,
)

ROOT = Path(__file__).resolve().parents[4]
SPEC_PATH = (
    ROOT
    / "andrea/catalog_simulation_data_tools/simulators/genesnake/simulatorspec.json"
)
WRAPPER_PATH = (
    ROOT / "wrappers/simulation_data_tools/simulators/genesnake/run_simulator.py"
)


class GeneSnakeIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.loads(SPEC_PATH.read_text())

    def resolve(self, params=None, capability=None):
        return _resolve_simulator_params(
            simulator_id="genesnake",
            user_params=params or {},
            spec_params=self.spec["params"],
            capability=capability,
        )

    def test_catalog_schema_and_wrapper_defaults_agree(self):
        schema = json.loads(
            (
                ROOT
                / "andrea/catalog_simulation_data_tools/schemas/simulatorspec.schema.json"
            ).read_text()
        )
        Draft202012Validator(schema).validate(self.spec)
        module = ast.parse(WRAPPER_PATH.read_text())
        native_defaults = next(
            ast.literal_eval(node.value)
            for node in module.body
            if isinstance(node, ast.Assign)
            and any(
                isinstance(target, ast.Name) and target.id == "DEFAULT_PARAMS"
                for target in node.targets
            )
        )
        self.assertEqual(self.resolve(), native_defaults)

    def test_scenario_locks_native_experiment_without_a_core_special_case(self):
        for capability in self.spec["capabilities"]:
            with self.subTest(axes=capability["data_axes"]):
                temporal = (
                    capability["data_axes"]["experimental_design"] == "time_series"
                )
                expected = "ts" if temporal else "ss"
                self.assertEqual(
                    self.resolve(capability=capability)["experiment_type"], expected
                )
                with self.assertRaisesRegex(
                    ValueError, "controlled by the selected scenario"
                ):
                    self.resolve(
                        {"experiment_type": "ss" if temporal else "ts"}, capability
                    )
                self.assertIsNone(
                    get_semantic_capability(
                        self.spec,
                        data_axes=capability["data_axes"],
                        truth_requirements={"contexts": ["global", "group"]},
                    )
                )

    def test_existing_network_input_is_only_required_for_custom_networks(self):
        cap = self.spec["capabilities"][0]
        for source, provided, expected_errors in [
            ("fflatt", set(), False),
            ("input_tsv", set(), True),
            ("input_tsv", {"regulatory_network"}, False),
        ]:
            with self.subTest(source=source, inputs=provided):
                errors = validate_simulator_inputs(
                    simulator_id="genesnake",
                    simulator_spec=self.spec,
                    data_axes=cap["data_axes"],
                    truth_requirements=cap["truth_requirements"],
                    requested_extras=["tf_list", "column_descriptors"],
                    simulator_params=self.resolve({"network_source": source}),
                    input_ids=provided,
                )
                self.assertEqual(bool(errors), expected_errors)

    def test_existing_content_aware_rule_checks_custom_gene_count_at_request(self):
        cap = self.spec["capabilities"][0]
        for genes, should_block in [(9, False), (10, True)]:
            blocks, warnings, errors = collect_simulator_compatibility_rule_issues(
                simulator_id="genesnake",
                simulator_spec=self.spec,
                data_axes=cap["data_axes"],
                truth_requirements=cap["truth_requirements"],
                requested_extras=["tf_list"],
                simulator_params=self.resolve(
                    {"network_source": "input_tsv", "num_genes": genes}
                ),
                resolved_input_paths={
                    "regulatory_network": ROOT
                    / "wrappers/simulation_data_tools/tests/fixtures/regulatory_network.tsv"
                },
            )
            self.assertEqual(bool(blocks), should_block)
            self.assertEqual((warnings, errors), ([], []))

    def test_native_worker_allocation_uses_runtime_resources(self):
        with self.assertRaisesRegex(ValueError, "unknown simulator_params"):
            self.resolve({"threads": 4})
        resources = resolve_simulator_runtime_resources(
            simulator_id="genesnake",
            simulator_spec=self.spec,
            raw_resources={"threads": 2},
        )
        self.assertEqual(resources["threads"], 2)

    def test_nested_effect_and_target_inputs_use_existing_parameter_types(self):
        resolved = self.resolve(
            {"perturbation": {"effect": [0.3, 0.7], "targets": ["G1", ["G2", "G3"]]}}
        )
        self.assertEqual(resolved["perturbation"]["effect"], [0.3, 0.7])
        self.assertEqual(resolved["perturbation"]["targets"], ["G1", ["G2", "G3"]])
        self.assertEqual(resolved["perturbation"]["replicates"], 3)

    def test_native_parameter_ranges_are_checked_by_existing_run_rules(self):
        cap = self.spec["capabilities"][0]
        for params, expected in [
            ({"model_parameters": {"start_rna": {"low_exp": 5, "high_exp": 5}}}, True),
            ({"model_parameters": {"max_rna_exp": {"Emin": 0, "Emax": 0}}}, False),
            ({"perturbation": {"scheme": "multi", "multipert": 1}}, True),
            ({"perturbation": {"scheme": "random", "multipert": 1}}, False),
        ]:
            with self.subTest(params=params):
                blocks, warnings, errors = collect_simulator_compatibility_rule_issues(
                    simulator_id="genesnake",
                    simulator_spec=self.spec,
                    data_axes=cap["data_axes"],
                    truth_requirements=cap["truth_requirements"],
                    requested_extras=["tf_list"],
                    simulator_params=self.resolve(params),
                )
                self.assertEqual(bool(blocks), expected)
                self.assertEqual((warnings, errors), ([], []))


if __name__ == "__main__":
    unittest.main()
