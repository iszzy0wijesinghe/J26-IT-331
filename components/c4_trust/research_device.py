"""Temporary cryptographic identities for local C4 research."""

import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass

from cryptography import x509

from components.c4_trust.certificate_authority import CertificateAuthority
from components.c4_trust.packet_signer import DeviceSimulator
from components.c4_trust.postgres_registry_admin import (
    PostgresDeviceRegistryAdmin,
)
from components.c4_trust.registry import certificate_fingerprint
from components.c4_trust.research_session import SessionFactory


@dataclass(frozen=True)
class ResearchDevice:
    device_id: str
    zone_id: str
    ca_certificate: x509.Certificate
    simulator: DeviceSimulator


@contextmanager
def registered_research_device(
    session_factory: SessionFactory,
    *,
    zone_id: str = "Z01",
) -> Iterator[ResearchDevice]:

    device_id = f"SIM-C4-LOCAL-{uuid.uuid4().hex[:12]}"

    ca = CertificateAuthority.generate()
    ca.authorize_device(device_id)

    key = CertificateAuthority.generate_device_key()

    csr = CertificateAuthority.create_csr(
        key, device_id
    )

    certificate = ca.issue_device_certificate(
        csr, device_id
    ).certificate

    simulator = DeviceSimulator(
        device_id,
        zone_id,
        key,
        certificate,
    )

    with session_factory() as session:
        with session.begin():
            registry = PostgresDeviceRegistryAdmin(session)

            registry.register_device(
                device_id, zone_id
            )

            registry.register_certificate(
                device_id, certificate
            )

    device = ResearchDevice(
        device_id=device_id,
        zone_id=zone_id,
        ca_certificate=ca.certificate,
        simulator=simulator,
    )

    try:
        yield device
    finally:
        with session_factory() as session:
            with session.begin():
                registry = PostgresDeviceRegistryAdmin(session)

                registry.revoke_certificate(
                    device_id,
                    fingerprint_sha256=certificate_fingerprint(
                        certificate
                    ),
                    reason="Local research session ended",
                )

                registry.disable_device(device_id)
