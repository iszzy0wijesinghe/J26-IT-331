"""Authenticated staged telemetry ingestion router for Core."""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session
from starlette.concurrency import run_in_threadpool

from components.c4_trust.gateway_receipt import ReceiptStore
from components.c4_trust.inbox import InboxRecord
from components.c4_trust.ingest_admission import SlidingWindowIngestLimiter
from components.c4_trust.packet_envelope import MAX_ENVELOPE_BYTES
from components.c4_trust.postgres_inbox import PostgresInboxStore
from components.c4_trust.postgres_ingest_capacity import (
    InboxAdmissionBusy,
    InboxCapacityError,
    PostgresInboxCapacityGuard,
)
from shared.enums import SourceOrigin


@dataclass(frozen=True)
class IngestBinding:
    """Identity context resolved by authenticated Core authorization."""

    expected_device_id: str
    expected_zone: str
    source_origin: SourceOrigin

    def __post_init__(self) -> None:
        for value in (self.expected_device_id, self.expected_zone):
            if (
                not isinstance(value, str)
                or not 1 <= len(value) <= 128
                or value != value.strip()
            ):
                raise ValueError("Invalid authorized device binding")

        if (
            not isinstance(self.source_origin, SourceOrigin)
            or self.source_origin.value == "ALL"
        ):
            raise ValueError("Invalid authorized source origin")


