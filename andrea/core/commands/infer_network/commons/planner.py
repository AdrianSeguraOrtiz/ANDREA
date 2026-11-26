"""Resource estimation and wave planning helpers."""

from __future__ import annotations

import math
import multiprocessing
from dataclasses import replace
from pathlib import Path
from typing import Any, Optional

from andrea.core.shared.json_io import load_json_object as _load_json_object

from .cost_inputs import (
    benchmark_series,
    benchmark_temporal_columns,
    benchmark_tf_count,
    tf_list_cardinality,
)
from .cost_interpolation import estimate_scale
from .shared import DatasetContext, PlanWave, ToolPlanItem
from .threading import (
    default_threads_for_limits,
    resolve_tool_threading,
    thread_count_allowed_by_tool,
)
from .tools import _resolve_runtime_extra_input_keys

ETA_ESTIMATION_POLICY_VERSION = "cost_profile_v3"
MIN_EXACT_PROFILE_SIZE_SCALE = 0.75
MIN_APPROX_PROFILE_SIZE_SCALE = 1.0
MINIMUM_UNPROFILED_RAM_GB = 4.0
_GIB = 1024**3


def _unprofiled_ram_gb(*, threads: int, max_cores: int, max_ram_gb: float) -> float:
    """Budget unprofiled memory in proportion to the task's assigned CPU quota.

    A successful cost point records the container limit used by that tiny
    benchmark; it is not a memory model that can safely be extrapolated to a
    much larger matrix.  Use the same share of the available memory as the
    task's share of the CPU budget, subject to a minimum allocation.  This is
    a scheduling budget, not a prediction of the task's memory requirements.
    The minimum can make memory, rather than CPU, limit concurrency.
    """

    fair_share = float(max_ram_gb) * int(threads) / int(max_cores)
    minimum = min(float(max_ram_gb), MINIMUM_UNPROFILED_RAM_GB)
    allocation = min(float(max_ram_gb), max(minimum, fair_share))
    # Whole-byte limits avoid a sum such as eight 7.85 GiB slots exceeding
    # 62.8 GiB by floating-point roundoff during wave construction.
    return math.floor(allocation * _GIB) / _GIB


def _outside_profile_size_envelope(
    *, points: list[dict[str, Any]], genes: int, columns: int
) -> bool:
    """Return whether either dataset axis exceeds every measured cost point."""

    if not points:
        return True
    max_genes = max(max(1, int(point.get("genes", 1))) for point in points)
    max_columns = max(max(1, int(point.get("columns", 1))) for point in points)
    return int(genes) > max_genes or int(columns) > max_columns


def _load_tool_cost_profile(
    *,
    tools_root: Path,
    tool_id: str,
) -> tuple[Optional[dict[str, Any]], list[str]]:
    """Load optional per-tool cost profile from cost.json used for planning."""
    warnings: list[str] = []
    cost_path = tools_root / tool_id / "cost.json"
    if not cost_path.exists():
        warnings.append(
            f"[{tool_id}] no cost.json found in catalog; cost is unknown and fallback estimation will be used."
        )
        return None, warnings
    if not cost_path.is_file():
        warnings.append(
            f"[{tool_id}] cost.json path is not a file and will be ignored: {cost_path}; "
            "fallback estimation will be used."
        )
        return None, warnings

    try:
        return _load_json_object(cost_path, f"cost[{tool_id}]"), warnings
    except ValueError as exc:
        warnings.append(
            f"[{tool_id}] invalid cost.json ignored ({exc}); fallback estimation will be used."
        )
        return None, warnings


def _nearest_runtime_point(
    *,
    points: list[dict[str, Any]],
    genes: int,
    columns: int,
    threads: int,
    ram_gb: float,
    dimensions: dict[str, float] | None = None,
) -> Optional[dict[str, Any]]:
    same_resource = [
        p
        for p in points
        if int(p.get("threads", -1)) == int(threads)
        and float(p.get("ram_gb", -1.0)) == float(ram_gb)
    ]
    if not same_resource:
        same_resource = [
            p for p in points if int(p.get("threads", -1)) == threads
        ] or points
    if not same_resource:
        return None

    def score(point: dict[str, Any]) -> float:
        if dimensions is not None:
            measured = point["dimensions"]
            return sum(
                abs(math.log1p(value) - math.log1p(measured[axis]))
                for axis, value in dimensions.items()
            )
        pg = max(1, int(point.get("genes", 1)))
        pc = max(1, int(point.get("columns", 1)))
        # Log-distance is more stable across scale differences.
        return abs(math.log(genes / pg)) + abs(math.log(columns / pc))

    return min(same_resource, key=score)


def _measured_size_scale(
    *,
    points: list[dict[str, Any]],
    nearest: dict[str, Any],
    genes: int,
    columns: int,
    threads: int,
    ram_gb: float,
    dimensions: dict[str, float] | None = None,
) -> tuple[float, dict[str, Any]]:
    """Apply the common empirical model to the run's independent size axes."""
    return estimate_scale(
        points=points,
        nearest=nearest,
        target_dimensions=(
            dimensions
            if dimensions is not None
            else {
                "genes": genes,
                "columns": columns,
            }
        ),
        point_dimensions=lambda point: point.get(
            "dimensions",
            {
                "genes": point["genes"],
                "columns": point["columns"],
            },
        ),
        threads=threads,
        ram_gb=ram_gb,
        min_heuristic_scale=MIN_EXACT_PROFILE_SIZE_SCALE,
    )


