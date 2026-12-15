
"""Dynamic reporting schedule contracts for GeoNex C3."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum

from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from shared.enums import SourceOrigin


REPORTING_SCHEDULE_VERSION = "1.0.0"


class ReportingStatus(StrEnum):
    """Classification of expected reporting evidence."""

    OBSERVED = "OBSERVED"
    RECOVERED = "RECOVERED"
    DEGRADED = "DEGRADED"
    MISSING = "MISSING"
    PENDING = "PENDING"
    EXPECTED_SILENCE = "EXPECTED_SILENCE"
    UNKNOWN_SCHEDULE = "UNKNOWN_SCHEDULE"


@dataclass(frozen=True, slots=True)
class ReportingSchedule:
    """One authoritative sensor reporting schedule segment."""

    schedule_id: str
    zone_id: str
    sensor_instance_id: str
    source_origin: SourceOrigin

    effective_from: datetime
    effective_until: datetime

    available_at: datetime

    operating_mode: str

    interval_seconds: int | None

    grace_seconds: int = 0

    def __post_init__(self) -> None:

        for name in (
            "schedule_id",
            "zone_id",
            "sensor_instance_id",
            "operating_mode",
        ):

            if not getattr(self, name).strip():
                raise ValueError(
                    f"{name} cannot be empty"
                )

        validate_timestamp(
            self.effective_from,
            "effective_from",
        )

        validate_timestamp(
            self.effective_until,
            "effective_until",
        )

        validate_timestamp(
            self.available_at,
            "available_at",
        )

        if self.effective_until <= self.effective_from:

            raise ValueError(
                "Schedule end must follow its start"
            )

        if self.grace_seconds < 0:

            raise ValueError(
                "Grace period cannot be negative"
            )

        if self.interval_seconds is None:

            if self.grace_seconds != 0:

                raise ValueError(
                    "Silent schedules cannot have "
                    "a reporting grace period"
                )

        else:

            if self.interval_seconds <= 0:

                raise ValueError(
                    "Reporting interval must be positive"
                )

            if (
                self.grace_seconds
                >= self.interval_seconds
            ):

                raise ValueError(
                    "Grace period must be shorter "
                    "than reporting interval"
                )

    @property
    def is_silent(self) -> bool:

        return self.interval_seconds is None


@dataclass(frozen=True, slots=True)
class ExpectedReport:
    """One scheduled reporting opportunity."""

    schedule_id: str
    zone_id: str
    sensor_instance_id: str
    source_origin: SourceOrigin

    operating_mode: str

    expected_at: datetime
    deadline_at: datetime

    interval_seconds: int


@dataclass(frozen=True, slots=True)
class CoverageInterval:
    """A known silent interval or unknown schedule gap."""

    start_at: datetime
    end_at: datetime

    status: ReportingStatus


def generate_expected_reports(
    schedule: ReportingSchedule,
    *,
    start_time: datetime,
    end_time: datetime,
    as_of: datetime,
    maximum_slots: int = 100_000,
) -> tuple[ExpectedReport, ...]:
    """Generate expected reports without future schedule leakage."""

    validate_timestamp(start_time, "start_time")
    validate_timestamp(end_time, "end_time")
    validate_timestamp(as_of, "as_of")

    if start_time >= end_time:

        raise ValueError(
            "Start time must precede end time"
        )

    if maximum_slots <= 0:

        raise ValueError(
            "maximum_slots must be positive"
        )

    if (
        schedule.available_at > as_of
        or schedule.is_silent
    ):

        return ()

    interval = timedelta(
        seconds=schedule.interval_seconds
    )

    grace = timedelta(
        seconds=schedule.grace_seconds
    )

    lower = max(
        start_time,
        schedule.effective_from,
    )

    upper = min(
        end_time,
        schedule.effective_until,
    )

    if lower >= upper:
        return ()

    elapsed = (
        lower - schedule.effective_from
    )

    steps, remainder = divmod(
        elapsed,
        interval,
    )

    if remainder:
        steps += 1

    expected_at = (
        schedule.effective_from
        + steps * interval
    )

    reports = []

    while expected_at < upper:

        if expected_at > as_of:
            break

        if len(reports) >= maximum_slots:

            raise ValueError(
                "Reporting slot limit exceeded. "
                "Process smaller historical windows."
            )

        deadline = min(
            expected_at + grace,
            schedule.effective_until,
        )

        reports.append(
            ExpectedReport(
                schedule_id=schedule.schedule_id,
                zone_id=schedule.zone_id,
                sensor_instance_id=(
                    schedule.sensor_instance_id
                ),
                source_origin=schedule.source_origin,
                operating_mode=(
                    schedule.operating_mode
                ),
                expected_at=expected_at,
                deadline_at=deadline,
                interval_seconds=(
                    schedule.interval_seconds
                ),
            )
        )

        expected_at += interval

    return tuple(reports)


def validate_schedule_segments(
    schedules: tuple[ReportingSchedule, ...],
) -> None:
    """Reject overlapping schedule segments."""

    ordered = sorted(
        schedules,
        key=lambda item: item.effective_from,
    )

    for previous, current in zip(
        ordered,
        ordered[1:],
    ):

        if (
            current.effective_from
            < previous.effective_until
        ):

            raise ValueError(
                "Overlapping reporting schedules: "
                f"{previous.schedule_id}, "
                f"{current.schedule_id}"
            )