def build_c4_ingest_router(
    *,
    session_factory: Callable[[], AbstractContextManager[Session]],
    authorize: Callable[..., IngestBinding],
    max_attempts: int = 3,
    rate_limiter: SlidingWindowIngestLimiter | None = None,
    capacity_guard: PostgresInboxCapacityGuard | None = None,
    receipt_store: ReceiptStore | None = None,
) -> APIRouter:
    """Prepare the router for authenticated Core mounting."""

    if type(max_attempts) is not int or not 1 <= max_attempts <= 10:
        raise ValueError("Invalid maximum processing attempts")

    router = APIRouter(
        prefix="/api/v1/telemetry/ingest",
        tags=["C4 Telemetry Ingestion"],
    )

    authorization_dependency = Depends(authorize)

    def require_binding(binding: IngestBinding) -> None:
        if not isinstance(binding, IngestBinding):
            raise HTTPException(
                status_code=403,
                detail="Authorized telemetry binding required",
            )

    def persist(record: InboxRecord) -> None:
        with session_factory() as session:
            with session.begin():
                if capacity_guard is not None:
                    capacity_guard.ensure_available(session, record)

                inserted = PostgresInboxStore(session).enqueue(record)

                if not inserted:
                    raise RuntimeError("Staging identifier collision")

    @router.post("", status_code=202)
    async def submit(
        request: Request,
        response: Response,
        binding: IngestBinding = authorization_dependency,
    ) -> dict:
        require_binding(binding)

        if rate_limiter is not None:
            admission = rate_limiter.admit((
                binding.source_origin.value,
                binding.expected_device_id,
                binding.expected_zone,
            ))

            if not admission.allowed:
                raise HTTPException(
                    status_code=429,
                    detail="Telemetry ingestion rate limit exceeded",
                    headers={
                        "Retry-After": str(
                            admission.retry_after_seconds
                        ),
                        "Cache-Control": "no-store",
                    },
                )

        content_type = request.headers.get("content-type", "")
        media_type = content_type.split(";", 1)[0].strip().lower()

        if media_type != "application/json":
            raise HTTPException(
                status_code=415,
                detail="Original JSON envelope required",
            )

        encoding = request.headers.get(
            "content-encoding", "identity"
        ).strip().lower()

        if encoding != "identity":
            raise HTTPException(
                status_code=415,
                detail="Compressed envelopes are not supported",
            )

        declared_length = request.headers.get("content-length")

        if declared_length is not None:
            try:
                length = int(declared_length)
            except ValueError:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid content length",
                ) from None

            if length < 0:
                raise HTTPException(
                    status_code=400,
                    detail="Invalid content length",
                )

            if length > MAX_ENVELOPE_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Telemetry envelope too large",
                )

        body = bytearray()

        async for chunk in request.stream():
            if len(body) + len(chunk) > MAX_ENVELOPE_BYTES:
                raise HTTPException(
                    status_code=413,
                    detail="Telemetry envelope too large",
                )

            body.extend(chunk)

        received_at = datetime.now(UTC)
        staging_id = f"c4stage-{uuid.uuid4().hex}"

        record = InboxRecord(
            staging_id=staging_id,
            raw_envelope=bytes(body),
            received_at=received_at,
            expected_device_id=binding.expected_device_id,
            expected_zone=binding.expected_zone,
            source_origin=binding.source_origin,
            correlation_id=staging_id,
            max_attempts=max_attempts,
            created_at=received_at,
        )

        try:
            await run_in_threadpool(persist, record)

        except InboxAdmissionBusy:
            raise HTTPException(
                status_code=503,
                detail="Telemetry inbox temporarily busy",
                headers={
                    "Retry-After": "1",
                    "Cache-Control": "no-store",
                },
            ) from None

        except InboxCapacityError:
            raise HTTPException(
                status_code=503,
                detail="Telemetry inbox capacity unavailable",
                headers={
                    "Retry-After": "30",
                    "Cache-Control": "no-store",
                },
            ) from None

        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Telemetry staging unavailable",
            ) from None

        response.headers["Cache-Control"] = "no-store"
        response.headers["Location"] = (
            f"/api/v1/telemetry/ingest/{staging_id}"
        )

        return {
            "schema_version": "1.0",
            "staging_id": staging_id,
            "status": "PENDING",
            "received_at": received_at.isoformat(),
            "correlation_id": staging_id,
        }

    @router.get("/{staging_id}")
    def get_status(
        staging_id: str,
        response: Response,
        binding: IngestBinding = authorization_dependency,
    ) -> dict:
        require_binding(binding)

        response.headers["Cache-Control"] = "no-store"

        if not re.fullmatch(r"c4stage-[0-9a-f]{32}", staging_id):
            raise HTTPException(
                status_code=404,
                detail="Staged packet not found",
            )

        try:
            with session_factory() as session:
                row = session.execute(
                    text("""
                        SELECT staging_id, status, received_at,
                               processed_at, assessment_id,
                               routing_outcome, error_code,
                               attempts, max_attempts, correlation_id
                        FROM c4_ingest_inbox
                        WHERE staging_id = :staging_id
                          AND expected_device_id = :device_id
                          AND expected_zone = :zone_id
                          AND source_origin = :source_origin
                    """),
                    {
                        "staging_id": staging_id,
                        "device_id": binding.expected_device_id,
                        "zone_id": binding.expected_zone,
                        "source_origin": binding.source_origin.value,
                    },
                ).mappings().one_or_none()

                result = dict(row) if row is not None else None

        except Exception:
            raise HTTPException(
                status_code=503,
                detail="Telemetry staging unavailable",
            ) from None

        if result is None:
            raise HTTPException(
                status_code=404,
                detail="Staged packet not found",
            )

        payload: dict = {
            "schema_version": "1.0",
            **result,
        }

        # GNXRCPT1 receipt is exposed only for durable terminal security
        # dispositions (never for FAILED pre-assessment rows, which have
        # no packet identity to bind). The gateway fetches it here and
        # delivers the raw bytes to the device.
        if (
            receipt_store is not None
            and result.get("status")
            in ("ACCEPTED", "QUARANTINED", "REJECTED")
        ):
            try:
                issued = receipt_store.get(staging_id)
            except Exception:
                issued = None
            if issued is not None:
                payload["receipt"] = {
                    "format": "GNXRCPT1",
                    "issuer_id": issued.issuer_id,
                    "key_id": issued.key_id,
                    "disposition": issued.disposition,
                    "packet_id": issued.packet_id,
                    "issued_at_ms": issued.issued_at_ms,
                    "data_hex": issued.receipt.hex(),
                }

        return payload

    return router
