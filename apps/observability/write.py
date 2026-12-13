"""Producer-side helper: C1/C2/C4/Golden services call this in THEIR transactions.

Do not call from the unauthenticated local preview. EvidenceEvent validates the
append-only envelope; producers remain responsible for their frozen original
model contract, security gate, and chronological provenance.
"""
from sqlalchemy.orm import Session

from database.evidence_models import ComponentEvidenceRecord
from shared.contracts.evidence import EvidenceEvent


def append_evidence(session: Session, event: EvidenceEvent) -> None:
    """Stage a new evidence event in a caller-controlled transaction (no commit)."""
    session.add(ComponentEvidenceRecord(**event.model_dump(mode="python")))
