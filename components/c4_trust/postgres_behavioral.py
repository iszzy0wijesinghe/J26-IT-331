"""Transaction-bound PostgreSQL behavioral feature extraction."""

from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from components.c4_trust.behavioral_features import BehavioralFeatureExtractor


class PostgresBehavioralFeatureExtractor:
    """Persist per-device behavioral history in the caller's transaction."""

    def __init__(
        self,
        session: Session,
        *,
        window_size: int = 20,
    ) -> None:
        if not 1 <= window_size <= 64:
            raise ValueError("window_size must be between 1 and 64")

        self._session = session
        self._window_size = window_size

    def extract(
        self,
        *,
        device_id: str,
        observed_at: datetime,
        **kwargs: Any,
    ) -> dict[str, Any]:
        """Restore, update and persist one device's behavioral state."""
        if observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")

        enabled = self._session.execute(
            text("""
                SELECT enabled
                FROM c4_devices
                WHERE device_id = :device_id
                FOR UPDATE
            """),
            {"device_id": device_id},
        ).scalar_one_or_none()

        if enabled is not True:
            raise ValueError("Unknown or disabled device")

        saved_state = self._session.execute(
            text("""
                SELECT state
                FROM c4_behavioral_state
                WHERE device_id = :device_id
            """),
            {"device_id": device_id},
        ).scalar_one_or_none()

        extractor = BehavioralFeatureExtractor(
            window_size=self._window_size,
        )

        if saved_state is not None:
            extractor.import_device_state(device_id, saved_state)

            previous = saved_state["prev_observed_at"]

            if previous is not None:
                previous_at = datetime.fromisoformat(previous)

                if observed_at < previous_at:
                    raise ValueError(
                        "Out-of-order behavioral observation"
                    )

        features = extractor.extract(
            device_id=device_id,
            observed_at=observed_at,
            **kwargs,
        )

        updated_state = extractor.export_device_state(device_id)

        if updated_state is None:
            raise RuntimeError("Behavioral state was not generated")

        self._session.execute(
            text("""
                INSERT INTO c4_behavioral_state (
                    device_id,
                    state,
                    updated_at
                )
                VALUES (
                    :device_id,
                    CAST(:state AS JSONB),
                    now()
                )
                ON CONFLICT (device_id)
                DO UPDATE SET
                    state = EXCLUDED.state,
                    updated_at = now()
            """),
            {
                "device_id": device_id,
                "state": json.dumps(updated_state, allow_nan=False),
            },
        )

        return features
