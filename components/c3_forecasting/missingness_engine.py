
"""Schedule-aware missingness analysis for GeoNex C3."""

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from components.c3_forecasting.golden_reader import (
    validate_timestamp,
)
from components.c3_forecasting.reporting_schedule import (
    CoverageInterval,
    ExpectedReport,
    ReportingSchedule,
    ReportingStatus,
    generate_expected_reports,
    validate_schedule_segments,
)
from components.c3_forecasting.timeline_builder import (
    HistoricalPoint,
    SensorHistory,
)
from shared.enums import SourceOrigin


MISSINGNESS_ENGINE_VERSION = "1.0.0"


@dataclass(frozen=True, slots=True)
class ReportingSlotResult:
    """Evaluation of one expected reporting slot."""

    report: ExpectedReport

    status: ReportingStatus

    matched_event_ids: tuple[str, ...]

    selected_event_id: str | None

    value: float | None

    unit: str | None


@dataclass(frozen=True, slots=True)
class MissingnessResult:
    """Reporting quality for one sensor history."""

    zone_id: str
    sensor_instance_id: str
    source_origin: SourceOrigin

    as_of: datetime

    slots: tuple[ReportingSlotResult, ...]

    coverage_intervals: tuple[CoverageInterval, ...]

    unmatched_event_ids: tuple[str, ...]

    engine_version: str = MISSINGNESS_ENGINE_VERSION

    def count(
        self,
        status: ReportingStatus,
    ) -> int:

        return sum(
            slot.status == status
            for slot in self.slots
        )

    @property
    def observed_count(self) -> int:

        return self.count(
            ReportingStatus.OBSERVED
        )

    @property
    def recovered_count(self) -> int:

        return self.count(
            ReportingStatus.RECOVERED
        )

    @property
    def degraded_count(self) -> int:

        return self.count(
            ReportingStatus.DEGRADED
        )

    @property
    def missing_count(self) -> int:

        return self.count(
            ReportingStatus.MISSING
        )

    @property
    def pending_count(self) -> int:

        return self.count(
            ReportingStatus.PENDING
        )

    @property
    def unknown_count(self) -> int:

        return self.count(
            ReportingStatus.UNKNOWN_SCHEDULE
        )

    @property
    def evaluated_count(self) -> int:

        return (
            self.observed_count
            + self.recovered_count
            + self.degraded_count
            + self.missing_count
        )

    @property
    def missing_fraction(self) -> float | None:

        if not self.evaluated_count:
            return None

        return (
            self.missing_count
            / self.evaluated_count
        )

    @property
    def usable_fraction(self) -> float | None:

        if not self.evaluated_count:
            return None

        return (
            self.observed_count
            + self.recovered_count
        ) / self.evaluated_count

    @property
    def unknown_schedule_seconds(self) -> float:

        return sum(
            (
                interval.end_at
                - interval.start_at
            ).total_seconds()
            for interval in self.coverage_intervals
            if (
                interval.status
                == ReportingStatus.UNKNOWN_SCHEDULE
            )
        )

    @property
    def expected_silence_seconds(self) -> float:

        return sum(
            (
                interval.end_at
                - interval.start_at
            ).total_seconds()
            for interval in self.coverage_intervals
            if (
                interval.status
                == ReportingStatus.EXPECTED_SILENCE
            )
        )

    def to_features(
        self,
    ) -> dict[str, int | float | None]:

        return {
            "reporting__expected_count": (
                len(self.slots)
            ),
            "reporting__observed_count": (
                self.observed_count
            ),
            "reporting__recovered_count": (
                self.recovered_count
            ),
            "reporting__degraded_count": (
                self.degraded_count
            ),
            "reporting__missing_count": (
                self.missing_count
            ),
            "reporting__pending_count": (
                self.pending_count
            ),
            "reporting__unknown_count": (
                self.unknown_count
            ),
            "reporting__missing_fraction": (
                self.missing_fraction
            ),
            "reporting__usable_fraction": (
                self.usable_fraction
            ),
            "reporting__unknown_schedule_seconds": (
                self.unknown_schedule_seconds
            ),
            "reporting__expected_silence_seconds": (
                self.expected_silence_seconds
            ),
        }


