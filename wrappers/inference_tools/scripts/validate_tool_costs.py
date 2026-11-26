"""Validate tool cost.json files against the tool cost JSON Schema.

Usage examples:
1) Validate every cost profile:
   python validate_tool_costs.py

2) Validate only selected tools:
   python validate_tool_costs.py --tool genie3 --tool scmtni

Exit codes:
- 0: all selected cost profiles are valid
- 1: one or more cost profiles are invalid / unreadable
- 2: usage/runtime error (missing schema, unknown tool ids, etc.)
"""

from __future__ import annotations

import argparse
import math
from itertools import combinations
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError, ValidationError
from andrea.core.commands.infer_network.commons.cost_inputs import benchmark_series
from shared.catalog_tools import (
    CATALOG_ROOT,
    DEFAULT_CATALOG_TOOLS_ROOT,
    discover_catalog_tool_dirs,
    load_json,
    load_toolspec,
    select_tools,
)
from shared.benchmark_profiles import (
    DEFAULT_COST_PROFILES_DIR,
    load_profile_config,
    resolve_benchmark_profiles,
    physical_execution_capabilities,
)
from shared.temporal_cost_coverage import temporal_calibration_coverage
from shared.benchmark_inputs import benchmark_temporal_columns, validate_temporal_fixture
from shared.param_profiles import DEFAULT_PARAM_OVERRIDES_DIR
from shared.representative_profiles import (
    load_representative_profiles,
    representative_fingerprint,
    representative_profile_errors,
)

_BENCHMARK_ROOT = Path(__file__).resolve().parents[3]
if str(_BENCHMARK_ROOT) not in sys.path:
    sys.path.insert(0, str(_BENCHMARK_ROOT))
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from benchmark_support import (
    atomic_json,
    build_context_fingerprint,
    profile_fingerprint,
    provenance_errors,
    release_profile_errors,
    runtime_point_errors,
)

DEFAULT_SCHEMA_PATH = CATALOG_ROOT / "schemas" / "toolcost.schema.json"


@dataclass(frozen=True)
class ValidationCounters:
    valid: int = 0
    invalid: int = 0

    @property
    def checked(self) -> int:
        return self.valid + self.invalid


def to_json_pointer(error: ValidationError) -> str:
    if not error.path:
        return "(root)"
    return "/" + "/".join(str(part) for part in error.path)


def build_validator(schema: Any) -> Draft202012Validator:
    try:
        validator = Draft202012Validator(schema)
        validator.check_schema(schema)
    except SchemaError as exc:
        raise RuntimeError(f"Invalid JSON Schema: {exc.message}") from exc
    return validator


def validate_instance(
    validator: Draft202012Validator,
    instance: Any,
) -> list[ValidationError]:
    return sorted(validator.iter_errors(instance), key=lambda err: list(err.path))


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Validate every catalog cost.json against toolcost.schema.json."
    )
    parser.add_argument(
        "--schema",
        type=Path,
        default=DEFAULT_SCHEMA_PATH,
        help=f"Path to tool cost schema. Default: {DEFAULT_SCHEMA_PATH}",
    )
    parser.add_argument(
        "--catalog-tools-root",
        type=Path,
        default=DEFAULT_CATALOG_TOOLS_ROOT,
        help=f"Path to catalog tools directory. Default: {DEFAULT_CATALOG_TOOLS_ROOT}",
    )
    parser.add_argument(
        "--tool",
        action="append",
        default=[],
        help="Tool id to validate (repeatable). If omitted, validates all cost.json files.",
    )
    parser.add_argument(
        "--fail-fast",
        action="store_true",
        help="Stop at the first invalid cost profile.",
    )
    parser.add_argument(
        "--require",
        action="store_true",
        help="Fail if any selected tool has no cost.json.",
    )
    parser.add_argument(
        "--require-provenance",
        action="store_true",
        help="Require current catalog image/spec provenance and at least three timing repeats.",
    )
    parser.add_argument(
        "--cost-profiles-dir", type=Path, default=DEFAULT_COST_PROFILES_DIR
    )
    parser.add_argument(
        "--param-overrides-dir", type=Path, default=DEFAULT_PARAM_OVERRIDES_DIR
    )
    parser.add_argument(
        "--coverage-report",
        type=Path,
        help="Write measured versus planned dimension coverage separately from schema validity.",
    )
    parser.add_argument(
        "--require-coverage",
        action="store_true",
        help="Require complete planned coverage across independently variable axes; honor the fixed feature count of supported pretrained models.",
    )
    parser.add_argument(
        "--require-attempts",
        action="store_true",
        help="Require every declared repetition slot to have a verified terminal outcome, including timeout/OOM/error. Numerical calibration coverage remains separate.",
    )
    return parser.parse_args(argv)


def attempt_coverage(instance: dict, planned_profile_ids=None) -> dict:
    """Report terminal execution coverage without inventing successful timings."""
    profiles = instance.get("profiles", [])
    present = {profile.get("profile_id"): profile for profile in profiles}
    wanted = set(planned_profile_ids or present)
    expected = {
        name: present.get(name, {}).get("benchmark_config", {}).get("profile_sha256")
        for name in wanted
    }
    errors = release_profile_errors(
        instance, expected, require_attempts=True, require_successful=False
    )
    reports = []
    for profile in profiles:
        config = profile.get("benchmark_config", {})
        points = profile.get("runtime_points", [])
        declared = config.get("planned_points")
        expected_points = (
            {
                (p["genes"], p["columns"], p["threads"], float(p["ram_gb"]))
                for p in declared
            }
            if declared is not None
            else {
                (size["genes"], size["columns"], threads, float(ram))
                for size in config.get("sizes", [])
                for threads in config.get("threads_tested", [])
                for ram in config.get("ram_gb_tested", [])
            }
        )
        terminal = {
            (point["genes"], point["columns"], point["threads"], float(point["ram_gb"]))
            for point in points
            if not runtime_point_errors(
                point, repeats=config.get("repeats"), require_attempts=True
            )
        }
        reports.append(
            {
                "profile_id": profile.get("profile_id"),
                "planned_points": len(expected_points),
                "terminal_points": len(terminal),
                "actual_attempts": sum(
                    point.get("repeats_total", 0) for point in points
                ),
                "successful_attempts": sum(
                    point.get("repeats_ok", 0) for point in points
                ),
                "failed_attempts": sum(
                    point.get("repeats_failed", 0) for point in points
                ),
                "pending_points": [
                    dict(zip(("genes", "columns", "threads", "ram_gb"), point))
                    for point in sorted(expected_points - terminal)
                ],
                "complete": bool(expected_points and expected_points == terminal),
            }
        )
    return {
        "complete": not errors,
        "profiles": reports,
        "errors": errors,
        "interpretation": "Terminal attempts include genuine timeouts and errors. They are not successful timing support or independent predictive validation.",
    }


