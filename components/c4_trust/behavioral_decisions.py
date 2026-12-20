"""Behavioral decision storage contracts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol


class BehavioralDecisionConflict(ValueError):
    """An immutable behavioral decision conflicts with existing data."""


@dataclass(frozen=True)
class BehavioralDecision:
    score: float | None
    model_version: str | None
    model_unavailable: bool
    threshold: float

    def __post_init__(self) -> None:
        if (
            isinstance(self.threshold, bool)
            or not math.isfinite(self.threshold)
            or not 0 <= self.threshold <= 1
        ):
            raise ValueError("Invalid behavioral threshold")

        if type(self.model_unavailable) is not bool:
            raise ValueError("Invalid model availability status")

        if self.model_unavailable:
            if self.score is not None:
                raise ValueError("Unavailable model cannot provide a score")
        elif (
            self.score is None
            or isinstance(self.score, bool)
            or not math.isfinite(self.score)
            or not 0 <= self.score <= 1
        ):
            raise ValueError("Invalid behavioral score")


class BehavioralDecisionStore(Protocol):
    """Immutable decisions associated with verified packets."""

    def load(
        self,
        device_id: str,
        packet_id: str,
        payload_sha256: str,
    ) -> BehavioralDecision | None:
        ...

    def save(
        self,
        device_id: str,
        packet_id: str,
        payload_sha256: str,
        decision: BehavioralDecision,
    ) -> None:
        ...
