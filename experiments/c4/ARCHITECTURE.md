# C4 Architecture

Component: **C4 — Fail-Closed Telemetry Trust and Behavioral Security**
Branch: `C4_V2` · Python 3.12 · `cryptography` (ECDSA P-256 / SHA-256, X.509 v3)

C4 decides whether received telemetry is trustworthy and eligible for
downstream GeoNex processing (C1 credibility, C2 silence diagnosis, C3
risk forecasting, Golden Timeline). It owns **security and trust only** —
not landslide risk and not sensor-measurement credibility.

## 1. Complete C4 architecture

```mermaid
flowchart LR
    subgraph Device["IoT device (simulated / ESP32)"]
        DK[Device key pair<br/>secure element or flash]
        CERT[X.509 device cert<br/>issued by GeoNex CA]
        SIGN[PacketSigner<br/>ECDSA-P256-SHA256 over GNXPKT1]
        DK --> SIGN
        CERT --> SIGN
    end

    subgraph Gateway["GeoNex gateway — components/c4_trust"]
        ENV[packet_envelope<br/>strict parse + canonical bytes]
        VAL[certificate_validator<br/>path + policy + registry]
        VER[signature_verifier<br/>ECDSA verify]
        FRESH[freshness<br/>device ts vs gateway UTC]
        REPLAY[replay_guard<br/>packet-id + session sequence]
        GATE[cryptographic_gate<br/>5 mandatory checks]
        FEAT[behavioral_features<br/>C4FS_BEHAVIORAL_V1]
        PRE[preprocessing<br/>impute + scale + encode]
        MODEL[behavior_model<br/>champion artifact]
        SVC[service.C4TrustService<br/>decision engine]
        EVID[evidence<br/>from_c4 + gate detail]

        ENV --> VAL --> VER --> GATE
        GATE --> FRESH --> REPLAY
        GATE --> FEAT --> PRE --> MODEL --> SVC
        SVC --> EVID
    end

    subgraph Provisioning["Dev provisioning (private keys stay here)"]
        CA[certificate_authority<br/>GeoNex root CA]
        REG[registry<br/>devices, zones, cert lifecycle]
    end

    Device -- signed c4pkt/1 envelope --> ENV
    CA -. issues .-> CERT
    REG -. public material only .-> VAL
    EVID -->|append_evidence in caller tx| DB[(component_evidence)]
    SVC -->|C4TrustAssessment| ROUTE{{ACCEPT / QUARANTINE / REJECT}}
```

Trust labels: `TRUSTED`, `SUSPICIOUS`, `UNTRUSTED`.
Routing: `ACCEPT`, `QUARANTINE`, `REJECT` (shared enums, frozen).

## 2. Certificate issuance workflow

```mermaid
sequenceDiagram
    participant OP as Provisioning operator
    participant CA as certificate_authority
    participant DEV as Device
    participant REG as registry

    OP->>CA: generate() — ECDSA P-256 root key + self-signed X.509 v3
    OP->>CA: authorize_device(device_id, zone)
    DEV->>CA: generate_device_key() (on device / HSM)
    DEV->>CA: create_csr(key, device_id) — proof of possession
    CA->>CA: verify_csr() — signature + SAN identity
    CA->>CA: issue_device_certificate() — SAN URI geonex:device:<id>,<br/>key usage, EKU, SKI/AKI, random serial
    CA-->>OP: certificate (public) — private key NEVER leaves device
    OP->>REG: register_device + register_certificate (fingerprint, status)
```

## 3. Device registration workflow

```mermaid
flowchart TD
    A[Device identity device_id] --> B{Registered?}
    B -- no --> X[UNKNOWN_DEVICE → REJECT]
    B -- yes --> C{Device enabled?}
    C -- no --> X2[DEVICE_DISABLED → REJECT]
    C -- yes --> D{Zone authorized for device?}
    D -- no --> X3[ZONE_NOT_AUTHORIZED → REJECT]
    D -- yes --> E[Certificate record ACTIVE?<br/>fingerprint match?<br/>SAN device match?]
    E -- no --> X4[CERTIFICATE_* → REJECT]
    E -- yes --> F[IDENTITY PASS]
```

## 4. ECDSA packet signing and verification

```mermaid
sequenceDiagram
    participant DEV as Device
    participant GW as Gateway (signature_verifier)
    participant REG as registry + validator

    DEV->>DEV: build signed_fields (all device-controlled fields)
    DEV->>DEV: encode GNXPKT1 canonical bytes (fixed order, BE ints,<br/>u16-prefixed UTF-8 strings, opt flags, f64 BE)
    DEV->>DEV: ECDSA-P256-SHA256 sign canonical bytes → DER → base64
    DEV->>GW: c4pkt/1 JSON envelope {signed_fields, signature,<br/>certificate_id, signature_algorithm, gateway?}
    GW->>GW: parse_envelope — strict JSON, dup-key reject,<br/>size limits, unknown-key reject
    GW->>REG: find_certificate(sha256 fingerprint)
    REG-->>GW: registered X.509 certificate
    GW->>GW: CertificateValidator.validate — trusted root path,<br/>validity, key usage, EKU, SAN, registry status, zone
    GW->>GW: cert.public_key().verify(sig, canonical_bytes, ECDSA-SHA256)
    GW-->>GW: SignatureVerificationResult (reason codes)
```

