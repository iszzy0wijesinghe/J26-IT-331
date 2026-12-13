"""Validate the proposed fixture without contacting IoT devices or a DB.

Run from the repository root:
    python -m scripts.setup.validate_demo_topology
"""

from pathlib import Path

from shared.config.topology_registry import load_topology_fixture


def main() -> None:
    root = Path(__file__).resolve().parents[2]
    fixture = root / "configs" / "demo" / "two_arm_topology.json"
    topology = load_topology_fixture(fixture)
    print(f"VALID DEMO FIXTURE: {len(topology.zones)} configured zones")
    for zone in topology.zones:
        kinds = ", ".join(p.kind for p in zone.pipes)
        print(f"  {zone.zone_id} [{zone.build_status}]: {zone.hub.device_id}; {kinds}")
    print("NOTE: validated JSON structure ONLY, not physical hardware verification")


if __name__ == "__main__":
    main()