def coverage_for_profile(
    profile: dict,
    planned_sizes: list[dict] | None = None,
    *,
    fixed_columns: int | None = None,
) -> dict:
    """Describe measured support without treating its bounding box as calibrated."""
    config = profile.get("benchmark_config", {})
    declared = config.get("planned_points")
    expected = (
        {(p["genes"], p["columns"], p["threads"], float(p["ram_gb"])) for p in declared}
        if declared is not None
        else {
            (s["genes"], s["columns"], t, float(r))
            for s in config.get("sizes", [])
            for t in config.get("threads_tested", [])
            for r in config.get("ram_gb_tested", [])
        }
    )
    measured = {
        (p["genes"], p["columns"], p["threads"], float(p["ram_gb"]))
        for p in profile.get("runtime_points", [])
        if p.get("status") in {"ok", "partial"}
        and p.get("repeats_ok", 0) >= max(3, config.get("repeats", 3))
        and all(
            isinstance(p.get(key), (int, float))
            and not isinstance(p[key], bool)
            and math.isfinite(p[key])
            and p[key] > 0
            for key in ("seconds_p50", "seconds_p90")
        )
    }
    planned_geometry = {
        (s["genes"], s["columns"]) for s in (planned_sizes or config.get("sizes", []))
    }
    resources = sorted({(p[2], p[3]) for p in measured | expected})
    resource_reports = []
    for threads, ram in resources:
        points = {(g, c) for g, c, t, r in measured if (t, r) == (threads, ram)}
        genes, columns = sorted({g for g, _ in points}), sorted({c for _, c in points})
        gene_slices = [
            {"columns": c, "genes": sorted(g for g, col in points if col == c)}
            for c in columns
        ]
        column_slices = [
            {"genes": g, "columns": sorted(c for gen, c in points if gen == g)}
            for g in genes
        ]
        rectangles = [
            {"genes": [g1, g2], "columns": [c1, c2]}
            for g1, g2 in combinations(genes, 2)
            for c1, c2 in combinations(columns, 2)
            if {(g1, c1), (g1, c2), (g2, c1), (g2, c2)} <= points
        ]
        independent = (
            max((len(s["genes"]) for s in gene_slices), default=0) >= 3
            and max((len(s["columns"]) for s in column_slices), default=0) >= 3
        )
        constrained = (
            fixed_columns is not None
            and len(genes) >= 3
            and columns == [fixed_columns]
            and bool(planned_geometry)
            and all(c == fixed_columns for _, c in planned_geometry)
        )
        holes = sorted({(g, c) for g in genes for c in columns} - points)
        missing = sorted(planned_geometry - points)
        resource_reports.append(
            {
                "threads": threads,
                "ram_gb": ram,
                "measured_size_count": len(points),
                "failed_repetitions": sum(
                    p.get("repeats_failed", 0)
                    for p in profile.get("runtime_points", [])
                    if (p.get("threads"), p.get("ram_gb")) == (threads, ram)
                ),
                "measured_sizes": [
                    {"genes": g, "columns": c} for g, c in sorted(points)
                ],
                "gene_levels": genes,
                "column_levels": columns,
                "genes_at_fixed_columns": gene_slices,
                "columns_at_fixed_genes": column_slices,
                "bounding_box": (
                    {
                        "genes": [min(genes), max(genes)],
                        "columns": [min(columns), max(columns)],
                    }
                    if points
                    else None
                ),
                "unmeasured_cross_combinations": [
                    {"genes": g, "columns": c} for g, c in holes
                ],
                "measured_rectangles": rectangles,
                "planned_sizes_missing": [
                    {"genes": g, "columns": c} for g, c in missing
                ],
                "independent_axis_coverage": independent,
                "fixed_columns_contract": fixed_columns,
                "model_constrained_axis_coverage": constrained,
                "calibration_adequate_for_planned_range": bool(
                    ((independent and rectangles) or constrained) and not missing
                ),
                "status": (
                    "single_size"
                    if len(points) == 1
                    else (
                        "no_successful_measurements"
                        if not points
                        else (
                            "model_constrained_axis"
                            if constrained
                            else (
                                "independent_axes"
                                if independent
                                else "confounded_or_sparse_axes"
                            )
                        )
                    )
                ),
            }
        )
    return {
        "profile_id": profile.get("profile_id"),
        "declared_matrix_complete": bool(expected and expected <= measured),
        "declared_points": len(expected),
        "successful_points": len(measured),
        "declared_points_missing": [
            dict(zip(("genes", "columns", "threads", "ram_gb"), p))
            for p in sorted(expected - measured)
        ],
        "planned_sizes": [
            {"genes": g, "columns": c} for g, c in sorted(planned_geometry)
        ],
        "resources": resource_reports,
        "calibration_adequate_for_planned_range": bool(
            expected
            and expected <= measured
            and any(
                r["calibration_adequate_for_planned_range"] for r in resource_reports
            )
        ),
        "interpretation": "Measured rectangles and independent axis slices describe support. A bounding box alone is not evidence of interpolation accuracy; extrapolation and held-out prediction accuracy require separate validation.",
    }


