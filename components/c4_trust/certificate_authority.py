"""Development Certificate Authority for GeoNex C4 device identity.

Part 1 scope: CA key generation, self-signed root certificate generation,
device key generation, CSR creation, CSR verification and authorized device
certificate issuance.

Security mechanism: ECDSA with SHA-256 over NIST P-256 (secp256r1),
X.509 v3 certificates. HMAC is intentionally not used for telemetry
authentication.

Private keys must never be written inside Git-tracked directories.
Use ``write_private_key_pem`` which enforces that boundary, or provision
keys through an approved secrets mechanism.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path

from cryptography import x509
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

SIGNATURE_HASH = hashes.SHA256()
SIGNATURE_ALGORITHM = ec.ECDSA(hashes.SHA256())
CURVE = ec.SECP256R1()
DEFAULT_CA_VALIDITY_DAYS = 3650
DEFAULT_DEVICE_VALIDITY_DAYS = 365
_CLOCK_SKEW = timedelta(minutes=5)

_REPO_ROOT = Path(__file__).resolve().parents[2]


class CertificateAuthorityError(Exception):
    """Base class for C4 certificate authority failures."""


class CsrVerificationError(CertificateAuthorityError):
    """Raised when a CSR fails cryptographic or policy verification."""


class UnauthorizedDeviceError(CertificateAuthorityError):
    """Raised when a device is not authorized to receive a certificate."""


class PrivateKeyPathError(CertificateAuthorityError):
    """Raised when a private key would be written inside the Git repo."""


@dataclass
class CsrInfo:
    """Verified CSR metadata safe to log or expose."""

    common_name: str
    device_id: str
    public_key_algorithm: str


@dataclass
class IssuedDeviceCertificate:
    """Result of authorized device certificate issuance."""

    device_id: str
    serial_number: int
    certificate: x509.Certificate


@dataclass
class CertificateAuthority:
    """Development root CA holding the CA key and device allowlist.

    This is a development/provisioning component. It is intentionally
    separate from gateway verification code so CA private key material is
    never loaded by the packet-validation path.
    """

    common_name: str
    certificate: x509.Certificate
    private_key: ec.EllipticCurvePrivateKey
    authorized_device_ids: set[str] = field(default_factory=set)
    validity_days: int = DEFAULT_CA_VALIDITY_DAYS

    # -- CA generation -------------------------------------------------

    @classmethod
    def generate(
        cls,
        common_name: str = "GeoNex Development Root CA",
        validity_days: int = DEFAULT_CA_VALIDITY_DAYS,
        path_length: int | None = 0,
    ) -> CertificateAuthority:
        """Generate a P-256 CA key and a self-signed X.509 v3 root certificate."""
        key = ec.generate_private_key(CURVE)
        now = datetime.now(UTC)

        subject = x509.Name(
            [
                x509.NameAttribute(NameOID.COUNTRY_NAME, "MY"),
                x509.NameAttribute(NameOID.ORGANIZATION_NAME, "GeoNex"),
                x509.NameAttribute(NameOID.COMMON_NAME, common_name),
            ]
        )

        builder = (
            x509.CertificateBuilder()
            .subject_name(subject)
            .issuer_name(subject)
            .public_key(key.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _CLOCK_SKEW)
            .not_valid_after(now + timedelta(days=validity_days))
            .add_extension(
                x509.BasicConstraints(ca=True, path_length=path_length),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=True,
                    crl_sign=True,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(key.public_key()),
                critical=False,
            )
        )

        certificate = builder.sign(key, SIGNATURE_HASH)
        return cls(
            common_name=common_name,
            certificate=certificate,
            private_key=key,
            validity_days=validity_days,
        )

    # -- Device keys and CSRs ------------------------------------------

    @staticmethod
    def generate_device_key() -> ec.EllipticCurvePrivateKey:
        """Generate a P-256 device key pair."""
        return ec.generate_private_key(CURVE)

    @staticmethod
    def create_csr(
        device_key: ec.EllipticCurvePrivateKey,
        device_id: str,
        common_name: str | None = None,
    ) -> x509.CertificateSigningRequest:
        """Create a CSR binding ``device_id`` to the device public key.

        The device_id is encoded as the CN and as a SAN URI so the issuing
        CA can bind authorization to the CSR contents.
        """
        if not isinstance(device_key, ec.EllipticCurvePrivateKey):
            raise CsrVerificationError("Device key must be an EC private key")
        if device_key.curve.name != CURVE.name:
            raise CsrVerificationError("Device key must use NIST P-256 (secp256r1)")
        if not device_id:
            raise CsrVerificationError("device_id must not be empty")

        cn = common_name or device_id
        subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])

        csr = (
            x509.CertificateSigningRequestBuilder()
            .subject_name(subject)
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.UniformResourceIdentifier(f"geonex:device:{device_id}")]
                ),
                critical=False,
            )
            .sign(device_key, SIGNATURE_HASH)
        )
        return csr

    # -- CSR verification ------------------------------------------------

    @staticmethod
    def verify_csr(csr: x509.CertificateSigningRequest) -> CsrInfo:
        """Cryptographically verify a CSR and extract safe metadata.

        Raises CsrVerificationError on invalid signature, unsupported key
        algorithm/curve, or malformed CSR contents.
        """
        public_key = csr.public_key()
        if not isinstance(public_key, ec.EllipticCurvePublicKey):
            raise CsrVerificationError("CSR public key must be ECDSA")
        if public_key.curve.name != CURVE.name:
            raise CsrVerificationError("CSR public key must use NIST P-256")
        if csr.signature_hash_algorithm is None or csr.signature_hash_algorithm.name != "sha256":
            raise CsrVerificationError("CSR must be signed with ECDSA-SHA256")

        try:
            public_key.verify(
                csr.signature,
                csr.tbs_certrequest_bytes,
                SIGNATURE_ALGORITHM,
            )
        except InvalidSignature as exc:
            raise CsrVerificationError("CSR signature verification failed") from exc

        common_name = ""
        for attr in csr.subject.get_attributes_for_oid(NameOID.COMMON_NAME):
            common_name = attr.value
            break

        device_id = ""
        try:
            san = csr.extensions.get_extension_for_class(x509.SubjectAlternativeName)
            for name in san.value:
                if isinstance(name, x509.UniformResourceIdentifier) and name.value.startswith(
                    "geonex:device:"
                ):
                    device_id = name.value.removeprefix("geonex:device:")
                    break
        except x509.ExtensionNotFound:
            pass

        if not device_id:
            raise CsrVerificationError("CSR is missing geonex:device SAN URI")

        return CsrInfo(
            common_name=common_name,
            device_id=device_id,
            public_key_algorithm=f"ECDSA-{public_key.curve.name.upper()}",
        )

    # -- Authorized issuance ----------------------------------------------

    def authorize_device(self, device_id: str) -> None:
        """Add a device_id to the issuance allowlist."""
        if not device_id:
            raise CertificateAuthorityError("device_id must not be empty")
        self.authorized_device_ids.add(device_id)

    def issue_device_certificate(
        self,
        csr: x509.CertificateSigningRequest,
        device_id: str,
        validity_days: int = DEFAULT_DEVICE_VALIDITY_DAYS,
    ) -> IssuedDeviceCertificate:
        """Issue a device certificate for a verified, authorized CSR.

        The CSR must pass ``verify_csr``, the SAN-bound device_id must match
        the requested device_id, and the device must be on the allowlist.
        """
        info = self.verify_csr(csr)

        if info.device_id != device_id:
            raise CsrVerificationError(
                f"CSR device binding {info.device_id!r} does not match "
                f"requested device_id {device_id!r}"
            )

        if device_id not in self.authorized_device_ids:
            raise UnauthorizedDeviceError(
                f"Device {device_id!r} is not authorized for certificate issuance"
            )

        now = datetime.now(UTC)
        builder = (
            x509.CertificateBuilder()
            .subject_name(csr.subject)
            .issuer_name(self.certificate.subject)
            .public_key(csr.public_key())
            .serial_number(x509.random_serial_number())
            .not_valid_before(now - _CLOCK_SKEW)
            .not_valid_after(now + timedelta(days=validity_days))
            .add_extension(
                x509.BasicConstraints(ca=False, path_length=None),
                critical=True,
            )
            .add_extension(
                x509.KeyUsage(
                    digital_signature=True,
                    content_commitment=False,
                    key_encipherment=False,
                    data_encipherment=False,
                    key_agreement=False,
                    key_cert_sign=False,
                    crl_sign=False,
                    encipher_only=False,
                    decipher_only=False,
                ),
                critical=True,
            )
            .add_extension(
                x509.ExtendedKeyUsage([ExtendedKeyUsageOID.CLIENT_AUTH]),
                critical=False,
            )
            .add_extension(
                x509.SubjectAlternativeName(
                    [x509.UniformResourceIdentifier(f"geonex:device:{device_id}")]
                ),
                critical=False,
            )
            .add_extension(
                x509.SubjectKeyIdentifier.from_public_key(csr.public_key()),
                critical=False,
            )
            .add_extension(
                x509.AuthorityKeyIdentifier.from_issuer_subject_key_identifier(
                    self.certificate.extensions.get_extension_for_class(
                        x509.SubjectKeyIdentifier
                    ).value
                ),
                critical=False,
            )
        )

        certificate = builder.sign(self.private_key, SIGNATURE_HASH)
        return IssuedDeviceCertificate(
            device_id=device_id,
            serial_number=certificate.serial_number,
            certificate=certificate,
        )


# -- PEM serialization helpers -------------------------------------------


def private_key_to_pem(key: ec.EllipticCurvePrivateKey) -> bytes:
    return key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    )


def load_private_key_pem(data: bytes) -> ec.EllipticCurvePrivateKey:
    key = serialization.load_pem_private_key(data, password=None)
    if not isinstance(key, ec.EllipticCurvePrivateKey):
        raise CertificateAuthorityError("PEM does not contain an EC private key")
    return key


def certificate_to_pem(certificate: x509.Certificate) -> bytes:
    return certificate.public_bytes(serialization.Encoding.PEM)


def load_certificate_pem(data: bytes) -> x509.Certificate:
    return x509.load_pem_x509_certificate(data)


def write_private_key_pem(path: str | Path, key: ec.EllipticCurvePrivateKey) -> Path:
    """Write a private key PEM, refusing paths inside the Git repository.

    Private keys must live outside Git-tracked directories (e.g. an OS
    key store, HSM export handled by ops, or an untracked secrets dir).
    """
    target = Path(path).resolve()
    if target == _REPO_ROOT or _REPO_ROOT in target.parents:
        raise PrivateKeyPathError(
            f"Refusing to write private key inside repository: {target}"
        )
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(private_key_to_pem(key))
    return target
