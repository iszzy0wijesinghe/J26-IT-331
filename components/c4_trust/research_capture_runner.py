"""Isolated batch processing of signed research telemetry."""

import math
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from cryptography import x509

from components.c4_trust.behavioral_features import MODE_INTERVALS_SECONDS
from components.c4_trust.certificate_validator import CertificateValidator
from components.c4_trust.cryptographic_gate import CryptographicGate
from components.c4_trust.registry import DeviceRegistry
from components.c4_trust.research_capture import ResearchCaptureCollector
from components.c4_trust.signature_verifier import SignatureVerifier
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class CaptureInput:
    """Signed telemetry and trusted collection context."""

    raw_envelope: bytes
    received_at: datetime
    expected_device_id: str
    expected_zone: str
    operating_mode: str
    scenario_id: str
    expected_interval_seconds: float | None = None


@dataclass(frozen=True)
class CaptureBatchResult:
    records: list[dict[str, Any]]
    submitted: int
    rejected: int
    duplicates: int

    @property
    def collected(self) -> int:
        return len(self.records)


def validate_capture_inputs(
    inputs: list[CaptureInput],
) -> None:

    if not inputs:
        raise ValueError("Capture input must not be empty")

    previous = None

    for item in inputs:

        if (
            not isinstance(item.raw_envelope, bytes)
            or not item.raw_envelope
        ):
            raise ValueError("Signed envelope bytes required")

        if (
            item.received_at.tzinfo is None
            or item.received_at.utcoffset() is None
        ):
            raise ValueError("Timezone-aware receive time required")

        if previous is not None and item.received_at < previous:
            raise ValueError("Capture inputs must be chronological")

        if not item.expected_device_id.strip():
            raise ValueError("Expected device ID required")

        if not item.expected_zone.strip():
            raise ValueError("Expected zone required")

        if not item.scenario_id.strip():
            raise ValueError("Scenario ID required")

        if item.operating_mode not in MODE_INTERVALS_SECONDS:
            raise ValueError("Invalid operating mode")

        interval = item.expected_interval_seconds

        if interval is not None and (
            isinstance(interval, bool)
            or not math.isfinite(interval)
            or interval <= 0
        ):
            raise ValueError("Invalid expected reporting interval")

        previous = item.received_at


def run_signed_capture(
    inputs: list[CaptureInput],
    *,
    trusted_root: x509.Certificate,
    registry: DeviceRegistry,
    source_origin: SourceOrigin,
    collection_run_id: str,
    window_size: int = 20,
) -> CaptureBatchResult:
    """Verify and collect a bounded research capture.

    The caller must supply independently trusted registry bindings,
    certificate authority and recorded gateway receive timestamps.

    This function uses isolated in-memory replay and behavioral state.
    It does not perform production routing or establish hardware origin.
    """

    validate_capture_inputs(inputs)

    collector = ResearchCaptureCollector(
        source_origin=source_origin,
        collection_run_id=collection_run_id,
        window_size=window_size,
    )

    validator = CertificateValidator(
        trusted_root,
        registry,
    )

    verifier = SignatureVerifier(
        validator,
        registry,
    )

    gate = CryptographicGate(verifier)

    records = []
    rejected = 0
    duplicates = 0

    for item in inputs:

        result = gate.evaluate(
            item.raw_envelope,
            expected_device_id=item.expected_device_id,
            expected_zone=item.expected_zone,
            at_time=item.received_at,
        )

        if not result.mandatory_security_pass:

            rejected += 1
            continue

        if result.is_idempotent_duplicate:

            duplicates += 1
            continue

        record = collector.collect(
            result,
            received_at=item.received_at,
            operating_mode=item.operating_mode,
            scenario_id=item.scenario_id,
            expected_interval_seconds=(
                item.expected_interval_seconds
            ),
        )

        if record is None:
            raise RuntimeError(
                "Security gate and capture eligibility disagree"
            )

        records.append(record)

    return CaptureBatchResult(
        records=records,
        submitted=len(inputs),
        rejected=rejected,
        duplicates=duplicates,
    )
