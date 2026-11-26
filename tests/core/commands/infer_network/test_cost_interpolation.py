"""Numeric cost coordinates need actual joint support, not profile identity."""

import copy
import itertools
import math

import pytest

from andrea.core.commands.infer_network.commons.cost_interpolation import estimate_scale


def point(seconds, *, cpu=2, ram=8, profile="benchmark", **dimensions):
    return {
        "dimensions": dimensions,
        "seconds_p50": seconds,
        "seconds_p90": seconds,
        "threads": cpu,
        "ram_gb": ram,
        "profile_id": profile,
    }


def estimate(points, target, **kwargs):
    return estimate_scale(
        points=points,
        nearest=points[0],
        target_dimensions=target,
        threads=kwargs.get("threads", 2),
        ram_gb=kwargs.get("ram_gb", 8),
    )


def test_exact_requires_all_coordinates_and_preserves_measurements():
    points = [point(10, items=50, batches=2), point(20, items=50, batches=4)]
    original = copy.deepcopy(points)
    scale, model = estimate(points, {"items": 50, "batches": 4})
    assert scale == pytest.approx(2)
    assert model["method"] == "measured_point"
    assert model["calibrated"] is True
    assert model["anchors"][0]["dimensions"] == {"items": 50, "batches": 4}
    assert points == original


def test_an_exact_coordinate_lacks_calibration_without_three_successes():
    partial = {**point(10, genes=50), "status": "partial", "repeats_ok": 1}
    scale, model = estimate([partial], {"genes": 50})
    assert scale == 1
    assert model["calibrated"] is False
    assert model["support_complete"] is False


def test_tf_fraction_is_a_separate_supported_axis():
    points = [
        point(10, genes=50, tf_fraction=0.2),
        point(20, genes=50, tf_fraction=0.5),
    ]
    _, supported = estimate(points, {"genes": 50, "tf_fraction": 0.35})
    _, larger = estimate(points, {"genes": 50, "tf_fraction": 0.9})
    assert supported["calibrated"] is True
    assert larger["calibrated"] is False


def test_independent_dimensions_interpolate_across_real_corners():
    points = [
        point(
            items**2 * batches, items=items, batches=batches, profile=f"batch-{batches}"
        )
        for items, batches in itertools.product((10, 40), (1, 4))
    ]
    scale, model = estimate(points, {"items": 20, "batches": 2})
    assert scale == pytest.approx(8)
    assert model["calibrated"] is True
    assert model["method"] == "measured_axis_interpolation"
    assert model["axes"] == ["batches", "items"]
    assert len(model["anchors"]) == 4
    assert {anchor["profile_id"] for anchor in model["anchors"]} == {
        "batch-1",
        "batch-4",
    }


def test_zero_is_a_valid_axis_coordinate():
    points = [point(10, samples=0), point(90, samples=8)]
    scale, model = estimate(points, {"samples": 2})
    assert scale == pytest.approx(3)
    assert model["calibrated"] is True
    assert math.isfinite(scale)


def test_isolated_measurement_does_not_hide_complete_outer_cell():
    points = [point(x * y, x=x, y=y) for x, y in itertools.product((1, 4), (1, 4))] + [
        point(10, x=2, y=5)
    ]
    scale, model = estimate(points, {"x": 2, "y": 2})
    assert scale == pytest.approx(4)
    assert model["calibrated"] is True
    assert len(model["anchors"]) == 4


def test_duplicate_geometry_uses_larger_observed_quantile():
    points = [point(10, items=5), point(20, items=5)]
    scale, model = estimate(points, {"items": 5})
    assert scale == pytest.approx(2)
    assert model["anchors"][0]["seconds"] == 20


def test_sparse_corner_cross_is_projected_but_never_calibrated():
    points = [point(10, x=1, y=1), point(40, x=4, y=1), point(40, x=1, y=4)]
    scale, model = estimate(points, {"x": 2, "y": 2})
    assert scale == pytest.approx(4)
    assert model["calibrated"] is False
    assert model["path"] == "independent_axis_projection"
    assert len(model["anchors"]) == 3


def test_confounded_diagonal_does_not_identify_independent_effects():
    points = [point(1, x=1, y=1), point(16, x=4, y=4)]
    _, model = estimate(points, {"x": 2, "y": 3})
    assert model["method"] == "uncalibrated_size_heuristic"
    assert model["calibrated"] is False


def test_measured_diagonal_identifies_only_its_own_ratio():
    points = [point(1, x=1, y=2), point(16, x=4, y=8)]
    scale, model = estimate(points, {"x": 2, "y": 4})
    assert scale == pytest.approx(4)
    assert model["path"] == "measured_ratio"
    assert model["calibrated"] is True


@pytest.mark.parametrize("threads,ram", [(4, 8), (2, 16)])
def test_resource_transfers_never_claim_calibration(threads, ram):
    points = [point(10, items=10), point(40, items=40)]
    _, model = estimate(points, {"items": 20}, threads=threads, ram_gb=ram)
    assert model["method"] == "uncalibrated_size_heuristic"
    assert model["calibrated"] is False


def test_multiaxis_extrapolation_uses_bounded_observed_slopes():
    points = [
        point(items**2 * batches, items=items, batches=batches)
        for items, batches in itertools.product((10, 20), (1, 2))
    ]
    scale, model = estimate(points, {"items": 40, "batches": 4})
    assert scale == pytest.approx(64)
    assert model["method"] == "measured_axis_extrapolation"
    assert model["calibrated"] is False


@pytest.mark.parametrize(
    "times,target", [((10, 20), 100), ((20, 10), 30), ((1, 100), 30)]
)
def test_extreme_or_unstable_extrapolation_falls_back(times, target):
    points = [point(times[0], items=10), point(times[1], items=20)]
    _, model = estimate(points, {"items": target})
    assert model["method"] == "uncalibrated_size_heuristic"


def test_incomplete_bounding_box_cannot_claim_interpolation():
    points = [point(1, x=1, y=1), point(10, x=4, y=3), point(20, x=3, y=4)]
    _, model = estimate(points, {"x": 2, "y": 2})
    assert model["calibrated"] is False
    assert model["method"] == "uncalibrated_size_heuristic"


def test_nonnumeric_and_nonfinite_observations_are_ignored():
    points = [point(10, items=10), point(float("inf"), items=20), point(20, items=-1)]
    scale, model = estimate(points, {"items": 20})
    assert scale == pytest.approx(2)
    assert model["calibrated"] is False


def test_extreme_finite_observations_stay_finite():
    points = [point(1e-300, items=1), point(1e300, items=2)]
    scale, model = estimate(points, {"items": 2})
    assert 0 < scale < math.inf
    assert model["calibrated"] is True


def test_custom_coordinate_extractor_uses_same_policy():
    points = [point(10, items=10), point(40, items=40)]
    scale, model = estimate_scale(
        points=points,
        nearest=points[0],
        target_dimensions={"n": 20},
        point_dimensions=lambda value: {"n": value["dimensions"]["items"]},
        threads=2,
        ram_gb=8,
    )
    assert scale == pytest.approx(2)
    assert model["calibrated"] is True
