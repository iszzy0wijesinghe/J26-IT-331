# Black Box gateway firmware

**Status: planned, not implemented.** Software path is defined and
tested on the host; the appliance firmware and radio driver are pending.

See `components/c4_trust/GATEWAY.md` for the gateway data path
(GNXLR01 reassembly -> `GatewayForwarder` -> Core ingest -> GNXRCPT1
downlink fragmentation) and `firmware/common/c4_security/LORA.md` for
the link format. LoRa two-way host adapter; canonical packet parsing
and gateway RSSI/SNR, authenticated commands/ACK, durable forwarding.

See `DEVELOPMENT_HANDOVER_2026-12-07.md` and
`docs/development/CORE_AND_IOT_PLATFORM_PLAN.md`. Any new Python
subpackage requires explicit setuptools registration and tests.
