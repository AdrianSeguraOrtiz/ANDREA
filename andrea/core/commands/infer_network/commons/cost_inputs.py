"""Normalized input characteristics used by inference timing measurements."""

from __future__ import annotations

from pathlib import Path
from typing import Any


def tf_list_cardinality(path: Path | None) -> int | None:
    if path is not None:
        try:
            return len(
                {
                    line.strip()
                    for line in path.read_text(encoding="utf-8").splitlines()
                    if line.strip()
                }
            )
        except (OSError, UnicodeError):
            # Input validation owns error reporting. The planner can still
            # offer a scheduling fallback when the cardinality is unknown.
            pass
    return None


def benchmark_tf_count(genes: int, policy: str | None) -> int | None:
    if policy == "max(3, genes/5)":
        return min(genes, max(3, genes // 5))
    if policy == "max(3, genes/2)":
        return min(genes, max(3, genes // 2))
    if policy == "all":
        return genes
    if isinstance(policy, str) and policy.startswith("fixed:"):
        count = policy.removeprefix("fixed:")
        if count.isascii() and count.isdecimal() and 1 <= int(count) <= genes:
            return int(count)
    return None


def benchmark_series(geometry: dict[str, Any]) -> tuple[tuple[int, str], ...]:
    count = geometry.get("series_count")
    largest = geometry.get("timepoints_per_series")
    sampling = geometry.get("sampling", "regular")
    if type(count) is not int or count < 1 or type(largest) is not int or largest < 2:
        raise ValueError("Invalid temporal benchmark series count or length.")
    lengths = geometry.get("series_lengths")
    classes = geometry.get("series_sampling")
    if lengths is None and classes is None:
        if sampling not in ("regular", "irregular"):
            raise ValueError(
                "Uniform temporal benchmarks require regular or irregular sampling."
            )
        return ((largest, sampling),) * count
    if (
        not isinstance(lengths, list)
        or not isinstance(classes, list)
        or len(lengths) != count
        or len(classes) != count
        or any(type(length) is not int or length < 2 for length in lengths)
        or any(value not in ("regular", "irregular") for value in classes)
        or max(lengths) != largest
        or sampling
        != (classes[0] if all(x == classes[0] for x in classes) else "mixed")
    ):
        raise ValueError(
            "Inconsistent temporal benchmark series_lengths or series_sampling."
        )
    return tuple(zip(lengths, classes))


def benchmark_temporal_columns(geometry: dict[str, Any]) -> int:
    return sum(length for length, _ in benchmark_series(geometry)) + geometry.get(
        "steady_state_samples", 0
    )
