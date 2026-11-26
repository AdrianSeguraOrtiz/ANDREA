"""Runtime cost estimation and wave planning for generate-data."""

from __future__ import annotations

import itertools
import math
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .request import resolve_simulator_runtime_resources
from .semantic import parse_truth_requirements
from .shared import CATALOG_ROOT, _load_json_object

ETA_ESTIMATION_POLICY_VERSION = "simulator_cost_v2"


@dataclass(frozen=True)
class SimulatorRunMode:
    run_id: str
    simulator_id: str
    threads: int
    ram_gb: float
    eta_seconds: float
    eta_source: str
    eta_provenance: dict[str, Any]


@dataclass(frozen=True)
class SimulatorTaskItem:
    task_id: str
    run_id: str
    simulator_id: str
    threads: int
    ram_gb: float
    eta_seconds: float
    eta_source: str
    eta_provenance: dict[str, Any]


@dataclass(frozen=True)
class SimulatorWave:
    index: int
    threads_used: int
    ram_gb_used: float
    eta_seconds: float
    tasks: list[SimulatorTaskItem]


def detect_host_ram_gb() -> float:
    meminfo = Path("/proc/meminfo")
    if meminfo.exists():
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            if line.startswith("MemTotal:"):
                parts = line.split()
                if len(parts) >= 2 and parts[1].isdigit():
                    return int(parts[1]) / (1024 * 1024)
    return 8.0


def _load_simulator_cost_payload(simulator_id: str) -> tuple[dict[str, Any] | None, list[str]]:
    cost_path = CATALOG_ROOT / "simulators" / simulator_id / "cost.json"
    if not cost_path.exists():
        return None, [
            f"[{simulator_id}] no cost.json found; using conservative fallback ETA."
        ]
    try:
        payload = _load_json_object(cost_path, f"simulator-cost[{simulator_id}]")
        _validate_cost_payload_tf_list(payload)
        return payload, []
    except ValueError as exc:
        return None, [
            f"[{simulator_id}] invalid cost.json ignored ({exc}); using conservative fallback ETA."
        ]


def _validate_cost_payload_tf_list(payload: dict[str, Any]) -> None:
    """Reject benchmark profiles and points measured without the required TF list."""
    profiles = payload.get("profiles")
    if not isinstance(profiles, list):
        return
    for profile_index, profile in enumerate(profiles, start=1):
        if not isinstance(profile, dict):
            continue
        profile_id = profile.get("profile_id")
        profile_label = (
            profile_id
            if isinstance(profile_id, str) and profile_id
            else f"profiles[{profile_index}]"
        )
        input_profile = _profile_config(profile).get("input_profile")
        effective_extras = (
            input_profile.get("effective_extras")
            if isinstance(input_profile, dict)
            else None
        )
        if not isinstance(effective_extras, list) or "tf_list" not in effective_extras:
            raise ValueError(
                f"{profile_label}.benchmark_config.input_profile.effective_extras "
                "must contain tf_list"
            )
        runtime_points = profile.get("runtime_points")
        if not isinstance(runtime_points, list):
            continue
        for point_index, point in enumerate(runtime_points, start=1):
            feature_vector = (
                point.get("feature_vector") if isinstance(point, dict) else None
            )
            point_extras = (
                feature_vector.get("effective_extras")
                if isinstance(feature_vector, dict)
                else None
            )
            if not isinstance(point_extras, list) or "tf_list" not in point_extras:
                raise ValueError(
                    f"{profile_label}.runtime_points[{point_index}].feature_vector."
                    "effective_extras must contain tf_list"
                )


def _value_at_path(payload: Any, path: str) -> Any:
    current = payload
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _flatten_values(payload: Any, prefix: str = "") -> dict[str, Any]:
    if not isinstance(payload, dict):
        return {prefix: payload} if prefix else {}
    out: dict[str, Any] = {}
    for key, value in payload.items():
        child = f"{prefix}.{key}" if prefix else str(key)
        if isinstance(value, dict):
            out.update(_flatten_values(value, child))
        else:
            out[child] = value
    return out


def _string_set(raw: Any) -> set[str]:
    if not isinstance(raw, list):
        return set()
    return {str(item).strip() for item in raw if isinstance(item, str) and item.strip()}


def _profile_config(profile: dict[str, Any]) -> dict[str, Any]:
    raw = profile.get("benchmark_config", {})
    return raw if isinstance(raw, dict) else {}


def _profile_input_profile(profile: dict[str, Any]) -> dict[str, Any]:
    raw = _profile_config(profile).get("input_profile", {})
    return raw if isinstance(raw, dict) else {}


def _profile_params_profile(profile: dict[str, Any]) -> dict[str, Any]:
    raw = _profile_config(profile).get("params_profile", {})
    return raw if isinstance(raw, dict) else {}


def _runtime_points(profile: dict[str, Any]) -> list[dict[str, Any]]:
    points = profile.get("runtime_points", [])
    if not isinstance(points, list):
        return []
    return [
        point
        for point in points
        if isinstance(point, dict)
        and point.get("status") in {"ok", "partial"}
        and isinstance(point.get("seconds_p50"), (int, float))
        and isinstance(point.get("seconds_p90"), (int, float))
        and isinstance(point.get("threads"), int)
        and isinstance(point.get("ram_gb"), (int, float))
    ]


def _runtime_penalty(point: dict[str, Any]) -> float:
    repeats_total = max(1, int(point.get("repeats_total", 1) or 1))
    ok_rate_raw = point.get("ok_rate")
    if isinstance(ok_rate_raw, (int, float)):
        ok_rate = min(1.0, max(0.0, float(ok_rate_raw)))
    else:
        ok_rate = min(1.0, max(0.0, float(point.get("repeats_ok", 0) or 0) / repeats_total))
    breakdown = point.get("failure_breakdown", {})
    oom = timeout = error = 0
    if isinstance(breakdown, dict):
        oom = int(breakdown.get("oom", 0) or 0)
        timeout = int(breakdown.get("timeout", 0) or 0)
        error = int(breakdown.get("error", 0) or 0)
    return max(
        1.0,
        1.0
        + (0.5 * (1.0 - ok_rate))
        + (0.9 * oom / repeats_total)
        + (0.7 * timeout / repeats_total)
        + (0.4 * error / repeats_total),
    )


