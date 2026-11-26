from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
SCRIPTS_ROOT = REPO_ROOT / "wrappers" / "inference_tools" / "scripts"
if str(SCRIPTS_ROOT) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_ROOT))

from shared.benchmark_inputs import (  # noqa: E402
    BenchmarkInputProfile,
    BenchmarkInputSize,
    write_benchmark_io_dir,
)
from shared.benchmark_profiles import resolve_benchmark_profiles  # noqa: E402

CATALOG_TOOLS_ROOT = REPO_ROOT / "andrea" / "catalog_inference_tools" / "tools"
PARAM_OVERRIDES_DIR = REPO_ROOT / "wrappers" / "inference_tools" / "param_overrides"
COST_PROFILES_DIR = REPO_ROOT / "wrappers" / "inference_tools" / "cost_profiles"


def _resolve_profile_config(tool_id: str):
    """Resolve reviewable draft profiles without activating the tool catalog."""
    if (CATALOG_TOOLS_ROOT / tool_id / "toolspec.json").is_file():
        return resolve_benchmark_profiles(
            tool_id=tool_id,
            catalog_tools_root=CATALOG_TOOLS_ROOT,
            param_overrides_dir=PARAM_OVERRIDES_DIR,
            cost_profiles_dir=COST_PROFILES_DIR,
        )
    draft = (
        REPO_ROOT / "wrappers/inference_tools/tools" / tool_id / "toolspec.draft.json"
    )
    with tempfile.TemporaryDirectory() as tmp:
        tool_dir = Path(tmp) / tool_id
        tool_dir.mkdir()
        (tool_dir / "toolspec.json").write_bytes(draft.read_bytes())
        return resolve_benchmark_profiles(
            tool_id=tool_id,
            catalog_tools_root=Path(tmp),
            param_overrides_dir=PARAM_OVERRIDES_DIR,
            cost_profiles_dir=COST_PROFILES_DIR,
        )


def _load_toolspec(tool_id: str) -> dict[str, object]:
    return json.loads((CATALOG_TOOLS_ROOT / tool_id / "toolspec.json").read_text())


def _tool_ids() -> list[str]:
    return sorted(
        path.name
        for path in CATALOG_TOOLS_ROOT.iterdir()
        if (path / "toolspec.json").exists()
    )


def _extra_input_ids(
    toolspec: dict[str, object], field: str, *, delivery: str | None = None
) -> set[str]:
    extra_inputs = toolspec.get("extra_inputs", {})
    if not isinstance(extra_inputs, dict):
        return set()
    entries = extra_inputs.get(field, [])
    if not isinstance(entries, list):
        return set()
    out = set()
    for entry in entries:
        if (
            isinstance(entry, dict)
            and isinstance(entry.get("input"), str)
            and (delivery is None or entry.get("delivery") == delivery)
        ):
            out.add(str(entry["input"]))
    return out