class MissingnessEngine:
    """Evaluate expected telemetry against causal evidence."""

    def __init__(
        self,
        maximum_slots: int = 100_000,
    ) -> None:

        if maximum_slots <= 0:

            raise ValueError(
                "maximum_slots must be positive"
            )

        self.maximum_slots = maximum_slots

    @staticmethod
    def _eligible(
        point: HistoricalPoint,
    ) -> bool:

        return (
            point.value is not None
            and not point.is_missing
            and not point.is_estimated
            and point.trust_label == "TRUSTED"
            and point.credibility_label
            in {"CLEAN", "VALID_EVENT"}
        )

    @staticmethod
    def _coverage(
        schedules: tuple[ReportingSchedule, ...],
        start_time: datetime,
        end_time: datetime,
    ) -> tuple[CoverageInterval, ...]:

        intervals = []

        cursor = start_time

        for schedule in schedules:

            start = max(
                start_time,
                schedule.effective_from,
            )

            end = min(
                end_time,
                schedule.effective_until,
            )

            if start >= end:
                continue

            if cursor < start:

                intervals.append(
                    CoverageInterval(
                        start_at=cursor,
                        end_at=start,
                        status=(
                            ReportingStatus.UNKNOWN_SCHEDULE
                        ),
                    )
                )

            if schedule.is_silent:

                intervals.append(
                    CoverageInterval(
                        start_at=start,
                        end_at=end,
                        status=(
                            ReportingStatus.EXPECTED_SILENCE
                        ),
                    )
                )

            cursor = max(cursor, end)

        if cursor < end_time:

            intervals.append(
                CoverageInterval(
                    start_at=cursor,
                    end_at=end_time,
                    status=(
                        ReportingStatus.UNKNOWN_SCHEDULE
                    ),
                )
            )

        return tuple(intervals)

    def evaluate(
        self,
        history: SensorHistory,
        schedules: Iterable[ReportingSchedule],
        *,
        start_time: datetime,
        end_time: datetime,
        as_of: datetime,
        evidence_complete: bool,
    ) -> MissingnessResult:
        """Evaluate reporting opportunities as of a time.

        evidence_complete must only be True when the
        caller confirms that the requested evidence
        query was complete for the evaluation window.
        """

        validate_timestamp(start_time, "start_time")
        validate_timestamp(end_time, "end_time")
        validate_timestamp(as_of, "as_of")

        if start_time >= end_time:

            raise ValueError(
                "Start time must precede end time"
            )

        if end_time > as_of:

            raise ValueError(
                "Historical evaluation cannot end "
                "after as_of"
            )

        selected_schedules = tuple(
            sorted(
                (
                    schedule
                    for schedule in schedules
                    if (
                        schedule.zone_id
                        == history.zone_id
                        and schedule.sensor_instance_id
                        == history.sensor_instance_id
                        and schedule.source_origin
                        == history.source_origin
                        and schedule.available_at
                        <= as_of
                        and schedule.effective_from
                        < end_time
                        and schedule.effective_until
                        > start_time
                    )
                ),
                key=lambda item: item.effective_from,
            )
        )

        validate_schedule_segments(
            selected_schedules
        )

        expected_reports = []

        for schedule in selected_schedules:

            reports = generate_expected_reports(
                schedule,
                start_time=start_time,
                end_time=end_time,
                as_of=as_of,
                maximum_slots=self.maximum_slots,
            )

            expected_reports.extend(reports)

            if (
                len(expected_reports)
                > self.maximum_slots
            ):

                raise ValueError(
                    "Total reporting slot limit exceeded"
                )

        points = sorted(
            (
                point
                for point in history.points
                if (
                    point.zone_id == history.zone_id
                    and point.sensor_instance_id
                    == history.sensor_instance_id
                    and point.source_origin
                    == history.source_origin
                    and start_time
                    <= point.observed_at
                    < end_time
                    and point.observed_at <= as_of
                    and point.available_at <= as_of
                    and point.stored_at <= as_of
                )
            ),
            key=lambda point: (
                point.observed_at,
                point.event_id,
            ),
        )

        results = []

        matched_ids = set()

        point_index = 0

        for report in expected_reports:

            while (
                point_index < len(points)
                and points[point_index].observed_at
                < report.expected_at
            ):

                point_index += 1

            candidates = []

            candidate_index = point_index

            while candidate_index < len(points):

                point = points[candidate_index]

                if (
                    point.observed_at
                    > report.deadline_at
                ):
                    break

                if (
                    point.observed_at
                    == report.deadline_at
                    and report.deadline_at
                    != report.expected_at
                    and any(
                        schedule.schedule_id
                        == report.schedule_id
                        and schedule.effective_until
                        == report.deadline_at
                        for schedule
                        in selected_schedules
                    )
                ):
                    break

                if point.event_id not in matched_ids:

                    candidates.append(point)

                candidate_index += 1

            point_index = candidate_index

            matched_ids.update(
                point.event_id
                for point in candidates
            )

            eligible = [
                point
                for point in candidates
                if self._eligible(point)
            ]

            selected = None

            if len(eligible) == 1:

                selected = eligible[0]

                if (
                    selected.recovery_provenance
                    == "BACKUP"
                    and selected.c2_recovery_event_id
                    is not None
                ):

                    status = (
                        ReportingStatus.RECOVERED
                    )

                elif (
                    selected.recovery_provenance
                    == "DIRECT"
                ):

                    status = (
                        ReportingStatus.OBSERVED
                    )

                else:

                    selected = None

                    status = (
                        ReportingStatus.DEGRADED
                    )

            elif len(eligible) > 1:

                # Do not guess which measurement belongs
                # to the expected reporting slot.
                status = ReportingStatus.DEGRADED

            elif candidates:

                status = ReportingStatus.DEGRADED

            elif as_of < report.deadline_at:

                status = ReportingStatus.PENDING

            elif not evidence_complete:

                status = (
                    ReportingStatus.UNKNOWN_SCHEDULE
                )

            elif report.deadline_at >= end_time:

                # The query window does not cover
                # the full allowed reporting window.
                status = ReportingStatus.PENDING

            else:

                status = ReportingStatus.MISSING

            results.append(
                ReportingSlotResult(
                    report=report,
                    status=status,
                    matched_event_ids=tuple(
                        point.event_id
                        for point in candidates
                    ),
                    selected_event_id=(
                        selected.event_id
                        if selected is not None
                        else None
                    ),
                    value=(
                        selected.value
                        if selected is not None
                        else None
                    ),
                    unit=(
                        selected.unit
                        if selected is not None
                        else None
                    ),
                )
            )

        coverage = self._coverage(
            selected_schedules,
            start_time,
            end_time,
        )

        unmatched = tuple(
            point.event_id
            for point in points
            if point.event_id not in matched_ids
        )

        return MissingnessResult(
            zone_id=history.zone_id,
            sensor_instance_id=(
                history.sensor_instance_id
            ),
            source_origin=history.source_origin,
            as_of=as_of,
            slots=tuple(results),
            coverage_intervals=coverage,
            unmatched_event_ids=unmatched,
        )