def _dimension_from_rule(params: dict[str, Any], rule: Any) -> int | float | None:
    """Read the path, fixed or affine dimension encoding in a cost profile."""
    if isinstance(rule, str):
        value = _value_at_path(params, rule)
    elif isinstance(rule, dict) and "fixed" in rule:
        value = rule["fixed"]
    elif isinstance(rule, dict) and isinstance(rule.get("param"), str):
        value = _value_at_path(params, rule["param"])
        multiplier = (
            _value_at_path(params, rule["multiplier_param"])
            if isinstance(rule.get("multiplier_param"), str)
            else rule.get("multiplier", 1)
        )
        offset = rule.get("offset", 0)
        if not all(
            isinstance(item, (int, float))
            and not isinstance(item, bool)
            and math.isfinite(item)
            for item in (value, multiplier, offset)
        ):
            return None
        value = value * multiplier + offset
    else:
        return None
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    ):
        return value
    return None


def _estimate_dimensions(
    *, params: dict[str, Any], selected_profile: dict[str, Any] | None
) -> tuple[int, int, int, int, dict[str, Any]]:
    dimension_profile: dict[str, Any] = {}
    if isinstance(selected_profile, dict):
        raw_dimension = _profile_config(selected_profile).get("dimension_profile", {})
        if isinstance(raw_dimension, dict):
            dimension_profile = raw_dimension

    cells = None
    genes = None
    if dimension_profile:
        cells = _dimension_from_rule(params, dimension_profile.get("cells_param"))
        genes_param = dimension_profile.get("genes_param")
        genes = _dimension_from_rule(params, genes_param)
        if isinstance(genes_param, dict) and "fixed" not in genes_param:
            total = 0
            found = False
            for path in genes_param:
                value = _value_at_path(params, str(path))
                if isinstance(value, (int, float)) and not isinstance(value, bool):
                    total += int(value)
                    found = True
            if found:
                genes = total

    if not isinstance(cells, (int, float)) or isinstance(cells, bool):
        cells = _value_at_path(params, "num_cells")
    if not isinstance(genes, (int, float)) or isinstance(genes, bool):
        num_genes = _value_at_path(params, "num_genes")
        if isinstance(num_genes, (int, float)) and not isinstance(num_genes, bool):
            genes = int(num_genes)
        else:
            genes = sum(
                int(value)
                for value in (
                    _value_at_path(params, "num_tfs"),
                    _value_at_path(params, "num_targets"),
                    _value_at_path(params, "num_hks"),
                )
                if isinstance(value, (int, float)) and not isinstance(value, bool)
            )

    resolved_genes = max(1, int(genes or 100))
    resolved_cells = max(1, int(cells or 100))
    groups = max(0, int(dimension_profile.get("group_count", 0) or 0))
    population_count = max(0, int(dimension_profile.get("population_count", groups) or 0))
    return resolved_genes, resolved_cells, groups, population_count, dimension_profile


def _infer_tf_count(
    *,
    params: dict[str, Any],
    dimension_profile: dict[str, Any],
    genes: int,
) -> int | None:
    value = _value_at_path(params, "num_tfs")
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return max(0, int(value))
    genes_param = dimension_profile.get("genes_param")
    if not isinstance(genes_param, dict) or "num_tfs" not in genes_param:
        return None
    min_total = 0
    rules: dict[str, dict[str, Any]] = {}
    for path, raw_rule in genes_param.items():
        if not isinstance(raw_rule, dict):
            continue
        rule = {
            "fraction": float(raw_rule.get("fraction", 0) or 0),
            "min": int(raw_rule.get("min", 0) or 0),
        }
        rules[str(path)] = rule
        min_total += rule["min"]
    if not rules or min_total > genes:
        return None
    remaining = genes - min_total
    allocations = {
        path: int(rule["min"]) + int(math.floor(float(rule["fraction"]) * remaining))
        for path, rule in rules.items()
    }
    assigned = sum(allocations.values())
    order = sorted(
        rules,
        key=lambda path: (
            (float(rules[path]["fraction"]) * remaining)
            - math.floor(float(rules[path]["fraction"]) * remaining),
            path,
        ),
        reverse=True,
    )
    idx = 0
    while assigned < genes and order:
        allocations[order[idx % len(order)]] += 1
        assigned += 1
        idx += 1
    value = allocations.get("num_tfs")
    return max(0, int(value)) if isinstance(value, int) else None


def _dynamic_grn_flags(params: dict[str, Any]) -> dict[str, Any]:
    keywords = ("dynamic", "grn", "backbone")
    out: dict[str, Any] = {}
    for path, value in _flatten_values(params).items():
        lowered = path.lower()
        if not any(keyword in lowered for keyword in keywords):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            out[path] = value
    return out


def _simulation_cost_features(
    *,
    params: dict[str, Any],
    data_axes: dict[str, Any],
    truth_requirements: dict[str, Any],
    requested_extras: list[str],
    effective_extras: list[str],
    genes: int,
    cells: int,
    groups: int,
    population_count: int,
    dimension_profile: dict[str, Any],
) -> dict[str, Any]:
    contexts = list(parse_truth_requirements(truth_requirements).contexts)
    return {
        "data_axes": dict(data_axes),
        "truth_requirements": dict(truth_requirements),
        "expression_profile": str(data_axes.get("resolution", "")),
        "column_kind": str(data_axes.get("column_kind", "")),
        "experimental_design": str(data_axes.get("experimental_design", "")),
        "truth_context_families": contexts,
        "truth_context_count": len(contexts),
        "extras": list(effective_extras),
        "requested_extras": list(requested_extras),
        "effective_extras": list(effective_extras),
        "n_cells": int(cells),
        "n_genes": int(genes),
        "n_tfs": _infer_tf_count(
            params=params,
            dimension_profile=dimension_profile,
            genes=genes,
        ),
        "n_groups": int(groups),
        "population_count": int(population_count),
        "column_truth_requested": "column" in contexts,
        "dynamic_grn_flags": _dynamic_grn_flags(params),
    }


