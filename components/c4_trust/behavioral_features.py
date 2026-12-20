"""Behavioral feature extraction for GeoNex C4 Layer-2 ML (Part 5).

Produces the versioned behavioral feature vector ``C4FS_BEHAVIORAL_V1``
from *accepted* telemetry context only. Features are causal: they use
only information available at prediction time (current packet plus
rolling history of previously accepted packets for the same device).

Feature families (per docs/components/08_C4_DEVELOPMENT_GUIDE.md §34-41):

- B0 timing:      packet_interval_s, interval_deviation_s,
                 interval_dev_ratio, rolling_interval_mean_s,
                 rolling_interval_std_s, gap_ratio
- B1 radio/link:  rssi_dbm, rssi_rolling_mean_dbm, rssi_deviation_dbm,
                 snr_db, snr_deviation_db, retry_count
- B2 packet:      packet_size_bytes
- B3 health:      battery_voltage, battery_voltage_delta,
                 supply_current, restart_count_delta, sensor_read_error
- context:        operating_mode (categorical), expected_interval_seconds

Sources and caveats:

- ``observed_at`` is device-claimed but authenticated; intervals are
  computed gateway-side from consecutive accepted observations.
- RSSI/SNR/retry_count are gateway-measured transport metadata (unsigned
  but receiver-generated — trusted as receiver observation, not as device
  claims).
- battery_voltage/supply_current/restart_count/sensor_read_error are
  device-reported via the signed device_health block.
- operating_mode is supplied by the caller from the acknowledged sampling
  policy context; expected_interval_seconds likewise (falling back to the
  shared MODE_INTERVALS_SECONDS table when not provided).
- Device identity (device_id) is NOT a feature — it is metadata, to avoid
  device-shortcut leakage.
- Missing sensor values stay missing (None); preprocessing handles
  imputation. Nothing is fabricated.

State resets when ``boot_id`` changes (legitimate reboot) so post-reboot
behavior is not compared against pre-reboot baselines.
"""

from __future__ import annotations

import math
import statistics
from collections import OrderedDict, deque
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

FEATURE_SCHEMA_VERSION = "C4FS_BEHAVIORAL_V1"

NUMERIC_FEATURES: tuple[str, ...] = (
    "packet_interval_s",
    "interval_deviation_s",
    "interval_dev_ratio",
    "rolling_interval_mean_s",
    "rolling_interval_std_s",
    "gap_ratio",
    "rssi_dbm",
    "rssi_rolling_mean_dbm",
    "rssi_deviation_dbm",
    "snr_db",
    "snr_deviation_db",
    "retry_count",
    "packet_size_bytes",
    "battery_voltage",
    "battery_voltage_delta",
    "supply_current",
    "restart_count_delta",
    "sensor_read_error",
    "expected_interval_seconds",
)

CATEGORICAL_FEATURES: tuple[str, ...] = ("operating_mode",)

# Shared mode->expected reporting interval (seconds), mirrored from
# shared.simulation.generator so C4 does not import simulation internals
# at runtime. Callers may override per-packet via expected_interval_seconds.
MODE_INTERVALS_SECONDS: dict[str, float] = {
    "DEEP_SLEEP": 900.0,
    "IDLE": 300.0,
    "RISK": 60.0,
    "WARNING": 15.0,
    "EMERGENCY": 5.0,
}

# A gap is an interval longer than this multiple of the expected interval.
_GAP_FACTOR = 2.0


def _f(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)) and math.isfinite(float(value)):
        return float(value)
    return None


@dataclass
class _DeviceBehaviorState:
    boot_id: str | None = None
    prev_observed_at: datetime | None = None
    prev_battery: float | None = None
    prev_restart_count: float | None = None
    intervals: deque[float] = field(default_factory=lambda: deque(maxlen=64))
    rssi_samples: deque[float] = field(default_factory=lambda: deque(maxlen=64))
    snr_samples: deque[float] = field(default_factory=lambda: deque(maxlen=64))
    gap_count: int = 0
    interval_count: int = 0


