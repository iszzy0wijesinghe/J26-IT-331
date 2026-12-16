
"""Forecast evaluation metrics for GeoNex C3."""

import math
from collections.abc import Iterable
from dataclasses import dataclass
from statistics import fmean


@dataclass(frozen=True, slots=True)
class ForecastMetrics:
    """Numerical forecasting evaluation results."""

    total_examples: int

    evaluated_examples: int

    unavailable_examples: int

    coverage: float | None

    mae: float | None

    rmse: float | None

    bias: float | None

    maximum_absolute_error: float | None


def calculate_forecast_metrics(
    actual_values: Iterable[float],
    predicted_values: Iterable[float | None],
) -> ForecastMetrics:
    """Calculate errors using available predictions."""

    actual = tuple(actual_values)

    predicted = tuple(predicted_values)

    if len(actual) != len(predicted):
        raise ValueError(
            "Actual and predicted lengths must match"
        )

    errors = []

    for actual_value, prediction in zip(
        actual,
        predicted,
        strict=True,
    ):

        if (
            isinstance(actual_value, bool)
            or not math.isfinite(actual_value)
        ):

            raise ValueError(
                "Actual target must be finite"
            )

        if prediction is None:
            continue

        if (
            isinstance(prediction, bool)
            or not math.isfinite(prediction)
        ):

            raise ValueError(
                "Predictions must be finite or None"
            )

        error = prediction - actual_value

        if not math.isfinite(error):
            raise ValueError(
                "Forecast error is non-finite"
            )

        errors.append(error)

    total = len(actual)

    evaluated = len(errors)

    coverage = (
        evaluated / total
        if total
        else None
    )

    if not errors:

        return ForecastMetrics(
            total_examples=total,
            evaluated_examples=0,
            unavailable_examples=total,
            coverage=coverage,
            mae=None,
            rmse=None,
            bias=None,
            maximum_absolute_error=None,
        )

    absolute_errors = [
        abs(error)
        for error in errors
    ]

    return ForecastMetrics(
        total_examples=total,

        evaluated_examples=evaluated,

        unavailable_examples=(
            total - evaluated
        ),

        coverage=coverage,

        mae=fmean(absolute_errors),

        rmse=(
            math.hypot(*errors)
            / math.sqrt(evaluated)
        ),

        bias=fmean(errors),

        maximum_absolute_error=max(
            absolute_errors
        ),
    )


def calculate_mae_improvement(
    baseline_mae: float | None,
    candidate_mae: float | None,
) -> float | None:
    """Calculate percentage improvement over a baseline.

    The caller must provide errors evaluated on the same
    target examples and in the same measurement units.
    """

    if (
        baseline_mae is None
        or candidate_mae is None
    ):

        return None

    if (
        not math.isfinite(baseline_mae)
        or not math.isfinite(candidate_mae)
        or baseline_mae < 0
        or candidate_mae < 0
    ):

        raise ValueError(
            "MAE values must be finite and non-negative"
        )

    if baseline_mae == 0:
        return None

    return (
        (baseline_mae - candidate_mae)
        / baseline_mae
        * 100.0
    )