def _flatten_param_values(value: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(value, dict):
        return {prefix: value} if prefix else {}
    out: dict[str, Any] = {}
    for key, child in value.items():
        child_key = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(child, dict):
            out.update(_flatten_param_values(child, child_key))
        else:
            out[child_key] = child
    return out


def _profile_config(profile: dict[str, Any]) -> dict[str, Any]:
    benchmark_config = profile.get("benchmark_config", {})
    return benchmark_config if isinstance(benchmark_config, dict) else {}


def _profile_execution(profile: dict[str, Any]) -> dict[str, Any]:
    execution_profile = _profile_config(profile).get("execution_profile", {})
    return execution_profile if isinstance(execution_profile, dict) else {}


def _profile_inputs(profile: dict[str, Any]) -> dict[str, Any]:
    input_profile = _profile_config(profile).get("input_profile", {})
    return input_profile if isinstance(input_profile, dict) else {}


def _temporal_cost_context(
    *,
    dataset: DatasetContext,
    temporal_summary: dict[str, Any] | None,
    observation_types: list[str] | None = None,
) -> dict[str, Any] | None:
    """Describe the finite temporal geometry supported by current cost profiles.

    The summary comes from canonical semantic validation, once per plan.
    Heterogeneous schedules match per-course lengths and sampling classes.
    """
    temporal = temporal_summary
    if not isinstance(temporal_summary, dict):
        return None
    from andrea.core.shared.bulk_temporal import select_temporal_observations

    try:
        selection = select_temporal_observations(
            temporal_summary, observation_types or ["time_series", "steady_state"]
        )
    except (ValueError, KeyError, TypeError):
        return None
    series = temporal_summary.get("series")
    if (
        temporal_summary.get("status") != "ok"
        or not isinstance(series, list)
        or not series
        or temporal_summary.get("columns") != dataset.columns
        or selection["observations"] != selection["columns"]
    ):
        return None
    if any(
        any(count != 1 for count in item["observations_per_timepoint"])
        for item in series
    ):
        return None
    shape = sorted(
        (len(item["timepoints"]), "regular" if item["regular"] else "irregular")
        for item in series
    )
    stationary = len(selection["steady_state_columns"])
    if sum(length for length, _ in shape) + stationary != selection["columns"]:
        return None
    return {
        "schema_version": temporal["schema_version"],
        "time_basis": temporal["time_basis"],
        "time_unit": temporal["time_unit"],
        "sampling_design": temporal["sampling_design"],
        **_temporal_shape(shape),
        "steady_state_samples": stationary,
    }


def _temporal_shape(series: list[tuple[int, str]]) -> dict[str, Any]:
    lengths, classes = zip(*series)
    return {
        "series_count": len(series),
        "timepoints_per_series": max(lengths),
        "sampling": classes[0] if len(set(classes)) == 1 else "mixed",
        **(
            {"series_lengths": list(lengths), "series_sampling": list(classes)}
            if len(set(series)) > 1
            else {}
        ),
    }


def _profile_temporal_cost_context(
    input_profile: dict[str, Any]
) -> dict[str, Any] | None:
    temporal = input_profile.get("temporal")
    geometry = input_profile.get("temporal_fixture")
    if not isinstance(temporal, dict) or not isinstance(geometry, dict):
        return None
    dimensions = {
        "series_count": geometry.get("series_count"),
        "timepoints_per_series": geometry.get("timepoints_per_series"),
        "steady_state_samples": geometry.get("steady_state_samples", 0),
    }
    if any(
        type(value) is not int or value < (0 if key == "steady_state_samples" else 1)
        for key, value in dimensions.items()
    ):
        return None
    try:
        shape = _temporal_shape(sorted(benchmark_series(geometry)))
    except ValueError:
        return None
    return {
        **{
            key: temporal.get(key)
            for key in (
                "schema_version",
                "time_basis",
                "time_unit",
                "sampling_design",
            )
        },
        **shape,
        "steady_state_samples": dimensions["steady_state_samples"],
    }


def _runtime_dimensions(
    genes: int,
    columns: int,
    temporal: dict[str, Any] | None,
    tf_count: int | None = None,
) -> dict[str, float]:
    features = {"genes": genes}
    if tf_count is not None:
        features["tf_fraction"] = tf_count / genes
    if temporal is None:
        return {**features, "columns": columns}
    if "series_lengths" in temporal:
        return {**features, "steady_state_samples": temporal["steady_state_samples"]}
    # Columns and transitions are derived from these independent axes.
    return {
        **features,
        **{
            key: temporal[key]
            for key in ("series_count", "timepoints_per_series", "steady_state_samples")
        },
    }


def _measured_tf_count(point: dict[str, Any], policy: str | None) -> int | None:
    genes = int(point["genes"])
    features = point.get("feature_vector", {})
    if isinstance(features, dict) and "tf_count" in features:
        count = features["tf_count"]
        return count if type(count) is int and 1 <= count <= genes else None
    return benchmark_tf_count(genes, policy)


def _cost_profile_branch(profile: dict[str, Any]) -> dict[str, Any]:
    """Identify workload semantics independently of numeric fixture geometry."""
    inputs = {
        key: value
        for key, value in _profile_inputs(profile).items()
        if key not in {"temporal", "temporal_fixture", "tf_count_policy", "notes"}
    }
    return {
        "inputs": inputs,
        "execution": _profile_execution(profile),
        "params": {
            key: _profile_cost_relevant_values(profile).get(key)
            for key in _profile_cost_relevant_params(profile)
        },
    }


def _profile_params_profile(profile: dict[str, Any]) -> dict[str, Any]:
    params_profile = _profile_config(profile).get("params_profile", {})
    return params_profile if isinstance(params_profile, dict) else {}


def _profile_cost_relevant_params(profile: dict[str, Any]) -> list[str]:
    raw = _profile_params_profile(profile).get("cost_relevant_params", [])
    if not isinstance(raw, list):
        return []
    return [
        str(item).strip()
        for item in raw
        if isinstance(item, str)
        and str(item).strip()
        and str(item).rsplit(".", 1)[-1] not in {"seed", "random_seed", "random_state"}
    ]


def _profile_cost_relevant_values(profile: dict[str, Any]) -> dict[str, Any]:
    raw = _profile_params_profile(profile).get("cost_relevant_values", {})
    return raw if isinstance(raw, dict) else {}


def _string_set(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {
        str(item).strip() for item in value if isinstance(item, str) and item.strip()
    }


def _runtime_points(profile: dict[str, Any]) -> list[dict[str, Any]]:
    raw_points = profile.get("runtime_points", [])
    if not isinstance(raw_points, list):
        return []
    return [point for point in raw_points if isinstance(point, dict)]


def _inference_cost_features(
    *,
    execution_mode: str,
    dataset: DatasetContext,
    extras_present: set[str],
    logical_group_count: Optional[int],
) -> dict[str, Any]:
    n_columns = int(dataset.columns)
    n_cells = int(dataset.columns) if dataset.column_kind == "cells" else 0
    n_genes = int(dataset.genes)
    n_groups = int(logical_group_count or 0)
    if execution_mode == "column_native":
        expected_contexts = max(1, n_columns)
    elif execution_mode == "group_native":
        expected_contexts = max(1, n_groups)
    else:
        expected_contexts = 1
    aggregation_step = "none"
    return {
        "execution_mode": execution_mode,
        "column_kind": dataset.column_kind,
        "expression_profile": dataset.expression_profile,
        "n_columns": n_columns,
        "n_cells": n_cells,
        "n_genes": n_genes,
        "n_groups": n_groups,
        "expected_contexts": int(expected_contexts),
        "expected_dense_edges": int(n_columns * n_genes * max(0, n_genes - 1)),
        "has_tf_list": "tf_list" in extras_present,
        "output_density_class": (
            "dense" if execution_mode == "column_native" else "sparse"
        ),
        "aggregation_step": aggregation_step,
    }


def _valid_runtime_points(profile: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        p
        for p in _runtime_points(profile)
        if p.get("status") in {"ok", "partial"}
        and isinstance(p.get("seconds_p50"), (int, float))
        and isinstance(p.get("seconds_p90"), (int, float))
        and isinstance(p.get("threads"), int)
        and isinstance(p.get("ram_gb"), (int, float))
        and int(p.get("threads")) >= 1
        and float(p.get("ram_gb")) > 0
    ]


def _param_difference_count(
    *,
    planned_params: dict[str, Any],
    profile_cost_relevant_values: dict[str, Any],
    cost_relevant_params: list[str],
) -> int:
    if not cost_relevant_params:
        return 0
    planned_flat = _flatten_param_values(planned_params)
    return sum(
        1
        for key in cost_relevant_params
        if planned_flat.get(key) != profile_cost_relevant_values.get(key)
    )


def _planned_cost_relevant_values(
    *,
    planned_params: dict[str, Any],
    cost_relevant_params: list[str],
) -> dict[str, Any]:
    planned_flat = _flatten_param_values(planned_params)
    return {key: planned_flat.get(key) for key in cost_relevant_params}


def _numeric_cost_param_penalty(*, planned: Any, profiled: Any) -> float:
    if planned == profiled:
        return 0.0
    if (
        isinstance(planned, bool)
        or isinstance(profiled, bool)
        or not isinstance(planned, (int, float))
        or not isinstance(profiled, (int, float))
    ):
        return 0.25

    planned_num = float(planned)
    profiled_num = float(profiled)
    if planned_num == profiled_num:
        return 0.0

    # Sentinel-style values such as -1 often mean "use all available items" and
    # can be much more expensive than the bounded benchmark profile.
    if (planned_num < 0 <= profiled_num) or (profiled_num < 0 <= planned_num):
        return 0.85

    min_abs = min(abs(planned_num), abs(profiled_num))
    max_abs = max(abs(planned_num), abs(profiled_num))
    if min_abs == 0:
        return 0.45

    ratio = max_abs / min_abs
    return min(0.95, 0.20 + (0.14 * math.log2(max(1.0, ratio))))


def _cost_param_uncertainty(
    *,
    profile_match: dict[str, Any],
) -> tuple[float, list[dict[str, Any]]]:
    profile_values = profile_match.get("cost_relevant_values", {})
    planned_values = profile_match.get("planned_cost_relevant_values", {})
    cost_relevant_params = profile_match.get("cost_relevant_params", [])
    if not isinstance(profile_values, dict) or not isinstance(planned_values, dict):
        return 0.0, []
    if not isinstance(cost_relevant_params, list):
        return 0.0, []

    total = 0.0
    details: list[dict[str, Any]] = []
    for key in cost_relevant_params:
        if not isinstance(key, str):
            continue
        planned = planned_values.get(key)
        profiled = profile_values.get(key)
        if planned == profiled:
            continue
        penalty = _numeric_cost_param_penalty(planned=planned, profiled=profiled)
        total += penalty
        details.append(
            {
                "param": key,
                "planned": planned,
                "profiled": profiled,
                "penalty": round(float(penalty), 6),
            }
        )
    return total, details


def _runtime_point_sample_penalty(point: dict[str, Any]) -> float:
    repeats_total = int(point.get("repeats_total", 0) or 0)
    if repeats_total <= 0:
        return 0.35
    if repeats_total == 1:
        return 0.20
    if repeats_total == 2:
        return 0.10
    return 0.0


def _cost_profile_uncertainty_penalty(
    *,
    profile_match: dict[str, Any],
    nearest: dict[str, Any],
    size_exact: bool,
    resource_exact: bool,
) -> tuple[float, dict[str, Any]]:
    missing_inputs = profile_match.get("extra_inputs_missing_from_profile", [])
    missing_input_count = len(missing_inputs) if isinstance(missing_inputs, list) else 0
    group_distance = int(profile_match.get("group_distance") or 0)

    param_penalty, param_details = _cost_param_uncertainty(profile_match=profile_match)
    components = {
        "extra_input_penalty": round(float(0.25 * missing_input_count), 6),
        "param_penalty": round(float(param_penalty), 6),
        "param_details": param_details,
        "group_penalty": round(float(min(1.40, 0.35 * group_distance)), 6),
        "nearest_size_penalty": 0.10 if not size_exact else 0.0,
        "nearest_resource_penalty": 0.05 if not resource_exact else 0.0,
        "sample_count_penalty": round(float(_runtime_point_sample_penalty(nearest)), 6),
    }
    additive = (
        components["extra_input_penalty"]
        + components["param_penalty"]
        + components["group_penalty"]
        + components["nearest_size_penalty"]
        + components["nearest_resource_penalty"]
        + components["sample_count_penalty"]
    )
    multiplier = min(5.0, max(1.0, 1.0 + additive))
    return multiplier, components


def _profile_match_is_approximate(profile_match: dict[str, Any]) -> bool:
    return (
        bool(profile_match.get("extra_inputs_missing_from_profile"))
        or int(profile_match.get("param_difference_count") or 0) > 0
        or int(profile_match.get("group_distance") or 0) > 0
    )


def _cost_profile_match_quality(
    *,
    extra_inputs_missing_from_profile: set[str],
    param_difference_count: int,
    group_distance: int,
) -> str:
    input_quality = (
        "exact_inputs" if not extra_inputs_missing_from_profile else "approx_inputs"
    )
    params_quality = "exact_params" if param_difference_count == 0 else "approx_params"
    group_quality = "exact_groups" if group_distance == 0 else "approx_groups"
    return f"exact_mode_{input_quality}_{params_quality}_{group_quality}"


def _select_cost_profile(
    *,
    tool_id: str,
    toolspec: dict[str, Any],
    cost_payload: dict[str, Any],
    execution_mode: str,
    extras_present: set[str],
    resolved_params: dict[str, Any],
    logical_group_count: Optional[int],
    genes: int = 1,
    columns: int = 1,
    max_cores: int = 1,
    requested_threads: Optional[int] = None,
    requested_ram_gb: Optional[float] = None,
    temporal_cost_context: dict[str, Any] | None = None,
    tf_count: int | None = None,
) -> tuple[Optional[dict[str, Any]], dict[str, Any], list[str]]:
    """Select a compatible workload branch and pool its measured size points."""
    profiles = cost_payload.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        return (
            None,
            {},
            [
                f"[{tool_id}] cost.json has no profiles array; fallback estimation will be used."
            ],
        )

    relevant_inputs = _resolve_runtime_extra_input_keys(
        tool_id=tool_id,
        toolspec=toolspec,
        resolved_params=resolved_params,
        resolved_execution={"mode": execution_mode},
    )
    relevant_extras_present = extras_present.intersection(relevant_inputs)
    candidates = []
    mode_matches = 0
    temporal_rejections: list[str] = []
    tf_rejections: list[str] = []
    for profile_idx, profile in enumerate(profiles):
        if not isinstance(profile, dict):
            continue
        execution_profile = _profile_execution(profile)
        if str(execution_profile.get("mode", "")).strip() == execution_mode:
            mode_matches += 1
        else:
            continue

        input_profile = _profile_inputs(profile)
        profile_temporal = None
        if "temporal_requirements" in toolspec:
            profile_temporal = _profile_temporal_cost_context(input_profile)
            if (
                temporal_cost_context is None
                or profile_temporal is None
                or any(
                    profile_temporal[key] != temporal_cost_context[key]
                    for key in (
                        "schema_version",
                        "time_basis",
                        "sampling_design",
                        "sampling",
                    )
                )
                or any(
                    profile_temporal.get(key) != temporal_cost_context.get(key)
                    for key in ("series_lengths", "series_sampling")
                )
                or any(
                    int(point["columns"])
                    != benchmark_temporal_columns(profile_temporal)
                    for point in _valid_runtime_points(profile)
                )
            ):
                temporal_rejections.append(str(profile.get("profile_id", "")))
                continue
        profile_required = _string_set(input_profile.get("required_inputs_satisfied"))
        profile_conditional = _string_set(
            input_profile.get("conditional_inputs_satisfied")
        )
        profile_optional = _string_set(input_profile.get("optional_inputs_provided"))
        profile_contract = profile_required.union(profile_conditional)
        missing_contract = profile_contract.difference(extras_present)
        missing_profile_optional = profile_optional.difference(extras_present)

        # Do not estimate with a profile that benchmarked extra method inputs absent
        # from the planned run. Missing optional inputs can change upstream work.
        if missing_contract or missing_profile_optional:
            continue

        profile_extras = _string_set(input_profile.get("extras_provided"))
        restricted = "tf_list" in profile_extras
        tf_policy = input_profile.get("tf_count_policy")
        eligible_points = [
            point
            for point in _valid_runtime_points(profile)
            if not restricted or _measured_tf_count(point, tf_policy)
        ]
        if restricted and (not tf_count or tf_count > genes or not eligible_points):
            tf_rejections.append(str(profile.get("profile_id", "")))
            continue
        extra_inputs_missing_from_profile = relevant_extras_present.difference(
            profile_extras
        )
        profile_group_count = int(execution_profile.get("group_count") or 0)
        if logical_group_count is None:
            group_distance = 0
        else:
            group_distance = abs(int(logical_group_count) - profile_group_count)

        cost_relevant_params = _profile_cost_relevant_params(profile)
        cost_relevant_values = _profile_cost_relevant_values(profile)
        planned_cost_relevant_values = _planned_cost_relevant_values(
            planned_params=resolved_params,
            cost_relevant_params=cost_relevant_params,
        )
        param_diffs = _param_difference_count(
            planned_params=resolved_params,
            profile_cost_relevant_values=cost_relevant_values,
            cost_relevant_params=cost_relevant_params,
        )
        valid_points = [
            p
            for p in eligible_points
            if int(p["threads"]) <= max_cores
            and (requested_threads is None or int(p["threads"]) == requested_threads)
        ]
        no_runtime_penalty = 1 if not valid_points else 0
        target_dimensions = _runtime_dimensions(
            genes,
            columns,
            temporal_cost_context if profile_temporal else None,
            tf_count if restricted else None,
        )
        size_distance = min(
            (
                sum(
                    abs(math.log1p(value) - math.log1p(dims[key]))
                    for key, value in target_dimensions.items()
                )
                for p in valid_points
                for dims in [
                    _runtime_dimensions(
                        int(p["genes"]),
                        int(p["columns"]),
                        profile_temporal,
                        (_measured_tf_count(p, tf_policy) if restricted else None),
                    )
                ]
            ),
            default=math.inf,
        )
        resource_penalty = int(
            requested_ram_gb is not None
            and not any(
                math.isclose(float(p["ram_gb"]), requested_ram_gb) for p in valid_points
            )
        )
        profile_id = str(profile.get("profile_id", "")).strip()
        metadata = {
            "profile_id": profile_id,
            "match_quality": _cost_profile_match_quality(
                extra_inputs_missing_from_profile=extra_inputs_missing_from_profile,
                param_difference_count=param_diffs,
                group_distance=group_distance,
            ),
            "extra_inputs_missing_from_profile": sorted(
                extra_inputs_missing_from_profile
            ),
            "param_difference_count": int(param_diffs),
            "cost_relevant_params": cost_relevant_params,
            "cost_relevant_values": cost_relevant_values,
            "planned_cost_relevant_values": planned_cost_relevant_values,
            "group_distance": int(group_distance),
            "profile_execution_mode": execution_mode,
            "profile_group_count": profile_group_count,
            "ignored_randomness_params": [
                k
                for k in _profile_params_profile(profile).get(
                    "cost_relevant_params", []
                )
                if k not in cost_relevant_params
            ],
            **(
                {"temporal_context": temporal_cost_context}
                if temporal_cost_context is not None
                else {}
            ),
        }
        score = (
            no_runtime_penalty,
            len(extra_inputs_missing_from_profile),
            param_diffs,
            group_distance,
            resource_penalty,
            size_distance,
            profile_idx,
        )
        candidates.append((score, profile, metadata))

    if mode_matches == 0:
        return (
            None,
            {},
            [
                f"[{tool_id}] cost.json has no profile for execution.mode={execution_mode}; fallback estimation will be used."
            ],
        )

    if not candidates:
        if temporal_rejections:
            return (
                None,
                {
                    "temporal_context": temporal_cost_context,
                    "rejected_temporal_profiles": temporal_rejections,
                },
                [
                    f"[{tool_id}] no usable cost profile matches the validated temporal context "
                    "(schema, time basis, sampling design and sampling class), or the measured "
                    "temporal geometry is inconsistent; fallback estimation will be used."
                ],
            )
        if tf_rejections:
            return (
                None,
                {"rejected_tf_profiles": tf_rejections},
                [
                    f"[{tool_id}] TF-list size has no verified measurement profile. "
                    "Using fallback planning ETA."
                ],
            )
        return (
            None,
            {},
            [
                f"[{tool_id}] cost.json has profiles for execution.mode={execution_mode}, "
                "but none are compatible with the planned required/optional inputs; "
                "fallback estimation will be used."
            ],
        )

    _score, selected, metadata = min(candidates, key=lambda item: item[0])
    warnings: list[str] = []
    if metadata["extra_inputs_missing_from_profile"]:
        warnings.append(
            f"[{tool_id}] selected approximate cost profile {metadata['profile_id']}: "
            "planned run has extra input(s) absent from benchmark profile "
            f"{metadata['extra_inputs_missing_from_profile']}."
        )
    if metadata["param_difference_count"] > 0:
        warnings.append(
            f"[{tool_id}] selected approximate cost profile {metadata['profile_id']}: "
            f"{metadata['param_difference_count']} cost-relevant parameter value(s) differ."
        )
    if metadata["group_distance"] > 0:
        warnings.append(
            f"[{tool_id}] selected approximate cost profile {metadata['profile_id']}: "
            f"group count differs by {metadata['group_distance']}."
        )

    if _profile_match_is_approximate(metadata):
        warnings.append(
            f"[{tool_id}] no calibrated cost profile matches the cost-relevant "
            "parameters, runtime inputs and group count. Cross-parameter scaling "
            "is unsupported; the fallback ETA is an uncalibrated scheduling heuristic, "
            "not a runtime prediction or an upper bound."
        )
        return None, metadata, warnings

    branch = _cost_profile_branch(selected)
    compatible = [
        profile
        for _, profile, match in candidates
        if not _profile_match_is_approximate(match)
        and _cost_profile_branch(profile) == branch
    ]
    points = []
    for profile in compatible:
        temporal = (
            _profile_temporal_cost_context(_profile_inputs(profile))
            if "temporal_requirements" in toolspec
            else None
        )
        inputs = _profile_inputs(profile)
        restricted = "tf_list" in _string_set(inputs.get("extras_provided"))
        tf_policy = inputs.get("tf_count_policy")
        points.extend(
            {
                **point,
                "profile_id": profile.get("profile_id", ""),
                "dimensions": _runtime_dimensions(
                    int(point["genes"]),
                    int(point["columns"]),
                    temporal,
                    (_measured_tf_count(point, tf_policy) if restricted else None),
                ),
            }
            for point in _valid_runtime_points(profile)
            if not restricted or _measured_tf_count(point, tf_policy)
        )
    metadata["profile_ids"] = [profile.get("profile_id", "") for profile in compatible]
    metadata["dimensions"] = _runtime_dimensions(
        genes,
        columns,
        temporal_cost_context if "temporal_requirements" in toolspec else None,
        (
            tf_count
            if "tf_list"
            in _string_set(_profile_inputs(selected).get("extras_provided"))
            else None
        ),
    )
    return {**selected, "runtime_points": points}, metadata, warnings


def _fallback_plan_item(
    *,
    tool_id: str,
    run_id: str,
    image: str,
    dataset: DatasetContext,
    execution_mode: str,
    max_cores: int,
    max_ram_gb: float,
    eta_source: str,
    output_dir: str,
    threads: int = 1,
    group_label: Optional[str] = None,
    eta_provenance: Optional[dict[str, Any]] = None,
    cpuset_cpus: Optional[tuple[int, ...]] = None,
    ram_gb: Optional[float] = None,
    timeout_seconds: Optional[float] = None,
) -> ToolPlanItem:
    if threads < 1 or threads > max_cores:
        raise ValueError(
            f"[{tool_id}] fallback threads={threads} is outside planner limit "
            f"1..{max_cores}"
        )
    assigned_ram_gb = (
        _unprofiled_ram_gb(threads=threads, max_cores=max_cores, max_ram_gb=max_ram_gb)
        if ram_gb is None
        else float(ram_gb)
    )
    if (
        not math.isfinite(assigned_ram_gb)
        or assigned_ram_gb <= 0
        or assigned_ram_gb > max_ram_gb
    ):
        raise ValueError(
            f"[{tool_id}] fallback ram_gb={assigned_ram_gb} is outside planner "
            f"limit 0..{max_ram_gb}"
        )
    fallback_eta = max(10.0, 0.02 * dataset.genes * dataset.columns)
    if execution_mode == "column_native":
        dense_cell_edges = max(0, dataset.genes * (dataset.genes - 1)) * dataset.columns
        fallback_eta = max(fallback_eta, 10.0 + (0.0000001 * dense_cell_edges))
    provenance = dict(eta_provenance or {})
    provenance["estimation_policy"] = ETA_ESTIMATION_POLICY_VERSION
    provenance["calibrated"] = False
    provenance["interpretation"] = (
        "Scheduling heuristic only; runtime accuracy and an upper bound are not established."
    )
    provenance["ram_allocation_source"] = (
        "explicit_request" if ram_gb is not None else "machine_relative_unprofiled_slot"
    )
    provenance["assigned_ram_gb"] = round(float(assigned_ram_gb), 6)
    return ToolPlanItem(
        tool_id=tool_id,
        run_id=run_id,
        image=image,
        threads=int(threads),
        ram_gb=assigned_ram_gb,
        eta_seconds=round(fallback_eta, 3),
        eta_source=eta_source,
        output_dir=output_dir,
        group_label=group_label,
        eta_provenance=provenance,
        cpuset_cpus=cpuset_cpus,
        timeout_seconds=timeout_seconds,
    )


def _mode_risk_penalty(point: dict[str, Any]) -> float:
    repeats_total = int(point.get("repeats_total", 0))
    if repeats_total <= 0:
        return 2.0

    ok_rate_raw = point.get("ok_rate")
    if isinstance(ok_rate_raw, (int, float)):
        ok_rate = min(1.0, max(0.0, float(ok_rate_raw)))
    else:
        repeats_ok = int(point.get("repeats_ok", 0))
        ok_rate = min(1.0, max(0.0, repeats_ok / repeats_total))

    failure_breakdown = point.get("failure_breakdown", {})
    oom = timeout = error = 0
    if isinstance(failure_breakdown, dict):
        oom = int(failure_breakdown.get("oom", 0) or 0)
        timeout = int(failure_breakdown.get("timeout", 0) or 0)
        error = int(failure_breakdown.get("error", 0) or 0)

    fail_rate = 1.0 - ok_rate
    oom_rate = max(0.0, float(oom) / repeats_total)
    timeout_rate = max(0.0, float(timeout) / repeats_total)
    error_rate = max(0.0, float(error) / repeats_total)

    # Conservative risk model: unstable points are penalized to reduce planner optimism.
    penalty = (
        1.0
        + (0.50 * fail_rate)
        + (0.90 * oom_rate)
        + (0.70 * timeout_rate)
        + (0.40 * error_rate)
    )
    return max(1.0, penalty)


def _prune_modes_by_pareto(modes: list[ToolPlanItem]) -> list[ToolPlanItem]:
    if not modes:
        return []
    kept: list[ToolPlanItem] = []
    for mode in sorted(modes, key=lambda x: (x.eta_seconds, x.threads, x.ram_gb)):
        dominated = False
        for other in kept:
            better_or_equal = (
                other.eta_seconds <= mode.eta_seconds
                and other.threads <= mode.threads
                and other.ram_gb <= mode.ram_gb
            )
            strictly_better = (
                other.eta_seconds < mode.eta_seconds
                or other.threads < mode.threads
                or other.ram_gb < mode.ram_gb
            )
            if better_or_equal and strictly_better:
                dominated = True
                break
        if not dominated:
            kept.append(mode)
    return kept


def _estimate_tool_mode_options(
    *,
    tool_id: str,
    run_id: str,
    toolspec: dict[str, Any],
    cost_profile: Optional[dict[str, Any]],
    execution_mode: str,
    resolved_params: dict[str, Any],
    extras_present: set[str],
    logical_group_count: Optional[int],
    dataset: DatasetContext,
    max_cores: int,
    max_ram_gb: float,
    output_dir: str,
    group_label: Optional[str] = None,
    requested_threads: Optional[int] = None,
    requested_ram_gb: Optional[float] = None,
    requested_cpuset: Optional[tuple[int, ...]] = None,
    requested_timeout_seconds: Optional[float] = None,
    temporal_cost_context: dict[str, Any] | None = None,
    tf_count: int | None = None,
) -> tuple[list[ToolPlanItem], list[str]]:
    if execution_mode not in {"global", "group_native", "column_native"}:
        raise ValueError(
            "Cost estimation requires a physical execution mode: global, "
            "group_native, or column_native"
        )
    warnings: list[str] = []
    modes: list[ToolPlanItem] = []
    image = str(toolspec.get("docker_image", "")).strip()
    if not image:
        raise ValueError(f"[{tool_id}] toolspec.docker_image is missing")
    threading = resolve_tool_threading(
        tool_id=tool_id,
        toolspec=toolspec,
    )
    if requested_threads is not None:
        if not thread_count_allowed_by_tool(threading, int(requested_threads)):
            raise ValueError(
                f"[{tool_id}] requested threads={requested_threads} is incompatible "
                "with toolspec.runtime_resources.threading"
            )
        if int(requested_threads) > int(max_cores):
            raise ValueError(
                f"[{tool_id}] requested threads={requested_threads} exceeds "
                f"max_cores={max_cores}"
            )
        fallback_threads = int(requested_threads)
    else:
        fallback_threads = default_threads_for_limits(threading, max_cores=max_cores)
    if requested_ram_gb is not None and (
        not math.isfinite(float(requested_ram_gb))
        or float(requested_ram_gb) <= 0
        or float(requested_ram_gb) > float(max_ram_gb)
    ):
        raise ValueError(
            f"[{tool_id}] requested ram_gb={requested_ram_gb} is outside "
            f"max_ram_gb={max_ram_gb}"
        )

    cost = cost_profile
    if tf_count is None and isinstance(cost, dict):
        tf_count = tf_list_cardinality(dataset.extras.get("tf_list"))
    cost_features = _inference_cost_features(
        execution_mode=execution_mode,
        dataset=dataset,
        extras_present=extras_present,
        logical_group_count=logical_group_count,
    )
    if temporal_cost_context is not None:
        cost_features["temporal_context"] = temporal_cost_context
    if tf_count is not None:
        cost_features["tf_count"] = tf_count
    if not isinstance(cost, dict):
        return (
            [
                _fallback_plan_item(
                    tool_id=tool_id,
                    run_id=run_id,
                    image=image,
                    dataset=dataset,
                    execution_mode=execution_mode,
                    max_cores=max_cores,
                    max_ram_gb=max_ram_gb,
                    eta_source="fallback_no_cost",
                    output_dir=output_dir,
                    threads=fallback_threads,
                    group_label=group_label,
                    eta_provenance={
                        "eta_source": "fallback",
                        "warnings": [
                            "no cost.json payload available",
                        ],
                        "cost_features": cost_features,
                    },
                    cpuset_cpus=requested_cpuset,
                    ram_gb=requested_ram_gb,
                    timeout_seconds=requested_timeout_seconds,
                )
            ],
            warnings,
        )

    selected_profile, profile_match, profile_warnings = _select_cost_profile(
        tool_id=tool_id,
        toolspec=toolspec,
        cost_payload=cost,
        execution_mode=execution_mode,
        extras_present=extras_present,
        resolved_params=resolved_params,
        logical_group_count=logical_group_count,
        genes=dataset.genes,
        columns=dataset.columns,
        max_cores=max_cores,
        requested_threads=requested_threads,
        requested_ram_gb=requested_ram_gb,
        temporal_cost_context=temporal_cost_context,
        tf_count=tf_count,
    )
    warnings.extend(profile_warnings)
    if selected_profile is None:
        return (
            [
                _fallback_plan_item(
                    tool_id=tool_id,
                    run_id=run_id,
                    image=image,
                    dataset=dataset,
                    execution_mode=execution_mode,
                    max_cores=max_cores,
                    max_ram_gb=max_ram_gb,
                    eta_source="fallback_no_matching_cost_profile",
                    output_dir=output_dir,
                    threads=fallback_threads,
                    group_label=group_label,
                    eta_provenance={
                        "eta_source": "fallback",
                        "warnings": list(profile_warnings),
                        "execution_mode": execution_mode,
                        "rejected_profile": profile_match,
                        "cost_features": cost_features,
                    },
                    cpuset_cpus=requested_cpuset,
                    ram_gb=requested_ram_gb,
                    timeout_seconds=requested_timeout_seconds,
                )
            ],
            warnings,
        )

    raw_valid_points = _valid_runtime_points(selected_profile)
    incompatible_thread_values = sorted(
        {
            int(point["threads"])
            for point in raw_valid_points
            if not thread_count_allowed_by_tool(threading, int(point["threads"]))
        }
    )
    cost_point_warnings: list[str] = []
    if incompatible_thread_values:
        cost_point_warnings.append(
            f"[{tool_id}] cost.json contains runtime point thread value(s) incompatible "
            "with toolspec.runtime_resources.threading and they were ignored: "
            f"{incompatible_thread_values}."
        )
        warnings.extend(cost_point_warnings)
    valid_points = [
        point
        for point in raw_valid_points
        if thread_count_allowed_by_tool(threading, int(point["threads"]))
    ]

    outside_size_envelope = _outside_profile_size_envelope(
        points=valid_points,
        genes=dataset.genes,
        columns=dataset.columns,
    )
    if outside_size_envelope and requested_ram_gb is None:
        warnings.append(
            f"[{tool_id}] dataset dimensions exceed the measured cost-profile "
            "envelope; assigning a machine-relative memory budget proportional "
            "to each candidate's threads instead of extrapolating a tested "
            "container limit."
        )

    eligible_points = [
        p
        for p in valid_points
        if int(p["threads"]) <= max_cores
        and float(p["ram_gb"]) <= max_ram_gb
        and (requested_threads is None or int(p["threads"]) == int(requested_threads))
    ]
    candidate_resources = sorted(
        {
            (
                int(point["threads"]),
                (
                    float(requested_ram_gb)
                    if requested_ram_gb is not None
                    else (
                        _unprofiled_ram_gb(
                            threads=int(point["threads"]),
                            max_cores=max_cores,
                            max_ram_gb=max_ram_gb,
                        )
                        if outside_size_envelope
                        else float(point["ram_gb"])
                    )
                ),
            )
            for point in eligible_points
        }
    )

    if requested_threads is not None and not candidate_resources:
        warnings.append(
            f"[{tool_id}] no cost-profile point exists for requested "
            f"threads={requested_threads}; using a conservative fallback estimate."
        )
        return (
            [
                _fallback_plan_item(
                    tool_id=tool_id,
                    run_id=run_id,
                    image=image,
                    dataset=dataset,
                    execution_mode=execution_mode,
                    max_cores=max_cores,
                    max_ram_gb=max_ram_gb,
                    eta_source="fallback_requested_threads_without_cost_point",
                    output_dir=output_dir,
                    threads=int(requested_threads),
                    group_label=group_label,
                    eta_provenance={
                        "eta_source": "fallback",
                        "warnings": [
                            "no cost profile point for the exact requested thread count"
                        ],
                        "cost_features": cost_features,
                        "requested_threads": int(requested_threads),
                    },
                    cpuset_cpus=requested_cpuset,
                    ram_gb=requested_ram_gb,
                    timeout_seconds=requested_timeout_seconds,
                )
            ],
            warnings,
        )

    for threads, ram in candidate_resources:
        nearest = _nearest_runtime_point(
            points=valid_points,
            genes=dataset.genes,
            columns=dataset.columns,
            threads=threads,
            ram_gb=ram,
            dimensions=profile_match.get("dimensions"),
        )
        if nearest is None:
            continue

        p50 = float(nearest["seconds_p50"])
        p90 = float(nearest["seconds_p90"])
        pg = max(1, int(nearest.get("genes", dataset.genes)))
        pc = max(1, int(nearest.get("columns", dataset.columns)))
        raw_size_scale = math.sqrt((dataset.genes / pg) * (dataset.columns / pc))
        profile_is_approximate = _profile_match_is_approximate(profile_match)
        size_scale_floor = (
            MIN_APPROX_PROFILE_SIZE_SCALE
            if profile_is_approximate
            else MIN_EXACT_PROFILE_SIZE_SCALE
        )
        size_scale, size_model = _measured_size_scale(
            points=valid_points,
            nearest=nearest,
            genes=dataset.genes,
            columns=dataset.columns,
            threads=threads,
            ram_gb=ram,
            dimensions=profile_match.get("dimensions"),
        )
        robust_base = max(p90, (0.70 * p90 + 0.30 * p50))
        profile_id = str(
            nearest.get("profile_id", selected_profile.get("profile_id", ""))
        ).strip()
        nearest_point = {
            "genes": int(nearest.get("genes", pg)),
            "columns": int(nearest.get("columns", pc)),
            "threads": int(nearest.get("threads", threads)),
            "ram_gb": round(float(nearest.get("ram_gb", ram)), 3),
            "status": str(nearest.get("status", "")),
            "seconds_p50": round(float(p50), 6),
            "seconds_p90": round(float(p90), 6),
            "ok_rate": nearest.get("ok_rate"),
            "profile_id": profile_id,
            "dimensions": nearest["dimensions"],
        }
        size_exact = nearest["dimensions"] == profile_match["dimensions"]
        resource_exact = int(nearest.get("threads", threads)) == int(threads) and round(
            float(nearest.get("ram_gb", ram)) * _GIB
        ) == round(float(ram) * _GIB)
        point_quality = ("exact_size" if size_exact else "nearest_size") + (
            "_exact_resources" if resource_exact else "_nearest_resources"
        )
        risk_penalty = _mode_risk_penalty(nearest)
        uncertainty_penalty, uncertainty_components = _cost_profile_uncertainty_penalty(
            profile_match=profile_match,
            nearest=nearest,
            size_exact=size_exact,
            resource_exact=resource_exact,
        )
        eta = max(0.1, robust_base * size_scale * risk_penalty * uncertainty_penalty)
        provenance_warnings = [
            *profile_warnings,
            *cost_point_warnings,
        ]
        if not size_model["calibrated"]:
            size_warning = (
                f"[{tool_id}] runtime estimate has incomplete successful timing repetitions."
                if size_model.get("support_complete") is False
                else f"[{tool_id}] runtime is extrapolated beyond supported cost measurements "
                f"({size_model['method']}); this ETA is not a calibrated timeout prediction."
            )
            provenance_warnings.append(size_warning)
            if size_warning not in warnings:
                warnings.append(size_warning)
        if nearest.get("status") == "partial":
            provenance_warnings.append(
                "nearest benchmark point has partial success; ETA includes risk penalty"
            )

        modes.append(
            ToolPlanItem(
                tool_id=tool_id,
                run_id=run_id,
                image=image,
                threads=int(threads),
                ram_gb=float(ram),
                eta_seconds=round(float(eta), 3),
                eta_source=(
                    "cost_profile"
                    if size_model["calibrated"]
                    else "cost_profile_extrapolated"
                ),
                output_dir=output_dir,
                group_label=group_label,
                eta_provenance={
                    "eta_source": (
                        "cost_profile"
                        if size_model["calibrated"]
                        else "cost_profile_extrapolated"
                    ),
                    "calibrated": size_model["calibrated"],
                    "cost_features": cost_features,
                    "cost_profile": {
                        "estimation_policy": ETA_ESTIMATION_POLICY_VERSION,
                        "tool_id": str(toolspec.get("id", tool_id)),
                        "profile_id": profile_id,
                        "profile_ids": profile_match["profile_ids"],
                        "dimensions": profile_match["dimensions"],
                        "match_quality": (
                            f"{profile_match.get('match_quality', 'unknown')}_{point_quality}"
                        ),
                        "profile_execution_mode": execution_mode,
                        "profile_group_count": profile_match.get("profile_group_count"),
                        **(
                            {"temporal_context": profile_match["temporal_context"]}
                            if "temporal_context" in profile_match
                            else {}
                        ),
                        "cost_relevant_params": profile_match.get(
                            "cost_relevant_params", []
                        ),
                        "cost_relevant_values": profile_match.get(
                            "cost_relevant_values", {}
                        ),
                        "planned_cost_relevant_values": profile_match.get(
                            "planned_cost_relevant_values", {}
                        ),
                        "nearest_runtime_point": nearest_point,
                        "raw_size_scale": round(float(raw_size_scale), 6),
                        "size_model": size_model,
                        "outside_profile_size_envelope": outside_size_envelope,
                        "ram_allocation_source": (
                            "explicit_request"
                            if requested_ram_gb is not None
                            else (
                                "machine_relative_unprofiled_slot"
                                if outside_size_envelope
                                else "measured_cost_point"
                            )
                        ),
                        "size_scale": round(float(size_scale), 6),
                        "size_scale_floor": round(float(size_scale_floor), 6),
                        "risk_penalty": round(float(risk_penalty), 6),
                        "uncertainty_penalty": round(float(uncertainty_penalty), 6),
                        "uncertainty_components": uncertainty_components,
                        "robust_base_seconds": round(float(robust_base), 6),
                        "cost_features": cost_features,
                        "warnings": provenance_warnings,
                    },
                },
                cpuset_cpus=requested_cpuset,
                timeout_seconds=requested_timeout_seconds,
            )
        )

    if modes:
        pruned = _prune_modes_by_pareto(modes)
        # Keep search tractable while preserving best alternatives.
        return (
            sorted(pruned, key=lambda x: (x.eta_seconds, x.threads, x.ram_gb))[:8],
            warnings,
        )

    warnings.append(
        f"[{tool_id}] cost.json exists but has no usable runtime_points; using fallback estimation."
    )
    return (
        [
            _fallback_plan_item(
                tool_id=tool_id,
                run_id=run_id,
                image=image,
                dataset=dataset,
                execution_mode=execution_mode,
                max_cores=max_cores,
                max_ram_gb=max_ram_gb,
                eta_source="fallback_no_usable_runtime_point",
                output_dir=output_dir,
                threads=fallback_threads,
                group_label=group_label,
                eta_provenance={
                    "eta_source": "fallback",
                    "cost_features": cost_features,
                    "cost_profile": {
                        "profile_id": profile_match.get("profile_id"),
                        "match_quality": profile_match.get("match_quality"),
                        "warnings": [
                            "selected profile has no runtime point compatible with resource limits",
                            *cost_point_warnings,
                        ],
                    },
                },
                cpuset_cpus=requested_cpuset,
                ram_gb=requested_ram_gb,
                timeout_seconds=requested_timeout_seconds,
            )
        ],
        warnings,
    )


def _build_parallel_waves(
    *,
    items: list[ToolPlanItem],
    max_cores: int,
    max_ram_gb: float,
) -> tuple[list[PlanWave], float]:
    waves: list[PlanWave] = []

    # Longest tasks first + best-fit placement to minimize ETA increase and resource waste.
    sorted_items = sorted(items, key=lambda x: x.eta_seconds, reverse=True)

    for item in sorted_items:
        if item.threads < 1 or item.threads > max_cores:
            raise ValueError(
                f"[{item.tool_id}] planned threads={item.threads} is outside "
                f"the execution budget 1..{max_cores}"
            )
        if item.ram_gb <= 0 or item.ram_gb > max_ram_gb:
            raise ValueError(
                f"[{item.tool_id}] planned ram_gb={item.ram_gb} is outside "
                f"the execution budget 0..{max_ram_gb}"
            )
        best_idx: Optional[int] = None
        best_score: Optional[tuple[float, float]] = None
        for idx, wave in enumerate(waves):
            if item.cpuset_cpus is None:
                affinity_conflict = any(
                    task.cpuset_cpus is not None for task in wave.tasks
                )
            else:
                affinity_conflict = False
                shared_domain_threads = item.threads
                item_domain = set(item.cpuset_cpus)
                for task in wave.tasks:
                    if task.cpuset_cpus is None:
                        affinity_conflict = True
                        break
                    task_domain = set(task.cpuset_cpus)
                    if item_domain == task_domain:
                        shared_domain_threads += task.threads
                    elif item_domain.intersection(task_domain):
                        # Partially overlapping domains have no unambiguous
                        # aggregate quota. Keep them in separate waves.
                        affinity_conflict = True
                        break
                if shared_domain_threads > len(item.cpuset_cpus):
                    affinity_conflict = True
            if affinity_conflict:
                continue
            next_cores = wave.threads_used + item.threads
            next_ram = wave.ram_gb_used + item.ram_gb
            if next_cores <= max_cores and next_ram <= max_ram_gb:
                eta_increase = max(0.0, item.eta_seconds - wave.eta_seconds)
                residual_cores = float(max_cores - next_cores)
                residual_ram = float(max_ram_gb - next_ram)
                residual_score = residual_cores + residual_ram
                score = (eta_increase, residual_score)
                if best_score is None or score < best_score:
                    best_score = score
                    best_idx = idx

        if best_idx is not None:
            wave = waves[best_idx]
            next_tasks = wave.tasks + [item]
            waves[best_idx] = PlanWave(
                index=wave.index,
                threads_used=wave.threads_used + item.threads,
                ram_gb_used=wave.ram_gb_used + item.ram_gb,
                eta_seconds=max(wave.eta_seconds, item.eta_seconds),
                tasks=next_tasks,
            )
            continue

        waves.append(
            PlanWave(
                index=len(waves) + 1,
                threads_used=item.threads,
                ram_gb_used=item.ram_gb,
                eta_seconds=item.eta_seconds,
                tasks=[item],
            )
        )

    total_eta = round(sum(w.eta_seconds for w in waves), 3)
    return waves, total_eta


def _allocate_spare_wave_threads(
    *,
    waves: list[PlanWave],
    toolspec_by_run: dict[str, dict[str, Any]],
    requested_resources_by_run: dict[str, dict[str, Any]],
    max_cores: int,
    max_ram_gb: float,
) -> list[PlanWave]:
    """Share unused CPU capacity after choosing concurrent physical tasks.

    Cost-backed choices and explicit CPU requests stay fixed.  Only fallback
    tasks with declared parallelism can grow, within their existing wave and
    the shared CPU/RAM budgets.  Keeping the wave membership prioritizes
    independent work over assigning every core to the first unmeasured tool.
    There is no assumed speedup: all runtime estimates remain unchanged.
    """

    allocated_waves: list[PlanWave] = []
    for wave in waves:
        tasks = list(wave.tasks)
        thread_limits: dict[int, int] = {}
        for index, task in enumerate(tasks):
            requested = requested_resources_by_run[task.run_id]
            if (
                not task.eta_source.startswith("fallback_")
                or requested.get("threads") is not None
                or task.cpuset_cpus is not None
            ):
                continue
            threading = resolve_tool_threading(
                tool_id=task.tool_id, toolspec=toolspec_by_run[task.run_id]
            )
            if threading.supported:
                thread_limits[index] = min(
                    max_cores, threading.max_threads or max_cores
                )

        threads_used = sum(task.threads for task in tasks)
        ram_used = sum(task.ram_gb for task in tasks)
        while threads_used < max_cores:
            eligible: list[tuple[int, float]] = []
            for index, limit in thread_limits.items():
                task = tasks[index]
                if task.threads >= limit:
                    continue
                explicit_ram = requested_resources_by_run[task.run_id].get("ram_gb")
                next_ram = (
                    task.ram_gb
                    if explicit_ram is not None
                    else _unprofiled_ram_gb(
                        threads=task.threads + 1,
                        max_cores=max_cores,
                        max_ram_gb=max_ram_gb,
                    )
                )
                if ram_used - task.ram_gb + next_ram <= max_ram_gb:
                    eligible.append((index, next_ram))
            if not eligible:
                break
            index, next_ram = min(
                eligible,
                key=lambda entry: (
                    tasks[entry[0]].threads,
                    tasks[entry[0]].tool_id,
                ),
            )
            task = tasks[index]
            provenance = dict(task.eta_provenance or {})
            allocation = provenance.get("thread_allocation", {})
            provenance["thread_allocation"] = {
                "source": "spare_wave_capacity",
                "initial_threads": allocation.get("initial_threads", task.threads),
                "assigned_threads": task.threads + 1,
                "eta_adjusted": False,
            }
            provenance["assigned_ram_gb"] = round(next_ram, 6)
            tasks[index] = replace(
                task,
                threads=task.threads + 1,
                ram_gb=next_ram,
                eta_provenance=provenance,
            )
            threads_used += 1
            ram_used = sum(item.ram_gb for item in tasks)

        allocated_waves.append(
            replace(wave, tasks=tasks, threads_used=threads_used, ram_gb_used=ram_used)
        )
    return allocated_waves


def _optimize_mode_selection(
    *,
    mode_options_by_tool: dict[str, list[ToolPlanItem]],
    max_cores: int,
    max_ram_gb: float,
) -> tuple[list[ToolPlanItem], list[PlanWave], float]:
    tool_ids = sorted(mode_options_by_tool.keys())
    if not tool_ids:
        return [], [], 0.0

    selected_index: dict[str, int] = {}
    for tool_id in tool_ids:
        options = mode_options_by_tool.get(tool_id, [])
        if not options:
            raise ValueError(f"[{tool_id}] no executable mode available for planning")
        selected_index[tool_id] = 0

    def build_items(idx_map: dict[str, int]) -> list[ToolPlanItem]:
        return [mode_options_by_tool[t][idx_map[t]] for t in tool_ids]

    current_items = build_items(selected_index)
    current_waves, current_total = _build_parallel_waves(
        items=current_items,
        max_cores=max_cores,
        max_ram_gb=max_ram_gb,
    )

    # Iterative single-tool mode swaps (steepest descent) for global ETA minimization.
    max_iters = max(2, len(tool_ids) * 2)
    for _ in range(max_iters):
        best_move: Optional[tuple[str, int, list[PlanWave], float]] = None
        for tool_id in tool_ids:
            current_idx = selected_index[tool_id]
            options = mode_options_by_tool[tool_id]
            for candidate_idx, _candidate in enumerate(options):
                if candidate_idx == current_idx:
                    continue
                trial_index = dict(selected_index)
                trial_index[tool_id] = candidate_idx
                trial_items = build_items(trial_index)
                trial_waves, trial_total = _build_parallel_waves(
                    items=trial_items,
                    max_cores=max_cores,
                    max_ram_gb=max_ram_gb,
                )
                better = (trial_total + 1e-9) < current_total or (
                    abs(trial_total - current_total) <= 1e-9
                    and len(trial_waves) < len(current_waves)
                )
                if not better:
                    continue
                if best_move is None or (trial_total, len(trial_waves)) < (
                    best_move[3],
                    len(best_move[2]),
                ):
                    best_move = (tool_id, candidate_idx, trial_waves, trial_total)

        if best_move is None:
            break

        tool_id, candidate_idx, best_waves, best_total = best_move
        selected_index[tool_id] = candidate_idx
        current_waves = best_waves
        current_total = best_total

    selected_items = build_items(selected_index)
    return selected_items, current_waves, round(current_total, 3)


def _optimize_mode_selection_cp_sat(
    *,
    mode_options_by_tool: dict[str, list[ToolPlanItem]],
    max_cores: int,
    max_ram_gb: float,
    time_limit_seconds: float,
    warnings: list[str],
) -> Optional[tuple[list[ToolPlanItem], list[PlanWave], float]]:
    from ortools.sat.python import cp_model  # type: ignore

    tool_ids = sorted(mode_options_by_tool.keys())
    if not tool_ids:
        return [], [], 0.0

    for tool_id in tool_ids:
        if not mode_options_by_tool.get(tool_id):
            warnings.append(
                f"[planner=cp_sat] tool '{tool_id}' has no candidate modes; falling back to heuristic planner."
            )
            return None

    num_tools = len(tool_ids)
    max_waves = num_tools
    eta_scale = 1000
    max_ram_units = max(1, round(max_ram_gb * _GIB))

    horizon = 0
    for tool_id in tool_ids:
        max_eta_tool = max(mode.eta_seconds for mode in mode_options_by_tool[tool_id])
        horizon += int(round(max_eta_tool * eta_scale))
    horizon = max(1, horizon)

    model = cp_model.CpModel()

    x: dict[tuple[int, int, int], Any] = {}
    wave_eta: list[Any] = [
        model.NewIntVar(0, horizon, f"wave_eta_{w}") for w in range(max_waves)
    ]
    wave_used: list[Any] = [
        model.NewBoolVar(f"wave_used_{w}") for w in range(max_waves)
    ]

    # x[i,m,w] == 1 iff tool i uses mode m and is assigned to wave w.
    for i, tool_id in enumerate(tool_ids):
        modes = mode_options_by_tool[tool_id]
        for m, _mode in enumerate(modes):
            for w in range(max_waves):
                x[(i, m, w)] = model.NewBoolVar(f"x_{i}_{m}_{w}")

    # Every tool must select exactly one (mode, wave) assignment.
    for i, tool_id in enumerate(tool_ids):
        modes = mode_options_by_tool[tool_id]
        model.Add(
            sum(x[(i, m, w)] for m in range(len(modes)) for w in range(max_waves)) == 1
        )

    for w in range(max_waves):
        cores_terms = []
        ram_terms = []
        assignment_terms = []
        for i, tool_id in enumerate(tool_ids):
            modes = mode_options_by_tool[tool_id]
            for m, mode in enumerate(modes):
                var = x[(i, m, w)]
                cores_terms.append(var * int(mode.threads))
                ram_terms.append(var * round(mode.ram_gb * _GIB))
                assignment_terms.append(var)

                eta_units = int(round(mode.eta_seconds * eta_scale))
                model.Add(wave_eta[w] >= eta_units).OnlyEnforceIf(var)
                model.Add(var <= wave_used[w])

        model.Add(sum(cores_terms) <= int(max_cores))
        model.Add(sum(ram_terms) <= max_ram_units)
        model.Add(wave_eta[w] <= horizon * wave_used[w])
        # Prevent empty "used" waves: wave_used[w] == 1 implies at least one task in wave w.
        model.Add(sum(assignment_terms) >= wave_used[w])

        # An affinity set is an allowed CPU domain, while ``threads`` remains
        # the Docker CPU quota. Equal domains may therefore be shared as long
        # as their aggregate quota fits that domain. Partially overlapping
        # domains remain separate because their aggregate capacity is
        # ambiguous. Pinned and unpinned tasks never share a wave.
        for left_index, left_tool_id in enumerate(tool_ids):
            for right_index in range(left_index + 1, len(tool_ids)):
                right_tool_id = tool_ids[right_index]
                for left_mode_index, left_mode in enumerate(
                    mode_options_by_tool[left_tool_id]
                ):
                    for right_mode_index, right_mode in enumerate(
                        mode_options_by_tool[right_tool_id]
                    ):
                        left_cpuset = left_mode.cpuset_cpus
                        right_cpuset = right_mode.cpuset_cpus
                        conflicts = (left_cpuset is None) != (right_cpuset is None)
                        if left_cpuset is not None and right_cpuset is not None:
                            left_domain = set(left_cpuset)
                            right_domain = set(right_cpuset)
                            conflicts = bool(left_domain & right_domain) and (
                                left_domain != right_domain
                            )
                        if conflicts:
                            model.Add(
                                x[(left_index, left_mode_index, w)]
                                + x[(right_index, right_mode_index, w)]
                                <= 1
                            )

        affinity_domains = sorted(
            {
                mode.cpuset_cpus
                for modes in mode_options_by_tool.values()
                for mode in modes
                if mode.cpuset_cpus is not None
            }
        )
        for domain in affinity_domains:
            domain_terms = []
            for tool_index, tool_id in enumerate(tool_ids):
                for mode_index, mode in enumerate(mode_options_by_tool[tool_id]):
                    if mode.cpuset_cpus == domain:
                        domain_terms.append(
                            x[(tool_index, mode_index, w)] * int(mode.threads)
                        )
            model.Add(sum(domain_terms) <= len(domain))

    # Force contiguous usage of waves to reduce symmetry.
    for w in range(max_waves - 1):
        model.Add(wave_used[w] >= wave_used[w + 1])

    # Primary objective: total sequential wave ETA. Secondary: sum of selected ETA.
    total_wave_eta = sum(wave_eta)
    total_selected_eta = []
    for i, tool_id in enumerate(tool_ids):
        modes = mode_options_by_tool[tool_id]
        for m, mode in enumerate(modes):
            eta_units = int(round(mode.eta_seconds * eta_scale))
            for w in range(max_waves):
                total_selected_eta.append(x[(i, m, w)] * eta_units)
    model.Minimize(total_wave_eta * 1000 + sum(total_selected_eta))

    solver = cp_model.CpSolver()
    if time_limit_seconds > 0:
        solver.parameters.max_time_in_seconds = float(time_limit_seconds)
    solver.parameters.num_search_workers = max(1, min(8, multiprocessing.cpu_count()))

    status = solver.Solve(model)
    if status not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
        warnings.append(
            f"[planner=cp_sat] solver failed with status={solver.StatusName(status)}; "
            "falling back to heuristic planner."
        )
        return None

    waves: list[PlanWave] = []
    selected_items: list[ToolPlanItem] = []

    for w in range(max_waves):
        if solver.Value(wave_used[w]) != 1:
            continue

        tasks: list[ToolPlanItem] = []
        threads_used = 0
        ram_used = 0.0
        for i, tool_id in enumerate(tool_ids):
            modes = mode_options_by_tool[tool_id]
            chosen_mode: Optional[ToolPlanItem] = None
            for m, mode in enumerate(modes):
                if solver.Value(x[(i, m, w)]) == 1:
                    chosen_mode = mode
                    break
            if chosen_mode is None:
                continue
            tasks.append(chosen_mode)
            selected_items.append(chosen_mode)
            threads_used += chosen_mode.threads
            ram_used += chosen_mode.ram_gb

        # Defensive guard: should be unreachable with model constraints above.
        if not tasks:
            continue

        wave_eta_seconds = round(float(solver.Value(wave_eta[w])) / eta_scale, 3)
        waves.append(
            PlanWave(
                index=len(waves) + 1,
                threads_used=int(threads_used),
                ram_gb_used=float(ram_used),
                eta_seconds=wave_eta_seconds,
                tasks=tasks,
            )
        )

    total_eta = round(sum(w.eta_seconds for w in waves), 3)
    return selected_items, waves, total_eta
