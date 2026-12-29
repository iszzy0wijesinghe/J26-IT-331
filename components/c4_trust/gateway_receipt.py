"""Authenticated gateway receipt protocol for C4 telemetry (GNXRCPT1).

Wire format
-----------
A gateway receipt is a single binary document::

    magic            ASCII "GNXRCPT1" (8 bytes)
    receipt_version  u16-length-prefixed UTF-8 string ("gnxrcpt/1")
    receipt_type     u16-length-prefixed UTF-8 string
                     ("telemetry_disposition")
    issuer_id        u16-length-prefixed UTF-8 string
    key_id           u16-length-prefixed UTF-8 string
    device_id        u16-length-prefixed UTF-8 string
    packet_id        u16-length-prefixed UTF-8 string
    receipt_id       u16-length-prefixed UTF-8 string (unique per decision)
    wire_sha256      32 raw bytes — SHA-256 of the exact transmitted
                     envelope bytes the receipt disposes
    disposition      u8 — 1=ACCEPT, 2=QUARANTINE, 3=REJECT
    issued_at_ms     i64 big-endian, Unix epoch milliseconds UTC
    signature        64 raw bytes — ECDSA P-256 over SHA-256, raw
                     r||s big-endian (IEEE P1363 style, no DER)

All integers are big-endian. Strings are u16-length-prefixed UTF-8,
max 256 bytes each. The signature covers every byte before the 64-byte
signature field (including the magic). There is no length prefix on the
signature: it is always the final 64 bytes.

Security semantics
------------------
- A receipt is an *authoritative security processing decision* relay:
  it asserts that the exact packet bytes (``wire_sha256``) for
  ``device_id``/``packet_id`` reached a durable terminal disposition.
  It is NOT a transport/radio acknowledgement and NOT a trust upgrade:
  a QUARANTINE or REJECT receipt still completes the firmware outbox
  attempt because the packet was durably processed — the disposition
  field tells the device what the decision was.
- ``receipt_id`` is unique per issued decision (the backend uses the
  inbox ``staging_id``) for audit and replay diagnostics. It is covered
  by the signature but is not a freshness credential.
- Attempt-level correlation is enforced on the device: the firmware
  receipt authenticator binds the receipt to the in-flight outbox
  attempt by hashing the exact transmitted bytes and comparing
  ``wire_sha256``, then adopts that attempt's local delivery token.
  Retransmissions of one packet are byte-identical, so one durable
  decision legitimately completes whichever attempt is pending.
- Receipt verification keys are gateway/backend signing keys,
  provisioned independently of device telemetry keys. Devices only
  need the gateway *public* key (verify-only).

Trusted-key configuration and lifecycle are Step 22 scope; this module
accepts an explicit mapping of ``key_id`` -> public key so callers can
supply any trust store.
"""

from __future__ import annotations

import hashlib
import struct
from dataclasses import dataclass
from typing import Any, Protocol

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.asymmetric.ec import (
    EllipticCurvePrivateKey,
    EllipticCurvePublicKey,
)

RECEIPT_MAGIC = b"GNXRCPT1"
RECEIPT_VERSION = "gnxrcpt/1"
RECEIPT_TYPE_TELEMETRY_DISPOSITION = "telemetry_disposition"

DISPOSITION_ACCEPT = 1
DISPOSITION_QUARANTINE = 2
DISPOSITION_REJECT = 3

_DISPOSITION_TO_CODE = {
    "ACCEPT": DISPOSITION_ACCEPT,
    "QUARANTINE": DISPOSITION_QUARANTINE,
    "REJECT": DISPOSITION_REJECT,
}
_CODE_TO_DISPOSITION = {v: k for k, v in _DISPOSITION_TO_CODE.items()}

MAX_RECEIPT_STRING_BYTES = 256
RECEIPT_SIGNATURE_BYTES = 64
MAX_RECEIPT_BYTES = (
    len(RECEIPT_MAGIC)
    + 7 * (2 + MAX_RECEIPT_STRING_BYTES)  # seven u16 strings
    + 32  # wire_sha256
    + 1  # disposition
    + 8  # issued_at_ms
    + RECEIPT_SIGNATURE_BYTES
)


class ReceiptError(Exception):
    """Base class for receipt encode/decode/verify failures."""


class ReceiptFormatError(ReceiptError):
    """Malformed or non-conforming receipt bytes."""