def _dimension_parameter_paths(profile: dict[str, Any]) -> set[str]:
    """Parameters varied by the declared size mapping, not its fixed modifiers.

    For example, SERGIO varies number_sc at fixed number_bins. The latter still
    changes the scientific configuration and must not disappear from matching.
    """
    dimensions = _profile_config(profile).get("dimension_profile", {})
    if not isinstance(dimensions, dict):
        return set()
    paths: set[str] = set()
    genes = dimensions.get("genes_param")
    if isinstance(genes, str):
        paths.add(genes)
    elif isinstance(genes, dict) and "fixed" not in genes:
        paths.update(path for path, rule in genes.items() if isinstance(rule, dict))
    cells = dimensions.get("cells_param")
    if isinstance(cells, str):
        paths.add(cells)
    elif isinstance(cells, dict) and isinstance(cells.get("param"), str):
        paths.add(cells["param"])
    return paths


def _dimensions_are_resolved(
    params: dict[str, Any], dimensions: dict[str, Any], *, has_external_inputs: bool = False
) -> bool:
    if has_external_inputs and any(
        isinstance(rule, dict) and "fixed" in rule
        for rule in (dimensions.get("genes_param"), dimensions.get("cells_param"))
    ):
        return False
    genes_rule = dimensions.get("genes_param")
    genes = _dimension_from_rule(params, genes_rule)
    if isinstance(genes_rule, dict) and "fixed" not in genes_rule:
        values = [_value_at_path(params, path) for path in genes_rule]
        genes = sum(values) if values and all(
            isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and value >= 0 for value in values
        ) else None
    cells = _dimension_from_rule(params, dimensions.get("cells_param"))
    return all(
        isinstance(value, (int, float)) and not isinstance(value, bool)
        and math.isfinite(value) and value > 0 for value in (genes, cells)
    )


def _select_cost_profile(
    *,
    simulator_id: str,
    cost_payload: dict[str, Any],
    data_axes: dict[str, Any],
    truth_requirements: dict[str, Any],
    requested_extras: list[str],
    effective_extras: list[str],
    input_ids: set[str],
    params: dict[str, Any],
    max_cores: int,
    max_ram_gb: float,
) -> tuple[dict[str, Any] | None, dict[str, Any], list[str]]:
    profiles = cost_payload.get("profiles")
    if not isinstance(profiles, list) or not profiles:
        return None, {}, [f"[{simulator_id}] cost.json contains no profiles."]

    requested = set(requested_extras)
    effective = set(effective_extras)
    params_flat = _flatten_values(params)
    candidates: list[tuple[tuple[int, ...], dict[str, Any], dict[str, Any]]] = []
    profile_matches = 0
    for idx, profile in enumerate(profiles):
        if not isinstance(profile, dict):
            continue
        config = _profile_config(profile)
        if config.get("data_axes") != data_axes:
            continue
        if config.get("truth_requirements") != truth_requirements:
            continue
        profile_matches += 1
        input_profile = _profile_input_profile(profile)
        profile_requested = _string_set(input_profile.get("requested_extras"))
        profile_effective = _string_set(input_profile.get("effective_extras"))
        profile_required = _string_set(input_profile.get("required_inputs_satisfied"))
        profile_optional = _string_set(input_profile.get("optional_inputs_provided"))
        profile_conditional = _string_set(input_profile.get("conditional_inputs_satisfied"))
        profile_inputs = profile_required | profile_optional | profile_conditional

        # The wrapper receives effective extras. Explicitly requesting an
        # already mandatory artifact (e.g. tf_list) adds no work. Retain the
        # request difference for auditing, but compare the actual workload.
        extra_over = profile_requested.difference(requested).difference(effective)
        extra_under = requested.difference(profile_requested).difference(profile_effective)
        effective_delta = profile_effective.symmetric_difference(effective)
        input_over = profile_inputs.difference(input_ids)
        input_under = input_ids.difference(profile_inputs)

        params_profile = _profile_params_profile(profile)
        cost_params = [
            str(item)
            for item in params_profile.get("cost_relevant_params", [])
            if isinstance(item, str) and item
        ]
        cost_values = params_profile.get("cost_relevant_values", {})
        if not isinstance(cost_values, dict):
            cost_values = {}
        # Older profiles list only some cost-relevant parameters, but retain the
        # complete resolved recipe. A change to an omitted simulation control
        # (for example Dyngen num_simulations) is not an exact configuration.
        base_values = _flatten_values(params_profile.get("resolved_base_params", {}))
        compared_values = {**base_values, **cost_values}
        compared_paths = set(base_values).union(cost_params)
        dimensional_paths = _dimension_parameter_paths(profile)
        parameter_differences = {
            path: {"calibrated": compared_values.get(path), "requested": params_flat.get(path)}
            for path in sorted(compared_paths)
            if path not in dimensional_paths and params_flat.get(path) != compared_values.get(path)
        }
        param_diffs = len(parameter_differences)

        source_modes = input_profile.get("input_source_modes", {})
        if not isinstance(source_modes, dict):
            source_modes = {}
        source_diffs = sum(
            1
            for path, value in source_modes.items()
            if _value_at_path(params, str(path)) != value
        )

        valid_points = [
            point for point in _runtime_points(profile)
            if int(point["threads"]) <= max_cores and float(point["ram_gb"]) <= max_ram_gb
        ]
        genes, cells, groups, populations, dimensions = _estimate_dimensions(
            params=params, selected_profile=profile
        )
        geometry_rank = 3
        for threads, ram in sorted({(int(p["threads"]), float(p["ram_gb"])) for p in valid_points}):
            nearest = _nearest_point(points=valid_points, genes=genes, cells=cells,
                                     groups=groups, threads=threads, ram_gb=ram)
            if nearest is not None:
                _, model = _estimate_supported_runtime(
                    points=valid_points, nearest=nearest, genes=genes, cells=cells,
                    groups=groups, population_count=populations, threads=threads, ram_gb=ram,
                    configuration_matches=True,
                    dimensions_resolved=_dimensions_are_resolved(
                        params, dimensions, has_external_inputs=bool(input_ids)
                    ),
                )
                geometry_rank = min(geometry_rank, {
                    "exact": 0, "interpolated": 1, "extrapolated": 2, "fallback": 3,
                }[model["estimation_method"]])
        extension_identity = config.get("extension_identity")
        # A recorded validating runner breaks otherwise equivalent ties. This
        # is provenance, not a claim that the planner revalidated its outputs.
        output_validation_recorded = isinstance(extension_identity, dict) and all(
            isinstance(extension_identity.get(key), str)
            and re.fullmatch(r"[0-9a-fA-F]{64}", extension_identity[key]) is not None
            for key in ("validation_sha256", "runner_sha256")
        )
        metadata = {
            "profile_id": str(profile.get("profile_id") or ""),
            "extra_over": sorted(extra_over),
            "extra_under": sorted(extra_under),
            "requested_extra_differences": sorted(profile_requested.symmetric_difference(requested)),
            "effective_delta": sorted(effective_delta),
            "input_over": sorted(input_over),
            "input_under": sorted(input_under),
            "param_difference_count": int(param_diffs),
            "source_mode_difference_count": int(source_diffs),
            "cost_relevant_params": cost_params,
            "dimension_parameters": sorted(dimensional_paths),
            "compared_parameter_paths": sorted(compared_paths.difference(dimensional_paths)),
            "parameter_differences": parameter_differences,
            "cost_relevant_values": cost_values,
            "input_source_modes": source_modes,
            "geometry_rank": geometry_rank,
            "output_validation_recorded": output_validation_recorded,
        }
        score = (
            1 if not valid_points else 0,
            len(extra_over) * 3 + len(extra_under),
            len(input_over) * 3 + len(input_under),
            len(effective_delta),
            param_diffs + source_diffs,
            geometry_rank,
            -len({(point["genes"], point["cells"]) for point in valid_points}),
            0 if output_validation_recorded else 1,
            idx,
        )
        candidates.append((score, profile, metadata))

    if profile_matches == 0:
        return None, {}, [
            f"[{simulator_id}] cost.json has no profile for requested data_axes/truth_requirements."
        ]
    if not candidates:
        return None, {}, [
            f"[{simulator_id}] cost.json has no compatible benchmark profile."
        ]

    _score, selected, metadata = min(candidates, key=lambda item: item[0])
    warnings: list[str] = []
    approximate_bits = [
        metadata["extra_over"],
        metadata["extra_under"],
        metadata["input_over"],
        metadata["input_under"],
        metadata["effective_delta"],
    ]
    if any(approximate_bits) or metadata["param_difference_count"] or metadata["source_mode_difference_count"]:
        warnings.append(
            f"[{simulator_id}] selected approximate cost profile {metadata['profile_id']}."
        )
    return selected, metadata, warnings


