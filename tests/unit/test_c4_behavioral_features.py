"""Unit tests for C4 behavioral feature extraction (Part 5)."""

from datetime import UTC, datetime, timedelta

import pytest

from components.c4_trust.behavioral_features import (
    CATEGORICAL_FEATURES,
    FEATURE_SCHEMA_VERSION,
    MODE_INTERVALS_SECONDS,
    NUMERIC_FEATURES,
    BehavioralFeatureExtractor,
)

T0 = datetime(2026, 12, 1, tzinfo=UTC)


def extract_series(ext, n=5, **kwargs):
    out = []
    for i in range(n):
        out.append(
            ext.extract(
                device_id=kwargs.get("device_id", "DEV-1"),
                observed_at=T0 + timedelta(seconds=300 * i),
                boot_id=kwargs.get("boot_id", "boot-1"),
                packet_size_bytes=200,
                operating_mode=kwargs.get("operating_mode", "IDLE"),
                rssi_dbm=kwargs.get("rssi", -70.0),
                snr_db=kwargs.get("snr", 9.0),
                retry_count=kwargs.get("retry", 0),
                device_health=kwargs.get("health", {}),
            )
        )
    return out


def test_feature_schema_version_and_keys() -> None:
    ext = BehavioralFeatureExtractor()
    f = ext.extract(
        device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=100
    )
    assert f["schema_version"] == FEATURE_SCHEMA_VERSION
    for name in NUMERIC_FEATURES + CATEGORICAL_FEATURES:
        assert name in f
    assert f["operating_mode"] == "IDLE"


def test_first_packet_has_no_interval() -> None:
    ext = BehavioralFeatureExtractor()
    f = ext.extract(
        device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=100
    )
    assert f["packet_interval_s"] is None
    assert f["interval_deviation_s"] is None


def test_interval_and_deviation_computed() -> None:
    ext = BehavioralFeatureExtractor()
    extract_series(ext, n=3)
    # Third packet: interval = 300s, expected IDLE = 300 -> deviation 0.
    # Re-extract to inspect latest.
    # Direct check via fresh extractor:
    ext2 = BehavioralFeatureExtractor()
    ext2.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1)
    f2 = ext2.extract(
        device_id="D", observed_at=T0 + timedelta(seconds=310),
        boot_id="b", packet_size_bytes=1,
    )
    assert f2["packet_interval_s"] == 310.0
    assert f2["interval_deviation_s"] == 10.0
    assert f2["interval_dev_ratio"] == pytest.approx(10.0 / 300.0)


def test_mode_aware_expected_interval() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1,
                operating_mode="EMERGENCY")
    f = ext.extract(
        device_id="D", observed_at=T0 + timedelta(seconds=6), boot_id="b",
        packet_size_bytes=1, operating_mode="EMERGENCY",
    )
    assert f["expected_interval_seconds"] == MODE_INTERVALS_SECONDS["EMERGENCY"]
    assert f["interval_deviation_s"] == 1.0


def test_explicit_expected_interval_overrides() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1)
    f = ext.extract(
        device_id="D", observed_at=T0 + timedelta(seconds=100), boot_id="b",
        packet_size_bytes=1, expected_interval_seconds=100.0,
    )
    assert f["expected_interval_seconds"] == 100.0
    assert f["interval_deviation_s"] == 0.0


def test_rssi_deviation_is_causal() -> None:
    ext = BehavioralFeatureExtractor()
    extract_series(ext, n=4, rssi=-70.0)
    f = ext.extract(
        device_id="DEV-1", observed_at=T0 + timedelta(seconds=1500),
        boot_id="boot-1", packet_size_bytes=1, rssi_dbm=-90.0,
    )
    # Baseline excludes current sample: deviation ~ -20.
    assert f["rssi_deviation_dbm"] is not None
    assert f["rssi_deviation_dbm"] < -15.0


def test_health_deltas() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1,
                device_health={"battery_voltage": 4.0, "restart_count": 3})
    f = ext.extract(
        device_id="D", observed_at=T0 + timedelta(seconds=300), boot_id="b",
        packet_size_bytes=1,
        device_health={"battery_voltage": 3.9, "restart_count": 5,
                       "sensor_read_error": True},
    )
    assert f["battery_voltage_delta"] == pytest.approx(-0.1)
    assert f["restart_count_delta"] == 2.0
    assert f["sensor_read_error"] == 1.0


def test_reboot_resets_behavioral_state() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b1", packet_size_bytes=1)
    ext.extract(device_id="D", observed_at=T0 + timedelta(seconds=300),
                boot_id="b1", packet_size_bytes=1)
    # New boot: interval baseline must reset -> no interval feature.
    f = ext.extract(device_id="D", observed_at=T0 + timedelta(seconds=600),
                    boot_id="b2", packet_size_bytes=1)
    assert f["packet_interval_s"] is None


def test_missing_values_stay_missing() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1)
    f = ext.extract(
        device_id="D", observed_at=T0 + timedelta(seconds=300), boot_id="b",
        packet_size_bytes=1, rssi_dbm=None, snr_db=None, retry_count=None,
        device_health={},
    )
    assert f["rssi_dbm"] is None
    assert f["snr_db"] is None
    assert f["battery_voltage"] is None


def test_gap_ratio_accumulates() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="D", observed_at=T0, boot_id="b", packet_size_bytes=1)
    # Interval 1000s >> 2*300 expected -> gap.
    f = ext.extract(device_id="D", observed_at=T0 + timedelta(seconds=1000),
                    boot_id="b", packet_size_bytes=1)
    assert f["gap_ratio"] == 1.0


def test_naive_timestamp_rejected() -> None:
    ext = BehavioralFeatureExtractor()
    with pytest.raises(ValueError):
        ext.extract(device_id="D", observed_at=datetime(2026, 12, 1),
                    boot_id="b", packet_size_bytes=1)


def test_devices_have_independent_state() -> None:
    ext = BehavioralFeatureExtractor()
    ext.extract(device_id="A", observed_at=T0, boot_id="b", packet_size_bytes=1)
    f_b = ext.extract(device_id="B", observed_at=T0, boot_id="b", packet_size_bytes=1)
    assert f_b["packet_interval_s"] is None
    assert ext.state_size() == 2
