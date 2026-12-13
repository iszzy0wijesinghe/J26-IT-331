"""Append-only read-model envelope shared by C1, C2, C4 and Golden Timeline.

This is an observability event, not an alternative to the frozen model contracts.
Producers validate their component contract first, then publish a non-secret
rendering of the decision. The dashboard never causes a security decision.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from shared.contracts.common import TimeAwareContractModel
from shared.enums import SourceOrigin

Component = Literal["C1", "C2", "C4", "GOLDEN"]
C2Event = Literal["SILENCE_DETECTED", "DIAGNOSIS", "BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT", "RECOVERY"]
AllowedEvents = {
    "C1": {"ASSESSMENT"},
    "C2": {"SILENCE_DETECTED", "DIAGNOSIS", "BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT", "RECOVERY"},
    "C4": {"ASSESSMENT"},
    "GOLDEN": {"OBSERVATION"},
}


class EvidenceEvent(TimeAwareContractModel):
    schema_version: str = Field(min_length=1)
    event_id: str = Field(min_length=1, max_length=128)
    component: Component
    event_type: str = Field(min_length=1, max_length=32)
    occurred_at: datetime
    zone_id: str = Field(min_length=1, max_length=128)
    device_id: str | None = None
    packet_id: str | None = None
    observation_id: str | None = None
    correlation_id: str | None = None
    source_origin: SourceOrigin
    payload: dict[str, Any]

    @model_validator(mode="after")
    def check_event(self) -> "EvidenceEvent":
        if self.event_type not in AllowedEvents[self.component]:
            raise ValueError("Unsupported component/event_type pair")
        if self.component in {"C1", "GOLDEN"} and not self.observation_id:
            raise ValueError("C1 and GOLDEN records must identify an observation")
        if self.component == "C4" and not self.packet_id:
            raise ValueError("C4 records must identify the assessed packet")
        p = self.payload
        if self.component == "C1":
            if p.get("credibility_label") not in {"CLEAN", "ANOMALY", "VALID_EVENT"}:
                raise ValueError("C1 must use the shared credibility label")
        if self.component == "C4":
            if p.get("routing_outcome") not in {"ACCEPT", "QUARANTINE", "REJECT"}:
                raise ValueError("C4 must report a routing outcome")
            if not isinstance(p.get("mandatory_security_pass"), bool):
                raise ValueError("C4 must report mandatory_security_pass as a boolean")
            if not p["mandatory_security_pass"] and p["routing_outcome"] != "REJECT":
                raise ValueError("Mandatory security failure must reject")
        if self.component == "GOLDEN":
            if not isinstance(p.get("value"), (int, float)) or isinstance(p.get("value"), bool):
                raise ValueError("GOLDEN observation must contain a numerical value")
            if p.get("recovery_provenance") not in {"DIRECT", "LATE_ORIGINAL", "BACKUP", "FUSED", "DERIVED"}:
                raise ValueError("GOLDEN observation requires provenance")
        return self