def _nearest_point(
    *, points: list[dict[str, Any]], genes: int, cells: int, groups: int, threads: int, ram_gb: float
) -> dict[str, Any] | None:
    same_resource = [
        point
        for point in points
        if int(point.get("threads", -1)) == int(threads)
        and round(float(point.get("ram_gb", -1.0)), 3) == round(float(ram_gb), 3)
    ]
    candidates = same_resource or points
    if not candidates:
        return None

    def score(point: dict[str, Any]) -> float:
        pg = max(1, int(point.get("genes", 1) or 1))
        pc = max(1, int(point.get("cells", 1) or 1))
        pgroups = max(1, int(point.get("groups", 0) or 1))
        group_term = 0.0 if groups <= 0 else abs(math.log(max(1, groups) / pgroups))
        return abs(math.log(genes / pg)) + abs(math.log(cells / pc)) + group_term

    return min(candidates, key=score)


def _estimate_supported_runtime(
    *, points: list[dict[str, Any]], nearest: dict[str, Any], genes: int,
    cells: int, groups: int, population_count: int, threads: int, ram_gb: float,
    configuration_matches: bool, dimensions_resolved: bool,
    statistic: str = "p90",
) -> tuple[float, dict[str, Any]]:
    """Interpolate measured durations only inside their actual convex support.

    Linear interpolation preserves startup overhead and stays within observed
    endpoint durations. Segments also support a fixed-gene profile or a measured
    diagonal, without claiming that a diagonal covers a two-dimensional region.
    Outside that support, nearby axis measurements may support a bounded
    affine extrapolation with nonnegative startup and marginal costs. Otherwise
    the square-root rule remains an explicitly uncalibrated heuristic.
    """
    if statistic not in {"p50", "p90"}:
        raise ValueError("Runtime statistic must be p50 or p90")
    same_resources = [
        point for point in points
        if int(point["threads"]) == threads
        and math.isclose(float(point["ram_gb"]), ram_gb, rel_tol=0, abs_tol=1e-6)
        and int(point.get("groups", 0)) == groups
        and int(point.get("population_count", point.get("groups", 0))) == population_count
        and point.get("status") == "ok"
    ]

    def seconds(point: dict[str, Any]) -> float:
        if statistic == "p50":
            return float(point["seconds_p50"])
        return max(float(point["seconds_p50"]), float(point["seconds_p90"])) * _runtime_penalty(point)

    # Duplicate coordinates cannot increase geometric support. Prefer the more
    # conservative duration, independently of input ordering.
    by_coordinate: dict[tuple[int, int], dict[str, Any]] = {}
    for point in same_resources:
        coordinate = (int(point["genes"]), int(point["cells"]))
        if coordinate not in by_coordinate or seconds(point) > seconds(by_coordinate[coordinate]):
            by_coordinate[coordinate] = point
    support = [by_coordinate[key] for key in sorted(by_coordinate)]
    valid_configuration = configuration_matches and dimensions_resolved
    nearest_genes = max(1, int(nearest["genes"]))
    nearest_cells = max(1, int(nearest["cells"]))
    group_scale = 1.0 if groups <= 0 else math.sqrt(groups / max(1, int(nearest.get("groups", 0))))
    heuristic_scale = math.sqrt((genes / nearest_genes) * (cells / nearest_cells)) * group_scale

    def measured_result(anchors: list[dict[str, Any]], weights: list[float], geometry: str):
        weights = [max(0.0, weight) for weight in weights]
        total = sum(weights)
        weights = [weight / total for weight in weights]
        estimate = sum(weight * seconds(point) for point, weight in zip(anchors, weights))
        return estimate, {
            "estimation_method": "exact" if len(anchors) == 1 else "interpolated",
            "calibrated": True,
            "geometry": geometry,
            "statistic": statistic,
            "same_resource_points": len(support),
            "anchors": [
                {"genes": int(point["genes"]), "cells": int(point["cells"]),
                 "seconds": round(seconds(point), 6), "weight": round(weight, 12)}
                for point, weight in zip(anchors, weights)
            ],
        }

    if valid_configuration and (genes, cells) in by_coordinate:
        return measured_result([by_coordinate[(genes, cells)]], [1.0], "point")

    if valid_configuration and len(support) >= 2:
        gene_span = max(1, max(int(p["genes"]) for p in support) - min(int(p["genes"]) for p in support))
        cell_span = max(1, max(int(p["cells"]) for p in support) - min(int(p["cells"]) for p in support))
        # Center on the query and normalize units before geometric comparisons.
        coordinates = [((int(p["genes"]) - genes) / gene_span,
                        (int(p["cells"]) - cells) / cell_span) for p in support]
        segments = []
        for i, j in itertools.combinations(range(len(support)), 2):
            ax, ay = coordinates[i]
            bx, by = coordinates[j]
            dx, dy = bx - ax, by - ay
            length_squared = dx * dx + dy * dy
            weight = -(ax * dx + ay * dy) / length_squared
            if (-1e-10 <= weight <= 1 + 1e-10
                    and math.hypot(ax + weight * dx, ay + weight * dy) <= 1e-10):
                segments.append((length_squared, i, j, weight))
        if segments:
            _, i, j, weight = min(segments)
            return measured_result([support[i], support[j]], [1 - weight, weight], "segment")

        triangles = []
        for i, j, k in itertools.combinations(range(len(support)), 3):
            ax, ay = coordinates[i]
            bx, by = coordinates[j]
            cx, cy = coordinates[k]
            determinant = (by - cy) * (ax - cx) + (cx - bx) * (ay - cy)
            if abs(determinant) <= 1e-12:
                continue
            wa = ((by - cy) * -cx + (cx - bx) * -cy) / determinant
            wb = ((cy - ay) * -cx + (ax - cx) * -cy) / determinant
            wc = 1 - wa - wb
            if min(wa, wb, wc) >= -1e-10:
                distance = sum(x * x + y * y for x, y in (coordinates[i], coordinates[j], coordinates[k]))
                triangles.append((distance, i, j, k, wa, wb, wc))
        if triangles:
            _, i, j, k, wa, wb, wc = min(triangles)
            return measured_result([support[i], support[j], support[k]], [wa, wb, wc], "triangle")

    if valid_configuration:
        # Only extrapolate along a measured axis (or constant aspect ratio).
        # Two diagonal points cannot identify separate gene/column effects.
        paths = [
            ("cells", cells, [p for p in support if int(p["genes"]) == genes]),
            ("genes", genes, [p for p in support if int(p["cells"]) == cells]),
            ("genes", genes, [p for p in support
                              if int(p["genes"]) * cells == int(p["cells"]) * genes]),
        ]
        for axis, target, candidates in paths:
            by_size = {int(p[axis]): p for p in candidates}
            sizes = sorted(by_size)
            if len(sizes) < 2 or sizes[0] <= target <= sizes[-1]:
                continue
            lo, hi = sizes[:2] if target < sizes[0] else sizes[-2:]
            if target < lo / 2 or target > hi * 2:
                continue
            t0, t1 = seconds(by_size[lo]), seconds(by_size[hi])
            slope = (t1 - t0) / (hi - lo)
            intercept = t0 - slope * lo
            if slope < 0 or intercept < 0:
                continue
            return intercept + slope * target, {
                "estimation_method": "extrapolated", "calibrated": False,
                "geometry": "measured_axis_affine_extrapolation", "statistic": statistic,
                "axis": axis, "same_resource_points": len(support),
                "startup_seconds": intercept, "seconds_per_unit": slope,
                "reason": "Nearby measurements support axis extrapolation; the requested size is unvalidated.",
                "anchors": [{"genes": int(by_size[s]["genes"]), "cells": int(by_size[s]["cells"]),
                             "seconds": seconds(by_size[s])} for s in (lo, hi)],
            }

    reason = (
        "The selected profile differs from the requested scientific configuration."
        if not configuration_matches else
        "The size mapping is not fully resolved from declared dimension rules."
        if not dimensions_resolved else
        "No successful points match the requested resources and group counts."
        if not support else
        "The requested size lies outside the measured convex support; a diagonal does not cover independent size changes."
    )
    return seconds(nearest) * heuristic_scale, {
        "estimation_method": "extrapolated" if valid_configuration and support else "fallback",
        "calibrated": False,
        "geometry": "square_root_size_heuristic",
        "statistic": statistic,
        "same_resource_points": len(support),
        "reason": reason,
        "anchors": [{"genes": nearest_genes, "cells": nearest_cells,
                     "seconds": round(seconds(nearest), 6)}],
    }