class ReceiptVerificationError(ReceiptError):
    """Receipt failed cryptographic or trust verification."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class ReceiptFields:
    """Parsed, still-unverified receipt contents."""

    receipt_version: str
    receipt_type: str
    issuer_id: str
    key_id: str
    device_id: str
    packet_id: str
    receipt_id: str
    wire_sha256: bytes
    disposition_code: int
    issued_at_ms: int

    @property
    def disposition(self) -> str:
        return _CODE_TO_DISPOSITION[self.disposition_code]


@dataclass(frozen=True)
class _ParsedReceipt(ReceiptFields):
    signed_region: bytes
    signature_raw: bytes


def _pack_string(value: str) -> bytes:
    data = value.encode("utf-8")
    if len(data) > MAX_RECEIPT_STRING_BYTES:
        raise ReceiptFormatError("Receipt string exceeds 256 bytes")
    return struct.pack(">H", len(data)) + data


def _check_string(value: str, name: str) -> None:
    if not isinstance(value, str) or not value:
        raise ReceiptFormatError(f"{name} must be a non-empty string")
    data = value.encode("utf-8")
    if (
        value != value.strip()
        or len(data) > MAX_RECEIPT_STRING_BYTES
        or any(not 0x21 <= b <= 0x7E for b in data)
    ):
        raise ReceiptFormatError(f"{name} is invalid")


def encode_receipt_fields(
    *,
    issuer_id: str,
    key_id: str,
    device_id: str,
    packet_id: str,
    receipt_id: str,
    wire_sha256: bytes,
    disposition: str,
    issued_at_ms: int,
) -> bytes:
    """Encode the signed region of a receipt (everything before the signature)."""
    for name, value in (
        ("issuer_id", issuer_id),
        ("key_id", key_id),
        ("device_id", device_id),
        ("packet_id", packet_id),
        ("receipt_id", receipt_id),
    ):
        _check_string(value, name)
    if disposition not in _DISPOSITION_TO_CODE:
        raise ReceiptFormatError(f"Unknown disposition: {disposition!r}")
    if not isinstance(wire_sha256, (bytes, bytearray)) or len(wire_sha256) != 32:
        raise ReceiptFormatError("wire_sha256 must be 32 bytes")
    if isinstance(issued_at_ms, bool) or not isinstance(issued_at_ms, int):
        raise ReceiptFormatError("issued_at_ms must be an integer")

    out = bytearray(RECEIPT_MAGIC)
    for value in (
        RECEIPT_VERSION,
        RECEIPT_TYPE_TELEMETRY_DISPOSITION,
        issuer_id,
        key_id,
        device_id,
        packet_id,
        receipt_id,
    ):
        out += _pack_string(value)
    out += bytes(wire_sha256)
    out += struct.pack(">Bq", _DISPOSITION_TO_CODE[disposition], issued_at_ms)
    return bytes(out)


def _take(data: bytes, offset: int, count: int) -> tuple[bytes, int]:
    if offset + count > len(data):
        raise ReceiptFormatError("Truncated receipt")
    return data[offset : offset + count], offset + count


def _take_string(data: bytes, offset: int) -> tuple[str, int]:
    raw, offset = _take(data, offset, 2)
    length = struct.unpack(">H", raw)[0]
    if length > MAX_RECEIPT_STRING_BYTES:
        raise ReceiptFormatError("Receipt string length exceeds limit")
    raw, offset = _take(data, offset, length)
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError:
        raise ReceiptFormatError("Receipt string is not valid UTF-8") from None
    # Match the firmware parser: protocol tokens are printable ASCII
    # without spaces, never free text.
    if any(not 0x21 <= b <= 0x7E for b in raw):
        raise ReceiptFormatError("Receipt string has invalid characters")
    return value, offset


def parse_receipt(data: bytes) -> _ParsedReceipt:
    """Strictly parse receipt bytes. Signature is NOT yet verified."""
    if not isinstance(data, (bytes, bytearray)):
        raise ReceiptFormatError("Receipt must be bytes")
    data = bytes(data)
    if len(data) < len(RECEIPT_MAGIC) + RECEIPT_SIGNATURE_BYTES + 16:
        raise ReceiptFormatError("Receipt too short")
    if len(data) > MAX_RECEIPT_BYTES:
        raise ReceiptFormatError("Receipt too large")

    offset = 0
    magic, offset = _take(data, offset, len(RECEIPT_MAGIC))
    if magic != RECEIPT_MAGIC:
        raise ReceiptFormatError("Bad receipt magic")

    strings = []
    for _ in range(7):
        value, offset = _take_string(data, offset)
        strings.append(value)
    (
        receipt_version,
        receipt_type,
        issuer_id,
        key_id,
        device_id,
        packet_id,
        receipt_id,
    ) = strings

    wire_sha256, offset = _take(data, offset, 32)
    tail, offset = _take(data, offset, 9)
    disposition_code, issued_at_ms = struct.unpack(">Bq", tail)
    if disposition_code not in _CODE_TO_DISPOSITION:
        raise ReceiptFormatError("Unknown disposition code")

    signature_raw, offset = _take(data, offset, RECEIPT_SIGNATURE_BYTES)
    if offset != len(data):
        raise ReceiptFormatError("Trailing bytes after signature")

    return _ParsedReceipt(
        receipt_version=receipt_version,
        receipt_type=receipt_type,
        issuer_id=issuer_id,
        key_id=key_id,
        device_id=device_id,
        packet_id=packet_id,
        receipt_id=receipt_id,
        wire_sha256=wire_sha256,
        disposition_code=disposition_code,
        issued_at_ms=issued_at_ms,
        signed_region=data[: len(data) - RECEIPT_SIGNATURE_BYTES],
        signature_raw=signature_raw,
    )


def _der_to_raw(signature_der: bytes) -> bytes:
    r, s = utils.decode_dss_signature(signature_der)
    return r.to_bytes(32, "big") + s.to_bytes(32, "big")


def _raw_to_der(signature_raw: bytes) -> bytes:
    r = int.from_bytes(signature_raw[:32], "big")
    s = int.from_bytes(signature_raw[32:], "big")
    return utils.encode_dss_signature(r, s)


def public_key_fingerprint(public_key: EllipticCurvePublicKey) -> str:
    """``sha256:<hex>`` fingerprint of the SubjectPublicKeyInfo DER."""
    der = public_key.public_bytes(
        serialization.Encoding.DER,
        serialization.PublicFormat.SubjectPublicKeyInfo,
    )
    return "sha256:" + hashlib.sha256(der).hexdigest()


def public_key_raw_uncompressed(public_key: EllipticCurvePublicKey) -> bytes:
    """65-byte uncompressed SEC1 point (0x04 || X || Y) for firmware import."""
    numbers = public_key.public_numbers()
    return (
        b"\x04"
        + numbers.x.to_bytes(32, "big")
        + numbers.y.to_bytes(32, "big")
    )


class GatewayReceiptIssuer:
    """Signs GNXRCPT1 receipts with a dedicated gateway/backend key.

    The signing key MUST be independent of every device telemetry key.
    ``key_id`` defaults to the public-key fingerprint so verifiers can
    select the right trusted key unambiguously.
    """

    def __init__(
        self,
        issuer_id: str,
        private_key: EllipticCurvePrivateKey,
        *,
        key_id: str | None = None,
    ) -> None:
        _check_string(issuer_id, "issuer_id")
        if not isinstance(private_key, EllipticCurvePrivateKey):
            raise ReceiptError("Receipt signing requires an EC private key")
        if private_key.curve.name != "secp256r1":
            raise ReceiptError("Receipt signing requires P-256")
        self.issuer_id = issuer_id
        self._private_key = private_key
        self.key_id = key_id or public_key_fingerprint(private_key.public_key())
        _check_string(self.key_id, "key_id")

    @classmethod
    def generate(cls, issuer_id: str = "c4-backend", *, key_id: str | None = None):
        """Generate a fresh development issuer keypair."""
        return cls(
            issuer_id,
            ec.generate_private_key(ec.SECP256R1()),
            key_id=key_id,
        )

    @classmethod
    def from_private_key_pem(
        cls, issuer_id: str, pem: bytes, *, key_id: str | None = None
    ) -> GatewayReceiptIssuer:
        key = serialization.load_pem_private_key(pem, password=None)
        if not isinstance(key, EllipticCurvePrivateKey):
            raise ReceiptError("Receipt key PEM is not an EC private key")
        return cls(issuer_id, key, key_id=key_id)

    @property
    def public_key(self) -> EllipticCurvePublicKey:
        return self._private_key.public_key()

    def public_key_raw(self) -> bytes:
        return public_key_raw_uncompressed(self.public_key)

    def issue(
        self,
        *,
        device_id: str,
        packet_id: str,
        receipt_id: str,
        wire_sha256: bytes,
        disposition: str,
        issued_at_ms: int,
    ) -> bytes:
        """Produce a complete signed receipt."""
        signed_region = encode_receipt_fields(
            issuer_id=self.issuer_id,
            key_id=self.key_id,
            device_id=device_id,
            packet_id=packet_id,
            receipt_id=receipt_id,
            wire_sha256=wire_sha256,
            disposition=disposition,
            issued_at_ms=issued_at_ms,
        )
        digest = hashlib.sha256(signed_region).digest()
        der = self._private_key.sign(
            digest, ec.ECDSA(utils.Prehashed(hashes.SHA256()))
        )
        return signed_region + _der_to_raw(der)


def verify_receipt(
    data: bytes,
    trusted_keys: dict[str, EllipticCurvePublicKey],
    *,
    expected_issuer_id: str | None = None,
) -> ReceiptFields:
    """Parse and cryptographically verify a receipt.

    ``trusted_keys`` maps ``key_id`` to the trusted gateway public key.
    Raises ``ReceiptFormatError`` for malformed input and
    ``ReceiptVerificationError`` for any trust/signature failure.
    Returns the verified fields on success.
    """
    parsed = parse_receipt(data)
    if parsed.receipt_version != RECEIPT_VERSION:
        raise ReceiptVerificationError("unsupported_receipt_version")
    if parsed.receipt_type != RECEIPT_TYPE_TELEMETRY_DISPOSITION:
        raise ReceiptVerificationError("unsupported_receipt_type")
    if expected_issuer_id is not None and parsed.issuer_id != expected_issuer_id:
        raise ReceiptVerificationError("unknown_issuer")

    public_key = trusted_keys.get(parsed.key_id)
    if public_key is None:
        raise ReceiptVerificationError("unknown_key_id")
    if not isinstance(public_key, EllipticCurvePublicKey):
        raise ReceiptVerificationError("invalid_trusted_key")

    digest = hashlib.sha256(parsed.signed_region).digest()
    try:
        public_key.verify(
            _raw_to_der(parsed.signature_raw),
            digest,
            ec.ECDSA(utils.Prehashed(hashes.SHA256())),
        )
    except InvalidSignature:
        raise ReceiptVerificationError("invalid_signature") from None
    except Exception:
        raise ReceiptVerificationError("signature_check_failed") from None

    return parsed


class IssuedReceipt:
    """A persisted receipt plus its lookup metadata."""

    def __init__(
        self,
        *,
        staging_id: str,
        packet_id: str,
        device_id: str,
        wire_sha256: bytes,
        disposition: str,
        receipt: bytes,
        issuer_id: str,
        key_id: str,
        issued_at_ms: int,
    ) -> None:
        self.staging_id = staging_id
        self.packet_id = packet_id
        self.device_id = device_id
        self.wire_sha256 = bytes(wire_sha256)
        self.disposition = disposition
        self.receipt = bytes(receipt)
        self.issuer_id = issuer_id
        self.key_id = key_id
        self.issued_at_ms = issued_at_ms


class ReceiptStore(Protocol):
    """Persistence for issued receipts, keyed by inbox staging_id."""

    def save(self, record: IssuedReceipt) -> None: ...

    def get(self, staging_id: str) -> IssuedReceipt | None: ...


class InMemoryReceiptStore:
    """Test/dev receipt store. NOT durable across restarts."""

    def __init__(self) -> None:
        self._records: dict[str, IssuedReceipt] = {}

    def save(self, record: IssuedReceipt) -> None:
        if record.staging_id in self._records:
            raise ReceiptError("Receipt already issued for staging_id")
        self._records[record.staging_id] = record

    def get(self, staging_id: str) -> IssuedReceipt | None:
        return self._records.get(staging_id)


def disposition_for_routing(routing_outcome: Any) -> str:
    """Map a ``C4RoutingOutcome`` to a receipt disposition string."""
    value = getattr(routing_outcome, "value", routing_outcome)
    if value in _DISPOSITION_TO_CODE:
        return str(value)
    raise ReceiptFormatError(f"No receipt disposition for {value!r}")


# ---------------------------------------------------------------------------
# Trusted receipt-key store (gateway trust lifecycle)
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class TrustedReceiptKey:
    """One trusted receipt-signing key with lifecycle metadata.

    ``issuer_id`` optionally pins the key to a single issuer. Validity
    bounds are Unix epoch milliseconds; ``None`` means unbounded.
    ``revoked`` keys are rejected regardless of signature validity.
    """

    key_id: str
    public_key: EllipticCurvePublicKey
    issuer_id: str | None = None
    not_before_ms: int | None = None
    not_after_ms: int | None = None
    revoked: bool = False


class ReceiptTrustStore:
    """Trusted gateway receipt verification keys.

    Supports rotation (multiple concurrently trusted keys), expiry
    windows, revocation and issuer pinning. This is the backend-side
    trust anchor; the matching device-side provisioning is documented
    in RECEIPT.md / KEY_LIFECYCLE.md.
    """

    def __init__(self) -> None:
        self._keys: dict[str, TrustedReceiptKey] = {}

    def add_key(
        self,
        key_id: str,
        public_key: EllipticCurvePublicKey,
        *,
        issuer_id: str | None = None,
        not_before_ms: int | None = None,
        not_after_ms: int | None = None,
    ) -> TrustedReceiptKey:
        if not key_id or not isinstance(public_key, EllipticCurvePublicKey):
            raise ReceiptError("Invalid trusted receipt key")
        if not_before_ms is not None and not_after_ms is not None:
            if not_before_ms >= not_after_ms:
                raise ReceiptError("Invalid key validity window")
        entry = TrustedReceiptKey(
            key_id=key_id,
            public_key=public_key,
            issuer_id=issuer_id,
            not_before_ms=not_before_ms,
            not_after_ms=not_after_ms,
        )
        self._keys[key_id] = entry
        return entry

    def add_issuer(self, issuer: GatewayReceiptIssuer, **kwargs) -> TrustedReceiptKey:
        """Trust the public key of a GatewayReceiptIssuer."""
        return self.add_key(
            issuer.key_id, issuer.public_key, issuer_id=issuer.issuer_id, **kwargs
        )

    def revoke(self, key_id: str) -> None:
        entry = self._keys.get(key_id)
        if entry is None:
            raise ReceiptError(f"Unknown receipt key_id: {key_id}")
        self._keys[key_id] = TrustedReceiptKey(
            key_id=entry.key_id,
            public_key=entry.public_key,
            issuer_id=entry.issuer_id,
            not_before_ms=entry.not_before_ms,
            not_after_ms=entry.not_after_ms,
            revoked=True,
        )

    def remove(self, key_id: str) -> None:
        """Retire a key entirely (post-rotation cleanup)."""
        if key_id not in self._keys:
            raise ReceiptError(f"Unknown receipt key_id: {key_id}")
        del self._keys[key_id]

    def get(self, key_id: str) -> TrustedReceiptKey | None:
        return self._keys.get(key_id)

    def active_key_ids(self, at_time_ms: int | None = None) -> list[str]:
        return [
            k.key_id
            for k in self._keys.values()
            if self._usable(k, at_time_ms)
        ]

    @staticmethod
    def _usable(entry: TrustedReceiptKey, at_time_ms: int | None) -> bool:
        if entry.revoked:
            return False
        if at_time_ms is None:
            return True
        if entry.not_before_ms is not None and at_time_ms < entry.not_before_ms:
            return False
        if entry.not_after_ms is not None and at_time_ms >= entry.not_after_ms:
            return False
        return True

    def verify(
        self,
        data: bytes,
        *,
        expected_issuer_id: str | None = None,
        at_time_ms: int | None = None,
    ) -> ReceiptFields:
        """Verify a receipt against the trusted key set.

        Raises ReceiptFormatError / ReceiptVerificationError with a
        machine-readable ``reason`` on any failure.
        """
        parsed = parse_receipt(data)
        if parsed.receipt_version != RECEIPT_VERSION:
            raise ReceiptVerificationError("unsupported_receipt_version")
        if parsed.receipt_type != RECEIPT_TYPE_TELEMETRY_DISPOSITION:
            raise ReceiptVerificationError("unsupported_receipt_type")
        if expected_issuer_id is not None and parsed.issuer_id != expected_issuer_id:
            raise ReceiptVerificationError("unknown_issuer")

        entry = self._keys.get(parsed.key_id)
        if entry is None:
            raise ReceiptVerificationError("unknown_key_id")
        if entry.revoked:
            raise ReceiptVerificationError("revoked_key")
        if entry.issuer_id is not None and parsed.issuer_id != entry.issuer_id:
            raise ReceiptVerificationError("issuer_key_mismatch")
        if not self._usable(entry, at_time_ms):
            raise ReceiptVerificationError("key_not_yet_valid" if (
                at_time_ms is not None
                and entry.not_before_ms is not None
                and at_time_ms < entry.not_before_ms
            ) else "key_expired")

        digest = hashlib.sha256(parsed.signed_region).digest()
        try:
            entry.public_key.verify(
                _raw_to_der(parsed.signature_raw),
                digest,
                ec.ECDSA(utils.Prehashed(hashes.SHA256())),
            )
        except InvalidSignature:
            raise ReceiptVerificationError("invalid_signature") from None
        except Exception:
            raise ReceiptVerificationError("signature_check_failed") from None
        return parsed
