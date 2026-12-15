"""Read-only Golden DB diagnostics for GeoNex C3."""

import json
from collections import Counter
from datetime import UTC, datetime

from sqlalchemy import MetaData, Table, func, inspect, select, text

from components.c3_forecasting.config import load_golden_schema
from components.c3_forecasting.golden_reader import GoldenDBReader
from database.session import create_database_engine
from shared.enums import SourceOrigin


def run_database_check() -> int:
    """Verify database connectivity and Golden evidence."""

    print("=" * 65)
    print("GEONEX C3 - GOLDEN DATABASE CHECK")
    print("=" * 65)

    config = load_golden_schema()

    engine = None

    try:
        engine = create_database_engine()

        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))

        print("[OK] Database connection successful")

        inspector = inspect(engine)

        table_exists = inspector.has_table(
            config.table_name,
            schema=config.database_schema,
        )

        if not table_exists:
            print("[ERROR] Golden evidence table does not exist")

            print(
                "Expected table:",
                config.table_name,
            )

            print("Check whether database migrations have been applied.")

            return 1

        print(
            "[OK] Golden evidence table:",
            config.table_name,
        )

        table = Table(
            config.table_name,
            MetaData(),
            schema=config.database_schema,
            autoload_with=engine,
        )

        columns = config.columns

        actual_columns = set(table.columns.keys())

        configured_columns = set(columns.values())

        missing_columns = configured_columns - actual_columns

        if missing_columns:
            print(
                "[ERROR] Missing configured columns:",
                sorted(missing_columns),
            )

            return 1

        print("[OK] All configured columns exist")

        print("\nDatabase column mapping:")

        for logical, physical in columns.items():
            print(f"  {logical:25} -> {physical}")

        component_column = table.c[columns["component"]]

        event_column = table.c[columns["event_type"]]

        origin_column = table.c[columns["source_origin"]]

        zone_column = table.c[columns["zone_id"]]

        stored_column = table.c[columns["stored_at"]]

        golden_filters = (
            component_column == config.filters.component,
            event_column == config.filters.event_type,
        )

        now = datetime.now(UTC)

        with engine.connect() as connection:
            component_rows = connection.execute(
                select(
                    component_column,
                    func.count(),
                ).group_by(component_column)
            ).all()

            golden_count = connection.execute(
                select(func.count()).select_from(table).where(*golden_filters)
            ).scalar_one()

            origin_rows = connection.execute(
                select(
                    origin_column,
                    func.count(),
                )
                .where(*golden_filters)
                .group_by(origin_column)
            ).all()

            zone_rows = connection.execute(
                select(
                    zone_column,
                    func.count(),
                )
                .where(*golden_filters)
                .group_by(zone_column)
            ).all()

            future_count = connection.execute(
                select(func.count())
                .select_from(table)
                .where(
                    *golden_filters,
                    stored_column > now,
                )
            ).scalar_one()

        print("\nComponent evidence counts:")

        if not component_rows:
            print("  No component evidence available")

        for component, count in component_rows:
            print(f"  {component}: {count}")

        print(
            "\nTotal Golden observations:",
            golden_count,
        )

        print(
            "Future-dated persistence records:",
            future_count,
        )

        print("\nGolden observations by source:")

        for origin, count in origin_rows:
            print(f"  {origin}: {count}")

        print("\nGolden observations by zone:")

        for zone, count in zone_rows:
            print(f"  {zone}: {count}")

        if golden_count == 0:
            print("\n[INFO] Database structure is ready, but no Golden observations exist yet.")

            print("[INFO] Waiting for upstream Golden evidence publishers.")

            return 0

        reader = GoldenDBReader(
            engine=engine,
            config=config,
        )

        total_eligible = 0
        total_degraded = 0
        total_rejected = 0

        print("\nC3 observation validation:")

        for origin in SourceOrigin:
            result = reader.read(
                as_of=now,
                source_origins=[origin],
            )

            eligible_count = len(result.eligible_records)

            degraded_count = len(result.degraded_records)

            rejected_count = len(result.rejected_records)

            total_eligible += eligible_count
            total_degraded += degraded_count
            total_rejected += rejected_count

            print(f"\n  Source: {origin.value}")
            print(f"    Eligible: {eligible_count}")
            print(f"    Degraded: {degraded_count}")
            print(f"    Rejected: {rejected_count}")

            sensors = Counter(
                (
                    record.observation.zone_id,
                    record.observation.sensor_instance_id,
                )
                for record in result.records
            )

            print("    Sensor instances:")

            for (zone, sensor), count in sorted(sensors.items()):
                print(f"      {zone} / {sensor}: {count} records")

            if result.eligible_records:
                latest = result.eligible_records[-1]

                observation = latest.observation

                summary = {
                    "zone_id": observation.zone_id,
                    "sensor_instance_id": observation.sensor_instance_id,
                    "observed_at": observation.observed_at.isoformat(),
                    "available_at": observation.available_at.isoformat(),
                    "stored_at": latest.stored_at.isoformat(),
                    "value": observation.value,
                    "unit": observation.unit,
                    "trust_label": observation.trust_label.value,
                    "credibility_label": observation.credibility_label.value,
                    "recovery_provenance": observation.recovery_provenance.value,
                }

                print("    Latest eligible observation:")

                print(
                    json.dumps(
                        summary,
                        indent=4,
                    )
                )

            if rejected_count:
                print("    Rejection examples:")

                for rejected in result.rejected_records[:5]:
                    print(f"      {rejected.event_id}: {rejected.reason}")

        print("\n" + "=" * 65)
        print("C3 DATABASE CHECK SUMMARY")
        print("=" * 65)

        print("Stored Golden events:", golden_count)
        print("Eligible records:", total_eligible)
        print("Degraded records:", total_degraded)
        print("Rejected records:", total_rejected)

        if total_rejected:
            print("[WARNING] Some Golden records failed validation.")

            return 1

        if total_eligible == 0:
            print("[INFO] No eligible historical measurements currently available.")

        else:
            print("[OK] C3 can retrieve eligible Golden observations.")

        return 0

    except Exception as error:
        print(
            "[ERROR]",
            type(error).__name__,
            str(error),
        )

        return 1

    finally:
        if engine is not None:
            engine.dispose()


if __name__ == "__main__":
    raise SystemExit(run_database_check())
