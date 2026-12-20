# C4 Database Migration Proposal — for Core review

Status: **PROPOSAL — no migrations or shared schemas modified.**
Owner of execution: Core (`database/`). Component side defines the
storage contract that `components/c4_trust/registry.py`,
`certificate_validator.py` and `replay_guard.py` would consume through
a persistence adapter (component-owned, to be written after approval).

Conventions followed: SQLAlchemy 2 `Mapped`/`mapped_column`, `database.base.Base`,
Alembic revisions under `database/migrations/versions/`, PostgreSQL 16 /
TimescaleDB, JSONB for structured payloads, `String(128)` identifiers,
`DateTime(timezone=True)`, `server_default=func.now()` audit columns,
append-only evidence stays in `component_evidence_events` (unchanged).

## 1. Goals

Replace the three in-memory stores with durable, restart-safe state:

| Current (dev-only) | Proposed table | Purpose |
| --- | --- | --- |
| `DeviceRegistry` devices + zone auth | `c4_devices` | device identity, enabled flag, authorized zone |
| `DeviceRegistry` certificate records | `c4_device_certificates` | cert lifecycle: ACTIVE/REVOKED/SUPERSEDED, fingerprint, serial, SAN device, validity window |
| `ReplayGuard` packet-id index + session sequences | `c4_replay_packets`, `c4_replay_sessions` | authenticated replay protection surviving restarts |

Explicitly **not** stored: CA private key, device private keys, full
certificate PEM in packet path (fingerprint + serial + public-key
fingerprint only; PEM may be stored for validator convenience — Core
decision, marked optional below), signatures, secrets.

## 2. Schema

### 2.1 `c4_devices`

```sql
CREATE TABLE c4_devices (
    device_id          VARCHAR(128) PRIMARY KEY,
    zone_id            VARCHAR(128) NOT NULL,
    enabled            BOOLEAN      NOT NULL DEFAULT TRUE,
    registered_at      TIMESTAMPTZ  NOT NULL DEFAULT now(),
    disabled_at        TIMESTAMPTZ,
    metadata           JSONB        NOT NULL DEFAULT '{}'::jsonb,
    CONSTRAINT ck_c4_devices_zone CHECK (length(zone_id) BETWEEN 1 AND 128)
);
CREATE INDEX ix_c4_devices_zone ON c4_devices (zone_id);
```

Semantics: one authorized zone per device (matches
`registry.register_device(device_id, zone)`; silent zone reassignment
is a new row update requiring an explicit admin operation — see §5).
`enabled=false` ⇒ all packets REJECT (`DEVICE_DISABLED`).

### 2.2 `c4_device_certificates`

```sql
CREATE TABLE c4_device_certificates (
    certificate_id       VARCHAR(80)  PRIMARY KEY,   -- 'sha256:' + 64 hex
    device_id            VARCHAR(128) NOT NULL
                           REFERENCES c4_devices(device_id),
    serial_number        BIGINT       NOT NULL,
    fingerprint_sha256   CHAR(64)     NOT NULL UNIQUE,
    subject_device_id    VARCHAR(128) NOT NULL,       -- SAN geonex:device:<id>
    status               VARCHAR(16)  NOT NULL
                           CHECK (status IN ('ACTIVE','REVOKED','SUPERSEDED')),
    not_before           TIMESTAMPTZ  NOT NULL,
    not_after            TIMESTAMPTZ  NOT NULL,
    public_key_sha256    CHAR(64)     NOT NULL,       -- SPKI fingerprint
    certificate_pem      TEXT,                        -- optional; Core decision
    issued_at            TIMESTAMPTZ  NOT NULL DEFAULT now(),
    revoked_at           TIMESTAMPTZ,
    superseded_at        TIMESTAMPTZ,
    revocation_reason    VARCHAR(256),
    CONSTRAINT ck_c4_certs_validity CHECK (not_after > not_before)
);
CREATE INDEX ix_c4_certs_device_status
    ON c4_device_certificates (device_id, status);
CREATE UNIQUE INDEX ux_c4_certs_one_active
    ON c4_device_certificates (device_id) WHERE status = 'ACTIVE';
```

Semantics mapped from `registry.py`:

- `certificate_id` = `sha256:<fingerprint>` — exactly the packet's
  `certificate_id` claim; lookup is a PK hit.
- Partial unique index enforces **at most one ACTIVE cert per device** —
  prevents ambiguous certificate substitution at the DB level.
- `subject_device_id` must equal `device_id` (enforced in the adapter;
  DB keeps them separate columns for audit clarity).
- Renewal = INSERT new ACTIVE row + UPDATE old row to SUPERSEDED in one
  transaction (adapter logic, §5).
- Revocation = UPDATE status → REVOKED + `revoked_at`/`reason`.
- `certificate_pem` nullable: if Core prefers not storing PEMs, the
  validator path needs PEMs from a secure store; recommend storing PEM
  (public material only, no private key) for simplicity — **Core decision**.

### 2.3 `c4_replay_packets` — packet-id index

```sql
CREATE TABLE c4_replay_packets (
    device_id        VARCHAR(128) NOT NULL,
    packet_id        VARCHAR(256) NOT NULL,
    payload_sha256   CHAR(64)     NOT NULL,
    sequence_no      BIGINT,
    boot_id          VARCHAR(128),
    first_seen_at    TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, packet_id)
);
CREATE INDEX ix_c4_replay_packets_seen ON c4_replay_packets (first_seen_at);
```

Semantics: first accepted packet records `(device_id, packet_id) →
payload_sha256`. Re-evaluation:

- same `payload_sha256` → idempotent duplicate (pass, flagged);
- different `payload_sha256` → `REPLAY_PACKET_ID_CONFLICT` (reject);
- absent → proceed to session-sequence check, then insert.

