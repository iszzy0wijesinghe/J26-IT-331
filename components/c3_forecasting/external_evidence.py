"""External retrospective research evidence for GeoNex C3."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum

from shared.enums import SourceOrigin

EXTERNAL_EVIDENCE_VERSION = "1.0.0"


class ExternalMeasurementStatus(StrEnum):
    """Local data validation status, not C1 credibility."""

    OBSERVED = "OBSERVED"

    MISSING = "MISSING"

    INVALID = "INVALID"

    CONFLICT = "CONFLICT"


@dataclass(frozen=True, slots=True)
class ExternalObservation:
    """One external historical environmental measurement."""

    observation_id: str

    dataset_id: str

    source_reference: str

    source_file_sha256: str

    source_record_number: int

    source_column: str

    zone_id: str

    sensor_instance_id: str

    device_id: str

    family: str

    observed_at: datetime

    imported_at: datetime

    raw_value: str

    input_unit: str

    normalized_value: float | None

    canonical_unit: str

    status: ExternalMeasurementStatus

    mapping_version: str

    registry_version: str

    calibration_version: str

    source_origin: SourceOrigin = SourceOrigin.EXTERNAL

    evidence_version: str = EXTERNAL_EVIDENCE_VERSION

    @property
    def is_eligible_for_research(self) -> bool:

        return (
            self.status == ExternalMeasurementStatus.OBSERVED and self.normalized_value is not None
        )


@dataclass(frozen=True, slots=True)
class ExternalIngestionIssue:
    """A historical dataset ingestion problem."""

    source_record_number: int

    source_column: str | None

    reason: str


@dataclass(frozen=True, slots=True)
class ExternalIngestionResult:
    """Validated external historical dataset."""

    dataset_id: str

    dataset_name: str

    source_reference: str

    source_file_sha256: str

    mapping_sha256: str

    registry_sha256: str

    imported_at: datetime

    total_source_rows: int

    observations: tuple[ExternalObservation, ...]

    issues: tuple[ExternalIngestionIssue, ...]

    source_origin: SourceOrigin = SourceOrigin.EXTERNAL

    production_approval: bool = False

    @property
    def eligible_observations(
        self,
    ) -> tuple[ExternalObservation, ...]:

        return tuple(
            observation for observation in self.observations if observation.is_eligible_for_research
        )

    @property
    def total_observations(self) -> int:

        return len(self.observations)

    @property
    def total_issues(self) -> int:

        return len(self.issues)

    @property
    def observed_count(self) -> int:

        return len(self.eligible_observations)

    @property
    def missing_count(self) -> int:

        return sum(
            observation.status == ExternalMeasurementStatus.MISSING
            for observation in self.observations
        )

    @property
    def invalid_count(self) -> int:

        return sum(
            observation.status == ExternalMeasurementStatus.INVALID
            for observation in self.observations
        )

    @property
    def conflict_count(self) -> int:

        return sum(
            observation.status == ExternalMeasurementStatus.CONFLICT
            for observation in self.observations
        )

    def summary(self) -> dict:

        timestamps = [observation.observed_at for observation in self.observations]

        return {
            "dataset_id": self.dataset_id,
            "dataset_name": self.dataset_name,
            "source_reference": (self.source_reference),
            "source_origin": (self.source_origin.value),
            "source_file_sha256": (self.source_file_sha256),
            "mapping_sha256": (self.mapping_sha256),
            "registry_sha256": (self.registry_sha256),
            "imported_at": (self.imported_at.isoformat()),
            "total_source_rows": (self.total_source_rows),
            "total_observations": (self.total_observations),
            "observed_count": self.observed_count,
            "missing_count": self.missing_count,
            "invalid_count": self.invalid_count,
            "conflict_count": self.conflict_count,
            "total_issues": self.total_issues,
            "first_observation": (min(timestamps).isoformat() if timestamps else None),
            "last_observation": (max(timestamps).isoformat() if timestamps else None),
            "observations_by_family": dict(
                Counter(observation.family for observation in self.observations)
            ),
            "observations_by_status": dict(
                Counter(observation.status.value for observation in self.observations)
            ),
            "data_purpose": "RESEARCH",
            "production_approval": False,
        }