class BenchmarkProfileResolverTest(unittest.TestCase):
    def test_temporal_profile_geometry_counts_ts_and_ss_in_the_same_matrix(self):
        temporal = {
            "schema_version": "bulk-temporal/1",
            "time_basis": "observed",
            "time_unit": "hour",
            "sampling_design": "longitudinal",
        }
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            spec = _load_toolspec("dyngenie3")
            tool = directory / "tools/unit_temporal"
            tool.mkdir(parents=True)
            spec["id"] = "unit_temporal"
            (tool / "toolspec.json").write_text(json.dumps(spec))
            recipes = directory / "recipes"
            recipes.mkdir()
            payload = {
                "temporal": temporal,
                "profiles": [
                    {
                        "id": "mixed",
                        "execution": {"mode": "global"},
                        "optional_inputs": [],
                        "sizes": ["5x11"],
                        "temporal_fixture": {
                            "series_count": 2,
                            "timepoints_per_series": 4,
                            "steady_state_samples": 3,
                        },
                    }
                ],
            }
            path = recipes / "unit_temporal.json"
            path.write_text(json.dumps(payload))

            def resolve():
                return resolve_benchmark_profiles(
                    tool_id="unit_temporal",
                    catalog_tools_root=directory / "tools",
                    cost_profiles_dir=recipes,
                )

            profile = resolve()[0]
            self.assertEqual(profile.sizes, ("5x11",))
            self.assertEqual(
                profile.input_profile["extras_provided"], ["column_descriptors"]
            )
            self.assertEqual(
                profile.input_profile["observation_types"],
                ["time_series", "steady_state"],
            )
            spec["temporal_requirements"]["observation_types"] = ["time_series"]
            (tool / "toolspec.json").write_text(json.dumps(spec))
            with self.assertRaisesRegex(ValueError, "only observation types consumed"):
                resolve()
            spec["temporal_requirements"]["observation_types"] = [
                "time_series",
                "steady_state",
            ]
            (tool / "toolspec.json").write_text(json.dumps(spec))
            payload["profiles"][0]["sizes"] = ["5x8"]
            path.write_text(json.dumps(payload))
            with self.assertRaisesRegex(ValueError, "must have 11 columns"):
                resolve()

    def test_temporal_tools_without_a_recipe_do_not_invent_a_calibration_geometry(self):
        with tempfile.TemporaryDirectory() as tmp:
            for tool in ("dyngenie3", "swing"):
                with (
                    self.subTest(tool=tool),
                    self.assertRaisesRegex(ValueError, "explicit temporal calibration"),
                ):
                    resolve_benchmark_profiles(
                        tool_id=tool,
                        catalog_tools_root=CATALOG_TOOLS_ROOT,
                        cost_profiles_dir=Path(tmp),
                    )

    def test_tigress_default_calibration_does_not_inherit_smoke_overrides(self) -> None:
        profiles = {
            p.profile_id: p
            for p in resolve_benchmark_profiles(
                tool_id="tigress",
                catalog_tools_root=CATALOG_TOOLS_ROOT,
                param_overrides_dir=PARAM_OVERRIDES_DIR,
                cost_profiles_dir=COST_PROFILES_DIR,
            )
        }
        self.assertEqual(profiles["global_default"].params["nsplit"], 20)
        full = profiles["global_default_spec_defaults"]
        self.assertEqual(full.params["nsplit"], 100)
        self.assertEqual(full.params["nstepsLARS"], 5)
        self.assertIsNone(full.params["limit"])
        self.assertEqual(full.params_profile["source"], "toolspec_defaults")

    def test_scmtni_profiles_satisfy_param_conditionals(self) -> None:
        profiles = resolve_benchmark_profiles(
            tool_id="scmtni",
            catalog_tools_root=CATALOG_TOOLS_ROOT,
            param_overrides_dir=PARAM_OVERRIDES_DIR,
        )

        self.assertEqual(
            [profile.profile_id for profile in profiles],
            [
                "group_native_groups_2_q2_with_prior",
                "global_q0_independent",
                "group_native_groups_2_q2_with_prior_spec_defaults",
                "global_q0_independent_spec_defaults",
            ],
        )
        q2_profile = profiles[0]
        self.assertEqual(q2_profile.execution_profile["mode"], "group_native")
        self.assertEqual(q2_profile.execution_profile["group_count"], 2)
        self.assertEqual(
            set(q2_profile.input_profile["required_inputs_satisfied"]),
            {"tf_list"},
        )
        self.assertEqual(
            set(q2_profile.input_profile["conditional_inputs_satisfied"]),
            {"groups", "lineage_tree", "prior_grn_by_group"},
        )
        self.assertEqual(
            set(q2_profile.input_profile["extras_provided"]),
            {"groups", "lineage_tree", "prior_grn_by_group", "tf_list"},
        )
        q0_profile = profiles[1]
        self.assertEqual(q0_profile.execution_profile["mode"], "global")
        self.assertEqual(q0_profile.execution_profile["group_count"], 0)
        self.assertEqual(q0_profile.params["q"], 0)
        self.assertIs(q0_profile.params["indep"], True)
        self.assertEqual(q0_profile.input_profile["conditional_inputs_satisfied"], [])
        self.assertEqual(
            set(q0_profile.input_profile["extras_provided"]),
            {"tf_list"},
        )

    def test_repository_profiles_capture_tool_specific_input_contracts(self) -> None:
        expected = {
            ("genie3", "global_default"): {
                "mode": "global",
                "required": set(),
                "optional": set(),
                "conditional": set(),
            },
            ("inferelator3", "global_prior_sparse"): {
                "mode": "global",
                "required": {"prior_grn", "tf_list"},
                "optional": set(),
                "conditional": set(),
            },
            ("inferelator3", "group_native_groups_2_prior_sparse"): {
                "mode": "group_native",
                "required": {"prior_grn", "tf_list"},
                "optional": set(),
                "conditional": {"groups"},
            },
            ("scmtni", "group_native_groups_2_q2_with_prior"): {
                "mode": "group_native",
                "required": {"tf_list"},
                "optional": set(),
                "conditional": {"groups", "lineage_tree", "prior_grn_by_group"},
            },
            ("simic", "group_native_phenotypes_2_default"): {
                "mode": "group_native",
                "required": {"column_phenotypes", "tf_list"},
                "optional": set(),
                "conditional": set(),
            },
            ("miniex3", "group_native_motif_off_all_optional_inputs"): {
                "mode": "group_native",
                "required": {
                    "cluster_identities",
                    "cluster_markers",
                    "groups",
                    "tf_list",
                },
                "optional": {
                    "enrichment_background",
                    "grnboost_network",
                    "terms_of_interest",
                },
                "conditional": set(),
            },
            ("infercsn", "global_default"): {
                "mode": "global",
                "required": set(),
                "optional": set(),
                "conditional": set(),
            },
            ("infercsn", "global_tf_list"): {
                "mode": "global",
                "required": set(),
                "optional": {"tf_list"},
                "conditional": set(),
            },
        }
        resolved = {}
        for tool_id in sorted({tool_id for tool_id, _profile_id in expected}):
            for profile in resolve_benchmark_profiles(
                tool_id=tool_id,
                catalog_tools_root=CATALOG_TOOLS_ROOT,
                param_overrides_dir=PARAM_OVERRIDES_DIR,
                cost_profiles_dir=COST_PROFILES_DIR,
            ):
                resolved[(tool_id, profile.profile_id)] = profile

        for key, expectation in expected.items():
            with self.subTest(tool_id=key[0], profile_id=key[1]):
                profile = resolved[key]
                self.assertEqual(profile.execution_profile["mode"], expectation["mode"])
                self.assertEqual(
                    set(profile.input_profile["required_inputs_satisfied"]),
                    expectation["required"],
                )
                self.assertEqual(
                    set(profile.input_profile["optional_inputs_provided"]),
                    expectation["optional"],
                )
                self.assertEqual(
                    set(profile.input_profile["conditional_inputs_satisfied"]),
                    expectation["conditional"],
                )
                self.assertEqual(
                    set(profile.input_profile["extras_provided"]),
                    expectation["required"]
                    | expectation["optional"]
                    | expectation["conditional"],
                )

    def test_every_tool_has_cost_profiles_covering_execution_and_inputs(self) -> None:
        for tool_id in _tool_ids():
            with self.subTest(tool_id=tool_id):
                config_path = COST_PROFILES_DIR / f"{tool_id}.json"
                if not config_path.is_file():
                    self.assertFalse(
                        (CATALOG_TOOLS_ROOT / tool_id / "cost.json").exists()
                    )
                    continue

                toolspec = _load_toolspec(tool_id)
                profiles = _resolve_profile_config(tool_id)
                self.assertGreater(len(profiles), 0)

                declared_modes = set(
                    toolspec.get("execution_capabilities", [])
                ).intersection({"global", "group_native", "column_native"})
                resolved_modes = {
                    profile.execution_profile["mode"] for profile in profiles
                }
                self.assertTrue(
                    declared_modes.issubset(resolved_modes),
                    f"{tool_id}: missing modes {declared_modes - resolved_modes}",
                )

                required_inputs = _extra_input_ids(
                    toolspec, "required", delivery="runtime"
                )
                for profile in profiles:
                    self.assertIn(
                        profile.input_profile["column_kind"],
                        toolspec["accepts"],
                        f"{tool_id}/{profile.profile_id}: incompatible column kind",
                    )
                    self.assertTrue(
                        required_inputs.issubset(
                            set(profile.input_profile["required_inputs_satisfied"])
                        ),
                        f"{tool_id}/{profile.profile_id}: missing required inputs",
                    )

                optional_inputs = _extra_input_ids(
                    toolspec, "optional", delivery="runtime"
                )
                resolved_optional = set().union(
                    *[
                        set(profile.input_profile["optional_inputs_provided"])
                        for profile in profiles
                    ]
                )
                self.assertTrue(
                    optional_inputs.issubset(resolved_optional),
                    f"{tool_id}: optional inputs not benchmarked "
                    f"{optional_inputs - resolved_optional}",
                )

                conditional_inputs = _extra_input_ids(
                    toolspec, "conditional_required", delivery="runtime"
                )
                resolved_conditional = set().union(
                    *[
                        set(profile.input_profile["conditional_inputs_satisfied"])
                        for profile in profiles
                    ]
                )
                self.assertTrue(
                    conditional_inputs.issubset(resolved_conditional),
                    f"{tool_id}: conditional inputs not benchmarked "
                    f"{conditional_inputs - resolved_conditional}",
                )

    def test_profile_level_size_and_gene_id_source_are_inherited(self) -> None:
        profiles = resolve_benchmark_profiles(
            tool_id="dignet",
            catalog_tools_root=CATALOG_TOOLS_ROOT,
            param_overrides_dir=PARAM_OVERRIDES_DIR,
            cost_profiles_dir=COST_PROFILES_DIR,
        )

        for profile in profiles:
            columns = (200, 400, 800) if profile.params["metacell"] else (100,)
            self.assertEqual(
                set(profile.sizes), {f"{g}x{c}" for g in (50, 80, 100) for c in columns}
            )
            self.assertEqual(
                profile.input_profile["gene_id_source"],
                "human_breast_cancer_pathway",
            )
            self.assertEqual(profile.input_profile["column_kind"], "cells")

    def test_scminer_builtin_profile_uses_human_gene_ids(self) -> None:
        profiles = resolve_benchmark_profiles(
            tool_id="scminer",
            catalog_tools_root=CATALOG_TOOLS_ROOT,
            param_overrides_dir=PARAM_OVERRIDES_DIR,
            cost_profiles_dir=COST_PROFILES_DIR,
        )
        by_id = {profile.profile_id: profile for profile in profiles}

        builtin = by_id["global_builtin_tf_sig_fast"]
        self.assertEqual(
            set(builtin.sizes),
            {f"{g}x{c}" for g in (50, 80, 100) for c in (20, 40, 80)},
        )
        self.assertEqual(
            builtin.input_profile["gene_id_source"],
            "human_breast_cancer_pathway",
        )
        self.assertEqual(builtin.input_profile["column_kind"], "cells")
        self.assertEqual(builtin.params["species_type"], "hg")

        custom = by_id["global_custom_tf_fast"]
        self.assertEqual(custom.input_profile["gene_id_source"], "synthetic")

    def test_human_gene_fixture_source_writes_real_symbols(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bundle = write_benchmark_io_dir(
                Path(tmp),
                BenchmarkInputSize(genes=3, columns=2),
                BenchmarkInputProfile(
                    gene_id_source="human_breast_cancer_pathway",
                    column_kind="cells",
                ),
            )

        self.assertEqual(bundle.genes, ("ESR1", "ESR2", "NCOA1"))
        self.assertEqual(bundle.columns, ("cell_1", "cell_2"))

    def test_configured_profiles_resolve_execution_inputs_and_params(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "genie3.json"
            config_path.write_text(
                json.dumps(
                    {
                        "cost_relevant_params": ["limit"],
                        "profiles": [
                            {
                                "id": "global_no_tf",
                                "execution": {"mode": "global"},
                                "optional_inputs": [],
                            },
                            {
                                "id": "global_tf_limit_25",
                                "execution": {"mode": "global"},
                                "optional_inputs": ["tf_list"],
                                "param_overrides": {"limit": 25},
                            },
                        ],
                    }
                ),
                encoding="utf-8",
            )

            profiles = resolve_benchmark_profiles(
                tool_id="genie3",
                catalog_tools_root=CATALOG_TOOLS_ROOT,
                param_overrides_dir=PARAM_OVERRIDES_DIR,
                cost_profiles_dir=Path(tmp),
            )

        self.assertEqual(
            [profile.profile_id for profile in profiles],
            ["global_no_tf", "global_tf_limit_25"],
        )
        self.assertEqual(profiles[0].input_profile["extras_provided"], [])
        self.assertEqual(profiles[0].params_profile["cost_relevant_params"], ["limit"])
        self.assertEqual(
            profiles[0].params_profile["cost_relevant_values"],
            {"limit": 50},
        )
        tf_profile = profiles[1]
        self.assertEqual(tf_profile.execution, {"mode": "global"})
        self.assertEqual(tf_profile.execution_profile["physical_task_policy"], "single")
        self.assertEqual(tf_profile.execution_profile["group_count"], 0)
        self.assertEqual(tf_profile.params["limit"], 25)
        self.assertEqual(tf_profile.params_profile["cost_relevant_params"], ["limit"])
        self.assertEqual(
            tf_profile.params_profile["cost_relevant_values"],
            {"limit": 25},
        )
        self.assertEqual(
            set(tf_profile.input_profile["extras_provided"]),
            {"tf_list"},
        )
        self.assertEqual(tf_profile.input_profile["conditional_inputs_satisfied"], [])
        self.assertEqual(
            set(tf_profile.input_profile["optional_inputs_provided"]),
            {"tf_list"},
        )

    def test_column_native_cost_profile_resolves_runtime_inputs(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            catalog_root = base / "catalog"
            tool_root = catalog_root / "fakecell"
            tool_root.mkdir(parents=True)
            tool_root.joinpath("toolspec.json").write_text(
                json.dumps(
                    {
                        "schema_version": "1.0",
                        "id": "fakecell",
                        "execution_capabilities": [
                            "column_native",
                            "group_aggregated",
                        ],
                        "accepts": ["cells"],
                        "params": {},
                        "extra_inputs": {
                            "required": [],
                            "optional": [
                                {
                                    "input": "tf_list",
                                    "usage": "Restricts candidate regulators.",
                                    "delivery": "runtime",
                                },
                            ],
                            "conditional_required": [
                                {
                                    "input": "groups",
                                    "execution": "mode",
                                    "op": "eq",
                                    "value": "group_aggregated",
                                    "usage": "Maps column-native outputs to groups.",
                                    "delivery": "orchestration_only",
                                },
                                {
                                    "input": "prior_grn",
                                    "execution": "mode",
                                    "op": "eq",
                                    "value": "column_native",
                                    "usage": "Read by the physical column-native wrapper.",
                                    "delivery": "runtime",
                                },
                            ],
                        },
                    }
                ),
                encoding="utf-8",
            )
            cost_dir = base / "cost_profiles"
            cost_dir.mkdir()
            cost_dir.joinpath("fakecell.json").write_text(
                json.dumps(
                    {
                        "profiles": [
                            {
                                "id": "column_native_tf_list",
                                "execution": {"mode": "column_native"},
                                "optional_inputs": ["tf_list"],
                            },
                        ]
                    }
                ),
                encoding="utf-8",
            )

            profiles = resolve_benchmark_profiles(
                tool_id="fakecell",
                catalog_tools_root=catalog_root,
                param_overrides_dir=base / "param_overrides",
                cost_profiles_dir=cost_dir,
            )

        column_native = profiles[0]
        self.assertEqual(column_native.execution_profile["mode"], "column_native")
        self.assertEqual(
            column_native.execution_profile["physical_task_policy"], "column_native"
        )
        self.assertEqual(column_native.execution_profile["group_count"], 0)
        self.assertEqual(column_native.execution_profile["aggregation_step"], "none")
        self.assertEqual(column_native.input_profile["output_density_class"], "dense")
        self.assertTrue(column_native.input_profile["has_tf_list"])
        self.assertEqual(
            column_native.input_profile["conditional_inputs_satisfied"],
            ["prior_grn"],
        )
        self.assertEqual(
            column_native.input_profile["extras_provided"],
            ["prior_grn", "tf_list"],
        )

    def test_logical_orchestrated_modes_are_not_cost_profiles(self) -> None:
        for tool_id, mode in (
            ("genie3", "group_emulated"),
            ("kscreni", "group_aggregated"),
            ("greynet", "series_aggregated"),
        ):
            with tempfile.TemporaryDirectory() as tmp:
                config_path = Path(tmp) / f"{tool_id}.json"
                config_path.write_text(
                    json.dumps(
                        {"profiles": [{"id": "logical", "execution": {"mode": mode}}]}
                    ),
                    encoding="utf-8",
                )
                with (
                    self.subTest(tool_id=tool_id, mode=mode),
                    self.assertRaisesRegex(ValueError, "physical execution only"),
                ):
                    resolve_benchmark_profiles(
                        tool_id=tool_id,
                        catalog_tools_root=CATALOG_TOOLS_ROOT,
                        param_overrides_dir=PARAM_OVERRIDES_DIR,
                        cost_profiles_dir=Path(tmp),
                    )

    def test_physical_benchmark_io_uses_runtime_contract(self) -> None:
        cases = [
            ("genie3", "global_default", "global"),
            ("kscreni", "column_native_default", "column_native"),
        ]

        for tool_id, profile_id, expected_physical_mode in cases:
            with self.subTest(tool_id=tool_id, profile_id=profile_id):
                profiles = resolve_benchmark_profiles(
                    tool_id=tool_id,
                    catalog_tools_root=CATALOG_TOOLS_ROOT,
                    param_overrides_dir=PARAM_OVERRIDES_DIR,
                    cost_profiles_dir=COST_PROFILES_DIR,
                )
                profile = next(
                    candidate
                    for candidate in profiles
                    if candidate.profile_id == profile_id
                )

                with tempfile.TemporaryDirectory() as tmp:
                    io_dir = Path(tmp)
                    bundle = write_benchmark_io_dir(
                        io_dir,
                        BenchmarkInputSize(genes=24, columns=16),
                        BenchmarkInputProfile.from_cost_input_profile(
                            profile.input_profile,
                            seed=123,
                        ),
                    )
                    (io_dir / "execution.json").write_text(
                        json.dumps(profile.execution),
                        encoding="utf-8",
                    )
                    physical_execution = json.loads(
                        (io_dir / "execution.json").read_text(encoding="utf-8")
                    )

                self.assertEqual(
                    profile.execution_profile["mode"], expected_physical_mode
                )
                self.assertEqual(
                    physical_execution["mode"],
                    expected_physical_mode,
                )
                self.assertNotIn("groups", bundle.extras)

    def test_profile_rejects_non_optional_input_selection(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            config_path = Path(tmp) / "clr.json"
            config_path.write_text(
                json.dumps(
                    {
                        "profiles": [
                            {
                                "id": "bad_optional",
                                "execution": {"mode": "global"},
                                "optional_inputs": ["tf_list"],
                            }
                        ]
                    }
                ),
                encoding="utf-8",
            )

            with self.assertRaisesRegex(ValueError, "not declared as optional"):
                resolve_benchmark_profiles(
                    tool_id="clr",
                    catalog_tools_root=CATALOG_TOOLS_ROOT,
                    param_overrides_dir=PARAM_OVERRIDES_DIR,
                    cost_profiles_dir=Path(tmp),
                )

    def test_repository_profile_configs_resolve_and_generate_inputs(self) -> None:
        configured_tool_ids = sorted(
            path.stem for path in COST_PROFILES_DIR.glob("*.json")
        )
        self.assertTrue(configured_tool_ids)

        for tool_id in configured_tool_ids:
            with self.subTest(tool_id=tool_id):
                profiles = _resolve_profile_config(tool_id)
                self.assertTrue(profiles)
                for profile in profiles:
                    with self.subTest(tool_id=tool_id, profile=profile.profile_id):
                        with tempfile.TemporaryDirectory() as tmp:
                            group_count = int(
                                profile.input_profile.get("group_count") or 0
                            )
                            columns = max(16, group_count * 4)
                            genes = 24
                            if "temporal_fixture" in profile.input_profile:
                                genes, columns = map(int, profile.sizes[0].split("x"))
                            bundle = write_benchmark_io_dir(
                                Path(tmp),
                                BenchmarkInputSize(genes=genes, columns=columns),
                                BenchmarkInputProfile.from_cost_input_profile(
                                    profile.input_profile,
                                    seed=123,
                                ),
                            )
                        self.assertEqual(bundle.expression_path.name, "expression.tsv")
                        self.assertEqual(
                            set(bundle.extras),
                            set(profile.input_profile["extras_provided"]),
                        )


if __name__ == "__main__":
    unittest.main()