class BehavioralFeatureExtractor:
    """Maintains per-device rolling state and emits feature vectors.

    Only call ``extract`` for packets that passed the deterministic gate —
    rejected packets must never enter behavioral history.
    """

    def __init__(self, *, window_size: int = 20) -> None:
        if window_size <= 0:
            raise ValueError("window_size must be positive")
        self._window = window_size
        self._states: OrderedDict[str, _DeviceBehaviorState] = OrderedDict()

    def extract(
        self,
        *,
        device_id: str,
        observed_at: datetime,
        boot_id: str | None,
        packet_size_bytes: int,
        operating_mode: str = "IDLE",
        expected_interval_seconds: float | None = None,
        rssi_dbm: float | None = None,
        snr_db: float | None = None,
        retry_count: int | None = None,
        device_health: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Return the C4FS_BEHAVIORAL_V1 feature dict for one packet."""
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        health = device_health or {}

        state = self._states.get(device_id)
        if state is None:
            state = _DeviceBehaviorState()
            self._states[device_id] = state
        elif boot_id is not None and state.boot_id is not None and boot_id != state.boot_id:
            # Legitimate reboot: reset behavioral baseline.
            state = _DeviceBehaviorState()
            self._states[device_id] = state
        state.boot_id = boot_id or state.boot_id
        self._states.move_to_end(device_id)

        expected = expected_interval_seconds
        if expected is None:
            expected = MODE_INTERVALS_SECONDS.get(operating_mode)
        expected = _f(expected)

        # --- timing features (B0) -------------------------------------
        interval = None
        if state.prev_observed_at is not None:
            interval = (observed_at - state.prev_observed_at).total_seconds()
            if interval >= 0:
                state.intervals.append(interval)
                state.interval_count += 1
                if expected and interval > _GAP_FACTOR * expected:
                    state.gap_count += 1
        windowed = list(state.intervals)[-self._window :]
        interval_mean = (
            statistics.fmean(windowed) if windowed else None
        )
        interval_std = (
            statistics.pstdev(windowed) if len(windowed) > 1 else 0.0
        )
        gap_ratio = (
            state.gap_count / state.interval_count if state.interval_count else None
        )
        deviation = (
            interval - expected
            if interval is not None and expected is not None
            else None
        )
        dev_ratio = (
            deviation / expected
            if deviation is not None and expected
            else None
        )
        state.prev_observed_at = observed_at

        # --- radio features (B1) --------------------------------------
        rssi = _f(rssi_dbm)
        snr = _f(snr_db)
        if rssi is not None:
            state.rssi_samples.append(rssi)
        if snr is not None:
            state.snr_samples.append(snr)
        rssi_window = list(state.rssi_samples)[-self._window :]
        snr_window = list(state.snr_samples)[-self._window :]
        rssi_mean = statistics.fmean(rssi_window) if rssi_window else None
        # Exclude the current sample from deviation baseline when possible.
        rssi_base = (
            statistics.fmean(rssi_window[:-1])
            if len(rssi_window) > 1
            else None
        )
        snr_base = (
            statistics.fmean(snr_window[:-1])
            if len(snr_window) > 1
            else None
        )

        # --- device health features (B3) -------------------------------
        battery = _f(health.get("battery_voltage"))
        supply = _f(health.get("supply_current"))
        restart = _f(health.get("restart_count"))
        sensor_err = health.get("sensor_read_error")
        battery_delta = (
            battery - state.prev_battery
            if battery is not None and state.prev_battery is not None
            else None
        )
        restart_delta = (
            restart - state.prev_restart_count
            if restart is not None and state.prev_restart_count is not None
            else None
        )
        state.prev_battery = battery if battery is not None else state.prev_battery
        state.prev_restart_count = (
            restart if restart is not None else state.prev_restart_count
        )

        features: dict[str, Any] = {
            "schema_version": FEATURE_SCHEMA_VERSION,
            "device_id": device_id,  # metadata only — stripped before ML
            "observed_at": observed_at.isoformat(),
            "operating_mode": operating_mode,
            "packet_interval_s": interval,
            "interval_deviation_s": deviation,
            "interval_dev_ratio": dev_ratio,
            "rolling_interval_mean_s": interval_mean,
            "rolling_interval_std_s": interval_std,
            "gap_ratio": gap_ratio,
            "rssi_dbm": rssi,
            "rssi_rolling_mean_dbm": rssi_mean,
            "rssi_deviation_dbm": (
                rssi - rssi_base
                if rssi is not None and rssi_base is not None
                else None
            ),
            "snr_db": snr,
            "snr_deviation_db": (
                snr - snr_base
                if snr is not None and snr_base is not None
                else None
            ),
            "retry_count": _f(retry_count),
            "packet_size_bytes": (
                float(packet_size_bytes)
                if packet_size_bytes is not None
                else None
            ),
            "battery_voltage": battery,
            "battery_voltage_delta": battery_delta,
            "supply_current": supply,
            "restart_count_delta": restart_delta,
            "sensor_read_error": (1.0 if sensor_err else 0.0) if sensor_err is not None else None,
            "expected_interval_seconds": expected,
        }
        return features


    def export_device_state(self, device_id: str) -> dict[str, Any] | None:
        """Export one device's behavioral history as JSON-compatible data."""
        state = self._states.get(device_id)

        if state is None:
            return None

        return {
            "state_version": 1,
            "feature_schema_version": FEATURE_SCHEMA_VERSION,
            "window_size": self._window,
            "boot_id": state.boot_id,
            "prev_observed_at": (
                state.prev_observed_at.isoformat()
                if state.prev_observed_at is not None
                else None
            ),
            "prev_battery": state.prev_battery,
            "prev_restart_count": state.prev_restart_count,
            "intervals": list(state.intervals),
            "rssi_samples": list(state.rssi_samples),
            "snr_samples": list(state.snr_samples),
            "gap_count": state.gap_count,
            "interval_count": state.interval_count,
        }

    def import_device_state(
        self,
        device_id: str,
        data: dict[str, Any],
    ) -> None:
        """Restore validated behavioral history for one device."""
        if not isinstance(data, dict):
            raise ValueError("Invalid behavioral state")

        if data.get("state_version") != 1:
            raise ValueError("Unsupported behavioral state version")

        if data.get("feature_schema_version") != FEATURE_SCHEMA_VERSION:
            raise ValueError("Behavioral feature schema mismatch")

        if data.get("window_size") != self._window:
            raise ValueError("Behavioral window size mismatch")

        def number(value: Any) -> float | None:
            if value is None:
                return None
            result = _f(value)
            if result is None:
                raise ValueError("Invalid behavioral numeric value")
            return result

        def samples(name: str) -> deque[float]:
            values = data[name]
            if not isinstance(values, list) or len(values) > 64:
                raise ValueError(f"Invalid behavioral history: {name}")

            result: deque[float] = deque(maxlen=64)

            for value in values:
                parsed = number(value)
                if parsed is None:
                    raise ValueError(f"Invalid sample: {name}")
                result.append(parsed)

            return result

        boot_id = data["boot_id"]

        if boot_id is not None and not isinstance(boot_id, str):
            raise ValueError("Invalid boot ID")

        timestamp = data["prev_observed_at"]

        if timestamp is not None:
            if not isinstance(timestamp, str):
                raise ValueError("Invalid behavioral timestamp")

            timestamp = datetime.fromisoformat(timestamp)

            if timestamp.utcoffset() is None:
                raise ValueError("Behavioral timestamp must be timezone-aware")

        gap_count = data["gap_count"]
        interval_count = data["interval_count"]

        if (
            type(gap_count) is not int
            or type(interval_count) is not int
            or not 0 <= gap_count <= interval_count
        ):
            raise ValueError("Invalid behavioral counters")

        intervals = samples("intervals")

        if (
            any(value < 0 for value in intervals)
            or len(intervals) != min(interval_count, 64)
        ):
            raise ValueError("Invalid interval history")

        state = _DeviceBehaviorState(
            boot_id=boot_id,
            prev_observed_at=timestamp,
            prev_battery=number(data["prev_battery"]),
            prev_restart_count=number(data["prev_restart_count"]),
            intervals=intervals,
            rssi_samples=samples("rssi_samples"),
            snr_samples=samples("snr_samples"),
            gap_count=gap_count,
            interval_count=interval_count,
        )

        self._states[device_id] = state
        self._states.move_to_end(device_id)

    def reset_device(self, device_id: str) -> None:
        self._states.pop(device_id, None)

    def state_size(self) -> int:
        return len(self._states)
