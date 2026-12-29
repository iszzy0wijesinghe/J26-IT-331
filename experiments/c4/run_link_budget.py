"""GNXLR01 link budget estimate — fragments, airtime, duty cycle.

Computes fragmentation counts and rough LoRa airtime for the C4
message sizes that actually occur: GNXPKT1 envelopes (uplink) and
GNXRCPT1 receipts (downlink). Airtime uses the Semtech-style estimate
for SF7/BW125/CR4/5 with explicit preamble — an ESTIMATE for capacity
planning only; real airtime depends on the radio driver, CAD/LBT policy
and regional limits (hardware pending, see LORA.md).

Run:
    .venv/Scripts/python.exe experiments/c4/run_link_budget.py
Output: JSON to stdout.
"""

from __future__ import annotations

import json

# GNXLR01 constants (must match include/c4_lora.h)
HEADER_BYTES = 27
CRC_BYTES = 4
DEFAULT_PAYLOAD = 200
MAX_FRAGMENTS = 256
MAX_MESSAGE = 16384  # C4_MAX_ENVELOPE_BYTES

# LoRa airtime estimate: SF7, BW125 kHz, CR 4/5, preamble 8 symbols,
# explicit header, CRC on. Time-on-air per frame ~=
#   (preamble + payload_symbols) / symbol_rate
# payload_symbols ~= 8 + max(ceil((8*PL - 4SF + 28 + 16CRC - 20IH)/(4SF))*(CR),0)
# Simplified standard approximation used for budgeting.
SF = 7
BW_KHZ = 125.0
CR_DENOM = 5


def airtime_ms(frame_bytes: int) -> float:
    symbol_rate = BW_KHZ * 1000.0 / (2 ** SF)  # ~976.6 sym/s at SF7/125
    # payload symbol count (no low-data-rate optimize)
    numerator = 8 * frame_bytes - 4 * SF + 28 + 16 - 20 * 0  # header explicit
    denom = 4 * SF
    payload_syms = numerator / denom
    payload_syms = max(
        __import__("math").ceil(payload_syms / CR_DENOM) * CR_DENOM, 0.0
    )
    total_syms = 8 + 4.25 + payload_syms  # preamble 8 + sync word ~4.25
    return total_syms / symbol_rate * 1000.0


def fragments(message_len: int, payload: int = DEFAULT_PAYLOAD) -> dict:
    frag_total = -(-message_len // payload)  # ceil
    frame_len = HEADER_BYTES + payload + CRC_BYTES
    # last fragment is shorter; per-frame airtime differs. Compute exact.
    times = []
    for i in range(frag_total):
        chunk = min(payload, message_len - i * payload)
        times.append(airtime_ms(HEADER_BYTES + chunk + CRC_BYTES))
    return {
        "message_bytes": message_len,
        "frag_total": frag_total,
        "full_frame_bytes": frame_len,
        "airtime_ms_total": round(sum(times), 1),
        "airtime_ms_mean_per_frame": round(sum(times) / frag_total, 1),
    }


def main() -> None:
    uplink_sizes = [256, 512, 1024, 2048, 4096, 8192, MAX_MESSAGE]
    # GNXRCPT1 typical size ~ fields+signature; measure a real one below.
    receipt_estimate = 460

    out = {
        "assumptions": {
            "radio": "LoRa SF7 BW125 CR4/5, 8-symbol preamble, explicit "
                     "header, CRC on (ESTIMATE — verify on hardware)",
            "payload_capacity": DEFAULT_PAYLOAD,
            "max_fragments": MAX_FRAGMENTS,
            "max_message_bytes": MAX_MESSAGE,
        },
        "uplink_gnxpkt1": [fragments(n) for n in uplink_sizes],
        "downlink_gnxrcpt1_est": fragments(receipt_estimate),
        "notes": [
            "16 KiB max envelope -> "
            f"{fragments(MAX_MESSAGE)['frag_total']} fragments, "
            f"~{fragments(MAX_MESSAGE)['airtime_ms_total']:.0f} ms airtime",
            "Duty cycle: at SF7 a 231 B frame is ~0.08 s estimated; EU868 "
            "1% duty allows ~36 s uplink per hour per device (~450 "
            "frames) — ample for minute-cadence telemetry but MUST be "
            "enforced by the radio driver policy (pending).",
            "Retruncated envelope sizes are estimates; measure real "
            "GNXPKT1 sizes from captures for the final budget.",
        ],
    }
    print(json.dumps(out, indent=2))


if __name__ == "__main__":
    main()