The signature covers **all** device-controlled fields (packet id, device
id, zone id, device timestamp, boot/session id, sequence, certificate
id, measurements, device health, protocol version, signature algorithm).
`signature` itself and receiver-side `gateway` metadata
(`received_at`, `rssi_dbm`, `snr_db`, `retry_count`, `gateway_id`) are
never signed and never trusted as device claims.

## 5. Five mandatory security checks

```mermaid
flowchart TD
    P[Raw packet bytes] --> S1
    S1{1. IDENTITY<br/>registered + active + zone auth<br/>+ cert fingerprint/SAN/status} -- fail --> R[REJECT]
    S1 -- pass --> S2{2. AUTHENTICATION<br/>ECDSA-P256-SHA256 over GNXPKT1}
    S2 -- fail --> R
    S2 -- pass --> S3{3. INTEGRITY<br/>all protected fields inside signed bytes<br/>(same ECDSA op)}
    S3 -- fail --> R
    S3 -- pass --> S4{4. FRESHNESS<br/>device ts vs trusted gateway UTC<br/>max_age / future skew / recovery ctx}
    S4 -- fail --> R
    S4 -- pass --> S5{5. REPLAY<br/>packet-id index + session sequence<br/>idempotent dup / conflict / reset}
    S5 -- fail --> R
    S5 -- pass --> OK[mandatory_security_pass = True<br/>eligible for behavioral layer]
```

Checks run in order; later checks are reported `SKIPPED` (not claimed)
when an earlier mandatory check fails. Any failure →
`mandatory_security_pass=False`, `UNTRUSTED`, `REJECT`.

## 6. Behavioral ML pipeline

```mermaid
flowchart LR
    GP[GateResult.signed_packet] --> EX[BehavioralFeatureExtractor<br/>per-device causal state]
    EX --> FV[feature vector<br/>C4FS_BEHAVIORAL_V1<br/>19 numeric + 1 categorical]
    FV --> PP[FeaturePreprocessor<br/>median impute + z-score + one-hot mode<br/>fit on TRAIN only]
    PP --> INF[champion model<br/>predict_proba_suspicious]
    INF --> TH{score >= threshold?}
    TH -- yes --> Q[SUSPICIOUS → QUARANTINE]
    TH -- no --> A[TRUSTED → ACCEPT]
    INF -. error/absent .-> D[MODEL_UNAVAILABLE → QUARANTINE]
```

Only packets that pass all five mandatory checks reach this layer.
Invalid packets never enter behavioral history or replay state.

## 7. Final trust decision

```mermaid
flowchart TD
    G[CryptographicGate.evaluate] --> M{mandatory_security_pass?}
    M -- no --> U[UNTRUSTED + REJECT<br/>reason codes from gate]
    M -- yes --> B[behavioral inference]
    B --> OK{model result?}
    OK -- unavailable/error --> S1[SUSPICIOUS + QUARANTINE<br/>MODEL_UNAVAILABLE]
    OK -- score >= threshold --> S2[SUSPICIOUS + QUARANTINE]
    OK -- score < threshold --> T[TRUSTED + ACCEPT]
    U --> AS[C4TrustAssessment<br/>shared contract]
    S1 --> AS
    S2 --> AS
    T --> AS
```

`trust_score` = behavioral suspicious probability (documented meaning;
not a cryptographic strength measure). Threshold is explicit and
configurable (`ServiceConfig.suspicious_threshold`, default 0.5,
selected on validation data during training).

## 8. Interaction with C1, C2, C3 and Golden Timeline

```mermaid
flowchart LR
    DEV[Device telemetry] --> C4
    C4 -->|ACCEPT + provenance| C1[C1 sensor credibility]
    C4 -->|ACCEPT only| C2[C2 silence diagnosis<br/>+ backup/recovery packets<br/>via RecoveryContext]
    C4 -->|ACCEPT only| C3[C3 risk forecasting]
    C1 --> G[Golden Timeline]
    C2 --> G
    C4 -->|C4TrustAssessment| GOLDEN[Golden observation<br/>trust_label + c4_assessment_id]
    C4 -->|QUARANTINE| HQ[quarantine store — not trusted history]
    C4 -->|REJECT| RJ[rejection audit evidence only]
```

- **C1**: C4 supplies security-eligible telemetry + provenance; C1 still
  owns measurement-credibility classification. No overlap.
- **C2**: authorized historical recovery uses a separately validated
  `RecoveryContext` (request id, device, observed window, issue time) —
  never a blanket freshness bypass; replay controls still apply.
- **C3**: rejected/quarantined telemetry never enters trusted
  environmental history; C4 does not compute landslide risk.
- **Golden**: `GoldenObservation.trust_label` / `c4_assessment_id`
  carry C4 provenance into the timeline.

## 9. Database and dashboard integration

```mermaid
flowchart LR
    SVC[assess_and_publish] --> EV[c4_security_event<br/>from_c4 + gate detail]
    EV --> APP[append_evidence<br/>caller-controlled transaction]
    APP --> T[(component_evidence table<br/>append-only, Core-owned)]
    T --> API[/api/v1/bootstrap/evidence/{page}<br/>read-only preview]
    API --> UI[Security Management dashboard<br/>web/shared — Core-owned]
```

Evidence payload includes: packet/device/zone refs, trust label +
scores, routing outcome, reason codes, per-check results, certificate
fingerprint + serial, payload SHA-256, model/policy versions, replay and
recovery flags, source provenance, event category. No private keys, no
signatures, no certificate PEM.

Persistent device-registry, certificate-lifecycle and replay-state
storage are **proposals only** — current implementations are in-memory
development versions (see INTEGRATION.md).
