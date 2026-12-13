"""Bounded, read-only PostgreSQL queries for local GeoNex evidence dashboards.

These are *stored* records, not a live/secure production API. The public preview
must never infer 'safe', a landslide risk probability or a meaningful risk score
from missing evidence or rejected-packet percentages.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from database.evidence_models import ComponentEvidenceRecord as E
from database.models import SensorObservationRecord as O

ALLOWED_PAGES = frozenset({
    "integrity", "c1", "c2", "backup", "correlations", "golden",
    "security", "c4", "security-alerts", "rejections",
})
MAX_RECENT = 400
MAX_OBSERVATIONS = 600


def _conditions(model, *, after: datetime | None, zone: str | None, source: str):
    filters = []
    if after is not None:
        filters.append(model.occurred_at >= after if model is E else model.observed_at >= after)
    if zone:
        filters.append(model.zone_id == zone)
    if source != "ALL":
        filters.append(model.source_origin == source)
    return filters


def _evidence(session: Session, *, after: datetime | None, zone: str | None,
              source: str, component: str | None = None, limit: int = MAX_RECENT,
              event_types: tuple[str, ...] = (), outcomes: tuple[str, ...] = ()):
    filters = _conditions(E, after=after, zone=zone, source=source)
    if component:
        filters.append(E.component == component)
    if event_types:
        filters.append(E.event_type.in_(event_types))
    if outcomes:
        filters.append(E.payload["routing_outcome"].astext.in_(outcomes))
    return session.scalars(
        select(E).where(*filters).order_by(E.occurred_at.desc(), E.event_id.desc()).limit(limit)
    ).all()


def _observation_rows(session: Session, *, after: datetime | None, zone: str | None, source: str):
    return session.scalars(select(O).where(*_conditions(O, after=after, zone=zone, source=source))
                           .order_by(O.observed_at.desc(), O.observation_id.desc())
                           .limit(MAX_OBSERVATIONS)).all()


def _to_dict(e: E) -> dict[str, Any]:
    return {
        "event_id": e.event_id, "component": e.component, "event_type": e.event_type,
        "occurred_at": e.occurred_at.isoformat(), "zone_id": e.zone_id,
        "device_id": e.device_id, "packet_id": e.packet_id,
        "observation_id": e.observation_id, "correlation_id": e.correlation_id,
        "source_origin": e.source_origin, "payload": e.payload,
    }


def _count(session: Session, model, filters) -> int:
    return session.scalar(select(func.count()).select_from(model).where(*filters)) or 0


def _metric_counts(session: Session, after: datetime | None, zone: str | None, source: str):
    ef = _conditions(E, after=after, zone=zone, source=source)
    of = _conditions(O, after=after, zone=zone, source=source)
    totals = {
        "raw_observations": _count(session, O, of),
        "c1_assessments": _count(session, E, ef + [E.component == "C1", E.event_type == "ASSESSMENT"]),
        "c2_silence_events": _count(session, E, ef + [E.component == "C2", E.event_type == "SILENCE_DETECTED"]),
        "c2_backup_responses": _count(session, E, ef + [E.component == "C2", E.event_type == "BACKUP_RESPONSE"]),
        "golden_observations": _count(session, E, ef + [E.component == "GOLDEN", E.event_type == "OBSERVATION"]),
        "c4_assessments": _count(session, E, ef + [E.component == "C4", E.event_type == "ASSESSMENT"]),
    }
    for label in ("CLEAN", "ANOMALY", "VALID_EVENT"):
        totals[f"c1_{label.lower()}"] = _count(session, E, ef + [E.component == "C1", E.payload["credibility_label"].astext == label])
    return totals


def _security_counts(session: Session, *, after: datetime | None, zone: str | None,
                     source: str) -> dict[str, Any]:
    filters = _conditions(E, after=after, zone=zone, source=source) + [E.component == "C4", E.event_type == "ASSESSMENT"]
    outcome = E.payload["routing_outcome"].astext
    grouped = session.execute(
        select(outcome, func.count(), func.count(func.distinct(E.packet_id))).where(*filters).group_by(outcome)
    ).all()
    tally = {str(k): int(v) for k, v, _ in grouped if k is not None}
    packet_tally = {str(k): int(v) for k, _, v in grouped if k is not None}
    accepted, rejected, quarantine = (tally.get(x, 0) for x in ("ACCEPT", "REJECT", "QUARANTINE"))
    total = sum(tally.values())
    flagged = rejected + quarantine
    return {
        "evaluations": total, "accepted": accepted, "rejected": rejected,
        "quarantined": quarantine, "flagged": flagged,
        "accepted_packets": packet_tally.get("ACCEPT", 0),
        "rejected_packets": packet_tally.get("REJECT", 0),
        "quarantined_packets": packet_tally.get("QUARANTINE", 0),
        "accepted_share_pct": round(accepted * 100 / total, 1) if total else None,
        "flagged_share_pct": round(flagged * 100 / total, 1) if total else None,
        "interpretation": "Assessment percentages; distinct packet counts may overlap if a packet has multiple assessments. NOT a landslide risk or security guarantee",
    }


def _series(observations: list, events: list[E]) -> dict[str, Any]:
    latest_c1 = {}
    for e in events:
        if e.component == "C1" and e.observation_id and e.observation_id not in latest_c1:
            latest_c1[e.observation_id] = e.payload.get("credibility_label")
    raw, clean, golden, backup = [], [], [], []
    for o in reversed(observations):
        point = {"at": o.observed_at.isoformat(), "value": o.value,
                 "sensor_id": o.sensor_instance_id, "unit": o.unit,
                 "observation_id": o.observation_id, "source_origin": o.source_origin,
                 "zone_id": o.zone_id}
        if o.value is not None:
            raw.append(point)
            if latest_c1.get(o.observation_id) == "CLEAN":
                clean.append(dict(point))
    for e in reversed(events):
        if e.component == "GOLDEN" and e.event_type == "OBSERVATION":
            p = e.payload
            item = {"at": p.get("observed_at", e.occurred_at.isoformat()), "value": p.get("value"),
                    "sensor_id": p.get("sensor_instance_id"), "unit": p.get("unit"),
                    "observation_id": e.observation_id, "source_origin": e.source_origin,
                    "zone_id": e.zone_id, "recovery_provenance": p.get("recovery_provenance")}
            if isinstance(item["value"], (float, int)):
                golden.append(item)
                if item["recovery_provenance"] == "BACKUP":
                    backup.append(item)
    return {"raw": raw, "c1_clean": clean, "golden": golden, "backup_recovered": backup}


def _correlate(events: list[E]) -> list[dict]:
    """Temporal display only; does NOT infer causality or confirmed slope damage."""
    events = sorted(events, key=lambda x: x.occurred_at)
    anchors = [e for e in events if e.component == "C2" and e.event_type == "SILENCE_DETECTED"]
    result = []
    for s in reversed(anchors[-50:]):
        earlier = s.occurred_at - timedelta(minutes=30)
        later = s.occurred_at + timedelta(minutes=30)
        c1 = [e for e in events if e.zone_id == s.zone_id and e.component == "C1"
              and earlier <= e.occurred_at <= s.occurred_at
              and e.payload.get("credibility_label") in ("ANOMALY", "VALID_EVENT")]
        bkp = [e for e in events if e.zone_id == s.zone_id and e.component == "C2"
               and e.event_type in ("BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT")
               and s.occurred_at <= e.occurred_at <= later]
        result.append({
            "silence_event_id": s.event_id, "zone_id": s.zone_id,
            "device_id": s.device_id, "detected_at": s.occurred_at.isoformat(),
            "c1_context_before": [_to_dict(e) for e in c1[-20:]],
            "backup_activity_after": [_to_dict(e) for e in bkp[:20]],
            "temporal_window_minutes": 30,
            "note": "Chronological association only. No inferred diagnosis or causation.",
        })
    return result


def _page_rows(page: str, events: list[E]):
    if page == "c1":
        return [e for e in events if e.component == "C1"]
    if page == "c2":
        return [e for e in events if e.component == "C2" and e.event_type not in {"BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT"}]
    if page == "backup":
        return [e for e in events if e.component == "C2" and e.event_type in {"BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT"}]
    if page == "golden":
        return [e for e in events if e.component == "GOLDEN"]
    if page == "c4":
        return [e for e in events if e.component == "C4"]
    if page in {"security-alerts", "rejections"}:
        outcomes = {"REJECT", "QUARANTINE"} if page == "security-alerts" else {"REJECT"}
        return [e for e in events if e.component == "C4" and e.payload.get("routing_outcome") in outcomes]
    return []


def get_dashboard_page(session: Session, *, page: str, window_hours: int = 168,
                       zone: str | None = None, source: str = "PHYSICAL_DEMO") -> dict[str, Any]:
    if page not in ALLOWED_PAGES:
        raise ValueError("Invalid dashboard page")
    if window_hours not in (24, 168, 720, 2160):
        raise ValueError("Unsupported time window")
    if source not in {"PHYSICAL_DEMO", "SYNTHETIC", "SIMULATED", "EXTERNAL", "ALL"}:
        raise ValueError("Unsupported evidence origin")
    if zone is not None and (len(zone) > 128 or not zone or not all(c.isalnum() or c in "-_" for c in zone)):
        raise ValueError("Invalid zone identifier")
    after = datetime.now(timezone.utc) - timedelta(hours=window_hours)
    if page in {"integrity", "correlations"}:
        # Sample each component independently: heavy C1 traffic must not crowd
        # a quieter C2 backup history or Golden record out of the preview.
        events = [ev for component in ("C1", "C2", "GOLDEN")
                  for ev in _evidence(session, after=after, zone=zone, source=source,
                                      component=component, limit=MAX_RECENT)]
        events.sort(key=lambda x: (x.occurred_at, x.event_id), reverse=True)
    else:
        component = "C4" if page in {"security", "c4", "security-alerts", "rejections"} else (
            "GOLDEN" if page == "golden" else "C1" if page == "c1" else "C2")
        event_types = ("BACKUP_REQUEST", "BACKUP_RESPONSE", "BACKUP_TIMEOUT") if page == "backup" else ()
        outcomes = ("REJECT", "QUARANTINE") if page == "security-alerts" else (
            "REJECT",) if page == "rejections" else ()
        events = _evidence(session, after=after, zone=zone, source=source, component=component,
                           event_types=event_types, outcomes=outcomes, limit=MAX_RECENT)
    totals = _metric_counts(session, after=after, zone=zone, source=source) if page in ("integrity", "c1", "c2", "backup", "golden", "correlations") else {}
    security = _security_counts(session, after=after, zone=zone, source=source) if page.startswith("security") or page in ("c4", "rejections") else None
    rows = [_to_dict(e) for e in _page_rows(page, events)][:200]
    result = {
        "schema_version": "1.0", "status": "STORED_RECORDS" if events or (totals and totals.get("raw_observations")) else "NO_DATA",
        "is_live": False, "source": "LOCAL_DATABASE_READ_ONLY",
        "source_scope": source, "zone_id": zone, "window_hours": window_hours,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "totals": totals, "security": security, "rows": rows,
        "max_events_scanned": MAX_RECENT, "more_rows_possible": len(events) >= MAX_RECENT,
    }
    if page == "integrity":
        observations = _observation_rows(session, after=after, zone=zone, source=source)
        result["series"] = _series(observations, events)
        result["sensor_options"] = sorted({x.sensor_instance_id for x in observations})
        result["last_observed_at"] = observations[0].observed_at.isoformat() if observations else None
    if page == "correlations":
        result["correlations"] = _correlate(events)
    if security is not None:
        reasons = Counter(code for e in events if e.component == "C4"
                          for code in e.payload.get("reason_codes", []) if isinstance(code, str))
        result["recent_reason_counts"] = [{"reason": k, "count": v} for k, v in reasons.most_common(20)]
    return result