def calibration_coverage(
    instance: dict,
    planned: dict[str, list[dict]] | None = None,
    *,
    tool_id: str | None = None,
    temporal_recipe: dict | None = None,
    representative_recipes: Sequence[dict] = (),
) -> dict:
    attempts = attempt_coverage(instance, set(planned or {}))
    if temporal_recipe is not None:
        registered = {recipe["profile_id"]: recipe for recipe in representative_recipes}
        representatives = {}
        baseline = []
        for profile in instance.get("profiles", []):
            profile_id = profile["profile_id"]
            if profile_id in registered:
                representatives.setdefault(profile_id, []).append(profile)
            else:
                baseline.append(profile)
        report = temporal_calibration_coverage({**instance, "profiles": baseline}, temporal_recipe)
        for profile_id, recipe in registered.items():
            config = recipe["benchmark_config"]
            expected = {
                (fixture["genes"], fixture["columns"], config["threads_tested"][0],
                 float(config["ram_gb_tested"][0]))
                for fixture in recipe["fixtures"]
            }
            matches = representatives.get(profile_id, [])
            accepted = set()
            if len(matches) == 1:
                for point in matches[0]["runtime_points"]:
                    if (
                        point.get("repeats_ok") == config["repeats"]
                        and all(
                            type(point.get(stat)) in {int, float}
                            and math.isfinite(point[stat]) and point[stat] > 0
                            for stat in ("seconds_p50", "seconds_p90")
                        )
                    ):
                        accepted.add(
                            (point["genes"], point["columns"], point["threads"],
                             float(point["ram_gb"]))
                        )
            adequate = (
                len(matches) == 1 and accepted == expected
                and len(expected) == len(matches[0]["runtime_points"])
                and not representative_profile_errors(
                    {"profiles": matches}, [recipe]
                )
            )
            report["profiles"].append({
                "profile_id": profile_id,
                "declared_points": len(expected),
                "successful_points": len(expected & accepted),
                "calibration_adequate_for_planned_range": adequate,
            })
            report["required_successful_repetitions"] += len(expected) * config["repeats"]
            if adequate:
                report["retained_successful_repetitions"] += len(accepted) * config["repeats"]
            report["calibration_adequate_for_planned_range"] &= adequate
            if not matches:
                report["missing_profiles"].append(profile_id)
        report["attempt_coverage"] = attempts
        return report
    planned = planned or {}
    profiles = []
    for profile in instance.get("profiles", []):
        params = (
            profile.get("benchmark_config", {})
            .get("params_profile", {})
            .get("resolved_params", {})
        )
        # The bundled DigNet/PLaNet CSV checkpoints require 100 expression
        # features. With metacell disabled, input columns cannot be varied.
        # This exception is deliberately tied to known integrations and actual
        # resolved parameters, never an arbitrary "complete" recipe annotation.
        fixed_columns = (
            100
            if tool_id in {"dignet", "planet"} and params.get("metacell") is False
            else None
        )
        profiles.append(
            coverage_for_profile(
                profile,
                planned.get(profile.get("profile_id")),
                fixed_columns=fixed_columns,
            )
        )
    present = {p["profile_id"] for p in profiles}
    missing = sorted(set(planned) - present)
    return {
        "profiles": profiles,
        "attempt_coverage": attempts,
        "missing_profiles": missing,
        "calibration_adequate_for_planned_range": bool(
            profiles
            and not missing
            and all(p["calibration_adequate_for_planned_range"] for p in profiles)
        ),
    }


def discover_cost_files(catalog_tools_root: Path) -> list[tuple[str, Path]]:
    return [
        (tool_id, tool_dir / "cost.json")
        for tool_id, tool_dir in discover_catalog_tool_dirs(
            catalog_tools_root, required_filename="cost.json"
        )
    ]


def discover_input_keys(input_specs_root: Path) -> set[str]:
    if not input_specs_root.exists() or not input_specs_root.is_dir():
        raise RuntimeError(f"Invalid input specs root: {input_specs_root}")
    return {
        path.stem
        for path in input_specs_root.iterdir()
        if path.is_file() and path.suffix == ".json"
    }


def _input_entries(
    toolspec: dict[str, Any],
    field: str,
    *,
    delivery: str | None = None,
) -> set[str]:
    extra_inputs = toolspec.get("extra_inputs", {})
    if not isinstance(extra_inputs, dict):
        return set()
    raw_entries = extra_inputs.get(field, [])
    if not isinstance(raw_entries, list):
        return set()
    out: set[str] = set()
    for entry in raw_entries:
        if not isinstance(entry, dict):
            continue
        if delivery is not None and entry.get("delivery") != delivery:
            continue
        input_key = str(entry.get("input", "")).strip()
        if input_key:
            out.add(input_key)
    return out


def _conditional_rules(toolspec: dict[str, Any]) -> list[dict[str, Any]]:
    extra_inputs = toolspec.get("extra_inputs", {})
    if not isinstance(extra_inputs, dict):
        return []
    raw_rules = extra_inputs.get("conditional_required", [])
    if not isinstance(raw_rules, list):
        return []
    return [rule for rule in raw_rules if isinstance(rule, dict)]


def _string_set(value: Any) -> set[str]:
    if not isinstance(value, list):
        return set()
    return {
        str(item).strip() for item in value if isinstance(item, str) and item.strip()
    }


def _compare_values(*, actual: Any, op: str, expected: Any) -> bool:
    if op == "eq":
        return actual == expected
    if op == "ne":
        return actual != expected
    if op == "in":
        return isinstance(expected, list) and actual in expected
    if op == "not_in":
        return isinstance(expected, list) and actual not in expected

    if (
        isinstance(actual, bool)
        or isinstance(expected, bool)
        or not isinstance(actual, (int, float))
        or not isinstance(expected, (int, float))
    ):
        return False

    actual_num = float(actual)
    expected_num = float(expected)
    if op == "gt":
        return actual_num > expected_num
    if op == "gte":
        return actual_num >= expected_num
    if op == "lt":
        return actual_num < expected_num
    if op == "lte":
        return actual_num <= expected_num
    return False


