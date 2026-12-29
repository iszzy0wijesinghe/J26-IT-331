"""Read-only compatibility check for COMPLETE committed C1 decisions.

Not a C2 diagnosis, recovery authorization, Golden builder or publisher.
Core supplies the authoritative C4 record, observation, committed C1 document
and actual C1 visibility time. It remains responsible for validating provenance
and publication, including recovered/estimated observations.
"""

import json
from dataclasses import asdict, dataclass
from datetime import datetime
from math import isfinite

from apps.observability.publish import from_c1
from components.c1_credibility.assessment_persistence import (
    Document,
    assessment_id,
    processing_reference,
)
from components.c1_credibility.inference_adapter import ModelIdentity
from shared.contracts.c1_credibility import C1CredibilityAssessment
from shared.contracts.c4_trust import C4TrustAssessment
from shared.contracts.telemetry import SensorObservation
from shared.enums import (
    AssessmentContext,
    C1ContextStatus,
    C1CredibilityLabel,
    C4RoutingOutcome,
    C4TrustLabel,
    ProcessingStatus,
    RecoveryProvenance,
    SourceOrigin,
)


@dataclass(frozen=True, slots=True)
class DirectEligibility:
    diagnostic_context: bool
    golden_candidate: bool
    reason: str


def review_direct(
    document: Document,
    observation: SensorObservation,
    trust: C4TrustAssessment,
    *,
    origin: SourceOrigin,
    test_run_id: str | None,
    provenance: RecoveryProvenance,
    c1_visible_at: datetime,
    as_of: datetime,
) -> DirectEligibility:
    """Check direct-measurement compatibility, not an authoritative permit.

    Never convert ANOMALY into a missing reading, nor treat VALID_EVENT as
    landslide truth. A C2 consumer may inspect valid anomaly evidence but
    it does not thereby have permission to use the measurement for recovery.
    """
    refused = DirectEligibility(False, False, "CHAIN_INELIGIBLE")
    if provenance is not RecoveryProvenance.DIRECT:
        return DirectEligibility(False, False, "RECOVERY_POLICY_REQUIRED")
    try:
        o = SensorObservation.model_validate(observation.model_dump())
        c4 = C4TrustAssessment.model_validate(trust.model_dump())
        d = json.loads(document.body)
        a = C1CredibilityAssessment.model_validate(d["assessment"])
        t = d["trace"]
        trace_obs = SensorObservation.model_validate(t["observation"])
        available = datetime.fromisoformat(t["available_at"])
        cutoff = datetime.fromisoformat(t["as_of"])
        accepted = datetime.fromisoformat(d["accepted_at"])
        scores = a.class_probabilities
        identity = ModelIdentity()
        # ModelIdentity is a slotted object; stored JSON uses lists for tuples.

        expected_model = json.loads(json.dumps(asdict(identity)))
        if not (
            isinstance(origin, SourceOrigin)
            and o.source_origin is origin
            and o.test_run_id == test_run_id
            and (origin not in (SourceOrigin.SIMULATED, SourceOrigin.SYNTHETIC) or test_run_id)
            and c4.schema_version == a.schema_version == "1.0"
            and c4.packet_id == o.packet_id
            and c4.device_id == o.device_id
            and c4.correlation_id == a.correlation_id == o.correlation_id
            and c4.test_run_id == a.test_run_id == o.test_run_id
            and c4.assessment_id == d["c4_assessment_id"] == t["c4_assessment_id"]
            and c4.mandatory_security_pass
            and c4.routing_outcome is C4RoutingOutcome.ACCEPT
            and c4.trust_label is C4TrustLabel.TRUSTED
            and c4.processing_status is a.processing_status is ProcessingStatus.OK
            and c4.assessment_context is a.assessment_context is AssessmentContext.RUNTIME
            and a.context_status in (C1ContextStatus.COMPLETE, C1ContextStatus.PARTIAL)
            and document.assessment_id == a.assessment_id == assessment_id(o.observation_id)
            and document.observation_id
            == a.observation_id
            == d["observation_id"]
            == o.observation_id
            and document.reference
            == d["processing_reference"]
            == processing_reference(d["accepted_id"])
            and d["format_version"] == 1
            and d["model"] == expected_model
            and a.model_version == identity.model_version
            and t["assessment_id"] == a.assessment_id
            and t["context_status"] == a.context_status.value
            and t["assessment_context"] == a.assessment_context.value
            and t["packet_id"] == o.packet_id
            and t["source_origin"] == origin.value
            and t["test_run_id"] == test_run_id
            and t["device_id"] == o.device_id
            and t["zone_id"] == o.zone_id
            and trace_obs == o
            and d["evidence"] == from_c1(a, o).model_dump(mode="json")
            and all(
                x.utcoffset() is not None
                for x in (available, cutoff, accepted, c1_visible_at, as_of)
            )
            and o.observed_at
            <= o.received_at
            <= c4.generated_at
            <= accepted
            <= available
            <= cutoff
            <= a.generated_at
            <= c1_visible_at
            <= as_of
            and scores is not None
            and set(scores) == set(C1CredibilityLabel)
            and all(isfinite(p) for p in scores.values())
            and abs(sum(scores.values()) - 1) <= 1e-6
            and a.credibility_label == max(C1CredibilityLabel, key=scores.__getitem__)
            and a.confidence == scores[a.credibility_label]
            and d["sensor_type"].upper() == "SOIL_MOISTURE"
            and o.unit == "%"
            and o.value is not None
            and isfinite(o.value)
        ):
            return refused
    except (AttributeError, TypeError, KeyError, ValueError, OverflowError):
        return refused
    if a.credibility_label is C1CredibilityLabel.ANOMALY:
        return DirectEligibility(True, False, "ANOMALY_DIAGNOSTIC_ONLY")
    return DirectEligibility(True, True, "DIRECT_CANDIDATE_ONLY")
