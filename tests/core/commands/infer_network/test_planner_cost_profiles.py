from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from typing import Any

from andrea.core.commands.infer_network.commons.planner import (
    _estimate_tool_mode_options,
    _select_cost_profile,
    _temporal_cost_context,
)
from dataclasses import replace
from andrea.core.commands.infer_network.commons.shared import DatasetContext


def _runtime_point(seconds: float = 2.0, *, threads: int = 1) -> dict[str, Any]:
    return {
        "genes": 10,
        "columns": 5,
        "threads": threads,
        "ram_gb": 1.0,
        "status": "ok",
        "repeats_total": 3,
        "repeats_ok": 3,
        "repeats_failed": 0,
        "ok_rate": 1.0,
        "failure_breakdown": {"oom": 0, "timeout": 0, "error": 0},
        "seconds_p50": seconds,
        "seconds_p90": seconds,
    }


def _value_at_path(payload: dict[str, Any], path: str) -> Any:
    current: Any = payload
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _profile(
    profile_id: str,
    *,
    mode: str = "global",
    extras: list[str] | None = None,
    required: list[str] | None = None,
    optional: list[str] | None = None,
    conditional: list[str] | None = None,
    group_count: int = 0,
    seconds: float = 2.0,
    resolved_params: dict[str, Any] | None = None,
    cost_relevant_params: list[str] | None = None,
    cost_relevant_values: dict[str, Any] | None = None,
    runtime_points: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    extras = extras or []
    resolved_params = resolved_params or {"limit": 50}
    cost_relevant_params = cost_relevant_params or []
    cost_relevant_values = cost_relevant_values or {
        path: _value_at_path(resolved_params, path) for path in cost_relevant_params
    }
    return {
        "profile_id": profile_id,
        "benchmark_config": {
            "execution_profile": {
                "mode": mode,
                "physical_task_policy": {
                    "global": "single",
                    "group_native": "native_grouped",
                }.get(mode, "single"),
                "group_count": group_count,
            },
            "input_profile": {
                "column_kind": "samples",
                "expression_profile": "synthetic_benchmark",
                "gene_id_source": "synthetic",
                "extras_provided": extras,
                "required_inputs_satisfied": required or [],
                "optional_inputs_provided": optional or [],
                "conditional_inputs_satisfied": conditional or [],
                "tf_count_policy": "max(3, genes/5)" if "tf_list" in extras else None,
                "prior_density": None,
                "group_count": group_count,
                "notes": [],
            },
            "params_profile": {
                "source": "toolspec_defaults",
                "override_file": None,
                "resolved_params": resolved_params,
                "cost_relevant_params": cost_relevant_params,
                "cost_relevant_values": cost_relevant_values,
            },
        },
        "runtime_points": runtime_points or [_runtime_point(seconds)],
    }


class PlannerCostProfileSelectionTest(unittest.TestCase):
    @staticmethod
    def _temporal_context(
        *, series_count: int = 4, points: int = 4, **overrides
    ) -> dict[str, Any]:
        return {
            "schema_version": "bulk-temporal/1",
            "time_basis": "observed",
            "time_unit": "hour",
            "sampling_design": "longitudinal",
            "series_count": series_count,
            "timepoints_per_series": points,
            "steady_state_samples": 0,
            "sampling": "regular",
            **overrides,
        }

    def _temporal_profile(self, series_count: int, points: int) -> dict[str, Any]:
        context = self._temporal_context(series_count=series_count, points=points)
        profile = _profile(
            f"s{series_count}_t{points}",
            runtime_points=[{**_runtime_point(), "columns": 16}],
        )
        profile["benchmark_config"]["input_profile"].update(
            {
                "temporal": {
                    key: context[key]
                    for key in (
                        "schema_version",
                        "time_basis",
                        "time_unit",
                        "sampling_design",
                    )
                },
                "temporal_fixture": {
                    key: context[key]
                    for key in (
                        "series_count",
                        "timepoints_per_series",
                        "steady_state_samples",
                        "sampling",
                    )
                },
            }
        )
        return profile

    def test_temporal_profiles_with_equal_total_columns_keep_series_geometry_separate(
        self,
    ) -> None:
        toolspec = self._toolspec()
        toolspec["temporal_requirements"] = {
            "required": True,
            "sampling_designs": ["longitudinal"],
            "observation_types": ["time_series"],
        }
        profiles = [
            self._temporal_profile(series, points)
            for series, points in ((4, 4), (2, 8), (1, 16))
        ]
        for series, points in ((4, 4), (2, 8), (1, 16)):
            with self.subTest(series=series, points=points):
                selected, metadata, warnings = _select_cost_profile(
                    tool_id="temporal",
                    toolspec=toolspec,
                    cost_payload={"profiles": profiles},
                    execution_mode="global",
                    extras_present=set(),
                    resolved_params={"limit": 50},
                    logical_group_count=0,
                    genes=10,
                    columns=16,
                    temporal_cost_context=self._temporal_context(
                        series_count=series, points=points
                    ),
                )
                self.assertEqual(selected["profile_id"], f"s{series}_t{points}")
                self.assertEqual(metadata["temporal_context"]["series_count"], series)
                self.assertEqual(warnings, [])

    def test_temporal_semantic_mismatch_or_unknown_shape_uses_explicit_fallback(
        self,
    ) -> None:
        toolspec = self._toolspec()
        toolspec["temporal_requirements"] = {
            "required": True,
            "sampling_designs": ["longitudinal"],
            "observation_types": ["time_series"],
        }
        cases = [
            None,
            self._temporal_context(schema_version="different-schema"),
            self._temporal_context(sampling="irregular"),
            self._temporal_context(sampling_design="independent_samples"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            for context in cases:
                with self.subTest(context=context):
                    modes, warnings = _estimate_tool_mode_options(
                        tool_id="temporal",
                        run_id="temporal",
                        toolspec=toolspec,
                        cost_profile={"profiles": [self._temporal_profile(4, 4)]},
                        execution_mode="global",
                        resolved_params={"limit": 50},
                        extras_present=set(),
                        logical_group_count=0,
                        dataset=self._dataset(Path(tmp), extras={}, columns=16),
                        max_cores=2,
                        max_ram_gb=8,
                        output_dir="tools/temporal",
                        temporal_cost_context=context,
                    )
                    self.assertEqual(
                        modes[0].eta_source, "fallback_no_matching_cost_profile"
                    )
                    self.assertTrue(
                        any("temporal geometry" in warning for warning in warnings)
                    )
                    self.assertEqual(
                        modes[0].eta_provenance["rejected_profile"][
                            "rejected_temporal_profiles"
                        ],
                        ["s4_t4"],
                    )

    def test_temporal_context_declines_inconsistent_observation_totals(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            context = self._temporal_context(series_count=2, points=4)
            dataset = self._dataset(Path(tmp), extras={}, columns=8)
            summary = {
                **context,
                "status": "ok",
                "columns": 8,
                "observations": 8,
                "series": [
                    {
                        "series_id": str(index),
                        "timepoints": [0, 1, 2, 3],
                        "regular": True,
                        "observations_per_timepoint": [1, 1, 1, 1],
                    }
                    for index in range(2)
                ],
            }
            summary["observations_by_column"] = {
                f"c{index}": {
                    "observation_type": "time_series",
                    "observation_id": f"obs{index}",
                }
                for index in range(8)
            }
            self.assertEqual(
                _temporal_cost_context(dataset=dataset, temporal_summary=summary),
                context,
            )
            self.assertIsNone(
                _temporal_cost_context(
                    dataset=dataset, temporal_summary={**summary, "columns": 4}
                )
            )
            summary["series"][0]["timepoints"] = [0, 1, 2]
            self.assertIsNone(
                _temporal_cost_context(dataset=dataset, temporal_summary=summary)
            )

    def test_heterogeneous_profiles_match_course_lengths_and_sampling(self) -> None:
        toolspec = self._toolspec()
        toolspec["temporal_requirements"] = {
            "required": True,
            "sampling_designs": ["longitudinal"],
            "observation_types": ["time_series"],
        }
        profile = self._temporal_profile(2, 10)
        geometry = profile["benchmark_config"]["input_profile"]["temporal_fixture"]
        geometry.update(
            sampling="mixed",
            series_lengths=[10, 6],
            series_sampling=["irregular", "regular"],
        )
        context = self._temporal_context(
            series_count=2,
            points=10,
            sampling="mixed",
            series_lengths=[6, 10],
            series_sampling=["regular", "irregular"],
        )
        kwargs = dict(
            tool_id="temporal",
            toolspec=toolspec,
            cost_payload={"profiles": [profile]},
            execution_mode="global",
            extras_present=set(),
            resolved_params={"limit": 50},
            logical_group_count=0,
            genes=10,
            columns=16,
        )
        selected, metadata, _ = _select_cost_profile(
            temporal_cost_context=context, **kwargs
        )
        self.assertIsNotNone(selected)
        self.assertEqual(
            metadata["dimensions"], {"genes": 10, "steady_state_samples": 0}
        )
        selected, _, _ = _select_cost_profile(
            temporal_cost_context={
                **context,
                "timepoints_per_series": 9,
                "series_lengths": [7, 9],
            },
            **kwargs,
        )
        self.assertIsNone(selected)

    def test_rep_fixture_uses_verified_tf_count_without_a_synthetic_policy(
        self,
    ) -> None:
        profile = _profile("representative", extras=["tf_list"], optional=["tf_list"])
        inputs = profile["benchmark_config"]["input_profile"]
        inputs["tf_count_policy"] = "checksum-pinned fixture"
        profile["runtime_points"][0]["feature_vector"] = {"tf_count": 5}

        selected, metadata, warnings = _select_cost_profile(
            tool_id="genie3",
            toolspec=self._toolspec(),
            cost_payload={"profiles": [profile]},
            execution_mode="global",
            extras_present={"tf_list"},
            tf_count=8,
            resolved_params={"limit": 50},
            logical_group_count=0,
            genes=10,
            columns=5,
        )

        self.assertEqual(warnings, [])
        self.assertEqual(metadata["dimensions"]["tf_fraction"], 0.8)
        self.assertEqual(
            selected["runtime_points"][0]["dimensions"]["tf_fraction"], 0.5
        )

    def test_temporal_profile_cannot_claim_points_with_different_actual_columns(
        self,
    ) -> None:
        toolspec = self._toolspec()
        toolspec["temporal_requirements"] = {
            "required": True,
            "sampling_designs": ["longitudinal"],
            "observation_types": ["time_series"],
        }
        profile = self._temporal_profile(4, 4)
        profile["runtime_points"][0]["columns"] = 32
        selected, _, warnings = _select_cost_profile(
            tool_id="temporal",
            toolspec=toolspec,
            cost_payload={"profiles": [profile]},
            execution_mode="global",
            extras_present=set(),
            resolved_params={"limit": 50},
            logical_group_count=0,
            genes=10,
            columns=16,
            temporal_cost_context=self._temporal_context(),
        )
        self.assertIsNone(selected)
        self.assertTrue(any("temporal geometry" in warning for warning in warnings))

    def _dataset(
        self,
        tmp: Path,
        *,
        extras: dict[str, Path | None],
        genes: int = 10,
        columns: int = 5,
    ) -> DatasetContext:
        expression = tmp / "expression.tsv"
        expression.write_text("gene\tS1\tS2\nG1\t1\t2\n", encoding="utf-8")
        return DatasetContext(
            dataset_id="toy",
            column_kind="samples",
            expression_profile="mixed",
            taxonomic_group="animal",
            ncbi_taxon_id=9606,
            genes=genes,
            columns=columns,
            expression_matrix_path=expression,
            extras=extras,
        )

    def _toolspec(self) -> dict[str, Any]:
        return {
            "id": "genie3",
            "docker_image": "example/genie3:latest",
            "runtime_resources": {
                "threading": {
                    "supported": True,
                    "default_threads": 2,
                    "max_threads": 4,
                    "upstream_mapping": "Wrapper maps --threads to upstream n_jobs.",
                }
            },
            "extra_inputs": {
                "required": [],
                "optional": [
                    {
                        "input": "tf_list",
                        "usage": "restrict TFs",
                        "delivery": "runtime",
                    }
                ],
                "conditional_required": [
                    {
                        "input": "groups",
                        "execution": "mode",
                        "op": "eq",
                        "value": "group_emulated",
                        "usage": "split by groups",
                        "message": "groups is required for group-emulated execution",
                        "delivery": "orchestration_only",
                    }
                ],
            },
        }

    def test_fallback_without_cost_uses_toolspec_default_threads(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=None,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=8,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(warnings, [])
        self.assertEqual(modes[0].eta_source, "fallback_no_cost")
        self.assertEqual(modes[0].threads, 2)

    def test_unprofiled_memory_is_a_fair_machine_relative_slot(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=None,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=120,
                max_ram_gb=960.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(warnings, [])
        self.assertEqual(modes[0].ram_gb, 16.0)
        self.assertEqual(
            modes[0].eta_provenance["ram_allocation_source"],
            "machine_relative_unprofiled_slot",
        )

    def test_large_dataset_does_not_extrapolate_profiled_memory_limit(self) -> None:
        cost_payload = {"profiles": [_profile("global_default")]}

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}, genes=3_000, columns=3_000),
                max_cores=120,
                max_ram_gb=960.0,
                output_dir="tools/genie3_01",
            )

        self.assertTrue(any("exceed the measured" in warning for warning in warnings))
        self.assertEqual(modes[0].ram_gb, 8.0)
        cost_profile = modes[0].eta_provenance["cost_profile"]
        self.assertTrue(cost_profile["outside_profile_size_envelope"])
        self.assertEqual(
            cost_profile["ram_allocation_source"],
            "machine_relative_unprofiled_slot",
        )

    def test_profiled_memory_is_retained_inside_measured_size_envelope(self) -> None:
        cost_payload = {"profiles": [_profile("global_default")]}

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=120,
                max_ram_gb=960.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(warnings, [])
        self.assertEqual(modes[0].ram_gb, 1.0)
        self.assertEqual(
            modes[0].eta_provenance["cost_profile"]["ram_allocation_source"],
            "measured_cost_point",
        )

    def test_outside_envelope_memory_follows_each_candidate_threads(self) -> None:
        cost_payload = {
            "profiles": [
                _profile(
                    "global_default",
                    runtime_points=[
                        _runtime_point(8.0, threads=1),
                        _runtime_point(4.0, threads=2),
                        _runtime_point(2.0, threads=4),
                    ],
                )
            ]
        }
        with tempfile.TemporaryDirectory() as tmp:
            modes, _warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}, genes=30, columns=30),
                max_cores=8,
                max_ram_gb=64.0,
                output_dir="tools/genie3_01",
            )
        self.assertEqual(
            {mode.threads: mode.ram_gb for mode in modes},
            {1: 8.0, 2: 16.0, 4: 32.0},
        )

    def test_null_intrinsic_maximum_accepts_exact_host_bounded_threads(self) -> None:
        toolspec = self._toolspec()
        toolspec["runtime_resources"]["threading"]["max_threads"] = None

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="unbounded_01",
                run_id="unbounded_01",
                toolspec=toolspec,
                cost_profile=None,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=64,
                max_ram_gb=4.0,
                output_dir="tools/unbounded_01",
                requested_threads=60,
            )

        self.assertEqual(warnings, [])
        self.assertEqual(modes[0].threads, 60)
        self.assertEqual(modes[0].eta_source, "fallback_no_cost")

    def test_exact_ram_overrides_external_fallback_allocation(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="custom_spathi_01",
                run_id="spathi_01",
                toolspec=self._toolspec(),
                cost_profile=None,
                execution_mode="global",
                resolved_params={},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=8,
                max_ram_gb=64.0,
                output_dir="tools/spathi_01",
                requested_threads=2,
                requested_ram_gb=48.0,
            )

        self.assertEqual(warnings, [])
        self.assertEqual(modes[0].threads, 2)
        self.assertEqual(modes[0].ram_gb, 48.0)

    def test_exact_ram_must_fit_global_planner_budget(self) -> None:
        with (
            tempfile.TemporaryDirectory() as tmp,
            self.assertRaisesRegex(ValueError, "outside max_ram_gb"),
        ):
            _estimate_tool_mode_options(
                tool_id="custom_spathi_01",
                run_id="spathi_01",
                toolspec=self._toolspec(),
                cost_profile=None,
                execution_mode="global",
                resolved_params={},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=8,
                max_ram_gb=32.0,
                output_dir="tools/spathi_01",
                requested_ram_gb=48.0,
            )

    def test_cost_points_above_toolspec_max_threads_are_ignored(self) -> None:
        cost_payload = {
            "profiles": [
                _profile(
                    "global_default",
                    runtime_points=[
                        _runtime_point(seconds=1.0, threads=8),
                        _runtime_point(seconds=5.0, threads=2),
                    ],
                )
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=8,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertTrue(any("incompatible" in warning for warning in warnings))
        self.assertEqual(modes[0].eta_source, "cost_profile")
        self.assertEqual(modes[0].threads, 2)

    def test_unsupported_threading_never_plans_more_than_one_thread(self) -> None:
        toolspec = self._toolspec()
        toolspec["runtime_resources"]["threading"] = {
            "supported": False,
            "default_threads": 1,
            "max_threads": 1,
            "upstream_mapping": "No upstream parallel runtime control.",
        }
        cost_payload = {
            "profiles": [
                _profile(
                    "global_default",
                    runtime_points=[_runtime_point(seconds=1.0, threads=2)],
                )
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="serial_tool_01",
                run_id="serial_tool_01",
                toolspec=toolspec,
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=8,
                max_ram_gb=4.0,
                output_dir="tools/serial_tool_01",
            )

        self.assertTrue(any("incompatible" in warning for warning in warnings))
        self.assertEqual(modes[0].eta_source, "fallback_no_usable_runtime_point")
        self.assertEqual(modes[0].threads, 1)

    def test_selects_profile_without_optional_inputs_when_manifest_lacks_them(
        self,
    ) -> None:
        cost_payload = {
            "profiles": [
                _profile("global_default", extras=[], seconds=20.0),
                _profile(
                    "global_tf_list",
                    extras=["tf_list"],
                    optional=["tf_list"],
                    seconds=1.0,
                ),
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(warnings, [])
        self.assertEqual(
            modes[0].eta_provenance["cost_profile"]["profile_id"],
            "global_default",
        )
        self.assertEqual(modes[0].eta_seconds, 20.0)
        self.assertEqual(
            modes[0].eta_provenance["cost_profile"]["estimation_policy"],
            "cost_profile_v3",
        )
        self.assertEqual(
            modes[0].eta_provenance["cost_profile"]["uncertainty_components"][
                "sample_count_penalty"
            ],
            0.0,
        )

    def test_selects_exact_optional_input_profile_when_manifest_provides_it(
        self,
    ) -> None:
        cost_payload = {
            "profiles": [
                _profile("global_default", extras=[], seconds=20.0),
                _profile(
                    "global_tf_list",
                    extras=["tf_list"],
                    optional=["tf_list"],
                    seconds=1.0,
                ),
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            tf_path = Path(tmp) / "tf_list.txt"
            tf_path.write_text("G1\nG2\nG3\n", encoding="utf-8")
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present={"tf_list"},
                tf_count=3,
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={"tf_list": tf_path}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(warnings, [])
        self.assertEqual(
            modes[0].eta_provenance["cost_profile"]["profile_id"],
            "global_tf_list",
        )

    def test_selects_group_native_profile_for_native_grouped_mode(self) -> None:
        cost_payload = {
            "profiles": [
                _profile("global_default", mode="global", seconds=20.0),
                _profile(
                    "group_native_groups_2",
                    mode="group_native",
                    group_count=2,
                    seconds=3.0,
                ),
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="native_tool_01",
                run_id="native_tool_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="group_native",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=2,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/native_tool_01",
            )

        self.assertEqual(warnings, [])
        cost_profile = modes[0].eta_provenance["cost_profile"]
        self.assertEqual(cost_profile["profile_id"], "group_native_groups_2")
        self.assertEqual(cost_profile["profile_execution_mode"], "group_native")
        self.assertEqual(modes[0].eta_seconds, 3.0)

    def test_group_emulated_child_reuses_global_cost_profile(self) -> None:
        cost_payload = {
            "profiles": [
                _profile(
                    "global_default",
                    seconds=3.0,
                )
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            groups_path = Path(tmp) / "groups.tsv"
            groups_path.write_text("sample\tcluster\nS1\ts1\n", encoding="utf-8")
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01__group_01_s1",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present={"groups"},
                logical_group_count=None,
                dataset=self._dataset(Path(tmp), extras={"groups": groups_path}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01/subruns/01_s1",
                group_label="s1",
            )

        self.assertEqual(warnings, [])
        cost_profile = modes[0].eta_provenance["cost_profile"]
        self.assertEqual(cost_profile["profile_id"], "global_default")
        self.assertEqual(cost_profile["raw_size_scale"], 1.0)
        self.assertEqual(cost_profile["size_scale_floor"], 0.75)
        self.assertEqual(cost_profile["uncertainty_penalty"], 1.0)

    def test_approximate_profile_does_not_downscale_from_larger_runtime_point(
        self,
    ) -> None:
        larger_point = _runtime_point(seconds=2.0, threads=1)
        larger_point["genes"] = 20
        larger_point["columns"] = 10
        cost_payload = {
            "profiles": [
                _profile(
                    "global_limit_10",
                    seconds=2.0,
                    resolved_params={"limit": 10},
                    cost_relevant_params=["limit"],
                    runtime_points=[larger_point],
                )
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertTrue(any("cost-relevant parameter" in w for w in warnings))
        self.assertEqual(modes[0].eta_source, "fallback_no_matching_cost_profile")
        self.assertFalse(modes[0].eta_provenance["calibrated"])
        self.assertEqual(
            modes[0].eta_provenance["rejected_profile"]["profile_id"], "global_limit_10"
        )

    def test_only_cost_relevant_params_affect_profile_matching(self) -> None:
        cost_payload = {
            "profiles": [
                _profile(
                    "limit_10",
                    seconds=1.0,
                    resolved_params={"limit": 10, "seed": 111},
                    cost_relevant_params=["limit"],
                ),
                _profile(
                    "limit_50",
                    seconds=5.0,
                    resolved_params={"limit": 50, "seed": 111},
                    cost_relevant_params=["limit"],
                ),
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50, "seed": 999},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertFalse(
            any("cost-relevant parameter" in warning for warning in warnings)
        )
        cost_profile = modes[0].eta_provenance["cost_profile"]
        self.assertEqual(cost_profile["profile_id"], "limit_50")
        self.assertEqual(cost_profile["cost_relevant_params"], ["limit"])
        self.assertEqual(cost_profile["cost_relevant_values"], {"limit": 50})
        self.assertEqual(
            cost_profile["planned_cost_relevant_values"],
            {"limit": 50},
        )

    def test_fallback_records_warning_when_no_execution_mode_profile_matches(
        self,
    ) -> None:
        cost_payload = {"profiles": [_profile("global_default", mode="global")]}

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="native_tool_01",
                run_id="native_tool_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="group_native",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=2,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/native_tool_01",
            )

        self.assertEqual(modes[0].eta_source, "fallback_no_matching_cost_profile")
        self.assertTrue(any("no profile for execution.mode" in w for w in warnings))
        self.assertIn(
            "no profile for execution.mode",
            modes[0].eta_provenance["warnings"][0],
        )

    def test_profile_requiring_absent_optional_input_is_not_used(self) -> None:
        cost_payload = {
            "profiles": [
                _profile(
                    "global_tf_list",
                    extras=["tf_list"],
                    optional=["tf_list"],
                    seconds=1.0,
                )
            ]
        }

        with tempfile.TemporaryDirectory() as tmp:
            modes, warnings = _estimate_tool_mode_options(
                tool_id="genie3_01",
                run_id="genie3_01",
                toolspec=self._toolspec(),
                cost_profile=cost_payload,
                execution_mode="global",
                resolved_params={"limit": 50},
                extras_present=set(),
                logical_group_count=0,
                dataset=self._dataset(Path(tmp), extras={}),
                max_cores=2,
                max_ram_gb=4.0,
                output_dir="tools/genie3_01",
            )

        self.assertEqual(modes[0].eta_source, "fallback_no_matching_cost_profile")
        self.assertTrue(any("none are compatible" in warning for warning in warnings))


if __name__ == "__main__":
    unittest.main()