def _resolved_param_value(
    *,
    param_name: str,
    resolved_params: dict[str, Any],
    toolspec: dict[str, Any],
) -> Any:
    if param_name in resolved_params:
        return resolved_params.get(param_name)
    params = toolspec.get("params", {})
    if isinstance(params, dict):
        param_def = params.get(param_name)
        if isinstance(param_def, dict):
            return param_def.get("default")
    return None


def _conditional_rule_matches(
    *,
    rule: dict[str, Any],
    toolspec: dict[str, Any],
    resolved_params: dict[str, Any],
    execution_profile: dict[str, Any],
) -> bool:
    param_name = str(rule.get("param", "")).strip()
    execution_name = str(rule.get("execution", "")).strip()
    op = str(rule.get("op", "")).strip()
    if param_name:
        actual = _resolved_param_value(
            param_name=param_name,
            resolved_params=resolved_params,
            toolspec=toolspec,
        )
    elif execution_name:
        actual = execution_profile.get(execution_name)
    else:
        return False
    return _compare_values(actual=actual, op=op, expected=rule.get("value"))


def _check_param_key_compatibility(
    *,
    payload: dict[str, Any],
    schema: dict[str, Any],
    path: str,
    prefix: str,
    errors: list[str],
) -> None:
    unknown = sorted(set(payload.keys()).difference(schema.keys()))
    for key in unknown:
        errors.append(
            f"{prefix}.params_profile.resolved_params{path}/{key} does not exist in toolspec.params."
        )

    for key, value in payload.items():
        param_def = schema.get(key)
        if not isinstance(param_def, dict):
            continue
        if param_def.get("type") != "object" or not isinstance(value, dict):
            continue
        properties = param_def.get("properties", {})
        if not isinstance(properties, dict):
            continue
        _check_param_key_compatibility(
            payload=value,
            schema=properties,
            path=f"{path}/{key}",
            prefix=prefix,
            errors=errors,
        )


def _validate_param_path(
    *,
    path: str,
    params_schema: dict[str, Any],
    prefix: str,
    errors: list[str],
) -> None:
    current = params_schema
    consumed: list[str] = []
    parts = path.split(".")
    for idx, part in enumerate(parts):
        if not part:
            errors.append(
                f"{prefix}.cost_relevant_params contains empty path segment: {path}"
            )
            return
        if part not in current:
            location = ".".join(consumed) if consumed else "(root)"
            errors.append(
                f"{prefix}.cost_relevant_params references unknown parameter path '{path}' at {location}/{part}."
            )
            return
        param_def = current[part]
        consumed.append(part)
        if idx == len(parts) - 1:
            return
        if not isinstance(param_def, dict) or param_def.get("type") != "object":
            errors.append(
                f"{prefix}.cost_relevant_params references nested path '{path}', but {'.'.join(consumed)} is not an object parameter."
            )
            return
        properties = param_def.get("properties", {})
        if not isinstance(properties, dict):
            errors.append(
                f"{prefix}.cost_relevant_params references nested path '{path}', but {'.'.join(consumed)} has no object properties."
            )
            return
        current = properties


def _value_at_param_path(payload: dict[str, Any], path: str) -> Any:
    current: Any = payload
    for part in path.split("."):
        if not isinstance(current, dict) or part not in current:
            return None
        current = current[part]
    return current


def _threading_config(toolspec: dict[str, Any]) -> dict[str, Any] | None:
    runtime_resources = toolspec.get("runtime_resources")
    if not isinstance(runtime_resources, dict):
        return None
    threading = runtime_resources.get("threading")
    return threading if isinstance(threading, dict) else None


def _thread_value_allowed(threading: dict[str, Any] | None, threads: Any) -> bool:
    if isinstance(threads, bool) or not isinstance(threads, int) or threads < 1:
        return False
    if threading is None:
        return False
    supported = threading.get("supported")
    max_threads = threading.get("max_threads")
    if supported is False:
        return threads == 1
    return bool(
        supported is True
        and (
            max_threads is None
            or (
                isinstance(max_threads, int)
                and not isinstance(max_threads, bool)
                and threads <= max_threads
            )
        )
    )


