"""Independent, unlabelled C4 behavioral research collection."""

import hashlib
from datetime import UTC, datetime
from typing import Any

from components.c4_trust.behavioral_features import (
    MODE_INTERVALS_SECONDS,
    BehavioralFeatureExtractor,
)
from components.c4_trust.behavioral_input import extract_verified_features
from components.c4_trust.cryptographic_gate import GateResult
from shared.enums import SourceOrigin

CAPTURE_SCHEMA_VERSION = "c4-research-capture/1.0"

ALLOWED_ORIGINS = frozenset({
    SourceOrigin.SIMULATED,
    SourceOrigin.PHYSICAL_DEMO,
})


class ResearchCaptureCollector:
    """Collect new verified observations without ML inference.

    Source origin must come from a trusted collection configuration,
    not from an untrusted incoming packet.

    Declaring PHYSICAL_DEMO does not establish hardware provenance.
    This collector does not make routing or production trust decisions.
    """

    def __init__(
        self,
        *,
        source_origin: SourceOrigin,
        collection_run_id: str,
        window_size: int = 20,
    ) -> None:
        if (
            not isinstance(source_origin, SourceOrigin)
            or source_origin not in ALLOWED_ORIGINS
        ):
            raise ValueError("Unsupported capture source origin")

        if not collection_run_id.strip():
            raise ValueError("Collection run ID is required")

        if type(window_size) is not int or not 1 <= window_size <= 64:
            raise ValueError("Invalid feature window size")

        self._source_origin = source_origin
        self._collection_run_id = collection_run_id
        self._window_size = window_size

        self._extractor = BehavioralFeatureExtractor(
            window_size=window_size
        )

        self._seen: set[tuple[str, str]] = set()

    def collect(
        self,
        gate: GateResult,
        *,
        received_at: datetime,
        operating_mode: str,
        scenario_id: str,
        expected_interval_seconds: float | None = None,
    ) -> dict[str, Any] | None:

        packet = gate.signed_packet

        if (
            not gate.mandatory_security_pass
            or gate.is_idempotent_duplicate
            or packet is None
        ):
            return None

        if operating_mode not in MODE_INTERVALS_SECONDS:
            raise ValueError("Invalid operating mode")

        if not scenario_id.strip():
            raise ValueError("Scenario ID is required")

        if (
            received_at.tzinfo is None
            or received_at.utcoffset() is None
        ):
            raise ValueError("Timezone-aware receive time required")

        key = (packet.device_id, packet.packet_id)

        if key in self._seen:
            return None

        features = extract_verified_features(
            gate,
            self._extractor.extract,
            operating_mode=operating_mode,
            expected_interval_seconds=expected_interval_seconds,
        )

        record = {
            "capture_schema_version": CAPTURE_SCHEMA_VERSION,
            "collection_run_id": self._collection_run_id,
            "scenario_id": scenario_id,
            "source_origin": self._source_origin.value,
            "device_id": packet.device_id,
            "packet_id": packet.packet_id,
            "boot_id": packet.boot_id,
            "observed_at": packet.observed_at.isoformat(),
            "received_at": received_at.astimezone(UTC).isoformat(),
            "payload_sha256": hashlib.sha256(
                packet.canonical_bytes
            ).hexdigest(),
            "feature_window_size": self._window_size,
            "features": features,
            "label": None,
            "label_basis": None,
            "label_status": "UNREVIEWED",
            "mandatory_security_pass": True,
            "external_provenance_review_required": True,
            "physical_hardware_verified": False,
            "production_approved": False,
        }

        self._seen.add(key)

        return record