Retention: rows older than the freshness horizon (e.g., > 24 h or a
policy multiple of `max_age_seconds`) may be pruned by a Core-owned job;
pruning is safe because freshness already rejects stale packets.

### 2.4 `c4_replay_sessions` — per-session sequence high-water mark

```sql
CREATE TABLE c4_replay_sessions (
    device_id        VARCHAR(128) NOT NULL,
    boot_id          VARCHAR(128) NOT NULL,
    last_sequence_no BIGINT       NOT NULL,
    last_packet_id   VARCHAR(256),
    updated_at       TIMESTAMPTZ  NOT NULL DEFAULT now(),
    PRIMARY KEY (device_id, boot_id)
);
```

Semantics: `sequence_no` must be `> last_sequence_no` for the same
`(device_id, boot_id)`. New `boot_id` = new row = legitimate session
reset (`SESSION_RESET`). `last_sequence_no` only advances **after** all
five checks pass (same ordering guarantee as the in-memory guard).

## 3. Relationships

```
c4_devices 1───* c4_device_certificates   (device_id FK)
c4_devices 1───* c4_replay_packets        (logical; no FK to keep replay
                                            independent of registry edits)
c4_devices 1───* c4_replay_sessions       (logical)
component_evidence_events                 (unchanged; references device_id,
                                            packet_id as strings — no FK,
                                            consistent with existing design)
telemetry_packets / sensor_observations   (unchanged)
```

No FK from replay tables to `c4_devices`: replay state must survive
device deletion/disable transitions for audit; lookups join logically.
(FK optional — Core decision; recommend none for replay tables.)

## 4. Indexes / constraints summary

| Table | Keys & indexes |
| --- | --- |
| c4_devices | PK device_id; ix zone_id; CHECK zone length |
| c4_device_certificates | PK certificate_id; UNIQUE fingerprint_sha256; partial UNIQUE (device_id) WHERE ACTIVE; ix (device_id,status); CHECK validity ordering; CHECK status enum |
| c4_replay_packets | PK (device_id, packet_id); ix first_seen_at |
| c4_replay_sessions | PK (device_id, boot_id) |

## 5. Atomic operations (adapter contract)

All multi-statement transitions run in the caller's transaction:

```sql
-- Certificate renewal (atomic):
BEGIN;
  UPDATE c4_device_certificates SET status='SUPERSEDED', superseded_at=now()
   WHERE device_id=:d AND status='ACTIVE';
  INSERT INTO c4_device_certificates (..., status='ACTIVE') VALUES (...);
COMMIT;
-- Partial unique index makes a second ACTIVE impossible → fail closed.

-- Revocation:
UPDATE c4_device_certificates
   SET status='REVOKED', revoked_at=now(), revocation_reason=:r
 WHERE certificate_id=:cid AND status='ACTIVE';
-- 0 rows updated → already revoked/superseded → return current state.

-- Replay accept (atomic, per packet):
BEGIN;
  SELECT payload_sha256 FROM c4_replay_packets
   WHERE device_id=:d AND packet_id=:p;           -- idempotency check
  INSERT INTO c4_replay_packets (...) VALUES (...)
    ON CONFLICT (device_id, packet_id) DO NOTHING; -- race-safe
  INSERT INTO c4_replay_sessions (device_id, boot_id, last_sequence_no, ...)
    VALUES (:d, :b, :seq, :pid)
    ON CONFLICT (device_id, boot_id)
    DO UPDATE SET last_sequence_no = EXCLUDED.last_sequence_no,
                  last_packet_id    = EXCLUDED.last_packet_id,
                  updated_at        = now()
    WHERE EXCLUDED.last_sequence_no > c4_replay_sessions.last_sequence_no;
  -- verify rowcount/RETURNING to confirm acceptance
COMMIT;
```

Concurrency: two simultaneous packets for the same session serialize on
the `c4_replay_sessions` row lock (PK conflict → `SELECT ... FOR UPDATE`
inside the adapter if stricter ordering is required — implementation
detail for the adapter, flagged for Core review). The packet-id insert is
idempotent under `ON CONFLICT DO NOTHING`; conflicting content is detected
by comparing stored vs presented `payload_sha256` **before** insert.

Ordering invariant (preserved from `ReplayGuard`): replay/session state
updates happen only after identity+authentication+integrity+freshness
pass, inside the same transaction as the evidence write.

## 6. Migration & rollback strategy

- One Alembic revision, e.g. `c4_trust_persistence`, `down_revision`
  = current head (`79d2e4f0c136`), creating the four tables + indexes.
- `downgrade()` drops indexes then tables in reverse dependency order —
  fully reversible; no data migration needed (new tables only).
- No changes to existing tables → zero risk to current telemetry/evidence
  paths; C4 continues working in-memory until the adapter is enabled.
- Rollout: migrate → deploy adapter behind a config flag
  (`C4_REGISTRY_BACKEND=memory|postgres`) → verify → default postgres.
  Flag allows instant fallback to dev behavior.
- Seeds: none required; devices/certs are provisioned through
  `certificate_authority` + registry adapter admin functions (Core decides
  whether provisioning is an admin API or CLI script).

## 7. Open questions for Core

1. Store `certificate_pem` or fingerprint-only + external cert store?
2. FK from `c4_device_certificates.device_id` → `c4_devices` (proposed
   yes) and whether devices can exist without certs (proposed yes —
   registered-but-unprovisioned state).
3. Replay retention window / pruning job ownership.
4. Whether zone reassignment is an admin API operation or a new
   `c4_device_zone_history` audit table (proposed: audit via evidence
   events; history table optional phase 2).
5. Table prefix `c4_` vs Core naming preference.
