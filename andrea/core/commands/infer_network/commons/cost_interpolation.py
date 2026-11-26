"""Empirical size estimation on arbitrary numeric benchmark coordinates.

Categorical compatibility is the caller's responsibility.  Only measured
resource assignments and actual interpolation corners establish calibration;
neither a bounding box nor a separable projection supplies missing evidence.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable, Mapping
from typing import Any

Dimensions = Mapping[str, float]
Point = dict[str, Any]


def _relative_scale(log_seconds: float, base: float) -> float:
    return math.exp(min(700.0, max(-700.0, log_seconds - math.log(base))))


def _duration(point: Point) -> float | None:
    values = (point.get("seconds_p50"), point.get("seconds_p90"))
    if any(
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or not math.isfinite(value)
        or value <= 0
        for value in values
    ):
        return None
    return float(max(values))


def _coordinates(value: Dimensions, axes: tuple[str, ...]) -> tuple[float, ...] | None:
    result = []
    for axis in axes:
        number = value.get(axis)
        if (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or not math.isfinite(number)
            or number < 0
        ):
            return None
        result.append(float(number))
    return tuple(result)


def _bracket(values: list[float], target: float) -> tuple[float, float] | None:
    if target in values:
        return target, target
    if len(values) < 2:
        return None
    lower = [value for value in values if value < target]
    upper = [value for value in values if value > target]
    if lower and upper:
        return lower[-1], upper[0]
    return tuple(values[:2] if not lower else values[-2:])


def _bounded_extrapolation(lo: float, hi: float, target: float, shift: float) -> bool:
    return target + shift <= 4 * (hi + shift) and target + shift >= (lo + shift) / 4


def _details(
    *,
    method: str,
    axes: tuple[str, ...],
    samples: list[tuple[tuple[float, ...], float, Point]],
    all_axes: tuple[str, ...],
    calibrated: bool,
    **extra: Any,
) -> dict[str, Any]:
    support_complete = all(
        point.get("status", "ok") == "ok" and point.get("repeats_ok", 3) >= 3
        for _, _, point in samples
    )
    return {
        "method": method,
        "calibrated": calibrated and support_complete,
        **({"support_complete": False} if calibrated and not support_complete else {}),
        "axes": list(axes),
        **({"axis": axes[0]} if len(axes) == 1 else {}),
        "anchors": [
            {
                "dimensions": dict(zip(all_axes, coordinates)),
                "seconds": seconds,
                "threads": point["threads"],
                "ram_gb": point["ram_gb"],
                **(
                    {"profile_id": point["profile_id"]} if "profile_id" in point else {}
                ),
            }
            for coordinates, seconds, point in samples
        ],
        **extra,
    }


def estimate_scale(
    *,
    points: list[Point],
    nearest: Point,
    target_dimensions: Dimensions,
    threads: int,
    ram_gb: float,
    point_dimensions: Callable[[Point], Dimensions] | None = None,
    min_heuristic_scale: float = 0.75,
) -> tuple[float, dict[str, Any]]:
    """Estimate runtime relative to ``nearest`` without changing observations.

    Positive coordinates use log space; axes containing zero use log1p.  A
    complete rectilinear cell supports geometric interpolation.  Bounded
    extrapolation and independent-axis projections remain uncalibrated, as do
    resource transfers and the final scheduling-only size heuristic.
    """
    axes = tuple(sorted(target_dimensions))
    target = _coordinates(target_dimensions, axes)
    extractor = point_dimensions or (lambda point: point.get("dimensions", point))
    base = _duration(nearest) or 1.0
    samples: dict[tuple[float, ...], tuple[tuple[float, ...], float, Point]] = {}
    for point in points:
        seconds = _duration(point)
        try:
            coordinates = _coordinates(extractor(point), axes)
            matching_resource = point.get("threads") == threads and math.isclose(
                float(point.get("ram_gb", -1)), ram_gb
            )
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if seconds is None or coordinates is None or not matching_resource:
            continue
        # Multiple compatible profiles may repeat a geometry.  Use the larger
        # observed quantile rather than silently selecting the first profile.
        if coordinates not in samples or seconds > samples[coordinates][1]:
            samples[coordinates] = (coordinates, seconds, point)

    def heuristic(reason: str) -> tuple[float, dict[str, Any]]:
        try:
            origin = _coordinates(extractor(nearest), axes)
        except (AttributeError, TypeError, ValueError, OverflowError):
            origin = None
        scale = 1.0
        if target and origin:
            differences = [
                (
                    (math.log1p(value) - math.log1p(start))
                    if value == 0 or start == 0
                    else math.log(value) - math.log(start)
                )
                for value, start in zip(target, origin)
            ]
            scale = math.exp(min(700.0, max(-700.0, sum(differences) / len(axes))))
        return max(min_heuristic_scale, scale), {
            "method": "uncalibrated_size_heuristic",
            "calibrated": False,
            "reason": reason,
        }

    if not axes or target is None or not samples:
        return heuristic(
            "No valid measured dimensions/resources; used for scheduling only."
        )
    if target in samples:
        return _relative_scale(math.log(samples[target][1]), base), _details(
            method="measured_point",
            axes=(),
            samples=[samples[target]],
            all_axes=axes,
            calibrated=True,
        )

    shifts = tuple(
        1.0 if target[index] == 0 or any(key[index] == 0 for key in samples) else 0.0
        for index in range(len(axes))
    )

    def coordinate(value: float, index: int) -> float:
        return math.log1p(value) if shifts[index] else math.log(value)

    brackets = [
        _bracket(sorted({key[index] for key in samples}), value)
        for index, value in enumerate(target)
    ]
    bracket_candidates = [brackets] if all(brackets) else []
    # An isolated measurement can share one target coordinate without filling
    # that plane.  It must not hide a complete enclosing measured cell.
    lower_corners = [
        key
        for key in samples
        if all(value <= expected for value, expected in zip(key, target))
    ]
    upper_corners = [
        key
        for key in samples
        if all(value >= expected for value, expected in zip(key, target))
    ]
    enclosing_pairs = sorted(
        itertools.product(lower_corners, upper_corners),
        key=lambda pair: sum(
            coordinate(hi, index) - coordinate(lo, index)
            for index, (lo, hi) in enumerate(zip(*pair))
        ),
    )
    bracket_candidates.extend(
        list(zip(lo, hi)) for lo, hi in enclosing_pairs if list(zip(lo, hi)) != brackets
    )
    for brackets in bracket_candidates:
        corners = list(itertools.product(*[sorted(set(pair)) for pair in brackets]))
        if all(corner in samples for corner in corners):
            varying = [
                index for index, pair in enumerate(brackets) if pair[0] != pair[1]
            ]
            outside = [
                index
                for index in varying
                if not brackets[index][0] <= target[index] <= brackets[index][1]
            ]
            stable = all(
                _bounded_extrapolation(*brackets[index], target[index], shifts[index])
                for index in outside
            )
            for index in outside:
                lo, hi = brackets[index]
                for corner in corners:
                    if corner[index] != lo:
                        continue
                    other = list(corner)
                    other[index] = hi
                    slope = (
                        math.log(samples[tuple(other)][1])
                        - math.log(samples[corner][1])
                    ) / (coordinate(hi, index) - coordinate(lo, index))
                    stable = stable and 0 <= slope <= 4
            if stable:
                weights = {
                    index: (
                        coordinate(target[index], index)
                        - coordinate(brackets[index][0], index)
                    )
                    / (
                        coordinate(brackets[index][1], index)
                        - coordinate(brackets[index][0], index)
                    )
                    for index in varying
                }
                log_seconds = sum(
                    math.log(samples[corner][1])
                    * math.prod(
                        (
                            weights[index]
                            if corner[index] == brackets[index][1]
                            else 1 - weights[index]
                        )
                        for index in varying
                    )
                    for corner in corners
                )
                if -700 < log_seconds < 700:
                    return _relative_scale(log_seconds, base), _details(
                        method=(
                            "measured_axis_extrapolation"
                            if outside
                            else "measured_axis_interpolation"
                        ),
                        axes=tuple(axes[index] for index in varying),
                        samples=[samples[corner] for corner in corners],
                        all_axes=axes,
                        calibrated=not outside,
                    )

    # A measured ray identifies joint scaling without claiming that its
    # correlated axes identify their separate effects.
    first_positive = next(
        (index for index, value in enumerate(target) if value > 0), None
    )
    if first_positive is not None:
        ray = {}
        for key, sample in samples.items():
            ratio = key[first_positive] / target[first_positive]
            if ratio > 0 and all(
                math.isclose(value, expected * ratio, rel_tol=1e-9, abs_tol=1e-12)
                for value, expected in zip(key, target)
            ):
                ray[ratio] = sample
        pair = _bracket(sorted(ray), 1.0)
        if pair and pair[0] != pair[1]:
            lo, hi = pair
            slope = (math.log(ray[hi][1]) - math.log(ray[lo][1])) / (
                math.log(hi) - math.log(lo)
            )
            inside = lo <= 1 <= hi
            if inside or (_bounded_extrapolation(lo, hi, 1, 0) and 0 <= slope <= 4):
                log_seconds = math.log(ray[lo][1]) - slope * math.log(lo)
                if -700 < log_seconds < 700:
                    return _relative_scale(log_seconds, base), _details(
                        method=(
                            "measured_axis_interpolation"
                            if inside
                            else "measured_axis_extrapolation"
                        ),
                        axes=tuple(
                            axis for axis, value in zip(axes, target) if value > 0
                        ),
                        samples=[ray[lo], ray[hi]],
                        all_axes=axes,
                        calibrated=inside,
                        path="measured_ratio",
                        exponent=slope,
                    )

    # Independent measured paths sharing an origin can project a sparse
    # cross, but missing joint corners cannot become calibrated evidence.
    origins = sorted(
        samples,
        key=lambda key: sum(
            abs(coordinate(value, index) - coordinate(target[index], index))
            for index, value in enumerate(key)
        ),
    )
    for origin in origins:
        log_seconds = math.log(samples[origin][1])
        anchors = {origin}
        changed = [
            index for index in range(len(axes)) if origin[index] != target[index]
        ]
        supported = True
        for index in changed:
            line = {
                key[index]: sample
                for key, sample in samples.items()
                if all(
                    key[other] == origin[other]
                    for other in range(len(axes))
                    if other != index
                )
            }
            pair = _bracket(sorted(line), target[index])
            if not pair or pair[0] == pair[1]:
                supported = False
                break
            lo, hi = pair
            slope = (math.log(line[hi][1]) - math.log(line[lo][1])) / (
                coordinate(hi, index) - coordinate(lo, index)
            )
            if not lo <= target[index] <= hi and (
                not _bounded_extrapolation(lo, hi, target[index], shifts[index])
                or not 0 <= slope <= 4
            ):
                supported = False
                break
            prediction = math.log(line[lo][1]) + slope * (
                coordinate(target[index], index) - coordinate(lo, index)
            )
            log_seconds += prediction - math.log(samples[origin][1])
            anchors.update((line[lo][0], line[hi][0]))
        if supported and -700 < log_seconds < 700:
            return _relative_scale(log_seconds, base), _details(
                method="measured_axis_extrapolation",
                axes=tuple(axes[index] for index in changed),
                samples=[samples[key] for key in sorted(anchors)],
                all_axes=axes,
                calibrated=False,
                path="independent_axis_projection",
                reason="Independent measured axes lack joint interpolation corners.",
            )
    return heuristic(
        "No measured axis supports these dimensions/resources; used for scheduling only."
    )