def _fallback_mode(
    *,
    simulator_id: str,
    run_id: str,
    spec: dict[str, Any],
    params: dict[str, Any],
    data_axes: dict[str, Any],
    truth_requirements: dict[str, Any],
    requested_extras: list[str],
    effective_extras: list[str],
    max_cores: int,
    max_ram_gb: float,
    eta_source: str,
    warnings: list[str],
) -> SimulatorRunMode:
    genes, cells, groups, population_count, dimension_profile = _estimate_dimensions(
        params=params, selected_profile=None
    )
    contexts = set(parse_truth_requirements(truth_requirements).contexts)
    extras_multiplier = (
        2.0 if "column" in contexts else (1.4 if "group" in contexts else 1.0)
    )
    eta = max(60.0, 0.04 * genes * cells * extras_multiplier)
    resources = resolve_simulator_runtime_resources(
        simulator_id=simulator_id,
        simulator_spec=spec,
        raw_resources={"threads": 1},
    )
    return SimulatorRunMode(
        run_id=run_id,
        simulator_id=simulator_id,
        threads=int(resources["threads"]),
        ram_gb=round(max(1.0, min(float(max_ram_gb), 4.0)), 3),
        eta_seconds=round(float(eta), 3),
        eta_source=eta_source,
        eta_provenance={
            "eta_source": "fallback",
            "estimation_method": "fallback",
            "calibrated": False,
            "warnings": warnings,
            "features": _simulation_cost_features(
                params=params,
                data_axes=data_axes,
                truth_requirements=truth_requirements,
                requested_extras=requested_extras,
                effective_extras=effective_extras,
                genes=genes,
                cells=cells,
                groups=groups,
                population_count=population_count,
                dimension_profile=dimension_profile,
            ),
            "limits": {"max_cores": int(max_cores), "max_ram_gb": float(max_ram_gb)},
        },
    )


