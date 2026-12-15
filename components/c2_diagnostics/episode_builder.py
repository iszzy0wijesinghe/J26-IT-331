"""Small reproducible episode records for C2 detector comparisons.

These records are test/evaluation fixtures, not physical telemetry or labels
about real faults. A missed report alone does not identify its cause.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from components.c2_diagnostics.expected_report_monitor import ExpectedReportMonitor
from shared.contracts import ExpectedObservation, SilenceEvent
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class SilenceEpisode:
    """One expected report and the detector outcomes observed for it."""

    episode_id: str
    source_origin: SourceOrigin
    test_run_id: str
    expected: ExpectedObservation
    evaluated_at: datetime
    latest_accepted_report_at: datetime | None
    mode_aware_event: SilenceEvent | None
    fixed_timeout_detected: bool
    fixed_timeout_at: datetime


class SilenceEpisodeBuilder:
    """Compare a mode-aware deadline with a fixed-timeout baseline."""

    def __init__(self, *, fixed_timeout_seconds: float) -> None:
        if fixed_timeout_seconds <= 0:
            raise ValueError("fixed_timeout_seconds must be greater than zero")
        self.fixed_timeout_seconds = fixed_timeout_seconds
        self.monitor = ExpectedReportMonitor()

    def build(
        self,
        *,
        episode_id: str,
        test_run_id: str,
        expected: ExpectedObservation,
        evaluated_at: datetime,
        latest_accepted_report_at: datetime | None,
    ) -> SilenceEpisode:
        fixed_timeout_at = expected.last_accepted_report_at + timedelta(
            seconds=self.fixed_timeout_seconds
        )
        report_arrived = (
            latest_accepted_report_at is not None
            and latest_accepted_report_at >= expected.expected_next_report_at
        )
        fixed_timeout_detected = evaluated_at >= fixed_timeout_at and not report_arrived
        mode_aware_event = self.monitor.check(
            expected,
            checked_at=evaluated_at,
            latest_accepted_report_at=latest_accepted_report_at,
        )
        return SilenceEpisode(
            episode_id=episode_id,
            source_origin=SourceOrigin.SIMULATED,
            test_run_id=test_run_id,
            expected=expected,
            evaluated_at=evaluated_at,
            latest_accepted_report_at=latest_accepted_report_at,
            mode_aware_event=mode_aware_event,
            fixed_timeout_detected=fixed_timeout_detected,
            fixed_timeout_at=fixed_timeout_at,
        )