def semantic_errors_for_cost(
    *,
    tool_id: str,
    instance: Any,
    catalog_tools_root: Path,
    known_input_keys: set[str],
) -> list[str]:
    errors: list[str] = []
    if not isinstance(instance, dict):
        errors.append("Cost profile root must be a JSON object.")
        return errors

    profiles = instance.get("profiles")
    if not isinstance(profiles, list):
        return errors

    toolspec = load_toolspec(catalog_tools_root, tool_id)
    execution_capabilities = toolspec.get("execution_capabilities", [])
    execution_modes = (
        physical_execution_capabilities(execution_capabilities)
        if isinstance(execution_capabilities, list)
        else set()
    )
    accepted_column_kinds = _string_set(toolspec.get("accepts"))
    required_inputs = _input_entries(toolspec, "required")
    optional_inputs = _input_entries(toolspec, "optional")
    runtime_required_inputs = _input_entries(
        toolspec,
        "required",
        delivery="runtime",
    )
    runtime_optional_inputs = _input_entries(
        toolspec,
        "optional",
        delivery="runtime",
    )
    conditional_rules = _conditional_rules(toolspec)
    conditional_inputs = {
        str(rule.get("input", "")).strip()
        for rule in conditional_rules
        if str(rule.get("input", "")).strip()
    }
    declared_inputs = required_inputs | optional_inputs | conditional_inputs
    threading = _threading_config(toolspec)
    if threading is None:
        errors.append(
            "toolspec.runtime_resources.threading is required to validate cost runtime points."
        )

    profile_ids: set[str] = set()
    for idx, profile in enumerate(profiles, start=1):
        if not isinstance(profile, dict):
            continue
        profile_prefix = f"profiles[{idx}]"
        profile_id = str(profile.get("profile_id", "")).strip()
        if profile_id in profile_ids:
            errors.append(f"{profile_prefix}.profile_id is duplicated: {profile_id}")
        elif profile_id:
            profile_ids.add(profile_id)

        benchmark_config = profile.get("benchmark_config")
        if not isinstance(benchmark_config, dict):
            continue

        threads_tested = benchmark_config.get("threads_tested")
        if threading is not None and isinstance(threads_tested, list):
            for thread_value in threads_tested:
                if not _thread_value_allowed(threading, thread_value):
                    errors.append(
                        f"{profile_prefix}.benchmark_config.threads_tested contains "
                        "thread value incompatible with "
                        f"toolspec.runtime_resources.threading: {thread_value}."
                    )

        runtime_points = profile.get("runtime_points")
        planned_points = benchmark_config.get("planned_points")
        if isinstance(planned_points, list):
            declared_sizes = {
                (s.get("genes"), s.get("columns"))
                for s in benchmark_config.get("sizes", [])
                if isinstance(s, dict)
            }
            declared_threads = benchmark_config.get("threads_tested", [])
            declared_ram = benchmark_config.get("ram_gb_tested", [])
            for point_idx, point in enumerate(planned_points, start=1):
                if not isinstance(point, dict):
                    continue
                if (
                    (point.get("genes"), point.get("columns")) not in declared_sizes
                    or point.get("threads") not in declared_threads
                    or point.get("ram_gb") not in declared_ram
                ):
                    errors.append(
                        f"{profile_prefix}.benchmark_config.planned_points[{point_idx}] must use dimensions and resources declared by the profile."
                    )
        if threading is not None and isinstance(runtime_points, list):
            for point_idx, point in enumerate(runtime_points, start=1):
                if not isinstance(point, dict):
                    continue
                thread_value = point.get("threads")
                if not _thread_value_allowed(threading, thread_value):
                    errors.append(
                        f"{profile_prefix}.runtime_points[{point_idx}].threads is "
                        "incompatible with toolspec.runtime_resources.threading: "
                        f"{thread_value}."
                    )

        params_profile = benchmark_config.get("params_profile")
        if not isinstance(params_profile, dict):
            continue

        source = params_profile.get("source")
        override_file = params_profile.get("override_file")
        if source == "toolspec_defaults" and override_file is not None:
            errors.append(
                f"{profile_prefix}.benchmark_config.params_profile.override_file must be null when source='toolspec_defaults'."
            )
        if source == "toolspec_defaults_plus_override" and (
            not isinstance(override_file, str) or not override_file.strip()
        ):
            errors.append(
                f"{profile_prefix}.benchmark_config.params_profile.override_file must be a non-empty string when source='toolspec_defaults_plus_override'."
            )

        resolved_params = params_profile.get("resolved_params")
        if not isinstance(resolved_params, dict):
            continue

        raw_params = toolspec.get("params", {})
        params_schema = raw_params if isinstance(raw_params, dict) else {}
        _check_param_key_compatibility(
            payload=resolved_params,
            schema=params_schema,
            path="",
            prefix=f"{profile_prefix}.benchmark_config",
            errors=errors,
        )

        cost_relevant_params = params_profile.get("cost_relevant_params")
        if isinstance(cost_relevant_params, list):
            for param_path in cost_relevant_params:
                if not isinstance(param_path, str) or not param_path.strip():
                    continue
                _validate_param_path(
                    path=param_path.strip(),
                    params_schema=params_schema,
                    prefix=f"{profile_prefix}.benchmark_config.params_profile",
                    errors=errors,
                )
        cost_relevant_values = params_profile.get("cost_relevant_values")
        if isinstance(cost_relevant_params, list) and isinstance(
            cost_relevant_values, dict
        ):
            expected_paths = {
                str(item).strip()
                for item in cost_relevant_params
                if isinstance(item, str) and str(item).strip()
            }
            actual_paths = {
                str(key).strip() for key in cost_relevant_values if str(key).strip()
            }
            missing_values = sorted(expected_paths.difference(actual_paths))
            if missing_values:
                errors.append(
                    f"{profile_prefix}.benchmark_config.params_profile.cost_relevant_values is missing path(s): {missing_values}."
                )
            extra_values = sorted(actual_paths.difference(expected_paths))
            if extra_values:
                errors.append(
                    f"{profile_prefix}.benchmark_config.params_profile.cost_relevant_values contains path(s) not listed in cost_relevant_params: {extra_values}."
                )
            for param_path in sorted(expected_paths.intersection(actual_paths)):
                expected_value = _value_at_param_path(resolved_params, param_path)
                actual_value = cost_relevant_values.get(param_path)
                if actual_value != expected_value:
                    errors.append(
                        f"{profile_prefix}.benchmark_config.params_profile.cost_relevant_values['{param_path}'] does not match resolved_params."
                    )

        execution_profile = benchmark_config.get("execution_profile")
        if not isinstance(execution_profile, dict):
            continue
        mode = str(execution_profile.get("mode", "")).strip()
        if mode not in execution_modes:
            errors.append(
                f"{profile_prefix}.benchmark_config.execution_profile.mode must be one of this tool's physical execution interfaces: {sorted(execution_modes)}."
            )
        if mode not in {"global", "group_native", "column_native"}:
            errors.append(
                f"{profile_prefix}.benchmark_config.execution_profile.mode must describe a physical wrapper task: global, group_native, or column_native."
            )

        physical_task_policy = str(
            execution_profile.get("physical_task_policy", "")
        ).strip()
        expected_policy = {
            "global": "single",
            "group_native": "native_grouped",
            "column_native": "column_native",
        }.get(mode)
        if expected_policy is not None and physical_task_policy != expected_policy:
            errors.append(
                f"{profile_prefix}.benchmark_config.execution_profile.physical_task_policy must be '{expected_policy}' when mode='{mode}'."
            )

        physical_execution_mode = mode

        group_count = execution_profile.get("group_count")
        if mode in {"global", "column_native"} and group_count != 0:
            errors.append(
                f"{profile_prefix}.benchmark_config.execution_profile.group_count must be 0 when mode='{mode}'."
            )
        if mode == "group_native" and (
            not isinstance(group_count, int)
            or isinstance(group_count, bool)
            or group_count < 1
        ):
            errors.append(
                f"{profile_prefix}.benchmark_config.execution_profile.group_count must be >= 1 when mode='{mode}'."
            )

        input_profile = benchmark_config.get("input_profile")
        if not isinstance(input_profile, dict):
            continue
        column_kind = input_profile.get("column_kind")
        if column_kind not in accepted_column_kinds:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.column_kind "
                "must be accepted by the ToolSpec: "
                f"{sorted(accepted_column_kinds)}."
            )
        input_group_count = input_profile.get("group_count")
        if input_group_count != group_count:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.group_count must match execution_profile.group_count."
            )

        extras_provided = _string_set(input_profile.get("extras_provided"))
        temporal = input_profile.get("temporal")
        geometry = input_profile.get("temporal_fixture")
        valid_temporal_geometry = False
        try:
            validate_temporal_fixture(temporal, geometry)
        except ValueError as exc:
            errors.append(f"{profile_prefix}.benchmark_config.input_profile: {exc}")
        else:
            if temporal is not None:
                valid_temporal_geometry = True
                kinds = input_profile.get("observation_types")
                expected_kinds = toolspec.get("temporal_requirements", {}).get(
                    "observation_types"
                )
                if kinds != expected_kinds:
                    errors.append(
                        f"{profile_prefix}: temporal observation_types must equal the ToolSpec selection."
                    )
                if (
                    not isinstance(kinds, list)
                    or "time_series" not in kinds
                    or (
                        geometry.get("steady_state_samples", 0)
                        and "steady_state" not in kinds
                    )
                ):
                    errors.append(
                        f"{profile_prefix}: temporal calibration must contain only consumed observation types."
                    )
                if "column_descriptors" not in extras_provided:
                    errors.append(
                        f"{profile_prefix}: temporal profiles require column_descriptors input."
                    )
                expected_columns = benchmark_temporal_columns(geometry)
                temporal_sizes = list(benchmark_config.get("sizes", []))
                if isinstance(runtime_points, list):
                    temporal_sizes.extend(runtime_points)
                for point in temporal_sizes:
                    if (
                        isinstance(point, dict)
                        and point.get("columns") != expected_columns
                    ):
                        errors.append(
                            f"{profile_prefix}: temporal columns must equal temporal visits plus steady-state samples ({expected_columns})."
                        )
        required_satisfied = _string_set(input_profile.get("required_inputs_satisfied"))
        optional_provided = _string_set(input_profile.get("optional_inputs_provided"))
        conditional_satisfied = _string_set(
            input_profile.get("conditional_inputs_satisfied")
        )
        profile_input_sets = {
            "extras_provided": extras_provided,
            "required_inputs_satisfied": required_satisfied,
            "optional_inputs_provided": optional_provided,
            "conditional_inputs_satisfied": conditional_satisfied,
        }
        for field_name, values in profile_input_sets.items():
            unknown = sorted(values.difference(known_input_keys))
            if unknown:
                errors.append(
                    f"{profile_prefix}.benchmark_config.input_profile.{field_name} contains unknown input spec ids: {unknown}."
                )

        unsupported_extras = sorted(extras_provided.difference(declared_inputs))
        if unsupported_extras:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided lists input(s) not declared by this ToolSpec: {unsupported_extras}."
            )

        missing_required = sorted(
            runtime_required_inputs.difference(required_satisfied)
        )
        if missing_required:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.required_inputs_satisfied is missing required input(s): {missing_required}."
            )
        missing_required_extras = sorted(
            runtime_required_inputs.difference(extras_provided)
        )
        if missing_required_extras:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided must include runtime-delivered required input(s): {missing_required_extras}."
            )
        unknown_required = sorted(
            required_satisfied.difference(runtime_required_inputs)
        )
        if unknown_required:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.required_inputs_satisfied lists input(s) not required by this ToolSpec: {unknown_required}."
            )

        unknown_optional = sorted(optional_provided.difference(runtime_optional_inputs))
        if unknown_optional:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.optional_inputs_provided lists input(s) not optional in this ToolSpec: {unknown_optional}."
            )
        missing_optional_extras = sorted(
            optional_provided.intersection(runtime_optional_inputs).difference(
                extras_provided
            )
        )
        if missing_optional_extras:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided must include runtime-delivered optional input(s): {missing_optional_extras}."
            )

        active_runtime_conditional = {
            str(rule.get("input", "")).strip()
            for rule in conditional_rules
            if rule.get("delivery") == "runtime"
            and str(rule.get("input", "")).strip()
            and _conditional_rule_matches(
                rule=rule,
                toolspec=toolspec,
                resolved_params=resolved_params,
                execution_profile=execution_profile,
            )
        }
        active_orchestration_inputs = {
            str(rule.get("input", "")).strip()
            for rule in conditional_rules
            if rule.get("delivery") == "orchestration_only"
            and str(rule.get("input", "")).strip()
            and _conditional_rule_matches(
                rule=rule,
                toolspec=toolspec,
                resolved_params=resolved_params,
                execution_profile=execution_profile,
            )
        }
        active_orchestration_inputs.update(
            required_inputs.difference(runtime_required_inputs)
        )
        active_orchestration_inputs.update(
            optional_inputs.difference(runtime_optional_inputs)
        )
        missing_conditional = sorted(
            active_runtime_conditional.difference(conditional_satisfied)
        )
        if missing_conditional:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.conditional_inputs_satisfied is missing active conditional input(s): {missing_conditional}."
            )
        inactive_conditional = sorted(
            conditional_satisfied.difference(active_runtime_conditional)
        )
        if inactive_conditional:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.conditional_inputs_satisfied lists inactive conditional input(s): {inactive_conditional}."
            )
        missing_conditional_extras = sorted(
            active_runtime_conditional.difference(extras_provided)
        )
        if missing_conditional_extras:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided must include runtime-delivered conditional input(s): {missing_conditional_extras}."
            )
        leaked_orchestration_inputs = sorted(
            active_orchestration_inputs.intersection(extras_provided)
        )
        if leaked_orchestration_inputs:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided must not include orchestration-only input(s) in the physical wrapper fixture for execution.mode={physical_execution_mode}: {leaked_orchestration_inputs}."
            )

        expected_runtime_extras = (
            runtime_required_inputs
            | optional_provided.intersection(runtime_optional_inputs)
            | active_runtime_conditional
        )
        unexpected_runtime_extras = sorted(
            extras_provided.difference(expected_runtime_extras)
        )
        if unexpected_runtime_extras:
            errors.append(
                f"{profile_prefix}.benchmark_config.input_profile.extras_provided contains inactive runtime input(s): {unexpected_runtime_extras}."
            )

        if isinstance(runtime_points, list):
            for point_idx, point in enumerate(runtime_points, start=1):
                if not isinstance(point, dict):
                    continue
                feature_vector = point.get("feature_vector")
                if not isinstance(feature_vector, dict):
                    continue
                feature_prefix = (
                    f"{profile_prefix}.runtime_points[{point_idx}].feature_vector"
                )
                if valid_temporal_geometry:
                    expected_temporal_features = {
                        "n_timepoints_per_series": geometry["timepoints_per_series"],
                        "n_independent_series": geometry["series_count"],
                        "n_steady_state_samples": geometry.get(
                            "steady_state_samples", 0
                        ),
                        "n_temporal_transitions": sum(
                            length - 1 for length, _ in benchmark_series(geometry)
                        ),
                        "temporal_sampling": geometry.get("sampling", "regular"),
                    }
                    for name, expected in expected_temporal_features.items():
                        if feature_vector.get(name) != expected:
                            errors.append(
                                f"{feature_prefix}.{name} must match temporal_fixture ({expected!r})."
                            )
                if feature_vector.get("execution_mode") != mode:
                    errors.append(
                        f"{feature_prefix}.execution_mode must match the physical "
                        "execution_profile.mode."
                    )
                if feature_vector.get("n_groups") != group_count:
                    errors.append(
                        f"{feature_prefix}.n_groups must match "
                        "execution_profile.group_count."
                    )
                columns = point.get("columns")
                expected_cells = columns if column_kind == "cells" else 0
                if feature_vector.get("n_cells") != expected_cells:
                    errors.append(
                        f"{feature_prefix}.n_cells must be {expected_cells} for "
                        f"column_kind={column_kind!r}."
                    )
                genes = point.get("genes")
                if feature_vector.get("n_genes") != genes:
                    errors.append(
                        f"{feature_prefix}.n_genes must match the runtime point genes."
                    )
                expected_contexts = (
                    max(1, int(expected_cells))
                    if mode == "column_native"
                    and isinstance(expected_cells, int)
                    and not isinstance(expected_cells, bool)
                    else (
                        max(1, int(group_count))
                        if mode == "group_native"
                        and isinstance(group_count, int)
                        and not isinstance(group_count, bool)
                        else 1
                    )
                )
                if feature_vector.get("expected_contexts") != expected_contexts:
                    errors.append(
                        f"{feature_prefix}.expected_contexts must be "
                        f"{expected_contexts}."
                    )
                expected_dense_edges = (
                    int(expected_cells) * int(genes) * max(0, int(genes) - 1)
                    if isinstance(expected_cells, int)
                    and not isinstance(expected_cells, bool)
                    and isinstance(genes, int)
                    and not isinstance(genes, bool)
                    else None
                )
                if (
                    expected_dense_edges is not None
                    and feature_vector.get("expected_dense_edges")
                    != expected_dense_edges
                ):
                    errors.append(
                        f"{feature_prefix}.expected_dense_edges must be "
                        f"{expected_dense_edges}."
                    )
    return errors