def _estimate_run_modes(
    *,
    run: dict[str, Any],
    spec: dict[str, Any],
    data_axes: dict[str, Any],
    truth_requirements: dict[str, Any],
    requested_extras: list[str],
    effective_extras: list[str],
    input_ids: set[str],
    max_cores: int,
    max_ram_gb: float,
) -> tuple[list[SimulatorRunMode], list[str]]:
    simulator_id = str(run["simulator_id"])
    run_id = str(run["run_id"])
    params = dict(run.get("simulator_params", {}))
    cost_payload, load_warnings = _load_simulator_cost_payload(simulator_id)
    if cost_payload is None:
        return [
            _fallback_mode(
                simulator_id=simulator_id,
                run_id=run_id,
                spec=spec,
                params=params,
                data_axes=data_axes,
                truth_requirements=truth_requirements,
                requested_extras=requested_extras,
                effective_extras=effective_extras,
                max_cores=max_cores,
                max_ram_gb=max_ram_gb,
                eta_source="fallback_no_cost",
                warnings=load_warnings,
            )
        ], load_warnings

    selected_profile, profile_match, profile_warnings = _select_cost_profile(
        simulator_id=simulator_id,
        cost_payload=cost_payload,
        data_axes=data_axes,
        truth_requirements=truth_requirements,
        requested_extras=requested_extras,
        effective_extras=effective_extras,
        input_ids=input_ids,
        params=params,
        max_cores=max_cores,
        max_ram_gb=max_ram_gb,
    )
    warnings = [*load_warnings, *profile_warnings]
    if selected_profile is None:
        return [
            _fallback_mode(
                simulator_id=simulator_id,
                run_id=run_id,
                spec=spec,
                params=params,
                data_axes=data_axes,
                truth_requirements=truth_requirements,
                requested_extras=requested_extras,
                effective_extras=effective_extras,
                max_cores=max_cores,
                max_ram_gb=max_ram_gb,
                eta_source="fallback_no_matching_cost_profile",
                warnings=warnings,
            )
        ], warnings

    points = _runtime_points(selected_profile)
    genes, cells, groups, population_count, dimension_profile = _estimate_dimensions(
        params=params, selected_profile=selected_profile
    )
    cost_features = _simulation_cost_features(
        params=params,
        data_axes=data_axes,
        truth_requirements=truth_requirements,
        requested_extras=requested_extras,
        effective_extras=effective_extras,
        genes=genes,
        cells=cells,
        groups=groups,
        population_count=population_count,
        dimension_profile=dimension_profile,
    )
    candidate_resources = sorted(
        {
            (int(point["threads"]), round(float(point["ram_gb"]), 3))
            for point in points
            if int(point["threads"]) <= max_cores and float(point["ram_gb"]) <= max_ram_gb
        }
    )
    dimensions_resolved = _dimensions_are_resolved(
        params, dimension_profile, has_external_inputs=bool(input_ids)
    )
    modes: list[SimulatorRunMode] = []
    for threads, ram_gb in candidate_resources:
        try:
            resolved_resources = resolve_simulator_runtime_resources(
                simulator_id=simulator_id,
                simulator_spec=spec,
                raw_resources={"threads": int(threads)},
            )
        except ValueError:
            continue
        nearest = _nearest_point(
            points=points,
            genes=genes,
            cells=cells,
            groups=groups,
            threads=threads,
            ram_gb=ram_gb,
        )
        if nearest is None:
            continue
        nearest_genes = max(1, int(nearest.get("genes", genes) or genes))
        nearest_cells = max(1, int(nearest.get("cells", cells) or cells))
        p50 = float(nearest["seconds_p50"])
        p90 = float(nearest["seconds_p90"])
        robust_base = max(p90, p50)
        configuration_matches = not any(profile_match.get(key) for key in (
            "extra_over", "extra_under", "input_over", "input_under", "effective_delta",
            "param_difference_count", "source_mode_difference_count",
        ))
        estimated_seconds, size_model = _estimate_supported_runtime(
            points=points, nearest=nearest, genes=genes, cells=cells, groups=groups,
            population_count=population_count, threads=threads, ram_gb=ram_gb,
            configuration_matches=configuration_matches,
            dimensions_resolved=dimensions_resolved,
        )
        typical_seconds, typical_model = _estimate_supported_runtime(
            points=points, nearest=nearest, genes=genes, cells=cells, groups=groups,
            population_count=population_count, threads=threads, ram_gb=ram_gb,
            configuration_matches=configuration_matches,
            dimensions_resolved=dimensions_resolved,
            statistic="p50",
        )
        # Keep ETA as a conservative planning budget for existing consumers.
        # Report the central prediction separately; a p90 based on three
        # repeats is not a calibrated 90% prediction interval.
        estimated_seconds = max(estimated_seconds, typical_seconds)
        eta = max(0.1, estimated_seconds)
        size_scale = estimated_seconds / max(1e-12, robust_base * _runtime_penalty(nearest))
        profile_id = str(selected_profile.get("profile_id") or "")
        provenance_warnings = list(warnings)
        dimension_semantics = _profile_config(selected_profile).get("dimension_semantics", {})
        if dimension_semantics.get("cells") == "requested_cell_budget":
            warning = (f"[{simulator_id}] Cost coordinates describe requested cell budgets; native snapshot "
                       "sampling can return fewer cells when backbone branches are undersampled.")
            provenance_warnings.append(warning)
            if warning not in warnings:
                warnings.append(warning)
        provenance_warnings.extend(nearest.get("feature_vector", {}).get("validation_warnings", []))
        if not size_model["calibrated"]:
            warning = (
                f"[{simulator_id}] ETA uses an uncalibrated scheduling heuristic: "
                + size_model["reason"]
            )
            provenance_warnings.append(warning)
            if warning not in warnings:
                warnings.append(warning)
        if nearest.get("status") == "partial":
            provenance_warnings.append(
                "nearest benchmark point has partial success; ETA includes risk penalty"
            )
        modes.append(
            SimulatorRunMode(
                run_id=run_id,
                simulator_id=simulator_id,
                threads=int(resolved_resources["threads"]),
                ram_gb=round(float(ram_gb), 3),
                eta_seconds=round(float(eta), 3),
                eta_source="cost_profile",
                eta_provenance={
                    "policy_version": ETA_ESTIMATION_POLICY_VERSION,
                    "eta_source": "cost_profile",
                    "estimation_method": size_model["estimation_method"],
                    "calibrated": size_model["calibrated"],
                    "runtime_estimates": {
                        "typical_seconds": round(max(0.1, typical_seconds), 6),
                        "planning_seconds": round(eta, 6),
                        "typical_statistic": "measured_p50",
                        "planning_statistic": "measured_p90_with_failure_penalty",
                        "typical_size_model": typical_model,
                        "prediction_interval_calibrated": False,
                    },
                    "cost_profile": {
                        "simulator_id": simulator_id,
                        "profile_id": profile_id,
                        "match": profile_match,
                        "dimension_profile": dimension_profile,
                        "dimension_semantics": dimension_semantics,
                        "features": cost_features,
                        "nearest_runtime_point": {
                            "genes": nearest_genes,
                            "cells": nearest_cells,
                            "groups": int(nearest.get("groups", 0) or 0),
                            "population_count": int(nearest.get("population_count", 0) or 0),
                            "threads": int(nearest.get("threads", threads)),
                            "ram_gb": round(float(nearest.get("ram_gb", ram_gb)), 3),
                            "status": str(nearest.get("status") or ""),
                            "seconds_p50": round(float(p50), 6),
                            "seconds_p90": round(float(p90), 6),
                            "ok_rate": nearest.get("ok_rate"),
                            "observed_dimensions": nearest.get("feature_vector", {}).get("observed_dimensions", []),
                        },
                        "size_scale": round(float(size_scale), 6),
                        "estimation_method": size_model["estimation_method"],
                        "size_model": size_model,
                        "risk_penalty": round(float(_runtime_penalty(nearest)), 6),
                        "warnings": provenance_warnings,
                    },
                },
            )
        )
    if not modes:
        warnings.append(
            f"[{simulator_id}] cost.json has no usable runtime point under resource limits."
        )
        return [
            _fallback_mode(
                simulator_id=simulator_id,
                run_id=run_id,
                spec=spec,
                params=params,
                data_axes=data_axes,
                truth_requirements=truth_requirements,
                requested_extras=requested_extras,
                effective_extras=effective_extras,
                max_cores=max_cores,
                max_ram_gb=max_ram_gb,
                eta_source="fallback_no_usable_runtime_point",
                warnings=warnings,
            )
        ], warnings
    return _prune_modes(modes)[:8], warnings


