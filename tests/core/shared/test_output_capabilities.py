from __future__ import annotations

import unittest

from andrea.core.shared.output_capabilities import (
    validate_final_inference_report,
    validate_frozen_output_capabilities,
)


class OutputCapabilitiesIdentityTests(unittest.TestCase):
    @staticmethod
    def _tools(*, run_id: str, catalog_tool_id: str, origin: str) -> dict:
        return {
            "selected": [run_id],
            "catalog_tool_ids": {run_id: catalog_tool_id},
            "tool_origins": {run_id: origin},
            "output_capabilities": {
                run_id: {
                    "tool_origin": origin,
                    "catalog_tool_id": catalog_tool_id,
                    "directed": True,
                    "sign": "none",
                }
            },
        }

    def test_catalog_run_ids_keep_the_catalog_run_label_contract(self) -> None:
        payload = self._tools(
            run_id="catalog run label",
            catalog_tool_id="genie3",
            origin="catalog",
        )
        self.assertIn(
            "catalog run label",
            validate_frozen_output_capabilities(payload, label="tools"),
        )

    def test_custom_run_ids_require_exact_portable_identity(self) -> None:
        valid = self._tools(
            run_id="spathi.01",
            catalog_tool_id="custom_spathi.01",
            origin="custom",
        )
        self.assertIn(
            "spathi.01",
            validate_frozen_output_capabilities(valid, label="tools"),
        )

        invalid = self._tools(
            run_id="spathi/01",
            catalog_tool_id="custom_spathi.01",
            origin="custom",
        )
        with self.assertRaises(ValueError):
            validate_frozen_output_capabilities(invalid, label="tools")

    def test_terminal_report_requires_a_complete_unambiguous_gene_universe(
        self,
    ) -> None:
        report = {
            "run_id": "run_01",
            "status": "executed",
            "dataset": {
                "id": "dataset_01",
                "fingerprint": {"algorithm": "sha256", "value": "a" * 64},
                "genes": 3,
                "gene_ids": ["A", "B", "isolated"],
            },
            "tools": {"completed": ["method"]},
            "outputs": {"rows_per_tool": {"method": 0}},
            "execution": {},
            "issues": [],
        }
        self.assertEqual(
            validate_final_inference_report(report, selected=["method"]),
            {"method": 0},
        )
        for gene_ids in (
            None,
            [],
            ["A", "B", "B"],
            ["A", "B", " isolated"],
            ["A", "B", ""],
            ["A", "B", 1],
            ["A", "B", []],
        ):
            with self.subTest(gene_ids=gene_ids):
                report["dataset"]["gene_ids"] = gene_ids
                with self.assertRaisesRegex(ValueError, "dataset.gene_ids"):
                    validate_final_inference_report(report, selected=["method"])
        report["dataset"]["gene_ids"] = ["A", "B", "isolated"]
        for count in (2, "3", True):
            with self.subTest(genes=count):
                report["dataset"]["genes"] = count
                with self.assertRaisesRegex(ValueError, "dataset.genes"):
                    validate_final_inference_report(report, selected=["method"])


if __name__ == "__main__":
    unittest.main()