def run(
    schema_path: Path,
    catalog_tools_root: Path,
    tool_filters: list[str],
    fail_fast: bool,
    require: bool = False,
    require_provenance: bool = False,
    cost_profiles_dir: Path = DEFAULT_COST_PROFILES_DIR,
    param_overrides_dir: Path = DEFAULT_PARAM_OVERRIDES_DIR,
    coverage_report: Path | None = None,
    require_coverage: bool = False,
    require_attempts: bool = False,
) -> int:
    selected_tools = select_tools(
        discover_catalog_tool_dirs(catalog_tools_root), tool_filters
    )
    missing = [
        tool_id
        for tool_id, directory in selected_tools
        if not (directory / "cost.json").exists()
    ]
    if missing and (
        require or require_provenance or require_coverage or require_attempts
    ):
        raise RuntimeError(f"Missing tool cost.json for: {', '.join(missing)}")
    if missing:
        print(f"WARNING: unprofiled catalog tools: {', '.join(missing)}")
    selected = [
        (tool_id, directory / "cost.json")
        for tool_id, directory in selected_tools
        if (directory / "cost.json").exists()
    ]
    schema = load_json(schema_path)
    validator = build_validator(schema)
    known_input_keys = discover_input_keys(catalog_tools_root.parent / "input_specs")

    counters = ValidationCounters()
    coverage_results = {}

    for tool_id, cost_path in selected:
        print(f"[{tool_id}] validating {cost_path}")
        try:
            instance = load_json(cost_path)
            schema_errors = validate_instance(validator, instance)
            semantic_errors = semantic_errors_for_cost(
                tool_id=tool_id,
                instance=instance,
                catalog_tools_root=catalog_tools_root,
                known_input_keys=known_input_keys,
            )
            if isinstance(instance, dict):
                if not schema_errors:
                    planned = {}
                    representative_recipes = load_representative_profiles(
                        tool_id, cost_profiles_dir / "representative"
                    )
                    if (
                        coverage_report is not None
                        or require_coverage
                        or require_attempts
                    ):
                        for profile in resolve_benchmark_profiles(
                            tool_id=tool_id,
                            catalog_tools_root=catalog_tools_root,
                            cost_profiles_dir=cost_profiles_dir,
                            param_overrides_dir=param_overrides_dir,
                        ):
                            if profile.sizes:
                                planned[profile.profile_id] = [
                                    dict(
                                        zip(
                                            ("genes", "columns"),
                                            map(int, size.lower().split("x")),
                                        )
                                    )
                                    for size in profile.sizes
                                ]
                        for recipe in representative_recipes:
                            planned[recipe["profile_id"]] = recipe["benchmark_config"][
                                "sizes"
                            ]
                    recipe = load_profile_config(
                        cost_profiles_dir=cost_profiles_dir, tool_id=tool_id
                    )
                    temporal_recipe = (
                        recipe
                        if isinstance(recipe, dict)
                        and recipe.get("calibration_design", {}).get("kind")
                        in {
                            "independent_temporal_grid_with_branch_growth",
                        }
                        else None
                    )
                    coverage = calibration_coverage(
                        instance,
                        planned,
                        tool_id=tool_id,
                        temporal_recipe=temporal_recipe,
                        representative_recipes=representative_recipes,
                    )
                    coverage_results[tool_id] = coverage
                    attempts = coverage["attempt_coverage"]
                    print(
                        f"  TERMINAL ATTEMPTS: {'complete' if attempts['complete'] else 'incomplete'} (successful timing support is reported separately)."
                    )
                    if require_attempts:
                        semantic_errors.extend(
                            f"Attempt coverage: {message}"
                            for message in attempts["errors"]
                        )
                    adequate = sum(
                        p["calibration_adequate_for_planned_range"]
                        for p in coverage["profiles"]
                    )
                    print(
                        f"  CALIBRATION COVERAGE: {adequate}/{len(coverage['profiles'])} profiles cover the planned compatible range (separate from prediction accuracy)."
                    )
                    if (
                        require_coverage
                        and not coverage["calibration_adequate_for_planned_range"]
                    ):
                        semantic_errors.append(
                            "Calibration coverage is incomplete: inspect --coverage-report for missing sizes, sparse/confounded axes and resource-specific ranges."
                        )
                context_hash = None
                if require_provenance:
                    context_hash = build_context_fingerprint(
                        root=_BENCHMARK_ROOT, kind="inference", identifier=tool_id
                    )
                    expected = {
                        profile.profile_id: profile_fingerprint(
                            profile, root=_BENCHMARK_ROOT, kind="inference"
                        )
                        for profile in resolve_benchmark_profiles(
                            tool_id=tool_id,
                            catalog_tools_root=catalog_tools_root,
                            cost_profiles_dir=cost_profiles_dir,
                            param_overrides_dir=param_overrides_dir,
                        )
                    }
                    representative = load_representative_profiles(
                        tool_id, cost_profiles_dir / "representative"
                    )
                    for recipe in representative:
                        if recipe["profile_id"] in expected:
                            raise ValueError(
                                f"Duplicate registered profile: {recipe['profile_id']}"
                            )
                        expected[recipe["profile_id"]] = representative_fingerprint(
                            recipe
                        )
                    semantic_errors.extend(
                        representative_profile_errors(instance, representative)
                    )
                    semantic_errors.extend(
                        release_profile_errors(
                            instance,
                            expected,
                            require_attempts=False,
                            require_successful=False,
                        )
                    )
                semantic_errors.extend(
                    provenance_errors(
                        instance,
                        catalog_tools_root / tool_id / "toolspec.json",
                        required=require_provenance,
                        build_context_sha256=context_hash,
                    )
                )
        except (RuntimeError, ValueError, OSError, KeyError) as exc:
            coverage_results[tool_id] = {
                "error": str(exc),
                "calibration_adequate_for_planned_range": False,
            }
            counters = ValidationCounters(
                valid=counters.valid, invalid=counters.invalid + 1
            )
            print(f"  ERROR: {exc}")
            if fail_fast:
                break
            continue

        if not schema_errors and not semantic_errors:
            if tool_id in coverage_results:
                coverage_results[tool_id]["file_valid"] = True
            counters = ValidationCounters(
                valid=counters.valid + 1, invalid=counters.invalid
            )
            print("  VALID")
            continue

        counters = ValidationCounters(
            valid=counters.valid, invalid=counters.invalid + 1
        )
        if tool_id in coverage_results:
            coverage_results[tool_id]["file_valid"] = False
        print(
            "  INVALID: {count} issue(s)".format(
                count=len(schema_errors) + len(semantic_errors)
            )
        )
        for idx, err in enumerate(schema_errors, start=1):
            print(f"    {idx}. {to_json_pointer(err)} -> {err.message}")
        base = len(schema_errors)
        for rel_idx, message in enumerate(semantic_errors, start=1):
            print(f"    {base + rel_idx}. (semantic) {message}")
        if fail_fast:
            break

    print()
    print(
        f"Summary: checked={counters.checked} valid={counters.valid} invalid={counters.invalid}"
    )
    if coverage_report is not None:
        atomic_json(
            coverage_report,
            {
                "schema_version": "1.0",
                "file_validity": {"valid": counters.valid, "invalid": counters.invalid},
                "missing_cost_files": missing,
                "tools": coverage_results,
                "coverage_is_prediction_validation": False,
                "note": "Coverage is assessed within each profile and resource assignment; independent held-out measurements are still required to establish prediction accuracy.",
            },
        )
    return 0 if counters.invalid == 0 else 1


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        return run(
            schema_path=args.schema,
            catalog_tools_root=args.catalog_tools_root,
            tool_filters=args.tool,
            fail_fast=args.fail_fast,
            require=args.require,
            require_provenance=args.require_provenance,
            cost_profiles_dir=args.cost_profiles_dir,
            param_overrides_dir=args.param_overrides_dir,
            coverage_report=args.coverage_report,
            require_coverage=args.require_coverage,
            require_attempts=args.require_attempts,
        )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