def _prune_modes(modes: list[SimulatorRunMode]) -> list[SimulatorRunMode]:
    kept: list[SimulatorRunMode] = []
    for mode in sorted(modes, key=lambda item: (item.eta_seconds, item.threads, item.ram_gb)):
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


def _task_items_for_modes(
    *, tasks: list[dict[str, Any]], modes_by_run_id: dict[str, SimulatorRunMode]
) -> list[SimulatorTaskItem]:
    items: list[SimulatorTaskItem] = []
    for task in tasks:
        mode = modes_by_run_id[str(task["run_id"])]
        items.append(
            SimulatorTaskItem(
                task_id=str(task["task_id"]),
                run_id=str(task["run_id"]),
                simulator_id=str(task["simulator_id"]),
                threads=mode.threads,
                ram_gb=mode.ram_gb,
                eta_seconds=mode.eta_seconds,
                eta_source=mode.eta_source,
                eta_provenance=mode.eta_provenance,
            )
        )
    return items


def _build_waves(
    *,
    items: list[SimulatorTaskItem],
    max_parallel_tasks: int,
    max_cores: int,
    max_ram_gb: float,
) -> tuple[list[SimulatorWave], float]:
    waves: list[SimulatorWave] = []
    for item in sorted(items, key=lambda task: task.eta_seconds, reverse=True):
        best_idx = None
        best_score = None
        for idx, wave in enumerate(waves):
            if len(wave.tasks) >= max_parallel_tasks:
                continue
            next_threads = wave.threads_used + item.threads
            next_ram = wave.ram_gb_used + item.ram_gb
            if next_threads > max_cores or next_ram > max_ram_gb:
                continue
            eta_increase = max(0.0, item.eta_seconds - wave.eta_seconds)
            residual = (max_cores - next_threads) + (max_ram_gb - next_ram)
            score = (eta_increase, residual)
            if best_score is None or score < best_score:
                best_score = score
                best_idx = idx
        if best_idx is None:
            waves.append(
                SimulatorWave(
                    index=len(waves) + 1,
                    threads_used=item.threads,
                    ram_gb_used=round(item.ram_gb, 3),
                    eta_seconds=item.eta_seconds,
                    tasks=[item],
                )
            )
        else:
            wave = waves[best_idx]
            waves[best_idx] = SimulatorWave(
                index=wave.index,
                threads_used=wave.threads_used + item.threads,
                ram_gb_used=round(wave.ram_gb_used + item.ram_gb, 3),
                eta_seconds=max(wave.eta_seconds, item.eta_seconds),
                tasks=wave.tasks + [item],
            )
    total = round(sum(wave.eta_seconds for wave in waves), 3)
    return waves, total


def _choose_modes_and_waves(
    *,
    run_ids: list[str],
    mode_options_by_run: dict[str, list[SimulatorRunMode]],
    tasks: list[dict[str, Any]],
    max_parallel_tasks: int,
    max_cores: int,
    max_ram_gb: float,
) -> tuple[dict[str, SimulatorRunMode], list[SimulatorWave], float]:
    option_lists = [mode_options_by_run[run_id] for run_id in run_ids]
    total_combinations = 1
    for options in option_lists:
        total_combinations *= max(1, len(options))
    if total_combinations > 4096:
        option_lists = [options[:4] for options in option_lists]

    best: tuple[float, int, float, dict[str, SimulatorRunMode], list[SimulatorWave]] | None = None
    for combo in itertools.product(*option_lists):
        selected = {mode.run_id: mode for mode in combo}
        items = _task_items_for_modes(tasks=tasks, modes_by_run_id=selected)
        waves, total_eta = _build_waves(
            items=items,
            max_parallel_tasks=max_parallel_tasks,
            max_cores=max_cores,
            max_ram_gb=max_ram_gb,
        )
        resource_sum = sum(item.threads + item.ram_gb for item in items)
        score = (total_eta, len(waves), resource_sum, selected, waves)
        if best is None or score[:3] < best[:3]:
            best = score
    if best is None:
        raise ValueError("No simulator run mode combination could be planned")
    return best[3], best[4], round(best[0], 3)


def _wave_payloads(waves: list[SimulatorWave]) -> tuple[list[dict[str, Any]], dict[str, tuple[float, float, int]]]:
    payloads: list[dict[str, Any]] = []
    task_windows: dict[str, tuple[float, float, int]] = {}
    cursor = 0.0
    for idx, wave in enumerate(waves, start=1):
        start = round(cursor, 3)
        end = round(cursor + wave.eta_seconds, 3)
        cursor = end
        tasks_payload = []
        for task in sorted(wave.tasks, key=lambda item: item.task_id):
            task_windows[task.task_id] = (start, round(start + task.eta_seconds, 3), idx)
            tasks_payload.append(
                {
                    "task_id": task.task_id,
                    "run_id": task.run_id,
                    "simulator_id": task.simulator_id,
                    "threads": task.threads,
                    "ram_gb": task.ram_gb,
                    "eta_seconds": task.eta_seconds,
                    "eta_source": task.eta_source,
                    "eta_start_seconds": start,
                    "eta_end_seconds": round(start + task.eta_seconds, 3),
                }
            )
        payloads.append(
            {
                "index": idx,
                "threads_used": wave.threads_used,
                "ram_gb_used": wave.ram_gb_used,
                "eta_seconds": round(wave.eta_seconds, 3),
                "eta_start_seconds": start,
                "eta_end_seconds": end,
                "tasks": tasks_payload,
            }
        )
    return payloads, task_windows


def apply_simulator_cost_plan(
    *,
    runs: list[dict[str, Any]],
    tasks: list[dict[str, Any]],
    catalog: dict[str, dict[str, Any]],
    data_axes: dict[str, Any],
    truth_requirements: dict[str, Any],
    requested_extras: list[str],
    effective_extras: list[str],
    input_ids: set[str],
    max_parallel_tasks: int,
    max_cores: int,
    max_ram_gb: float,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, Any]]:
    if not runs or not tasks:
        return runs, tasks, {
            "max_parallel_tasks": max_parallel_tasks,
            "max_cores": max_cores,
            "max_ram_gb": float(max_ram_gb),
            "eta_total_seconds": 0.0,
            "waves": [],
            "warnings": [],
        }

    mode_options_by_run: dict[str, list[SimulatorRunMode]] = {}
    warnings: list[str] = []
    run_ids = [str(run["run_id"]) for run in runs]
    for run in runs:
        simulator_id = str(run["simulator_id"])
        modes, run_warnings = _estimate_run_modes(
            run=run,
            spec=catalog[simulator_id],
            data_axes=data_axes,
            truth_requirements=truth_requirements,
            requested_extras=requested_extras,
            effective_extras=effective_extras,
            input_ids=input_ids,
            max_cores=max_cores,
            max_ram_gb=max_ram_gb,
        )
        mode_options_by_run[str(run["run_id"])] = modes
        warnings.extend(run_warnings)

    selected_modes, waves, total_eta = _choose_modes_and_waves(
        run_ids=run_ids,
        mode_options_by_run=mode_options_by_run,
        tasks=tasks,
        max_parallel_tasks=max_parallel_tasks,
        max_cores=max_cores,
        max_ram_gb=max_ram_gb,
    )
    wave_payloads, task_windows = _wave_payloads(waves)

    updated_runs: list[dict[str, Any]] = []
    for run in runs:
        mode = selected_modes[str(run["run_id"])]
        run_task_windows = [
            task_windows[str(task["task_id"])]
            for task in tasks
            if str(task["run_id"]) == str(run["run_id"])
        ]
        run_start = min((item[0] for item in run_task_windows), default=0.0)
        run_end = max((item[1] for item in run_task_windows), default=0.0)
        payload = dict(run)
        payload["runtime_resources"] = {"threads": mode.threads}
        payload["ram_gb"] = mode.ram_gb
        payload["eta_seconds"] = round(run_end - run_start, 3)
        payload["eta_source"] = mode.eta_source
        payload["eta_start_seconds"] = round(run_start, 3)
        payload["eta_end_seconds"] = round(run_end, 3)
        payload["eta_provenance"] = mode.eta_provenance
        updated_runs.append(payload)

    updated_tasks: list[dict[str, Any]] = []
    for task in tasks:
        mode = selected_modes[str(task["run_id"])]
        start, end, wave_idx = task_windows[str(task["task_id"])]
        payload = dict(task)
        payload["runtime_resources"] = {"threads": mode.threads}
        payload["ram_gb"] = mode.ram_gb
        payload["eta_seconds"] = mode.eta_seconds
        payload["eta_source"] = mode.eta_source
        payload["eta_start_seconds"] = round(start, 3)
        payload["eta_end_seconds"] = round(end, 3)
        payload["eta_wave"] = wave_idx
        payload["eta_provenance"] = mode.eta_provenance
        updated_tasks.append(payload)

    execution = {
        "max_parallel_tasks": int(max_parallel_tasks),
        "max_cores": int(max_cores),
        "max_ram_gb": round(float(max_ram_gb), 3),
        "eta_total_seconds": round(total_eta, 3),
        "waves": wave_payloads,
        "warnings": sorted(dict.fromkeys(warnings)),
    }
    return updated_runs, updated_tasks, execution
